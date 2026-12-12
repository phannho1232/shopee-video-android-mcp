"""Deterministic fake ADB backend, UiDevice, and UiElement for M3 and M4 tests."""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from PIL import Image

from app.adb.interfaces import (
    AdbCommandError,
    AdbDeviceEntry,
    DeviceDisconnectedError,
)


def _make_valid_png_bytes() -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (8, 8), color=(238, 77, 45))
    img.save(buf, format="PNG")
    return buf.getvalue()


_DEFAULT_PNG_BYTES = _make_valid_png_bytes()


@dataclass
class FakeNode:
    """Simulated Android UI view node on a scripted screen."""

    text: str = ""
    content_desc: str = ""
    resource_id: str = ""
    class_name: str = "android.view.View"
    next_screen: str | None = None
    remove_on_click: bool = False
    fail_set_text: Exception | None = None
    on_click: Callable[[FakeUiDevice, FakeNode], None] | None = None
    tag: str = ""

    def matches(self, kwargs: dict[str, Any]) -> bool:
        for key, value in kwargs.items():
            if key == "text":
                if self.text != value:
                    return False
            elif key == "textContains":
                if value not in self.text:
                    return False
            elif key == "textMatches":
                if re.search(value, self.text) is None:
                    return False
            elif key == "description":
                if self.content_desc != value:
                    return False
            elif key == "descriptionContains":
                if value not in self.content_desc:
                    return False
            elif key == "resourceIdMatches":
                if re.search(value, self.resource_id) is None:
                    return False
            elif key == "className":
                if self.class_name != value:
                    return False
            else:
                return False
        return True


def build_shopee_screens(
    *,
    two_next_steps: bool = False,
    include_video_subtab: bool = True,
    include_gallery_video_tab: bool = True,
    link_shows_item_add_btn: bool = True,
    product_item_count: int = 3,
    missing_selectors: set[str] | None = None,
) -> dict[str, list[FakeNode]]:
    """Build deterministic Shopee screens aligned with config/shopee_selectors.json."""
    omit = missing_selectors or set()

    def keep(step_key: str, nodes: list[FakeNode]) -> list[FakeNode]:
        return [] if step_key in omit else nodes

    live_nodes: list[FakeNode] = []
    if include_video_subtab:
        live_nodes += keep(
            "video_subtab",
            [FakeNode(text="Video", next_screen="video_feed", tag="video_subtab")],
        )
    live_nodes += keep(
        "create_video_btn",
        [FakeNode(content_desc="Đăng video", next_screen="create_menu", tag="create_video_btn")],
    )

    gallery_nodes: list[FakeNode] = []
    if include_gallery_video_tab:
        gallery_nodes += keep(
            "gallery_video_tab",
            [FakeNode(text="Video", next_screen="gallery_videos", tag="gallery_video_tab")],
        )
    gallery_nodes += keep(
        "gallery_first_video",
        [FakeNode(text="00:15", next_screen="edit_video", tag="gallery_first_video")],
    )

    edit_next_target = "trim_or_caption" if two_next_steps else "caption_screen"

    item_add_nodes = keep(
        "product_item_add_btn",
        [
            FakeNode(text="Thêm", tag=f"product_item_add_btn[{i}]")
            for i in range(max(1, product_item_count))
        ],
    )

    link_result_nodes: list[FakeNode] = []
    if link_shows_item_add_btn:
        link_result_nodes += keep(
            "product_item_add_btn",
            [FakeNode(text="Thêm", tag="product_item_add_btn_link")],
        )
    link_result_nodes += keep(
        "product_confirm_done_btn",
        [FakeNode(text="Xong", next_screen="caption_screen", tag="product_confirm_done_btn")],
    )

    screens: dict[str, list[FakeNode]] = {
        "home": keep(
            "video_tab",
            [FakeNode(text="Live & Video", next_screen="live_and_video", tag="video_tab")],
        ),
        "live_and_video": live_nodes,
        "video_feed": keep(
            "create_video_btn",
            [FakeNode(content_desc="Đăng video", next_screen="create_menu", tag="create_video_btn")],
        ),
        "create_menu": keep(
            "upload_gallery_btn",
            [FakeNode(text="Tải lên", next_screen="gallery", tag="upload_gallery_btn")],
        ),
        "gallery": gallery_nodes,
        "gallery_videos": keep(
            "gallery_first_video",
            [FakeNode(text="00:15", next_screen="edit_video", tag="gallery_first_video")],
        ),
        "edit_video": keep(
            "next_btn",
            [FakeNode(text="Tiếp theo", next_screen=edit_next_target, tag="next_btn_1")],
        ),
        "trim_or_caption": keep(
            "next_btn",
            [FakeNode(text="Tiếp theo", next_screen="caption_screen", tag="next_btn_2")],
        ),
        "caption_screen": (
            keep(
                "caption_input",
                [
                    FakeNode(
                        class_name="android.widget.EditText",
                        text="Mô tả video...",
                        tag="caption_input",
                    )
                ],
            )
            + keep(
                "add_product_btn",
                [FakeNode(text="Thêm sản phẩm", next_screen="product_picker", tag="add_product_btn")],
            )
            + keep(
                "publish_btn",
                [FakeNode(text="Đăng", next_screen="published", tag="publish_btn")],
            )
            + keep(
                "draft_btn",
                [FakeNode(text="Lưu nháp", next_screen="draft_saved", tag="draft_btn")],
            )
        ),
        "product_picker": (
            keep(
                "product_tab_shop",
                [FakeNode(text="Của tôi", next_screen="product_shop", tag="product_tab_shop")],
            )
            + keep(
                "product_tab_affiliate",
                [
                    FakeNode(
                        text="Tiếp thị liên kết",
                        next_screen="product_affiliate",
                        tag="product_tab_affiliate",
                    )
                ],
            )
            + keep(
                "product_tab_link",
                [
                    FakeNode(
                        text="Thêm bằng liên kết",
                        next_screen="product_link",
                        tag="product_tab_link",
                    )
                ],
            )
        ),
        "product_shop": (
            keep(
                "product_search_input",
                [
                    FakeNode(
                        class_name="android.widget.EditText",
                        text="Tìm kiếm sản phẩm",
                        tag="product_search_input",
                    )
                ],
            )
            + item_add_nodes
            + keep(
                "product_confirm_done_btn",
                [
                    FakeNode(
                        text="Xong",
                        next_screen="caption_screen",
                        tag="product_confirm_done_btn",
                    )
                ],
            )
        ),
        "product_affiliate": (
            keep(
                "product_search_input",
                [
                    FakeNode(
                        class_name="android.widget.EditText",
                        text="Tìm kiếm sản phẩm",
                        tag="product_search_input",
                    )
                ],
            )
            + item_add_nodes
            + keep(
                "product_confirm_done_btn",
                [
                    FakeNode(
                        text="Xong",
                        next_screen="caption_screen",
                        tag="product_confirm_done_btn",
                    )
                ],
            )
        ),
        "product_link": (
            keep(
                "product_search_input",
                [
                    FakeNode(
                        class_name="android.widget.EditText",
                        text="Nhập link sản phẩm",
                        tag="product_search_input",
                    )
                ],
            )
            + keep(
                "product_import_link_btn",
                [
                    FakeNode(
                        text="Nhập",
                        next_screen="product_link_result",
                        tag="product_import_link_btn",
                    )
                ],
            )
        ),
        "product_link_result": link_result_nodes,
        "published": [],
        "draft_saved": [],
    }
    return screens


class FakeUiElement:
    """Fake UiElement bound to a FakeUiDevice and selector kwargs."""

    def __init__(self, device: FakeUiDevice, kwargs: dict[str, Any], index: int = 0) -> None:
        self._device = device
        self._kwargs = dict(kwargs)
        self._index = index

    def _resolve_node(self) -> FakeNode | None:
        matches = self._device._find_matching_nodes(self._kwargs)
        if 0 <= self._index < len(matches):
            return matches[self._index]
        return None

    def exists(self, timeout: float = 0.0) -> bool:
        self._device._check_disconnected()
        return self._resolve_node() is not None

    def click(self) -> None:
        self._device._check_disconnected()
        node = self._resolve_node()
        if node is None:
            raise RuntimeError(f"FakeUiElement not found for {self._kwargs} index={self._index}")
        self._device._handle_node_click(node, self._index)

    def set_text(self, text: str) -> None:
        self._device._check_disconnected()
        node = self._resolve_node()
        if node is None:
            raise RuntimeError(f"FakeUiElement not found for set_text {self._kwargs}")
        if self._device.fail_set_text is not None:
            raise self._device.fail_set_text
        if node.fail_set_text is not None:
            raise node.fail_set_text
        node.text = text
        self._device.inputs.append(("set_text", text, node.tag or self._device.current_screen))

    def get_text(self) -> str:
        self._device._check_disconnected()
        node = self._resolve_node()
        return node.text if node is not None else ""


class FakeUiDevice:
    """Deterministic fake UiDevice simulating Shopee screens, popups, and failure modes."""

    def __init__(
        self,
        serial: str = "FAKEUSB001",
        resolution: tuple[int, int] = (1080, 2400),
        screens: dict[str, list[FakeNode]] | None = None,
        initial_screen: str = "home",
    ) -> None:
        self.serial = serial
        self.resolution = resolution
        self.screens: dict[str, list[FakeNode]] = (
            screens if screens is not None else build_shopee_screens()
        )
        self.current_screen = initial_screen
        self.active_popups: list[FakeNode] = []
        self.screen_popups: dict[str, list[FakeNode]] = {}

        self.current_app: dict[str, Any] = {"package": "com.shopee.vn"}
        self.png_bytes: bytes = _DEFAULT_PNG_BYTES

        # Recorded telemetry for assertions
        self.started_apps: list[tuple[str, bool]] = []
        self.stopped_apps: list[str] = []
        self.pushed_files: list[tuple[str, str]] = []
        self.shell_commands: list[str] = []
        self.clicks: list[tuple[int, int]] = []
        self.element_clicks: list[dict[str, Any]] = []
        self.inputs: list[tuple[str, str, str]] = []
        self.clipboard_history: list[str] = []
        self.keyevents: list[str] = []
        self.screen_history: list[str] = [initial_screen]

        # Failure simulation controls
        self.disconnected: bool = False
        self.disconnect_on_screen: str | None = None
        self.disconnect_on_click_count: int | None = None
        self.fail_on_push: bool = False
        self.fail_on_screenshot: bool = False
        self.fail_on_cleanup: bool = False
        self.fail_set_text: Exception | None = None
        self.fail_send_keys: Exception | None = None
        self.on_coordinate_click: Callable[[FakeUiDevice, int, int], None] | None = None
        self.on_action_hook: Callable[[FakeUiDevice, str], None] | None = None

    def _check_disconnected(self) -> None:
        if self.disconnected:
            raise DeviceDisconnectedError(f"Thiết bị {self.serial} bị mất kết nối giữa chừng.")

    def _find_matching_nodes(self, kwargs: dict[str, Any]) -> list[FakeNode]:
        pool = list(self.active_popups) + list(self.screens.get(self.current_screen, []))
        return [node for node in pool if node.matches(kwargs)]

    def _transition_to(self, screen_name: str) -> None:
        self.current_screen = screen_name
        self.screen_history.append(screen_name)
        injected = self.screen_popups.pop(screen_name, [])
        if injected:
            self.active_popups.extend(injected)
        if self.disconnect_on_screen and screen_name == self.disconnect_on_screen:
            self.disconnected = True

    def _handle_node_click(self, node: FakeNode, index: int) -> None:
        self.element_clicks.append(
            {
                "screen": self.current_screen,
                "text": node.text,
                "content_desc": node.content_desc,
                "resource_id": node.resource_id,
                "tag": node.tag,
                "index": index,
            }
        )
        if self.disconnect_on_click_count is not None and len(self.element_clicks) >= self.disconnect_on_click_count:
            self.disconnected = True
            raise DeviceDisconnectedError(f"Mất kết nối khi thao tác ở màn hình {self.current_screen}.")

        if node in self.active_popups:
            self.active_popups.remove(node)
        elif node.remove_on_click:
            screen_list = self.screens.get(self.current_screen, [])
            if node in screen_list:
                screen_list.remove(node)

        if node.on_click is not None:
            node.on_click(self, node)

        if node.next_screen is not None:
            self._transition_to(node.next_screen)

        if self.on_action_hook is not None:
            self.on_action_hook(self, f"click:{node.tag or node.text}")

    def inject_popup(
        self,
        *,
        text: str = "",
        content_desc: str = "",
        resource_id: str = "",
        on_screen: str | None = None,
    ) -> FakeNode:
        node = FakeNode(
            text=text,
            content_desc=content_desc,
            resource_id=resource_id,
            remove_on_click=True,
            tag=f"popup:{text or content_desc or resource_id}",
        )
        if on_screen is None:
            self.active_popups.append(node)
        else:
            self.screen_popups.setdefault(on_screen, []).append(node)
        return node

    def window_size(self) -> tuple[int, int]:
        self._check_disconnected()
        return self.resolution

    def click(self, x: int, y: int) -> None:
        self._check_disconnected()
        self.clicks.append((int(x), int(y)))
        if self.on_coordinate_click is not None:
            self.on_coordinate_click(self, int(x), int(y))

    def app_start(self, package_name: str, stop: bool = False) -> None:
        self._check_disconnected()
        self.started_apps.append((package_name, stop))
        self.current_app = {"package": package_name}
        self._transition_to("home")

    def app_stop(self, package_name: str) -> None:
        self._check_disconnected()
        self.stopped_apps.append(package_name)

    def app_current(self) -> dict[str, Any]:
        self._check_disconnected()
        return dict(self.current_app)

    def push(self, local_path: str, remote_path: str) -> None:
        self._check_disconnected()
        if self.fail_on_push:
            raise DeviceDisconnectedError("Đẩy video thất bại do mất kết nối.")
        self.pushed_files.append((local_path, remote_path))

    def shell(self, cmd: str) -> str:
        self._check_disconnected()
        if self.fail_on_cleanup and cmd.startswith("rm "):
            raise DeviceDisconnectedError("Lỗi xóa video tạm trên thiết bị.")
        self.shell_commands.append(cmd)
        return ""

    def screenshot_png(self) -> bytes:
        self._check_disconnected()
        if self.fail_on_screenshot:
            raise DeviceDisconnectedError("Không chụp được màn hình.")
        return self.png_bytes

    def send_keys(self, text: str, clear: bool = False) -> None:
        self._check_disconnected()
        if self.fail_send_keys is not None:
            raise self.fail_send_keys
        self.inputs.append(("send_keys", text, self.current_screen))

    def set_clipboard(self, text: str) -> None:
        self._check_disconnected()
        self.clipboard_history.append(text)

    def keyevent(self, keycode: int | str) -> None:
        self._check_disconnected()
        code = str(keycode)
        self.keyevents.append(code)
        if code == "279" and self.clipboard_history:
            self.inputs.append(("clipboard_paste", self.clipboard_history[-1], self.current_screen))

    def selector(self, **kwargs: Any) -> FakeUiElement:
        self._check_disconnected()
        return FakeUiElement(self, kwargs, index=0)

    def selector_at(self, index: int, **kwargs: Any) -> FakeUiElement:
        self._check_disconnected()
        return FakeUiElement(self, kwargs, index=index)


class FakeAdbBackend:
    """Fake AdbBackend suitable for bot, queue_runner, and API/WebSocket tests."""

    def __init__(
        self,
        *,
        default_serial: str | None = "FAKEUSB001",
        default_device: FakeUiDevice | None = None,
    ) -> None:
        self.entries: list[AdbDeviceEntry] = []
        self.ui_devices: dict[str, FakeUiDevice] = {}
        self.props_by_serial: dict[str, dict[str, str]] = {}
        self.list_error: Exception | None = None
        self.open_ui_error: Exception | None = None
        self.calls: list[tuple[str, Any]] = []

        if default_serial is not None:
            dev = default_device or FakeUiDevice(serial=default_serial)
            self.add_device(
                serial=default_serial,
                state="device",
                model="Pixel 8 Fake",
                android_version="14",
                ui_device=dev,
            )

    def add_device(
        self,
        serial: str,
        state: str = "device",
        model: str = "Fake Android",
        android_version: str = "14",
        ui_device: FakeUiDevice | None = None,
    ) -> FakeUiDevice:
        self.entries = [e for e in self.entries if e.serial != serial]
        self.entries.append(AdbDeviceEntry(serial=serial, state=state))
        self.props_by_serial[serial] = {"model": model, "android_version": android_version}
        dev = ui_device or FakeUiDevice(serial=serial)
        self.ui_devices[serial] = dev
        return dev

    def simulate_disconnect(self, serial: str | None = None) -> None:
        if serial is None:
            for dev in self.ui_devices.values():
                dev.disconnected = True
            self.entries.clear()
        else:
            self.entries = [e for e in self.entries if e.serial != serial]
            if serial in self.ui_devices:
                self.ui_devices[serial].disconnected = True

    def list_devices(self) -> list[AdbDeviceEntry]:
        if self.list_error is not None:
            raise self.list_error
        return list(self.entries)

    def connect_wifi(self, endpoint: str, timeout: float = 10.0) -> str:
        self.calls.append(("connect_wifi", endpoint))
        if endpoint.startswith("fail"):
            raise AdbCommandError(f"cannot connect to {endpoint}")
        if not any(e.serial == endpoint for e in self.entries):
            self.entries.append(AdbDeviceEntry(serial=endpoint, state="device"))
        self.ui_devices.setdefault(endpoint, FakeUiDevice(serial=endpoint))
        self.props_by_serial.setdefault(
            endpoint, {"model": "Fake Wi-Fi Phone", "android_version": "13"}
        )
        return f"connected to {endpoint}"

    def disconnect_wifi(self, endpoint: str) -> str:
        self.calls.append(("disconnect_wifi", endpoint))
        self.entries = [e for e in self.entries if e.serial != endpoint]
        return f"disconnected {endpoint}"

    def enable_tcpip(self, serial: str, port: int = 5555) -> str:
        self.calls.append(("enable_tcpip", (serial, port)))
        return f"restarting in TCP mode port: {port}"

    def pair_wifi(self, endpoint: str, pairing_code: str) -> str:
        self.calls.append(("pair_wifi", (endpoint, pairing_code)))
        return f"Successfully paired to {endpoint}"

    def open_ui_device(self, serial: str) -> FakeUiDevice:
        if self.open_ui_error is not None:
            raise self.open_ui_error
        dev = self.ui_devices.setdefault(serial, FakeUiDevice(serial=serial))
        if dev.disconnected:
            raise DeviceDisconnectedError(f"Thiết bị {serial} đã ngắt kết nối.")
        return dev

    def get_device_props(self, serial: str) -> dict[str, str]:
        return dict(self.props_by_serial.get(serial, {"model": "", "android_version": ""}))
