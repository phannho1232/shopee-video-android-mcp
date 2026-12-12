"""Single-phone ADB & UiAutomator2 coordinator."""

from __future__ import annotations

import io
import re
import shlex
import time
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal

from PIL import Image

from app.adb.interfaces import (
    AdbBackend,
    AdbCommandError,
    AdbDeviceEntry,
    DeviceDisconnectedError,
    DeviceNotReadyError,
    UiDevice,
)
from app.adb.real_backend import (
    validate_endpoint,
    validate_pairing_code,
    validate_port,
)
from app.models import DeviceConnectionState, DeviceInfo


def classify_transport(serial: str) -> Literal["usb", "wifi", "unknown"]:
    """Classify ADB transport type from device serial (`host:port` -> wifi, else usb)."""
    cleaned = (serial or "").strip()
    if not cleaned:
        return "unknown"
    return "wifi" if ":" in cleaned else "usb"


def _map_connection_state(raw_state: str) -> DeviceConnectionState:
    lowered = (raw_state or "").strip().lower()
    if lowered == "device":
        return DeviceConnectionState.DEVICE
    if lowered == "offline":
        return DeviceConnectionState.OFFLINE
    if lowered == "unauthorized":
        return DeviceConnectionState.UNAUTHORIZED
    return DeviceConnectionState.DISCONNECTED


def _format_endpoint(host: str, port: int) -> str:
    validate_port(port)
    clean_host = (host or "").strip()
    if not clean_host:
        raise ValueError("Host không được để trống.")
    if ":" in clean_host and not (clean_host.startswith("[") and clean_host.endswith("]")):
        clean_host = f"[{clean_host}]"
    endpoint = f"{clean_host}:{port}"
    return validate_endpoint(endpoint)


def build_remote_video_filename(original_name: str) -> str:
    """Create an ASCII-safe unique filename for pushing video to Android storage."""
    path = Path(original_name or "video.mp4")
    stem = path.stem.replace("đ", "d").replace("Đ", "D")
    normalized = unicodedata.normalize("NFKD", stem)
    ascii_stem = normalized.encode("ascii", "ignore").decode("ascii")
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", ascii_stem)
    safe_stem = re.sub(r"_+", "_", safe_stem).strip("._-")
    if not safe_stem:
        safe_stem = "video"
    safe_stem = safe_stem[:48]

    ext = path.suffix.lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,8}", ext):
        ext = ".mp4"

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    suffix = uuid.uuid4().hex[:6]
    return f"shopee_{stamp}_{suffix}_{safe_stem}{ext}"


class DeviceManager:
    """Coordinates single-device USB/Wi-Fi ADB connection, video push, cleanup, and screenshots."""

    def __init__(
        self,
        backend: AdbBackend,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._backend = backend
        self._sleep = sleep_fn

    def list_devices(self) -> list[DeviceInfo]:
        """Return lightweight DeviceInfo entries for all ADB-visible devices."""
        entries = self._backend.list_devices()
        return [
            DeviceInfo(
                serial=entry.serial,
                transport=classify_transport(entry.serial),
                state=_map_connection_state(entry.state),
            )
            for entry in entries
        ]

    def select_target_serial(self, preferred_serial: str = "") -> str:
        """Select the active ready device serial, or raise a clear DeviceNotReadyError."""
        entries = self._backend.list_devices()
        preferred = (preferred_serial or "").strip()

        if preferred:
            for entry in entries:
                if entry.serial == preferred and entry.state.strip().lower() == "device":
                    return entry.serial

        for entry in entries:
            if entry.state.strip().lower() == "device":
                return entry.serial

        # No online device found — diagnose best matching entry for an actionable Vietnamese error
        diag_entry: AdbDeviceEntry | None = None
        if preferred:
            for entry in entries:
                if entry.serial == preferred:
                    diag_entry = entry
                    break
        if diag_entry is None and entries:
            diag_entry = next(
                (e for e in entries if e.state.strip().lower() == "unauthorized"),
                next((e for e in entries if e.state.strip().lower() == "offline"), entries[0]),
            )

        if diag_entry is not None:
            state = diag_entry.state.strip().lower()
            if state == "unauthorized":
                raise DeviceNotReadyError(
                    f"Thiết bị '{diag_entry.serial}' chưa cấp quyền. "
                    "Vui lòng bấm Cho phép USB Debugging trên điện thoại."
                )
            if state == "offline":
                raise DeviceNotReadyError(
                    f"Thiết bị '{diag_entry.serial}' đang ở trạng thái offline. "
                    "Vui lòng kiểm tra cáp USB hoặc kết nối lại Wi-Fi ADB."
                )

        raise DeviceNotReadyError(
            "Không tìm thấy điện thoại Android nào đang sẵn sàng (disconnected). "
            "Vui lòng cắm cáp USB hoặc kết nối Wi-Fi ADB."
        )

    def get_status(self, serial: str | None = None) -> DeviceInfo:
        """Inspect detailed status (props, resolution, active app, UiAutomator health)."""
        entries = self._backend.list_devices()
        target_serial = (serial or "").strip()

        selected: AdbDeviceEntry | None = None
        if target_serial:
            selected = next((e for e in entries if e.serial == target_serial), None)
            if selected is None:
                return DeviceInfo(
                    serial=target_serial,
                    transport=classify_transport(target_serial),
                    state=DeviceConnectionState.DISCONNECTED,
                )
        else:
            selected = next(
                (e for e in entries if e.state.strip().lower() == "device"),
                entries[0] if entries else None,
            )
            if selected is None:
                return DeviceInfo(state=DeviceConnectionState.DISCONNECTED)

        conn_state = _map_connection_state(selected.state)
        transport = classify_transport(selected.serial)
        if conn_state != DeviceConnectionState.DEVICE:
            return DeviceInfo(
                serial=selected.serial,
                transport=transport,
                state=conn_state,
            )

        model = ""
        android_version = ""
        try:
            props = self._backend.get_device_props(selected.serial)
            model = str(props.get("model") or "")
            android_version = str(props.get("android_version") or "")
        except (DeviceDisconnectedError, DeviceNotReadyError, AdbCommandError):
            pass

        screen_width = 0
        screen_height = 0
        active_package = ""
        uiautomator_ready = False
        try:
            ui_dev = self._backend.open_ui_device(selected.serial)
            w, h = ui_dev.window_size()
            screen_width = int(w)
            screen_height = int(h)
            app_info = ui_dev.app_current()
            active_package = str((app_info or {}).get("package") or "")
            uiautomator_ready = True
        except (DeviceDisconnectedError, DeviceNotReadyError, AdbCommandError):
            uiautomator_ready = False

        return DeviceInfo(
            serial=selected.serial,
            transport=transport,
            state=DeviceConnectionState.DEVICE,
            model=model,
            android_version=android_version,
            screen_width=screen_width,
            screen_height=screen_height,
            active_package=active_package,
            uiautomator_ready=uiautomator_ready,
        )

    def open_ui_device(self, serial: str) -> UiDevice:
        """Open a UiDevice session for automation steps."""
        return self._backend.open_ui_device(serial)

    def connect_wifi(self, host: str, port: int = 5555) -> DeviceInfo:
        """Connect to a device over Wi-Fi ADB and return its refreshed DeviceInfo."""
        endpoint = _format_endpoint(host, port)
        self._backend.connect_wifi(endpoint)
        return self.get_status(serial=endpoint)

    def disconnect_wifi(self, endpoint: str) -> None:
        """Disconnect a Wi-Fi ADB endpoint (`host:port`)."""
        clean_endpoint = validate_endpoint(endpoint)
        self._backend.disconnect_wifi(clean_endpoint)

    def enable_tcpip(self, serial: str | None = None, port: int = 5555) -> str:
        """Enable TCP/IP ADB listening on a USB-connected phone."""
        validate_port(port)
        target = serial.strip() if serial and serial.strip() else self.select_target_serial()
        return self._backend.enable_tcpip(target, port=port)

    def pair_wifi(self, host: str, port: int, code: str) -> str:
        """Pair with an Android 11+ wireless debugging endpoint."""
        endpoint = _format_endpoint(host, port)
        clean_code = validate_pairing_code(code)
        return self._backend.pair_wifi(endpoint, clean_code)

    def push_video(
        self,
        serial: str,
        local_path: Path | str,
        remote_dir: str,
        after_scan_wait: float = 2.0,
    ) -> str:
        """Push a local video file to the phone, trigger MediaScanner, and wait for indexing."""
        source = Path(local_path)
        if not source.is_file():
            raise FileNotFoundError(f"Không tìm thấy tệp video trên máy tính: {source}")

        clean_dir = (remote_dir or "/sdcard/DCIM/Camera").strip().rstrip("/") or "/"
        remote_filename = build_remote_video_filename(source.name)
        remote_path = (
            f"/{remote_filename}" if clean_dir == "/" else f"{clean_dir}/{remote_filename}"
        )

        ui_dev = self._backend.open_ui_device(serial)
        ui_dev.shell(f"mkdir -p {shlex.quote(clean_dir)}")
        ui_dev.push(str(source), remote_path)
        ui_dev.shell(
            f"touch {shlex.quote(remote_path)} 2>/dev/null; "
            f"am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE "
            f"-d {shlex.quote('file://' + remote_path)}"
        )
        if after_scan_wait > 0:
            self._sleep(after_scan_wait)
        return remote_path

    def clear_gallery_media(
        self,
        serial: str | None = None,
        *,
        remote_dir: str = "/sdcard/DCIM/Camera",
        extra_dirs: list[str] | None = None,
    ) -> dict[str, Any]:
        """Clear all gallery videos & photos on the Android phone and purge MediaStore entries.

        Guarantees that after pushing the next video, Shopee's Gallery ('Bộ sưu tập')
        contains ONLY that single video so selection cannot accidentally pick an older clip.
        """
        target = serial.strip() if serial and serial.strip() else self.select_target_serial()
        ui_dev = self._backend.open_ui_device(target)

        media_exts = (
            ".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".3gp",
            ".jpg", ".jpeg", ".png", ".webp", ".heic", ".gif",
        )
        raw_dirs = [
            remote_dir,
            "/sdcard/DCIM/Camera",
            "/sdcard/DCIM/Screenshots",
            "/sdcard/Movies",
            "/sdcard/Pictures",
            *(extra_dirs or []),
        ]
        dirs: list[str] = []
        for d in raw_dirs:
            cleaned = (d or "").strip().rstrip("/")
            if cleaned and cleaned != "/" and cleaned not in dirs:
                dirs.append(cleaned)

        deleted_paths: list[str] = []
        seen_paths: set[str] = set()

        def _record_and_remove(path: str) -> None:
            norm = path.strip()
            if not norm or norm in seen_paths:
                return
            # Safety: only remove files inside /sdcard/ or /storage/emulated/0/
            if not (norm.startswith("/sdcard/") or norm.startswith("/storage/emulated/0/")):
                return
            seen_paths.add(norm)
            ui_dev.shell(f"rm -f {shlex.quote(norm)}")
            deleted_paths.append(norm)

        # 1. Discover any indexed video/image paths from Android MediaStore
        data_re = re.compile(r"_data=([^\r\n,]+)")
        for uri in (
            "content://media/external/video/media",
            "content://media/external/images/media",
        ):
            try:
                out = ui_dev.shell(f"content query --uri {uri} --projection _data")
                for m in data_re.finditer(out or ""):
                    p = m.group(1).strip()
                    if p.lower().endswith(media_exts):
                        _record_and_remove(p)
            except Exception:
                pass

        # 2. Remove media files inside standard gallery folders on disk
        find_name_expr = " -o ".join(f"-iname '*{ext}'" for ext in media_exts)
        for directory in dirs:
            try:
                listed = ui_dev.shell(
                    f"if [ -d {shlex.quote(directory)} ]; then "
                    f"find {shlex.quote(directory)} -maxdepth 2 -type f \\( {find_name_expr} \\) 2>/dev/null; "
                    f"fi"
                )
                for line in (listed or "").splitlines():
                    p = line.strip()
                    if p.startswith("/") and p.lower().endswith(media_exts):
                        _record_and_remove(p)
            except Exception:
                pass

        # 3. Purge MediaStore caches so Shopee Gallery updates immediately to 0 items
        for uri in (
            "content://media/external/video/media",
            "content://media/external/images/media",
        ):
            try:
                ui_dev.shell(f"content delete --uri {uri}")
            except Exception:
                pass

        for p in deleted_paths[:50]:
            try:
                ui_dev.shell(
                    f"am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE "
                    f"-d {shlex.quote('file://' + p)}"
                )
            except Exception:
                pass

        return {
            "status": "ok",
            "serial": target,
            "deleted_count": len(deleted_paths),
            "deleted_files": deleted_paths,
            "directories": dirs,
        }

    def cleanup_remote_video(self, serial: str, remote_path: str) -> None:
        """Delete a pushed video from the phone and notify MediaScanner."""
        clean_remote = (remote_path or "").strip()
        if not clean_remote:
            return
        ui_dev = self._backend.open_ui_device(serial)
        ui_dev.shell(f"rm -f {shlex.quote(clean_remote)}")
        ui_dev.shell(
            f"am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE "
            f"-d {shlex.quote('file://' + clean_remote)}"
        )

    def capture_screenshot(self, serial: str | None = None) -> bytes:
        """Capture a live PNG screenshot from the active or specified device."""
        target = serial.strip() if serial and serial.strip() else self.select_target_serial()
        ui_dev = self._backend.open_ui_device(target)
        return ui_dev.screenshot_png()

    def capture_jpeg_frame(
        self,
        serial: str | None = None,
        *,
        max_width: int = 420,
        quality: int = 68,
    ) -> bytes:
        """Capture a downscaled JPEG frame for responsive MJPEG live screen preview."""
        png_bytes = self.capture_screenshot(serial=serial)
        with Image.open(io.BytesIO(png_bytes)) as img:
            rgb = img.convert("RGB")
            if max_width > 0 and rgb.width > max_width:
                ratio = max_width / float(rgb.width)
                new_height = max(1, int(round(rgb.height * ratio)))
                rgb = rgb.resize((max_width, new_height), Image.Resampling.BILINEAR)
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=max(25, min(95, quality)), optimize=False)
            return buf.getvalue()

    def tap_ratio(
        self,
        rx: float,
        ry: float,
        serial: str | None = None,
    ) -> tuple[int, int]:
        """Tap normalized screen coordinates (0.0..1.0) on the phone."""
        target = serial.strip() if serial and serial.strip() else self.select_target_serial()
        ui_dev = self._backend.open_ui_device(target)
        width, height = ui_dev.window_size()
        x = max(0, min(width - 1, int(round(max(0.0, min(1.0, rx)) * width))))
        y = max(0, min(height - 1, int(round(max(0.0, min(1.0, ry)) * height))))
        ui_dev.click(x, y)
        return x, y

    def swipe_ratio(
        self,
        rx1: float,
        ry1: float,
        rx2: float,
        ry2: float,
        duration_ms: int = 280,
        serial: str | None = None,
    ) -> tuple[int, int, int, int]:
        """Swipe between two normalized coordinate points on the phone."""
        target = serial.strip() if serial and serial.strip() else self.select_target_serial()
        ui_dev = self._backend.open_ui_device(target)
        width, height = ui_dev.window_size()
        x1 = max(0, min(width - 1, int(round(max(0.0, min(1.0, rx1)) * width))))
        y1 = max(0, min(height - 1, int(round(max(0.0, min(1.0, ry1)) * height))))
        x2 = max(0, min(width - 1, int(round(max(0.0, min(1.0, rx2)) * width))))
        y2 = max(0, min(height - 1, int(round(max(0.0, min(1.0, ry2)) * height))))
        dur = max(60, min(2000, int(duration_ms)))
        ui_dev.shell(f"input swipe {x1} {y1} {x2} {y2} {dur}")
        return x1, y1, x2, y2

    def send_key(self, key: str, serial: str | None = None) -> str:
        """Send a navigation or system keyevent (`back`, `home`, `recents`, `enter`, `wakeup`)."""
        key_map = {
            "back": "4",
            "home": "3",
            "recents": "187",
            "app_switch": "187",
            "enter": "66",
            "wakeup": "224",
            "power": "26",
        }
        cleaned = (key or "").strip().lower()
        code = key_map.get(cleaned, cleaned if cleaned.isdigit() else "")
        if not code:
            raise ValueError(f"Phím điều khiển không hợp lệ: {key!r}")
        target = serial.strip() if serial and serial.strip() else self.select_target_serial()
        ui_dev = self._backend.open_ui_device(target)
        ui_dev.keyevent(code)
        return code

    def open_app(self, package: str = "com.shopee.vn", serial: str | None = None) -> str:
        """Wake the screen and bring an Android app package to the foreground."""
        clean_pkg = (package or "com.shopee.vn").strip()
        target = serial.strip() if serial and serial.strip() else self.select_target_serial()
        ui_dev = self._backend.open_ui_device(target)
        try:
            ui_dev.keyevent("224")  # KEYCODE_WAKEUP
        except Exception:
            pass
        ui_dev.app_start(clean_pkg, stop=False)
        return clean_pkg
