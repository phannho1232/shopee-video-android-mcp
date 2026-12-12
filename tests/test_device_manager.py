"""Unit tests for M2: ADB interfaces, RealAdbBackend adapters, and DeviceManager."""

from __future__ import annotations

import io
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import adbutils.errors as adb_errors
import uiautomator2.exceptions as u2_errors
from PIL import Image

from app.adb import (
    AdbBackend,
    AdbCommandError,
    AdbDeviceEntry,
    DeviceDisconnectedError,
    DeviceManager,
    DeviceNotReadyError,
    RealAdbBackend,
    RealUiDevice,
    RealUiElement,
    UiDevice,
    UiElement,
    build_remote_video_filename,
    classify_transport,
    validate_endpoint,
    validate_pairing_code,
)
from app.config import DEFAULT_ADB_PATH
from app.models import DeviceConnectionState


class _MockUiElement:
    def __init__(self, present: bool = True, text: str = "") -> None:
        self._present = present
        self._text = text

    def exists(self, timeout: float = 0.0) -> bool:
        return self._present

    def click(self) -> None:
        pass

    def set_text(self, text: str) -> None:
        self._text = text

    def get_text(self) -> str:
        return self._text


class _MockUiDevice:
    def __init__(self, serial: str) -> None:
        self.serial = serial
        self.shell_cmds: list[str] = []
        self.pushed: list[tuple[str, str]] = []
        self.png_bytes: bytes = b"\x89PNG\r\n\x1a\nmock"
        self.fail_on_screenshot: bool = False
        self.fail_on_push: bool = False
        self.current_app: dict[str, str] = {"package": "com.shopee.vn"}
        self.resolution: tuple[int, int] = (1080, 2400)

    def window_size(self) -> tuple[int, int]:
        return self.resolution

    def click(self, x: int, y: int) -> None:
        pass

    def app_start(self, package_name: str, stop: bool = False) -> None:
        pass

    def app_stop(self, package_name: str) -> None:
        pass

    def app_current(self) -> dict[str, str]:
        return dict(self.current_app)

    def push(self, local_path: str, remote_path: str) -> None:
        if self.fail_on_push:
            raise DeviceDisconnectedError("USB cable unplugged during push")
        self.pushed.append((local_path, remote_path))

    def shell(self, cmd: str) -> str:
        self.shell_cmds.append(cmd)
        return ""

    def screenshot_png(self) -> bytes:
        if self.fail_on_screenshot:
            raise DeviceDisconnectedError("Screen capture lost transport")
        return self.png_bytes

    def send_keys(self, text: str, clear: bool = False) -> None:
        pass

    def set_clipboard(self, text: str) -> None:
        pass

    def keyevent(self, keycode: int | str) -> None:
        pass

    def selector(self, **kwargs: object) -> UiElement:
        return _MockUiElement()

    def selector_at(self, index: int, **kwargs: object) -> UiElement:
        return _MockUiElement()


class _MockAdbBackend:
    def __init__(self) -> None:
        self.entries: list[AdbDeviceEntry] = []
        self.ui_devices: dict[str, _MockUiDevice] = {}
        self.props_by_serial: dict[str, dict[str, str]] = {}
        self.open_ui_error: Exception | None = None
        self.calls: list[tuple[str, object]] = []

    def list_devices(self) -> list[AdbDeviceEntry]:
        return list(self.entries)

    def connect_wifi(self, endpoint: str, timeout: float = 10.0) -> str:
        self.calls.append(("connect_wifi", endpoint))
        if not any(e.serial == endpoint for e in self.entries):
            self.entries.append(AdbDeviceEntry(serial=endpoint, state="device"))
        self.ui_devices.setdefault(endpoint, _MockUiDevice(endpoint))
        self.props_by_serial.setdefault(
            endpoint, {"model": "Redmi Note 12", "android_version": "13"}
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

    def open_ui_device(self, serial: str) -> UiDevice:
        if self.open_ui_error is not None:
            raise self.open_ui_error
        return self.ui_devices.setdefault(serial, _MockUiDevice(serial))

    def get_device_props(self, serial: str) -> dict[str, str]:
        return dict(self.props_by_serial.get(serial, {"model": "", "android_version": ""}))


class TestDeviceManager(unittest.TestCase):
    def setUp(self) -> None:
        self.backend = _MockAdbBackend()
        self.slept: list[float] = []
        self.manager = DeviceManager(self.backend, sleep_fn=self.slept.append)

    def test_protocol_conformance(self) -> None:
        self.assertIsInstance(self.backend, AdbBackend)
        self.assertIsInstance(_MockUiDevice("R58X123"), UiDevice)
        self.assertIsInstance(_MockUiElement(), UiElement)

    def test_list_devices_usb_and_wifi_classification(self) -> None:
        self.assertEqual(classify_transport("R58X123456"), "usb")
        self.assertEqual(classify_transport("192.168.1.50:5555"), "wifi")
        self.assertEqual(classify_transport(""), "unknown")

        self.backend.entries = [
            AdbDeviceEntry(serial="R58X123456", state="device"),
            AdbDeviceEntry(serial="192.168.1.50:5555", state="offline"),
        ]
        devices = self.manager.list_devices()
        self.assertEqual(len(devices), 2)
        self.assertEqual(devices[0].transport, "usb")
        self.assertEqual(devices[0].state, DeviceConnectionState.DEVICE)
        self.assertEqual(devices[1].transport, "wifi")
        self.assertEqual(devices[1].state, DeviceConnectionState.OFFLINE)

    def test_select_target_serial_and_error_states(self) -> None:
        # Empty -> disconnected
        with self.assertRaises(DeviceNotReadyError) as ctx_empty:
            self.manager.select_target_serial()
        self.assertIn("disconnected", str(ctx_empty.exception).lower())

        # Unauthorized -> clear Vietnamese prompt
        self.backend.entries = [AdbDeviceEntry(serial="USB001", state="unauthorized")]
        with self.assertRaises(DeviceNotReadyError) as ctx_unauth:
            self.manager.select_target_serial()
        self.assertIn("Cho phép USB Debugging", str(ctx_unauth.exception))

        # Offline -> clear offline message
        self.backend.entries = [AdbDeviceEntry(serial="192.168.1.20:5555", state="offline")]
        with self.assertRaises(DeviceNotReadyError) as ctx_offline:
            self.manager.select_target_serial()
        self.assertIn("offline", str(ctx_offline.exception).lower())

        # Preferred serial selected when online, else falls back to first online
        self.backend.entries = [
            AdbDeviceEntry(serial="USB001", state="device"),
            AdbDeviceEntry(serial="192.168.1.20:5555", state="device"),
        ]
        self.assertEqual(
            self.manager.select_target_serial("192.168.1.20:5555"),
            "192.168.1.20:5555",
        )
        self.assertEqual(self.manager.select_target_serial("MISSING_SERIAL"), "USB001")

    def test_get_status_online_and_uiautomator_degraded(self) -> None:
        self.backend.entries = [AdbDeviceEntry(serial="USB001", state="device")]
        self.backend.props_by_serial["USB001"] = {
            "model": "Samsung Galaxy A54",
            "android_version": "14",
        }
        status = self.manager.get_status()
        self.assertEqual(status.serial, "USB001")
        self.assertEqual(status.transport, "usb")
        self.assertEqual(status.state, DeviceConnectionState.DEVICE)
        self.assertEqual(status.model, "Samsung Galaxy A54")
        self.assertEqual(status.android_version, "14")
        self.assertEqual(status.screen_width, 1080)
        self.assertEqual(status.screen_height, 2400)
        self.assertEqual(status.active_package, "com.shopee.vn")
        self.assertTrue(status.uiautomator_ready)

        # UiAutomator failure still reports ADB device info with uiautomator_ready=False
        self.backend.open_ui_error = DeviceDisconnectedError("ATX agent crashed")
        degraded = self.manager.get_status("USB001")
        self.assertEqual(degraded.state, DeviceConnectionState.DEVICE)
        self.assertEqual(degraded.model, "Samsung Galaxy A54")
        self.assertFalse(degraded.uiautomator_ready)

        # Missing serial reports disconnected
        missing = self.manager.get_status("192.168.1.99:5555")
        self.assertEqual(missing.state, DeviceConnectionState.DISCONNECTED)
        self.assertEqual(missing.transport, "wifi")

    def test_wifi_connect_pair_tcpip_disconnect(self) -> None:
        self.backend.entries = [AdbDeviceEntry(serial="USB001", state="device")]
        tcpip_msg = self.manager.enable_tcpip(port=5555)
        self.assertIn("5555", tcpip_msg)
        self.assertIn(("enable_tcpip", ("USB001", 5555)), self.backend.calls)

        pair_msg = self.manager.pair_wifi("192.168.1.50", 37123, "482910")
        self.assertIn("192.168.1.50:37123", pair_msg)
        self.assertIn(("pair_wifi", ("192.168.1.50:37123", "482910")), self.backend.calls)

        info = self.manager.connect_wifi("192.168.1.50", 5555)
        self.assertEqual(info.serial, "192.168.1.50:5555")
        self.assertEqual(info.transport, "wifi")
        self.assertEqual(info.state, DeviceConnectionState.DEVICE)
        self.assertEqual(info.model, "Redmi Note 12")

        self.manager.disconnect_wifi("192.168.1.50:5555")
        self.assertIn(("disconnect_wifi", "192.168.1.50:5555"), self.backend.calls)
        self.assertFalse(any(d.serial == "192.168.1.50:5555" for d in self.manager.list_devices()))

    def test_push_video_ascii_filename_and_media_scanner_and_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            local_video = Path(tmp) / "Áo Thun Đẹp (Sale 50%).mp4"
            local_video.write_bytes(b"mp4-binary-payload")

            remote_path = self.manager.push_video(
                serial="USB001",
                local_path=local_video,
                remote_dir="/sdcard/DCIM/Camera",
                after_scan_wait=2.0,
            )

            self.assertTrue(remote_path.startswith("/sdcard/DCIM/Camera/shopee_"))
            self.assertTrue(remote_path.endswith(".mp4"))
            self.assertTrue(remote_path.isascii())
            self.assertNotIn(" ", remote_path)
            self.assertIn("Ao_Thun_Dep_Sale_50", remote_path)

            ui_dev = self.backend.ui_devices["USB001"]
            self.assertEqual(ui_dev.pushed, [(str(local_video), remote_path)])
            self.assertEqual(ui_dev.shell_cmds[0], "mkdir -p /sdcard/DCIM/Camera")
            self.assertIn("MEDIA_SCANNER_SCAN_FILE", ui_dev.shell_cmds[1])
            self.assertIn(f"file://{remote_path}", ui_dev.shell_cmds[1])
            self.assertEqual(self.slept, [2.0])

            # Cleanup deletes remote file and triggers MediaScanner again
            ui_dev.shell_cmds.clear()
            self.manager.cleanup_remote_video("USB001", remote_path)
            self.assertEqual(ui_dev.shell_cmds[0], f"rm -f {remote_path}")
            self.assertIn("MEDIA_SCANNER_SCAN_FILE", ui_dev.shell_cmds[1])

    def test_push_video_missing_file_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            self.manager.push_video("USB001", Path("Z:/definitely/missing.mp4"), "/sdcard/DCIM/Camera")

    def test_capture_screenshot_and_disconnect_propagation(self) -> None:
        self.backend.entries = [AdbDeviceEntry(serial="USB001", state="device")]
        png = self.manager.capture_screenshot()
        self.assertTrue(png.startswith(b"\x89PNG"))

        self.backend.ui_devices["USB001"].fail_on_screenshot = True
        with self.assertRaises(DeviceDisconnectedError):
            self.manager.capture_screenshot("USB001")

    def test_open_ui_device_helper(self) -> None:
        dev = self.manager.open_ui_device("USB001")
        self.assertEqual(dev.serial, "USB001")

    def test_build_remote_video_filename_uniqueness_and_fallback(self) -> None:
        name1 = build_remote_video_filename("đồ đẹp.MOV")
        name2 = build_remote_video_filename("đồ đẹp.MOV")
        self.assertNotEqual(name1, name2)
        self.assertTrue(name1.endswith(".mov"))
        self.assertTrue(name1.isascii())

        only_symbols = build_remote_video_filename("@@@.badext!")
        self.assertTrue(only_symbols.endswith("_video.mp4"))


class TestRealBackendAdapters(unittest.TestCase):
    def test_endpoint_and_pairing_validation_prevents_injection(self) -> None:
        self.assertEqual(validate_endpoint(" 192.168.1.10:5555 "), "192.168.1.10:5555")
        self.assertEqual(validate_endpoint("[::1]:5555"), "[::1]:5555")
        self.assertEqual(validate_pairing_code("123456"), "123456")

        for bad_ep in ["", "-s", "192.168.1.10", "192.168.1.10:0", "192.168.1.10:70000", "1.2.3.4:5555;rm"]:
            with self.assertRaises(ValueError):
                validate_endpoint(bad_ep)

        for bad_code in ["", "-v", "12 3456", "123;whoami", "12"]:
            with self.assertRaises(ValueError):
                validate_pairing_code(bad_code)

    def test_real_ui_device_and_element_behaviors(self) -> None:
        mock_u2 = MagicMock()
        mock_u2.shell.return_value = SimpleNamespace(output="ok-output", returncode=0)
        mock_u2.screenshot.return_value = Image.new("RGB", (4, 4), color=(255, 0, 0))
        mock_u2.adb_device = MagicMock()
        mock_u2.adb_device.sync = MagicMock()

        ui_dev = RealUiDevice("USB001", mock_u2)

        # keyevent converts int to str
        ui_dev.keyevent(66)
        mock_u2.keyevent.assert_called_with("66")

        # shell returns .output
        self.assertEqual(ui_dev.shell("echo hi"), "ok-output")

        # push ensures parent dir via mkdir -p and uses adb_device.sync.push
        ui_dev.push("C:\\videos\\clip.mp4", "/sdcard/DCIM/Camera/clip.mp4")
        mock_u2.shell.assert_any_call("mkdir -p /sdcard/DCIM/Camera")
        mock_u2.adb_device.sync.push.assert_called_once_with(
            "C:\\videos\\clip.mp4", "/sdcard/DCIM/Camera/clip.mp4"
        )

        # screenshot_png produces valid PNG bytes
        png_bytes = ui_dev.screenshot_png()
        self.assertTrue(png_bytes.startswith(b"\x89PNG"))
        with Image.open(io.BytesIO(png_bytes)) as img:
            self.assertEqual(img.format, "PNG")
            self.assertEqual(img.size, (4, 4))

        # RealUiElement.exists catches UiObjectNotFoundError -> False
        missing_obj = MagicMock()
        missing_obj.exists = MagicMock(side_effect=u2_errors.UiObjectNotFoundError({}))
        elem = RealUiElement(missing_obj)
        self.assertFalse(elem.exists(timeout=1.0))

        # Transport error translates to DeviceDisconnectedError
        broken_obj = MagicMock()
        broken_obj.exists = MagicMock(side_effect=u2_errors.SessionBrokenError("dead"))
        with self.assertRaises(DeviceDisconnectedError):
            RealUiElement(broken_obj).exists(timeout=1.0)

        mock_u2.click.side_effect = u2_errors.ConnectError("lost connection")
        with self.assertRaises(DeviceDisconnectedError):
            ui_dev.click(10, 20)

    def test_real_adb_backend_with_mocked_clients(self) -> None:
        backend = RealAdbBackend(DEFAULT_ADB_PATH)

        mock_client = MagicMock()
        mock_client.list.return_value = [
            SimpleNamespace(serial="R58X123", state="device"),
            SimpleNamespace(serial="192.168.1.5:5555", state="unauthorized"),
        ]
        mock_client.connect.return_value = "connected to 192.168.1.5:5555"
        mock_client.disconnect.return_value = "disconnected 192.168.1.5:5555"
        mock_dev = MagicMock()
        mock_dev.tcpip.return_value = "restarting in TCP mode port: 5555"
        mock_dev.getprop.side_effect = ["Pixel 8", "14"]
        mock_client.device.return_value = mock_dev

        with patch("app.adb.real_backend.adbutils.AdbClient", return_value=mock_client):
            entries = backend.list_devices()
            self.assertEqual(len(entries), 2)
            self.assertEqual(os.environ.get("ADBUTILS_ADB_PATH"), str(DEFAULT_ADB_PATH.resolve()))

            self.assertIn("connected to", backend.connect_wifi("192.168.1.5:5555"))
            self.assertIn("disconnected", backend.disconnect_wifi("192.168.1.5:5555"))
            self.assertIn("5555", backend.enable_tcpip("R58X123", 5555))
            props = backend.get_device_props("R58X123")
            self.assertEqual(props, {"model": "Pixel 8", "android_version": "14"})

            # Failed connect string raises AdbCommandError
            mock_client.connect.return_value = "cannot connect to 192.168.1.5:5555: Connection refused"
            with self.assertRaises(AdbCommandError):
                backend.connect_wifi("192.168.1.5:5555")

            # AdbTimeout on list_devices translates to DeviceDisconnectedError
            mock_client.list.side_effect = adb_errors.AdbTimeout("timeout")
            with self.assertRaises(DeviceDisconnectedError):
                backend.list_devices()

        # pair_wifi runs subprocess.run with shell=False and bundled adb.exe
        fake_proc = SimpleNamespace(returncode=0, stdout="Successfully paired to 192.168.1.5:37000", stderr="")
        with patch("app.adb.real_backend.subprocess.run", return_value=fake_proc) as mock_run:
            res = backend.pair_wifi("192.168.1.5:37000", "654321")
            self.assertIn("Successfully paired", res)
            mock_run.assert_called_once()
            args, kwargs = mock_run.call_args
            self.assertEqual(
                args[0],
                [str(DEFAULT_ADB_PATH.resolve()), "pair", "192.168.1.5:37000", "654321"],
            )
            self.assertFalse(kwargs["shell"])

        # open_ui_device translates uiautomator2 ConnectError
        with patch("app.adb.real_backend.uiautomator2.connect", side_effect=u2_errors.ConnectError("no device")):
            with self.assertRaises(DeviceDisconnectedError):
                backend.open_ui_device("R58X123")


if __name__ == "__main__":
    unittest.main()
