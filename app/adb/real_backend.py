"""Real ADB & UiAutomator2 backend using adbutils, uiautomator2, and bundled adb.exe."""

from __future__ import annotations

import io
import posixpath
import re
import shlex
import subprocess
from pathlib import Path
from typing import Any

import adbutils
import adbutils.errors as adb_errors
import uiautomator2
import uiautomator2.exceptions as u2_errors

from app.adb.interfaces import (
    AdbCommandError,
    AdbDeviceEntry,
    DeviceDisconnectedError,
    UiDevice,
    UiElement,
)
from app.config import DEFAULT_ADB_PATH, ensure_adb_env

_HOST_PORT_RE = re.compile(
    r"^(?:\[[0-9a-fA-F:]+\]|[A-Za-z0-9](?:[A-Za-z0-9._-]{0,251}[A-Za-z0-9])?):(\d{1,5})$"
)
_PAIRING_CODE_RE = re.compile(r"^[A-Za-z0-9]{4,16}$")
_SERIAL_RE = re.compile(r"^[A-Za-z0-9._:\-\[\]]+$")

_U2_DISCONNECT_ERRORS = (
    u2_errors.ConnectError,
    u2_errors.HTTPError,
    u2_errors.HTTPTimeoutError,
    u2_errors.SessionBrokenError,
    u2_errors.UiAutomationNotConnectedError,
    u2_errors.AdbShellError,
    u2_errors.LaunchUiAutomationError,
    u2_errors.UiAutomationError,
)

_U2_IME_ERRORS = (
    u2_errors.AdbBroadcastError,
    u2_errors.InputIMEError,
)

_ADB_DISCONNECT_ERRORS = (
    adb_errors.AdbError,
    adb_errors.AdbTimeout,
    adb_errors.AdbConnectionError,
    adb_errors.AdbSyncError,
)


def validate_port(port: int) -> int:
    """Validate TCP port number in 1..65535."""
    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        raise ValueError(f"Cổng TCP không hợp lệ: {port!r} (cần từ 1 đến 65535).")
    return port


def validate_endpoint(endpoint: str) -> str:
    """Validate and normalize a `host:port` Wi-Fi ADB endpoint."""
    cleaned = (endpoint or "").strip()
    if not cleaned or cleaned.startswith("-"):
        raise ValueError(f"Địa chỉ endpoint Wi-Fi ADB không hợp lệ: {endpoint!r}")
    match = _HOST_PORT_RE.fullmatch(cleaned)
    if not match:
        raise ValueError(
            f"Địa chỉ endpoint phải có dạng host:port (ví dụ 192.168.1.50:5555), nhận được: {endpoint!r}"
        )
    port = int(match.group(1))
    validate_port(port)
    return cleaned


def validate_pairing_code(pairing_code: str) -> str:
    """Validate an Android 11+ wireless debugging pairing code."""
    cleaned = (pairing_code or "").strip()
    if not cleaned or cleaned.startswith("-") or not _PAIRING_CODE_RE.fullmatch(cleaned):
        raise ValueError(
            f"Mã ghép nối (pairing code) không hợp lệ: {pairing_code!r} (chỉ gồm chữ/số, 4-16 ký tự)."
        )
    return cleaned


def validate_serial(serial: str) -> str:
    """Validate an ADB device serial or transport address."""
    cleaned = (serial or "").strip()
    if not cleaned or cleaned.startswith("-") or not _SERIAL_RE.fullmatch(cleaned):
        raise ValueError(f"Serial thiết bị ADB không hợp lệ: {serial!r}")
    return cleaned


def _translate_device_exception(exc: Exception, context: str) -> DeviceDisconnectedError:
    return DeviceDisconnectedError(f"{context}: {exc}")


class RealUiElement:
    """UiElement adapter wrapping `uiautomator2._selector.UiObject`."""

    def __init__(self, ui_object: Any) -> None:
        self._obj = ui_object

    def exists(self, timeout: float = 0.0) -> bool:
        try:
            if timeout > 0.0:
                return bool(self._obj.exists(timeout=timeout))
            return bool(self._obj.exists)
        except (u2_errors.UiObjectNotFoundError, u2_errors.XPathElementNotFoundError):
            return False
        except (*_U2_DISCONNECT_ERRORS, u2_errors.DeviceError, *_ADB_DISCONNECT_ERRORS, OSError) as exc:
            raise _translate_device_exception(exc, "Mất kết nối UiAutomator khi kiểm tra phần tử") from exc

    def click(self) -> None:
        try:
            self._obj.click()
        except (u2_errors.UiObjectNotFoundError, u2_errors.XPathElementNotFoundError):
            raise
        except (*_U2_DISCONNECT_ERRORS, u2_errors.DeviceError, *_ADB_DISCONNECT_ERRORS, OSError) as exc:
            raise _translate_device_exception(exc, "Mất kết nối UiAutomator khi chạm phần tử") from exc

    def set_text(self, text: str) -> None:
        try:
            self._obj.set_text(text)
        except (u2_errors.UiObjectNotFoundError, u2_errors.XPathElementNotFoundError):
            raise
        except _U2_IME_ERRORS as exc:
            raise AdbCommandError(f"Lỗi nhập văn bản qua IME (set_text): {exc}") from exc
        except (*_U2_DISCONNECT_ERRORS, u2_errors.DeviceError, *_ADB_DISCONNECT_ERRORS, OSError) as exc:
            raise _translate_device_exception(exc, "Mất kết nối UiAutomator khi nhập văn bản") from exc

    def get_text(self) -> str:
        try:
            value = self._obj.get_text()
            return "" if value is None else str(value)
        except (u2_errors.UiObjectNotFoundError, u2_errors.XPathElementNotFoundError):
            raise
        except (*_U2_DISCONNECT_ERRORS, u2_errors.DeviceError, *_ADB_DISCONNECT_ERRORS, OSError) as exc:
            raise _translate_device_exception(exc, "Mất kết nối UiAutomator khi đọc văn bản") from exc


class RealUiDevice:
    """UiDevice adapter wrapping `uiautomator2.Device`."""

    def __init__(self, serial: str, device: Any) -> None:
        self.serial = serial
        self._d = device

    def window_size(self) -> tuple[int, int]:
        try:
            w, h = self._d.window_size()
            return (int(w), int(h))
        except (*_U2_DISCONNECT_ERRORS, u2_errors.DeviceError, *_ADB_DISCONNECT_ERRORS, OSError) as exc:
            raise _translate_device_exception(exc, f"Không lấy được kích thước màn hình ({self.serial})") from exc

    def click(self, x: int, y: int) -> None:
        try:
            self._d.click(int(x), int(y))
        except (*_U2_DISCONNECT_ERRORS, u2_errors.DeviceError, *_ADB_DISCONNECT_ERRORS, OSError) as exc:
            raise _translate_device_exception(exc, f"Lỗi khi chạm tọa độ ({x}, {y})") from exc

    def app_start(self, package_name: str, stop: bool = False) -> None:
        try:
            self._d.app_start(package_name, stop=stop)
        except (*_U2_DISCONNECT_ERRORS, u2_errors.DeviceError, *_ADB_DISCONNECT_ERRORS, OSError) as exc:
            raise _translate_device_exception(exc, f"Không mở được ứng dụng {package_name}") from exc

    def app_stop(self, package_name: str) -> None:
        try:
            self._d.app_stop(package_name)
        except (*_U2_DISCONNECT_ERRORS, u2_errors.DeviceError, *_ADB_DISCONNECT_ERRORS, OSError) as exc:
            raise _translate_device_exception(exc, f"Không dừng được ứng dụng {package_name}") from exc

    def app_current(self) -> dict[str, Any]:
        try:
            info = self._d.app_current()
            return dict(info) if isinstance(info, dict) else {}
        except (*_U2_DISCONNECT_ERRORS, *_ADB_DISCONNECT_ERRORS, OSError) as exc:
            raise _translate_device_exception(exc, f"Không đọc được ứng dụng đang mở ({self.serial})") from exc
        except u2_errors.DeviceError as exc:
            # uiautomator2 raises plain DeviceError("Couldn't get focused app") on lockscreen
            if "focused app" in str(exc).lower():
                return {}
            raise _translate_device_exception(exc, f"Không đọc được ứng dụng đang mở ({self.serial})") from exc

    def push(self, local_path: str, remote_path: str) -> None:
        remote_dir = posixpath.dirname(remote_path)
        try:
            if remote_dir and remote_dir not in (".", "/"):
                self.shell(f"mkdir -p {shlex.quote(remote_dir)}")
            self._d.adb_device.sync.push(str(local_path), remote_path)
        except DeviceDisconnectedError:
            raise
        except (*_U2_DISCONNECT_ERRORS, u2_errors.DeviceError, *_ADB_DISCONNECT_ERRORS, OSError) as exc:
            raise _translate_device_exception(exc, f"Lỗi đẩy file lên thiết bị ({remote_path})") from exc

    def shell(self, cmd: str) -> str:
        try:
            resp = self._d.shell(cmd)
            output = getattr(resp, "output", resp)
            return "" if output is None else str(output)
        except (*_U2_DISCONNECT_ERRORS, u2_errors.DeviceError, *_ADB_DISCONNECT_ERRORS, OSError) as exc:
            raise _translate_device_exception(exc, f"Lỗi chạy lệnh shell trên {self.serial}") from exc

    def screenshot_png(self) -> bytes:
        try:
            img = self._d.screenshot(format="pillow")
            if img is None:
                raise DeviceDisconnectedError(f"Thiết bị {self.serial} không trả về ảnh màn hình.")
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            return buf.getvalue()
        except DeviceDisconnectedError:
            raise
        except (*_U2_DISCONNECT_ERRORS, u2_errors.DeviceError, *_ADB_DISCONNECT_ERRORS, OSError) as exc:
            raise _translate_device_exception(exc, f"Lỗi chụp màn hình thiết bị ({self.serial})") from exc

    def send_keys(self, text: str, clear: bool = False) -> None:
        try:
            self._d.send_keys(text, clear=clear)
            return
        except _U2_IME_ERRORS as exc:
            # Android ADBKeyboard often throws NullPointerException on ADB_KEYBOARD_CLEAR_TEXT
            # when an input field is empty or React Native. Retry without clear before failing over.
            if clear:
                try:
                    self._d.send_keys(text, clear=False)
                    return
                except _U2_IME_ERRORS as exc2:
                    raise AdbCommandError(f"Lỗi nhập văn bản qua send_keys: {exc2}") from exc2
                except (*_U2_DISCONNECT_ERRORS, u2_errors.DeviceError, *_ADB_DISCONNECT_ERRORS, OSError) as exc2:
                    raise _translate_device_exception(exc2, "Lỗi nhập văn bản qua send_keys") from exc2
            raise AdbCommandError(f"Lỗi nhập văn bản qua send_keys: {exc}") from exc
        except (*_U2_DISCONNECT_ERRORS, u2_errors.DeviceError, *_ADB_DISCONNECT_ERRORS, OSError) as exc:
            raise _translate_device_exception(exc, "Lỗi nhập văn bản qua send_keys") from exc

    def set_clipboard(self, text: str) -> None:
        try:
            self._d.set_clipboard(text)
        except (*_U2_DISCONNECT_ERRORS, u2_errors.DeviceError, *_ADB_DISCONNECT_ERRORS, OSError) as exc:
            raise _translate_device_exception(exc, "Lỗi ghi clipboard trên thiết bị") from exc

    def keyevent(self, keycode: int | str) -> None:
        try:
            self._d.keyevent(str(keycode))
        except (*_U2_DISCONNECT_ERRORS, u2_errors.DeviceError, *_ADB_DISCONNECT_ERRORS, OSError) as exc:
            raise _translate_device_exception(exc, f"Lỗi gửi phím {keycode}") from exc

    def selector(self, **kwargs: Any) -> UiElement:
        try:
            return RealUiElement(self._d(**kwargs))
        except (*_U2_DISCONNECT_ERRORS, u2_errors.DeviceError, *_ADB_DISCONNECT_ERRORS, OSError) as exc:
            raise _translate_device_exception(exc, "Lỗi tạo bộ chọn UI") from exc

    def selector_at(self, index: int, **kwargs: Any) -> UiElement:
        try:
            return RealUiElement(self._d(**kwargs)[index])
        except (*_U2_DISCONNECT_ERRORS, u2_errors.DeviceError, *_ADB_DISCONNECT_ERRORS, OSError) as exc:
            raise _translate_device_exception(exc, f"Lỗi tạo bộ chọn UI tại vị trí {index}") from exc


class RealAdbBackend:
    """Production AdbBackend using bundled `adb.exe`, `adbutils`, and `uiautomator2`."""

    def __init__(self, adb_path: Path | str | None = None) -> None:
        self._adb_path: Path | str = adb_path if adb_path is not None else DEFAULT_ADB_PATH

    def _ensure_env(self) -> Path:
        return ensure_adb_env(self._adb_path)

    def _create_client(self) -> adbutils.AdbClient:
        self._ensure_env()
        return adbutils.AdbClient()

    def list_devices(self) -> list[AdbDeviceEntry]:
        try:
            client = self._create_client()
            raw_devices = client.list()
            return [AdbDeviceEntry(serial=str(item.serial), state=str(item.state)) for item in raw_devices]
        except (*_ADB_DISCONNECT_ERRORS, FileNotFoundError, OSError) as exc:
            raise DeviceDisconnectedError(f"Không thể truy vấn danh sách thiết bị ADB: {exc}") from exc

    def connect_wifi(self, endpoint: str, timeout: float = 10.0) -> str:
        clean_endpoint = validate_endpoint(endpoint)
        try:
            client = self._create_client()
            output = (client.connect(clean_endpoint, timeout=timeout) or "").strip()
        except (*_ADB_DISCONNECT_ERRORS, FileNotFoundError, OSError) as exc:
            raise AdbCommandError(f"Không thể kết nối Wi-Fi ADB tới {clean_endpoint}: {exc}") from exc

        lowered = output.lower()
        is_connected = "connected to" in lowered or "already connected" in lowered
        has_failure = any(
            token in lowered for token in ("failed", "unable", "refused", "cannot", "timed out", "error")
        )
        if not is_connected or (has_failure and "already connected" not in lowered):
            raise AdbCommandError(output or f"Kết nối Wi-Fi ADB thất bại: {clean_endpoint}")
        return output

    def disconnect_wifi(self, endpoint: str) -> str:
        clean_endpoint = validate_endpoint(endpoint)
        try:
            client = self._create_client()
            output = (client.disconnect(clean_endpoint, raise_error=False) or "").strip()
            return output or f"disconnected {clean_endpoint}"
        except (*_ADB_DISCONNECT_ERRORS, FileNotFoundError, OSError) as exc:
            raise AdbCommandError(f"Không thể ngắt kết nối Wi-Fi ADB {clean_endpoint}: {exc}") from exc

    def enable_tcpip(self, serial: str, port: int = 5555) -> str:
        clean_serial = validate_serial(serial)
        clean_port = validate_port(port)
        try:
            client = self._create_client()
            dev = client.device(serial=clean_serial)
            output = dev.tcpip(clean_port)
            text = "" if output is None else str(output).strip()
            return text or f"restarting in TCP mode port: {clean_port}"
        except (*_ADB_DISCONNECT_ERRORS, FileNotFoundError, OSError) as exc:
            raise AdbCommandError(
                f"Không thể bật chế độ TCP/IP cổng {clean_port} trên {clean_serial}: {exc}"
            ) from exc

    def pair_wifi(self, endpoint: str, pairing_code: str) -> str:
        clean_endpoint = validate_endpoint(endpoint)
        clean_code = validate_pairing_code(pairing_code)
        adb_exe = self._ensure_env()
        try:
            proc = subprocess.run(
                [str(adb_exe), "pair", clean_endpoint, clean_code],
                shell=False,
                capture_output=True,
                text=True,
                timeout=15,
            )
        except (subprocess.SubprocessError, OSError) as exc:
            raise AdbCommandError(f"Lỗi chạy adb pair tới {clean_endpoint}: {exc}") from exc

        combined = "\n".join(
            part.strip() for part in (proc.stdout or "", proc.stderr or "") if part and part.strip()
        )
        lowered = combined.lower()
        if proc.returncode != 0 or any(tok in lowered for tok in ("failed", "error")) and "successfully paired" not in lowered:
            raise AdbCommandError(combined or f"Ghép nối Wi-Fi ADB thất bại (mã {proc.returncode}).")
        return combined or f"Successfully paired to {clean_endpoint}"

    def open_ui_device(self, serial: str) -> UiDevice:
        clean_serial = validate_serial(serial)
        self._ensure_env()
        try:
            u2_device = uiautomator2.connect(clean_serial)
            return RealUiDevice(clean_serial, u2_device)
        except (*_U2_DISCONNECT_ERRORS, u2_errors.DeviceError, *_ADB_DISCONNECT_ERRORS, OSError) as exc:
            raise DeviceDisconnectedError(
                f"Không thể kết nối UiAutomator2 tới thiết bị {clean_serial}: {exc}"
            ) from exc

    def get_device_props(self, serial: str) -> dict[str, str]:
        clean_serial = validate_serial(serial)
        try:
            client = self._create_client()
            dev = client.device(serial=clean_serial)
            model = (dev.getprop("ro.product.model") or "").strip()
            android_version = (dev.getprop("ro.build.version.release") or "").strip()
            return {
                "model": model,
                "android_version": android_version,
            }
        except (*_ADB_DISCONNECT_ERRORS, FileNotFoundError, OSError) as exc:
            raise DeviceDisconnectedError(
                f"Không đọc được thông tin thiết bị {clean_serial}: {exc}"
            ) from exc
