"""Automated tests for Bulk Folder Import, Spintax/List Captions, CAPTCHA Guard,
Cooldown Delay, Live Touch/JPEG Stream, Scrcpy status, and Agent CLI."""

from __future__ import annotations

import asyncio
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import requests

from app.adb.device_manager import DeviceManager
from app.automation.shopee_bot import ShopeeBot
from app.batch import (
    compute_video_fingerprint,
    expand_spintax,
    generate_batch_captions,
    scan_video_folder,
)
from app.cli import main as cli_main
from app.config import load_selector_config
from app.main import create_app
from app.models import (
    AppSettings,
    ProductAttachment,
    ProductSourceType,
    PublishMode,
    QueueItemCreate,
    TaskStatus,
    VideoSourceType,
)
from app.queue_runner import QueueRunner
from app.storage import LocalStorage
from tests.fakes import FakeAdbBackend, FakeNode, FakeUiDevice, build_shopee_screens
from tests.test_api_ws import _UvicornTestServer


def _make_dummy_video(directory: Path, name: str, content: bytes = b"fake-mp4-data") -> Path:
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


class TestBatchAndCaptions(unittest.TestCase):
    def test_spintax_and_natural_sort_and_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "SanPhamA"
            folder.mkdir()
            v10 = _make_dummy_video(folder, "video_10.mp4", b"content-10")
            v2 = _make_dummy_video(folder, "video_2.mp4", b"content-2")
            v1 = _make_dummy_video(folder, "video_1.mp4", b"content-1")
            (folder / "notes.txt").write_text("ignore me", encoding="utf-8")

            scanned = scan_video_folder(
                str(folder),
                posted_paths={str(v1.resolve())},
                posted_fingerprints={compute_video_fingerprint(v1)},
            )
            self.assertEqual([s.filename for s in scanned], ["video_1.mp4", "video_2.mp4", "video_10.mp4"])
            self.assertTrue(scanned[0].already_posted)
            self.assertFalse(scanned[1].already_posted)
            self.assertFalse(scanned[2].already_posted)

            expanded = expand_spintax("{Review|Mở hộp} {ten_sp} #{stt}", product_name="Áo thun A", index=3)
            self.assertIn("Áo thun A #3", expanded)
            self.assertNotIn("{", expanded)

            caps = generate_batch_captions(
                scanned,
                mode="spintax",
                product_name="Áo thun A",
                template="{Review|Test|Mở hộp|Lên dáng} {ten_sp} {cực xinh|giá hời|sale đậm}",
                seed=42,
            )
            self.assertEqual(len(caps), 3)
            self.assertEqual(len(set(caps)), 3)

            list_caps = generate_batch_captions(
                scanned,
                mode="list",
                caption_lines=["Dòng 1", "Dòng 2"],
            )
            self.assertEqual(list_caps, ["Dòng 1", "Dòng 2", "Dòng 1"])


class TestCaptchaAutoPauseAndCooldown(unittest.TestCase):
    def test_captcha_pauses_queue_without_clicking_captcha(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            video = _make_dummy_video(Path(tmp), "clip1.mp4")

            screens = build_shopee_screens()
            # Replace home screen with Shopee's real CAPTCHA slider screen
            screens["home"] = [
                FakeNode(text="Xác nhận", tag="captcha_title"),
                FakeNode(text="Kéo qua để hoàn thiện bức hình", tag="captcha_prompt"),
            ]
            backend = FakeAdbBackend(
                default_serial="USB-CAPTCHA",
                default_device=FakeUiDevice(serial="USB-CAPTCHA", screens=screens),
            )
            dm = DeviceManager(backend, sleep_fn=lambda _: None)
            storage = LocalStorage(data_dir)
            cfg = load_selector_config()
            cfg.timings.step_delay = 0.0
            cfg.timings.app_launch_wait = 0.0
            cfg.timings.after_push_scan_wait = 0.0

            item = storage.add_item(
                QueueItemCreate(
                    video_source=VideoSourceType.LOCAL_PATH,
                    video_path=str(video),
                    caption="Test CAPTCHA pause",
                    publish_mode=PublishMode.DRAFT,
                )
            )
            runner = QueueRunner(storage, dm, cfg, sleep_fn=lambda _: None)
            events: list[dict] = []
            runner.subscribe(events.append)

            async def _run() -> None:
                runner.attach_loop()
                await runner.start_all()
                await runner.wait_until_idle()

            asyncio.run(_run())

            state = runner.get_runner_state()
            self.assertTrue(state.captcha_paused)
            self.assertTrue(state.is_paused)
            self.assertIn("Xác nhận", state.captcha_message)

            reloaded = storage.get_item(item.id)
            assert reloaded is not None
            self.assertEqual(reloaded.status, TaskStatus.PENDING)
            self.assertEqual(reloaded.current_step, "waiting_captcha")
            self.assertTrue(any(ev.get("type") == "captcha_detected" for ev in events))
            # Verify bot NEVER clicked any CAPTCHA element
            clicked_tags = [entry["tag"] for entry in backend.ui_devices["USB-CAPTCHA"].element_clicks]
            self.assertNotIn("captcha_title", clicked_tags)
            self.assertNotIn("captcha_prompt", clicked_tags)

    def test_cooldown_delay_between_two_videos_and_history_recorded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            v1 = _make_dummy_video(Path(tmp), "v1.mp4", b"video-one")
            v2 = _make_dummy_video(Path(tmp), "v2.mp4", b"video-two")

            backend = FakeAdbBackend(
                default_serial="USB-BATCH",
                default_device=FakeUiDevice(serial="USB-BATCH", screens=build_shopee_screens()),
            )
            dm = DeviceManager(backend, sleep_fn=lambda _: None)
            storage = LocalStorage(data_dir)
            storage.save_settings(
                AppSettings(
                    cleanup_remote_video=False,
                    delay_between_videos_min=15,
                    delay_between_videos_max=15,
                )
            )
            cfg = load_selector_config()
            cfg.timings.step_delay = 0.0
            cfg.timings.app_launch_wait = 0.0
            cfg.timings.after_push_scan_wait = 0.0
            cfg.timings.upload_finish_wait = 0.0

            storage.add_items_bulk(
                [
                    QueueItemCreate(
                        video_source=VideoSourceType.LOCAL_PATH,
                        video_path=str(v1),
                        caption="Clip 1",
                        publish_mode=PublishMode.PUBLISH,
                    ),
                    QueueItemCreate(
                        video_source=VideoSourceType.LOCAL_PATH,
                        video_path=str(v2),
                        caption="Clip 2",
                        publish_mode=PublishMode.PUBLISH,
                    ),
                ]
            )

            slept: list[float] = []
            runner = QueueRunner(storage, dm, cfg, sleep_fn=slept.append)

            async def _run() -> None:
                runner.attach_loop()
                await runner.start_all()
                await runner.wait_until_idle()

            asyncio.run(_run())

            state = runner.get_runner_state()
            self.assertEqual(state.completed_count, 2)
            # Cooldown slept ~15s between v1 and v2 (via chunked sleeps totaling 15.0)
            self.assertAlmostEqual(sum(slept), 15.0, places=2)
            # Posted history tracked both published videos
            paths, fps = storage.get_posted_sets()
            self.assertIn(str(v1.resolve()).lower(), paths)
            self.assertIn(str(v2.resolve()).lower(), paths)
            self.assertEqual(len(fps), 2)

    def test_modern_shopee_link_search_fallback_without_link_tab(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video = _make_dummy_video(Path(tmp), "link_modern.mp4")
            screens = build_shopee_screens()
            # Simulate modern Shopee VN product picker (no separate 'Thêm bằng liên kết' tab)
            screens["product_picker"] = [
                FakeNode(text="Tất cả", tag="tab_all"),
                FakeNode(text="Tìm kiếm sản phẩm", class_name="android.widget.EditText", tag="search_input"),
                FakeNode(text="Thêm", tag="add_first_result"),
                FakeNode(text="Xong", next_screen="caption_screen", tag="confirm_done"),
            ]
            backend = FakeAdbBackend(
                default_serial="USB-LINK",
                default_device=FakeUiDevice(serial="USB-LINK", screens=screens),
            )
            dm = DeviceManager(backend, sleep_fn=lambda _: None)
            cfg = load_selector_config()
            cfg.timings.step_delay = 0.0
            cfg.timings.app_launch_wait = 0.0
            cfg.timings.after_push_scan_wait = 0.0
            cfg.timings.upload_finish_wait = 0.0
            cfg.timings.element_timeout = 0.05

            storage = LocalStorage(Path(tmp) / "data")
            item = storage.add_item(
                QueueItemCreate(
                    video_source=VideoSourceType.LOCAL_PATH,
                    video_path=str(video),
                    caption="Link modern test",
                    product=ProductAttachment(
                        mode=ProductSourceType.LINK,
                        product_url="https://shopee.vn/product/123/456",
                    ),
                    publish_mode=PublishMode.DRAFT,
                )
            )
            bot = ShopeeBot(dm, cfg, sleep_fn=lambda _: None)
            res = bot.run_item(item, AppSettings(cleanup_remote_video=False))
            self.assertEqual(res.status, TaskStatus.COMPLETED)
            dev = backend.ui_devices["USB-LINK"]
            entered_texts = [text for _, text, _ in dev.inputs]
            clicked_tags = [entry["tag"] for entry in dev.element_clicks]
            self.assertIn("https://shopee.vn/product/123/456", entered_texts)
            self.assertIn("66", dev.keyevents)
            self.assertIn("add_first_result", clicked_tags)
            self.assertIn("confirm_done", clicked_tags)


class TestNewApiEndpointsAndCli(unittest.TestCase):
    def test_batch_touch_jpeg_and_cli_workflow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "AoThunA"
            folder.mkdir()
            _make_dummy_video(folder, "clip_1.mp4", b"aaa")
            _make_dummy_video(folder, "clip_2.mp4", b"bbb")

            backend = FakeAdbBackend(
                default_serial="USB-API",
                default_device=FakeUiDevice(serial="USB-API", screens=build_shopee_screens()),
            )
            app = create_app(backend=backend, data_dir=root / "data", sleep_fn=lambda _: None)

            srv = _UvicornTestServer(app)
            srv.start()
            try:
                base = srv.base_url
                # 1. Scan folder API
                scan_resp = requests.post(
                    f"{base}/api/batch/scan-folder",
                    json={
                        "folder_path": str(folder),
                        "caption_mode": "list",
                        "caption_lines": ["Mô tả clip 1", "Mô tả clip 2"],
                        "hashtags": "#shopeevideo #review",
                    },
                    timeout=5,
                )
                self.assertEqual(scan_resp.status_code, 200)
                scan_data = scan_resp.json()
                self.assertEqual(scan_data["total_found"], 2)
                self.assertEqual(scan_data["items"][0]["caption"], "Mô tả clip 1")
                self.assertEqual(scan_data["items"][1]["caption"], "Mô tả clip 2")

                # 2. Enqueue batch API
                enq_resp = requests.post(
                    f"{base}/api/batch/enqueue",
                    json={
                        "items": [
                            {"video_path": it["video_path"], "title": it["suggested_title"], "caption": it["caption"]}
                            for it in scan_data["items"]
                        ],
                        "hashtags": "#shopeevideo #review",
                        "product": {
                            "mode": "link",
                            "product_url": "https://shopee.vn/product/111/222",
                        },
                        "publish_mode": "draft",
                        "delay_between_videos_min": 60,
                        "delay_between_videos_max": 120,
                    },
                    timeout=5,
                )
                self.assertEqual(enq_resp.status_code, 200)
                self.assertEqual(enq_resp.json()["added_count"], 2)

                # Settings updated with delay
                settings = requests.get(f"{base}/api/settings", timeout=5).json()
                self.assertEqual(settings["delay_between_videos_min"], 60)
                self.assertEqual(settings["delay_between_videos_max"], 120)

                # 3. Interactive device controls (tap, swipe, key, open-shopee, scrcpy status, reload selectors)
                self.assertEqual(
                    requests.post(f"{base}/api/device/tap", json={"rx": 0.5, "ry": 0.5}, timeout=5).status_code,
                    200,
                )
                self.assertEqual(
                    requests.post(
                        f"{base}/api/device/swipe",
                        json={"rx1": 0.5, "ry1": 0.8, "rx2": 0.5, "ry2": 0.2, "duration_ms": 250},
                        timeout=5,
                    ).status_code,
                    200,
                )
                self.assertEqual(
                    requests.post(f"{base}/api/device/key", json={"key": "back"}, timeout=5).status_code,
                    200,
                )
                self.assertEqual(
                    requests.post(f"{base}/api/device/open-shopee", json={}, timeout=5).status_code,
                    200,
                )
                self.assertEqual(requests.get(f"{base}/api/device/scrcpy", timeout=5).status_code, 200)
                self.assertEqual(requests.post(f"{base}/api/selectors/reload", timeout=5).status_code, 200)

                # 4. MJPEG stream returns valid multipart JPEG boundary frame
                with requests.get(f"{base}/api/device/stream?fps=5", stream=True, timeout=5) as stream_resp:
                    self.assertEqual(stream_resp.status_code, 200)
                    self.assertIn("multipart/x-mixed-replace", stream_resp.headers.get("content-type", ""))
                    first_chunk = next(stream_resp.iter_content(chunk_size=2048))
                    self.assertIn(b"--frame", first_chunk)
                    self.assertIn(b"image/jpeg", first_chunk)

                # 5. JPEG frame conversion check
                dm: DeviceManager = app.state.device_manager
                jpg = dm.capture_jpeg_frame()
                self.assertTrue(jpg.startswith(b"\xff\xd8"))

                # 6. CLI talking directly to live server (`status`)
                status_buf = io.StringIO()
                with redirect_stdout(status_buf):
                    rc_status = cli_main(["--server", base, "status"])
                self.assertEqual(rc_status, 0)
                status_json = json.loads(status_buf.getvalue())
                self.assertEqual(status_json["mode"], "server")
                self.assertEqual(status_json["runner"]["total_count"], 2)
            finally:
                srv.stop()

            # 7. Agent CLI direct batch-add with JSON captions file (no running server needed)
            captions_file = root / "agent_captions.json"
            captions_file.write_text(
                json.dumps(
                    [
                        {"filename": "clip_1.mp4", "caption": "Agent viết riêng cho clip 1", "hashtags": ["#ai1"]},
                        {"filename": "clip_2.mp4", "caption": "Agent viết riêng cho clip 2", "hashtags": ["#ai2"]},
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            cli_data_dir = root / "cli_data"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main(
                    [
                        "--server",
                        "http://127.0.0.1:1",
                        "--data-dir",
                        str(cli_data_dir),
                        "batch-add",
                        "--folder",
                        str(folder),
                        "--captions-file",
                        str(captions_file),
                        "--product-mode",
                        "link",
                        "--product-url",
                        "https://shopee.vn/product/999/888",
                        "--publish-mode",
                        "draft",
                    ]
                )
            self.assertEqual(rc, 0)
            cli_out = json.loads(buf.getvalue())
            self.assertEqual(cli_out["added_count"], 2)
            self.assertEqual(cli_out["items"][0]["caption"], "Agent viết riêng cho clip 1")
            self.assertEqual(cli_out["items"][1]["hashtags"], ["#ai2"])


if __name__ == "__main__":
    unittest.main()
