"""Thread-safe atomic JSON storage, upload handling, and video path validation."""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO

import aiofiles

from app.config import DEFAULT_DATA_DIR
from app.models import (
    AppSettings,
    QueueItem,
    QueueItemCreate,
    QueueItemUpdate,
    RunnerState,
    TaskStatus,
    VideoSourceType,
    utc_now,
)

ALLOWED_VIDEO_EXTENSIONS: frozenset[str] = frozenset({".mp4", ".mov", ".mkv", ".webm", ".m4v"})
CRASH_RECOVERY_ERROR_MESSAGE = (
    "Interrupted by previous shutdown; please retry before re-posting."
)


class StorageError(Exception):
    """Base error for storage and validation failures."""


class InvalidVideoFileError(StorageError):
    """Raised when a local or uploaded video file is invalid or unsafe."""


class ItemNotFoundError(StorageError):
    """Raised when a requested queue item ID does not exist."""


class ItemRunningError(StorageError):
    """Raised when attempting to mutate or delete a currently running queue item."""


class InvalidReorderError(StorageError):
    """Raised when a queue reorder payload does not match current queue IDs."""


def _extract_basename(raw_filename: str) -> str:
    """Strip any POSIX or Windows directory components from a filename."""
    cleaned = raw_filename.strip().replace("\x00", "")
    parts = [part for part in re.split(r"[/\\]+", cleaned) if part]
    if not parts:
        return ""
    return parts[-1]


def sanitize_upload_filename(raw_filename: str) -> tuple[str, str]:
    """Sanitize a client upload filename and return (safe_unique_filename, original_basename).

    Blocks path traversal components, strips unsafe characters, enforces allowed
    video extensions, and prepends a unique hex prefix.
    """
    basename = _extract_basename(raw_filename)
    if not basename or basename in {".", ".."}:
        raise InvalidVideoFileError("Invalid upload filename")

    suffix = Path(basename).suffix.lower()
    if suffix not in ALLOWED_VIDEO_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_VIDEO_EXTENSIONS))
        raise InvalidVideoFileError(
            f"Unsupported video extension {suffix!r}; allowed: {allowed}"
        )

    stem = Path(basename).stem
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")
    if not safe_stem:
        safe_stem = "video"
    safe_stem = safe_stem[:80]

    unique_name = f"{uuid.uuid4().hex[:10]}_{safe_stem}{suffix}"
    return unique_name, basename


def validate_local_video_path(raw_path: str) -> Path:
    """Validate a PC video path, stripping surrounding quotes from Windows Copy as path."""
    if not isinstance(raw_path, str):
        raise InvalidVideoFileError("Video path must be a string")

    cleaned = raw_path.strip()
    while len(cleaned) >= 2 and (
        (cleaned[0] == '"' and cleaned[-1] == '"')
        or (cleaned[0] == "'" and cleaned[-1] == "'")
    ):
        cleaned = cleaned[1:-1].strip()
    cleaned = cleaned.strip('"').strip("'").strip()

    if not cleaned:
        raise InvalidVideoFileError("Video path must not be empty")

    resolved = Path(cleaned).expanduser().resolve()
    if not resolved.exists():
        raise InvalidVideoFileError(f"Video file does not exist: {resolved}")
    if not resolved.is_file():
        raise InvalidVideoFileError(f"Video path is not a regular file: {resolved}")

    suffix = resolved.suffix.lower()
    if suffix not in ALLOWED_VIDEO_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_VIDEO_EXTENSIONS))
        raise InvalidVideoFileError(
            f"Unsupported video extension {suffix!r}; allowed: {allowed}"
        )

    if resolved.stat().st_size <= 0:
        raise InvalidVideoFileError(f"Video file is empty: {resolved}")

    return resolved


class LocalStorage:
    """Lock-protected atomic persistence coordinator for queue, settings, and uploads."""

    def __init__(self, data_dir: Path | str = DEFAULT_DATA_DIR) -> None:
        self.data_dir: Path = Path(data_dir).resolve()
        self.queue_path: Path = self.data_dir / "queue.json"
        self.settings_path: Path = self.data_dir / "settings.json"
        self.posted_history_path: Path = self.data_dir / "posted_history.json"
        self.uploads_dir: Path = self.data_dir / "uploads"
        self._lock = threading.RLock()

        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.uploads_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _atomic_write_text(path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            with open(tmp_path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, path)
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    def _read_queue_unlocked(self) -> list[QueueItem]:
        if not self.queue_path.exists():
            return []
        raw_text = self.queue_path.read_text(encoding="utf-8")
        if not raw_text.strip():
            return []
        data = json.loads(raw_text)
        if not isinstance(data, list):
            raise StorageError("Corrupt queue.json: expected a JSON array")
        return [QueueItem.model_validate(entry) for entry in data]

    def _write_queue_unlocked(self, items: list[QueueItem]) -> None:
        payload = [item.model_dump(mode="json") for item in items]
        serialized = json.dumps(payload, ensure_ascii=False, indent=2)
        self._atomic_write_text(self.queue_path, serialized)

    def load_queue(self, *, recover_crashed: bool = True) -> list[QueueItem]:
        """Load queue items from disk and recover any crashed 'running' items to 'failed'."""
        with self._lock:
            items = self._read_queue_unlocked()
            if recover_crashed:
                recovered = False
                now = utc_now()
                for item in items:
                    if item.status == TaskStatus.RUNNING:
                        item.status = TaskStatus.FAILED
                        item.error_message = CRASH_RECOVERY_ERROR_MESSAGE
                        item.updated_at = now
                        recovered = True
                if recovered:
                    self._write_queue_unlocked(items)
            return items

    def save_queue(self, items: list[QueueItem]) -> None:
        """Atomically persist the full queue list."""
        with self._lock:
            self._write_queue_unlocked(items)

    def list_items(self) -> list[QueueItem]:
        """Return current queue items without altering running states."""
        with self._lock:
            return self._read_queue_unlocked()

    def get_item(self, item_id: str) -> QueueItem | None:
        """Return a single queue item by ID, or None if not found."""
        with self._lock:
            for item in self._read_queue_unlocked():
                if item.id == item_id:
                    return item
            return None

    def add_item(self, payload: QueueItemCreate) -> QueueItem:
        """Validate video path and append a new QueueItem atomically."""
        resolved_path = validate_local_video_path(payload.video_path)
        if payload.video_source == VideoSourceType.UPLOADED:
            try:
                is_in_uploads = resolved_path.is_relative_to(self.uploads_dir)
            except ValueError:
                is_in_uploads = False
            if not is_in_uploads:
                raise InvalidVideoFileError(
                    "Uploaded video_path must reside inside data/uploads/"
                )

        original_filename = _extract_basename(payload.original_filename) or resolved_path.name
        title = payload.title.strip() or original_filename
        now = utc_now()

        item = QueueItem(
            title=title,
            video_source=payload.video_source,
            video_path=str(resolved_path),
            original_filename=original_filename,
            caption=payload.caption,
            hashtags=payload.hashtags,
            product=payload.product,
            publish_mode=payload.publish_mode,
            status=TaskStatus.PENDING,
            created_at=now,
            updated_at=now,
        )

        with self._lock:
            items = self._read_queue_unlocked()
            items.append(item)
            self._write_queue_unlocked(items)
        return item

    def update_item(self, item_id: str, patch: QueueItemUpdate) -> QueueItem:
        """Update editable fields of a non-running queue item atomically."""
        with self._lock:
            items = self._read_queue_unlocked()
            for idx, item in enumerate(items):
                if item.id != item_id:
                    continue
                if item.status == TaskStatus.RUNNING:
                    raise ItemRunningError(f"Queue item {item_id!r} is currently running")

                updates: dict[str, Any] = {"updated_at": utc_now()}
                if patch.title is not None:
                    updates["title"] = patch.title.strip() or item.original_filename
                if patch.caption is not None:
                    updates["caption"] = patch.caption
                if patch.hashtags is not None:
                    updates["hashtags"] = patch.hashtags
                if patch.product is not None:
                    updates["product"] = patch.product
                if patch.publish_mode is not None:
                    updates["publish_mode"] = patch.publish_mode

                updated = item.model_copy(update=updates)
                items[idx] = updated
                self._write_queue_unlocked(items)
                return updated

        raise ItemNotFoundError(f"Queue item {item_id!r} not found")

    def update_item_status(
        self,
        item_id: str,
        *,
        status: TaskStatus | None = None,
        current_step: str | None = None,
        progress_percent: int | None = None,
        error_message: str | None = None,
        completed_at: datetime | None = None,
        clear_completed_at: bool = False,
        increment_retry: bool = False,
    ) -> QueueItem:
        """Thread-safe status/progress mutation used by QueueRunner and recovery flows."""
        with self._lock:
            items = self._read_queue_unlocked()
            for idx, item in enumerate(items):
                if item.id != item_id:
                    continue

                now = utc_now()
                updates: dict[str, Any] = {"updated_at": now}
                if status is not None:
                    updates["status"] = status
                if current_step is not None:
                    updates["current_step"] = current_step
                if progress_percent is not None:
                    updates["progress_percent"] = max(0, min(100, progress_percent))
                if error_message is not None:
                    updates["error_message"] = error_message
                if clear_completed_at:
                    updates["completed_at"] = None
                elif completed_at is not None:
                    updates["completed_at"] = completed_at
                elif status == TaskStatus.COMPLETED and item.completed_at is None:
                    updates["completed_at"] = now
                if increment_retry:
                    updates["retry_count"] = item.retry_count + 1

                updated = item.model_copy(update=updates)
                items[idx] = updated
                self._write_queue_unlocked(items)
                return updated

        raise ItemNotFoundError(f"Queue item {item_id!r} not found")

    def retry_item(self, item_id: str) -> QueueItem:
        """Reset a failed/cancelled (or completed) queue item back to pending."""
        with self._lock:
            items = self._read_queue_unlocked()
            for idx, item in enumerate(items):
                if item.id != item_id:
                    continue
                if item.status == TaskStatus.RUNNING:
                    raise ItemRunningError(f"Queue item {item_id!r} is currently running")
                if item.status == TaskStatus.PENDING:
                    return item

                updated = item.model_copy(
                    update={
                        "status": TaskStatus.PENDING,
                        "current_step": "",
                        "progress_percent": 0,
                        "error_message": "",
                        "completed_at": None,
                        "retry_count": item.retry_count + 1,
                        "updated_at": utc_now(),
                    }
                )
                items[idx] = updated
                self._write_queue_unlocked(items)
                return updated

        raise ItemNotFoundError(f"Queue item {item_id!r} not found")

    def reorder_items(self, item_ids: list[str]) -> list[QueueItem]:
        """Reorder queue items according to an exact permutation of existing IDs."""
        with self._lock:
            items = self._read_queue_unlocked()
            if len(item_ids) != len(items) or len(set(item_ids)) != len(item_ids):
                raise InvalidReorderError(
                    "item_ids must be an exact permutation without duplicates"
                )
            by_id = {item.id: item for item in items}
            if set(item_ids) != set(by_id.keys()):
                raise InvalidReorderError(
                    "item_ids does not match current queue item IDs"
                )
            reordered = [by_id[item_id] for item_id in item_ids]
            self._write_queue_unlocked(reordered)
            return reordered

    def delete_item(self, item_id: str) -> QueueItem:
        """Delete a non-running queue item and remove unreferenced uploaded files."""
        with self._lock:
            items = self._read_queue_unlocked()
            target: QueueItem | None = None
            remaining: list[QueueItem] = []

            for item in items:
                if item.id == item_id:
                    if item.status == TaskStatus.RUNNING:
                        raise ItemRunningError(f"Queue item {item_id!r} is currently running")
                    target = item
                else:
                    remaining.append(item)

            if target is None:
                raise ItemNotFoundError(f"Queue item {item_id!r} not found")

            self._write_queue_unlocked(remaining)

            if target.video_source == VideoSourceType.UPLOADED:
                self._cleanup_unreferenced_upload_unlocked(target.video_path, remaining)

            return target

    def _cleanup_unreferenced_upload_unlocked(
        self, video_path: str, remaining_items: list[QueueItem]
    ) -> None:
        target_resolved = Path(video_path).resolve()
        try:
            inside_uploads = target_resolved.is_relative_to(self.uploads_dir)
        except ValueError:
            inside_uploads = False
        if not inside_uploads:
            return

        still_referenced = any(
            Path(other.video_path).resolve() == target_resolved
            for other in remaining_items
        )
        if not still_referenced:
            target_resolved.unlink(missing_ok=True)

    def save_upload_stream(
        self,
        filename: str,
        stream: BinaryIO,
        chunk_size: int = 1024 * 1024,
    ) -> tuple[Path, str]:
        """Synchronously stream a video upload into data/uploads/ safely."""
        unique_name, original_basename = sanitize_upload_filename(filename)
        dest_path = (self.uploads_dir / unique_name).resolve()
        tmp_path = dest_path.with_name(f"{dest_path.name}.tmp")

        total_bytes = 0
        try:
            with open(tmp_path, "wb") as handle:
                while True:
                    chunk = stream.read(chunk_size)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    handle.write(chunk)
                handle.flush()
                os.fsync(handle.fileno())
            if total_bytes <= 0:
                raise InvalidVideoFileError("Uploaded video file is empty")
            os.replace(tmp_path, dest_path)
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

        return dest_path, original_basename

    async def save_upload_file(
        self,
        filename: str,
        upload_file: Any,
        chunk_size: int = 1024 * 1024,
    ) -> tuple[Path, str]:
        """Asynchronously stream an upload file (e.g. FastAPI UploadFile) into data/uploads/."""
        unique_name, original_basename = sanitize_upload_filename(filename)
        dest_path = (self.uploads_dir / unique_name).resolve()
        tmp_path = dest_path.with_name(f"{dest_path.name}.tmp")

        total_bytes = 0
        try:
            async with aiofiles.open(tmp_path, "wb") as handle:
                while True:
                    chunk = await upload_file.read(chunk_size)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    await handle.write(chunk)
                await handle.flush()
            if total_bytes <= 0:
                raise InvalidVideoFileError("Uploaded video file is empty")
            os.replace(tmp_path, dest_path)
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

        return dest_path, original_basename

    def add_items_bulk(self, payloads: list[QueueItemCreate]) -> list[QueueItem]:
        """Validate all video paths and append multiple QueueItems atomically."""
        created: list[QueueItem] = []
        now = utc_now()
        for payload in payloads:
            resolved_path = validate_local_video_path(payload.video_path)
            if payload.video_source == VideoSourceType.UPLOADED:
                try:
                    is_in_uploads = resolved_path.is_relative_to(self.uploads_dir)
                except ValueError:
                    is_in_uploads = False
                if not is_in_uploads:
                    raise InvalidVideoFileError(
                        "Uploaded video_path must reside inside data/uploads/"
                    )
            original_filename = _extract_basename(payload.original_filename) or resolved_path.name
            title = payload.title.strip() or original_filename
            created.append(
                QueueItem(
                    title=title,
                    video_source=payload.video_source,
                    video_path=str(resolved_path),
                    original_filename=original_filename,
                    caption=payload.caption,
                    hashtags=payload.hashtags,
                    product=payload.product,
                    publish_mode=payload.publish_mode,
                    status=TaskStatus.PENDING,
                    created_at=now,
                    updated_at=now,
                )
            )

        with self._lock:
            items = self._read_queue_unlocked()
            items.extend(created)
            self._write_queue_unlocked(items)
        return created

    def load_posted_history(self) -> list[dict[str, Any]]:
        """Load persisted posted-video history used to prevent duplicate batch imports."""
        with self._lock:
            if not self.posted_history_path.exists():
                return []
            raw_text = self.posted_history_path.read_text(encoding="utf-8")
            if not raw_text.strip():
                return []
            data = json.loads(raw_text)
            return data if isinstance(data, list) else []

    def record_posted(self, item: QueueItem, fingerprint: str = "") -> dict[str, Any]:
        """Record a completed video in posted_history.json for duplicate tracking."""
        entry = {
            "video_path": str(Path(item.video_path).resolve()) if item.video_path else "",
            "original_filename": item.original_filename,
            "fingerprint": fingerprint,
            "title": item.title,
            "publish_mode": item.publish_mode.value,
            "product_url": item.product.product_url,
            "product_query": item.product.query,
            "posted_at": utc_now().isoformat(),
        }
        with self._lock:
            history = self.load_posted_history()
            history.append(entry)
            serialized = json.dumps(history, ensure_ascii=False, indent=2)
            self._atomic_write_text(self.posted_history_path, serialized)
        return entry

    def clear_posted_history(self) -> None:
        """Clear recorded posted-video history."""
        with self._lock:
            self._atomic_write_text(self.posted_history_path, "[]")

    def get_posted_sets(self, *, include_drafts: bool = False) -> tuple[set[str], set[str]]:
        """Return (normalized_paths, fingerprints) of previously posted videos."""
        history = self.load_posted_history()
        paths: set[str] = set()
        fps: set[str] = set()
        for entry in history:
            mode = str(entry.get("publish_mode") or "publish")
            if not include_drafts and mode != "publish":
                continue
            vp = str(entry.get("video_path") or "").strip()
            if vp:
                paths.add(vp.lower())
            fp = str(entry.get("fingerprint") or "").strip()
            if fp:
                fps.add(fp)
        return paths, fps

    def get_active_queued_paths(self) -> set[str]:
        """Return normalized video paths currently pending or running in queue.json."""
        items = self.list_items()
        return {
            str(Path(item.video_path).resolve()).lower()
            for item in items
            if item.status in (TaskStatus.PENDING, TaskStatus.RUNNING) and item.video_path
        }

    def build_runner_counts(
        self,
        *,
        is_running: bool = False,
        is_paused: bool = False,
        captcha_paused: bool = False,
        captcha_message: str = "",
        active_item_id: str | None = None,
    ) -> RunnerState:
        """Compute a RunnerState snapshot from persisted queue counts."""
        with self._lock:
            items = self._read_queue_unlocked()
            return RunnerState(
                is_running=is_running,
                is_paused=is_paused,
                captcha_paused=captcha_paused,
                captcha_message=captcha_message,
                active_item_id=active_item_id,
                total_count=len(items),
                pending_count=sum(1 for item in items if item.status == TaskStatus.PENDING),
                completed_count=sum(1 for item in items if item.status == TaskStatus.COMPLETED),
                failed_count=sum(1 for item in items if item.status == TaskStatus.FAILED),
            )

    def load_settings(self) -> AppSettings:
        """Load persisted AppSettings, or defaults if settings.json does not exist."""
        with self._lock:
            if not self.settings_path.exists():
                return AppSettings()
            raw_text = self.settings_path.read_text(encoding="utf-8")
            if not raw_text.strip():
                return AppSettings()
            data = json.loads(raw_text)
            return AppSettings.model_validate(data)

    def save_settings(self, settings: AppSettings) -> AppSettings:
        """Atomically persist AppSettings to settings.json."""
        with self._lock:
            validated = AppSettings.model_validate(settings)
            serialized = json.dumps(validated.model_dump(mode="json"), ensure_ascii=False, indent=2)
            self._atomic_write_text(self.settings_path, serialized)
            return validated
