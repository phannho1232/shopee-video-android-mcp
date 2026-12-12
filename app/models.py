"""Pydantic v2 domain, API, settings, and WebSocket event models."""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.config import DEFAULT_ADB_PATH


def utc_now() -> datetime:
    """Return current timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


def normalize_hashtags(raw_hashtags: list[str] | str | None) -> list[str]:
    """Normalize hashtags into unique `#tag` strings without whitespace."""
    if raw_hashtags is None:
        return []
    if isinstance(raw_hashtags, str):
        raw_items = [raw_hashtags]
    elif isinstance(raw_hashtags, list):
        raw_items = [str(item) for item in raw_hashtags]
    else:
        raise ValueError("hashtags must be a list of strings or a string")

    normalized: list[str] = []
    seen_lower: set[str] = set()

    for entry in raw_items:
        tokens = re.split(r"[\s,]+", entry.strip())
        for token in tokens:
            cleaned = re.sub(r"\s+", "", token).lstrip("#").strip()
            if not cleaned:
                continue
            tag = f"#{cleaned}"
            key = tag.lower()
            if key not in seen_lower:
                seen_lower.add(key)
                normalized.append(tag)

    return normalized


def format_full_caption(caption: str, hashtags: list[str] | str | None) -> str:
    """Combine caption text and normalized hashtags for Shopee video description."""
    clean_caption = (caption or "").strip()
    norm_tags = normalize_hashtags(hashtags)
    tag_line = " ".join(norm_tags)

    if clean_caption and tag_line:
        return f"{clean_caption}\n\n{tag_line}"
    if clean_caption:
        return clean_caption
    return tag_line


class TaskStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class PublishMode(str, Enum):
    PUBLISH = "publish"
    DRAFT = "draft"


class ProductSourceType(str, Enum):
    NONE = "none"
    SHOP = "shop"
    AFFILIATE = "affiliate"
    LIKED = "liked"
    LINK = "link"


class ProductAttachment(BaseModel):
    """Product attachment configuration for a Shopee video."""

    mode: ProductSourceType = ProductSourceType.NONE
    query: str = ""
    product_url: str = ""
    item_index: int = Field(default=0, ge=0, le=50)

    @model_validator(mode="after")
    def validate_attachment(self) -> ProductAttachment:
        self.query = self.query.strip()
        self.product_url = self.product_url.strip()
        if self.mode == ProductSourceType.LINK and not self.product_url:
            raise ValueError("product_url is required and must be non-empty when mode is 'link'")
        return self


class VideoSourceType(str, Enum):
    LOCAL_PATH = "local_path"
    UPLOADED = "uploaded"


class QueueItem(BaseModel):
    """Persisted queue item representing one Shopee video automation job."""

    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    title: str = ""
    video_source: VideoSourceType
    video_path: str = Field(..., min_length=1)
    original_filename: str = Field(..., min_length=1)
    caption: str = ""
    hashtags: list[str] = Field(default_factory=list)
    product: ProductAttachment = Field(default_factory=ProductAttachment)
    publish_mode: PublishMode = PublishMode.PUBLISH
    status: TaskStatus = TaskStatus.PENDING
    current_step: str = ""
    progress_percent: int = Field(default=0, ge=0, le=100)
    error_message: str = ""
    retry_count: int = Field(default=0, ge=0)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    completed_at: datetime | None = None

    @field_validator("hashtags", mode="before")
    @classmethod
    def normalize_tags(cls, value: Any) -> list[str]:
        return normalize_hashtags(value)

    @model_validator(mode="after")
    def ensure_default_title(self) -> QueueItem:
        self.title = self.title.strip() or self.original_filename
        return self


class QueueItemCreate(BaseModel):
    """Payload to add a new video item to the queue."""

    title: str = ""
    video_source: VideoSourceType
    video_path: str = Field(..., min_length=1)
    original_filename: str = ""
    caption: str = ""
    hashtags: list[str] = Field(default_factory=list)
    product: ProductAttachment = Field(default_factory=ProductAttachment)
    publish_mode: PublishMode = PublishMode.PUBLISH

    @field_validator("hashtags", mode="before")
    @classmethod
    def normalize_tags(cls, value: Any) -> list[str]:
        return normalize_hashtags(value)


class QueueItemUpdate(BaseModel):
    """Payload to edit an existing non-running queue item."""

    title: str | None = None
    caption: str | None = None
    hashtags: list[str] | None = None
    product: ProductAttachment | None = None
    publish_mode: PublishMode | None = None

    @field_validator("hashtags", mode="before")
    @classmethod
    def normalize_tags(cls, value: Any) -> list[str] | None:
        if value is None:
            return None
        return normalize_hashtags(value)


class DeviceConnectionState(str, Enum):
    DEVICE = "device"
    OFFLINE = "offline"
    UNAUTHORIZED = "unauthorized"
    DISCONNECTED = "disconnected"


class DeviceInfo(BaseModel):
    """Snapshot of the currently connected or selected Android device."""

    serial: str = ""
    transport: Literal["usb", "wifi", "unknown"] = "unknown"
    state: DeviceConnectionState = DeviceConnectionState.DISCONNECTED
    model: str = ""
    android_version: str = ""
    screen_width: int = 0
    screen_height: int = 0
    active_package: str = ""
    uiautomator_ready: bool = False


class AppSettings(BaseModel):
    """Runtime user preferences stored in data/settings.json."""

    adb_path: str = Field(default_factory=lambda: str(DEFAULT_ADB_PATH))
    preferred_serial: str = ""
    wifi_endpoint: str = ""
    cleanup_remote_video: bool = True
    clear_gallery_before_push: bool = False
    restart_shopee_before_each: bool = True
    use_fallback_ratio: bool = True
    delay_between_videos_min: int = Field(default=0, ge=0, le=3600)
    delay_between_videos_max: int = Field(default=0, ge=0, le=3600)
    pause_on_captcha: bool = True
    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1024, le=65535)

    @model_validator(mode="after")
    def ensure_delay_order(self) -> AppSettings:
        if self.delay_between_videos_max < self.delay_between_videos_min:
            self.delay_between_videos_max = self.delay_between_videos_min
        return self


class RunnerState(BaseModel):
    """Live state of the sequential queue runner."""

    is_running: bool = False
    is_paused: bool = False
    captcha_paused: bool = False
    captcha_message: str = ""
    active_item_id: str | None = None
    total_count: int = 0
    pending_count: int = 0
    completed_count: int = 0
    failed_count: int = 0


class LogEntry(BaseModel):
    """Structured activity log entry emitted over REST and WebSocket."""

    timestamp: datetime = Field(default_factory=utc_now)
    level: Literal["INFO", "WARNING", "ERROR"] = "INFO"
    item_id: str | None = None
    step: str = ""
    message: str = Field(..., min_length=1)
