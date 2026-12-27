"""Unit tests for M3: selector_engine and ShopeeBot state machine."""

from __future__ import annotations

import re
import tempfile
import threading
import unittest
from pathlib import Path

from app.adb.device_manager import DeviceManager
from app.adb.interfaces import AdbBackend, DeviceDisconnectedError, UiDevice, UiElement
from app.automation import (
    BotRunResult,
    ElementNotFoundError,
    ShopeeBot,
    TaskCancelledError,
    dismiss_popups,
    find_element,
    perform_input_step,
    perform_tap_step,
    to_u2_kwargs,
)
from app.config import SelectorConfig, StepConfig, load_selector_config
from app.models import (
    AppSettings,
    ProductAttachment,
    ProductSourceType,
    PublishMode,
    QueueItem,
    TaskStatus,
    VideoSourceType,
)
from tests.fakes import FakeAdbBackend, FakeNode, FakeUiDevice, build_shopee_screens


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


class TestSelectorEngine(unittest.TestCase):
    def test_fake_protocols_and_screenshot_png(self) -> None:
        backend = FakeAdbBackend()
        dev = backend.open_ui_device("FAKEUSB001")
        elem = dev.selector(text="Live & Video")
        self.assertIsInstance(backend, AdbBackend)
        self.assertIsInstance(dev, UiDevice)
        self.assertIsInstance(elem, UiElement)
        self.assertTrue(dev.screenshot_png().startswith(b"\x89PNG"))

    def test_to_u2_kwargs_all_seven_keys_and_validation(self) -> None:
        mapped = to_u2_kwargs(
            {
                "text": "Đăng",
                "text_contains": "Mô tả",
                "text_regex": r"^Tiếp\s*\(\d+\)$",
                "content_desc": "Đăng video",
                "content_desc_contains": "close",
                "resource_id_contains": "btn.next",
                "class_name": "android.widget.EditText",
            }
        )
        self.assertEqual(mapped["text"], "Đăng")
        self.assertEqual(mapped["textContains"], "Mô tả")
        self.assertEqual(mapped["textMatches"], r"^Tiếp\s*\(\d+\)$")
        self.assertEqual(mapped["description"], "Đăng video")
        self.assertEqual(mapped["descriptionContains"], "close")
        self.assertEqual(mapped["resourceIdMatches"], f".*{re.escape('btn.next')}.*")
        self.assertEqual(mapped["className"], "android.widget.EditText")

        with self.assertRaises(ValueError):
            to_u2_kwargs({})
        with self.assertRaises(ValueError):
            to_u2_kwargs({"xpath": "//*"})

    def test_dismiss_popups_stacked_and_max_passes(self) -> None:
        cfg = _fast_selector_config()
        dev = FakeUiDevice()
        dev.inject_popup(text="Cho phép")
        dev.inject_popup(text="Đã hiểu")
        dev.inject_popup(resource_id="com.shopee.vn:id/iv_close")

        logs: list[tuple[str, str, str]] = []
        dismissed = dismiss_popups(
            dev,
            cfg.popups_dismiss,
            logger=lambda lvl, step, msg: logs.append((lvl, step, msg)),
            max_passes=3,
        )
        self.assertEqual(dismissed, 3)
        self.assertEqual(dev.active_popups, [])
        self.assertEqual(len(logs), 3)

    def test_perform_tap_step_fallback_and_item_index_disables_fallback(self) -> None:
        cfg = _fast_selector_config()
        dev = FakeUiDevice(screens={"empty": []}, initial_screen="empty")

        # fallback_ratio enabled & item_index == 0 -> taps ratio coordinates
        method = perform_tap_step(
            device=dev,
            step_name="video_tab",
            step_cfg=cfg.steps["video_tab"],
            timings=cfg.timings,
            popups=[],
            use_fallback_ratio=True,
            check_cancelled=lambda: None,
        )
        self.assertEqual(method, "fallback_ratio")
        self.assertEqual(dev.clicks, [(int(1080 * 0.5), int(2400 * 0.96))])

        # item_index > 0 MUST disable fallback_ratio even when step has fallback_ratio
        with self.assertRaises(ElementNotFoundError) as ctx_idx:
            perform_tap_step(
                device=dev,
                step_name="video_tab",
                step_cfg=cfg.steps["video_tab"],
                timings=cfg.timings,
                popups=[],
                use_fallback_ratio=True,
                check_cancelled=lambda: None,
                item_index=1,
            )
        self.assertEqual(ctx_idx.exception.step, "video_tab")

        # fallback_ratio=None raises ElementNotFoundError
        with self.assertRaises(ElementNotFoundError) as ctx_null:
            perform_tap_step(
                device=dev,
                step_name="product_confirm_done_btn",
                step_cfg=cfg.steps["product_confirm_done_btn"],
                timings=cfg.timings,
                popups=[],
                use_fallback_ratio=True,
                check_cancelled=lambda: None,
            )
        self.assertEqual(ctx_null.exception.step, "product_confirm_done_btn")

        # use_fallback_ratio=False raises ElementNotFoundError
        with self.assertRaises(ElementNotFoundError):
            perform_tap_step(
                device=dev,
                step_name="video_tab",
                step_cfg=cfg.steps["video_tab"],
                timings=cfg.timings,
                popups=[],
                use_fallback_ratio=False,
                check_cancelled=lambda: None,
            )

    def test_perform_input_step_selector_and_fallback_chains(self) -> None:
        cfg = _fast_selector_config()
        step_cfg = cfg.steps["caption_input"]

        # 1) Selector match: set_text -> send_keys -> clipboard+279
        dev_clip = FakeUiDevice(initial_screen="caption_screen")
        dev_clip.fail_set_text = RuntimeError("set_text blocked")
        dev_clip.fail_send_keys = RuntimeError("send_keys blocked")
        method = perform_input_step(
            device=dev_clip,
            step_name="caption_input",
            step_cfg=step_cfg,
            text="Áo thun đẹp #sale",
            timings=cfg.timings,
            popups=[],
            use_fallback_ratio=True,
            check_cancelled=lambda: None,
        )
        self.assertEqual(method, "selector")
        self.assertEqual(dev_clip.clipboard_history, ["Áo thun đẹp #sale"])
        self.assertEqual(dev_clip.keyevents, ["279"])
        self.assertEqual(dev_clip.inputs[-1][0], "clipboard_paste")

        # 2) Selector miss + fallback_ratio: skips set_text, uses send_keys -> clipboard+279
        dev_fb = FakeUiDevice(screens={"empty": []}, initial_screen="empty")
        method_fb = perform_input_step(
            device=dev_fb,
            step_name="caption_input",
            step_cfg=step_cfg,
            text="Mô tả fallback",
            timings=cfg.timings,
            popups=[],
            use_fallback_ratio=True,
            check_cancelled=lambda: None,
        )
        self.assertEqual(method_fb, "fallback_ratio")
        self.assertEqual(dev_fb.clicks, [(int(1080 * 0.35), int(2400 * 0.22))])
        self.assertEqual(dev_fb.inputs, [("send_keys", "Mô tả fallback", "empty")])

        # Fallback ratio + send_keys fails -> clipboard + 279
        dev_fb2 = FakeUiDevice(screens={"empty": []}, initial_screen="empty")
        dev_fb2.fail_send_keys = RuntimeError("ime unavailable")
        perform_input_step(
            device=dev_fb2,
            step_name="caption_input",
            step_cfg=step_cfg,
            text="Dán clipboard",
            timings=cfg.timings,
            popups=[],
            use_fallback_ratio=True,
            check_cancelled=lambda: None,
        )
        self.assertEqual(dev_fb2.clipboard_history, ["Dán clipboard"])
        self.assertEqual(dev_fb2.keyevents, ["279"])

        # Custom StepConfig with fallback_ratio=None raises when selector misses
        no_fb_step = StepConfig(
            label="Strict Input",
            selectors=[{"text": "Missing"}],
            fallback_ratio=None,
        )
        with self.assertRaises(ElementNotFoundError):
            perform_input_step(
                device=dev_fb,
                step_name="strict_input",
                step_cfg=no_fb_step,
                text="abc",
                timings=cfg.timings,
                popups=[],
                use_fallback_ratio=True,
                check_cancelled=lambda: None,
            )


class TestShopeeBot(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.video_file = self.tmp_dir / "san_pham_moi.mp4"
        self.video_file.write_bytes(b"fake-mp4-video-content")
        self.slept: list[float] = []

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_item(
        self,
        *,
        caption: str = "Áo khoác chống nắng siêu mát",
        hashtags: list[str] | None = None,
        product: ProductAttachment | None = None,
        publish_mode: PublishMode = PublishMode.PUBLISH,
    ) -> QueueItem:
        return QueueItem(
            id="item001",
            video_source=VideoSourceType.LOCAL_PATH,
            video_path=str(self.video_file),
            original_filename=self.video_file.name,
            caption=caption,
            hashtags=["thoitrang", "ShopeeVideo"] if hashtags is None else hashtags,
            product=product or ProductAttachment(),
            publish_mode=publish_mode,
        )

    def test_full_flow_publish_none_with_popups_and_cleanup(self) -> None:
        cfg = _fast_selector_config(cleanup_delay=1.5)
        dev = FakeUiDevice()
        dev.inject_popup(text="Cho phép", on_screen="home")
        dev.inject_popup(text="Đã hiểu", on_screen="video_feed")

        backend = FakeAdbBackend(default_serial="USB001", default_device=dev)
        dm = DeviceManager(backend, sleep_fn=self.slept.append)
        bot = ShopeeBot(dm, cfg, sleep_fn=self.slept.append)

        events: list[str] = []
        progress: list[tuple[str, int]] = []
        completed_order: list[str] = []

        def on_completed() -> None:
            completed_order.append(f"completed@slept={len(self.slept)}")

        result = bot.run_item(
            item=self._make_item(),
            settings=AppSettings(cleanup_remote_video=True, use_fallback_ratio=True),
            on_progress=lambda step, pct: progress.append((step, pct)),
            on_log=lambda lvl, step, msg: events.append(f"{lvl}:{step}"),
            on_completed=on_completed,
        )

        self.assertIsInstance(result, BotRunResult)
        self.assertEqual(result.status, TaskStatus.COMPLETED)
        self.assertTrue(result.cleanup_performed)
        self.assertFalse(result.cleanup_cancelled)
        self.assertEqual(dev.current_screen, "published")
        self.assertEqual(dev.stopped_apps, ["com.shopee.vn"])
        self.assertEqual(dev.started_apps, [("com.shopee.vn", True)])
        self.assertEqual(len(dev.pushed_files), 1)
        self.assertTrue(any(cmd.startswith("rm -f ") for cmd in dev.shell_commands))
        self.assertIn(("set_text", "Áo khoác chống nắng siêu mát\n\n#thoitrang #ShopeeVideo", "caption_input"), dev.inputs)
        self.assertEqual(progress[-1], ("completed", 100))
        self.assertEqual(len(completed_order), 1)
        # Cleanup delay slept after on_completed fired
        self.assertAlmostEqual(sum(self.slept), 1.5, places=2)

    def test_full_flow_two_next_buttons_and_draft_mode(self) -> None:
        cfg = _fast_selector_config()
        dev = FakeUiDevice(
            screens=build_shopee_screens(
                two_next_steps=True,
                include_video_subtab=False,
                include_gallery_video_tab=False,
            )
        )
        backend = FakeAdbBackend(default_serial="USB001", default_device=dev)
        dm = DeviceManager(backend, sleep_fn=self.slept.append)
        bot = ShopeeBot(dm, cfg, sleep_fn=self.slept.append)

        item = self._make_item(caption="Lưu nháp thử nghiệm", hashtags=[], publish_mode=PublishMode.DRAFT)
        result = bot.run_item(item, AppSettings(cleanup_remote_video=False))

        self.assertEqual(result.status, TaskStatus.COMPLETED)
        self.assertEqual(dev.current_screen, "draft_saved")
        tags = [entry["tag"] for entry in dev.element_clicks]
        self.assertIn("next_btn_1", tags)
        self.assertIn("next_btn_2", tags)
        self.assertIn("draft_btn", tags)
        self.assertNotIn("publish_btn", tags)
        # Ensure probe did NOT trigger coordinate fallback clicks
        self.assertEqual(dev.clicks, [])

    def test_product_mode_shop_with_query_and_item_index(self) -> None:
        cfg = _fast_selector_config()
        dev = FakeUiDevice(screens=build_shopee_screens(product_item_count=3))
        backend = FakeAdbBackend(default_serial="USB001", default_device=dev)
        dm = DeviceManager(backend, sleep_fn=self.slept.append)
        bot = ShopeeBot(dm, cfg, sleep_fn=self.slept.append)

        item = self._make_item(
            product=ProductAttachment(
                mode=ProductSourceType.SHOP,
                query="Áo thun cotton",
                item_index=1,
            )
        )
        result = bot.run_item(item, AppSettings(cleanup_remote_video=False))

        self.assertEqual(result.status, TaskStatus.COMPLETED)
        self.assertEqual(dev.current_screen, "published")
        self.assertIn(("set_text", "Áo thun cotton", "product_search_input"), dev.inputs)
        self.assertIn("66", dev.keyevents)
        clicked_tags = [c["tag"] for c in dev.element_clicks]
        self.assertIn("product_tab_shop", clicked_tags)
        self.assertIn("product_item_add_btn[1]", clicked_tags)
        self.assertIn("product_confirm_done_btn", clicked_tags)

    def test_product_mode_affiliate_without_query(self) -> None:
        cfg = _fast_selector_config()
        dev = FakeUiDevice(screens=build_shopee_screens(product_item_count=4))
        backend = FakeAdbBackend(default_serial="USB001", default_device=dev)
        dm = DeviceManager(backend, sleep_fn=self.slept.append)
        bot = ShopeeBot(dm, cfg, sleep_fn=self.slept.append)

        item = self._make_item(
            product=ProductAttachment(
                mode=ProductSourceType.AFFILIATE,
                query="",
                item_index=2,
            )
        )
        result = bot.run_item(item, AppSettings(cleanup_remote_video=False))

        self.assertEqual(result.status, TaskStatus.COMPLETED)
        clicked_tags = [c["tag"] for c in dev.element_clicks]
        self.assertIn("product_tab_affiliate", clicked_tags)
        self.assertIn("product_item_add_btn[2]", clicked_tags)
        self.assertNotIn("66", dev.keyevents)

    def test_product_mode_link_with_and_without_optional_add_btn(self) -> None:
        cfg = _fast_selector_config()
        url = "https://shopee.vn/product/12345/67890"

        for has_add_btn in (True, False):
            dev = FakeUiDevice(
                screens=build_shopee_screens(link_shows_item_add_btn=has_add_btn)
            )
            backend = FakeAdbBackend(default_serial="USB001", default_device=dev)
            dm = DeviceManager(backend, sleep_fn=self.slept.append)
            bot = ShopeeBot(dm, cfg, sleep_fn=self.slept.append)

            item = self._make_item(
                product=ProductAttachment(mode=ProductSourceType.LINK, product_url=url)
            )
            result = bot.run_item(item, AppSettings(cleanup_remote_video=False))

            self.assertEqual(result.status, TaskStatus.COMPLETED)
            self.assertIn(("set_text", url, "product_search_input"), dev.inputs)
            clicked_tags = [c["tag"] for c in dev.element_clicks]
            self.assertIn("product_tab_link", clicked_tags)
            self.assertIn("product_import_link_btn", clicked_tags)
            if has_add_btn:
                self.assertIn("product_item_add_btn_link", clicked_tags)
            else:
                self.assertNotIn("product_item_add_btn_link", clicked_tags)
            self.assertIn("product_confirm_done_btn", clicked_tags)

    def test_cancellation_before_publish_cleans_up_remote_video(self) -> None:
        cfg = _fast_selector_config()
        dev = FakeUiDevice()
        cancel_event = threading.Event()

        def hook(device: FakeUiDevice, action: str) -> None:
            if device.current_screen == "caption_screen" and action.startswith("click:"):
                # Cancel as soon as product/caption reaches publish gate
                pass

        # Cancel right when progress hits publish (95%)
        def on_progress(step: str, pct: int) -> None:
            if step == "publish":
                cancel_event.set()

        backend = FakeAdbBackend(default_serial="USB001", default_device=dev)
        dm = DeviceManager(backend, sleep_fn=self.slept.append)
        bot = ShopeeBot(dm, cfg, sleep_fn=self.slept.append)

        with self.assertRaises(TaskCancelledError):
            bot.run_item(
                self._make_item(),
                AppSettings(cleanup_remote_video=True),
                cancel_event=cancel_event,
                on_progress=on_progress,
            )

        self.assertNotEqual(dev.current_screen, "published")
        self.assertTrue(any(cmd.startswith("rm -f ") for cmd in dev.shell_commands))

    def test_cancellation_during_cleanup_delay_keeps_completed_status(self) -> None:
        cfg = _fast_selector_config(cleanup_delay=10.0)
        dev = FakeUiDevice()
        cancel_event = threading.Event()
        completed_called = False

        def on_completed() -> None:
            nonlocal completed_called
            completed_called = True
            cancel_event.set()

        backend = FakeAdbBackend(default_serial="USB001", default_device=dev)
        dm = DeviceManager(backend, sleep_fn=self.slept.append)
        bot = ShopeeBot(dm, cfg, sleep_fn=self.slept.append)

        result = bot.run_item(
            self._make_item(),
            AppSettings(cleanup_remote_video=True),
            cancel_event=cancel_event,
            on_completed=on_completed,
        )

        self.assertTrue(completed_called)
        self.assertEqual(result.status, TaskStatus.COMPLETED)
        self.assertTrue(result.cleanup_cancelled)
        self.assertFalse(result.cleanup_performed)
        self.assertFalse(any(cmd.startswith("rm -f ") for cmd in dev.shell_commands))

    def test_cleanup_failure_after_publish_does_not_fail_item(self) -> None:
        cfg = _fast_selector_config(cleanup_delay=0.0)
        dev = FakeUiDevice()
        dev.fail_on_cleanup = True
        backend = FakeAdbBackend(default_serial="USB001", default_device=dev)
        dm = DeviceManager(backend, sleep_fn=self.slept.append)
        bot = ShopeeBot(dm, cfg, sleep_fn=self.slept.append)

        logs: list[tuple[str, str, str]] = []
        result = bot.run_item(
            self._make_item(),
            AppSettings(cleanup_remote_video=True),
            on_log=lambda lvl, step, msg: logs.append((lvl, step, msg)),
        )

        self.assertEqual(result.status, TaskStatus.COMPLETED)
        self.assertFalse(result.cleanup_performed)
        self.assertTrue(any(lvl == "WARNING" and step == "cleaning_up" for lvl, step, _ in logs))

    def test_mid_run_disconnect_and_missing_element_error(self) -> None:
        cfg = _fast_selector_config()

        # 1) Disconnect mid-run
        dev_disc = FakeUiDevice()
        dev_disc.disconnect_on_screen = "caption_screen"
        backend_disc = FakeAdbBackend(default_serial="USB001", default_device=dev_disc)
        dm_disc = DeviceManager(backend_disc, sleep_fn=self.slept.append)
        bot_disc = ShopeeBot(dm_disc, cfg, sleep_fn=self.slept.append)

        with self.assertRaises(DeviceDisconnectedError):
            bot_disc.run_item(self._make_item(), AppSettings(cleanup_remote_video=True))

        # 2) Missing element with fallback_ratio=None -> ElementNotFoundError
        dev_missing = FakeUiDevice(
            screens=build_shopee_screens(missing_selectors={"product_confirm_done_btn"})
        )
        backend_missing = FakeAdbBackend(default_serial="USB001", default_device=dev_missing)
        dm_missing = DeviceManager(backend_missing, sleep_fn=self.slept.append)
        bot_missing = ShopeeBot(dm_missing, cfg, sleep_fn=self.slept.append)

        with self.assertRaises(ElementNotFoundError) as ctx:
            bot_missing.run_item(
                self._make_item(product=ProductAttachment(mode=ProductSourceType.SHOP)),
                AppSettings(cleanup_remote_video=False),
            )
        self.assertEqual(ctx.exception.step, "product_confirm_done_btn")

    def test_real_backend_ime_broadcast_error_retries_without_clear_and_never_disconnects(self) -> None:
        import uiautomator2.exceptions as u2_errors
        from app.adb.interfaces import AdbCommandError
        from app.adb.real_backend import RealUiDevice

        class _FlakyClearU2:
            def __init__(self) -> None:
                self.calls: list[tuple[str, bool]] = []

            def send_keys(self, text: str, clear: bool = False) -> None:
                self.calls.append((text, clear))
                if clear:
                    raise u2_errors.AdbBroadcastError("ADB_KEYBOARD_CLEAR_TEXT NullPointerException")

        u2_ok = _FlakyClearU2()
        dev_ok = RealUiDevice("SER1", u2_ok)
        dev_ok.send_keys("Xin chào", clear=True)
        self.assertEqual(u2_ok.calls, [("Xin chào", True), ("Xin chào", False)])

        class _AlwaysBrokenImeU2:
            def send_keys(self, text: str, clear: bool = False) -> None:
                raise u2_errors.AdbBroadcastError("ADB_KEYBOARD_INPUT failed")

        dev_broken = RealUiDevice("SER2", _AlwaysBrokenImeU2())
        with self.assertRaises(AdbCommandError):
            dev_broken.send_keys("Xin chào", clear=True)

    def test_gallery_iv_close_is_not_clicked_and_profile_post_btn_and_link_title_fallback(self) -> None:
        cfg = _fast_selector_config()
        screens = build_shopee_screens()
        # Start on Video Profile screen (has 'Video' tab + 'Đăng video' / 'click to post video', NO bottom nav)
        screens["home"] = [
            FakeNode(text="Video", tag="profile_video_tab"),
            FakeNode(content_desc="click to post video", next_screen="create_menu", tag="profile_post_btn"),
        ]
        # Gallery has iv_close back arrow; clicking it would abort back to 'aborted'
        screens["gallery"].insert(
            0,
            FakeNode(resource_id="com.shopee.vn:id/iv_close", next_screen="aborted", tag="gallery_back"),
        )
        # Modern Shopee VN product picker: no link tab; searching raw URL yields no 'Thêm', searching title succeeds
        search_inputs: list[str] = []

        def _on_search_click(_dev, _node):
            return

        class _SearchTrackingDevice(FakeUiDevice):
            def send_keys(self, text: str, clear: bool = False) -> None:
                super().send_keys(text, clear=clear)
                search_inputs.append(text)
                if self.current_screen == "product_picker" and "Ly Giữ Nhiệt" in text:
                    self.current_screen = "product_search_results"

        screens["product_picker"] = [
            FakeNode(text="Tất cả", tag="all_tab"),
            FakeNode(
                class_name="android.widget.EditText",
                text="Tìm kiếm sản phẩm",
                fail_set_text=RuntimeError("use send_keys"),
                on_click=_on_search_click,
                tag="picker_search",
            ),
        ]
        screens["product_search_results"] = [
            FakeNode(text="Thêm", tag="add_found_item"),
            FakeNode(text="Xong", next_screen="caption_screen", tag="confirm_done"),
        ]

        dev = _SearchTrackingDevice(screens=screens)
        backend = FakeAdbBackend(default_serial="USB001", default_device=dev)
        dm = DeviceManager(backend, sleep_fn=self.slept.append)
        bot = ShopeeBot(dm, cfg, sleep_fn=self.slept.append)

        item = self._make_item(
            product=ProductAttachment(
                mode=ProductSourceType.LINK,
                product_url="https://shopee.vn/product/1659029314/45805412087",
            ),
            publish_mode=PublishMode.DRAFT,
        )
        item = item.model_copy(update={"title": "Ly Giữ Nhiệt KYNOR 450ml"})

        res = bot.run_item(item, AppSettings(cleanup_remote_video=False))
        self.assertEqual(res.status, TaskStatus.COMPLETED)
        tags = [c.get("tag") for c in dev.element_clicks]
        self.assertNotIn("gallery_back", tags)
        self.assertIn("profile_post_btn", tags)
        self.assertIn("https://shopee.vn/product/1659029314/45805412087", search_inputs)
        self.assertIn("Ly Giữ Nhiệt KYNOR 450ml", search_inputs)

    def test_clear_gallery_before_push_removes_old_media_and_purges_mediastore(self) -> None:
        cfg = _fast_selector_config()

        class _GalleryShellDevice(FakeUiDevice):
            def shell(self, command: str) -> str:
                super().shell(command)
                if "content query --uri content://media/external/video/media" in command:
                    return "Row: 0 _data=/storage/emulated/0/DCIM/Camera/old_clip.mp4\n"
                if "find /sdcard/DCIM/Camera" in command:
                    return "/sdcard/DCIM/Camera/stray_photo.jpg\n"
                return ""

        dev = _GalleryShellDevice(screens=build_shopee_screens())
        backend = FakeAdbBackend(default_serial="USB001", default_device=dev)
        dm = DeviceManager(backend, sleep_fn=self.slept.append)
        bot = ShopeeBot(dm, cfg, sleep_fn=self.slept.append)

        res = bot.run_item(
            self._make_item(publish_mode=PublishMode.DRAFT),
            AppSettings(clear_gallery_before_push=True, cleanup_remote_video=False),
        )
        self.assertEqual(res.status, TaskStatus.COMPLETED)
        joined = "\n".join(dev.shell_commands)
        self.assertIn("rm -f /storage/emulated/0/DCIM/Camera/old_clip.mp4", joined)
        self.assertIn("rm -f /sdcard/DCIM/Camera/stray_photo.jpg", joined)
        self.assertIn("content delete --uri content://media/external/video/media", joined)
        self.assertIn("content delete --uri content://media/external/images/media", joined)
        # Ensure gallery purge ran BEFORE pushing the new video
        purge_idx = next(
            i for i, cmd in enumerate(dev.shell_commands) if "content delete --uri content://media/external/video/media" in cmd
        )
        mkdir_idx = next(i for i, cmd in enumerate(dev.shell_commands) if cmd.startswith("mkdir -p "))
        self.assertLess(purge_idx, mkdir_idx)

    def test_add_product_retries_after_keyboard_dismiss_and_never_overwrites_caption(self) -> None:
        cfg = _fast_selector_config()
        screens = build_shopee_screens()
        tap_count = {"n": 0}

        def _on_add_click(d: FakeUiDevice, _node: FakeNode) -> None:
            tap_count["n"] += 1
            # Tap #1 is swallowed by keyboard / hashtag dropdown; tap #2 opens product_picker
            if tap_count["n"] >= 2:
                d.current_screen = "product_picker"

        screens["caption_screen"] = [
            FakeNode(
                resource_id="com.shopee.vn.dfpluginshopee16:id/et_caption",
                class_name="android.widget.EditText",
                text="Thêm mô tả cho Video của bạn",
                tag="real_et_caption",
            ),
            FakeNode(
                resource_id="com.shopee.vn.dfpluginshopee16:id/tv_add_product_title",
                text="Thêm",
                tag="static_them_label",
            ),
            FakeNode(
                resource_id="com.shopee.vn.dfpluginshopee16:id/ll_add_product_symbol",
                text="Nhấn để thêm sản phẩm",
                on_click=_on_add_click,
                tag="real_add_product",
            ),
            FakeNode(
                resource_id="com.shopee.vn.dfpluginshopee16:id/tv_drafts_box",
                text="Bản nháp",
                next_screen="draft_saved",
                tag="real_draft_btn",
            ),
            FakeNode(
                resource_id="com.shopee.vn.dfpluginshopee16:id/btn_post",
                text="Đăng",
                next_screen="published",
                tag="real_publish_btn",
            ),
        ]
        # Once product is attached and returns to caption screen, 'Nhấn để thêm sản phẩm' disappears
        screens["caption_after_attach"] = [
            FakeNode(
                resource_id="com.shopee.vn.dfpluginshopee16:id/et_caption",
                class_name="android.widget.EditText",
                text="Đèn LED hạt gạo đẹp #shopeevideo",
                tag="real_et_caption_after",
            ),
            FakeNode(
                resource_id="com.shopee.vn.dfpluginshopee16:id/tv_drafts_box",
                text="Bản nháp",
                next_screen="draft_saved",
                tag="real_draft_btn",
            ),
            FakeNode(
                resource_id="com.shopee.vn.dfpluginshopee16:id/btn_post",
                text="Đăng",
                next_screen="published",
                tag="real_publish_btn",
            ),
        ]
        screens["product_link_result"] = [
            FakeNode(text="Thêm", tag="product_item_add_btn_link"),
            FakeNode(text="Xong", next_screen="caption_after_attach", tag="product_confirm_done_btn"),
        ]

        dev = FakeUiDevice(screens=screens)
        backend = FakeAdbBackend(default_serial="USB001", default_device=dev)
        dm = DeviceManager(backend, sleep_fn=self.slept.append)
        bot = ShopeeBot(dm, cfg, sleep_fn=self.slept.append)

        item = self._make_item(
            caption="Đèn LED hạt gạo đẹp",
            hashtags=["#shopeevideo"],
            product=ProductAttachment(
                mode=ProductSourceType.LINK,
                product_url="https://shopee.vn/product/463699876/23233499945",
            ),
            publish_mode=PublishMode.DRAFT,
        )
        res = bot.run_item(item, AppSettings(cleanup_remote_video=False))
        self.assertEqual(res.status, TaskStatus.COMPLETED)
        self.assertEqual(tap_count["n"], 2)
        self.assertIn("4", dev.keyevents)  # Dismissed keyboard before retry #2
        # Caption input MUST NOT have received the product URL
        caption_inputs = [txt for _, txt, scr in dev.inputs if scr == "caption_screen"]
        self.assertTrue(all(not txt.startswith("https://") for txt in caption_inputs))

        # Case 2: If product picker NEVER opens, abort with ElementNotFoundError (never overwrite caption or publish!)
        screens_stuck = build_shopee_screens()
        screens_stuck["caption_screen"] = [
            FakeNode(
                resource_id="com.shopee.vn.dfpluginshopee16:id/et_caption",
                class_name="android.widget.EditText",
                text="Thêm mô tả cho Video của bạn",
                tag="stuck_et_caption",
            ),
            FakeNode(
                resource_id="com.shopee.vn.dfpluginshopee16:id/tv_add_product_title",
                text="Thêm",
                tag="static_them_label",
            ),
            FakeNode(
                resource_id="com.shopee.vn.dfpluginshopee16:id/ll_add_product_symbol",
                text="Nhấn để thêm sản phẩm",
                tag="stuck_add_product",
            ),
            FakeNode(
                resource_id="com.shopee.vn.dfpluginshopee16:id/btn_post",
                text="Đăng",
                next_screen="published",
                tag="stuck_publish_btn",
            ),
        ]
        dev_stuck = FakeUiDevice(screens=screens_stuck)
        backend_stuck = FakeAdbBackend(default_serial="USB001", default_device=dev_stuck)
        bot_stuck = ShopeeBot(DeviceManager(backend_stuck, sleep_fn=self.slept.append), cfg, sleep_fn=self.slept.append)
        with self.assertRaises(ElementNotFoundError) as ctx:
            bot_stuck.run_item(item, AppSettings(cleanup_remote_video=False))
        self.assertEqual(ctx.exception.step, "add_product_btn")
        self.assertNotIn("stuck_publish_btn", [c.get("tag") for c in dev_stuck.element_clicks])
        stuck_caption_inputs = [txt for _, txt, scr in dev_stuck.inputs if scr == "caption_screen"]
        self.assertTrue(all(not txt.startswith("https://") for txt in stuck_caption_inputs))

    def test_modern_shopee_vn_link_icon_import_select_all_and_them_count(self) -> None:
        cfg = _fast_selector_config()
        screens = build_shopee_screens()
        screens["product_picker"] = [
            FakeNode(text="Thêm sản phẩm", tag="picker_header"),
            FakeNode(text="Shop của tôi", tag="tab_shop"),
            FakeNode(text="Đã thích", tag="tab_liked"),
            FakeNode(text="Tất cả", tag="tab_all"),
            FakeNode(text="Tiếp thị liên kết", tag="tab_aff_should_not_match_link"),
        ]
        screens["link_import"] = [
            FakeNode(text="Nhập liên kết sản phẩm", tag="link_header"),
            FakeNode(
                class_name="android.widget.EditText",
                text="Only URLs for Shopee products are supported.",
                tag="link_multiline_input",
            ),
            FakeNode(text="Nhập", next_screen="link_imported", tag="link_import_btn"),
        ]
        screens["link_imported"] = [
            FakeNode(text="Nhập danh sách", tag="imported_list_title"),
            FakeNode(text="Chọn tất cả", next_screen="link_selected", tag="select_all_btn"),
            FakeNode(text="Thêm", tag="disabled_them"),
        ]
        screens["link_selected"] = [
            FakeNode(text="Chọn tất cả", tag="select_all_btn"),
            FakeNode(text="Thêm(1)", next_screen="caption_screen", tag="confirm_them_1"),
        ]

        dev = FakeUiDevice(screens=screens)

        def _on_coord_click(d: FakeUiDevice, x: int, y: int) -> None:
            if d.current_screen == "product_picker" and x > 900 and y < 250:
                d.current_screen = "link_import"

        dev.on_coordinate_click = _on_coord_click
        backend = FakeAdbBackend(default_serial="USB001", default_device=dev)
        bot = ShopeeBot(DeviceManager(backend, sleep_fn=self.slept.append), cfg, sleep_fn=self.slept.append)

        item = self._make_item(
            product=ProductAttachment(
                mode=ProductSourceType.LINK,
                product_url="https://shopee.vn/product/463699876/23233499945",
            ),
            publish_mode=PublishMode.DRAFT,
        )
        res = bot.run_item(item, AppSettings(cleanup_remote_video=False))
        self.assertEqual(res.status, TaskStatus.COMPLETED)
        tags = [c.get("tag") for c in dev.element_clicks]
        self.assertNotIn("tab_aff_should_not_match_link", tags)
        self.assertIn("link_import_btn", tags)
        self.assertIn("select_all_btn", tags)
        self.assertIn("confirm_them_1", tags)

    def test_keyboard_closed_does_not_send_back_key_on_caption_screen(self) -> None:
        from app.automation.shopee_bot import _is_keyboard_open

        class _KbDevice(FakeUiDevice):
            def __init__(self, kb_output: str, **kwargs) -> None:
                super().__init__(**kwargs)
                self._kb_output = kb_output

            def shell(self, command: str) -> str:
                super().shell(command)
                if "mInputShown" in command:
                    return self._kb_output
                return ""

        self.assertFalse(_is_keyboard_open(_KbDevice("  mInputShown=false\n")))
        self.assertTrue(_is_keyboard_open(_KbDevice("  mInputShown=true\n")))
        self.assertIsNone(_is_keyboard_open(_KbDevice("")))

        # With live timings (step_delay > 0) and mInputShown=false, retrying add_product_btn must NOT press Back (4)
        cfg = _fast_selector_config()
        cfg = cfg.model_copy(
            update={"timings": cfg.timings.model_copy(update={"step_delay": 0.01, "element_timeout": 0.05})}
        )
        screens = build_shopee_screens()
        screens["home"] = [
            FakeNode(content_desc="tab_bar_button_video_and_live", next_screen="live_and_video", tag="video_tab")
        ]
        screens["caption_screen"] = [
            FakeNode(
                resource_id="com.shopee.vn.dfpluginshopee16:id/et_caption",
                class_name="android.widget.EditText",
                text="Thêm mô tả cho Video của bạn",
                tag="real_et_caption",
            ),
            FakeNode(
                resource_id="com.shopee.vn.dfpluginshopee16:id/ll_add_product_symbol",
                text="Nhấn để thêm sản phẩm",
                tag="stuck_add_product",
            ),
        ]
        dev = _KbDevice("  mInputShown=false\n", screens=screens)
        bot = ShopeeBot(
            DeviceManager(FakeAdbBackend(default_serial="USB001", default_device=dev), sleep_fn=self.slept.append),
            cfg,
            sleep_fn=self.slept.append,
        )
        item = self._make_item(
            product=ProductAttachment(mode=ProductSourceType.LINK, product_url="https://shopee.vn/product/1/2"),
            publish_mode=PublishMode.DRAFT,
        )
        with self.assertRaises(ElementNotFoundError) as ctx:
            bot.run_item(item, AppSettings(cleanup_remote_video=False))
        self.assertEqual(ctx.exception.step, "add_product_btn")
        self.assertNotIn("4", dev.keyevents)

    def test_create_video_guard_retries_video_subtab_instead_of_false_positive_cascade(self) -> None:
        cfg = _fast_selector_config()
        cfg = cfg.model_copy(
            update={"timings": cfg.timings.model_copy(update={"step_delay": 0.01, "element_timeout": 0.05})}
        )
        screens = build_shopee_screens()
        screens["home"] = [
            FakeNode(content_desc="tab_bar_button_video_and_live", next_screen="live_stream", tag="video_tab")
        ]
        # Stuck on Live stream screen: create icon exists but does NOT open Camera -> must raise at create_video_btn
        screens["live_stream"] = [
            FakeNode(content_desc="click 0 tab", tag="live_video_subtab"),
            FakeNode(content_desc="click top right create icon", tag="live_create_icon"),
            FakeNode(class_name="android.widget.EditText", text="Cầu deal thời trang", tag="live_fake_edittext"),
        ]
        dev = FakeUiDevice(screens=screens)
        bot = ShopeeBot(
            DeviceManager(FakeAdbBackend(default_serial="USB001", default_device=dev), sleep_fn=self.slept.append),
            cfg,
            sleep_fn=self.slept.append,
        )
        with self.assertRaises(ElementNotFoundError) as ctx:
            bot.run_item(self._make_item(), AppSettings(cleanup_remote_video=False))
        self.assertEqual(ctx.exception.step, "create_video_btn")
        # Must NEVER type caption onto the Live stream EditText!
        self.assertEqual(dev.inputs, [])


if __name__ == "__main__":
    unittest.main()
