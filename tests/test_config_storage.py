"""Unit tests for M1 Foundation: config, models, and storage."""

from __future__ import annotations

import asyncio
import io
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

from pydantic import ValidationError

from app.config import (
    DEFAULT_ADB_PATH,
    DEFAULT_DATA_DIR,
    DEFAULT_SELECTORS_PATH,
    PROJECT_ROOT,
    REQUIRED_SELECTOR_STEPS,
    SelectorConfig,
    ensure_adb_env,
    load_selector_config,
)
from app.models import (
    AppSettings,
    DeviceConnectionState,
    DeviceInfo,
    LogEntry,
    ProductAttachment,
    ProductSourceType,
    PublishMode,
    QueueItemCreate,
    QueueItemUpdate,
    RunnerState,
    TaskStatus,
    VideoSourceType,
    format_full_caption,
    normalize_hashtags,
)
from app.storage import (
    CRASH_RECOVERY_ERROR_MESSAGE,
    InvalidReorderError,
    InvalidVideoFileError,
    ItemNotFoundError,
    ItemRunningError,
    LocalStorage,
    sanitize_upload_filename,
    validate_local_video_path,
)


class _DummyUploadFile:
    """Minimal async UploadFile-like object for testing save_upload_file."""

    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = list(chunks)
        self._idx = 0

    async def read(self, size: int = -1) -> bytes:
        if self._idx >= len(self._chunks):
            return b""
        chunk = self._chunks[self._idx]
        self._idx += 1
        return chunk


class TestConfig(unittest.TestCase):
    def test_project_paths_and_adb_env(self) -> None:
        self.assertTrue(PROJECT_ROOT.is_dir())
        self.assertTrue(DEFAULT_ADB_PATH.is_file(), f"Missing bundled adb.exe at {DEFAULT_ADB_PATH}")
        self.assertTrue(DEFAULT_SELECTORS_PATH.is_file())
        self.assertEqual(DEFAULT_DATA_DIR, PROJECT_ROOT / "data")

        old_adb = os.environ.get("ADBUTILS_ADB_PATH")
        old_path = os.environ.get("PATH", "")

        def restore_env() -> None:
            if old_adb is None:
                os.environ.pop("ADBUTILS_ADB_PATH", None)
            else:
                os.environ["ADBUTILS_ADB_PATH"] = old_adb
            os.environ["PATH"] = old_path

        self.addCleanup(restore_env)

        os.environ.pop("ADBUTILS_ADB_PATH", None)
        os.environ["PATH"] = "C:\\Windows\\System32"

        resolved = ensure_adb_env()
        self.assertEqual(resolved, DEFAULT_ADB_PATH.resolve())
        self.assertEqual(os.environ["ADBUTILS_ADB_PATH"], str(DEFAULT_ADB_PATH.resolve()))
        path_parts = os.environ["PATH"].split(os.pathsep)
        self.assertEqual(path_parts[0], str(DEFAULT_ADB_PATH.resolve().parent))

        # Calling a second time must not duplicate parent_dir in PATH
        ensure_adb_env()
        path_parts_after = os.environ["PATH"].split(os.pathsep)
        self.assertEqual(path_parts_after.count(str(DEFAULT_ADB_PATH.resolve().parent)), 1)

    def test_ensure_adb_env_missing_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "adb.exe"
            with self.assertRaises(FileNotFoundError):
                ensure_adb_env(missing)

    def test_load_real_shopee_selectors(self) -> None:
        cfg = load_selector_config(DEFAULT_SELECTORS_PATH)
        self.assertEqual(cfg.app_package, "com.shopee.vn")
        self.assertEqual(cfg.remote_video_dir, "/sdcard/DCIM/Camera")

        self.assertEqual(cfg.timings.step_delay, 1.2)
        self.assertEqual(cfg.timings.after_push_scan_wait, 2.0)
        self.assertEqual(cfg.timings.app_launch_wait, 5.0)
        self.assertEqual(cfg.timings.element_timeout, 10.0)
        self.assertEqual(cfg.timings.upload_finish_wait, 8.0)
        self.assertEqual(cfg.timings.cleanup_delay, 45.0)

        self.assertGreaterEqual(len(cfg.popups_dismiss), 15)
        self.assertIn({"text": "Cho phép"}, cfg.popups_dismiss)

        self.assertEqual(len(REQUIRED_SELECTOR_STEPS), 18)
        for step_name in REQUIRED_SELECTOR_STEPS:
            self.assertIn(step_name, cfg.steps)
            self.assertGreater(len(cfg.steps[step_name].selectors), 0)

        self.assertEqual(cfg.steps["video_tab"].fallback_ratio, (0.5, 0.96))
        self.assertIsNone(cfg.steps["video_subtab"].fallback_ratio)
        self.assertEqual(cfg.steps["publish_btn"].fallback_ratio, (0.74, 0.94))
        self.assertEqual(cfg.steps["draft_btn"].fallback_ratio, (0.26, 0.94))

    def test_selector_config_validation_rejects_invalid_schema(self) -> None:
        raw = json.loads(DEFAULT_SELECTORS_PATH.read_text(encoding="utf-8"))

        missing_step = json.loads(json.dumps(raw))
        del missing_step["steps"]["draft_btn"]
        with self.assertRaises(ValidationError):
            SelectorConfig.model_validate(missing_step)

        bad_key = json.loads(json.dumps(raw))
        bad_key["steps"]["video_tab"]["selectors"].append({"xpath": "//bad"})
        with self.assertRaises(ValidationError):
            SelectorConfig.model_validate(bad_key)

        bad_ratio = json.loads(json.dumps(raw))
        bad_ratio["steps"]["video_tab"]["fallback_ratio"] = [1.5, 0.5]
        with self.assertRaises(ValidationError):
            SelectorConfig.model_validate(bad_ratio)


class TestModels(unittest.TestCase):
    def test_product_attachment_link_validation(self) -> None:
        with self.assertRaises(ValidationError):
            ProductAttachment(mode=ProductSourceType.LINK, product_url="   ")

        valid_link = ProductAttachment(
            mode=ProductSourceType.LINK,
            product_url="  https://shopee.vn/product/123/456  ",
        )
        self.assertEqual(valid_link.product_url, "https://shopee.vn/product/123/456")

        shop = ProductAttachment(mode=ProductSourceType.SHOP, query="  Áo thun  ", item_index=2)
        self.assertEqual(shop.query, "Áo thun")
        self.assertEqual(shop.item_index, 2)

        with self.assertRaises(ValidationError):
            ProductAttachment(mode=ProductSourceType.SHOP, item_index=51)

    def test_hashtag_normalization_and_caption_formatting(self) -> None:
        tags = normalize_hashtags(["  shopee  ", "#FlashSale", "#deal hot, #SHOPEE", "", "###"])
        self.assertEqual(tags, ["#shopee", "#FlashSale", "#deal", "#hot"])

        full = format_full_caption("  Áo đẹp giá rẻ mỗi ngày!  ", tags)
        self.assertEqual(full, "Áo đẹp giá rẻ mỗi ngày!\n\n#shopee #FlashSale #deal #hot")

        self.assertEqual(format_full_caption("Chỉ có mô tả", []), "Chỉ có mô tả")
        self.assertEqual(format_full_caption("   ", ["tag1", "#tag2"]), "#tag1 #tag2")
        self.assertEqual(format_full_caption("", []), "")

    def test_queue_item_and_status_models(self) -> None:
        create = QueueItemCreate(
            video_source=VideoSourceType.LOCAL_PATH,
            video_path="D:\\videos\\clip.mp4",
            caption="Review sản phẩm",
            hashtags="shopee, #xuhuong",
            publish_mode=PublishMode.DRAFT,
        )
        self.assertEqual(create.hashtags, ["#shopee", "#xuhuong"])

        device = DeviceInfo(
            serial="192.168.1.55:5555",
            transport="wifi",
            state=DeviceConnectionState.DEVICE,
            model="Pixel 7",
        )
        self.assertEqual(device.state, DeviceConnectionState.DEVICE)

        settings = AppSettings()
        self.assertEqual(settings.port, 8000)
        self.assertTrue(settings.cleanup_remote_video)
        self.assertTrue(settings.use_fallback_ratio)

        runner = RunnerState(is_running=True, total_count=3, pending_count=2)
        self.assertTrue(runner.is_running)

        log = LogEntry(level="INFO", item_id="abc", step="publish_btn", message="Đã đăng")
        self.assertEqual(log.level, "INFO")


class TestStorage(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.data_dir = self.tmp_dir / "data"
        self.storage = LocalStorage(self.data_dir)

        self.local_video = self.tmp_dir / "sample_shop.mp4"
        self.local_video.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 128)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_validate_local_video_path_strips_windows_quotes(self) -> None:
        quoted_double = f'"{self.local_video}"'
        quoted_single = f"'{self.local_video}'"
        self.assertEqual(validate_local_video_path(quoted_double), self.local_video.resolve())
        self.assertEqual(validate_local_video_path(quoted_single), self.local_video.resolve())

        empty_file = self.tmp_dir / "empty.mp4"
        empty_file.write_bytes(b"")
        with self.assertRaises(InvalidVideoFileError):
            validate_local_video_path(str(empty_file))

        bad_ext = self.tmp_dir / "note.txt"
        bad_ext.write_text("hello", encoding="utf-8")
        with self.assertRaises(InvalidVideoFileError):
            validate_local_video_path(str(bad_ext))

        with self.assertRaises(InvalidVideoFileError):
            validate_local_video_path(str(self.tmp_dir / "missing.mp4"))

    def test_sanitize_and_stream_upload(self) -> None:
        safe_name, orig = sanitize_upload_filename("..\\..\\C:\\evil\\Video Tên Việt (1).MOV")
        self.assertTrue(safe_name.endswith(".mov"))
        self.assertNotIn("..", safe_name)
        self.assertNotIn("/", safe_name)
        self.assertNotIn("\\", safe_name)
        self.assertEqual(orig, "Video Tên Việt (1).MOV")

        for bad_name in ["../../shell.exe", ".mp4", "", "noext", "script.py"]:
            with self.assertRaises(InvalidVideoFileError):
                sanitize_upload_filename(bad_name)

        dest, basename = self.storage.save_upload_stream(
            "../demo clip.mp4", io.BytesIO(b"fake-video-bytes")
        )
        self.assertTrue(dest.is_file())
        self.assertTrue(dest.resolve().is_relative_to(self.storage.uploads_dir))
        self.assertEqual(basename, "demo clip.mp4")

        # Empty stream rejected and leaves no file
        with self.assertRaises(InvalidVideoFileError):
            self.storage.save_upload_stream("empty.mp4", io.BytesIO(b""))

        # Async save_upload_file
        async_dest, async_base = asyncio.run(
            self.storage.save_upload_file(
                "async_clip.mkv", _DummyUploadFile([b"chunk1", b"chunk2"])
            )
        )
        self.assertTrue(async_dest.is_file())
        self.assertEqual(async_dest.read_bytes(), b"chunk1chunk2")
        self.assertEqual(async_base, "async_clip.mkv")

    def test_queue_crud_reorder_retry_and_upload_cleanup(self) -> None:
        uploaded_path, orig_name = self.storage.save_upload_stream(
            "product_demo.mp4", io.BytesIO(b"video-data-123")
        )

        item1 = self.storage.add_item(
            QueueItemCreate(
                video_source=VideoSourceType.LOCAL_PATH,
                video_path=f'"{self.local_video}"',
                caption="Video 1",
                hashtags=["shopee", "sale"],
            )
        )
        item2 = self.storage.add_item(
            QueueItemCreate(
                video_source=VideoSourceType.UPLOADED,
                video_path=str(uploaded_path),
                original_filename=orig_name,
                caption="Video 2",
                product=ProductAttachment(mode=ProductSourceType.SHOP, query="Giày"),
            )
        )
        item3 = self.storage.add_item(
            QueueItemCreate(
                video_source=VideoSourceType.UPLOADED,
                video_path=str(uploaded_path),
                original_filename=orig_name,
                caption="Video 3 sharing same upload",
            )
        )

        self.assertEqual([i.id for i in self.storage.list_items()], [item1.id, item2.id, item3.id])
        self.assertEqual(item1.title, self.local_video.name)

        # Reorder
        reordered = self.storage.reorder_items([item3.id, item1.id, item2.id])
        self.assertEqual([i.id for i in reordered], [item3.id, item1.id, item2.id])

        with self.assertRaises(InvalidReorderError):
            self.storage.reorder_items([item1.id, item1.id, item2.id])
        with self.assertRaises(InvalidReorderError):
            self.storage.reorder_items([item1.id, "nonexistent"])

        # Edit
        updated = self.storage.update_item(
            item1.id,
            QueueItemUpdate(caption="Updated caption", publish_mode=PublishMode.DRAFT),
        )
        self.assertEqual(updated.caption, "Updated caption")
        self.assertEqual(updated.publish_mode, PublishMode.DRAFT)

        # Running item guards
        self.storage.update_item_status(
            item1.id, status=TaskStatus.RUNNING, current_step="caption_input", progress_percent=65
        )
        with self.assertRaises(ItemRunningError):
            self.storage.update_item(item1.id, QueueItemUpdate(caption="Blocked"))
        with self.assertRaises(ItemRunningError):
            self.storage.delete_item(item1.id)
        with self.assertRaises(ItemRunningError):
            self.storage.retry_item(item1.id)

        # Fail then retry
        self.storage.update_item_status(
            item1.id, status=TaskStatus.FAILED, error_message="Element missing"
        )
        retried = self.storage.retry_item(item1.id)
        self.assertEqual(retried.status, TaskStatus.PENDING)
        self.assertEqual(retried.retry_count, 1)
        self.assertEqual(retried.error_message, "")
        self.assertEqual(retried.progress_percent, 0)

        # Deleting item2 keeps uploaded_path because item3 still references it
        self.storage.delete_item(item2.id)
        self.assertTrue(uploaded_path.exists())

        # Deleting item3 removes unreferenced uploaded_path
        self.storage.delete_item(item3.id)
        self.assertFalse(uploaded_path.exists())

        # Deleting local_path item NEVER deletes the original PC video file
        self.storage.delete_item(item1.id)
        self.assertTrue(self.local_video.exists())

        with self.assertRaises(ItemNotFoundError):
            self.storage.delete_item("does-not-exist")

    def test_crash_recovery_on_load_queue(self) -> None:
        item_running = self.storage.add_item(
            QueueItemCreate(
                video_source=VideoSourceType.LOCAL_PATH,
                video_path=str(self.local_video),
                caption="Was running",
            )
        )
        item_pending = self.storage.add_item(
            QueueItemCreate(
                video_source=VideoSourceType.LOCAL_PATH,
                video_path=str(self.local_video),
                caption="Still pending",
            )
        )
        self.storage.update_item_status(
            item_running.id, status=TaskStatus.RUNNING, current_step="publish_btn", progress_percent=95
        )

        # Simulate process restart with a fresh LocalStorage instance
        restarted = LocalStorage(self.data_dir)
        recovered_items = restarted.load_queue()
        by_id = {i.id: i for i in recovered_items}

        self.assertEqual(by_id[item_running.id].status, TaskStatus.FAILED)
        self.assertEqual(by_id[item_running.id].error_message, CRASH_RECOVERY_ERROR_MESSAGE)
        self.assertEqual(by_id[item_pending.id].status, TaskStatus.PENDING)

        # Verify persisted back to disk
        persisted = restarted.list_items()
        self.assertEqual(
            {i.id: i.status for i in persisted}[item_running.id],
            TaskStatus.FAILED,
        )

    def test_concurrent_updates_thread_safe(self) -> None:
        items = [
            self.storage.add_item(
                QueueItemCreate(
                    video_source=VideoSourceType.LOCAL_PATH,
                    video_path=str(self.local_video),
                    caption=f"Item {idx}",
                )
            )
            for idx in range(10)
        ]

        errors: list[Exception] = []

        def worker(item_id: str, pct: int) -> None:
            try:
                self.storage.update_item_status(
                    item_id,
                    status=TaskStatus.COMPLETED,
                    current_step="done",
                    progress_percent=pct,
                )
            except Exception as exc:
                errors.append(exc)

        threads = [
            threading.Thread(target=worker, args=(item.id, 100)) for item in items
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        final_items = self.storage.list_items()
        self.assertEqual(len(final_items), 10)
        self.assertTrue(all(i.status == TaskStatus.COMPLETED for i in final_items))

        counts = self.storage.build_runner_counts()
        self.assertEqual(counts.total_count, 10)
        self.assertEqual(counts.completed_count, 10)
        self.assertEqual(counts.pending_count, 0)

    def test_settings_round_trip(self) -> None:
        defaults = self.storage.load_settings()
        self.assertEqual(defaults.port, 8000)

        custom = AppSettings(
            preferred_serial="192.168.1.99:5555",
            wifi_endpoint="192.168.1.99:5555",
            cleanup_remote_video=False,
            use_fallback_ratio=False,
            port=8088,
        )
        self.storage.save_settings(custom)

        reloaded = LocalStorage(self.data_dir).load_settings()
        self.assertEqual(reloaded, custom)


if __name__ == "__main__":
    unittest.main()
