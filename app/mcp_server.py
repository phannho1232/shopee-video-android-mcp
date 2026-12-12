"""Standard Model Context Protocol (MCP) Server for Shopee Video Android Control Center.

Allows ANY MCP-compatible AI agent (Antigravity, Claude Desktop, Claude Code, Cursor,
Windsurf, OpenAI Codex, custom orchestrators) to control a real Android phone over USB
or Wi-Fi ADB to scan video folders, enqueue videos with unique captions & Shop/Affiliate/
Liked/Link product attachments, inspect live screenshots, launch 60 FPS scrcpy, and run
Shopee Video uploads with safe CAPTCHA auto-pause.

Transports:
  - STDIO (default): `python -m app.mcp_server`
  - Streamable HTTP: `python -m app.mcp_server --transport streamable-http --host 127.0.0.1 --port 8766`

Automatically coordinates with the running local Web UI server (`http://127.0.0.1:8000`)
so every action performed by an external agent syncs live to the dashboard; falls back
cleanly to direct local ADB/storage mode when the Web UI server is not running.
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import logging
import os
import re
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Literal
from uuid import uuid4

import requests
import uvicorn
from mcp.server.mcpserver import Image as McpImage, MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse

from app.adb.device_manager import DeviceManager
from app.adb.interfaces import AdbBackend
from app.adb.real_backend import RealAdbBackend
from app.adb.scrcpy_manager import ScrcpyManager
from app.batch import SHOPEE_CAPTION_MAX_CHARS, scan_video_folder
from app.config import (
    DEFAULT_ADB_PATH,
    DEFAULT_DATA_DIR,
    DEFAULT_SELECTORS_PATH,
    SelectorConfig,
    ensure_adb_env,
    load_selector_config,
)
from app.models import (
    AppSettings,
    ProductAttachment,
    ProductSourceType,
    PublishMode,
    QueueItemCreate,
    QueueItemUpdate,
    TaskStatus,
    VideoSourceType,
    format_full_caption,
    normalize_hashtags,
)
from app.pipeline import (
    ProductMeta,
    collect_flow_videos,
    init_project,
    list_projects,
    load_product_meta,
    load_project_state,
    probe_video_file,
    save_product_meta,
    save_project_state,
    validate_and_save_plan,
)
from app.queue_runner import QueueRunner
from app.storage import LocalStorage

# CRITICAL for STDIO transport: send all logging strictly to stderr, never stdout.
logging.basicConfig(
    level=logging.WARNING,
    stream=sys.stderr,
    format="[shopee-mcp] %(levelname)s %(name)s: %(message)s",
)
_LOGGER = logging.getLogger("shopee_video_mcp")

DEFAULT_SERVER_URL = "http://127.0.0.1:8000"


class _ShopeeMcpContext:
    """Runtime adapter bridging either the live local FastAPI Web UI or direct local storage/ADB."""

    def __init__(
        self,
        *,
        server_url: str = DEFAULT_SERVER_URL,
        use_live_server: bool = True,
        data_dir: Path | str = DEFAULT_DATA_DIR,
        backend: AdbBackend | None = None,
        selector_config: SelectorConfig | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.server_url = server_url.rstrip("/")
        self.use_live_server = use_live_server
        self.data_dir = Path(data_dir).resolve()
        self.projects_root = self.data_dir / "projects"
        self.screenshots_dir = self.data_dir / "screenshots"
        self.storage = LocalStorage(self.data_dir)
        self._sleep = sleep_fn
        self._selector_config = selector_config

        if backend is None:
            settings = self.storage.load_settings()
            adb_path = Path(settings.adb_path) if settings.adb_path else DEFAULT_ADB_PATH
            try:
                ensure_adb_env(adb_path)
            except FileNotFoundError:
                pass
            resolved_backend: AdbBackend = RealAdbBackend(adb_path=adb_path)
            self._adb_path = adb_path
        else:
            resolved_backend = backend
            self._adb_path = DEFAULT_ADB_PATH

        self.device_manager = DeviceManager(resolved_backend, sleep_fn=sleep_fn)
        self.scrcpy_manager = ScrcpyManager(adb_path=self._adb_path)
        self._direct_runner: QueueRunner | None = None
        self._http = requests.Session()
        self._alive_cache: tuple[float, bool] | None = None

    def get_selector_config(self, *, reload: bool = False) -> SelectorConfig:
        if reload or self._selector_config is None:
            self._selector_config = load_selector_config()
        return self._selector_config

    def get_direct_runner(self) -> QueueRunner:
        if self._direct_runner is None:
            self._direct_runner = QueueRunner(
                storage=self.storage,
                device_manager=self.device_manager,
                selector_config=self.get_selector_config(),
                sleep_fn=self._sleep,
            )
        return self._direct_runner

    def server_alive(self, timeout: float = 1.2, *, force: bool = False) -> bool:
        if not self.use_live_server or not self.server_url:
            return False
        now = time.monotonic()
        if not force and self._alive_cache is not None:
            cached_at, cached_ok = self._alive_cache
            ttl = 10.0 if cached_ok else 3.0
            if now - cached_at < ttl:
                return cached_ok
        try:
            resp = self._http.get(f"{self.server_url}/api/health", timeout=timeout)
            ok = resp.status_code == 200
        except Exception:
            ok = False
        self._alive_cache = (now, ok)
        return ok

    def api(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        params: dict[str, Any] | None = None,
        timeout: float = 30.0,
    ) -> Any:
        url = f"{self.server_url}{path}"
        try:
            resp = self._http.request(method, url, json=json_body, params=params, timeout=timeout)
        except requests.RequestException:
            self._alive_cache = None
            raise
        if resp.status_code >= 400:
            try:
                detail = resp.json().get("detail", resp.text)
            except Exception:
                detail = resp.text
            raise RuntimeError(f"HTTP {resp.status_code} {path}: {detail}")
        ctype = resp.headers.get("content-type", "")
        if "application/json" in ctype:
            return resp.json()
        return resp.content


def _json_str(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


def create_mcp_server(
    *,
    server_url: str | None = None,
    use_live_server: bool = True,
    data_dir: Path | str | None = None,
    backend: AdbBackend | None = None,
    selector_config: SelectorConfig | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> MCPServer:
    """Construct and register all Shopee Video Android MCP tools, resources, and prompts."""
    resolved_server_url = (
        server_url
        if server_url is not None
        else os.environ.get("SHOPEE_SERVER_URL", DEFAULT_SERVER_URL)
    )
    resolved_data_dir = (
        Path(data_dir)
        if data_dir is not None
        else Path(os.environ.get("SHOPEE_DATA_DIR", str(DEFAULT_DATA_DIR)))
    )

    ctx = _ShopeeMcpContext(
        server_url=resolved_server_url,
        use_live_server=use_live_server,
        data_dir=resolved_data_dir,
        backend=backend,
        selector_config=selector_config,
        sleep_fn=sleep_fn,
    )

    mcp = MCPServer(
        name="shopee-video-android",
        title="Shopee Video Android Control Center",
        version="1.2.0",
        instructions=(
            "Control a real Android phone over USB/Wi-Fi ADB to automatically upload and post "
            "Shopee Videos (com.shopee.vn). Fast workflow for remote agents (minimize round-trips!): "
            "1) Call shopee_status ONCE — it already returns device, runner, queue items, settings, "
            "recent_logs, scrcpy, and Windows folder paths in a single call (do NOT call queue/settings/logs separately). "
            "2) Call shopee_scan_folder (or shopee_download_video for remote URLs) to prepare videos. "
            "3) Write unique Vietnamese captions + hashtags per video (combined length <= 150 chars). "
            "4) Call shopee_batch_enqueue ONCE for the whole batch attaching the product via "
            "'link' (uses Shopee's top-right 🔗 Link Icon -> Nhập -> Chọn tất cả -> Thêm(1)), 'liked' (Đã thích ❤️), "
            "'shop', 'affiliate', or 'none'. Use shopee_queue_manage(action='clear_all'|'clear_completed'|'clear_failed') "
            "instead of deleting items one-by-one. "
            "5) Call shopee_run_queue(wait=False) (or wait=True) so the Windows host runs all UI steps locally at 0ms latency — "
            "avoid manually tapping step-by-step via shopee_screen_control unless debugging. "
            "NEVER attempt to solve or bypass a Shopee CAPTCHA: if captcha_paused=true is returned, stop and ask the user."
        ),
        log_level="WARNING",
    )

    # Expose context for testing / introspection
    mcp._shopee_ctx = ctx  # type: ignore[attr-defined]

    # ------------------------------------------------------------------
    # A. Android Device & Screen Control Tools
    # ------------------------------------------------------------------

    @mcp.tool()
    def shopee_status(log_limit: int = 10) -> dict[str, Any]:
        """Get full all-in-one snapshot in 1 call: device, queue items, runner, settings, recent logs, scrcpy, and paths."""
        paths = {
            "data_dir": str(ctx.data_dir),
            "uploads_dir": str(ctx.data_dir / "uploads"),
            "projects_dir": str(ctx.projects_root),
        }
        clamped_logs = max(0, min(100, int(log_limit)))
        if ctx.server_alive():
            snap = ctx.api("GET", "/api/snapshot", params={"log_limit": clamped_logs})
            return {
                "mode": "live_webui_server",
                "server_url": ctx.server_url,
                "health": snap.get("health"),
                "device": snap.get("device"),
                "devices": snap.get("devices", []),
                "runner": snap.get("runner"),
                "items": snap.get("items", []),
                "settings": snap.get("settings"),
                "recent_logs": snap.get("recent_logs", []),
                "scrcpy": snap.get("scrcpy"),
                "paths": paths,
            }

        settings = ctx.storage.load_settings()
        current = ctx.device_manager.get_status(settings.preferred_serial or None)
        devices = ctx.device_manager.list_devices()
        runner_state = (
            ctx._direct_runner.get_runner_state()
            if ctx._direct_runner is not None
            else ctx.storage.build_runner_counts()
        )
        logs = (
            [e.model_dump(mode="json") for e in ctx._direct_runner.get_logs(clamped_logs)]
            if (ctx._direct_runner is not None and clamped_logs > 0)
            else []
        )
        return {
            "mode": "direct_local",
            "server_url": ctx.server_url,
            "server_running": False,
            "device": current.model_dump(mode="json"),
            "devices": [d.model_dump(mode="json") for d in devices],
            "runner": runner_state.model_dump(mode="json"),
            "items": [i.model_dump(mode="json") for i in ctx.storage.list_items()],
            "settings": settings.model_dump(mode="json"),
            "recent_logs": logs,
            "scrcpy": ctx.scrcpy_manager.status(),
            "paths": paths,
        }

    @mcp.tool()
    def shopee_list_devices() -> dict[str, Any]:
        """List all Android devices currently visible over USB or Wi-Fi ADB."""
        if ctx.server_alive():
            return ctx.api("GET", "/api/device")
        settings = ctx.storage.load_settings()
        return {
            "device": ctx.device_manager.get_status(settings.preferred_serial or None).model_dump(mode="json"),
            "devices": [d.model_dump(mode="json") for d in ctx.device_manager.list_devices()],
        }

    @mcp.tool()
    def shopee_connect_wifi(host: str, port: int = 5555) -> dict[str, Any]:
        """Connect to an Android phone over Wi-Fi ADB (e.g. host='192.168.1.50', port=5555)."""
        if ctx.server_alive():
            return ctx.api("POST", "/api/device/connect-wifi", json_body={"host": host, "port": port})
        info = ctx.device_manager.connect_wifi(host, port)
        return info.model_dump(mode="json")

    @mcp.tool()
    def shopee_enable_tcpip(serial: str = "", port: int = 5555) -> dict[str, Any]:
        """Enable TCP/IP wireless ADB mode on a USB-connected Android phone so the USB cable can be unplugged."""
        if ctx.server_alive():
            return ctx.api(
                "POST",
                "/api/device/tcpip",
                json_body={"serial": serial or None, "port": port},
            )
        msg = ctx.device_manager.enable_tcpip(serial or None, port=port)
        return {"status": "ok", "message": msg}

    @mcp.tool()
    def shopee_open_app(package: str = "com.shopee.vn", serial: str = "") -> dict[str, Any]:
        """Wake the Android screen and bring Shopee (default com.shopee.vn) to the foreground."""
        if ctx.server_alive():
            return ctx.api(
                "POST",
                "/api/device/open-shopee",
                json_body={"package": package, "serial": serial or None},
            )
        pkg = ctx.device_manager.open_app(package=package, serial=serial or None)
        return {"status": "ok", "package": pkg}

    @mcp.tool()
    def shopee_clear_gallery(serial: str = "") -> dict[str, Any]:
        """Delete all existing videos/photos from the Android phone gallery and purge MediaStore.

        Ensures Shopee's Gallery ('Bộ sưu tập') is completely empty so only the next pushed video appears.
        """
        if ctx.server_alive():
            return ctx.api(
                "POST",
                "/api/device/clear-gallery",
                json_body={"serial": serial or None},
            )
        cfg = ctx.get_selector_config()
        return ctx.device_manager.clear_gallery_media(
            serial=serial or None,
            remote_dir=cfg.remote_video_dir,
        )

    @mcp.tool(structured_output=False)
    def shopee_screenshot(
        save_path: str = "",
        serial: str = "",
        return_image: bool = True,
        image_format: Literal["jpeg", "png"] = "jpeg",
        max_width: int = 540,
        quality: int = 75,
    ) -> list[Any]:
        """Capture a live screenshot of the connected Android phone (fast compact JPEG by default).

        Defaults to downscaled JPEG (540px, ~45 KB — ~40x smaller than raw 1.8 MB PNG) so remote
        agents over HTTPS tunnels receive the image nearly instantaneously. Set image_format='png'
        for lossless full resolution.
        """
        clamped_w = max(240, min(1080, int(max_width)))
        clamped_q = max(30, min(95, int(quality)))
        if ctx.server_alive():
            params: dict[str, Any] = {
                "format": image_format,
                "max_width": clamped_w,
                "quality": clamped_q,
            }
            if serial:
                params["serial"] = serial
            img_bytes = ctx.api("GET", "/api/device/screenshot", params=params)
        else:
            if image_format == "jpeg":
                img_bytes = ctx.device_manager.capture_jpeg_frame(
                    serial=serial or None,
                    max_width=clamped_w,
                    quality=clamped_q,
                )
            else:
                img_bytes = ctx.device_manager.capture_screenshot(serial=serial or None)

        ext = ".jpg" if image_format == "jpeg" else ".png"
        target_path = (
            Path(save_path).expanduser().resolve()
            if save_path.strip()
            else (ctx.screenshots_dir / f"mcp_screen{ext}").resolve()
        )
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_bytes(img_bytes)

        meta = {
            "status": "ok",
            "path": str(target_path),
            "format": image_format,
            "bytes": len(img_bytes),
        }
        if return_image:
            return [_json_str(meta), McpImage(data=img_bytes, format=image_format)]
        return [_json_str(meta)]

    @mcp.tool()
    def shopee_screen_control(
        action: Literal["tap", "swipe", "key"],
        rx: float = 0.5,
        ry: float = 0.5,
        rx2: float = 0.5,
        ry2: float = 0.5,
        duration_ms: int = 280,
        key: str = "",
        serial: str = "",
    ) -> dict[str, Any]:
        """Directly tap, swipe (normalized 0.0..1.0 coordinates), or press a key (back/home/recents/enter/wakeup)."""
        target_serial = serial or None
        if action == "tap":
            if ctx.server_alive():
                return ctx.api("POST", "/api/device/tap", json_body={"rx": rx, "ry": ry, "serial": target_serial})
            x, y = ctx.device_manager.tap_ratio(rx, ry, serial=target_serial)
            return {"status": "ok", "x": x, "y": y}

        if action == "swipe":
            if ctx.server_alive():
                return ctx.api(
                    "POST",
                    "/api/device/swipe",
                    json_body={
                        "rx1": rx,
                        "ry1": ry,
                        "rx2": rx2,
                        "ry2": ry2,
                        "duration_ms": duration_ms,
                        "serial": target_serial,
                    },
                )
            coords = ctx.device_manager.swipe_ratio(rx, ry, rx2, ry2, duration_ms=duration_ms, serial=target_serial)
            return {"status": "ok", "coords": list(coords)}

        if action == "key":
            if not key.strip():
                raise ValueError("key is required when action='key' (e.g. 'back', 'home', 'recents', 'enter', 'wakeup').")
            if ctx.server_alive():
                return ctx.api("POST", "/api/device/key", json_body={"key": key, "serial": target_serial})
            code = ctx.device_manager.send_key(key, serial=target_serial)
            return {"status": "ok", "key": key, "keycode": code}

        raise ValueError(f"Unsupported action: {action!r}")

    @mcp.tool()
    def shopee_scrcpy(
        action: Literal["status", "start", "stop"] = "status",
        serial: str = "",
        max_fps: int = 60,
        max_size: int = 1024,
    ) -> dict[str, Any]:
        """Check, start, or stop the 60 FPS scrcpy live mirror desktop window (shares project adb.exe)."""
        if ctx.server_alive():
            if action == "status":
                return ctx.api("GET", "/api/device/scrcpy")
            if action == "start":
                return ctx.api(
                    "POST",
                    "/api/device/scrcpy/start",
                    json_body={"serial": serial or None, "max_fps": max_fps, "max_size": max_size},
                )
            return ctx.api("POST", "/api/device/scrcpy/stop")

        if action == "status":
            return ctx.scrcpy_manager.status()
        if action == "start":
            target = serial or ctx.device_manager.select_target_serial(ctx.storage.load_settings().preferred_serial)
            return ctx.scrcpy_manager.start(target, max_fps=max_fps, max_size=max_size)
        return ctx.scrcpy_manager.stop()

    # ------------------------------------------------------------------
    # B. Folder Scanning, Queue & Product Attachment Tools
    # ------------------------------------------------------------------

    @mcp.tool()
    def shopee_scan_folder(
        folder_path: str = "",
        recursive: bool = False,
        skip_already_posted: bool = True,
        include_drafts_as_posted: bool = False,
        product_name: str = "",
    ) -> dict[str, Any]:
        """Scan a local PC product folder for valid video files, flagging already-posted and already-queued items.

        If folder_path is omitted, scans the default Windows uploads folder (`data/uploads`).
        """
        if not folder_path.strip():
            default_uploads = (ctx.data_dir / "uploads").resolve()
            default_uploads.mkdir(parents=True, exist_ok=True)
            folder_path = str(default_uploads)

        if ctx.server_alive():
            return ctx.api(
                "POST",
                "/api/batch/scan-folder",
                json_body={
                    "folder_path": folder_path,
                    "recursive": recursive,
                    "skip_already_posted": skip_already_posted,
                    "include_drafts_as_posted": include_drafts_as_posted,
                    "caption_mode": "filename",
                    "product_name": product_name,
                },
            )

        posted_paths, posted_fps = ctx.storage.get_posted_sets(include_drafts=include_drafts_as_posted)
        queued_paths = ctx.storage.get_active_queued_paths()
        scanned = scan_video_folder(
            folder_path,
            recursive=recursive,
            posted_paths=posted_paths,
            posted_fingerprints=posted_fps,
            queued_paths=queued_paths,
        )
        items = []
        for entry in scanned:
            selected = not ((skip_already_posted and entry.already_posted) or entry.already_queued)
            items.append({**entry.model_dump(mode="json"), "selected": selected})
        return {
            "folder_path": str(Path(folder_path.strip().strip('"').strip("'")).expanduser().resolve()),
            "total_found": len(scanned),
            "already_posted_count": sum(1 for i in scanned if i.already_posted),
            "already_queued_count": sum(1 for i in scanned if i.already_queued),
            "ready_count": sum(1 for i in items if i["selected"]),
            "items": items,
        }

    @mcp.tool()
    def shopee_download_video(
        url: str,
        filename: str = "",
        enqueue: bool = False,
        caption: str = "",
        hashtags: list[str] | str = "",
        product_mode: Literal["none", "shop", "affiliate", "liked", "link"] = "none",
        product_url: str = "",
        product_query: str = "",
        item_index: int = 0,
        publish_mode: Literal["draft", "publish"] = "draft",
        title: str = "",
    ) -> dict[str, Any]:
        """Download a video file from an HTTP/HTTPS URL onto this Windows PC (`data/uploads/`) for remote agents.

        Useful when the calling agent runs on another machine (e.g. a remote Linux server) and needs
        to transfer a video onto this Windows host before queueing/posting to Shopee on Android.
        Set `enqueue=True` to immediately add the downloaded video into the Shopee upload queue.
        """
        parsed = urllib.parse.urlparse(url.strip())
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            raise ValueError("URL không hợp lệ: chỉ hỗ trợ đường dẫn http:// hoặc https://.")

        allowed_exts = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}
        raw_name = filename.strip() or Path(urllib.parse.unquote(parsed.path)).name or f"remote_{uuid4().hex[:8]}.mp4"
        safe_stem = re.sub(r"[^a-zA-Z0-9._-]+", "_", Path(raw_name).stem).strip("._") or f"remote_{uuid4().hex[:8]}"
        ext = Path(raw_name).suffix.lower()
        if ext not in allowed_exts:
            ext = ".mp4"

        uploads_dir = (ctx.data_dir / "uploads").resolve()
        uploads_dir.mkdir(parents=True, exist_ok=True)
        target = uploads_dir / f"{safe_stem}{ext}"
        if target.exists():
            target = uploads_dir / f"{safe_stem}_{uuid4().hex[:6]}{ext}"

        max_bytes = 300 * 1024 * 1024  # 300 MB safety guard
        tmp_path = target.with_suffix(target.suffix + ".part")
        total_bytes = 0
        try:
            with requests.get(url.strip(), stream=True, timeout=(15, 180)) as resp:
                resp.raise_for_status()
                with tmp_path.open("wb") as fh:
                    for chunk in resp.iter_content(chunk_size=256 * 1024):
                        if not chunk:
                            continue
                        total_bytes += len(chunk)
                        if total_bytes > max_bytes:
                            raise ValueError("Video vượt quá giới hạn tối đa 300 MB.")
                        fh.write(chunk)
            if total_bytes == 0:
                raise ValueError("File tải về bị rỗng (0 bytes).")
            tmp_path.replace(target)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise

        probe: dict[str, Any] = {}
        try:
            probe = probe_video_file(target)
        except Exception:
            probe = {}

        result: dict[str, Any] = {
            "status": "ok",
            "video_path": str(target),
            "file_name": target.name,
            "size_bytes": total_bytes,
            "probe": probe,
        }
        if enqueue:
            enq = shopee_add_video(
                video_path=str(target),
                caption=caption,
                hashtags=hashtags,
                product_mode=product_mode,
                product_url=product_url,
                product_query=product_query,
                item_index=item_index,
                publish_mode=publish_mode,
                title=title or target.stem,
            )
            result["queued"] = enq
        return result

    @mcp.tool()
    def shopee_add_video(
        video_path: str,
        caption: str = "",
        hashtags: list[str] | str = "",
        product_mode: Literal["none", "shop", "affiliate", "liked", "link"] = "none",
        product_url: str = "",
        product_query: str = "",
        item_index: int = 0,
        publish_mode: Literal["draft", "publish"] = "draft",
        title: str = "",
    ) -> dict[str, Any]:
        """Add a single PC video to the Shopee upload queue.

        Note: Shopee Video caps (caption + hashtags) at 150 characters.
        Use product_mode='liked' (item_index=0) for the most recently liked ❤️ Extra-commission product,
        or product_mode='link' with product_url='https://shopee.vn/...'.
        """
        norm_tags = normalize_hashtags(hashtags)
        full_len = len(format_full_caption(caption, norm_tags))
        warning = (
            f"Tổng caption + hashtag dài {full_len} ký tự (vượt giới hạn {SHOPEE_CAPTION_MAX_CHARS} ký tự của Shopee)."
            if full_len > SHOPEE_CAPTION_MAX_CHARS
            else ""
        )
        product = ProductAttachment(
            mode=ProductSourceType(product_mode),
            query=product_query,
            product_url=product_url,
            item_index=item_index,
        )
        payload = QueueItemCreate(
            title=title,
            video_source=VideoSourceType.LOCAL_PATH,
            video_path=video_path,
            caption=caption,
            hashtags=norm_tags,
            product=product,
            publish_mode=PublishMode(publish_mode),
        )
        if ctx.server_alive():
            item_data = ctx.api("POST", "/api/queue", json_body=payload.model_dump(mode="json"))
        else:
            item_data = ctx.storage.add_item(payload).model_dump(mode="json")

        return {
            "item": item_data,
            "caption_total_chars": full_len,
            "warning": warning,
        }

    @mcp.tool()
    def shopee_batch_enqueue(
        items: list[dict[str, Any]],
        product_mode: Literal["none", "shop", "affiliate", "liked", "link"] = "none",
        product_url: str = "",
        product_query: str = "",
        item_index: int = 0,
        publish_mode: Literal["draft", "publish"] = "draft",
        shared_hashtags: list[str] | str = "",
        delay_min: int | None = None,
        delay_max: int | None = None,
    ) -> dict[str, Any]:
        """Atomically enqueue multiple product videos with agent-authored captions, shared product link/cart, and safe delays.

        Each entry in `items` must be a dict containing:
          - `video_path` (required): full path to the .mp4/.mov video on PC
          - `caption` (optional): unique Vietnamese caption for that video
          - `title` (optional): display title in queue
          - `hashtags` (optional): per-video hashtags overriding `shared_hashtags`
        """
        if not items:
            raise ValueError("items list must not be empty")

        shared_tags = normalize_hashtags(shared_hashtags)
        product = ProductAttachment(
            mode=ProductSourceType(product_mode),
            query=product_query,
            product_url=product_url,
            item_index=item_index,
        )
        pub_mode = PublishMode(publish_mode)

        warnings: list[str] = []
        normalized_entries: list[dict[str, Any]] = []
        for idx, raw in enumerate(items, start=1):
            vp = str(raw.get("video_path") or "").strip()
            if not vp:
                raise ValueError(f"items[{idx - 1}] missing required 'video_path'")
            cap = str(raw.get("caption") or "")
            item_tags = (
                normalize_hashtags(raw["hashtags"])
                if "hashtags" in raw and raw["hashtags"] is not None
                else shared_tags
            )
            total_len = len(format_full_caption(cap, item_tags))
            if total_len > SHOPEE_CAPTION_MAX_CHARS:
                warnings.append(
                    f"Item #{idx} ({Path(vp).name}): caption + hashtags = {total_len} chars (> {SHOPEE_CAPTION_MAX_CHARS})."
                )
            normalized_entries.append(
                {
                    "video_path": vp,
                    "title": str(raw.get("title") or ""),
                    "caption": cap,
                    "hashtags": item_tags,
                }
            )

        if ctx.server_alive():
            body: dict[str, Any] = {
                "items": normalized_entries,
                "hashtags": shared_tags,
                "product": product.model_dump(mode="json"),
                "publish_mode": pub_mode.value,
            }
            if delay_min is not None:
                body["delay_between_videos_min"] = delay_min
            if delay_max is not None:
                body["delay_between_videos_max"] = delay_max
            res = ctx.api("POST", "/api/batch/enqueue", json_body=body)
            return {**res, "warnings": warnings}

        create_payloads = [
            QueueItemCreate(
                title=e["title"],
                video_source=VideoSourceType.LOCAL_PATH,
                video_path=e["video_path"],
                caption=e["caption"],
                hashtags=e["hashtags"],
                product=product,
                publish_mode=pub_mode,
            )
            for e in normalized_entries
        ]
        added = ctx.storage.add_items_bulk(create_payloads)
        if delay_min is not None or delay_max is not None:
            cur = ctx.storage.load_settings()
            new_min = delay_min if delay_min is not None else cur.delay_between_videos_min
            new_max = delay_max if delay_max is not None else max(new_min, cur.delay_between_videos_max)
            ctx.storage.save_settings(
                cur.model_copy(
                    update={"delay_between_videos_min": new_min, "delay_between_videos_max": max(new_min, new_max)}
                )
            )
        return {
            "added_count": len(added),
            "items": [i.model_dump(mode="json") for i in added],
            "warnings": warnings,
        }

    @mcp.tool()
    def shopee_queue_list() -> dict[str, Any]:
        """List all videos currently in the Shopee upload queue along with progress, errors, and runner state."""
        if ctx.server_alive():
            return ctx.api("GET", "/api/queue")
        runner_state = (
            ctx._direct_runner.get_runner_state()
            if ctx._direct_runner is not None
            else ctx.storage.build_runner_counts()
        )
        return {
            "items": [i.model_dump(mode="json") for i in ctx.storage.list_items()],
            "runner": runner_state.model_dump(mode="json"),
        }

    @mcp.tool()
    def shopee_queue_manage(
        action: Literal["retry", "delete", "clear_completed", "clear_failed", "clear_all", "update"],
        item_id: str = "",
        title: str | None = None,
        caption: str | None = None,
        hashtags: list[str] | str | None = None,
        publish_mode: Literal["draft", "publish"] | None = None,
    ) -> dict[str, Any]:
        """Manage queue items: retry, update, delete 1 item, or bulk-clear ('clear_completed', 'clear_failed', 'clear_all')."""
        online = ctx.server_alive()

        if action in ("clear_completed", "clear_failed", "clear_all"):
            scope = action.replace("clear_", "")
            if online:
                res = ctx.api("DELETE", "/api/queue", params={"scope": scope})
                removed = int(res.get("removed", 0))
                out: dict[str, Any] = {"status": "ok", "scope": scope, "removed": removed}
                if action == "clear_completed":
                    out["removed_completed"] = removed
                return out
            removed = 0
            for it in list(ctx.storage.list_items()):
                if it.status == TaskStatus.RUNNING:
                    continue
                if scope == "completed" and it.status != TaskStatus.COMPLETED:
                    continue
                if scope == "failed" and it.status not in (TaskStatus.FAILED, TaskStatus.CANCELLED):
                    continue
                ctx.storage.delete_item(it.id)
                removed += 1
            out = {"status": "ok", "scope": scope, "removed": removed}
            if action == "clear_completed":
                out["removed_completed"] = removed
            return out

        if not item_id.strip():
            raise ValueError(f"item_id is required for action={action!r}")

        if action == "retry":
            if online:
                return ctx.api("POST", f"/api/queue/{item_id}/retry")
            return ctx.storage.retry_item(item_id).model_dump(mode="json")

        if action == "delete":
            if online:
                return ctx.api("DELETE", f"/api/queue/{item_id}")
            return {"deleted": ctx.storage.delete_item(item_id).model_dump(mode="json")}

        if action == "update":
            patch = QueueItemUpdate(
                title=title,
                caption=caption,
                hashtags=normalize_hashtags(hashtags) if hashtags is not None else None,
                publish_mode=PublishMode(publish_mode) if publish_mode is not None else None,
            )
            if online:
                return ctx.api(
                    "PATCH",
                    f"/api/queue/{item_id}",
                    json_body=patch.model_dump(mode="json", exclude_none=True),
                )
            return ctx.storage.update_item(item_id, patch).model_dump(mode="json")

        raise ValueError(f"Unsupported queue action: {action!r}")

    # ------------------------------------------------------------------
    # C. Queue Execution, Monitoring & Settings Tools
    # ------------------------------------------------------------------

    @mcp.tool()
    async def shopee_run_queue(
        item_id: str = "",
        wait: bool = True,
        poll_interval: float = 2.0,
        timeout_seconds: float = 1800.0,
    ) -> dict[str, Any]:
        """Start posting queued videos (or one specific item_id) to Shopee on the connected Android phone.

        When wait=True, waits until the run completes, pauses, or hits a Shopee CAPTCHA challenge.
        If `runner.captcha_paused` is True, STOP and ask the user to solve the slider puzzle on the phone,
        then call shopee_run_queue again to resume cleanly.
        """
        if ctx.server_alive():
            body = {"item_id": item_id} if item_id.strip() else {}
            state = await asyncio.to_thread(ctx.api, "POST", "/api/runner/start", json_body=body)
            if not wait:
                return {"mode": "live_webui_server", "started": True, "runner": state}

            deadline = time.monotonic() + max(5.0, timeout_seconds)
            interval = max(0.5, min(10.0, poll_interval))
            while True:
                await asyncio.sleep(interval)
                q = await asyncio.to_thread(ctx.api, "GET", "/api/queue")
                runner_snap = q.get("runner", {})
                if not runner_snap.get("is_running"):
                    logs = (await asyncio.to_thread(ctx.api, "GET", "/api/logs", params={"limit": 25})).get("logs", [])
                    return {
                        "mode": "live_webui_server",
                        "runner": runner_snap,
                        "items": q.get("items", []),
                        "recent_logs": logs,
                    }
                if time.monotonic() >= deadline:
                    return {
                        "mode": "live_webui_server",
                        "timed_out": True,
                        "runner": runner_snap,
                        "items": q.get("items", []),
                    }

        # Direct local runner mode
        runner = ctx.get_direct_runner()
        runner.attach_loop(asyncio.get_running_loop())
        if item_id.strip():
            state_obj = await runner.run_single(item_id.strip())
        else:
            state_obj = await runner.start_all()

        if not wait:
            return {"mode": "direct_local", "started": True, "runner": state_obj.model_dump(mode="json")}

        final_state = await runner.wait_until_idle(timeout=timeout_seconds)
        return {
            "mode": "direct_local",
            "runner": final_state.model_dump(mode="json"),
            "items": [i.model_dump(mode="json") for i in ctx.storage.list_items()],
            "recent_logs": [l.model_dump(mode="json") for l in runner.get_logs(25)],
        }

    @mcp.tool()
    async def shopee_runner_control(action: Literal["pause", "stop"]) -> dict[str, Any]:
        """Pause the queue after the current video completes ('pause') or emergency-stop immediately ('stop')."""
        if ctx.server_alive():
            endpoint = "/api/runner/pause" if action == "pause" else "/api/runner/stop"
            return await asyncio.to_thread(ctx.api, "POST", endpoint)

        runner = ctx.get_direct_runner()
        state = await (runner.pause() if action == "pause" else runner.stop())
        return state.model_dump(mode="json")

    @mcp.tool()
    def shopee_get_logs(limit: int = 50) -> dict[str, Any]:
        """Fetch recent structured automation activity logs."""
        clamped = max(1, min(500, int(limit)))
        if ctx.server_alive():
            return ctx.api("GET", "/api/logs", params={"limit": clamped})
        if ctx._direct_runner is None:
            return {"logs": []}
        return {"logs": [e.model_dump(mode="json") for e in ctx._direct_runner.get_logs(clamped)]}

    @mcp.tool()
    def shopee_settings(
        action: Literal["get", "update", "reload_selectors", "clear_posted_history"] = "get",
        cleanup_remote_video: bool | None = None,
        clear_gallery_before_push: bool | None = None,
        restart_shopee_before_each: bool | None = None,
        use_fallback_ratio: bool | None = None,
        pause_on_captcha: bool | None = None,
        delay_min: int | None = None,
        delay_max: int | None = None,
        preferred_serial: str | None = None,
    ) -> dict[str, Any]:
        """Read or update runtime settings, hot-reload config/shopee_selectors.json, or clear duplicate history."""
        online = ctx.server_alive()

        if action == "reload_selectors":
            if online:
                return ctx.api("POST", "/api/selectors/reload")
            fresh = ctx.get_selector_config(reload=True)
            if ctx._direct_runner is not None:
                ctx._direct_runner._selector_config = fresh
            return {"status": "ok", "steps": len(fresh.steps)}

        if action == "clear_posted_history":
            if online:
                return ctx.api("DELETE", "/api/history/posted")
            ctx.storage.clear_posted_history()
            return {"status": "ok"}

        if action == "get":
            if online:
                return ctx.api("GET", "/api/settings")
            return ctx.storage.load_settings().model_dump(mode="json")

        # update
        current_dict = ctx.api("GET", "/api/settings") if online else ctx.storage.load_settings().model_dump(mode="json")
        if cleanup_remote_video is not None:
            current_dict["cleanup_remote_video"] = cleanup_remote_video
        if clear_gallery_before_push is not None:
            current_dict["clear_gallery_before_push"] = clear_gallery_before_push
        if restart_shopee_before_each is not None:
            current_dict["restart_shopee_before_each"] = restart_shopee_before_each
        if use_fallback_ratio is not None:
            current_dict["use_fallback_ratio"] = use_fallback_ratio
        if pause_on_captcha is not None:
            current_dict["pause_on_captcha"] = pause_on_captcha
        if delay_min is not None:
            current_dict["delay_between_videos_min"] = max(0, int(delay_min))
        if delay_max is not None:
            current_dict["delay_between_videos_max"] = max(
                int(current_dict.get("delay_between_videos_min", 0)),
                int(delay_max),
            )
        if preferred_serial is not None:
            current_dict["preferred_serial"] = preferred_serial.strip()

        validated = AppSettings.model_validate(current_dict)
        if online:
            return ctx.api("PUT", "/api/settings", json_body=validated.model_dump(mode="json"))
        return ctx.storage.save_settings(validated).model_dump(mode="json")

    # ------------------------------------------------------------------
    # D. Resumable Product Video Pipeline Helper Tool
    # ------------------------------------------------------------------

    @mcp.tool()
    def shopee_pipeline(
        action: Literal["list", "init", "status", "save_product", "save_plan", "collect_videos", "probe_video"],
        project_dir: str = "",
        product_url: str = "",
        product_name: str = "",
        target_count: int = 5,
        publish_mode: Literal["draft", "publish"] = "draft",
        product_meta: dict[str, Any] | None = None,
        scenes: list[dict[str, Any]] | None = None,
        auto_trim_captions: bool = False,
        from_dir: str = "",
        source_files: list[str] | None = None,
        since_minutes: float = 120.0,
        video_path: str = "",
    ) -> dict[str, Any]:
        """Manage resumable 1-Link product video projects (folder init, metadata, 150-char plan validation, ffprobe video verification)."""
        if action == "list":
            return {"projects": list_projects(ctx.projects_root)}

        if action == "probe_video":
            if not video_path.strip():
                raise ValueError("video_path is required when action='probe_video'")
            return probe_video_file(video_path).model_dump(mode="json")

        if action == "init":
            state = init_project(
                product_url,
                product_name=product_name,
                target_count=target_count,
                publish_mode=PublishMode(publish_mode),
                projects_root=ctx.projects_root,
            )
            return state.model_dump(mode="json")

        if not project_dir.strip():
            raise ValueError(f"project_dir is required for action={action!r}")

        if action == "status":
            return {
                "state": load_project_state(project_dir).model_dump(mode="json"),
                "product": load_product_meta(project_dir).model_dump(mode="json"),
            }

        if action == "save_product":
            existing = load_product_meta(project_dir).model_dump(mode="json")
            merged = {**existing, **(product_meta or {})}
            if product_name:
                merged["product_name"] = product_name
            meta = ProductMeta.model_validate(merged)
            state = save_product_meta(project_dir, meta)
            return {"state": state.model_dump(mode="json"), "product": meta.model_dump(mode="json")}

        if action == "save_plan":
            if not scenes:
                raise ValueError("scenes list is required when action='save_plan'")
            return validate_and_save_plan(project_dir, scenes, auto_trim_captions=auto_trim_captions)

        if action == "collect_videos":
            return collect_flow_videos(
                project_dir,
                source_files=source_files,
                from_dir=from_dir or None,
                since_minutes=since_minutes,
            )

        raise ValueError(f"Unsupported pipeline action: {action!r}")

    # ------------------------------------------------------------------
    # E. MCP Resources & Reusable Prompt
    # ------------------------------------------------------------------

    @mcp.resource("shopee://status")
    def resource_status() -> str:
        """Live JSON snapshot of Android device, Web UI server, queue runner, and scrcpy."""
        return _json_str(shopee_status())

    @mcp.resource("shopee://queue")
    def resource_queue() -> str:
        """Live JSON list of all Shopee video upload queue items."""
        return _json_str(shopee_queue_list())

    @mcp.resource("shopee://selectors")
    def resource_selectors() -> str:
        """Current Shopee Android UI selectors loaded from config/shopee_selectors.json."""
        return DEFAULT_SELECTORS_PATH.read_text(encoding="utf-8")

    @mcp.prompt()
    def shopee_bulk_upload_workflow(
        folder_path: str,
        product_url: str = "",
        product_mode: str = "link",
        publish_mode: str = "draft",
    ) -> str:
        """Guided workflow prompt for any AI agent to batch-upload a product folder to Shopee Video."""
        return (
            f"Upload all new videos in folder `{folder_path}` to Shopee Video via the `shopee-video-android` MCP server:\n"
            "1. Call `shopee_status` to confirm the Android phone is connected (`state='device'`, `uiautomator_ready=true`).\n"
            f"2. Call `shopee_scan_folder(folder_path={folder_path!r})` to list all new videos (skipping already-posted ones).\n"
            "3. For each ready video, author a distinct, natural Vietnamese caption + 3-4 hashtags with TOTAL length <= 150 characters.\n"
            f"4. Call `shopee_batch_enqueue` with `product_mode={product_mode!r}`, `product_url={product_url!r}`, "
            f"`publish_mode={publish_mode!r}`, `delay_min=60`, `delay_max=180`.\n"
            "5. Call `shopee_run_queue(wait=True)`. If `captcha_paused` is true, stop immediately and ask the user "
            "to complete the Shopee verification slider on their phone before resuming."
        )

    return mcp


class _TokenAuthAndPathRewriteMiddleware:
    """ASGI wrapper supporting optional Bearer / X-API-Key / ?token= / `/t/<token>/mcp` auth + `/health`."""

    def __init__(
        self,
        app: Any,
        *,
        auth_token: str = "",
        streamable_http_path: str = "/mcp",
    ) -> None:
        self.app = app
        self.auth_token = auth_token.strip()
        self.mcp_path = streamable_http_path.rstrip("/") or "/mcp"

    def _matches(self, candidate: str) -> bool:
        return bool(candidate) and hmac.compare_digest(candidate, self.auth_token)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "") or "/"
        method = (scope.get("method") or "GET").upper()

        # Lightweight non-sensitive health check for tunnels / reverse proxies
        if method == "GET" and path in {"/health", "/healthz"}:
            resp = JSONResponse(
                {
                    "status": "ok",
                    "service": "shopee-video-android-mcp",
                    "mcp_path": self.mcp_path,
                    "auth_required": bool(self.auth_token),
                }
            )
            await resp(scope, receive, send)
            return

        if not self.auth_token:
            await self.app(scope, receive, send)
            return

        authenticated = False

        # 1) Secret path prefix: /t/<TOKEN>/mcp  -> rewrites cleanly to /mcp
        secret_prefix = f"/t/{self.auth_token}"
        if path == f"{secret_prefix}{self.mcp_path}" or path == f"{secret_prefix}{self.mcp_path}/":
            authenticated = True
            scope = dict(scope)
            scope["path"] = self.mcp_path
            scope["raw_path"] = self.mcp_path.encode("utf-8")

        # 2) Authorization: Bearer <TOKEN> or X-API-Key: <TOKEN>
        if not authenticated:
            headers = {
                k.decode("latin1").lower(): v.decode("latin1")
                for k, v in scope.get("headers", [])
            }
            auth_header = headers.get("authorization", "")
            if auth_header.lower().startswith("bearer "):
                authenticated = self._matches(auth_header[7:].strip())
            if not authenticated and headers.get("x-api-key"):
                authenticated = self._matches(headers["x-api-key"].strip())

        # 3) Query parameter: ?token=<TOKEN>
        if not authenticated:
            raw_qs = (scope.get("query_string") or b"").decode("latin1")
            if raw_qs:
                params = urllib.parse.parse_qs(raw_qs, keep_blank_values=False)
                for val in params.get("token", []):
                    if self._matches(val.strip()):
                        authenticated = True
                        break

        if not authenticated:
            resp = JSONResponse(
                {
                    "error": "unauthorized",
                    "message": (
                        "Missing or invalid MCP auth token. Use Authorization: Bearer <token>, "
                        "X-API-Key: <token>, ?token=<token>, or path /t/<token>/mcp."
                    ),
                },
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await resp(scope, receive, send)
            return

        await self.app(scope, receive, send)


def build_streamable_http_asgi_app(
    mcp: MCPServer,
    *,
    host: str = "127.0.0.1",
    streamable_http_path: str = "/mcp",
    allow_remote_hosts: bool = False,
    allowed_hosts: list[str] | None = None,
    auth_token: str = "",
    stateless_http: bool = False,
) -> Any:
    """Build the Starlette ASGI app for Streamable HTTP with optional remote Host support and token auth."""
    transport_security: TransportSecuritySettings | None = None
    cleaned_hosts = [h.strip() for h in (allowed_hosts or []) if h.strip()]
    if cleaned_hosts:
        transport_security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=cleaned_hosts,
            allowed_origins=[f"https://{h}" for h in cleaned_hosts] + [f"http://{h}" for h in cleaned_hosts],
        )
    elif allow_remote_hosts:
        # Needed behind reverse proxies / Cloudflare Tunnel / ngrok where Host is *.trycloudflare.com etc.
        transport_security = TransportSecuritySettings(enable_dns_rebinding_protection=False)

    base_app = mcp.streamable_http_app(
        streamable_http_path=streamable_http_path,
        stateless_http=stateless_http,
        transport_security=transport_security,
        host=host,
    )
    return _TokenAuthAndPathRewriteMiddleware(
        base_app,
        auth_token=auth_token,
        streamable_http_path=streamable_http_path,
    )


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.mcp_server",
        description="Standard MCP server exposing Shopee Video Android automation to any AI agent.",
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default=os.environ.get("SHOPEE_MCP_TRANSPORT", "stdio"),
        help="MCP transport mode: 'stdio' (default, universal) or 'streamable-http' (multi-agent HTTP /mcp).",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("SHOPEE_MCP_HOST", "127.0.0.1"),
        help="Bind host for streamable-http transport (default 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("SHOPEE_MCP_PORT", "8766")),
        help="Bind port for streamable-http transport (default 8766).",
    )
    parser.add_argument(
        "--server-url",
        default=os.environ.get("SHOPEE_SERVER_URL", DEFAULT_SERVER_URL),
        help="Local Shopee Web UI URL for live sync (default http://127.0.0.1:8000).",
    )
    parser.add_argument(
        "--no-live-server",
        action="store_true",
        help="Always operate directly on local ADB/storage without talking to the Web UI server.",
    )
    parser.add_argument(
        "--data-dir",
        default=os.environ.get("SHOPEE_DATA_DIR", str(DEFAULT_DATA_DIR)),
        help="Data directory path (default ./data).",
    )
    parser.add_argument(
        "--auth-token",
        default=os.environ.get("SHOPEE_MCP_TOKEN", ""),
        help="Optional shared secret token for streamable-http (Bearer, X-API-Key, ?token=, or /t/<token>/mcp).",
    )
    parser.add_argument(
        "--allow-remote-hosts",
        action="store_true",
        default=os.environ.get("SHOPEE_MCP_ALLOW_REMOTE_HOSTS", "").lower() in {"1", "true", "yes"},
        help="Allow external Host headers (required behind Cloudflare Tunnel / ngrok / reverse proxies).",
    )
    parser.add_argument(
        "--allowed-hosts",
        default=os.environ.get("SHOPEE_MCP_ALLOWED_HOSTS", ""),
        help="Comma-separated Host allowlist for streamable-http (e.g. '127.0.0.1:*,*.trycloudflare.com').",
    )
    parser.add_argument(
        "--stateless",
        action="store_true",
        default=os.environ.get("SHOPEE_MCP_STATELESS", "").lower() in {"1", "true", "yes"},
        help="Run Streamable HTTP in stateless mode (each request independent; survives tunnel/server restarts).",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_arg_parser().parse_args(argv)
    mcp = create_mcp_server(
        server_url=args.server_url,
        use_live_server=not args.no_live_server,
        data_dir=args.data_dir,
    )
    if args.transport == "streamable-http":
        allowed_hosts = [h.strip() for h in args.allowed_hosts.split(",") if h.strip()]
        asgi_app = build_streamable_http_asgi_app(
            mcp,
            host=args.host,
            streamable_http_path="/mcp",
            allow_remote_hosts=args.allow_remote_hosts,
            allowed_hosts=allowed_hosts or None,
            auth_token=args.auth_token,
            stateless_http=args.stateless,
        )
        auth_note = "ENABLED" if args.auth_token.strip() else "OFF (localhost only)"
        print(
            f"[shopee-mcp] Starting Streamable HTTP MCP server at http://{args.host}:{args.port}/mcp "
            f"(auth={auth_note}, remote_hosts={args.allow_remote_hosts or bool(allowed_hosts)}, stateless={args.stateless})",
            file=sys.stderr,
            flush=True,
        )
        uvicorn.run(asgi_app, host=args.host, port=args.port, log_level="warning")
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
