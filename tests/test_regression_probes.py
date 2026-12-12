"""Gate 2 empirical regression & stress probes (no real phone required)."""

from __future__ import annotations

import asyncio
import inspect
import json
import socket
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import adbutils
import adbutils.errors as adb_errors
import requests
import uiautomator2 as u2
import uiautomator2.exceptions as u2_errors
import uvicorn
import websockets
from uiautomator2._selector import Selector, UiObject

from app.adb.device_manager import DeviceManager
from app.adb.interfaces import AdbDeviceEntry, DeviceDisconnectedError
from app.adb.real_backend import (
    _ADB_DISCONNECT_ERRORS,
    _U2_DISCONNECT_ERRORS,
    RealUiElement,
)
from app.automation.selector_engine import (
    ElementNotFoundError,
    TaskCancelledError,
    perform_input_step,
    perform_tap_step,
    to_u2_kwargs,
)
from app.automation.shopee_bot import ShopeeBot
from app.config import StepConfig, load_selector_config
from app.main import create_app
from app.models import (
    AppSettings,
    ProductAttachment,
    ProductSourceType,
    PublishMode,
    QueueItem,
    QueueItemCreate,
    TaskStatus,
    VideoSourceType,
)
from app.storage import InvalidVideoFileError, LocalStorage, sanitize_upload_filename, validate_local_video_path
from tests.fakes import FakeAdbBackend, FakeNode, FakeUiDevice, build_shopee_screens


def _fast_config(cleanup_delay: float = 0.0):
    cfg = load_selector_config()
    return cfg.model_copy(
        update={
            "timings": cfg.timings.model_copy(
                update={
                    "step_delay": 0.0,
                    "after_push_scan_wait": 0.0,
                    "app_launch_wait": 0.0,
                    "element_timeout": 0.15,
                    "upload_finish_wait": 0.0,
                    "cleanup_delay": cleanup_delay,
                }
            )
        }
    )


def _get_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _start_uvicorn(app, port: int) -> tuple[uvicorn.Server, threading.Thread]:
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10.0
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("Uvicorn server did not start in time")
        time.sleep(0.05)
    return server, thread


def _stop_uvicorn(server: uvicorn.Server, thread: threading.Thread, timeout: float = 5.0) -> None:
    server.should_exit = True
    thread.join(timeout=timeout)
    if thread.is_alive():
        raise AssertionError(f"Uvicorn server did not shut down within {timeout}s")


class TestRealLibraryCompatibility(unittest.TestCase):
    def test_adbutils_and_uiautomator2_signatures_and_exceptions(self) -> None:
        # adbutils signatures expected by RealAdbBackend
        self.assertIn("extended", inspect.signature(adbutils.AdbClient.list).parameters)
        self.assertIn("timeout", inspect.signature(adbutils.AdbClient.connect).parameters)
        self.assertIn("raise_error", inspect.signature(adbutils.AdbClient.disconnect).parameters)
        self.assertIn("serial", inspect.signature(adbutils.AdbClient.device).parameters)
        self.assertIn("port", inspect.signature(adbutils.AdbDevice.tcpip).parameters)
        self.assertIn("prop", inspect.signature(adbutils.AdbDevice.getprop).parameters)
        sync_sig = inspect.signature(adbutils.Sync.push)
        self.assertIn("src", sync_sig.parameters)
        self.assertIn("dst", sync_sig.parameters)

        # uiautomator2 signatures expected by RealUiDevice / RealUiElement
        self.assertIn("stop", inspect.signature(u2.Device.app_start).parameters)
        self.assertIn("format", inspect.signature(u2.Device.screenshot).parameters)
        self.assertIn("clear", inspect.signature(u2.Device.send_keys).parameters)
        self.assertIsInstance(UiObject.exists, property)

        for err_cls in _ADB_DISCONNECT_ERRORS:
            self.assertTrue(issubclass(err_cls, Exception))
        for err_cls in _U2_DISCONNECT_ERRORS:
            self.assertTrue(issubclass(err_cls, Exception))

        self.assertIs(adb_errors.AdbError, adbutils.AdbError)
        self.assertTrue(issubclass(u2_errors.UiObjectNotFoundError, Exception))

    def test_real_ui_object_and_all_shopee_selectors(self) -> None:
        class _DummyJsonRpcSession:
            wait_timeout = 0.2

            def __init__(self) -> None:
                self.calls: list[tuple[Any, ...]] = []
                self.jsonrpc = self

            def exist(self, selector: dict[str, Any]) -> bool:
                self.calls.append(("exist", dict(selector)))
                return True

            def waitForExists(self, selector: dict[str, Any], timeout_ms: int, http_timeout: float | None = None) -> bool:
                self.calls.append(("waitForExists", timeout_ms))
                return True

            def setText(self, selector: dict[str, Any], text: str) -> bool:
                self.calls.append(("setText", text))
                return True

            def clearTextField(self, selector: dict[str, Any]) -> bool:
                self.calls.append(("clearTextField",))
                return True

            def getText(self, selector: dict[str, Any]) -> str:
                return "Đăng video"

            def objInfo(self, selector: dict[str, Any]) -> dict[str, Any]:
                return {"visibleBounds": {"left": 0, "top": 0, "right": 100, "bottom": 40}}

            def click(self, x: float, y: float) -> None:
                self.calls.append(("click", x, y))

        session = _DummyJsonRpcSession()
        ui_obj = UiObject(session, Selector(text="Đăng"))
        elem = RealUiElement(ui_obj)
        self.assertTrue(elem.exists(0.0))
        self.assertTrue(elem.exists(0.1))
        self.assertEqual(elem.get_text(), "Đăng video")
        elem.set_text("Mô tả tiếng Việt")
        elem.click()
        indexed = ui_obj[2]
        self.assertEqual(indexed.selector["instance"], 2)

        # Every selector in config/shopee_selectors.json must construct valid u2 UiObjects
        dummy_dev = object.__new__(u2.Device)
        cfg = load_selector_config()
        for spec in cfg.popups_dismiss:
            obj = u2.Device.__call__(dummy_dev, **to_u2_kwargs(spec))
            self.assertIsInstance(obj, UiObject)
        for step_cfg in cfg.steps.values():
            for spec in step_cfg.selectors:
                obj = u2.Device.__call__(dummy_dev, **to_u2_kwargs(spec))
                self.assertIsInstance(obj[0], UiObject)


class TestPathFilenameAndQuotingEdgeCases(unittest.TestCase):
    def test_windows_vietnamese_quoted_paths_and_push_quoting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            vid_dir = tmp_path / "Video của tôi (O'Connor)"
            vid_dir.mkdir(parents=True)
            clip = vid_dir / "clip số 1 (đẹp).mp4"
            clip.write_bytes(b"mp4-data")

            resolved = validate_local_video_path(f'  "{clip}"  ')
            self.assertEqual(resolved, clip.resolve())
            resolved_single = validate_local_video_path(f"'{clip}'")
            self.assertEqual(resolved_single, clip.resolve())

            backend = FakeAdbBackend(default_serial="USB001")
            dm = DeviceManager(backend, sleep_fn=lambda _: None)
            remote_path = dm.push_video(
                serial="USB001",
                local_path=resolved,
                remote_dir="/sdcard/Video của tôi/Camera",
                after_scan_wait=0.0,
            )
            self.assertTrue(remote_path.startswith("/sdcard/Video của tôi/Camera/shopee_"))
            self.assertTrue(remote_path.endswith(".mp4"))
            dev = backend.ui_devices["USB001"]
            self.assertEqual(dev.shell_commands[0], "mkdir -p '/sdcard/Video của tôi/Camera'")
            self.assertIn("'file:///sdcard/Video của tôi/Camera/shopee_", dev.shell_commands[1])

            dm.cleanup_remote_video("USB001", remote_path)
            self.assertTrue(dev.shell_commands[2].startswith("rm -f '/sdcard/Video của tôi/Camera/shopee_"))

    def test_upload_traversal_and_sibling_dir_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            storage = LocalStorage(tmp_path / "data")
            sibling_dir = tmp_path / "data" / "uploads_evil"
            sibling_dir.mkdir(parents=True)
            evil_vid = sibling_dir / "evil.mp4"
            evil_vid.write_bytes(b"evil")

            unique, orig = sanitize_upload_filename("..\\..\\Video của tôi.mp4")
            self.assertEqual(orig, "Video của tôi.mp4")
            self.assertTrue(unique.isascii())
            self.assertNotIn("..", unique)

            for bad_name in [".mp4", "..", ".", "clip.mp4\x00.txt", "payload.exe"]:
                with self.assertRaises(InvalidVideoFileError):
                    sanitize_upload_filename(bad_name)

            with self.assertRaises(InvalidVideoFileError):
                storage.add_item(
                    QueueItemCreate(
                        video_source=VideoSourceType.UPLOADED,
                        video_path=str(evil_vid),
                    )
                )


class TestShopeeEdgeCases(unittest.TestCase):
    def test_item_index_disables_fallback_and_null_fallback_raises(self) -> None:
        cfg = _fast_config()
        dev = FakeUiDevice(
            screens=build_shopee_screens(
                missing_selectors={"product_item_add_btn", "product_confirm_done_btn"}
            )
        )
        # Step with non-null fallback_ratio must STILL raise when item_index > 0
        tap_with_fallback = StepConfig(
            label="Nút chọn sản phẩm",
            selectors=[{"text": "Thêm"}],
            fallback_ratio=(0.5, 0.5),
        )
        with self.assertRaises(ElementNotFoundError):
            perform_tap_step(
                device=dev,
                step_name="product_item_add_btn",
                step_cfg=tap_with_fallback,
                timings=cfg.timings,
                popups=[],
                use_fallback_ratio=True,
                check_cancelled=lambda: None,
                item_index=2,
                sleep_fn=lambda _: None,
            )

        # Missing required step with fallback_ratio=None must fail and clean up remote video
        with tempfile.TemporaryDirectory() as tmp:
            vid = Path(tmp) / "clip.mp4"
            vid.write_bytes(b"mp4")
            dev2 = FakeUiDevice(
                screens=build_shopee_screens(missing_selectors={"product_confirm_done_btn"})
            )
            backend = FakeAdbBackend(default_serial="USB001", default_device=dev2)
            dm = DeviceManager(backend, sleep_fn=lambda _: None)
            bot = ShopeeBot(dm, cfg, sleep_fn=lambda _: None)
            item = QueueItem(
                video_source=VideoSourceType.LOCAL_PATH,
                video_path=str(vid),
                original_filename="clip.mp4",
                product=ProductAttachment(mode=ProductSourceType.SHOP, query="Áo"),
            )
            with self.assertRaises(ElementNotFoundError):
                bot.run_item(item, AppSettings(cleanup_remote_video=True))
            self.assertTrue(any(cmd.startswith("rm -f ") for cmd in dev2.shell_commands))

    def test_caption_input_fallback_ratio_send_keys_and_clipboard(self) -> None:
        cfg = _fast_config()
        dev = FakeUiDevice(screens={"home": []})
        mode = perform_input_step(
            device=dev,
            step_name="caption_input",
            step_cfg=cfg.steps["caption_input"],
            text="Mô tả #test",
            timings=cfg.timings,
            popups=[],
            use_fallback_ratio=True,
            check_cancelled=lambda: None,
            sleep_fn=lambda _: None,
        )
        self.assertEqual(mode, "fallback_ratio")
        self.assertEqual(dev.inputs[-1], ("send_keys", "Mô tả #test", "home"))

        dev.fail_send_keys = RuntimeError("IME crash")
        mode2 = perform_input_step(
            device=dev,
            step_name="caption_input",
            step_cfg=cfg.steps["caption_input"],
            text="Dán clipboard tiếng Việt",
            timings=cfg.timings,
            popups=[],
            use_fallback_ratio=True,
            check_cancelled=lambda: None,
            sleep_fn=lambda _: None,
        )
        self.assertEqual(mode2, "fallback_ratio")
        self.assertEqual(dev.inputs[-1], ("clipboard_paste", "Dán clipboard tiếng Việt", "home"))
        self.assertIn("279", dev.keyevents)

    def test_cancel_right_before_publish_vs_during_cleanup_delay(self) -> None:
        cfg = _fast_config(cleanup_delay=1.0)
        with tempfile.TemporaryDirectory() as tmp:
            vid = Path(tmp) / "clip.mp4"
            vid.write_bytes(b"mp4")

            # 1. Cancel right after attach_product / right before publish_btn
            cancel_before_publish = threading.Event()
            dev1 = FakeUiDevice(screens=build_shopee_screens())

            def hook_before_publish(d: FakeUiDevice, action: str) -> None:
                if action == "click:product_confirm_done_btn":
                    cancel_before_publish.set()

            dev1.on_action_hook = hook_before_publish
            backend1 = FakeAdbBackend(default_serial="USB001", default_device=dev1)
            bot1 = ShopeeBot(DeviceManager(backend1, sleep_fn=lambda _: None), cfg, sleep_fn=lambda _: None)
            item1 = QueueItem(
                video_source=VideoSourceType.LOCAL_PATH,
                video_path=str(vid),
                original_filename="clip.mp4",
                product=ProductAttachment(mode=ProductSourceType.LINK, product_url="https://shopee.vn/p/1"),
                publish_mode=PublishMode.PUBLISH,
            )
            with self.assertRaises(TaskCancelledError):
                bot1.run_item(item1, AppSettings(cleanup_remote_video=True), cancel_event=cancel_before_publish)
            self.assertNotIn("published", dev1.screen_history)
            self.assertTrue(any(cmd.startswith("rm -f ") for cmd in dev1.shell_commands))

            # 2. Cancel during cleanup_delay keeps COMPLETED and skips rm
            cancel_during_cleanup = threading.Event()
            dev2 = FakeUiDevice(screens=build_shopee_screens())
            bot2 = ShopeeBot(
                DeviceManager(FakeAdbBackend(default_serial="USB001", default_device=dev2), sleep_fn=lambda _: None),
                cfg,
                sleep_fn=lambda _: cancel_during_cleanup.set(),
            )
            item2 = QueueItem(
                video_source=VideoSourceType.LOCAL_PATH,
                video_path=str(vid),
                original_filename="clip.mp4",
                publish_mode=PublishMode.PUBLISH,
            )
            res = bot2.run_item(item2, AppSettings(cleanup_remote_video=True), cancel_event=cancel_during_cleanup)
            self.assertEqual(res.status, TaskStatus.COMPLETED)
            self.assertTrue(res.cleanup_cancelled)
            self.assertFalse(res.cleanup_performed)
            self.assertFalse(any(cmd.startswith("rm -f ") for cmd in dev2.shell_commands))


class TestConcurrencyAndHttpWsStress(unittest.TestCase):
    def test_concurrent_runner_start_rest_edits_and_ws_disconnect(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            data_dir = tmp_path / "data"
            vid_dir = tmp_path / "Video của tôi (O'Connor)"
            vid_dir.mkdir(parents=True)
            v1 = vid_dir / "clip 1.mp4"
            v2 = vid_dir / "clip 2.mp4"
            v1.write_bytes(b"v1")
            v2.write_bytes(b"v2")

            gate_reached = threading.Event()
            release_gate = threading.Event()
            dev = FakeUiDevice(serial="STRESS01")
            dev.on_action_hook = lambda _d, act: (
                gate_reached.set(),
                release_gate.wait(timeout=10.0),
            ) if act == "click:create_video_btn" else None

            backend = FakeAdbBackend(default_serial="STRESS01", default_device=dev)
            app = create_app(
                backend=backend,
                data_dir=data_dir,
                selector_config=_fast_config(cleanup_delay=0.0),
                sleep_fn=lambda _: None,
            )
            port = _get_free_port()
            server, thread = _start_uvicorn(app, port)
            base = f"http://127.0.0.1:{port}"
            ws_url = f"ws://127.0.0.1:{port}/ws"

            try:
                up_resp = requests.post(
                    f"{base}/api/upload",
                    files={"file": ("../Video của tôi.mp4", b"upload-bytes", "video/mp4")},
                )
                self.assertEqual(up_resp.status_code, 200)
                up_data = up_resp.json()

                id1 = requests.post(
                    f"{base}/api/queue",
                    json={"video_source": "local_path", "video_path": f'"{v1}"', "caption": "C1"},
                ).json()["id"]
                id2 = requests.post(
                    f"{base}/api/queue",
                    json={"video_source": "local_path", "video_path": str(v2), "caption": "C2"},
                ).json()["id"]
                id3 = requests.post(
                    f"{base}/api/queue",
                    json={
                        "video_source": "uploaded",
                        "video_path": up_data["video_path"],
                        "original_filename": up_data["original_filename"],
                        "caption": "C3",
                    },
                ).json()["id"]

                # Concurrent /api/runner/start burst
                with ThreadPoolExecutor(max_workers=8) as pool:
                    codes = sorted(
                        r.status_code
                        for r in pool.map(lambda _: requests.post(f"{base}/api/runner/start", json={}), range(8))
                    )
                self.assertEqual(codes, [200] + [409] * 7)
                self.assertTrue(gate_reached.wait(timeout=5.0))

                # Running item rejects edit & delete with 409
                self.assertEqual(requests.patch(f"{base}/api/queue/{id1}", json={"caption": "nope"}).status_code, 409)
                self.assertEqual(requests.delete(f"{base}/api/queue/{id1}").status_code, 409)

                # Concurrent edits/reorders on non-running items succeed safely
                def _rest_op(i: int) -> int:
                    if i % 2 == 0:
                        return requests.patch(f"{base}/api/queue/{id2}", json={"caption": f"Ed {i}"}).status_code
                    return requests.post(f"{base}/api/queue/reorder", json={"item_ids": [id1, id3, id2]}).status_code

                with ThreadPoolExecutor(max_workers=6) as pool:
                    self.assertTrue(all(c == 200 for c in pool.map(_rest_op, range(16))))

                # Delete uploaded item while item 1 is running -> uploaded file removed
                up_file = Path(up_data["video_path"])
                self.assertTrue(up_file.exists())
                self.assertEqual(requests.delete(f"{base}/api/queue/{id3}").status_code, 200)
                self.assertFalse(up_file.exists())

                # WS connect, release runner, read live frame, then close mid-stream
                async def _ws_drop() -> None:
                    ws = await websockets.connect(ws_url)
                    snap = json.loads(await ws.recv())
                    self.assertEqual(snap["type"], "snapshot")
                    release_gate.set()
                    frame = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
                    self.assertIn(frame["type"], {"item_progress", "queue_updated", "runner_updated", "log"})
                    await ws.close()

                asyncio.run(_ws_drop())

                deadline = time.monotonic() + 10.0
                while time.monotonic() < deadline:
                    q = requests.get(f"{base}/api/queue").json()
                    if not q["runner"]["is_running"] and all(it["status"] == "completed" for it in q["items"]):
                        break
                    time.sleep(0.05)
                else:
                    self.fail("Queue did not finish after WS disconnect")

                time.sleep(0.1)
                self.assertEqual(len(app.state.runner._subscribers), 0)
            finally:
                _stop_uvicorn(server, thread)

    def test_lifespan_shutdown_aborts_long_cleanup_delay_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            vid = tmp_path / "clip.mp4"
            vid.write_bytes(b"mp4")

            dev = FakeUiDevice(serial="SHUT01")
            backend = FakeAdbBackend(default_serial="SHUT01", default_device=dev)
            app = create_app(
                backend=backend,
                data_dir=tmp_path / "data",
                selector_config=_fast_config(cleanup_delay=45.0),
                sleep_fn=time.sleep,
            )
            port = _get_free_port()
            server, thread = _start_uvicorn(app, port)
            base = f"http://127.0.0.1:{port}"

            self.assertEqual(
                requests.post(
                    f"{base}/api/queue",
                    json={"video_source": "local_path", "video_path": str(vid), "publish_mode": "publish"},
                ).status_code,
                200,
            )
            self.assertEqual(requests.post(f"{base}/api/runner/start", json={}).status_code, 200)

            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                q = requests.get(f"{base}/api/queue").json()
                if q["items"][0]["status"] == "completed" and q["runner"]["is_running"]:
                    break
                time.sleep(0.05)
            else:
                self.fail("Item did not enter cleanup_delay")

            t0 = time.monotonic()
            _stop_uvicorn(server, thread, timeout=3.0)
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 3.0)

            persisted = app.state.storage.load_queue(recover_crashed=True)
            self.assertEqual(persisted[0].status, TaskStatus.COMPLETED)
            self.assertFalse(any(cmd.startswith("rm ") for cmd in dev.shell_commands))


if __name__ == "__main__":
    unittest.main()
