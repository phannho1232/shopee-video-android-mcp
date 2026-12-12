"""Automated tests for the 1-Link -> Google Flow (15s/720p) -> Android Shopee pipeline."""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from app.adb.device_manager import DeviceManager
from app.automation.selector_engine import CaptchaDetectedError
from app.cli import main as cli_main
from app.models import PublishMode
from app.pipeline import (
    collect_flow_videos,
    extract_product_from_phone,
    init_project,
    list_projects,
    load_project_state,
    probe_video_file,
    slug_from_shopee_url,
    validate_and_save_plan,
)
from tests.fakes import FakeAdbBackend, FakeNode, FakeUiDevice


def _create_real_vertical_mp4(dest: Path, color: str = "orange") -> bool:
    """Generate a tiny real 1-second 720x1280 H.264/AAC MP4 via ffmpeg if installed."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    proc = subprocess.run(
        [
            ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=c={color}:s=720x1280:d=1",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=44100:cl=stereo",
            "-t",
            "1",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(dest),
        ],
        capture_output=True,
        timeout=20,
    )
    return proc.returncode == 0 and dest.is_file() and dest.stat().st_size > 0


class TestFlowToShopeePipeline(unittest.TestCase):
    def test_slug_init_plan_validation_and_collect_with_real_ffprobe(self) -> None:
        self.assertEqual(
            slug_from_shopee_url("https://shopee.vn/Áo-Thun-Form-Rộng-i.12345.67890"),
            "ao-thun-form-rong",
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            projects_root = root / "projects"
            state = init_project(
                "https://shopee.vn/Ao-Thun-Form-Rong-i.111.222",
                product_name="Áo Thun Form Rộng",
                target_count=2,
                publish_mode=PublishMode.DRAFT,
                projects_root=projects_root,
            )
            pdir = Path(state.project_dir)
            self.assertTrue((pdir / "product.json").is_file())
            self.assertTrue((pdir / "state.json").is_file())
            self.assertEqual(len(list_projects(projects_root)), 1)

            # Reject caption > 150 chars when auto_trim_captions=False
            with self.assertRaises(ValueError):
                validate_and_save_plan(
                    pdir,
                    [
                        {
                            "index": 1,
                            "flow_prompt": "Vertical 9:16 15s 720p showcase",
                            "caption": "A" * 160,
                            "hashtags": ["#shopee"],
                        }
                    ],
                )

            # Valid plan succeeds
            plan_res = validate_and_save_plan(
                pdir,
                [
                    {
                        "index": 1,
                        "angle": "Unboxing",
                        "flow_prompt": "9:16 15s Omni 2 720p unboxing keeping exact product",
                        "title": "Mở hộp áo thun",
                        "caption": "Mở hộp thấy chất cotton cực mát, form đẹp!",
                        "hashtags": ["#shopeevideo", "#review"],
                    },
                    {
                        "index": 2,
                        "angle": "Detail Close-up",
                        "flow_prompt": "9:16 15s Omni 2 720p close-up fabric texture",
                        "title": "Cận chất vải",
                        "caption": "Đường may sắc nét, mặc đi chơi cực xinh!",
                        "hashtags": ["#shopeevideo", "#thoitrang"],
                    },
                ],
            )
            self.assertEqual(plan_res["scene_count"], 2)
            self.assertEqual(load_project_state(pdir).stage, "planned")

            # Generate real 720x1280 MP4 clips via ffmpeg and verify collect + ffprobe + captions.json
            downloads = root / "Downloads"
            downloads.mkdir()
            v1 = downloads / "flow_clip_a.mp4"
            v2 = downloads / "flow_clip_b.mp4"
            created = _create_real_vertical_mp4(v1, "orange") and _create_real_vertical_mp4(v2, "blue")
            self.assertTrue(created, "ffmpeg should generate real 720x1280 test clips")
            # Also drop an exact duplicate download to verify fingerprint dedup skips it
            shutil.copy2(v1, downloads / "flow_clip_a_copy.mp4")

            probe = probe_video_file(v1)
            self.assertTrue(probe.valid)
            self.assertTrue(probe.is_vertical)
            self.assertEqual((probe.width, probe.height), (720, 1280))
            self.assertTrue(probe.has_audio)

            # Corrupt file in Downloads should be rejected cleanly without breaking valid clips
            (downloads / "broken.mp4").write_bytes(b"not-a-real-mp4")

            collect_res = collect_flow_videos(pdir, from_dir=str(downloads), since_minutes=60)
            self.assertEqual(collect_res["total_ready_videos"], 2)
            self.assertEqual(len(collect_res["rejected"]), 1)

            captions = json.loads((pdir / "captions.json").read_text(encoding="utf-8"))
            self.assertEqual(len(captions), 2)
            self.assertEqual(captions[0]["caption"], "Mở hộp thấy chất cotton cực mát, form đẹp!")
            self.assertEqual(captions[1]["hashtags"], ["#shopeevideo", "#thoitrang"])

            # CLI pipeline publish (enqueue only, without --run) links exact Shopee URL
            cli_data = root / "cli_data"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main(
                    [
                        "--server",
                        "http://127.0.0.1:1",
                        "--data-dir",
                        str(cli_data),
                        "pipeline",
                        "publish",
                        "--project",
                        str(pdir),
                        "--publish-mode",
                        "draft",
                        "--delay-min",
                        "60",
                        "--delay-max",
                        "120",
                    ]
                )
            self.assertEqual(rc, 0)
            pub_out = json.loads(buf.getvalue())
            self.assertEqual(pub_out["enqueued"]["added_count"], 2)
            self.assertEqual(
                pub_out["enqueued"]["items"][0]["product"]["product_url"],
                "https://shopee.vn/Ao-Thun-Form-Rong-i.111.222",
            )
            self.assertEqual(load_project_state(pdir).stage, "enqueued")

    def test_extract_product_from_phone_captures_images_and_guards_captcha(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = init_project(
                "https://shopee.vn/product/123/456",
                product_name="Sản phẩm mẫu",
                projects_root=root / "projects",
            )
            pdir = Path(state.project_dir)

            # Normal product screen captures cropped JPEG shots
            backend = FakeAdbBackend(default_serial="USB-EXT")
            dm = DeviceManager(backend, sleep_fn=lambda _: None)
            res = extract_product_from_phone(pdir, dm, wait_seconds=0.01, swipe_gallery_shots=2)
            self.assertEqual(len(res["product"]["image_paths"]), 2)
            for img_p in res["product"]["image_paths"]:
                self.assertTrue(Path(img_p).is_file())

            # CAPTCHA screen must immediately raise CaptchaDetectedError without bypassing
            cap_dev = FakeUiDevice(
                serial="USB-CAP",
                screens={
                    "home": [
                        FakeNode(text="Xác nhận"),
                        FakeNode(text="Kéo qua để hoàn thiện bức hình"),
                    ]
                },
            )
            cap_backend = FakeAdbBackend(default_serial="USB-CAP", default_device=cap_dev)
            cap_dm = DeviceManager(cap_backend, sleep_fn=lambda _: None)
            with self.assertRaises(CaptchaDetectedError):
                extract_product_from_phone(pdir, cap_dm, wait_seconds=0.01, swipe_gallery_shots=1)

    def test_liked_product_mode_bot_and_pipeline_auto_liked(self) -> None:
        from app.automation.shopee_bot import ShopeeBot
        from app.config import load_selector_config
        from app.models import AppSettings, ProductAttachment, ProductSourceType, QueueItemCreate, TaskStatus, VideoSourceType
        from app.pipeline import ProductMeta, save_product_meta
        from app.storage import LocalStorage
        from tests.fakes import build_shopee_screens

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "liked_clip.mp4"
            video.write_bytes(b"fake-video-liked")

            screens = build_shopee_screens()
            screens["product_picker"] = [
                FakeNode(text="Shop của tôi", tag="tab_shop"),
                FakeNode(text="Đã thích", next_screen="liked_list", tag="tab_liked"),
                FakeNode(text="Tiếp thị liên kết", tag="tab_aff"),
            ]
            screens["liked_list"] = [
                FakeNode(text="Thêm", tag="liked_add_0"),
                FakeNode(text="Xong", next_screen="caption_screen", tag="liked_done"),
            ]

            backend = FakeAdbBackend(
                default_serial="USB-LIKED",
                default_device=FakeUiDevice(serial="USB-LIKED", screens=screens),
            )
            dm = DeviceManager(backend, sleep_fn=lambda _: None)
            cfg = load_selector_config()
            cfg.timings.step_delay = 0.0
            cfg.timings.app_launch_wait = 0.0
            cfg.timings.after_push_scan_wait = 0.0
            cfg.timings.upload_finish_wait = 0.0
            cfg.timings.element_timeout = 0.05

            storage = LocalStorage(root / "data")
            item = storage.add_item(
                QueueItemCreate(
                    video_source=VideoSourceType.LOCAL_PATH,
                    video_path=str(video),
                    caption="Test gắn SP qua tab Đã thích",
                    product=ProductAttachment(mode=ProductSourceType.LIKED, item_index=0),
                    publish_mode=PublishMode.DRAFT,
                )
            )
            bot = ShopeeBot(dm, cfg, sleep_fn=lambda _: None)
            res = bot.run_item(item, AppSettings(cleanup_remote_video=False))
            self.assertEqual(res.status, TaskStatus.COMPLETED)
            clicked = [c["tag"] for c in backend.ui_devices["USB-LIKED"].element_clicks]
            self.assertIn("tab_liked", clicked)
            self.assertIn("liked_add_0", clicked)
            self.assertIn("liked_done", clicked)

            # Pipeline publish defaults to 'liked' when product.json has liked_on_shopee=True
            state = init_project(
                "https://shopee.vn/product/77/88",
                product_name="SP Hoa Hồng Xtra",
                projects_root=root / "projects",
            )
            pdir = Path(state.project_dir)
            save_product_meta(
                pdir,
                ProductMeta(
                    product_url="https://shopee.vn/product/77/88",
                    product_name="SP Hoa Hồng Xtra",
                    commission_rate="16%",
                    liked_on_shopee=True,
                ),
            )
            (pdir / "videos" / "01_test.mp4").write_bytes(b"clip-bytes")
            (pdir / "captions.json").write_text(
                json.dumps([{"filename": "01_test.mp4", "caption": "Review SP Xtra", "hashtags": ["#shopeevideo"]}]),
                encoding="utf-8",
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main(
                    [
                        "--server",
                        "http://127.0.0.1:1",
                        "--data-dir",
                        str(root / "cli_data"),
                        "pipeline",
                        "publish",
                        "--project",
                        str(pdir),
                    ]
                )
            self.assertEqual(rc, 0)
            out = json.loads(buf.getvalue())
            self.assertEqual(out["enqueued"]["items"][0]["product"]["mode"], "liked")


if __name__ == "__main__":
    unittest.main()
