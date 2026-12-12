"""Configuration paths, ADB environment bootstrap, and selector schema."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent
DEFAULT_ADB_PATH: Path = PROJECT_ROOT / "tools" / "platform-tools" / "adb.exe"
DEFAULT_SELECTORS_PATH: Path = PROJECT_ROOT / "config" / "shopee_selectors.json"
DEFAULT_DATA_DIR: Path = PROJECT_ROOT / "data"

REQUIRED_SELECTOR_STEPS: tuple[str, ...] = (
    "video_tab",
    "video_subtab",
    "create_video_btn",
    "upload_gallery_btn",
    "gallery_video_tab",
    "gallery_first_video",
    "next_btn",
    "caption_input",
    "add_product_btn",
    "product_tab_shop",
    "product_tab_affiliate",
    "product_tab_link",
    "product_search_input",
    "product_import_link_btn",
    "product_item_add_btn",
    "product_confirm_done_btn",
    "publish_btn",
    "draft_btn",
)

SUPPORTED_SELECTOR_KEYS: frozenset[str] = frozenset(
    {
        "text",
        "text_contains",
        "text_regex",
        "content_desc",
        "content_desc_contains",
        "resource_id_contains",
        "class_name",
    }
)


def _validate_selector_dict(spec: dict[str, Any], context: str) -> dict[str, str]:
    if not isinstance(spec, dict) or not spec:
        raise ValueError(f"{context}: selector entry must be a non-empty dictionary")
    validated: dict[str, str] = {}
    for key, value in spec.items():
        if key not in SUPPORTED_SELECTOR_KEYS:
            raise ValueError(f"{context}: unsupported selector key {key!r}")
        if not isinstance(value, str) or not value:
            raise ValueError(f"{context}: selector value for {key!r} must be a non-empty string")
        validated[key] = value
    return validated


class TimingsConfig(BaseModel):
    """Timing configuration values loaded from shopee_selectors.json."""

    step_delay: float = Field(..., ge=0.0)
    after_push_scan_wait: float = Field(..., ge=0.0)
    app_launch_wait: float = Field(..., ge=0.0)
    element_timeout: float = Field(..., ge=0.0)
    upload_finish_wait: float = Field(..., ge=0.0)
    cleanup_delay: float = Field(..., ge=0.0)


class StepConfig(BaseModel):
    """Configuration for one automation UI step."""

    label: str = Field(..., min_length=1)
    selectors: list[dict[str, str]] = Field(..., min_length=1)
    fallback_ratio: tuple[float, float] | None = None

    @field_validator("selectors")
    @classmethod
    def validate_selectors(cls, value: list[dict[str, str]]) -> list[dict[str, str]]:
        return [_validate_selector_dict(item, f"selectors[{idx}]") for idx, item in enumerate(value)]

    @field_validator("fallback_ratio")
    @classmethod
    def validate_fallback_ratio(
        cls, value: tuple[float, float] | None
    ) -> tuple[float, float] | None:
        if value is None:
            return None
        rx, ry = value
        if not (0.0 <= rx <= 1.0 and 0.0 <= ry <= 1.0):
            raise ValueError("fallback_ratio coordinates must be between 0.0 and 1.0")
        return (float(rx), float(ry))


class SelectorConfig(BaseModel):
    """Canonical configuration loaded from config/shopee_selectors.json."""

    app_package: str = Field(..., min_length=1)
    remote_video_dir: str = Field(..., min_length=1)
    timings: TimingsConfig
    popups_dismiss: list[dict[str, str]] = Field(default_factory=list)
    steps: dict[str, StepConfig]

    @field_validator("popups_dismiss")
    @classmethod
    def validate_popups_dismiss(cls, value: list[dict[str, str]]) -> list[dict[str, str]]:
        return [
            _validate_selector_dict(item, f"popups_dismiss[{idx}]")
            for idx, item in enumerate(value)
        ]

    @model_validator(mode="after")
    def validate_required_steps(self) -> SelectorConfig:
        missing = [step for step in REQUIRED_SELECTOR_STEPS if step not in self.steps]
        if missing:
            raise ValueError(f"Missing required selector steps: {', '.join(missing)}")
        return self


def ensure_adb_env(adb_path: Path | str | None = None) -> Path:
    """Configure ADBUTILS_ADB_PATH and PATH to use the bundled adb.exe."""
    candidate = Path(adb_path) if adb_path is not None else DEFAULT_ADB_PATH
    resolved_path = candidate.resolve()
    if not resolved_path.is_file():
        raise FileNotFoundError(f"ADB executable not found: {resolved_path}")

    os.environ["ADBUTILS_ADB_PATH"] = str(resolved_path)

    parent_dir = str(resolved_path.parent)
    current_path = os.environ.get("PATH", "")
    path_entries = [entry for entry in current_path.split(os.pathsep) if entry]
    if os.name == "nt":
        already_present = any(
            os.path.normcase(os.path.normpath(entry)) == os.path.normcase(os.path.normpath(parent_dir))
            for entry in path_entries
        )
    else:
        already_present = any(
            os.path.normpath(entry) == os.path.normpath(parent_dir) for entry in path_entries
        )

    if not already_present:
        os.environ["PATH"] = (
            f"{parent_dir}{os.pathsep}{current_path}" if current_path else parent_dir
        )

    return resolved_path


def load_selector_config(path: Path | str = DEFAULT_SELECTORS_PATH) -> SelectorConfig:
    """Load and validate Shopee selector configuration JSON."""
    target = Path(path)
    if not target.is_file():
        raise FileNotFoundError(f"Selector config file not found: {target}")
    raw_text = target.read_text(encoding="utf-8")
    data = json.loads(raw_text)
    return SelectorConfig.model_validate(data)
