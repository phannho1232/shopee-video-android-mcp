"""Single-device sequential queue runner and thread-safe WebSocket event hub."""

from __future__ import annotations

import asyncio
import inspect
import logging
import random
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable

from app.adb.device_manager import DeviceManager
from app.adb.interfaces import DeviceDisconnectedError, DeviceNotReadyError
from app.automation.selector_engine import CaptchaDetectedError, TaskCancelledError
from app.automation.shopee_bot import ShopeeBot, _cancellable_sleep
from app.batch import compute_video_fingerprint
from app.config import SelectorConfig
from app.models import (
    DeviceConnectionState,
    DeviceInfo,
    LogEntry,
    RunnerState,
    TaskStatus,
    utc_now,
)
from app.storage import ItemNotFoundError, LocalStorage

_LOGGER = logging.getLogger(__name__)

SubscriberCallback = Callable[[dict[str, Any]], Any]


class RunnerAlreadyRunningError(Exception):
    """Raised when attempting to start the queue runner while it is already active."""


RunnerAlreadyActiveError = RunnerAlreadyRunningError


class QueueRunner:
    """Executes queued Shopee video jobs sequentially on one Android device."""

    def __init__(
        self,
        storage: LocalStorage,
        device_manager: DeviceManager,
        selector_config: SelectorConfig,
        sleep_fn: Callable[[float], None] = time.sleep,
        bot_factory: Callable[
            [DeviceManager, SelectorConfig, Callable[[float], None]], ShopeeBot
        ]
        | None = None,
        max_logs: int = 500,
    ) -> None:
        self._storage = storage
        self._device_manager = device_manager
        self._selector_config = selector_config
        self._sleep = sleep_fn
        self._bot_factory = bot_factory or (
            lambda dm, cfg, sfn: ShopeeBot(dm, cfg, sleep_fn=sfn)
        )

        self._state_lock = threading.RLock()
        self._log_lock = threading.Lock()
        self._sub_lock = threading.Lock()

        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task[None] | None = None
        self._bg_tasks: set[asyncio.Task[Any]] = set()

        self._is_running = False
        self._is_paused = False
        self._captcha_paused = False
        self._captcha_message = ""
        self._pause_requested = False
        self._stop_requested = False
        self._active_item_id: str | None = None
        self._cancel_event = threading.Event()
        self._rng = random.Random()

        self._logs: deque[LogEntry] = deque(maxlen=max(50, max_logs))
        self._subscribers: list[SubscriberCallback] = []

    def attach_loop(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        """Bind an asyncio event loop for thread-safe subscriber notifications."""
        if loop is not None:
            self._loop = loop
            return
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            pass

    def _capture_running_loop(self) -> None:
        try:
            running = asyncio.get_running_loop()
            self._loop = running
        except RuntimeError:
            pass

    def subscribe(self, callback: SubscriberCallback) -> None:
        """Register a sync or async callback to receive runner/queue/log events."""
        self._capture_running_loop()
        with self._sub_lock:
            if callback not in self._subscribers:
                self._subscribers.append(callback)

    def unsubscribe(self, callback: SubscriberCallback) -> None:
        """Remove a previously registered event callback."""
        with self._sub_lock:
            self._subscribers = [cb for cb in self._subscribers if cb != callback]

    def _dispatch_to_subscribers(self, event: dict[str, Any]) -> None:
        with self._sub_lock:
            callbacks = list(self._subscribers)

        for cb in callbacks:
            try:
                result = cb(event)
                if inspect.isawaitable(result):
                    loop = self._loop
                    if loop is not None and loop.is_running():
                        task = loop.create_task(result)
                        self._bg_tasks.add(task)
                        task.add_done_callback(self._on_bg_task_done)
            except Exception as exc:
                _LOGGER.warning("Subscriber callback failed for event %s: %s", event.get("type"), exc)

    def _on_bg_task_done(self, task: asyncio.Task[Any]) -> None:
        self._bg_tasks.discard(task)
        try:
            exc = task.exception()
            if exc is not None:
                _LOGGER.warning("Async subscriber task raised error: %s", exc)
        except asyncio.CancelledError:
            pass

    def _emit_event(self, event_type: str, payload: dict[str, Any]) -> None:
        event = {"type": event_type, **payload}
        loop = self._loop

        if loop is not None and not loop.is_closed() and loop.is_running():
            try:
                current_loop = asyncio.get_running_loop()
            except RuntimeError:
                current_loop = None

            if current_loop is loop:
                self._dispatch_to_subscribers(event)
            else:
                loop.call_soon_threadsafe(self._dispatch_to_subscribers, event)
            return

        self._dispatch_to_subscribers(event)

    def add_log(
        self,
        level: str,
        step: str,
        message: str,
        item_id: str | None = None,
    ) -> LogEntry:
        """Append a structured LogEntry to the bounded buffer and emit a 'log' event."""
        normalized_level = level.upper()
        if normalized_level not in ("INFO", "WARNING", "ERROR"):
            normalized_level = "INFO"

        entry = LogEntry(
            timestamp=utc_now(),
            level=normalized_level,  # type: ignore[arg-type]
            item_id=item_id,
            step=step or "",
            message=message,
        )
        with self._log_lock:
            self._logs.append(entry)
        self._emit_event("log", {"log": entry.model_dump(mode="json")})
        return entry

    def get_logs(self, limit: int = 200) -> list[LogEntry]:
        """Return recent log entries up to `limit`."""
        with self._log_lock:
            if limit <= 0:
                return []
            items = list(self._logs)
            return items[-limit:]

    def get_runner_state(self) -> RunnerState:
        """Return a thread-safe RunnerState snapshot backed by storage counts."""
        with self._state_lock:
            return self._storage.build_runner_counts(
                is_running=self._is_running,
                is_paused=self._is_paused,
                captcha_paused=self._captcha_paused,
                captcha_message=self._captcha_message,
                active_item_id=self._active_item_id,
            )

    def emit_runner_updated(self) -> RunnerState:
        state = self.get_runner_state()
        self._emit_event("runner_updated", {"runner": state.model_dump(mode="json")})
        return state

    def emit_queue_updated(self) -> None:
        items = self._storage.list_items()
        state = self.get_runner_state()
        self._emit_event(
            "queue_updated",
            {
                "items": [item.model_dump(mode="json") for item in items],
                "runner": state.model_dump(mode="json"),
            },
        )

    def emit_device_updated(self, device_info: DeviceInfo) -> None:
        self._emit_event("device_updated", {"device": device_info.model_dump(mode="json")})

    def _emit_item_progress(self, item_id: str) -> None:
        item = self._storage.get_item(item_id)
        if item is None:
            return
        self._emit_event(
            "item_progress",
            {
                "item": item.model_dump(mode="json"),
                "item_id": item.id,
                "status": item.status.value,
                "current_step": item.current_step,
                "progress_percent": item.progress_percent,
            },
        )

    async def start_all(self) -> RunnerState:
        """Start processing all pending queue items sequentially."""
        self._capture_running_loop()
        with self._state_lock:
            if self._is_running or (self._task is not None and not self._task.done()):
                raise RunnerAlreadyRunningError("Hàng đợi đang chạy, không thể khởi chạy thêm.")

            self._pause_requested = False
            self._stop_requested = False
            self._captcha_paused = False
            self._captcha_message = ""
            self._cancel_event.clear()
            self._is_running = True
            self._is_paused = False
            self._active_item_id = None

            self._task = asyncio.create_task(self._run_loop(target_item_id=None))

        self.add_log("INFO", "runner", "Bắt đầu chạy hàng đợi video Shopee.")
        state = self.emit_runner_updated()
        return state

    async def run_single(self, item_id: str) -> RunnerState:
        """Run one specific queue item (pending, failed, cancelled, or completed)."""
        self._capture_running_loop()
        item = self._storage.get_item(item_id)
        if item is None:
            raise ItemNotFoundError(f"Queue item {item_id!r} not found")

        with self._state_lock:
            if self._is_running or (self._task is not None and not self._task.done()):
                raise RunnerAlreadyRunningError("Hàng đợi đang chạy, không thể chạy mục đơn lẻ.")

            if item.status != TaskStatus.PENDING:
                self._storage.retry_item(item_id)

            self._pause_requested = False
            self._stop_requested = False
            self._captcha_paused = False
            self._captcha_message = ""
            self._cancel_event.clear()
            self._is_running = True
            self._is_paused = False
            self._active_item_id = item_id

            self._task = asyncio.create_task(self._run_loop(target_item_id=item_id))

        self.add_log("INFO", "runner", f"Bắt đầu chạy video đơn lẻ ({item_id}).", item_id=item_id)
        self.emit_queue_updated()
        return self.emit_runner_updated()

    async def pause(self) -> RunnerState:
        """Pause after the currently active item completes cleanly."""
        self._capture_running_loop()
        with self._state_lock:
            self._pause_requested = True
            if self._is_running:
                self._is_paused = True

        self.add_log("INFO", "runner", "Đã yêu cầu tạm dừng sau khi hoàn tất video hiện tại.")
        return self.emit_runner_updated()

    async def stop(self) -> RunnerState:
        """Signal immediate cancellation to the active item and stop the runner."""
        self._capture_running_loop()
        with self._state_lock:
            self._stop_requested = True
            self._pause_requested = False
            self._is_paused = False
            self._captcha_paused = False
            self._captcha_message = ""
            self._cancel_event.set()
            task = self._task

        self.add_log("WARNING", "runner", "Đã yêu cầu dừng khẩn cấp hàng đợi.")
        self.emit_runner_updated()

        if task is not None and not task.done():
            try:
                await task
            except asyncio.CancelledError:
                pass

        return self.get_runner_state()

    async def wait_until_idle(self, timeout: float | None = None) -> RunnerState:
        """Wait for the active background runner task to finish (useful in tests/shutdown)."""
        task = self._task
        if task is not None and not task.done():
            if timeout is not None:
                await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
            else:
                await task
        return self.get_runner_state()

    async def _run_loop(self, target_item_id: str | None) -> None:
        try:
            while True:
                with self._state_lock:
                    if self._stop_requested or self._cancel_event.is_set():
                        break
                    if self._pause_requested:
                        break

                if target_item_id is not None:
                    next_item = self._storage.get_item(target_item_id)
                    if next_item is None or next_item.status != TaskStatus.PENDING:
                        break
                else:
                    items = self._storage.list_items()
                    next_item = next(
                        (it for it in items if it.status == TaskStatus.PENDING),
                        None,
                    )
                    if next_item is None:
                        self.add_log("INFO", "runner", "Không còn video nào ở trạng thái chờ.")
                        break

                with self._state_lock:
                    self._active_item_id = next_item.id
                self.emit_runner_updated()

                outcome = await asyncio.to_thread(self._execute_item_sync, next_item.id)

                if target_item_id is not None:
                    break

                if outcome == "captcha_detected":
                    break

                if outcome == "device_error":
                    self.add_log(
                        "ERROR",
                        "runner",
                        "Mất kết nối hoặc thiết bị chưa sẵn sàng, dừng chạy các video còn lại.",
                        item_id=next_item.id,
                    )
                    break

                with self._state_lock:
                    if self._stop_requested or self._cancel_event.is_set():
                        break
                    if self._pause_requested:
                        self.add_log("INFO", "runner", "Đã tạm dừng hàng đợi theo yêu cầu.")
                        break

                # Random safety cooldown between consecutive videos when more pending items exist
                remaining_pending = any(
                    it.status == TaskStatus.PENDING for it in self._storage.list_items()
                )
                if remaining_pending:
                    settings = self._storage.load_settings()
                    dmin = max(0, int(settings.delay_between_videos_min))
                    dmax = max(dmin, int(settings.delay_between_videos_max))
                    if dmax > 0:
                        delay_sec = self._rng.randint(dmin, dmax) if dmax > dmin else dmin
                        self.add_log(
                            "INFO",
                            "cooldown",
                            f"Nghỉ an toàn {delay_sec}s trước khi đăng video tiếp theo (cấu hình {dmin}–{dmax}s)...",
                        )
                        try:
                            await asyncio.to_thread(
                                _cancellable_sleep,
                                float(delay_sec),
                                self._check_cancelled,
                                self._sleep,
                                self._cancel_event,
                            )
                        except TaskCancelledError:
                            break
        finally:
            with self._state_lock:
                self._is_running = False
                self._active_item_id = None
                self._is_paused = self._pause_requested and not self._stop_requested
            self.emit_queue_updated()
            self.emit_runner_updated()

    def _check_cancelled(self) -> None:
        if self._cancel_event.is_set() or self._stop_requested:
            raise TaskCancelledError("Tác vụ đã bị hủy theo yêu cầu.")

    def _execute_item_sync(self, item_id: str) -> str:
        item = self._storage.get_item(item_id)
        if item is None:
            return "missing"

        settings = self._storage.load_settings()
        completed_committed = False

        self._storage.update_item_status(
            item_id,
            status=TaskStatus.RUNNING,
            current_step="starting",
            progress_percent=0,
            error_message="",
            clear_completed_at=True,
        )
        self._emit_item_progress(item_id)
        self.emit_queue_updated()

        def on_progress(step: str, percent: int) -> None:
            self._storage.update_item_status(
                item_id,
                current_step=step,
                progress_percent=percent,
            )
            self._emit_item_progress(item_id)

        def on_log(level: str, step: str, message: str) -> None:
            self.add_log(level, step, message, item_id=item_id)

        def on_completed() -> None:
            nonlocal completed_committed
            completed_committed = True
            updated_item = self._storage.update_item_status(
                item_id,
                status=TaskStatus.COMPLETED,
                current_step="completed",
                progress_percent=100,
                error_message="",
            )
            try:
                fp = ""
                p = Path(updated_item.video_path)
                if p.is_file():
                    fp = compute_video_fingerprint(p)
                self._storage.record_posted(updated_item, fingerprint=fp)
            except Exception as hist_exc:
                _LOGGER.warning("Could not record posted history for %s: %s", item_id, hist_exc)
            self._emit_item_progress(item_id)
            self.emit_queue_updated()

        bot = self._bot_factory(self._device_manager, self._selector_config, self._sleep)

        try:
            bot.run_item(
                item=item,
                settings=settings,
                cancel_event=self._cancel_event,
                on_progress=on_progress,
                on_log=on_log,
                on_completed=on_completed,
            )
            if not completed_committed:
                on_completed()
            return "completed"

        except CaptchaDetectedError as exc:
            if not completed_committed:
                self._storage.update_item_status(
                    item_id,
                    status=TaskStatus.PENDING,
                    current_step="waiting_captcha",
                    error_message=str(exc),
                )
                with self._state_lock:
                    self._pause_requested = True
                    self._is_paused = True
                    self._captcha_paused = True
                    self._captcha_message = str(exc)
                self._emit_item_progress(item_id)
                self.emit_queue_updated()
                self.add_log("WARNING", "captcha", str(exc), item_id=item_id)
                self._emit_event(
                    "captcha_detected",
                    {
                        "item_id": item_id,
                        "message": str(exc),
                        "runner": self.get_runner_state().model_dump(mode="json"),
                    },
                )
                return "captcha_detected"
            return "completed"

        except TaskCancelledError as exc:
            if not completed_committed:
                self._storage.update_item_status(
                    item_id,
                    status=TaskStatus.CANCELLED,
                    error_message=str(exc),
                )
                self._emit_item_progress(item_id)
                self.emit_queue_updated()
                self.add_log("WARNING", "cancelled", str(exc), item_id=item_id)
                return "cancelled"
            return "completed"

        except (DeviceDisconnectedError, DeviceNotReadyError) as exc:
            if not completed_committed:
                self._storage.update_item_status(
                    item_id,
                    status=TaskStatus.FAILED,
                    error_message=str(exc),
                )
                self._emit_item_progress(item_id)
                self.emit_queue_updated()
            self.add_log("ERROR", "device", str(exc), item_id=item_id)
            try:
                status_snapshot = self._device_manager.get_status(settings.preferred_serial or None)
            except Exception:
                status_snapshot = DeviceInfo(state=DeviceConnectionState.DISCONNECTED)
            self.emit_device_updated(status_snapshot)
            return "device_error"

        except Exception as exc:
            if not completed_committed:
                self._storage.update_item_status(
                    item_id,
                    status=TaskStatus.FAILED,
                    error_message=str(exc),
                )
                self._emit_item_progress(item_id)
                self.emit_queue_updated()
            self.add_log("ERROR", "failed", str(exc), item_id=item_id)
            return "failed"
