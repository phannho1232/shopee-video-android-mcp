"""Bulk product folder scanning, natural sorting, file fingerprinting, and caption generation."""

from __future__ import annotations

import hashlib
import random
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from app.storage import ALLOWED_VIDEO_EXTENSIONS

SHOPEE_CAPTION_MAX_CHARS = 150


class ScannedVideoFile(BaseModel):
    """Metadata for a single video discovered inside a product folder."""

    video_path: str
    filename: str
    size_bytes: int
    fingerprint: str
    suggested_title: str
    already_posted: bool = False
    already_queued: bool = False


def natural_sort_key(text: str) -> list[int | str]:
    """Sort key that orders numbers naturally (`video_2.mp4` before `video_10.mp4`)."""
    parts = re.split(r"(\d+)", text.lower())
    return [int(p) if p.isdigit() else p for p in parts]


def compute_video_fingerprint(path: Path, sample_bytes: int = 262_144) -> str:
    """Fast deterministic fingerprint from file size + first 256 KB SHA-256."""
    stat = path.stat()
    hasher = hashlib.sha256()
    hasher.update(str(stat.st_size).encode("ascii"))
    hasher.update(b":")
    with open(path, "rb") as handle:
        hasher.update(handle.read(sample_bytes))
    return hasher.hexdigest()[:24]


def clean_filename_title(filename: str) -> str:
    """Convert a raw filename like `ao_thun_form_rong_01.mp4` into a readable title."""
    stem = Path(filename).stem
    cleaned = re.sub(r"[_\-]+", " ", stem)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return stem or "Video"
    return cleaned[0].upper() + cleaned[1:]


def _strip_surrounding_quotes(raw_path: str) -> str:
    cleaned = (raw_path or "").strip()
    while len(cleaned) >= 2 and (
        (cleaned[0] == '"' and cleaned[-1] == '"')
        or (cleaned[0] == "'" and cleaned[-1] == "'")
    ):
        cleaned = cleaned[1:-1].strip()
    return cleaned.strip('"').strip("'").strip()


def validate_folder_path(raw_path: str) -> Path:
    """Validate and resolve a local Windows/POSIX folder path."""
    cleaned = _strip_surrounding_quotes(raw_path)
    if not cleaned:
        raise ValueError("Đường dẫn thư mục không được để trống.")
    resolved = Path(cleaned).expanduser().resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"Không tìm thấy thư mục: {resolved}")
    if not resolved.is_dir():
        raise ValueError(f"Đường dẫn không phải là thư mục: {resolved}")
    return resolved


def scan_video_folder(
    folder_path: str,
    *,
    recursive: bool = False,
    posted_paths: set[str] | None = None,
    posted_fingerprints: set[str] | None = None,
    queued_paths: set[str] | None = None,
) -> list[ScannedVideoFile]:
    """Scan a product folder for valid video files, flagging already-posted/queued items."""
    root = validate_folder_path(folder_path)
    posted_paths_norm = {p.lower() for p in (posted_paths or set())}
    posted_fps = set(posted_fingerprints or set())
    queued_paths_norm = {p.lower() for p in (queued_paths or set())}

    iterator = root.rglob("*") if recursive else root.iterdir()
    candidates: list[Path] = []
    for entry in iterator:
        if not entry.is_file():
            continue
        if entry.suffix.lower() not in ALLOWED_VIDEO_EXTENSIONS:
            continue
        try:
            if entry.stat().st_size <= 0:
                continue
        except OSError:
            continue
        candidates.append(entry.resolve())

    candidates.sort(key=lambda p: natural_sort_key(str(p.relative_to(root))))

    results: list[ScannedVideoFile] = []
    for video in candidates:
        fp = compute_video_fingerprint(video)
        norm_path = str(video).lower()
        results.append(
            ScannedVideoFile(
                video_path=str(video),
                filename=video.name,
                size_bytes=video.stat().st_size,
                fingerprint=fp,
                suggested_title=clean_filename_title(video.name),
                already_posted=(norm_path in posted_paths_norm) or (fp in posted_fps),
                already_queued=(norm_path in queued_paths_norm),
            )
        )
    return results


_INNERMOST_SPINTAX_RE = re.compile(r"\{([^{}]*\|[^{}]*)\}")


def expand_spintax(
    template: str,
    *,
    product_name: str = "",
    filename_title: str = "",
    index: int = 1,
    rng: random.Random | None = None,
) -> str:
    """Expand `{optA|optB}` spintax blocks and `{product}` / `{ten_sp}` / `{filename}` / `{index}` tokens."""
    rand = rng or random.Random()
    text = (template or "").strip()
    if not text:
        return ""

    # Replace placeholders first so spintax containing {product} expands cleanly
    replacements = {
        "{product}": product_name.strip(),
        "{ten_sp}": product_name.strip(),
        "{san_pham}": product_name.strip(),
        "{filename}": filename_title.strip(),
        "{ten_file}": filename_title.strip(),
        "{index}": str(index),
        "{stt}": str(index),
    }
    for token, value in replacements.items():
        text = text.replace(token, value)

    # Iteratively resolve innermost `{a|b|c}` spintax groups (supports nesting)
    for _ in range(16):
        match = _INNERMOST_SPINTAX_RE.search(text)
        if not match:
            break
        text = _INNERMOST_SPINTAX_RE.sub(
            lambda m: rand.choice(m.group(1).split("|")),
            text,
        )

    # Collapse redundant spaces while preserving intentional newlines
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()


DEFAULT_SPINTAX_TEMPLATE = (
    "{Review siêu thật|Mở hộp nhanh|Lên dáng cực xinh|Test thực tế|Góc săn deal} "
    "{ten_sp} {đang sale hời hôm nay|chất lượng quá ưng|giá tốt bấm giỏ hàng ngay|đừng bỏ lỡ deal này}!"
)


def generate_batch_captions(
    files: list[ScannedVideoFile],
    *,
    mode: Literal["spintax", "list", "filename"] = "spintax",
    product_name: str = "",
    template: str = "",
    caption_lines: list[str] | None = None,
    seed: int | None = None,
) -> list[str]:
    """Generate distinct captions for a batch of videos using spintax, pasted list, or filenames."""
    rng = random.Random(seed)
    clean_product = product_name.strip()

    if mode == "list":
        lines = [line.strip() for line in (caption_lines or []) if line and line.strip()]
        if not lines:
            return [
                f"{clean_product} - {f.suggested_title}".strip(" -") if clean_product else f.suggested_title
                for f in files
            ]
        return [lines[idx % len(lines)] for idx in range(len(files))]

    if mode == "filename":
        out: list[str] = []
        for f in files:
            if clean_product and clean_product.lower() not in f.suggested_title.lower():
                out.append(f"{clean_product} - {f.suggested_title}")
            else:
                out.append(f.suggested_title)
        return out

    # Default: spintax mode with duplicate avoidance across the batch
    active_template = (template or "").strip() or DEFAULT_SPINTAX_TEMPLATE
    used: set[str] = set()
    captions: list[str] = []
    for idx, f in enumerate(files, start=1):
        chosen = ""
        for _attempt in range(12):
            candidate = expand_spintax(
                active_template,
                product_name=clean_product or f.suggested_title,
                filename_title=f.suggested_title,
                index=idx,
                rng=rng,
            )
            chosen = candidate
            if candidate.lower() not in used:
                break
        used.add(chosen.lower())
        captions.append(chosen)
    return captions
