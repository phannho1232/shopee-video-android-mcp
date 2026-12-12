"""FastAPI REST & WebSocket backend for the Shopee Video Android Automation Control Center."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any, Callable, Literal

from fastapi import Body, FastAPI, File, HTTPException, Query, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.adb.device_manager import DeviceManager
from app.adb.interfaces import (
    AdbBackend,
    AdbCommandError,
    DeviceDisconnectedError,
    DeviceNotReadyError,
)
from app.adb.real_backend import RealAdbBackend
from app.adb.scrcpy_manager import ScrcpyManager
from app.batch import (
    DEFAULT_SPINTAX_TEMPLATE,
    generate_batch_captions,
    scan_video_folder,
)
from app.config import (
    DEFAULT_ADB_PATH,
    DEFAULT_DATA_DIR,
    SelectorConfig,
    ensure_adb_env,
    load_selector_config,
)
from app.models import (
    AppSettings,
    DeviceConnectionState,
    DeviceInfo,
    ProductAttachment,
    PublishMode,
    QueueItemCreate,
    QueueItemUpdate,
    TaskStatus,
    VideoSourceType,
    normalize_hashtags,
)
from app.queue_runner import QueueRunner, RunnerAlreadyRunningError
from app.storage import (
    InvalidReorderError,
    InvalidVideoFileError,
    ItemNotFoundError,
    ItemRunningError,
    LocalStorage,
    StorageError,
)

STATIC_DIR: Path = Path(__file__).resolve().parent / "static"


class WifiConnectRequest(BaseModel):
    host: str = Field(..., min_length=1)
    port: int = Field(default=5555, ge=1, le=65535)


class WifiDisconnectRequest(BaseModel):
    endpoint: str = Field(..., min_length=1)


class TcpipRequest(BaseModel):
    serial: str | None = None
    port: int = Field(default=5555, ge=1, le=65535)


class PairWifiRequest(BaseModel):
    host: str = Field(..., min_length=1)
    port: int = Field(..., ge=1, le=65535)
    code: str = Field(..., min_length=1)


class ReorderRequest(BaseModel):
    item_ids: list[str]


class RunnerStartRequest(BaseModel):
    item_id: str | None = None


class TapRequest(BaseModel):
    rx: float = Field(..., ge=0.0, le=1.0)
    ry: float = Field(..., ge=0.0, le=1.0)
    serial: str | None = None


class SwipeRequest(BaseModel):
    rx1: float = Field(..., ge=0.0, le=1.0)
    ry1: float = Field(..., ge=0.0, le=1.0)
    rx2: float = Field(..., ge=0.0, le=1.0)
    ry2: float = Field(..., ge=0.0, le=1.0)
    duration_ms: int = Field(default=280, ge=60, le=2000)
    serial: str | None = None


class KeyRequest(BaseModel):
    key: str = Field(..., min_length=1)
    serial: str | None = None


class OpenAppRequest(BaseModel):
    package: str = "com.shopee.vn"
    serial: str | None = None


class ScrcpyStartRequest(BaseModel):
    serial: str | None = None
    max_size: int = Field(default=1024, ge=360, le=2160)
    max_fps: int = Field(default=60, ge=15, le=60)


class FolderScanRequest(BaseModel):
    folder_path: str = Field(..., min_length=1)
    recursive: bool = False
    skip_already_posted: bool = True
    include_drafts_as_posted: bool = False
    caption_mode: Literal["spintax", "list", "filename"] = "spintax"
    product_name: str = ""
    spintax_template: str = DEFAULT_SPINTAX_TEMPLATE
    caption_lines: list[str] = Field(default_factory=list)
    hashtags: list[str] | str = Field(default_factory=list)


class BatchEnqueueItem(BaseModel):
    video_path: str = Field(..., min_length=1)
    title: str = ""
    caption: str = ""
    hashtags: list[str] | str | None = None


class BatchEnqueueRequest(BaseModel):
    items: list[BatchEnqueueItem] = Field(..., min_length=1)
    hashtags: list[str] | str = Field(default_factory=list)
    product: ProductAttachment = Field(default_factory=ProductAttachment)
    publish_mode: PublishMode = PublishMode.DRAFT
    delay_between_videos_min: int | None = Field(default=None, ge=0, le=3600)
    delay_between_videos_max: int | None = Field(default=None, ge=0, le=3600)


def _open_native_folder_dialog() -> str:
    """Launch a Windows folder selection dialog via isolated Python tkinter subprocess."""
    script = (
        "import tkinter as tk\n"
        "from tkinter import filedialog\n"
        "root = tk.Tk()\n"
        "root.withdraw()\n"
        "root.attributes('-topmost', True)\n"
        "path = filedialog.askdirectory(title='Chọn thư mục chứa video sản phẩm Shopee')\n"
        "root.destroy()\n"
        "print(path or '', end='')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=180,
    )
    return (proc.stdout or "").strip()


def _open_native_video_file_dialog() -> str:
    """Launch a Windows single-video selection dialog returning the real disk path (no copy)."""
    script = (
        "import tkinter as tk\n"
        "from tkinter import filedialog\n"
        "root = tk.Tk()\n"
        "root.withdraw()\n"
        "root.attributes('-topmost', True)\n"
        "path = filedialog.askopenfilename(\n"
        "    title='Chọn 1 file video để đăng lên Shopee',\n"
        "    filetypes=[('Video files', '*.mp4 *.mov *.mkv *.webm *.m4v'), ('All files', '*.*')]\n"
        ")\n"
        "root.destroy()\n"
        "print(path or '', end='')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=180,
    )
    return (proc.stdout or "").strip()


def _safe_device_snapshot(
    device_manager: DeviceManager,
    storage: LocalStorage,
    serial: str | None = None,
) -> tuple[DeviceInfo, list[DeviceInfo]]:
    """Query current device status and device list without raising on ADB disconnect."""
    try:
        devices = device_manager.list_devices()
    except (DeviceDisconnectedError, DeviceNotReadyError, AdbCommandError, FileNotFoundError, OSError):
        return DeviceInfo(state=DeviceConnectionState.DISCONNECTED), []

    effective_serial = (serial or "").strip() or None
    if effective_serial is None:
        settings = storage.load_settings()
        preferred = settings.preferred_serial.strip()
        if preferred and any(dev.serial == preferred for dev in devices):
            effective_serial = preferred

    try:
        current = device_manager.get_status(effective_serial)
    except (DeviceDisconnectedError, DeviceNotReadyError, AdbCommandError, FileNotFoundError, OSError):
        current = DeviceInfo(
            serial=effective_serial or "",
            state=DeviceConnectionState.DISCONNECTED,
        )

    return current, devices


def create_app(
    backend: AdbBackend | None = None,
    data_dir: Path | str | None = None,
    selector_config: SelectorConfig | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application with injectable dependencies."""
    resolved_data_dir = Path(data_dir) if data_dir is not None else DEFAULT_DATA_DIR
    storage = LocalStorage(resolved_data_dir)
    storage.load_queue(recover_crashed=True)
    settings = storage.load_settings()

    resolved_selector_config = selector_config or load_selector_config()
    resolved_sleep = sleep_fn or time.sleep

    if backend is None:
        adb_candidate = Path(settings.adb_path) if settings.adb_path else DEFAULT_ADB_PATH
        try:
            ensure_adb_env(adb_candidate)
        except FileNotFoundError:
            pass
        resolved_backend: AdbBackend = RealAdbBackend(adb_path=adb_candidate)
    else:
        resolved_backend = backend

    device_manager = DeviceManager(resolved_backend, sleep_fn=resolved_sleep)
    scrcpy_manager = ScrcpyManager(
        adb_path=Path(settings.adb_path) if settings.adb_path else DEFAULT_ADB_PATH
    )
    runner = QueueRunner(
        storage=storage,
        device_manager=device_manager,
        selector_config=resolved_selector_config,
        sleep_fn=resolved_sleep,
    )

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI):
        runner.attach_loop(asyncio.get_running_loop())
        storage.load_queue(recover_crashed=True)
        try:
            yield
        finally:
            await runner.stop()
            with suppress(Exception):
                scrcpy_manager.stop()

    fastapi_app = FastAPI(
        title="Shopee Video Android Automation Control Center",
        version="1.1.0",
        lifespan=lifespan,
    )
    fastapi_app.state.storage = storage
    fastapi_app.state.device_manager = device_manager
    fastapi_app.state.scrcpy_manager = scrcpy_manager
    fastapi_app.state.runner = runner
    fastapi_app.state.selector_config = resolved_selector_config

    if STATIC_DIR.is_dir():
        fastapi_app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @fastapi_app.get("/", include_in_schema=False)
    async def serve_index() -> FileResponse:
        index_path = STATIC_DIR / "index.html"
        if not index_path.is_file():
            raise HTTPException(status_code=404, detail="Web UI index.html not found")
        return FileResponse(str(index_path))

    @fastapi_app.get("/api/health")
    async def health_check() -> dict[str, Any]:
        current_settings = storage.load_settings()
        adb_path = Path(current_settings.adb_path or str(DEFAULT_ADB_PATH))
        return {
            "status": "ok",
            "adb_path": str(adb_path),
            "adb_exists": adb_path.is_file(),
        }

    @fastapi_app.get("/api/snapshot")
    async def get_full_snapshot(
        serial: str | None = Query(default=None),
        log_limit: int = Query(default=15, ge=0, le=200),
    ) -> dict[str, Any]:
        """Single-call combined status for fast remote MCP agents (device + queue + settings + logs + scrcpy)."""
        current_settings = storage.load_settings()
        adb_path = Path(current_settings.adb_path or str(DEFAULT_ADB_PATH))
        current, devices = await asyncio.to_thread(
            _safe_device_snapshot, device_manager, storage, serial
        )
        items = storage.list_items()
        runner_state = runner.get_runner_state()
        logs = [entry.model_dump(mode="json") for entry in runner.get_logs(log_limit)] if log_limit > 0 else []
        return {
            "health": {
                "status": "ok",
                "adb_path": str(adb_path),
                "adb_exists": adb_path.is_file(),
            },
            "device": current.model_dump(mode="json"),
            "devices": [item.model_dump(mode="json") for item in devices],
            "runner": runner_state.model_dump(mode="json"),
            "items": [item.model_dump(mode="json") for item in items],
            "settings": current_settings.model_dump(mode="json"),
            "recent_logs": logs,
            "scrcpy": scrcpy_manager.status(),
        }

    @fastapi_app.get("/api/device")
    async def get_device(serial: str | None = Query(default=None)) -> dict[str, Any]:
        current, devices = await asyncio.to_thread(
            _safe_device_snapshot, device_manager, storage, serial
        )
        return {
            "device": current.model_dump(mode="json"),
            "devices": [item.model_dump(mode="json") for item in devices],
        }

    @fastapi_app.post("/api/device/connect-wifi")
    async def connect_wifi(payload: WifiConnectRequest) -> dict[str, Any]:
        try:
            info = await asyncio.to_thread(device_manager.connect_wifi, payload.host, payload.port)
        except (ValueError, AdbCommandError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (DeviceNotReadyError, DeviceDisconnectedError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        current_settings = storage.load_settings()
        updated_settings = current_settings.model_copy(
            update={"wifi_endpoint": info.serial or f"{payload.host.strip()}:{payload.port}"}
        )
        storage.save_settings(updated_settings)

        runner.add_log("INFO", "device", f"Đã kết nối Wi-Fi ADB: {info.serial}")
        runner.emit_device_updated(info)
        return info.model_dump(mode="json")

    @fastapi_app.post("/api/device/disconnect-wifi")
    async def disconnect_wifi(payload: WifiDisconnectRequest) -> dict[str, Any]:
        try:
            await asyncio.to_thread(device_manager.disconnect_wifi, payload.endpoint)
        except (ValueError, AdbCommandError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        current, _ = await asyncio.to_thread(_safe_device_snapshot, device_manager, storage, None)
        runner.add_log("INFO", "device", f"Đã ngắt Wi-Fi ADB: {payload.endpoint}")
        runner.emit_device_updated(current)
        return {
            "status": "ok",
            "endpoint": payload.endpoint,
            "device": current.model_dump(mode="json"),
        }

    @fastapi_app.post("/api/device/tcpip")
    async def enable_tcpip(payload: TcpipRequest) -> dict[str, Any]:
        try:
            message = await asyncio.to_thread(
                device_manager.enable_tcpip, payload.serial, payload.port
            )
        except (ValueError, AdbCommandError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (DeviceNotReadyError, DeviceDisconnectedError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        current, _ = await asyncio.to_thread(
            _safe_device_snapshot, device_manager, storage, payload.serial
        )
        runner.add_log("INFO", "device", f"Đã bật TCP/IP cổng {payload.port}: {message}")
        runner.emit_device_updated(current)
        return {
            "status": "ok",
            "message": message,
            "device": current.model_dump(mode="json"),
        }

    @fastapi_app.post("/api/device/pair")
    async def pair_wifi(payload: PairWifiRequest) -> dict[str, Any]:
        try:
            message = await asyncio.to_thread(
                device_manager.pair_wifi, payload.host, payload.port, payload.code
            )
        except (ValueError, AdbCommandError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (DeviceNotReadyError, DeviceDisconnectedError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        current, _ = await asyncio.to_thread(_safe_device_snapshot, device_manager, storage, None)
        runner.add_log("INFO", "device", f"Ghép nối không dây thành công: {message}")
        runner.emit_device_updated(current)
        return {
            "status": "ok",
            "message": message,
            "device": current.model_dump(mode="json"),
        }

    @fastapi_app.get("/api/device/screenshot")
    async def get_device_screenshot(
        serial: str | None = Query(default=None),
        format: Literal["png", "jpeg"] = Query(default="png"),
        max_width: int = Query(default=540, ge=240, le=1080),
        quality: int = Query(default=75, ge=30, le=95),
    ) -> Response:
        effective_serial = (serial or "").strip() or None
        if effective_serial is None:
            preferred = storage.load_settings().preferred_serial.strip()
            if preferred:
                try:
                    devices = await asyncio.to_thread(device_manager.list_devices)
                    if any(dev.serial == preferred for dev in devices):
                        effective_serial = preferred
                except Exception:
                    pass

        try:
            if format == "jpeg":
                img_bytes = await asyncio.to_thread(
                    device_manager.capture_jpeg_frame,
                    effective_serial,
                    max_width=max_width,
                    quality=quality,
                )
                media_type = "image/jpeg"
            else:
                img_bytes = await asyncio.to_thread(device_manager.capture_screenshot, effective_serial)
                media_type = "image/png"
        except (DeviceNotReadyError, DeviceDisconnectedError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except AdbCommandError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        return Response(
            content=img_bytes,
            media_type=media_type,
            headers={"Cache-Control": "no-store"},
        )

    def _resolve_effective_serial(serial: str | None) -> str | None:
        effective = (serial or "").strip() or None
        if effective is None:
            preferred = storage.load_settings().preferred_serial.strip()
            if preferred:
                try:
                    devices = device_manager.list_devices()
                    if any(dev.serial == preferred for dev in devices):
                        effective = preferred
                except Exception:
                    pass
        return effective

    @fastapi_app.get("/api/device/stream")
    async def stream_device_screen(
        request: Request,
        serial: str | None = Query(default=None),
        fps: float = Query(default=2.5, ge=0.5, le=5.0),
        max_width: int = Query(default=420, ge=240, le=1080),
        quality: int = Query(default=68, ge=30, le=95),
    ) -> StreamingResponse:
        effective_serial = await asyncio.to_thread(_resolve_effective_serial, serial)
        interval = 1.0 / max(0.5, min(5.0, fps))

        async def frame_generator():
            consecutive_errors = 0
            while True:
                if await request.is_disconnected():
                    break
                started = time.monotonic()
                try:
                    jpg = await asyncio.to_thread(
                        device_manager.capture_jpeg_frame,
                        effective_serial,
                        max_width=max_width,
                        quality=quality,
                    )
                    consecutive_errors = 0
                    yield (
                        b"--frame\r\n"
                        b"Content-Type: image/jpeg\r\n"
                        + f"Content-Length: {len(jpg)}\r\n\r\n".encode("ascii")
                        + jpg
                        + b"\r\n"
                    )
                except (DeviceNotReadyError, DeviceDisconnectedError, AdbCommandError, OSError):
                    consecutive_errors += 1
                    if consecutive_errors >= 5:
                        break
                    await asyncio.sleep(0.8)
                    continue
                elapsed = time.monotonic() - started
                wait_for = max(0.05, interval - elapsed)
                await asyncio.sleep(wait_for)

        return StreamingResponse(
            frame_generator(),
            media_type="multipart/x-mixed-replace; boundary=frame",
            headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
        )

    @fastapi_app.post("/api/device/tap")
    async def tap_device(payload: TapRequest) -> dict[str, Any]:
        effective = await asyncio.to_thread(_resolve_effective_serial, payload.serial)
        try:
            x, y = await asyncio.to_thread(
                device_manager.tap_ratio, payload.rx, payload.ry, effective
            )
        except (DeviceNotReadyError, DeviceDisconnectedError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except (AdbCommandError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"status": "ok", "x": x, "y": y}

    @fastapi_app.post("/api/device/swipe")
    async def swipe_device(payload: SwipeRequest) -> dict[str, Any]:
        effective = await asyncio.to_thread(_resolve_effective_serial, payload.serial)
        try:
            coords = await asyncio.to_thread(
                device_manager.swipe_ratio,
                payload.rx1,
                payload.ry1,
                payload.rx2,
                payload.ry2,
                payload.duration_ms,
                effective,
            )
        except (DeviceNotReadyError, DeviceDisconnectedError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except (AdbCommandError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"status": "ok", "coords": list(coords)}

    @fastapi_app.post("/api/device/key")
    async def send_device_key(payload: KeyRequest) -> dict[str, Any]:
        effective = await asyncio.to_thread(_resolve_effective_serial, payload.serial)
        try:
            code = await asyncio.to_thread(device_manager.send_key, payload.key, effective)
        except (DeviceNotReadyError, DeviceDisconnectedError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except (AdbCommandError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"status": "ok", "key": payload.key, "keycode": code}

    @fastapi_app.post("/api/device/open-shopee")
    async def open_shopee_on_device(payload: OpenAppRequest | None = Body(default=None)) -> dict[str, Any]:
        req = payload or OpenAppRequest()
        effective = await asyncio.to_thread(_resolve_effective_serial, req.serial)
        try:
            pkg = await asyncio.to_thread(device_manager.open_app, req.package, effective)
        except (DeviceNotReadyError, DeviceDisconnectedError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except (AdbCommandError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        runner.add_log("INFO", "device", f"Đã mở ứng dụng {pkg} trên điện thoại.")
        return {"status": "ok", "package": pkg}

    @fastapi_app.post("/api/device/clear-gallery")
    async def clear_device_gallery(payload: dict[str, Any] | None = Body(default=None)) -> dict[str, Any]:
        req_serial = (payload or {}).get("serial") if isinstance(payload, dict) else None
        effective = await asyncio.to_thread(_resolve_effective_serial, req_serial)
        try:
            result = await asyncio.to_thread(
                device_manager.clear_gallery_media,
                effective,
                remote_dir=runner._selector_config.remote_video_dir,
            )
        except (DeviceNotReadyError, DeviceDisconnectedError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except (AdbCommandError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        runner.add_log(
            "INFO",
            "clear_gallery",
            f"Đã xóa sạch thư viện ảnh/video trên điện thoại ({result.get('deleted_count', 0)} tệp).",
        )
        return result

    @fastapi_app.get("/api/device/scrcpy")
    async def get_scrcpy_status() -> dict[str, Any]:
        return scrcpy_manager.status()

    @fastapi_app.post("/api/device/scrcpy/start")
    async def start_scrcpy(payload: ScrcpyStartRequest | None = Body(default=None)) -> dict[str, Any]:
        req = payload or ScrcpyStartRequest()
        try:
            target_serial = (req.serial or "").strip()
            if not target_serial:
                effective = await asyncio.to_thread(_resolve_effective_serial, None)
                target_serial = effective or await asyncio.to_thread(
                    device_manager.select_target_serial, ""
                )
            current_settings = storage.load_settings()
            adb_path = Path(current_settings.adb_path) if current_settings.adb_path else DEFAULT_ADB_PATH
            result = await asyncio.to_thread(
                scrcpy_manager.start,
                target_serial,
                max_size=req.max_size,
                max_fps=req.max_fps,
                adb_path=adb_path,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (DeviceNotReadyError, DeviceDisconnectedError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        runner.add_log("INFO", "scrcpy", result.get("message", "Đã mở scrcpy."))
        return result

    @fastapi_app.post("/api/device/scrcpy/stop")
    async def stop_scrcpy() -> dict[str, Any]:
        result = await asyncio.to_thread(scrcpy_manager.stop)
        runner.add_log("INFO", "scrcpy", "Đã đóng cửa sổ scrcpy.")
        return result

    @fastapi_app.post("/api/batch/pick-folder")
    async def pick_local_folder() -> dict[str, str]:
        try:
            selected = await asyncio.to_thread(_open_native_folder_dialog)
        except Exception as exc:
            raise HTTPException(
                status_code=500,
                detail=f"Không thể mở hộp thoại chọn thư mục Windows: {exc}",
            ) from exc
        return {"folder_path": selected}

    @fastapi_app.post("/api/batch/pick-file")
    async def pick_local_video_file() -> dict[str, str]:
        try:
            selected = await asyncio.to_thread(_open_native_video_file_dialog)
        except Exception as exc:
            raise HTTPException(
                status_code=500,
                detail=f"Không thể mở hộp thoại chọn file video Windows: {exc}",
            ) from exc
        return {"video_path": selected}

    @fastapi_app.post("/api/batch/scan-folder")
    async def scan_product_folder(payload: FolderScanRequest) -> dict[str, Any]:
        posted_paths, posted_fps = storage.get_posted_sets(
            include_drafts=payload.include_drafts_as_posted
        )
        queued_paths = storage.get_active_queued_paths()
        try:
            scanned = await asyncio.to_thread(
                scan_video_folder,
                payload.folder_path,
                recursive=payload.recursive,
                posted_paths=posted_paths,
                posted_fingerprints=posted_fps,
                queued_paths=queued_paths,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        eligible = [
            item
            for item in scanned
            if not (payload.skip_already_posted and item.already_posted)
        ]
        captions = generate_batch_captions(
            eligible,
            mode=payload.caption_mode,
            product_name=payload.product_name,
            template=payload.spintax_template,
            caption_lines=payload.caption_lines,
        )
        caption_by_path = {
            f.video_path: captions[idx] for idx, f in enumerate(eligible)
        }
        norm_tags = normalize_hashtags(payload.hashtags)

        preview_items: list[dict[str, Any]] = []
        for entry in scanned:
            selected = not (
                (payload.skip_already_posted and entry.already_posted)
                or entry.already_queued
            )
            preview_items.append(
                {
                    **entry.model_dump(mode="json"),
                    "selected": selected,
                    "caption": caption_by_path.get(entry.video_path, entry.suggested_title),
                    "hashtags": norm_tags,
                }
            )

        return {
            "folder_path": str(Path(payload.folder_path.strip().strip('"').strip("'")).expanduser().resolve()),
            "total_found": len(scanned),
            "already_posted_count": sum(1 for item in scanned if item.already_posted),
            "already_queued_count": sum(1 for item in scanned if item.already_queued),
            "ready_count": sum(1 for item in preview_items if item["selected"]),
            "items": preview_items,
        }

    @fastapi_app.post("/api/batch/enqueue")
    async def enqueue_batch_items(payload: BatchEnqueueRequest) -> dict[str, Any]:
        shared_tags = normalize_hashtags(payload.hashtags)
        create_payloads: list[QueueItemCreate] = []
        for entry in payload.items:
            tags = (
                normalize_hashtags(entry.hashtags)
                if entry.hashtags is not None
                else shared_tags
            )
            create_payloads.append(
                QueueItemCreate(
                    title=entry.title,
                    video_source=VideoSourceType.LOCAL_PATH,
                    video_path=entry.video_path,
                    caption=entry.caption,
                    hashtags=tags,
                    product=payload.product,
                    publish_mode=payload.publish_mode,
                )
            )

        try:
            added = storage.add_items_bulk(create_payloads)
        except (InvalidVideoFileError, StorageError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if (
            payload.delay_between_videos_min is not None
            or payload.delay_between_videos_max is not None
        ):
            cur_settings = storage.load_settings()
            new_min = (
                payload.delay_between_videos_min
                if payload.delay_between_videos_min is not None
                else cur_settings.delay_between_videos_min
            )
            new_max = (
                payload.delay_between_videos_max
                if payload.delay_between_videos_max is not None
                else max(new_min, cur_settings.delay_between_videos_max)
            )
            storage.save_settings(
                cur_settings.model_copy(
                    update={
                        "delay_between_videos_min": new_min,
                        "delay_between_videos_max": max(new_min, new_max),
                    }
                )
            )

        runner.add_log(
            "INFO",
            "batch",
            f"Đã thêm hàng loạt {len(added)} video vào hàng đợi ({payload.publish_mode.value}).",
        )
        runner.emit_queue_updated()
        return {
            "added_count": len(added),
            "items": [item.model_dump(mode="json") for item in added],
        }

    @fastapi_app.get("/api/history/posted")
    async def get_posted_history() -> dict[str, Any]:
        history = storage.load_posted_history()
        return {"count": len(history), "items": history}

    @fastapi_app.delete("/api/history/posted")
    async def clear_posted_history() -> dict[str, Any]:
        storage.clear_posted_history()
        runner.add_log("INFO", "history", "Đã xóa lịch sử chống đăng trùng video.")
        return {"status": "ok"}

    @fastapi_app.post("/api/selectors/reload")
    async def reload_selectors() -> dict[str, Any]:
        fresh = load_selector_config()
        fastapi_app.state.selector_config = fresh
        runner._selector_config = fresh
        runner.add_log("INFO", "selectors", "Đã tải lại cấu hình selector Shopee từ config/shopee_selectors.json.")
        return {"status": "ok", "steps": len(fresh.steps)}

    @fastapi_app.get("/api/queue")
    async def get_queue() -> dict[str, Any]:
        items = storage.list_items()
        state = runner.get_runner_state()
        return {
            "items": [item.model_dump(mode="json") for item in items],
            "runner": state.model_dump(mode="json"),
        }

    @fastapi_app.post("/api/queue")
    async def add_queue_item(payload: QueueItemCreate) -> dict[str, Any]:
        try:
            item = storage.add_item(payload)
        except InvalidVideoFileError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (StorageError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        runner.add_log("INFO", "queue", f"Đã thêm video '{item.title}' vào hàng đợi.", item_id=item.id)
        runner.emit_queue_updated()
        return item.model_dump(mode="json")

    @fastapi_app.post("/api/upload")
    async def upload_video(file: UploadFile = File(...)) -> dict[str, str]:
        try:
            dest_path, original_filename = await storage.save_upload_file(
                file.filename or "",
                file,
            )
        except InvalidVideoFileError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            await file.close()

        return {
            "video_source": VideoSourceType.UPLOADED.value,
            "video_path": str(dest_path),
            "original_filename": original_filename,
        }

    @fastapi_app.patch("/api/queue/{item_id}")
    async def update_queue_item(item_id: str, payload: QueueItemUpdate) -> dict[str, Any]:
        try:
            updated = storage.update_item(item_id, payload)
        except ItemNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ItemRunningError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (StorageError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        runner.add_log("INFO", "queue", f"Đã cập nhật mục '{updated.title}'.", item_id=updated.id)
        runner.emit_queue_updated()
        return updated.model_dump(mode="json")

    @fastapi_app.post("/api/queue/{item_id}/retry")
    async def retry_queue_item(item_id: str) -> dict[str, Any]:
        try:
            updated = storage.retry_item(item_id)
        except ItemNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ItemRunningError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        runner.add_log("INFO", "queue", f"Đặt lại trạng thái chờ cho '{updated.title}'.", item_id=updated.id)
        runner.emit_queue_updated()
        return updated.model_dump(mode="json")

    @fastapi_app.post("/api/queue/reorder")
    async def reorder_queue(payload: ReorderRequest) -> dict[str, Any]:
        try:
            reordered = storage.reorder_items(payload.item_ids)
        except InvalidReorderError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        runner.emit_queue_updated()
        return {
            "items": [item.model_dump(mode="json") for item in reordered],
        }

    @fastapi_app.delete("/api/queue")
    async def clear_queue_bulk(
        scope: Literal["all", "completed", "failed"] = Query(default="completed"),
    ) -> dict[str, Any]:
        """Bulk-remove non-running queue items in a single request (fast for remote agents)."""
        removed = 0
        for item in list(storage.list_items()):
            if item.status == TaskStatus.RUNNING:
                continue
            if scope == "completed" and item.status != TaskStatus.COMPLETED:
                continue
            if scope == "failed" and item.status not in (TaskStatus.FAILED, TaskStatus.CANCELLED):
                continue
            try:
                storage.delete_item(item.id)
                removed += 1
            except (ItemNotFoundError, ItemRunningError):
                continue

        if removed > 0:
            runner.add_log("INFO", "queue", f"Đã xóa hàng loạt {removed} mục ({scope}) khỏi hàng đợi.")
            runner.emit_queue_updated()
        return {"status": "ok", "scope": scope, "removed": removed}

    @fastapi_app.delete("/api/queue/{item_id}")
    async def delete_queue_item(item_id: str) -> dict[str, Any]:
        try:
            deleted = storage.delete_item(item_id)
        except ItemNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ItemRunningError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        runner.add_log("INFO", "queue", f"Đã xóa video '{deleted.title}' khỏi hàng đợi.", item_id=deleted.id)
        runner.emit_queue_updated()
        return {"deleted": deleted.model_dump(mode="json")}

    @fastapi_app.post("/api/runner/start")
    async def start_runner(payload: RunnerStartRequest | None = Body(default=None)) -> dict[str, Any]:
        try:
            if payload is not None and payload.item_id:
                state = await runner.run_single(payload.item_id)
            else:
                state = await runner.start_all()
        except ItemNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RunnerAlreadyRunningError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        return state.model_dump(mode="json")

    @fastapi_app.post("/api/runner/pause")
    async def pause_runner() -> dict[str, Any]:
        state = await runner.pause()
        return state.model_dump(mode="json")

    @fastapi_app.post("/api/runner/stop")
    async def stop_runner() -> dict[str, Any]:
        state = await runner.stop()
        return state.model_dump(mode="json")

    @fastapi_app.get("/api/settings")
    async def get_settings() -> dict[str, Any]:
        return storage.load_settings().model_dump(mode="json")

    @fastapi_app.put("/api/settings")
    async def update_settings(payload: AppSettings) -> dict[str, Any]:
        saved = storage.save_settings(payload)
        if saved.adb_path:
            with suppress(FileNotFoundError):
                ensure_adb_env(saved.adb_path)
        runner.add_log("INFO", "settings", "Đã lưu cấu hình vận hành.")
        return saved.model_dump(mode="json")

    @fastapi_app.get("/api/logs")
    async def get_logs(limit: int = Query(default=200, ge=1, le=500)) -> dict[str, Any]:
        entries = runner.get_logs(limit=limit)
        return {"logs": [entry.model_dump(mode="json") for entry in entries]}

    @fastapi_app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket) -> None:
        await websocket.accept()
        event_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=512)

        def on_event(event: dict[str, Any]) -> None:
            if event_queue.full():
                with suppress(asyncio.QueueEmpty):
                    event_queue.get_nowait()
            with suppress(asyncio.QueueFull):
                event_queue.put_nowait(event)

        runner.subscribe(on_event)
        receiver_task: asyncio.Task[str] | None = None
        try:
            current_device, devices = await asyncio.to_thread(
                _safe_device_snapshot, device_manager, storage, None
            )
            snapshot = {
                "type": "snapshot",
                "device": current_device.model_dump(mode="json"),
                "devices": [item.model_dump(mode="json") for item in devices],
                "runner": runner.get_runner_state().model_dump(mode="json"),
                "items": [item.model_dump(mode="json") for item in storage.list_items()],
                "logs": [entry.model_dump(mode="json") for entry in runner.get_logs()],
            }
            await websocket.send_json(snapshot)

            async def _drain_client_messages() -> str:
                while True:
                    await websocket.receive_text()

            receiver_task = asyncio.create_task(_drain_client_messages())
            while True:
                queue_task = asyncio.create_task(event_queue.get())
                done, _ = await asyncio.wait(
                    {receiver_task, queue_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if receiver_task in done:
                    queue_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await queue_task
                    # Propagate WebSocketDisconnect / exit cleanly
                    receiver_task.result()
                    break

                event = queue_task.result()
                await websocket.send_json(event)
        except WebSocketDisconnect:
            pass
        finally:
            runner.unsubscribe(on_event)
            if receiver_task is not None and not receiver_task.done():
                receiver_task.cancel()
                with suppress(asyncio.CancelledError, WebSocketDisconnect, Exception):
                    await receiver_task

    return fastapi_app


app = create_app()
