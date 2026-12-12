"""Abstract protocols, shared exceptions, and DTOs for ADB & UI automation."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel


class DeviceNotReadyError(Exception):
    """Raised when no target Android device is ready (missing, offline, or unauthorized)."""


class DeviceDisconnectedError(Exception):
    """Raised when ADB transport or UiAutomator fails mid-operation."""


class AdbCommandError(Exception):
    """Raised when an ADB control command (connect, pair, tcpip, disconnect) fails."""


@runtime_checkable
class UiElement(Protocol):
    """Protocol representing a single UI selector handle."""

    def exists(self, timeout: float = 0.0) -> bool:
        """Return True if the element exists within timeout seconds."""
        ...

    def click(self) -> None:
        """Tap the element."""
        ...

    def set_text(self, text: str) -> None:
        """Set UTF-8 text on the element."""
        ...

    def get_text(self) -> str:
        """Read text from the element."""
        ...


@runtime_checkable
class UiDevice(Protocol):
    """Protocol representing an active UiAutomator2-capable device session."""

    serial: str

    def window_size(self) -> tuple[int, int]:
        """Return device display resolution (width, height) in pixels."""
        ...

    def click(self, x: int, y: int) -> None:
        """Tap screen coordinates (x, y)."""
        ...

    def app_start(self, package_name: str, stop: bool = False) -> None:
        """Start an Android application by package name."""
        ...

    def app_stop(self, package_name: str) -> None:
        """Force-stop an Android application by package name."""
        ...

    def app_current(self) -> dict[str, Any]:
        """Return info about the current foreground app (including 'package')."""
        ...

    def push(self, local_path: str, remote_path: str) -> None:
        """Push a local file to remote_path on the Android device."""
        ...

    def shell(self, cmd: str) -> str:
        """Execute a shell command on the device and return stdout text."""
        ...

    def screenshot_png(self) -> bytes:
        """Capture the device screen and return PNG-encoded bytes."""
        ...

    def send_keys(self, text: str, clear: bool = False) -> None:
        """Type text into the currently focused input field."""
        ...

    def set_clipboard(self, text: str) -> None:
        """Copy text to the Android clipboard."""
        ...

    def keyevent(self, keycode: int | str) -> None:
        """Send an Android keyevent (numeric code or key name)."""
        ...

    def selector(self, **kwargs: Any) -> UiElement:
        """Build a UI selector handle from uiautomator2 keyword arguments."""
        ...

    def selector_at(self, index: int, **kwargs: Any) -> UiElement:
        """Build a UI selector handle targeting the Nth matching instance."""
        ...


class AdbDeviceEntry(BaseModel):
    """Lightweight device entry reported by `adb devices`."""

    serial: str
    state: str


@runtime_checkable
class AdbBackend(Protocol):
    """Protocol abstracting ADB transport and UiAutomator2 device creation."""

    def list_devices(self) -> list[AdbDeviceEntry]:
        """List all connected ADB devices and their states."""
        ...

    def connect_wifi(self, endpoint: str, timeout: float = 10.0) -> str:
        """Connect to a device over TCP/IP (`host:port`)."""
        ...

    def disconnect_wifi(self, endpoint: str) -> str:
        """Disconnect a Wi-Fi ADB endpoint (`host:port`)."""
        ...

    def enable_tcpip(self, serial: str, port: int = 5555) -> str:
        """Restart adbd in TCP/IP mode on the specified USB-connected device."""
        ...

    def pair_wifi(self, endpoint: str, pairing_code: str) -> str:
        """Pair with an Android 11+ wireless debugging endpoint."""
        ...

    def open_ui_device(self, serial: str) -> UiDevice:
        """Open a UiAutomator2 device session for the given serial."""
        ...

    def get_device_props(self, serial: str) -> dict[str, str]:
        """Fetch basic device properties (`model`, `android_version`)."""
        ...
