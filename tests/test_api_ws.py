"""End-to-end REST API & WebSocket tests using real uvicorn, requests, and websockets."""

from __future__ import annotations

import asyncio
import io
import json
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

import requests
import uvicorn
import websockets
from PIL import Image

from app.config import SelectorConfig, load_selector_config
from app.main import create_app
from app.models import TaskStatus
from tests.fakes import FakeAdbBackend, FakeUiDevice


def _fast_selector_config() -> SelectorConfig:
    cfg = load_selector_config()
    return cfg.model_copy(
        update={
            "timings": cfg.timings.model_copy(
                update={
                    "step_delay": 0.0,
                    "after_push_scan_wait": 0.0,
                    "app_launch_wait": 0.0,
                    "element_timeout": 0.05,
                    "upload_finish_wait": 0.0,
                    "cleanup_delay": 0.0,
                }
            )
        }
    )


class _UvicornTestServer:
    """Runs a FastAPI app on an ephemeral 127.0.0.1 port in a background thread."""

    def __init__(self, app: Any) -> None:
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(128)
        self.port: int = self._sock.getsockname()[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.ws_url = f"ws://127.0.0.1:{self.port}/ws"

        config = uvicorn.Config(
            app=app,
            host="127.0.0.1",
            port=self.port,
            log_level="warning",
            access_log=False,
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(
            target=self._server.run,
            kwargs={"sockets": [self._sock]},
            daemon=True,
        )

    def start(self) -> None:
        self._thread.start()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if self._server.started:
                return
            try:
                resp = requests.get(f"{self.base_url}/api/health", timeout=0.5)
                if resp.status_code == 200:
                    return
            except requests.RequestException:
                pass
            time.sleep(0.05)
        raise RuntimeError("Uvicorn test server failed to start in time")

    def stop(self) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=10.0)
        try:
            self._sock.close()
        except OSError:
            pass


class TestApiAndWebSocket(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.data_dir = self.tmp_dir / "data"
        self.slept: list[float] = []
        self.backend = FakeAdbBackend(default_serial="USBFAKE01")
        self.app = create_app(
            backend=self.backend,
            data_dir=self.data_dir,
            selector_config=_fast_selector_config(),
            sleep_fn=self.slept.append,
        )
        self.server = _UvicornTestServer(self.app)
        await asyncio.to_thread(self.server.start)
        self.base = self.server.base_url

    async def asyncTearDown(self) -> None:
        await asyncio.to_thread(self.server.stop)
        self._tmp.cleanup()

    def test_root_health_and_settings(self) -> None:
        root_resp = requests.get(f"{self.base}/", timeout=5)
        self.assertEqual(root_resp.status_code, 200)
        self.assertIn("Shopee Video Control Center", root_resp.text)

        css_resp = requests.get(f"{self.base}/static/styles.css", timeout=5)
        self.assertEqual(css_resp.status_code, 200)

        health = requests.get(f"{self.base}/api/health", timeout=5)
        self.assertEqual(health.status_code, 200)
        h_data = health.json()
        self.assertEqual(h_data["status"], "ok")
        self.assertIn("adb_path", h_data)
        self.assertIsInstance(h_data["adb_exists"], bool)

        get_settings = requests.get(f"{self.base}/api/settings", timeout=5)
        self.assertEqual(get_settings.status_code, 200)
        settings_data = get_settings.json()
        settings_data["cleanup_remote_video"] = False
        settings_data["use_fallback_ratio"] = True
        put_settings = requests.put(f"{self.base}/api/settings", json=settings_data, timeout=5)
        self.assertEqual(put_settings.status_code, 200)
        self.assertFalse(put_settings.json()["cleanup_remote_video"])

    def test_device_lifecycle_wifi_pair_tcpip_and_screenshot(self) -> None:
        dev_resp = requests.get(f"{self.base}/api/device", timeout=5)
        self.assertEqual(dev_resp.status_code, 200)
        body = dev_resp.json()
        self.assertEqual(body["device"]["serial"], "USBFAKE01")
        self.assertEqual(body["device"]["state"], "device")
        self.assertEqual(len(body["devices"]), 1)

        # Screenshot returns valid PNG
        shot_resp = requests.get(f"{self.base}/api/device/screenshot", timeout=5)
        self.assertEqual(shot_resp.status_code, 200)
        self.assertEqual(shot_resp.headers.get("content-type"), "image/png")
        img = Image.open(io.BytesIO(shot_resp.content))
        self.assertEqual(img.format, "PNG")

        # Enable TCP/IP
        tcpip_resp = requests.post(
            f"{self.base}/api/device/tcpip",
            json={"serial": "USBFAKE01", "port": 5555},
            timeout=5,
        )
        self.assertEqual(tcpip_resp.status_code, 200)
        self.assertEqual(tcpip_resp.json()["status"], "ok")

        # Pair Android 11+
        pair_resp = requests.post(
            f"{self.base}/api/device/pair",
            json={"host": "192.168.1.50", "port": 37001, "code": "654321"},
            timeout=5,
        )
        self.assertEqual(pair_resp.status_code, 200)
        self.assertEqual(pair_resp.json()["status"], "ok")

        # Connect Wi-Fi
        wifi_resp = requests.post(
            f"{self.base}/api/device/connect-wifi",
            json={"host": "192.168.1.50", "port": 5555},
            timeout=5,
        )
        self.assertEqual(wifi_resp.status_code, 200)
        self.assertEqual(wifi_resp.json()["serial"], "192.168.1.50:5555")
        self.assertEqual(wifi_resp.json()["transport"], "wifi")

        # Failed Wi-Fi connect returns 400
        bad_wifi = requests.post(
            f"{self.base}/api/device/connect-wifi",
            json={"host": "fail.local", "port": 5555},
            timeout=5,
        )
        self.assertEqual(bad_wifi.status_code, 400)

        # Disconnect Wi-Fi
        disc_resp = requests.post(
            f"{self.base}/api/device/disconnect-wifi",
            json={"endpoint": "192.168.1.50:5555"},
            timeout=5,
        )
        self.assertEqual(disc_resp.status_code, 200)

        # Full disconnect returns 200 disconnected on /api/device and 503 on screenshot
        self.backend.simulate_disconnect()
        offline_dev = requests.get(f"{self.base}/api/device", timeout=5)
        self.assertEqual(offline_dev.status_code, 200)
        self.assertEqual(offline_dev.json()["device"]["state"], "disconnected")
        self.assertEqual(offline_dev.json()["devices"], [])

        offline_shot = requests.get(f"{self.base}/api/device/screenshot", timeout=5)
        self.assertEqual(offline_shot.status_code, 503)

    def test_upload_queue_crud_reorder_retry_and_cleanup(self) -> None:
        # Reject unsupported extension
        bad_up = requests.post(
            f"{self.base}/api/upload",
            files={"file": ("malware.txt", b"not-a-video", "text/plain")},
            timeout=5,
        )
        self.assertEqual(bad_up.status_code, 400)

        # Upload valid mp4
        up_resp = requests.post(
            f"{self.base}/api/upload",
            files={"file": ("../my clip.mp4", b"fake-mp4-data", "video/mp4")},
            timeout=5,
        )
        self.assertEqual(up_resp.status_code, 200)
        up_data = up_resp.json()
        self.assertEqual(up_data["video_source"], "uploaded")
        self.assertEqual(up_data["original_filename"], "my clip.mp4")
        uploaded_path = Path(up_data["video_path"])
        self.assertTrue(uploaded_path.is_file())

        # Create local video too
        local_video = self.tmp_dir / "local_clip.mp4"
        local_video.write_bytes(b"local-mp4-bytes")

        item1_resp = requests.post(
            f"{self.base}/api/queue",
            json={
                "title": "Clip 1",
                "video_source": "uploaded",
                "video_path": up_data["video_path"],
                "original_filename": up_data["original_filename"],
                "caption": "Áo thun đẹp",
                "hashtags": ["shopee", "#thoitrang"],
                "product": {"mode": "shop", "query": "Áo thun", "item_index": 0},
                "publish_mode": "draft",
            },
            timeout=5,
        )
        self.assertEqual(item1_resp.status_code, 200)
        id1 = item1_resp.json()["id"]

        item2_resp = requests.post(
            f"{self.base}/api/queue",
            json={
                "title": "Clip 2",
                "video_source": "local_path",
                "video_path": f'"{local_video}"',
                "caption": "Link sản phẩm",
                "hashtags": ["review"],
                "product": {
                    "mode": "link",
                    "product_url": "https://shopee.vn/product/123/456",
                },
                "publish_mode": "publish",
            },
            timeout=5,
        )
        self.assertEqual(item2_resp.status_code, 200)
        id2 = item2_resp.json()["id"]

        # Reorder valid
        re_ok = requests.post(
            f"{self.base}/api/queue/reorder",
            json={"item_ids": [id2, id1]},
            timeout=5,
        )
        self.assertEqual(re_ok.status_code, 200)
        self.assertEqual([it["id"] for it in re_ok.json()["items"]], [id2, id1])

        # Reorder invalid -> 400
        re_bad = requests.post(
            f"{self.base}/api/queue/reorder",
            json={"item_ids": [id2, "nonexistent"]},
            timeout=5,
        )
        self.assertEqual(re_bad.status_code, 400)

        # Patch item
        patch_ok = requests.patch(
            f"{self.base}/api/queue/{id1}",
            json={"caption": "Caption mới", "publish_mode": "publish"},
            timeout=5,
        )
        self.assertEqual(patch_ok.status_code, 200)
        self.assertEqual(patch_ok.json()["caption"], "Caption mới")
        self.assertEqual(patch_ok.json()["publish_mode"], "publish")

        # Patch missing -> 404
        patch_missing = requests.patch(
            f"{self.base}/api/queue/does-not-exist",
            json={"caption": "x"},
            timeout=5,
        )
        self.assertEqual(patch_missing.status_code, 404)

        # Retry endpoint works
        retry_resp = requests.post(f"{self.base}/api/queue/{id1}/retry", timeout=5)
        self.assertEqual(retry_resp.status_code, 200)

        # Delete uploaded item removes file from uploads/
        del_resp = requests.delete(f"{self.base}/api/queue/{id1}", timeout=5)
        self.assertEqual(del_resp.status_code, 200)
        self.assertFalse(uploaded_path.exists())

        del_missing = requests.delete(f"{self.base}/api/queue/{id1}", timeout=5)
        self.assertEqual(del_missing.status_code, 404)

    async def test_runner_conflicts_and_websocket_live_progress(self) -> None:
        local_video = self.tmp_dir / "ws_video.mp4"
        local_video.write_bytes(b"ws-video-content")

        entered = threading.Event()
        release = threading.Event()

        def gate_on_video_tab(dev: FakeUiDevice, action: str) -> None:
            if action == "click:video_tab" and not entered.is_set():
                entered.set()
                release.wait(timeout=4.0)

        self.backend.ui_devices["USBFAKE01"].on_action_hook = gate_on_video_tab

        created = await asyncio.to_thread(
            requests.post,
            f"{self.base}/api/queue",
            json={
                "title": "WS Live Video",
                "video_source": "local_path",
                "video_path": str(local_video),
                "caption": "Video test WS thời gian thực",
                "hashtags": ["shopee", "ws"],
                "product": {"mode": "affiliate", "query": "Tai nghe"},
                "publish_mode": "draft",
            },
            timeout=5,
        )
        self.assertEqual(created.status_code, 200)
        item_id = created.json()["id"]

        seen_types: set[str] = set()
        progress_steps: list[tuple[str, int]] = []
        completed_received = False

        async with websockets.connect(self.server.ws_url) as ws:
            raw_snap = await asyncio.wait_for(ws.recv(), timeout=5.0)
            snap = json.loads(raw_snap)
            self.assertEqual(snap["type"], "snapshot")
            self.assertEqual(snap["device"]["serial"], "USBFAKE01")
            self.assertEqual(len(snap["items"]), 1)

            start_resp = await asyncio.to_thread(
                requests.post,
                f"{self.base}/api/runner/start",
                json={},
                timeout=5,
            )
            self.assertEqual(start_resp.status_code, 200)
            self.assertTrue(start_resp.json()["is_running"])

            self.assertTrue(await asyncio.to_thread(entered.wait, 3.0))

            try:
                # Duplicate start -> 409
                dup_start = await asyncio.to_thread(
                    requests.post,
                    f"{self.base}/api/runner/start",
                    json={},
                    timeout=5,
                )
                self.assertEqual(dup_start.status_code, 409)

                # Mutate running item -> 409
                patch_running = await asyncio.to_thread(
                    requests.patch,
                    f"{self.base}/api/queue/{item_id}",
                    json={"caption": "Blocked"},
                    timeout=5,
                )
                self.assertEqual(patch_running.status_code, 409)

                del_running = await asyncio.to_thread(
                    requests.delete,
                    f"{self.base}/api/queue/{item_id}",
                    timeout=5,
                )
                self.assertEqual(del_running.status_code, 409)
            finally:
                release.set()

            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                raw_msg = await asyncio.wait_for(ws.recv(), timeout=5.0)
                evt = json.loads(raw_msg)
                evt_type = evt.get("type", "")
                seen_types.add(evt_type)
                if evt_type == "item_progress" and evt.get("item_id") == item_id:
                    progress_steps.append(
                        (evt.get("current_step", ""), int(evt.get("progress_percent", 0)))
                    )
                    if evt.get("status") == TaskStatus.COMPLETED.value and evt.get("progress_percent") == 100:
                        completed_received = True
                if (
                    evt_type == "runner_updated"
                    and not evt["runner"]["is_running"]
                    and completed_received
                ):
                    break

        self.assertTrue(completed_received)
        self.assertTrue({"item_progress", "queue_updated", "runner_updated", "log"}.issubset(seen_types))
        self.assertGreaterEqual(len(progress_steps), 3)

        queue_after = await asyncio.to_thread(requests.get, f"{self.base}/api/queue", timeout=5)
        self.assertEqual(queue_after.status_code, 200)
        self.assertEqual(queue_after.json()["items"][0]["status"], "completed")
        self.assertEqual(queue_after.json()["items"][0]["progress_percent"], 100)

        logs_resp = await asyncio.to_thread(requests.get, f"{self.base}/api/logs", timeout=5)
        self.assertEqual(logs_resp.status_code, 200)
        self.assertGreater(len(logs_resp.json()["logs"]), 0)


if __name__ == "__main__":
    unittest.main()
