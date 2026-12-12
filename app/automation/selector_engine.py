"""Selector translation, popup dismissal, element polling, and fallback_ratio actions."""

from __future__ import annotations

import logging
import re
import time
from typing import Any, Callable

from app.adb.interfaces import DeviceDisconnectedError, UiDevice, UiElement
from app.config import StepConfig, TimingsConfig

_MODULE_LOGGER = logging.getLogger(__name__)


class ElementNotFoundError(Exception):
    """Raised when a required UI element cannot be located and no fallback is allowed."""

    def __init__(self, step: str, label: str, message: str = "") -> None:
        self.step = step
        self.label = label
        detail = message.strip() or (
            f"Không tìm thấy phần tử giao diện ở bước '{step}' ({label})."
        )
        self.message = detail
        super().__init__(detail)


class TaskCancelledError(Exception):
    """Raised when the current automation task is cancelled by user/system request."""

    def __init__(self, message: str = "Tác vụ đã bị hủy theo yêu cầu.") -> None:
        super().__init__(message)


class CaptchaDetectedError(Exception):
    """Raised when Shopee displays a human verification / slider CAPTCHA challenge."""

    def __init__(
        self,
        message: str = (
            "Phát hiện màn hình Xác nhận (CAPTCHA) trên Shopee. "
            "Hàng đợi đã tạm dừng — vui lòng tự kéo xác nhận trực tiếp trên điện thoại rồi bấm Chạy tiếp."
        ),
    ) -> None:
        super().__init__(message)


_CAPTCHA_INDICATORS: tuple[dict[str, str], ...] = (
    {"textContains": "Kéo qua để hoàn thiện bức hình"},
    {"textContains": "hoàn thiện bức hình"},
    {"textContains": "Slide to complete the puzzle"},
    {"textContains": "Verify to continue"},
)


def detect_captcha_screen(device: UiDevice) -> str | None:
    """Non-blockingly inspect whether Shopee is currently showing a CAPTCHA/slider challenge.

    Never interacts with or attempts to solve the challenge; only reports its presence.
    """
    for kwargs in _CAPTCHA_INDICATORS:
        try:
            if device.selector(**kwargs).exists(timeout=0.0):
                return str(next(iter(kwargs.values())))
        except DeviceDisconnectedError:
            raise
        except Exception:
            continue

    # Secondary check: Shopee verification header 'Xác nhận' paired with a slider prompt
    try:
        if device.selector(text="Xác nhận").exists(timeout=0.0) and (
            device.selector(textContains="Kéo").exists(timeout=0.0)
            or device.selector(textContains="mảnh ghép").exists(timeout=0.0)
        ):
            return "Xác nhận (kéo mảnh ghép)"
    except DeviceDisconnectedError:
        raise
    except Exception:
        pass

    return None


def _log(logger: Any, level: str, step: str, message: str) -> None:
    if logger is None:
        log_fn = getattr(_MODULE_LOGGER, level.lower(), _MODULE_LOGGER.info)
        log_fn("[%s] %s", step, message)
        return
    if callable(logger):
        logger(level, step, message)
        return
    method = getattr(logger, level.lower(), None)
    if callable(method):
        method(f"[{step}] {message}")


def to_u2_kwargs(selector_spec: dict[str, str]) -> dict[str, Any]:
    """Translate a shopee_selectors.json selector dictionary into uiautomator2 kwargs."""
    if not isinstance(selector_spec, dict) or not selector_spec:
        raise ValueError("selector_spec must be a non-empty dictionary")

    kwargs: dict[str, Any] = {}
    for key, value in selector_spec.items():
        if not isinstance(value, str) or not value:
            raise ValueError(f"Selector value for {key!r} must be a non-empty string")
        if key == "text":
            kwargs["text"] = value
        elif key == "text_contains":
            kwargs["textContains"] = value
        elif key == "text_regex":
            kwargs["textMatches"] = value
        elif key == "content_desc":
            kwargs["description"] = value
        elif key == "content_desc_contains":
            kwargs["descriptionContains"] = value
        elif key == "resource_id_contains":
            kwargs["resourceIdMatches"] = f".*{re.escape(value)}.*"
        elif key == "class_name":
            kwargs["className"] = value
        else:
            raise ValueError(f"Unsupported selector key: {key!r}")

    return kwargs


def _select_handle(device: UiDevice, kwargs: dict[str, Any], item_index: int) -> UiElement:
    if item_index > 0:
        return device.selector_at(item_index, **kwargs)
    return device.selector(**kwargs)


def dismiss_popups(
    device: UiDevice,
    popups: list[dict[str, str]],
    logger: Any = None,
    max_passes: int = 3,
) -> int:
    """Scan popups_dismiss non-blockingly and tap any matching overlay up to max_passes."""
    if not popups or max_passes <= 0:
        return 0

    dismissed_total = 0
    for _pass_idx in range(max_passes):
        dismissed_this_pass = 0
        for spec in popups:
            kwargs = to_u2_kwargs(spec)
            elem = device.selector(**kwargs)
            if elem.exists(timeout=0.0):
                try:
                    elem.click()
                except DeviceDisconnectedError:
                    raise
                except Exception as exc:
                    _log(
                        logger,
                        "WARNING",
                        "dismiss_popups",
                        f"Không thể chạm popup {spec}: {exc}",
                    )
                    continue
                dismissed_this_pass += 1
                dismissed_total += 1
                _log(logger, "INFO", "dismiss_popups", f"Đã đóng popup: {spec}")
        if dismissed_this_pass == 0:
            break

    return dismissed_total


def find_element(
    device: UiDevice,
    step_cfg: StepConfig,
    timeout: float,
    item_index: int = 0,
    poll_interval: float = 0.1,
    sleep_fn: Callable[[float], None] = time.sleep,
    check_cancelled: Callable[[], None] | None = None,
) -> UiElement | None:
    """Poll step_cfg.selectors in priority order until timeout expires."""
    translated = [to_u2_kwargs(spec) for spec in step_cfg.selectors]
    deadline = time.monotonic() + max(0.0, timeout)
    interval = max(0.01, poll_interval)

    while True:
        if check_cancelled is not None:
            check_cancelled()

        for kwargs in translated:
            if check_cancelled is not None:
                check_cancelled()
            elem = _select_handle(device, kwargs, item_index)
            if elem.exists(timeout=0.0):
                return elem

        remaining = deadline - time.monotonic()
        if remaining <= 0.0:
            return None

        sleep_fn(min(interval, remaining))


def perform_tap_step(
    device: UiDevice,
    step_name: str,
    step_cfg: StepConfig,
    timings: TimingsConfig,
    popups: list[dict[str, str]],
    use_fallback_ratio: bool,
    check_cancelled: Callable[[], None],
    logger: Any = None,
    item_index: int = 0,
    timeout_override: float | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> str:
    """Locate and tap a step element, falling back to fallback_ratio when permitted."""
    check_cancelled()
    dismiss_popups(device, popups, logger)
    check_cancelled()

    timeout = timings.element_timeout if timeout_override is None else timeout_override
    elem = find_element(
        device=device,
        step_cfg=step_cfg,
        timeout=timeout,
        item_index=item_index,
        sleep_fn=sleep_fn,
        check_cancelled=check_cancelled,
    )

    if elem is not None:
        check_cancelled()
        elem.click()
        _log(logger, "INFO", step_name, f"Đã chạm phần tử '{step_cfg.label}' bằng selector.")
        return "selector"

    if item_index == 0 and use_fallback_ratio and step_cfg.fallback_ratio is not None:
        check_cancelled()
        width, height = device.window_size()
        rx, ry = step_cfg.fallback_ratio
        x = int(width * rx)
        y = int(height * ry)
        device.click(x, y)
        _log(
            logger,
            "WARNING",
            step_name,
            f"Không khớp selector '{step_cfg.label}', dùng fallback_ratio ({rx}, {ry}) -> ({x}, {y}).",
        )
        return "fallback_ratio"

    raise ElementNotFoundError(
        step=step_name,
        label=step_cfg.label,
        message=(
            f"Không tìm thấy phần tử '{step_cfg.label}' ở bước '{step_name}'"
            + (f" (item_index={item_index})" if item_index > 0 else "")
            + "."
        ),
    )


def perform_input_step(
    device: UiDevice,
    step_name: str,
    step_cfg: StepConfig,
    text: str,
    timings: TimingsConfig,
    popups: list[dict[str, str]],
    use_fallback_ratio: bool,
    check_cancelled: Callable[[], None],
    logger: Any = None,
    timeout_override: float | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> str:
    """Locate an input element (or fallback tap) and enter UTF-8 text reliably."""
    check_cancelled()
    dismiss_popups(device, popups, logger)
    check_cancelled()

    timeout = timings.element_timeout if timeout_override is None else timeout_override
    elem = find_element(
        device=device,
        step_cfg=step_cfg,
        timeout=timeout,
        item_index=0,
        sleep_fn=sleep_fn,
        check_cancelled=check_cancelled,
    )

    if elem is not None:
        check_cancelled()
        try:
            elem.set_text(text)
            _log(logger, "INFO", step_name, f"Đã nhập văn bản vào '{step_cfg.label}' bằng set_text.")
            return "selector"
        except DeviceDisconnectedError:
            raise
        except Exception as exc_set_text:
            _log(
                logger,
                "WARNING",
                step_name,
                f"set_text thất bại ở '{step_cfg.label}' ({exc_set_text}), chuyển sang send_keys.",
            )

        check_cancelled()
        try:
            elem.click()
            device.send_keys(text, clear=True)
            _log(logger, "INFO", step_name, f"Đã nhập văn bản vào '{step_cfg.label}' bằng send_keys.")
            return "selector"
        except DeviceDisconnectedError:
            raise
        except Exception as exc_send_keys:
            _log(
                logger,
                "WARNING",
                step_name,
                f"send_keys thất bại ở '{step_cfg.label}' ({exc_send_keys}), chuyển sang dán clipboard.",
            )

        check_cancelled()
        elem.click()
        device.set_clipboard(text)
        device.keyevent("279")
        _log(logger, "INFO", step_name, f"Đã dán văn bản vào '{step_cfg.label}' qua clipboard.")
        return "selector"

    if use_fallback_ratio and step_cfg.fallback_ratio is not None:
        check_cancelled()
        width, height = device.window_size()
        rx, ry = step_cfg.fallback_ratio
        x = int(width * rx)
        y = int(height * ry)
        device.click(x, y)
        _log(
            logger,
            "WARNING",
            step_name,
            f"Không khớp selector ô nhập '{step_cfg.label}', chạm fallback_ratio ({rx}, {ry}) -> ({x}, {y}).",
        )

        check_cancelled()
        try:
            device.send_keys(text, clear=True)
            _log(logger, "INFO", step_name, f"Đã nhập văn bản sau fallback_ratio bằng send_keys.")
            return "fallback_ratio"
        except DeviceDisconnectedError:
            raise
        except Exception as exc_send_keys:
            _log(
                logger,
                "WARNING",
                step_name,
                f"send_keys sau fallback_ratio thất bại ({exc_send_keys}), chuyển sang dán clipboard.",
            )

        check_cancelled()
        device.set_clipboard(text)
        device.keyevent("279")
        _log(logger, "INFO", step_name, "Đã dán văn bản sau fallback_ratio qua clipboard.")
        return "fallback_ratio"

    raise ElementNotFoundError(
        step=step_name,
        label=step_cfg.label,
        message=f"Không tìm thấy ô nhập '{step_cfg.label}' ở bước '{step_name}'.",
    )
