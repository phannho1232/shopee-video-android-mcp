"""End-to-end project & asset manager for the '1 Shopee Link -> Google Flow (15s/720p) -> Android Shopee' pipeline."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
import unicodedata
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image
from pydantic import BaseModel, Field

from app.adb.device_manager import DeviceManager
from app.automation.selector_engine import CaptchaDetectedError, detect_captcha_screen
from app.batch import SHOPEE_CAPTION_MAX_CHARS, compute_video_fingerprint, natural_sort_key
from app.config import DEFAULT_DATA_DIR
from app.models import PublishMode, format_full_caption, normalize_hashtags
from app.storage import ALLOWED_VIDEO_EXTENSIONS

DEFAULT_PROJECTS_DIR: Path = DEFAULT_DATA_DIR / "projects"


def utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def slugify_vietnamese(text: str, max_len: int = 48) -> str:
    """Convert Vietnamese text or a Shopee URL into a clean filesystem-safe slug."""
    raw = (text or "").strip().replace("đ", "d").replace("Đ", "D")
    normalized = unicodedata.normalize("NFKD", raw)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text).strip("-")
    if not slug:
        slug = "san-pham"
    return slug[:max_len].strip("-") or "san-pham"


def slug_from_shopee_url(url: str) -> str:
    """Derive a human-readable slug from a Shopee product URL."""
    parsed = urllib.parse.urlparse((url or "").strip())
    path = urllib.parse.unquote(parsed.path or "").strip("/")
    if path:
        # Remove trailing -i.<shopid>.<itemid> suffix for cleaner folder names
        cleaned = re.sub(r"-i\.\d+\.\d+$", "", path)
        cleaned = cleaned.split("/")[-1]
        if cleaned and cleaned.lower() not in {"product", "item"}:
            return slugify_vietnamese(cleaned, max_len=40)
    return "shopee-product"


class ProductMeta(BaseModel):
    """Extracted metadata, affiliate metrics, buyer insights, and local HD reference images."""

    product_url: str = Field(..., min_length=1)
    product_name: str = ""
    category: str = ""
    shop_name: str = ""
    price_text: str = ""
    commission_rate: str = ""
    rating_text: str = ""
    sold_text: str = ""
    liked_on_shopee: bool = False
    highlights: list[str] = Field(default_factory=list)
    customer_reviews: list[str] = Field(default_factory=list)
    description: str = ""
    image_paths: list[str] = Field(default_factory=list)
    extracted_from: str = ""
    updated_at: str = Field(default_factory=utc_iso)


class FlowScenePlan(BaseModel):
    """One planned 15s/720p Google Flow video + its matched Shopee caption/hashtags."""

    index: int = Field(..., ge=1)
    scene_slug: str = ""
    angle: str = ""
    flow_prompt: str = Field(..., min_length=1)
    reference_images: list[str] = Field(default_factory=list)
    duration_target_sec: int = Field(default=15, ge=5, le=60)
    aspect_ratio: str = "9:16"
    resolution: str = "720p"
    model_hint: str = "Omni 2 / Veo"
    title: str = ""
    caption: str = ""
    hashtags: list[str] = Field(default_factory=list)


class VideoProbeInfo(BaseModel):
    """Technical metadata returned by ffprobe for a downloaded Google Flow video."""

    path: str
    size_bytes: int
    duration_sec: float = 0.0
    width: int = 0
    height: int = 0
    video_codec: str = ""
    audio_codec: str = ""
    has_audio: bool = False
    is_vertical: bool = False
    valid: bool = True
    warnings: list[str] = Field(default_factory=list)


class ProjectState(BaseModel):
    """Resumable checkpoint state for one Link -> Google Flow -> Shopee Video project."""

    project_id: str
    project_dir: str
    product_url: str
    product_name: str = ""
    target_video_count: int = Field(default=5, ge=1, le=50)
    publish_mode: PublishMode = PublishMode.DRAFT
    stage: str = "initialized"
    extracted_images_count: int = 0
    planned_count: int = 0
    collected_videos: list[dict[str, Any]] = Field(default_factory=list)
    enqueued_item_ids: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_iso)
    updated_at: str = Field(default_factory=utc_iso)


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def init_project(
    product_url: str,
    *,
    product_name: str = "",
    target_count: int = 5,
    publish_mode: PublishMode = PublishMode.DRAFT,
    projects_root: Path | str = DEFAULT_PROJECTS_DIR,
) -> ProjectState:
    """Create a structured, resumable project folder for one Shopee product link."""
    clean_url = (product_url or "").strip()
    if not clean_url:
        raise ValueError("product_url không được để trống.")

    base_slug = slugify_vietnamese(product_name, max_len=36) if product_name.strip() else slug_from_shopee_url(clean_url)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    project_id = f"{stamp}_{base_slug}"
    root = Path(projects_root).resolve()
    project_dir = root / project_id

    for sub in ("images", "videos"):
        (project_dir / sub).mkdir(parents=True, exist_ok=True)

    meta = ProductMeta(
        product_url=clean_url,
        product_name=product_name.strip(),
    )
    _write_json(project_dir / "product.json", meta.model_dump(mode="json"))

    state = ProjectState(
        project_id=project_id,
        project_dir=str(project_dir),
        product_url=clean_url,
        product_name=product_name.strip(),
        target_video_count=max(1, min(50, int(target_count))),
        publish_mode=publish_mode,
        stage="initialized",
    )
    _write_json(project_dir / "state.json", state.model_dump(mode="json"))
    return state


def load_project_state(project_dir: Path | str) -> ProjectState:
    pdir = Path(project_dir).expanduser().resolve()
    state_path = pdir / "state.json"
    if not state_path.is_file():
        raise FileNotFoundError(f"Không tìm thấy state.json trong dự án: {pdir}")
    return ProjectState.model_validate(_read_json(state_path))


def save_project_state(state: ProjectState) -> ProjectState:
    state.updated_at = utc_iso()
    pdir = Path(state.project_dir)
    _write_json(pdir / "state.json", state.model_dump(mode="json"))
    return state


def load_product_meta(project_dir: Path | str) -> ProductMeta:
    pdir = Path(project_dir).expanduser().resolve()
    return ProductMeta.model_validate(_read_json(pdir / "product.json"))


def save_product_meta(project_dir: Path | str, meta: ProductMeta) -> ProjectState:
    pdir = Path(project_dir).expanduser().resolve()
    meta.updated_at = utc_iso()
    # Auto-discover any images already saved in images/
    images_dir = pdir / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    discovered = sorted(
        [
            str(p.resolve())
            for p in images_dir.iterdir()
            if p.is_file() and p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}
        ],
        key=lambda s: natural_sort_key(Path(s).name),
    )
    if discovered and not meta.image_paths:
        meta.image_paths = discovered
    _write_json(pdir / "product.json", meta.model_dump(mode="json"))

    state = load_project_state(pdir)
    state.product_name = meta.product_name or state.product_name
    state.extracted_images_count = len(meta.image_paths or discovered)
    if state.stage == "initialized":
        state.stage = "product_extracted"
    return save_project_state(state)


def extract_product_from_phone(
    project_dir: Path | str,
    device_manager: DeviceManager,
    *,
    serial: str | None = None,
    wait_seconds: float = 4.5,
    swipe_gallery_shots: int = 3,
) -> dict[str, Any]:
    """Open the Shopee product URL on the logged-in Android phone, read UI info, and capture reference product shots.

    Never bypasses CAPTCHA: raises CaptchaDetectedError immediately if Shopee displays a slider check.
    """
    pdir = Path(project_dir).expanduser().resolve()
    meta = load_product_meta(pdir)
    target = serial.strip() if serial and serial.strip() else device_manager.select_target_serial()
    ui_dev = device_manager.open_ui_device(target)

    # Wake device & open Shopee product link directly via Android VIEW intent
    try:
        ui_dev.keyevent("224")
    except Exception:
        pass
    escaped_url = meta.product_url.replace('"', '\\"')
    ui_dev.shell(f'am start -a android.intent.action.VIEW -d "{escaped_url}" com.shopee.vn')
    time.sleep(max(1.0, wait_seconds))

    captcha = detect_captcha_screen(ui_dev)
    if captcha:
        raise CaptchaDetectedError(
            f"Shopee hiển thị màn hình Xác nhận ({captcha}) khi mở link sản phẩm. "
            "Vui lòng tự kéo xác nhận trên điện thoại rồi chạy lại bước trích xuất."
        )

    # Capture hero & swiped gallery product reference images (top square hero region)
    images_dir = pdir / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    captured_paths: list[str] = []
    width, height = ui_dev.window_size()
    # Shopee product hero carousel occupies roughly top 8%..52% of a portrait screen
    crop_top = int(height * 0.08)
    crop_bottom = int(height * 0.54)

    for idx in range(max(1, min(6, swipe_gallery_shots))):
        png = ui_dev.screenshot_png()
        raw_shot = images_dir / f"phone_screen_{idx + 1:02d}.png"
        raw_shot.write_bytes(png)

        hero_path = images_dir / f"product_ref_{idx + 1:02d}.jpg"
        with Image.open(raw_shot) as img:
            rgb = img.convert("RGB")
            w, h = rgb.size
            top = max(0, min(h - 10, int(h * 0.08)))
            bottom = max(top + 10, min(h, int(h * 0.54)))
            cropped = rgb.crop((0, top, w, bottom))
            cropped.save(hero_path, format="JPEG", quality=92)
        captured_paths.append(str(hero_path.resolve()))
        raw_shot.unlink(missing_ok=True)

        if idx + 1 < swipe_gallery_shots:
            ui_dev.shell(
                f"input swipe {int(width * 0.82)} {int((crop_top + crop_bottom) / 2)} "
                f"{int(width * 0.18)} {int((crop_top + crop_bottom) / 2)} 280"
            )
            time.sleep(1.0)

    # Extract readable product title & price if underlying uiautomator2 dump_hierarchy is available
    extracted_name = meta.product_name
    extracted_price = meta.price_text
    highlights = list(meta.highlights)
    raw_d = getattr(ui_dev, "_d", None)
    if raw_d is not None and hasattr(raw_d, "dump_hierarchy"):
        try:
            import xml.etree.ElementTree as ET

            xml_str = raw_d.dump_hierarchy()
            root = ET.fromstring(xml_str)
            texts: list[str] = []
            for el in root.iter("node"):
                t = (el.attrib.get("text") or "").strip()
                if len(t) >= 4:
                    texts.append(t)
            for t in texts:
                if not extracted_price and ("₫" in t or re.search(r"\d{2,3}\.\d{3}", t)):
                    extracted_price = t
                elif not extracted_name and len(t) >= 18 and "Shopee" not in t and "₫" not in t:
                    extracted_name = t
            if not highlights:
                highlights = [t for t in texts if 12 <= len(t) <= 120][:8]
        except Exception:
            pass

    meta.product_name = extracted_name
    meta.price_text = extracted_price
    meta.highlights = highlights
    meta.image_paths = captured_paths
    meta.extracted_from = f"android_phone:{target}"
    state = save_product_meta(pdir, meta)
    return {
        "state": state.model_dump(mode="json"),
        "product": meta.model_dump(mode="json"),
    }


def validate_and_save_plan(
    project_dir: Path | str,
    scenes: list[FlowScenePlan] | list[dict[str, Any]],
    *,
    auto_trim_captions: bool = False,
) -> dict[str, Any]:
    """Validate Flow prompts & Shopee captions (<= 150 chars, unique) and persist prompts.json."""
    pdir = Path(project_dir).expanduser().resolve()
    state = load_project_state(pdir)
    if not scenes:
        raise ValueError("Danh sách kịch bản (scenes) không được trống.")

    validated: list[FlowScenePlan] = []
    warnings: list[str] = []
    seen_captions: set[str] = set()

    for pos, raw in enumerate(scenes, start=1):
        data = raw.model_dump() if isinstance(raw, FlowScenePlan) else dict(raw)
        data.setdefault("index", pos)
        data["hashtags"] = normalize_hashtags(data.get("hashtags"))
        scene = FlowScenePlan.model_validate(data)
        if not scene.scene_slug:
            scene.scene_slug = slugify_vietnamese(scene.title or scene.angle or f"video-{scene.index}", max_len=32)

        full_text = format_full_caption(scene.caption, scene.hashtags)
        if len(full_text) > SHOPEE_CAPTION_MAX_CHARS:
            if auto_trim_captions:
                tag_line = " ".join(scene.hashtags)
                budget = SHOPEE_CAPTION_MAX_CHARS - (len(tag_line) + 2 if tag_line else 0)
                if budget > 10:
                    scene.caption = scene.caption[:budget].rsplit(" ", 1)[0].strip()
                    warnings.append(
                        f"Video #{scene.index}: đã rút gọn caption xuống ≤ {SHOPEE_CAPTION_MAX_CHARS} ký tự."
                    )
                else:
                    warnings.append(
                        f"Video #{scene.index}: hashtag quá dài khiến tổng vượt {SHOPEE_CAPTION_MAX_CHARS} ký tự."
                    )
            else:
                raise ValueError(
                    f"Video #{scene.index} có tổng mô tả + hashtag dài {len(full_text)} ký tự "
                    f"(vượt giới hạn {SHOPEE_CAPTION_MAX_CHARS} ký tự của Shopee)."
                )

        norm_key = full_text.strip().lower()
        if norm_key and norm_key in seen_captions:
            warnings.append(f"Video #{scene.index}: mô tả bị trùng với một video khác trong lô.")
        if norm_key:
            seen_captions.add(norm_key)

        validated.append(scene)

    payload = {
        "project_id": state.project_id,
        "product_url": state.product_url,
        "product_name": state.product_name,
        "created_at": utc_iso(),
        "scenes": [s.model_dump(mode="json") for s in validated],
    }
    _write_json(pdir / "prompts.json", payload)

    state.planned_count = len(validated)
    state.target_video_count = len(validated)
    state.stage = "planned"
    save_project_state(state)

    return {
        "state": state.model_dump(mode="json"),
        "prompts_path": str((pdir / "prompts.json").resolve()),
        "scene_count": len(validated),
        "warnings": warnings,
    }


def probe_video_file(video_path: Path | str) -> VideoProbeInfo:
    """Inspect a downloaded video with ffprobe (resolution, duration, codecs, integrity)."""
    path = Path(video_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Không tìm thấy file video: {path}")
    size_bytes = path.stat().st_size
    if size_bytes <= 0:
        return VideoProbeInfo(
            path=str(path),
            size_bytes=0,
            valid=False,
            warnings=["File video rỗng (0 bytes)."],
        )

    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return VideoProbeInfo(
            path=str(path),
            size_bytes=size_bytes,
            valid=True,
            warnings=["Không tìm thấy ffprobe trong PATH; chỉ kiểm tra kích thước file."],
        )

    cmd = [
        ffprobe,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    if proc.returncode != 0 or not proc.stdout.strip():
        return VideoProbeInfo(
            path=str(path),
            size_bytes=size_bytes,
            valid=False,
            warnings=[f"ffprobe không đọc được video (file có thể hỏng): {proc.stderr.strip()}"],
        )

    info = json.loads(proc.stdout)
    streams = info.get("streams", [])
    fmt = info.get("format", {})
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    if v_stream is None:
        return VideoProbeInfo(
            path=str(path),
            size_bytes=size_bytes,
            valid=False,
            warnings=["File không chứa luồng hình ảnh (video stream)."],
        )

    width = int(v_stream.get("width") or 0)
    height = int(v_stream.get("height") or 0)
    duration = float(fmt.get("duration") or v_stream.get("duration") or 0.0)
    v_codec = str(v_stream.get("codec_name") or "")
    a_codec = str(a_stream.get("codec_name") or "") if a_stream else ""

    warnings: list[str] = []
    is_vertical = height > width if (width > 0 and height > 0) else False
    if width > 0 and height > 0 and not is_vertical:
        warnings.append(f"Video đang ở khung ngang ({width}x{height}), Shopee Video tối ưu khung dọc 9:16.")
    if duration > 0 and duration < 3.0:
        warnings.append(f"Video quá ngắn ({duration:.1f}s).")
    if min(width, height) > 0 and min(width, height) < 720:
        warnings.append(f"Độ phân giải dưới 720p ({width}x{height}).")

    return VideoProbeInfo(
        path=str(path),
        size_bytes=size_bytes,
        duration_sec=round(duration, 2),
        width=width,
        height=height,
        video_codec=v_codec,
        audio_codec=a_codec,
        has_audio=a_stream is not None,
        is_vertical=is_vertical,
        valid=True,
        warnings=warnings,
    )


def collect_flow_videos(
    project_dir: Path | str,
    *,
    source_files: list[str] | None = None,
    from_dir: str | None = None,
    since_minutes: float = 120.0,
    move_files: bool = False,
) -> dict[str, Any]:
    """Collect & ffprobe-verify downloaded Google Flow .mp4 videos into project/videos/ and build captions.json."""
    pdir = Path(project_dir).expanduser().resolve()
    state = load_project_state(pdir)
    videos_dir = pdir / "videos"
    videos_dir.mkdir(parents=True, exist_ok=True)

    prompts_path = pdir / "prompts.json"
    scenes: list[FlowScenePlan] = []
    if prompts_path.is_file():
        raw_prompts = _read_json(prompts_path)
        scenes = [FlowScenePlan.model_validate(s) for s in raw_prompts.get("scenes", [])]

    # Existing fingerprints inside project/videos/ to avoid re-importing duplicates
    existing_fps: set[str] = set()
    existing_videos = sorted(
        [
            p.resolve()
            for p in videos_dir.iterdir()
            if p.is_file() and p.suffix.lower() in ALLOWED_VIDEO_EXTENSIONS and p.stat().st_size > 0
        ],
        key=lambda p: natural_sort_key(p.name),
    )
    for ev in existing_videos:
        existing_fps.add(compute_video_fingerprint(ev))

    candidates: list[Path] = []
    if source_files:
        for raw_f in source_files:
            p = Path(raw_f.strip().strip('"').strip("'")).expanduser().resolve()
            if p.is_file() and p.suffix.lower() in ALLOWED_VIDEO_EXTENSIONS:
                candidates.append(p)
    elif from_dir:
        src_dir = Path(from_dir.strip().strip('"').strip("'")).expanduser().resolve()
        if not src_dir.is_dir():
            raise FileNotFoundError(f"Không tìm thấy thư mục nguồn: {src_dir}")
        cutoff = time.time() - max(0.0, since_minutes) * 60.0 if since_minutes > 0 else 0.0
        for entry in src_dir.iterdir():
            if not entry.is_file():
                continue
            if entry.suffix.lower() not in ALLOWED_VIDEO_EXTENSIONS:
                continue
            try:
                st = entry.stat()
            except OSError:
                continue
            if st.st_size <= 0:
                continue
            if cutoff > 0 and st.st_mtime < cutoff:
                continue
            candidates.append(entry.resolve())
        candidates.sort(key=lambda p: p.stat().st_mtime)

    imported: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []

    next_index = len(existing_videos) + 1
    for src in candidates:
        fp = compute_video_fingerprint(src)
        if fp in existing_fps:
            continue
        probe = probe_video_file(src)
        if not probe.valid:
            rejected.append({"source": str(src), "warnings": probe.warnings})
            continue

        scene_slug = (
            scenes[next_index - 1].scene_slug
            if next_index - 1 < len(scenes)
            else slugify_vietnamese(src.stem, max_len=28)
        )
        dest_name = f"{next_index:02d}_{scene_slug}{src.suffix.lower()}"
        dest = (videos_dir / dest_name).resolve()
        if src != dest:
            if move_files:
                shutil.move(str(src), str(dest))
            else:
                shutil.copy2(str(src), str(dest))
        existing_fps.add(fp)
        probe.path = str(dest)
        imported.append(probe.model_dump(mode="json"))
        next_index += 1

    # Rebuild ordered manifest of all valid videos in project/videos/ + captions.json
    all_videos = sorted(
        [
            p.resolve()
            for p in videos_dir.iterdir()
            if p.is_file() and p.suffix.lower() in ALLOWED_VIDEO_EXTENSIONS and p.stat().st_size > 0
        ],
        key=lambda p: natural_sort_key(p.name),
    )

    captions_manifest: list[dict[str, Any]] = []
    collected_records: list[dict[str, Any]] = []
    for idx, vid in enumerate(all_videos):
        probe = probe_video_file(vid)
        collected_records.append(probe.model_dump(mode="json"))
        if idx < len(scenes):
            sc = scenes[idx]
            captions_manifest.append(
                {
                    "video_path": str(vid),
                    "filename": vid.name,
                    "title": sc.title or f"{state.product_name or 'Shopee Video'} #{idx + 1}",
                    "caption": sc.caption,
                    "hashtags": sc.hashtags,
                }
            )
        else:
            captions_manifest.append(
                {
                    "video_path": str(vid),
                    "filename": vid.name,
                    "title": f"{state.product_name or 'Shopee Video'} #{idx + 1}",
                    "caption": state.product_name or vid.stem,
                    "hashtags": ["#shopeevideo", "#review"],
                }
            )

    captions_path = pdir / "captions.json"
    _write_json(captions_path, captions_manifest)

    state.collected_videos = collected_records
    if collected_records:
        state.stage = "videos_ready"
    save_project_state(state)

    return {
        "state": state.model_dump(mode="json"),
        "videos_dir": str(videos_dir.resolve()),
        "captions_path": str(captions_path.resolve()),
        "newly_imported_count": len(imported),
        "total_ready_videos": len(collected_records),
        "rejected": rejected,
        "videos": collected_records,
    }


def list_projects(projects_root: Path | str = DEFAULT_PROJECTS_DIR) -> list[dict[str, Any]]:
    """List existing Flow-to-Shopee projects sorted newest first."""
    root = Path(projects_root).resolve()
    if not root.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for child in sorted(root.iterdir(), key=lambda p: p.name, reverse=True):
        state_file = child / "state.json"
        if child.is_dir() and state_file.is_file():
            try:
                out.append(ProjectState.model_validate(_read_json(state_file)).model_dump(mode="json"))
            except Exception:
                continue
    return out
