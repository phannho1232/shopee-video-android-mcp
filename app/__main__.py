"""Module entrypoint (`python -m app`) for launching the local Shopee Video Web UI."""

from __future__ import annotations

from pathlib import Path

import uvicorn

from app.config import DEFAULT_ADB_PATH, DEFAULT_DATA_DIR, ensure_adb_env
from app.storage import LocalStorage


def main() -> None:
    storage = LocalStorage(DEFAULT_DATA_DIR)
    settings = storage.load_settings()

    adb_target = Path(settings.adb_path) if settings.adb_path else DEFAULT_ADB_PATH
    try:
        resolved_adb = ensure_adb_env(adb_target)
        print(f"[ADB] Su dung adb.exe: {resolved_adb}")
    except FileNotFoundError as exc:
        print(f"[ADB] Canh bao: {exc}")

    host = settings.host or "127.0.0.1"
    port = settings.port or 8000
    print(f"[Web UI] Dang khoi dong may chu tai http://{host}:{port}")
    uvicorn.run("app.main:app", host=host, port=port, reload=False)


if __name__ == "__main__":
    main()
