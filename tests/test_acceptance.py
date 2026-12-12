"""Black-box acceptance tests verifying R1-R4 and all Acceptance Criteria."""

from __future__ import annotations

import asyncio
import json
import re
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

import requests
import uvicorn
import websockets

from app.config import DEFAULT_ADB_PATH, DEFAULT_SELECTORS_PATH, PROJECT_ROOT, load_selector_config
from app.main import create_app
from app.models import TaskStatus
from tests.fakes import FakeAdbBackend, FakeUiDevice


def _fast_selector_config():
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


class _UvicornAcceptanceServer:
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
        raise RuntimeError("Uvicorn server failed to start in time")

    def stop(self) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=10.0)
        try:
            self._sock.close()
        except OSError:
            pass


class TestLaunchersDocsAndEnvironment(unittest.TestCase):
    """Verify R4 deliverables: bundled ADB, config preservation, launchers, and Vietnamese docs."""

    def test_bundled_adb_executable_and_configs_present(self) -> None:
        self.assertTrue(DEFAULT_ADB_PATH.is_file())
        self.assertTrue(DEFAULT_SELECTORS_PATH.is_file())
        self.assertTrue((PROJECT_ROOT / "requirements.txt").is_file())

        proc = subprocess.run(
            [str(DEFAULT_ADB_PATH), "version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Android Debug Bridge", proc.stdout)

    def test_windows_launchers_and_python_module_entrypoint(self) -> None:
        run_bat = (PROJECT_ROOT / "run.bat").read_text(encoding="utf-8")
        start_ps1 = (PROJECT_ROOT / "start.ps1").read_text(encoding="utf-8")

        self.assertIn(".venv\\Scripts\\python.exe", run_bat)
        self.assertIn("-m app", run_bat)
        self.assertIn("http://127.0.0.1:8000", run_bat)

        self.assertIn(".venv\\Scripts\\python.exe", start_ps1)
        self.assertIn("-m app", start_ps1)
        self.assertIn("http://127.0.0.1:8000", start_ps1)

        import app.__main__ as app_entry
        import app.main as app_main

        self.assertTrue(callable(app_entry.main))
        self.assertIsNotNone(app_main.app)

    def test_readme_contains_usb_wifi_adb_webui_and_shopee_instructions(self) -> None:
        readme_path = PROJECT_ROOT / "README.md"
        self.assertTrue(readme_path.is_file())
        readme = readme_path.read_text(encoding="utf-8")
        lowered = readme.lower()

        # USB Debugging & authorization
        self.assertIn("usb debugging", lowered)
        self.assertIn("gỡ lỗi usb", lowered)

        # Wi-Fi ADB (both TCP/IP 5555 and Android 11+ adb pair)
        self.assertIn("5555", readme)
        self.assertIn("adb pair", lowered)
        self.assertIn("wi-fi adb", lowered)

        # Launchers & Web UI
        self.assertIn("run.bat", readme)
        self.assertIn("start.ps1", readme)
        self.assertIn("127.0.0.1:8000", readme)

        # Shopee live workflow & safe Draft testing
        self.assertIn("com.shopee.vn", readme)
        self.assertIn("lưu nháp", lowered)
        self.assertIn("shopee_selectors.json", readme)


class TestWebUiAssetsAndWiring(unittest.TestCase):
    """Verify static Web UI files are served by FastAPI and wired to real API/WS contracts."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name) / "data"
        self.backend = FakeAdbBackend(default_serial="USBTEST01")
        self.app = create_app(
            backend=self.backend,
            data_dir=self.data_dir,
            selector_config=_fast_selector_config(),
            sleep_fn=lambda _: None,
        )
        self.server = _UvicornAcceptanceServer(self.app)
        self.server.start()

    def tearDown(self) -> None:
        self.server.stop()
        self._tmp.cleanup()

    def test_static_assets_served_and_dom_ids_wired_to_endpoints(self) -> None:
        html_resp = requests.get(f"{self.server.base_url}/", timeout=5)
        css_resp = requests.get(f"{self.server.base_url}/static/styles.css", timeout=5)
        js_resp = requests.get(f"{self.server.base_url}/static/app.js", timeout=5)

        self.assertEqual(html_resp.status_code, 200)
        self.assertIn("text/html", html_resp.headers.get("content-type", ""))
        self.assertEqual(css_resp.status_code, 200)
        self.assertIn("text/css", css_resp.headers.get("content-type", ""))
        self.assertEqual(js_resp.status_code, 200)
        self.assertIn("javascript", js_resp.headers.get("content-type", ""))

        html = html_resp.text
        js = js_resp.text

        self.assertIn('/static/styles.css', html)
        self.assertIn('/static/app.js', html)

        # Every getElementById("...") in app.js must correspond to an id="..." in index.html
        referenced_ids = set(re.findall(r'document\.getElementById\("([^"]+)"\)', js))
        self.assertGreater(len(referenced_ids), 20)
        html_ids = set(re.findall(r'id="([^"]+)"', html))
        missing_ids = referenced_ids - html_ids
        self.assertEqual(missing_ids, set(), f"Missing DOM IDs in index.html: {missing_ids}")

        # Verify app.js wires to all expected backend endpoints & WS path
        expected_endpoints = [
            "/api/device",
            "/api/device/connect-wifi",
            "/api/device/disconnect-wifi",
            "/api/device/tcpip",
            "/api/device/pair",
            "/api/device/screenshot",
            "/api/settings",
            "/api/upload",
            "/api/queue",
            "/api/queue/reorder",
            "/api/runner/start",
            "/api/runner/pause",
            "/api/runner/stop",
            "/ws",
        ]
        for ep in expected_endpoints:
            self.assertIn(ep, js, f"Expected endpoint {ep} in app.js")

        # Verify all product attachment & publish modes appear in index.html
        for mode_val in ('value="none"', 'value="shop"', 'value="affiliate"', 'value="link"'):
            self.assertIn(mode_val, html)
        for pub_val in ('value="draft"', 'value="publish"'):
            self.assertIn(pub_val, html)


class TestEndToEndAcceptanceFlow(unittest.IsolatedAsyncioTestCase):
    """Black-box acceptance test covering multi-item Shop/Affiliate/Link + Draft/Publish + Restart."""

    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.data_dir = self.tmp_dir / "data"
        self.backend = FakeAdbBackend(default_serial="USBACCEPT01")
        self.app = create_app(
            backend=self.backend,
            data_dir=self.data_dir,
            selector_config=_fast_selector_config(),
            sleep_fn=lambda _: None,
        )
        self.server = _UvicornAcceptanceServer(self.app)
        await asyncio.to_thread(self.server.start)
        self.base = self.server.base_url

    async def asyncTearDown(self) -> None:
        await asyncio.to_thread(self.server.stop)
        self._tmp.cleanup()

    async def test_multi_item_wifi_upload_pause_resume_all_branches_and_restart(self) -> None:
        # 1. Connect Wi-Fi ADB and prefer the Wi-Fi device in settings
        wifi_resp = await asyncio.to_thread(
            requests.post,
            f"{self.base}/api/device/connect-wifi",
            json={"host": "192.168.10.88", "port": 5555},
            timeout=5,
        )
        self.assertEqual(wifi_resp.status_code, 200)
        wifi_serial = wifi_resp.json()["serial"]
        self.assertEqual(wifi_serial, "192.168.10.88:5555")

        settings_resp = await asyncio.to_thread(requests.get, f"{self.base}/api/settings", timeout=5)
        settings = settings_resp.json()
        settings["preferred_serial"] = wifi_serial
        settings["cleanup_remote_video"] = True
        put_resp = await asyncio.to_thread(
            requests.put, f"{self.base}/api/settings", json=settings, timeout=5
        )
        self.assertEqual(put_resp.status_code, 200)

        # 2. Prepare 3 videos: 1 uploaded via /api/upload, 2 via local_path
        up_resp = await asyncio.to_thread(
            requests.post,
            f"{self.base}/api/upload",
            files={"file": ("shop_video.mp4", b"shop-bytes", "video/mp4")},
            timeout=5,
        )
        self.assertEqual(up_resp.status_code, 200)
        up_data = up_resp.json()

        local_aff = self.tmp_dir / "affiliate_clip.mp4"
        local_link = self.tmp_dir / "link_clip.mp4"
        local_aff.write_bytes(b"affiliate-bytes")
        local_link.write_bytes(b"link-bytes")

        # Add Shop (Publish), Affiliate (Draft), Link (Publish)
        r_shop = await asyncio.to_thread(
            requests.post,
            f"{self.base}/api/queue",
            json={
                "title": "Video Shop",
                "video_source": "uploaded",
                "video_path": up_data["video_path"],
                "original_filename": up_data["original_filename"],
                "caption": "Áo khoác chống nắng",
                "hashtags": ["shopee", "aochongnang"],
                "product": {"mode": "shop", "query": "Áo khoác", "item_index": 1},
                "publish_mode": "publish",
            },
            timeout=5,
        )
        r_aff = await asyncio.to_thread(
            requests.post,
            f"{self.base}/api/queue",
            json={
                "title": "Video Affiliate",
                "video_source": "local_path",
                "video_path": str(local_aff),
                "caption": "Tai nghe không dây",
                "hashtags": ["affiliate"],
                "product": {"mode": "affiliate", "query": "Tai nghe", "item_index": 0},
                "publish_mode": "draft",
            },
            timeout=5,
        )
        r_link = await asyncio.to_thread(
            requests.post,
            f"{self.base}/api/queue",
            json={
                "title": "Video Link",
                "video_source": "local_path",
                "video_path": str(local_link),
                "caption": "Đèn bàn học",
                "hashtags": ["review", "giadung"],
                "product": {
                    "mode": "link",
                    "product_url": "https://shopee.vn/product/111/222",
                },
                "publish_mode": "publish",
            },
            timeout=5,
        )
        self.assertEqual(r_shop.status_code, 200)
        self.assertEqual(r_aff.status_code, 200)
        self.assertEqual(r_link.status_code, 200)
        id_shop = r_shop.json()["id"]
        id_aff = r_aff.json()["id"]
        id_link = r_link.json()["id"]

        # Gate first item so we can verify HTTP /api/runner/pause mid-queue
        entered_first = threading.Event()
        release_first = threading.Event()

        def gate_first(dev: FakeUiDevice, action: str) -> None:
            if action == "click:video_tab" and not entered_first.is_set():
                entered_first.set()
                release_first.wait(timeout=5.0)

        wifi_dev = self.backend.ui_devices[wifi_serial]
        wifi_dev.on_action_hook = gate_first

        async with websockets.connect(self.server.ws_url) as ws:
            snap = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
            self.assertEqual(snap["type"], "snapshot")
            self.assertEqual(snap["device"]["serial"], wifi_serial)
            self.assertEqual(len(snap["items"]), 3)

            # Start all, pause while item 1 is running
            start_resp = await asyncio.to_thread(
                requests.post, f"{self.base}/api/runner/start", json={}, timeout=5
            )
            self.assertEqual(start_resp.status_code, 200)
            self.assertTrue(await asyncio.to_thread(entered_first.wait, 3.0))

            pause_resp = await asyncio.to_thread(
                requests.post, f"{self.base}/api/runner/pause", timeout=5
            )
            self.assertEqual(pause_resp.status_code, 200)
            self.assertTrue(pause_resp.json()["is_paused"])
            release_first.set()

            # Wait until runner finishes item 1 and pauses
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                evt = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
                if evt.get("type") == "runner_updated" and not evt["runner"]["is_running"]:
                    break

            q_paused = (await asyncio.to_thread(requests.get, f"{self.base}/api/queue", timeout=5)).json()
            statuses_paused = {it["id"]: it["status"] for it in q_paused["items"]}
            self.assertEqual(statuses_paused[id_shop], TaskStatus.COMPLETED.value)
            self.assertEqual(statuses_paused[id_aff], TaskStatus.PENDING.value)
            self.assertEqual(statuses_paused[id_link], TaskStatus.PENDING.value)
            self.assertTrue(q_paused["runner"]["is_paused"])

            # Resume remaining 2 items
            resume_resp = await asyncio.to_thread(
                requests.post, f"{self.base}/api/runner/start", json={}, timeout=5
            )
            self.assertEqual(resume_resp.status_code, 200)

            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                evt = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
                if (
                    evt.get("type") == "runner_updated"
                    and not evt["runner"]["is_running"]
                    and evt["runner"]["completed_count"] == 3
                ):
                    break

        q_final = (await asyncio.to_thread(requests.get, f"{self.base}/api/queue", timeout=5)).json()
        self.assertEqual(q_final["runner"]["completed_count"], 3)
        self.assertEqual(q_final["runner"]["failed_count"], 0)
        for item in q_final["items"]:
            self.assertEqual(item["status"], "completed")
            self.assertEqual(item["progress_percent"], 100)

        # Verify observable device automation side effects for all 3 branches
        self.assertEqual(len(wifi_dev.pushed_files), 3)
        self.assertEqual(sum(1 for cmd in wifi_dev.shell_commands if cmd.startswith("rm -f ")), 3)

        clicked_tags = [c["tag"] for c in wifi_dev.element_clicks]
        self.assertIn("product_tab_shop", clicked_tags)
        self.assertIn("product_tab_affiliate", clicked_tags)
        self.assertIn("product_tab_link", clicked_tags)
        self.assertIn("product_import_link_btn", clicked_tags)
        self.assertEqual(clicked_tags.count("publish_btn"), 2)
        self.assertEqual(clicked_tags.count("draft_btn"), 1)

        input_texts = [val for _, val, _ in wifi_dev.inputs]
        self.assertIn("Áo khoác chống nắng\n\n#shopee #aochongnang", input_texts)
        self.assertIn("Tai nghe không dây\n\n#affiliate", input_texts)
        self.assertIn("Đèn bàn học\n\n#review #giadung", input_texts)
        self.assertIn("https://shopee.vn/product/111/222", input_texts)

        # Verify persistence across server restart
        await asyncio.to_thread(self.server.stop)
        restarted_app = create_app(
            backend=self.backend,
            data_dir=self.data_dir,
            selector_config=_fast_selector_config(),
            sleep_fn=lambda _: None,
        )
        self.server = _UvicornAcceptanceServer(restarted_app)
        await asyncio.to_thread(self.server.start)
        self.base = self.server.base_url

        persisted_q = (await asyncio.to_thread(requests.get, f"{self.base}/api/queue", timeout=5)).json()
        self.assertEqual(len(persisted_q["items"]), 3)
        self.assertEqual(persisted_q["runner"]["completed_count"], 3)

    async def test_http_single_run_stop_and_retry(self) -> None:
        clip = self.tmp_dir / "stop_clip.mp4"
        clip.write_bytes(b"stop-clip-bytes")

        created = await asyncio.to_thread(
            requests.post,
            f"{self.base}/api/queue",
            json={
                "title": "Stop Test Clip",
                "video_source": "local_path",
                "video_path": str(clip),
                "caption": "Test dừng khẩn cấp",
                "hashtags": ["test"],
                "product": {"mode": "none"},
                "publish_mode": "draft",
            },
            timeout=5,
        )
        self.assertEqual(created.status_code, 200)
        item_id = created.json()["id"]

        entered = threading.Event()
        release = threading.Event()

        def gate(dev: FakeUiDevice, action: str) -> None:
            if action == "click:video_tab":
                entered.set()
                release.wait(timeout=5.0)

        self.backend.ui_devices["USBACCEPT01"].on_action_hook = gate

        start_single = await asyncio.to_thread(
            requests.post,
            f"{self.base}/api/runner/start",
            json={"item_id": item_id},
            timeout=5,
        )
        self.assertEqual(start_single.status_code, 200)
        self.assertTrue(await asyncio.to_thread(entered.wait, 3.0))

        # Trigger HTTP /api/runner/stop while releasing the gated click
        def _do_stop() -> requests.Response:
            return requests.post(f"{self.base}/api/runner/stop", timeout=5)

        stop_future = asyncio.create_task(asyncio.to_thread(_do_stop))
        await asyncio.sleep(0.05)
        release.set()
        stop_resp = await stop_future
        self.assertEqual(stop_resp.status_code, 200)
        self.assertFalse(stop_resp.json()["is_running"])

        q_after_stop = (await asyncio.to_thread(requests.get, f"{self.base}/api/queue", timeout=5)).json()
        self.assertEqual(q_after_stop["items"][0]["status"], "cancelled")

        # Retry resets back to pending
        retry_resp = await asyncio.to_thread(
            requests.post, f"{self.base}/api/queue/{item_id}/retry", timeout=5
        )
        self.assertEqual(retry_resp.status_code, 200)
        self.assertEqual(retry_resp.json()["status"], "pending")


if __name__ == "__main__":
    unittest.main()
