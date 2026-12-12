"""ADB & UiAutomator2 device management package."""

from app.adb.device_manager import DeviceManager, build_remote_video_filename, classify_transport
from app.adb.interfaces import (
    AdbBackend,
    AdbCommandError,
    AdbDeviceEntry,
    DeviceDisconnectedError,
    DeviceNotReadyError,
    UiDevice,
    UiElement,
)
from app.adb.real_backend import (
    RealAdbBackend,
    RealUiDevice,
    RealUiElement,
    validate_endpoint,
    validate_pairing_code,
    validate_port,
    validate_serial,
)

__all__ = [
    "AdbBackend",
    "AdbCommandError",
    "AdbDeviceEntry",
    "DeviceDisconnectedError",
    "DeviceManager",
    "DeviceNotReadyError",
    "RealAdbBackend",
    "RealUiDevice",
    "RealUiElement",
    "UiDevice",
    "UiElement",
    "build_remote_video_filename",
    "classify_transport",
    "validate_endpoint",
    "validate_pairing_code",
    "validate_port",
    "validate_serial",
]
