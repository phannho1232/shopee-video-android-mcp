"""Shopee Video automation state machine driven by config/shopee_selectors.json."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable

from app.adb.device_manager import DeviceManager
from app.automation.selector_engine import (
    CaptchaDetectedError,
    ElementNotFoundError,
    TaskCancelledError,
    detect_captcha_screen,
    dismiss_popups,
    find_element,
    perform_input_step,
    perform_tap_step,
)
from app.config import SelectorConfig, StepConfig
from app.models import (
    AppSettings,
    ProductSourceType,
    PublishMode,
    QueueItem,
    TaskStatus,
    format_full_caption,
)
from app.storage import validate_local_video_path

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class BotRunResult:
    """Outcome metadata returned by ShopeeBot.run_item."""

    status: TaskStatus
    serial: str
    remote_path: str | None = None
    cleanup_performed: bool = False
    cleanup_cancelled: bool = False


def _navigation_safe_popups(popups: list[dict[str, str]]) -> list[dict[str, str]]:
    """Filter out generic close-icon matchers that accidentally exit Gallery/Editor screens.

    On Shopee VN, `com.shopee.vn:id/iv_close` and `content_desc_contains: close` match the
    screen's own Back/Exit arrow on Gallery (`SSZMediaActivity`) and Video Editor
    (`SSZMultipleEditActivity`). Keep explicit dialog text dismissers while omitting
    generic close-icon matchers inside the video creation flow.
    """
    safe: list[dict[str, str]] = []
    for spec in popups:
        rid = spec.get("resource_id_contains", "").lower()
        desc_c = spec.get("content_desc_contains", "").lower()
        if rid in {"iv_close", "btn_close"} or desc_c in {"close", "đóng"}:
            continue
        safe.append(spec)
    return safe


def _is_still_on_caption_screen(device) -> bool:
    """Return True if Shopee is still on PublishVideoActivity (Caption/Publish screen)."""
    return any(
        device.selector(**kw).exists(timeout=0.0)
        for kw in (
            {"resourceIdMatches": r".*et_caption.*"},
            {"resourceIdMatches": r".*btn_post.*"},
            {"resourceIdMatches": r".*tv_drafts_box.*"},
            {"resourceIdMatches": r".*ll_add_product_symbol.*"},
            {"text": "Nhấn để thêm sản phẩm"},
            {"text": "Bản nháp"},
            {"text": "Lưu nháp"},
        )
    )


def _is_product_picker_open(device) -> bool:
    """Return True ONLY when Shopee has genuinely transitioned into the Product Picker screen."""
    if _is_still_on_caption_screen(device):
        return False
    return any(
        device.selector(**kw).exists(timeout=0.0)
        for kw in (
            {"text": "Thêm sản phẩm"},
            {"text": "Shop của tôi"},
            {"text": "Của tôi"},
            {"text": "Đã thích"},
            {"text": "Yêu thích"},
            {"text": "Tất cả"},
            {"text": "Tiếp thị liên kết"},
            {"text": "Thêm bằng liên kết"},
            {"text": "Nhập liên kết"},
            {"textContains": "Tìm kiếm sản phẩm"},
        )
    )


def _is_keyboard_open(device) -> bool | None:
    """Return True/False if Android reports IME visibility, or None if unavailable (e.g. fakes)."""
    try:
        out = device.shell("dumpsys input_method | grep -m1 mInputShown") or ""
    except Exception:
        return None
    if "mInputShown=true" in out:
        return True
    if "mInputShown=false" in out:
        return False
    return None


def _is_camera_or_gallery_open(device) -> bool:
    """Return True when Shopee has genuinely entered Camera or Gallery (`SSZMediaActivity`)."""
    markers = (
        {"resourceIdMatches": r".*ll_gallery_entrance.*"},
        {"resourceIdMatches": r".*tv_gallery_entrance.*"},
        {"resourceIdMatches": r".*tv_pick_title.*"},
        {"resourceIdMatches": r".*tabs_gallery.*"},
        {"resourceIdMatches": r".*ll_check.*"},
        {"text": "Thư viện"},
        {"text": "Tải lên"},
        {"text": "Bộ sưu tập"},
    )
    for kwargs in markers:
        try:
            if device.selector(**kwargs).exists(timeout=0.0):
                return True
        except Exception:
            continue
    return False


def _is_stuck_in_creation_subscreen(device) -> bool:
    """Detect whether Shopee resumed inside an unfinished Gallery/Editor/Caption/Picker screen."""
    markers = (
        {"resourceIdMatches": r".*tv_pick_title.*"},
        {"resourceIdMatches": r".*ll_gallery_entrance.*"},
        {"resourceIdMatches": r".*tv_compress.*"},
        {"resourceIdMatches": r".*et_caption.*"},
        {"text": "Thêm sản phẩm"},
    )
    for kwargs in markers:
        try:
            if device.selector(**kwargs).exists(timeout=0.0):
                return True
        except Exception:
            continue
    return False


def _cancellable_sleep(
    seconds: float,
    check_cancelled: Callable[[], None],
    sleep_fn: Callable[[float], None] = time.sleep,
    cancel_event: threading.Event | None = None,
    tick_seconds: float = 0.5,
) -> None:
    """Sleep for `seconds` while honoring cancellation promptly."""
    check_cancelled()
    if seconds <= 0.0:
        return

    if cancel_event is not None and sleep_fn is time.sleep:
        # Event.wait wakes immediately when stop() sets cancel_event.
        cancelled = cancel_event.wait(timeout=seconds)
        if cancelled:
            check_cancelled()
        check_cancelled()
        return

    remaining = float(seconds)
    step = max(0.05, tick_seconds)
    while remaining > 0.0:
        check_cancelled()
        chunk = min(step, remaining)
        sleep_fn(chunk)
        remaining -= chunk
    check_cancelled()


class ShopeeBot:
    """Executes one QueueItem on a connected Android device using SelectorConfig."""

    def __init__(
        self,
        device_manager: DeviceManager,
        selector_config: SelectorConfig,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._device_manager = device_manager
        self._cfg = selector_config
        self._sleep = sleep_fn

    def run_item(
        self,
        item: QueueItem,
        settings: AppSettings,
        cancel_event: threading.Event | None = None,
        on_progress: Callable[[str, int], None] | None = None,
        on_log: Callable[[str, str, str], None] | None = None,
        on_completed: Callable[[], None] | None = None,
    ) -> BotRunResult:
        """Run the 8-step Shopee Video automation flow for one QueueItem."""
        cfg = self._cfg
        timings = cfg.timings
        use_fallback = settings.use_fallback_ratio
        safe_popups = _navigation_safe_popups(cfg.popups_dismiss)

        def check_cancelled() -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise TaskCancelledError("Tác vụ đã bị hủy theo yêu cầu.")

        def check_captcha(dev) -> None:
            if not settings.pause_on_captcha:
                return
            indicator = detect_captcha_screen(dev)
            if indicator:
                raise CaptchaDetectedError(
                    f"Phát hiện màn hình Xác nhận Shopee ({indicator}). "
                    "Hàng đợi đã tạm dừng — vui lòng tự kéo xác nhận trực tiếp trên điện thoại rồi bấm Chạy tiếp."
                )

        def emit_log(level: str, step: str, message: str) -> None:
            if on_log is not None:
                on_log(level, step, message)
            else:
                log_fn = getattr(_LOGGER, level.lower(), _LOGGER.info)
                log_fn("[%s] %s", step, message)

        def report_progress(step: str, percent: int) -> None:
            if on_progress is not None:
                on_progress(step, percent)

        serial = ""
        pushed_remote_path: str | None = None
        step7_succeeded = False
        cleanup_performed = False
        cleanup_cancelled = False

        try:
            # Step 1 (10%): Validate local video file & push to phone
            check_cancelled()
            report_progress("push_video", 10)
            local_path = validate_local_video_path(item.video_path)
            serial = self._device_manager.select_target_serial(settings.preferred_serial)
            device = self._device_manager.open_ui_device(serial)

            if settings.clear_gallery_before_push:
                emit_log("INFO", "clear_gallery", "Đang xóa sạch thư viện ảnh/video trên điện thoại trước khi chép video mới...")
                cleared = self._device_manager.clear_gallery_media(
                    serial=serial,
                    remote_dir=cfg.remote_video_dir,
                )
                emit_log(
                    "INFO",
                    "clear_gallery",
                    f"Đã dọn sạch thư viện điện thoại ({cleared.get('deleted_count', 0)} tệp cũ).",
                )
                _cancellable_sleep(min(0.5, timings.step_delay), check_cancelled, self._sleep, cancel_event)

            emit_log("INFO", "push_video", f"Đang đẩy video '{local_path.name}' sang thiết bị {serial}...")
            pushed_remote_path = self._device_manager.push_video(
                serial=serial,
                local_path=local_path,
                remote_dir=cfg.remote_video_dir,
                after_scan_wait=timings.after_push_scan_wait,
            )
            emit_log("INFO", "push_video", f"Đã đẩy video tới: {pushed_remote_path}")
            check_cancelled()

            # Step 2 (20%): Force-stop & cleanly relaunch Shopee from Home (when enabled) & dismiss popups
            report_progress("launch_shopee", 20)
            if settings.restart_shopee_before_each:
                emit_log("INFO", "launch_shopee", f"Đang thoát hoàn toàn và mở lại ứng dụng {cfg.app_package} từ đầu...")
                try:
                    device.app_stop(cfg.app_package)
                except Exception:
                    pass
                _cancellable_sleep(min(1.0, timings.step_delay), check_cancelled, self._sleep, cancel_event)
                device.app_start(cfg.app_package, stop=True)
            else:
                emit_log("INFO", "launch_shopee", f"Đang mở ứng dụng {cfg.app_package}...")
                device.app_start(cfg.app_package, stop=False)
            _cancellable_sleep(timings.app_launch_wait, check_cancelled, self._sleep, cancel_event)
            check_captcha(device)

            # On live cold starts, SM-G960N often needs 15-30s for Home + startup promo popup.
            # Poll until a real navigation anchor appears while dismissing popups, instead of
            # timing out after 10s and hitting blind fallback coordinates.
            if timings.step_delay > 0.0:
                ready_deadline = time.monotonic() + max(20.0, timings.element_timeout * 2.5)
                while time.monotonic() < ready_deadline:
                    check_cancelled()
                    check_captcha(device)
                    if _is_stuck_in_creation_subscreen(device):
                        break
                    dismiss_popups(device, cfg.popups_dismiss, emit_log)
                    has_nav = any(
                        device.selector(**kw).exists(timeout=0.0)
                        for kw in (
                            {"description": "tab_bar_button_video_and_live"},
                            {"description": "click top right create icon"},
                            {"description": "click to post video"},
                        )
                    )
                    if has_nav:
                        break
                    _cancellable_sleep(0.8, check_cancelled, self._sleep, cancel_event)

            # Recover cleanly if Shopee resumed inside a previous Gallery/Editor/Caption/Picker screen
            if _is_stuck_in_creation_subscreen(device):
                emit_log("INFO", "launch_shopee", "Shopee đang kẹt ở màn hình tạo video cũ, đang lùi về màn hình chính...")
                for _ in range(4):
                    check_cancelled()
                    device.keyevent("4")
                    _cancellable_sleep(min(1.0, timings.step_delay), check_cancelled, self._sleep, cancel_event)
                    for discard_text in ("Hủy bỏ", "Bỏ", "Thoát", "Discard"):
                        btn = device.selector(text=discard_text)
                        if btn.exists(timeout=0.0):
                            btn.click()
                            _cancellable_sleep(min(1.0, timings.step_delay), check_cancelled, self._sleep, cancel_event)
                            break
                    if not _is_stuck_in_creation_subscreen(device):
                        break

            dismiss_popups(device, safe_popups if _is_stuck_in_creation_subscreen(device) else cfg.popups_dismiss, emit_log)

            # Step 3 (35%): Navigate to Shopee Video create screen
            check_cancelled()
            check_captcha(device)
            report_progress("navigate_video", 35)

            # If Shopee is already on Video Profile / Video Feed with a direct create button
            # (e.g. 'Đăng video' / 'click to post video' / 'click top right create icon')
            # and NOT showing the main bottom nav bar, go straight to create_video_btn.
            already_has_create = (
                find_element(
                    device=device,
                    step_cfg=cfg.steps["create_video_btn"],
                    timeout=0.0,
                    sleep_fn=self._sleep,
                    check_cancelled=check_cancelled,
                )
                is not None
                and not device.selector(description="tab_bar_button_video_and_live").exists(timeout=0.0)
            )
            if already_has_create:
                emit_log("INFO", "navigate_video", "Đã ở sẵn màn hình có nút tạo video, nhấn trực tiếp nút Đăng video.")
            else:
                # Prefer direct 6-tab Live & Video fallback if selector somehow misses on live runs
                video_tab_cfg = cfg.steps["video_tab"]
                if (
                    timings.step_delay > 0.0
                    and device.selector(resourceIdMatches=r".*sp_bottom_tab_layout.*").exists(timeout=0.0)
                    and video_tab_cfg.fallback_ratio == (0.5, 0.96)
                ):
                    video_tab_cfg = video_tab_cfg.model_copy(update={"fallback_ratio": (0.582, 0.938)})

                perform_tap_step(
                    device=device,
                    step_name="video_tab",
                    step_cfg=video_tab_cfg,
                    timings=timings,
                    popups=cfg.popups_dismiss,
                    use_fallback_ratio=use_fallback,
                    check_cancelled=check_cancelled,
                    logger=emit_log,
                    sleep_fn=self._sleep,
                )
                _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)

                subtab_elem = find_element(
                    device=device,
                    step_cfg=cfg.steps["video_subtab"],
                    timeout=min(3.0, timings.element_timeout) if timings.step_delay > 0.0 else min(2.0, timings.step_delay),
                    sleep_fn=self._sleep,
                    check_cancelled=check_cancelled,
                )
                if subtab_elem is not None:
                    subtab_elem.click()
                    emit_log("INFO", "video_subtab", "Đã chọn tab con Video.")
                    _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)

                dismiss_popups(device, safe_popups, emit_log)

            perform_tap_step(
                device=device,
                step_name="create_video_btn",
                step_cfg=cfg.steps["create_video_btn"],
                timings=timings,
                popups=safe_popups,
                use_fallback_ratio=use_fallback,
                check_cancelled=check_cancelled,
                logger=emit_log,
                sleep_fn=self._sleep,
            )
            _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)

            # On live runs, verify Camera/Gallery actually opened before proceeding so we never
            # cascade into false-positive regex matches on the Live stream screen.
            if timings.step_delay > 0.0:
                cam_deadline = time.monotonic() + min(5.0, timings.element_timeout)
                cam_ready = False
                while time.monotonic() < cam_deadline:
                    check_cancelled()
                    if _is_camera_or_gallery_open(device):
                        cam_ready = True
                        break
                    _cancellable_sleep(0.3, check_cancelled, self._sleep, cancel_event)
                if not cam_ready:
                    if device.selector(description="click 0 tab").exists(timeout=0.0):
                        device.selector(description="click 0 tab").click()
                        _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)
                    if device.selector(description="click top right create icon").exists(timeout=0.0):
                        device.selector(description="click top right create icon").click()
                        emit_log("WARNING", "create_video_btn", "Chưa vào màn Camera — đã nhấn lại nút Tạo video.")
                        _cancellable_sleep(max(1.5, timings.step_delay), check_cancelled, self._sleep, cancel_event)
                    if not _is_camera_or_gallery_open(device):
                        raise ElementNotFoundError(
                            step="create_video_btn",
                            label="Màn hình Camera / Thư viện",
                            message="Đã bấm nút Tạo video nhưng chưa mở được màn Camera/Thư viện trên Shopee.",
                        )

            # Step 4 (50%): Select pushed video from gallery & advance to caption screen
            check_cancelled()
            report_progress("select_video", 50)
            perform_tap_step(
                device=device,
                step_name="upload_gallery_btn",
                step_cfg=cfg.steps["upload_gallery_btn"],
                timings=timings,
                popups=safe_popups,
                use_fallback_ratio=use_fallback,
                check_cancelled=check_cancelled,
                logger=emit_log,
                sleep_fn=self._sleep,
            )
            _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)

            gallery_tab_elem = find_element(
                device=device,
                step_cfg=cfg.steps["gallery_video_tab"],
                timeout=min(2.0, timings.step_delay),
                sleep_fn=self._sleep,
                check_cancelled=check_cancelled,
            )
            if gallery_tab_elem is not None:
                gallery_tab_elem.click()
                emit_log("INFO", "gallery_video_tab", "Đã chọn tab Video trong thư viện.")
                _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)

            perform_tap_step(
                device=device,
                step_name="gallery_first_video",
                step_cfg=cfg.steps["gallery_first_video"],
                timings=timings,
                popups=safe_popups,
                use_fallback_ratio=use_fallback,
                check_cancelled=check_cancelled,
                logger=emit_log,
                sleep_fn=self._sleep,
            )
            _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)

            perform_tap_step(
                device=device,
                step_name="next_btn",
                step_cfg=cfg.steps["next_btn"],
                timings=timings,
                popups=safe_popups,
                use_fallback_ratio=use_fallback,
                check_cancelled=check_cancelled,
                logger=emit_log,
                sleep_fn=self._sleep,
            )
            _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)

            # Selector-only probe for caption_input (NEVER fallback_ratio!) to check if still on edit screen
            caption_probe = find_element(
                device=device,
                step_cfg=cfg.steps["caption_input"],
                timeout=min(2.0, timings.step_delay),
                sleep_fn=self._sleep,
                check_cancelled=check_cancelled,
            )
            if caption_probe is None:
                second_next = find_element(
                    device=device,
                    step_cfg=cfg.steps["next_btn"],
                    timeout=min(1.0, timings.element_timeout),
                    sleep_fn=self._sleep,
                    check_cancelled=check_cancelled,
                )
                if second_next is not None:
                    second_next.click()
                    emit_log("INFO", "next_btn", "Đang ở màn chỉnh sửa, đã nhấn Tiếp theo lần 2.")
                    _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)

            # Step 5 (65%): Input caption & hashtags
            check_cancelled()
            check_captcha(device)
            report_progress("input_caption", 65)
            full_caption = format_full_caption(item.caption, item.hashtags)
            if full_caption:
                perform_input_step(
                    device=device,
                    step_name="caption_input",
                    step_cfg=cfg.steps["caption_input"],
                    text=full_caption,
                    timings=timings,
                    popups=safe_popups,
                    use_fallback_ratio=use_fallback,
                    check_cancelled=check_cancelled,
                    logger=emit_log,
                    sleep_fn=self._sleep,
                )
                _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)
                # On real PublishVideoActivity, only send Back to dismiss the soft keyboard if Android
                # confirms mInputShown=true — otherwise Back can trigger a 'Discard video?' dialog.
                if (
                    item.product.mode != ProductSourceType.NONE
                    and timings.step_delay > 0.0
                    and device.selector(resourceIdMatches=r".*et_caption.*").exists(timeout=0.0)
                    and _is_keyboard_open(device) is True
                ):
                    device.keyevent("4")
                    _cancellable_sleep(min(0.6, timings.step_delay), check_cancelled, self._sleep, cancel_event)
            else:
                emit_log("INFO", "input_caption", "Không có mô tả/hashtag, bỏ qua bước nhập caption.")

            def confirm_product_done() -> None:
                done_elem = find_element(
                    device=device,
                    step_cfg=cfg.steps["product_confirm_done_btn"],
                    timeout=min(3.0, timings.element_timeout),
                    sleep_fn=self._sleep,
                    check_cancelled=check_cancelled,
                )
                if done_elem is not None:
                    done_elem.click()
                    emit_log("INFO", "product_confirm_done_btn", "Đã nhấn xác nhận hoàn tất gắn sản phẩm.")
                    _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)
                    return
                # Some Shopee VN flows auto-return straight to the Caption/Publish screen after tapping 'Thêm'.
                # Check unambiguous Caption/Publish markers only (never generic EditText which matches search bars!).
                back_on_caption = any(
                    device.selector(**kw).exists(timeout=0.0)
                    for kw in (
                        {"resourceIdMatches": r".*et_caption.*"},
                        {"resourceIdMatches": r".*btn_post.*"},
                        {"resourceIdMatches": r".*tv_drafts_box.*"},
                        {"text": "Bản nháp"},
                    )
                )
                if back_on_caption:
                    emit_log("INFO", "product_confirm_done_btn", "Đã tự động quay lại màn hình mô tả sau khi thêm sản phẩm.")
                    return
                perform_tap_step(
                    device=device,
                    step_name="product_confirm_done_btn",
                    step_cfg=cfg.steps["product_confirm_done_btn"],
                    timings=timings,
                    popups=safe_popups,
                    use_fallback_ratio=use_fallback,
                    check_cancelled=check_cancelled,
                    logger=emit_log,
                    sleep_fn=self._sleep,
                )
                _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)

            # Step 6 (80%): Attach product (none / shop / affiliate / liked / link)
            check_cancelled()
            report_progress("attach_product", 80)
            if item.product.mode != ProductSourceType.NONE:
                def _wait_picker_open(wait_s: float) -> bool:
                    deadline = time.monotonic() + max(0.0, wait_s)
                    while True:
                        check_cancelled()
                        if _is_product_picker_open(device):
                            return True
                        rem = deadline - time.monotonic()
                        if rem <= 0.0:
                            return False
                        _cancellable_sleep(min(0.25, rem), check_cancelled, self._sleep, cancel_event)

                picker_opened = False
                for attempt in range(1, 4):
                    if attempt == 2 and _is_still_on_caption_screen(device):
                        kb_open = _is_keyboard_open(device)
                        if kb_open is True or (kb_open is None and timings.step_delay == 0.0):
                            # Soft keyboard or hashtag autocomplete dropdown after caption input often
                            # swallows the first tap on ll_add_product_symbol. Dismiss keyboard only when shown.
                            emit_log(
                                "WARNING",
                                "add_product_btn",
                                "Màn hình Thêm sản phẩm chưa mở (bàn phím/gợi ý hashtag đang mở) — đóng bàn phím và bấm lại...",
                            )
                            device.keyevent("4")
                            _cancellable_sleep(min(0.8, timings.step_delay), check_cancelled, self._sleep, cancel_event)
                        else:
                            emit_log(
                                "WARNING",
                                "add_product_btn",
                                "Màn hình Thêm sản phẩm chưa mở — thử bấm lại nút Thêm sản phẩm...",
                            )
                    elif attempt == 3 and _is_still_on_caption_screen(device):
                        emit_log(
                            "WARNING",
                            "add_product_btn",
                            "Thử bấm lại nút Thêm sản phẩm lần 3...",
                        )

                    perform_tap_step(
                        device=device,
                        step_name="add_product_btn",
                        step_cfg=cfg.steps["add_product_btn"],
                        timings=timings,
                        popups=safe_popups,
                        use_fallback_ratio=use_fallback,
                        check_cancelled=check_cancelled,
                        logger=emit_log,
                        sleep_fn=self._sleep,
                    )
                    _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)
                    dismiss_popups(device, safe_popups, emit_log)

                    if _wait_picker_open(min(6.0, timings.element_timeout)):
                        picker_opened = True
                        break

                if not picker_opened:
                    raise ElementNotFoundError(
                        step="add_product_btn",
                        label="Màn hình Thêm sản phẩm",
                        message=(
                            "Đã bấm nút Thêm sản phẩm nhưng màn hình chọn sản phẩm không mở ra "
                            "(vẫn đang ở màn hình Mô tả). Đã dừng an toàn để tránh ghi đè tiêu đề và đăng thiếu sản phẩm."
                        ),
                    )

                if item.product.mode == ProductSourceType.SHOP:
                    perform_tap_step(
                        device=device,
                        step_name="product_tab_shop",
                        step_cfg=cfg.steps["product_tab_shop"],
                        timings=timings,
                        popups=safe_popups,
                        use_fallback_ratio=use_fallback,
                        check_cancelled=check_cancelled,
                        logger=emit_log,
                        sleep_fn=self._sleep,
                    )
                    _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)

                    if item.product.query:
                        perform_input_step(
                            device=device,
                            step_name="product_search_input",
                            step_cfg=cfg.steps["product_search_input"],
                            text=item.product.query,
                            timings=timings,
                            popups=safe_popups,
                            use_fallback_ratio=use_fallback,
                            check_cancelled=check_cancelled,
                            logger=emit_log,
                            sleep_fn=self._sleep,
                        )
                        device.keyevent("66")
                        _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)

                    perform_tap_step(
                        device=device,
                        step_name="product_item_add_btn",
                        step_cfg=cfg.steps["product_item_add_btn"],
                        timings=timings,
                        popups=safe_popups,
                        use_fallback_ratio=use_fallback,
                        check_cancelled=check_cancelled,
                        logger=emit_log,
                        item_index=item.product.item_index,
                        sleep_fn=self._sleep,
                    )
                    _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)
                    confirm_product_done()

                elif item.product.mode == ProductSourceType.AFFILIATE:
                    perform_tap_step(
                        device=device,
                        step_name="product_tab_affiliate",
                        step_cfg=cfg.steps["product_tab_affiliate"],
                        timings=timings,
                        popups=safe_popups,
                        use_fallback_ratio=use_fallback,
                        check_cancelled=check_cancelled,
                        logger=emit_log,
                        sleep_fn=self._sleep,
                    )
                    _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)

                    if item.product.query:
                        # On newer Shopee VN versions, the search bar lives on the 'Tất cả' tab
                        search_probe = find_element(
                            device=device,
                            step_cfg=cfg.steps["product_search_input"],
                            timeout=min(1.5, timings.element_timeout),
                            sleep_fn=self._sleep,
                            check_cancelled=check_cancelled,
                        )
                        if search_probe is None:
                            all_tab = device.selector(text="Tất cả")
                            if all_tab.exists(timeout=0.0):
                                all_tab.click()
                                emit_log("INFO", "product_tab_affiliate", "Chuyển sang tab 'Tất cả' để tìm kiếm sản phẩm.")
                                _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)

                        perform_input_step(
                            device=device,
                            step_name="product_search_input",
                            step_cfg=cfg.steps["product_search_input"],
                            text=item.product.query,
                            timings=timings,
                            popups=safe_popups,
                            use_fallback_ratio=use_fallback,
                            check_cancelled=check_cancelled,
                            logger=emit_log,
                            sleep_fn=self._sleep,
                        )
                        device.keyevent("66")
                        _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)

                    perform_tap_step(
                        device=device,
                        step_name="product_item_add_btn",
                        step_cfg=cfg.steps["product_item_add_btn"],
                        timings=timings,
                        popups=safe_popups,
                        use_fallback_ratio=use_fallback,
                        check_cancelled=check_cancelled,
                        logger=emit_log,
                        item_index=item.product.item_index,
                        sleep_fn=self._sleep,
                    )
                    _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)
                    confirm_product_done()

                elif item.product.mode == ProductSourceType.LIKED:
                    liked_step_cfg = cfg.steps.get(
                        "product_tab_liked",
                        StepConfig(
                            label="Tab sản phẩm Đã thích",
                            selectors=[{"text": "Đã thích"}, {"text": "Yêu thích"}, {"text": "Liked"}],
                            fallback_ratio=None,
                        ),
                    )
                    perform_tap_step(
                        device=device,
                        step_name="product_tab_liked",
                        step_cfg=liked_step_cfg,
                        timings=timings,
                        popups=safe_popups,
                        use_fallback_ratio=use_fallback,
                        check_cancelled=check_cancelled,
                        logger=emit_log,
                        sleep_fn=self._sleep,
                    )
                    _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)

                    perform_tap_step(
                        device=device,
                        step_name="product_item_add_btn",
                        step_cfg=cfg.steps["product_item_add_btn"],
                        timings=timings,
                        popups=safe_popups,
                        use_fallback_ratio=use_fallback,
                        check_cancelled=check_cancelled,
                        logger=emit_log,
                        item_index=item.product.item_index,
                        sleep_fn=self._sleep,
                    )
                    _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)
                    confirm_product_done()

                elif item.product.mode == ProductSourceType.LINK:
                    def _is_link_import_screen_open() -> bool:
                        return any(
                            device.selector(**kw).exists(timeout=0.0)
                            for kw in (
                                {"text": "Nhập liên kết sản phẩm"},
                                {"text": "Liên kết sản phẩm"},
                                {"text": "Paste Link"},
                                {"text": "Nhập danh sách"},
                                {"textContains": "Only URLs"},
                            )
                        )

                    link_tab = find_element(
                        device=device,
                        step_cfg=cfg.steps["product_tab_link"],
                        timeout=min(1.5, timings.element_timeout),
                        sleep_fn=self._sleep,
                        check_cancelled=check_cancelled,
                    )
                    link_screen_ready = False
                    if link_tab is not None:
                        link_tab.click()
                        emit_log("INFO", "product_tab_link", "Đã chọn tab gắn sản phẩm bằng Link Shopee.")
                        _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)
                        link_screen_ready = True
                    else:
                        # Modern Shopee VN: tap the top-right 🔗 Link icon on 'Thêm sản phẩm' header
                        # (bounds [962,102][1034,174] -> ratio 0.924, 0.062) to open 'Nhập liên kết sản phẩm'.
                        link_ratio = cfg.steps["product_tab_link"].fallback_ratio or (0.924, 0.062)
                        if device.selector(text="Thêm sản phẩm").exists(timeout=0.0):
                            width, height = device.window_size()
                            lx, ly = int(width * link_ratio[0]), int(height * link_ratio[1])
                            device.click(lx, ly)
                            emit_log(
                                "INFO",
                                "product_tab_link",
                                f"Đã bấm biểu tượng Link (🔗) góc trên phải ({lx}, {ly}) để mở màn Nhập liên kết sản phẩm.",
                            )
                            _cancellable_sleep(
                                max(timings.step_delay, 2.0) if timings.step_delay > 0.0 else 0.0,
                                check_cancelled,
                                self._sleep,
                                cancel_event,
                            )
                            link_screen_ready = _is_link_import_screen_open()

                    if link_screen_ready:
                        perform_input_step(
                            device=device,
                            step_name="product_search_input",
                            step_cfg=cfg.steps["product_search_input"],
                            text=item.product.product_url,
                            timings=timings,
                            popups=safe_popups,
                            use_fallback_ratio=use_fallback,
                            check_cancelled=check_cancelled,
                            logger=emit_log,
                            sleep_fn=self._sleep,
                        )
                        _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)

                        perform_tap_step(
                            device=device,
                            step_name="product_import_link_btn",
                            step_cfg=cfg.steps["product_import_link_btn"],
                            timings=timings,
                            popups=safe_popups,
                            use_fallback_ratio=use_fallback,
                            check_cancelled=check_cancelled,
                            logger=emit_log,
                            sleep_fn=self._sleep,
                        )
                        # Wait for Shopee to fetch the product card into 'Nhập danh sách'
                        if timings.step_delay > 0.0:
                            fetch_deadline = time.monotonic() + min(8.0, timings.element_timeout)
                            _cancellable_sleep(min(1.5, timings.step_delay), check_cancelled, self._sleep, cancel_event)
                            while time.monotonic() < fetch_deadline:
                                check_cancelled()
                                if not device.selector(text="Không có sản phẩm").exists(timeout=0.0):
                                    break
                                _cancellable_sleep(0.4, check_cancelled, self._sleep, cancel_event)
                        else:
                            _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)

                        # Modern Shopee VN 'Nhập liên kết sản phẩm': check 'Chọn tất cả' then click 'Thêm(1)'
                        select_all_btn = None
                        for sel_txt in ("Chọn tất cả", "Select All"):
                            cand = device.selector(text=sel_txt)
                            if cand.exists(timeout=0.0):
                                select_all_btn = cand
                                break

                        if select_all_btn is not None:
                            if device.selector(text="Không có sản phẩm").exists(timeout=0.0):
                                raise ElementNotFoundError(
                                    step="product_import_link_btn",
                                    label="Sản phẩm từ liên kết",
                                    message=(
                                        f"Shopee không tải được sản phẩm nào từ link: {item.product.product_url}. "
                                        "Kiểm tra lại link sản phẩm hoặc dùng chế độ 'Đã thích ❤️'."
                                    ),
                                )
                            select_all_btn.click()
                            emit_log("INFO", "product_item_add_btn", "Đã tích 'Chọn tất cả' sản phẩm vừa nhập từ link.")
                            _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)
                            confirm_product_done()
                        else:
                            optional_add = find_element(
                                device=device,
                                step_cfg=cfg.steps["product_item_add_btn"],
                                timeout=min(2.0, timings.element_timeout),
                                item_index=item.product.item_index,
                                sleep_fn=self._sleep,
                                check_cancelled=check_cancelled,
                            )
                            if optional_add is not None:
                                optional_add.click()
                                emit_log("INFO", "product_item_add_btn", "Đã nhấn Thêm sản phẩm sau khi nhập link.")
                                _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)

                            confirm_product_done()
                    else:
                        # Modern Shopee VN: no separate link tab; try URL in 'Tìm kiếm sản phẩm'
                        # on 'Tất cả', and auto-fallback to product query/title if Shopee doesn't index raw URLs.
                        all_tab = device.selector(text="Tất cả")
                        if all_tab.exists(timeout=0.0):
                            all_tab.click()
                            _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)

                        emit_log(
                            "INFO",
                            "product_tab_link",
                            "Không có tab liên kết riêng; dán link trực tiếp vào ô Tìm kiếm sản phẩm.",
                        )
                        perform_input_step(
                            device=device,
                            step_name="product_search_input",
                            step_cfg=cfg.steps["product_search_input"],
                            text=item.product.product_url,
                            timings=timings,
                            popups=safe_popups,
                            use_fallback_ratio=use_fallback,
                            check_cancelled=check_cancelled,
                            logger=emit_log,
                            sleep_fn=self._sleep,
                        )
                        device.keyevent("66")
                        _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)

                        fallback_query = (item.product.query or item.title or "").strip()
                        found_after_url = find_element(
                            device=device,
                            step_cfg=cfg.steps["product_item_add_btn"],
                            timeout=min(3.5, timings.element_timeout),
                            item_index=item.product.item_index,
                            sleep_fn=self._sleep,
                            check_cancelled=check_cancelled,
                        )
                        if found_after_url is not None:
                            found_after_url.click()
                            emit_log("INFO", "product_item_add_btn", "Đã thêm sản phẩm khớp theo link.")
                            _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)
                        elif fallback_query:
                            search_candidates = [fallback_query]
                            words = fallback_query.split()
                            if len(words) > 5:
                                short_q = " ".join(words[:5]).strip()
                                if short_q and short_q != fallback_query:
                                    search_candidates.append(short_q)

                            added_via_fallback = False
                            for cand in search_candidates:
                                emit_log(
                                    "WARNING",
                                    "product_tab_link",
                                    f"Shopee VN không tìm được theo URL thô; tự động tìm theo tên sản phẩm: '{cand}'.",
                                )
                                perform_input_step(
                                    device=device,
                                    step_name="product_search_input",
                                    step_cfg=cfg.steps["product_search_input"],
                                    text=cand,
                                    timings=timings,
                                    popups=safe_popups,
                                    use_fallback_ratio=use_fallback,
                                    check_cancelled=check_cancelled,
                                    logger=emit_log,
                                    sleep_fn=self._sleep,
                                )
                                device.keyevent("66")
                                _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)
                                cand_add = find_element(
                                    device=device,
                                    step_cfg=cfg.steps["product_item_add_btn"],
                                    timeout=min(4.0, timings.element_timeout),
                                    item_index=item.product.item_index,
                                    sleep_fn=self._sleep,
                                    check_cancelled=check_cancelled,
                                )
                                if cand_add is not None:
                                    cand_add.click()
                                    emit_log("INFO", "product_item_add_btn", f"Đã thêm sản phẩm theo từ khóa '{cand}'.")
                                    _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)
                                    added_via_fallback = True
                                    break

                            if not added_via_fallback:
                                perform_tap_step(
                                    device=device,
                                    step_name="product_item_add_btn",
                                    step_cfg=cfg.steps["product_item_add_btn"],
                                    timings=timings,
                                    popups=safe_popups,
                                    use_fallback_ratio=use_fallback,
                                    check_cancelled=check_cancelled,
                                    logger=emit_log,
                                    item_index=item.product.item_index,
                                    sleep_fn=self._sleep,
                                )
                                _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)
                        else:
                            perform_tap_step(
                                device=device,
                                step_name="product_item_add_btn",
                                step_cfg=cfg.steps["product_item_add_btn"],
                                timings=timings,
                                popups=safe_popups,
                                use_fallback_ratio=use_fallback,
                                check_cancelled=check_cancelled,
                                logger=emit_log,
                                item_index=item.product.item_index,
                                sleep_fn=self._sleep,
                            )
                            _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)

                        confirm_product_done()

                # Post-attach verification guard: ensure product actually attached on PublishVideoActivity
                if device.selector(text="Nhấn để thêm sản phẩm").exists(timeout=0.0):
                    raise ElementNotFoundError(
                        step="attach_product",
                        label="Xác nhận đã gắn sản phẩm",
                        message=(
                            "Sau bước gắn sản phẩm Shopee vẫn hiển thị 'Nhấn để thêm sản phẩm' "
                            "(chưa có sản phẩm nào được gắn). Đã dừng trước khi bấm Đăng."
                        ),
                    )
            else:
                emit_log("INFO", "attach_product", "Không gắn sản phẩm, bỏ qua bước giỏ hàng.")

            # Caption integrity guard before publishing/saving draft: ensure caption was not cleared/corrupted
            if full_caption:
                et_cap = device.selector(resourceIdMatches=r".*et_caption.*")
                if et_cap.exists(timeout=0.0):
                    try:
                        current_cap = (et_cap.get_text() or "").strip()
                    except Exception:
                        current_cap = ""
                    looks_placeholder = (not current_cap) or current_cap.startswith("Thêm mô tả")
                    looks_url_overwrite = (
                        (current_cap.startswith("http://") or current_cap.startswith("https://"))
                        and not full_caption.strip().startswith(("http://", "https://"))
                    )
                    if looks_placeholder or looks_url_overwrite:
                        emit_log(
                            "WARNING",
                            "input_caption",
                            "Phát hiện ô mô tả bị trống hoặc sai nội dung trước khi đăng — đang nhập lại đúng tiêu đề/hashtag.",
                        )
                        perform_input_step(
                            device=device,
                            step_name="caption_input",
                            step_cfg=cfg.steps["caption_input"],
                            text=full_caption,
                            timings=timings,
                            popups=safe_popups,
                            use_fallback_ratio=use_fallback,
                            check_cancelled=check_cancelled,
                            logger=emit_log,
                            sleep_fn=self._sleep,
                        )
                        _cancellable_sleep(timings.step_delay, check_cancelled, self._sleep, cancel_event)

            # Step 7 (95% -> 100% completed): Publish or Save Draft
            action_step = "publish" if item.publish_mode == PublishMode.PUBLISH else "draft"
            btn_key = "publish_btn" if item.publish_mode == PublishMode.PUBLISH else "draft_btn"
            report_progress(action_step, 95)

            # Final cancellation & CAPTCHA gate right before irreversible publish/draft tap
            check_cancelled()
            check_captcha(device)
            perform_tap_step(
                device=device,
                step_name=btn_key,
                step_cfg=cfg.steps[btn_key],
                timings=timings,
                popups=safe_popups,
                use_fallback_ratio=use_fallback,
                check_cancelled=check_cancelled,
                logger=emit_log,
                sleep_fn=self._sleep,
            )

            if timings.upload_finish_wait > 0:
                if cancel_event is not None and self._sleep is time.sleep:
                    cancel_event.wait(timeout=timings.upload_finish_wait)
                else:
                    self._sleep(timings.upload_finish_wait)

            # Commit completed BEFORE cleanup_delay so stop/shutdown never reverts completed item
            step7_succeeded = True
            report_progress("completed", 100)
            if on_completed is not None:
                on_completed()
            emit_log(
                "INFO",
                action_step,
                "Đã đăng video lên Shopee thành công."
                if item.publish_mode == PublishMode.PUBLISH
                else "Đã lưu nháp video trên Shopee thành công.",
            )

            # Step 8: Best-effort remote cleanup after cleanup_delay.
            # When clear_gallery_before_push=True, the next video automatically wipes the gallery before
            # pushing anyway — so run the delayed cleanup in a non-blocking background thread to save
            # 45 seconds per video without risking premature deletion of the just-uploaded file!
            if settings.cleanup_remote_video and pushed_remote_path:
                if settings.clear_gallery_before_push and self._sleep is time.sleep and timings.cleanup_delay > 0:
                    bg_serial = serial
                    bg_remote = pushed_remote_path
                    bg_delay = timings.cleanup_delay

                    def _bg_cleanup() -> None:
                        time.sleep(bg_delay)
                        try:
                            self._device_manager.cleanup_remote_video(bg_serial, bg_remote)
                        except Exception:
                            pass

                    threading.Thread(target=_bg_cleanup, daemon=True).start()
                    emit_log(
                        "INFO",
                        "cleaning_up",
                        f"Đã lên lịch dọn video tạm chạy nền sau {bg_delay}s (không chặn video tiếp theo).",
                    )
                else:
                    emit_log(
                        "INFO",
                        "cleaning_up",
                        f"Chờ {timings.cleanup_delay}s trước khi xóa video tạm trên điện thoại...",
                    )
                    try:
                        _cancellable_sleep(
                            timings.cleanup_delay,
                            check_cancelled,
                            self._sleep,
                            cancel_event,
                        )
                    except TaskCancelledError:
                        cleanup_cancelled = True
                        emit_log(
                            "INFO",
                            "cleaning_up",
                            "Đã bỏ qua chờ dọn video trên điện thoại do yêu cầu dừng; tác vụ vẫn giữ trạng thái hoàn tất.",
                        )
                    else:
                        try:
                            self._device_manager.cleanup_remote_video(serial, pushed_remote_path)
                            cleanup_performed = True
                            emit_log("INFO", "cleaning_up", f"Đã xóa video tạm: {pushed_remote_path}")
                        except Exception as cleanup_exc:
                            emit_log(
                                "WARNING",
                                "cleaning_up",
                                f"Không thể xóa video tạm trên điện thoại ({cleanup_exc}); video đã đăng thành công.",
                            )

            return BotRunResult(
                status=TaskStatus.COMPLETED,
                serial=serial,
                remote_path=pushed_remote_path,
                cleanup_performed=cleanup_performed,
                cleanup_cancelled=cleanup_cancelled,
            )

        finally:
            if not step7_succeeded and pushed_remote_path and serial and settings.cleanup_remote_video:
                try:
                    self._device_manager.cleanup_remote_video(serial, pushed_remote_path)
                    emit_log(
                        "INFO",
                        "cleanup_remote_video",
                        f"Đã dọn video tạm chưa đăng: {pushed_remote_path}",
                    )
                except Exception as cleanup_exc:
                    emit_log(
                        "WARNING",
                        "cleanup_remote_video",
                        f"Không thể dọn video tạm sau lỗi/hủy ({cleanup_exc}).",
                    )
