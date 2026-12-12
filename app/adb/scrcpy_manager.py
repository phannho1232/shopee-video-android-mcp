"""Managed scrcpy (60 FPS) desktop mirror launcher sharing the project's bundled adb.exe."""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

from app.config import DEFAULT_ADB_PATH, PROJECT_ROOT

DEFAULT_SCRCPY_PATH: Path = PROJECT_ROOT / "tools" / "scrcpy" / "scrcpy.exe"


def resolve_scrcpy_binary(custom_path: Path | str | None = None) -> Path | None:
    """Locate scrcpy.exe (bundled tools/scrcpy first, then system PATH)."""
    candidates: list[Path] = []
    if custom_path:
        candidates.append(Path(custom_path))
    candidates.append(DEFAULT_SCRCPY_PATH)
    for cand in candidates:
        if cand.is_file():
            return cand.resolve()
    on_path = shutil.which("scrcpy")
    return Path(on_path).resolve() if on_path else None


class ScrcpyManager:
    """Starts, tracks, and stops a single scrcpy live mirror window without ADB conflicts."""

    def __init__(
        self,
        scrcpy_path: Path | str | None = None,
        adb_path: Path | str | None = None,
    ) -> None:
        self._custom_scrcpy = Path(scrcpy_path) if scrcpy_path else None
        self._adb_path = Path(adb_path) if adb_path else DEFAULT_ADB_PATH
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._serial: str = ""

    def _refresh_proc_unlocked(self) -> None:
        if self._proc is not None and self._proc.poll() is not None:
            self._proc = None
            self._serial = ""

    def status(self) -> dict[str, Any]:
        """Return installation & running status of scrcpy."""
        binary = resolve_scrcpy_binary(self._custom_scrcpy)
        with self._lock:
            self._refresh_proc_unlocked()
            running = self._proc is not None
            return {
                "installed": binary is not None,
                "scrcpy_path": str(binary) if binary else "",
                "running": running,
                "pid": self._proc.pid if running and self._proc is not None else None,
                "serial": self._serial if running else "",
            }

    def start(
        self,
        serial: str,
        *,
        max_size: int = 1024,
        max_fps: int = 60,
        adb_path: Path | str | None = None,
    ) -> dict[str, Any]:
        """Launch scrcpy for `serial`, pinning env ADB to the shared adb.exe."""
        binary = resolve_scrcpy_binary(self._custom_scrcpy)
        if binary is None:
            raise FileNotFoundError(
                f"Không tìm thấy scrcpy.exe tại {DEFAULT_SCRCPY_PATH} hoặc trong PATH."
            )

        clean_serial = (serial or "").strip()
        if not clean_serial:
            raise ValueError("Cần có serial điện thoại Android đang kết nối để mở scrcpy.")

        resolved_adb = Path(adb_path) if adb_path else self._adb_path

        with self._lock:
            self._refresh_proc_unlocked()
            if self._proc is not None:
                if self._serial == clean_serial:
                    return {
                        "installed": True,
                        "scrcpy_path": str(binary),
                        "running": True,
                        "pid": self._proc.pid,
                        "serial": self._serial,
                        "message": f"Cửa sổ scrcpy cho {clean_serial} đang mở sẵn.",
                    }
                self._stop_unlocked()

            env = os.environ.copy()
            if resolved_adb.is_file():
                env["ADB"] = str(resolved_adb.resolve())
                adb_dir = str(resolved_adb.resolve().parent)
                env["PATH"] = f"{adb_dir}{os.pathsep}{env.get('PATH', '')}"

            cmd = [
                str(binary),
                "-s",
                clean_serial,
                "--window-title",
                f"Shopee Phone ({clean_serial})",
                "--max-size",
                str(max(360, min(2160, int(max_size)))),
                "--max-fps",
                str(max(15, min(60, int(max_fps)))),
                "--no-audio",
            ]
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self._proc = subprocess.Popen(
                cmd,
                cwd=str(binary.parent),
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            self._serial = clean_serial
            return {
                "installed": True,
                "scrcpy_path": str(binary),
                "running": True,
                "pid": self._proc.pid,
                "serial": self._serial,
                "message": f"Đã mở cửa sổ điều khiển trực tiếp scrcpy (60 FPS) cho {clean_serial}.",
            }

    def _stop_unlocked(self) -> None:
        if self._proc is None:
            return
        try:
            self._proc.terminate()
            self._proc.wait(timeout=3.0)
        except Exception:
            try:
                self._proc.kill()
            except Exception:
                pass
        finally:
            self._proc = None
            self._serial = ""

    def stop(self) -> dict[str, Any]:
        """Stop the active scrcpy window if running."""
        with self._lock:
            self._stop_unlocked()
        return self.status()
