"""Unit tests for M3: sequential QueueRunner, pause/stop/retry, disconnect handling, and WS events."""

from __future__ import annotations

import asyncio
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any

from app.adb.device_manager import DeviceManager
from app.config import SelectorConfig, load_selector_config
from app.models import (
    AppSettings,
    ProductAttachment,
    ProductSourceType,
    PublishMode,
    QueueItemCreate,
    TaskStatus,
    VideoSourceType,
)
from app.queue_runner import QueueRunner, RunnerAlreadyRunningError
from app.storage import LocalStorage
from tests.fakes import FakeAdbBackend, FakeUiDevice, build_shopee_screens


def _fast_selector_config(*, cleanup_delay: float = 0.0) -> SelectorConfig:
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
                    "cleanup_delay": cleanup_delay,
                }
            )
        }
    )


class TestQueueRunner(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.data_dir = self.tmp_dir / "data"
        self.storage = LocalStorage(self.data_dir)
        self.storage.save_settings(
            AppSettings(cleanup_remote_video=False, use_fallback_ratio=True)
        )

        self.video1 = self.tmp_dir / "clip_1.mp4"
        self.video2 = self.tmp_dir / "clip_2.mp4"
        self.video1.write_bytes(b"video-one")
        self.video2.write_bytes(b"video-two")

        self.slept: list[float] = []
        self.backend = FakeAdbBackend(default_serial="USB001")
        self.dm = DeviceManager(self.backend, sleep_fn=self.slept.append)

    async def asyncTearDown(self) -> None:
        self._tmp.cleanup()

    def _enqueue(
        self,
        video: Path,
        *,
        caption: str = "Test caption",
        product: ProductAttachment | None = None,
        publish_mode: PublishMode = PublishMode.PUBLISH,
    ) -> str:
        item = self.storage.add_item(
            QueueItemCreate(
                video_source=VideoSourceType.LOCAL_PATH,
                video_path=str(video),
                caption=caption,
                hashtags=["shopee", "video"],
                product=product or ProductAttachment(),
                publish_mode=publish_mode,
            )
        )
        return item.id

    async def test_start_all_sequential_and_websocket_events(self) -> None:
        id1 = self._enqueue(
            self.video1,
            caption="Video 1 shop",
            product=ProductAttachment(mode=ProductSourceType.SHOP, query="Giày"),
            publish_mode=PublishMode.PUBLISH,
        )
        id2 = self._enqueue(
            self.video2,
            caption="Video 2 draft link",
            product=ProductAttachment(
                mode=ProductSourceType.LINK,
                product_url="https://shopee.vn/product/1/2",
            ),
            publish_mode=PublishMode.DRAFT,
        )

        runner = QueueRunner(
            self.storage,
            self.dm,
            _fast_selector_config(),
            sleep_fn=self.slept.append,
        )

        sync_events: list[dict[str, Any]] = []
        async_events: list[dict[str, Any]] = []

        async def async_cb(evt: dict[str, Any]) -> None:
            async_events.append(evt)

        runner.subscribe(sync_events.append)
        runner.subscribe(async_cb)

        state_start = await runner.start_all()
        self.assertTrue(state_start.is_running)

        final_state = await runner.wait_until_idle(timeout=5.0)
        self.assertFalse(final_state.is_running)
        self.assertFalse(final_state.is_paused)
        self.assertEqual(final_state.total_count, 2)
        self.assertEqual(final_state.completed_count, 2)
        self.assertEqual(final_state.pending_count, 0)

        item1 = self.storage.get_item(id1)
        item2 = self.storage.get_item(id2)
        assert item1 is not None and item2 is not None
        self.assertEqual(item1.status, TaskStatus.COMPLETED)
        self.assertEqual(item1.progress_percent, 100)
        self.assertEqual(item2.status, TaskStatus.COMPLETED)
        self.assertEqual(item2.progress_percent, 100)

        event_types = {e["type"] for e in sync_events}
        self.assertTrue(
            {"runner_updated", "item_progress", "queue_updated", "log"}.issubset(event_types)
        )
        # Async subscriber also received events
        self.assertGreater(len(async_events), 0)
        self.assertGreater(len(runner.get_logs()), 0)

    async def test_runner_conflict_when_already_running(self) -> None:
        id1 = self._enqueue(self.video1)
        id2 = self._enqueue(self.video2)

        entered = threading.Event()
        release = threading.Event()

        def block_on_home(dev: FakeUiDevice, action: str) -> None:
            if action == "click:video_tab":
                entered.set()
                release.wait(timeout=3.0)

        self.backend.ui_devices["USB001"].on_action_hook = block_on_home

        runner = QueueRunner(
            self.storage,
            self.dm,
            _fast_selector_config(),
            sleep_fn=self.slept.append,
        )
        await runner.start_all()
        self.assertTrue(await asyncio.to_thread(entered.wait, 2.0))

        try:
            with self.assertRaises(RunnerAlreadyRunningError):
                await runner.start_all()

            with self.assertRaises(RunnerAlreadyRunningError):
                await runner.run_single(id2)
        finally:
            release.set()
            await runner.wait_until_idle(timeout=5.0)
        self.assertEqual(self.storage.get_item(id1).status, TaskStatus.COMPLETED)  # type: ignore[union-attr]
        self.assertEqual(self.storage.get_item(id2).status, TaskStatus.COMPLETED)  # type: ignore[union-attr]

    async def test_run_single_and_retry_failed_item(self) -> None:
        dev = FakeUiDevice(
            screens=build_shopee_screens(missing_selectors={"product_confirm_done_btn"})
        )
        self.backend.add_device("USB001", ui_device=dev)

        id1 = self._enqueue(
            self.video1,
            product=ProductAttachment(mode=ProductSourceType.SHOP),
        )
        id2 = self._enqueue(self.video2)

        runner = QueueRunner(
            self.storage,
            self.dm,
            _fast_selector_config(),
            sleep_fn=self.slept.append,
        )
        await runner.run_single(id1)
        await runner.wait_until_idle(timeout=5.0)

        failed = self.storage.get_item(id1)
        untouched = self.storage.get_item(id2)
        assert failed is not None and untouched is not None
        self.assertEqual(failed.status, TaskStatus.FAILED)
        self.assertIn("product_confirm_done_btn", failed.error_message)
        self.assertEqual(untouched.status, TaskStatus.PENDING)

        # Fix UI screen and run_single(id1) directly (auto-retries failed item)
        dev.screens = build_shopee_screens()
        await runner.run_single(id1)
        await runner.wait_until_idle(timeout=5.0)

        retried = self.storage.get_item(id1)
        assert retried is not None
        self.assertEqual(retried.status, TaskStatus.COMPLETED)
        self.assertEqual(retried.retry_count, 1)
        self.assertEqual(self.storage.get_item(id2).status, TaskStatus.PENDING)  # type: ignore[union-attr]

    async def test_pause_completes_current_item_and_pauses_before_next(self) -> None:
        id1 = self._enqueue(self.video1)
        id2 = self._enqueue(self.video2)

        entered = threading.Event()
        release = threading.Event()

        def pause_gate(dev: FakeUiDevice, action: str) -> None:
            if action == "click:video_tab" and not entered.is_set():
                entered.set()
                release.wait(timeout=3.0)

        self.backend.ui_devices["USB001"].on_action_hook = pause_gate

        runner = QueueRunner(
            self.storage,
            self.dm,
            _fast_selector_config(),
            sleep_fn=self.slept.append,
        )
        await runner.start_all()
        self.assertTrue(await asyncio.to_thread(entered.wait, 2.0))

        try:
            pause_state = await runner.pause()
            self.assertTrue(pause_state.is_paused)
        finally:
            release.set()

        final_state = await runner.wait_until_idle(timeout=5.0)
        self.assertFalse(final_state.is_running)
        self.assertTrue(final_state.is_paused)
        self.assertEqual(self.storage.get_item(id1).status, TaskStatus.COMPLETED)  # type: ignore[union-attr]
        self.assertEqual(self.storage.get_item(id2).status, TaskStatus.PENDING)  # type: ignore[union-attr]

        # Resume via start_all()
        await runner.start_all()
        resumed_state = await runner.wait_until_idle(timeout=5.0)
        self.assertFalse(resumed_state.is_paused)
        self.assertEqual(resumed_state.completed_count, 2)
        self.assertEqual(self.storage.get_item(id2).status, TaskStatus.COMPLETED)  # type: ignore[union-attr]

    async def test_stop_cancels_active_item_and_halts_queue(self) -> None:
        id1 = self._enqueue(self.video1)
        id2 = self._enqueue(self.video2)

        entered = threading.Event()
        release = threading.Event()

        def stop_gate(dev: FakeUiDevice, action: str) -> None:
            if action == "click:video_tab":
                entered.set()
                release.wait(timeout=3.0)

        self.backend.ui_devices["USB001"].on_action_hook = stop_gate

        runner = QueueRunner(
            self.storage,
            self.dm,
            _fast_selector_config(),
            sleep_fn=self.slept.append,
        )
        await runner.start_all()
        self.assertTrue(await asyncio.to_thread(entered.wait, 2.0))

        # Trigger stop while item 1 is paused at video_tab (before publish)
        stop_task = asyncio.create_task(runner.stop())
        await asyncio.sleep(0.01)
        release.set()
        stop_state = await stop_task
        self.assertFalse(stop_state.is_running)
        self.assertFalse(stop_state.is_paused)

        item1 = self.storage.get_item(id1)
        item2 = self.storage.get_item(id2)
        assert item1 is not None and item2 is not None
        self.assertEqual(item1.status, TaskStatus.CANCELLED)
        self.assertEqual(item2.status, TaskStatus.PENDING)

    async def test_stop_during_cleanup_delay_keeps_item_completed(self) -> None:
        self.storage.save_settings(AppSettings(cleanup_remote_video=True))
        id1 = self._enqueue(self.video1)

        cfg = _fast_selector_config(cleanup_delay=30.0)
        runner = QueueRunner(self.storage, self.dm, cfg)

        entered_cleanup = threading.Event()

        def subscriber(evt: dict[str, Any]) -> None:
            if evt.get("type") == "log" and evt["log"].get("step") == "cleaning_up":
                entered_cleanup.set()

        runner.subscribe(subscriber)
        await runner.start_all()

        # Wait until cleanup_delay starts
        for _ in range(100):
            if entered_cleanup.is_set():
                break
            await self._async_yield()

        self.assertTrue(entered_cleanup.is_set())
        await runner.stop()

        item1 = self.storage.get_item(id1)
        assert item1 is not None
        self.assertEqual(item1.status, TaskStatus.COMPLETED)
        self.assertEqual(item1.progress_percent, 100)

    async def _async_yield(self) -> None:
        await asyncio.sleep(0.02)

    async def test_device_disconnect_stops_remaining_queue(self) -> None:
        dev = self.backend.ui_devices["USB001"]
        dev.disconnect_on_screen = "caption_screen"

        id1 = self._enqueue(self.video1)
        id2 = self._enqueue(self.video2)

        runner = QueueRunner(
            self.storage,
            self.dm,
            _fast_selector_config(),
            sleep_fn=self.slept.append,
        )
        events: list[dict[str, Any]] = []
        runner.subscribe(events.append)

        await runner.start_all()
        final_state = await runner.wait_until_idle(timeout=5.0)

        self.assertFalse(final_state.is_running)
        item1 = self.storage.get_item(id1)
        item2 = self.storage.get_item(id2)
        assert item1 is not None and item2 is not None
        self.assertEqual(item1.status, TaskStatus.FAILED)
        self.assertEqual(item2.status, TaskStatus.PENDING)
        self.assertTrue(any(e["type"] == "device_updated" for e in events))

    async def test_element_not_found_continues_next_item(self) -> None:
        dev = FakeUiDevice(
            screens=build_shopee_screens(missing_selectors={"product_confirm_done_btn"})
        )
        self.backend.add_device("USB001", ui_device=dev)

        id1 = self._enqueue(
            self.video1,
            product=ProductAttachment(mode=ProductSourceType.SHOP),
        )
        id2 = self._enqueue(
            self.video2,
            product=ProductAttachment(mode=ProductSourceType.NONE),
        )

        runner = QueueRunner(
            self.storage,
            self.dm,
            _fast_selector_config(),
            sleep_fn=self.slept.append,
        )
        await runner.start_all()
        final_state = await runner.wait_until_idle(timeout=5.0)

        self.assertEqual(final_state.failed_count, 1)
        self.assertEqual(final_state.completed_count, 1)
        self.assertEqual(self.storage.get_item(id1).status, TaskStatus.FAILED)  # type: ignore[union-attr]
        self.assertEqual(self.storage.get_item(id2).status, TaskStatus.COMPLETED)  # type: ignore[union-attr]


if __name__ == "__main__":
    unittest.main()
