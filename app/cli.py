"""Agent-first CLI for controlling Android Shopee Video uploads (used by Antigravity / Claude / scripts).

Automatically coordinates with the running local Web UI server (http://127.0.0.1:8000) when available
so queue updates, live progress, and logs sync in realtime; falls back cleanly to direct local mode
when the Web UI server is stopped.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

import requests

from app.adb.device_manager import DeviceManager
from app.adb.real_backend import RealAdbBackend
from app.adb.scrcpy_manager import ScrcpyManager
from app.batch import DEFAULT_SPINTAX_TEMPLATE, generate_batch_captions, scan_video_folder
from app.config import DEFAULT_ADB_PATH, DEFAULT_DATA_DIR, ensure_adb_env, load_selector_config
from app.models import (
    ProductAttachment,
    ProductSourceType,
    PublishMode,
    QueueItemCreate,
    TaskStatus,
    VideoSourceType,
    normalize_hashtags,
)
from app.pipeline import (
    DEFAULT_PROJECTS_DIR,
    ProductMeta,
    collect_flow_videos,
    extract_product_from_phone,
    init_project,
    list_projects,
    load_product_meta,
    load_project_state,
    save_product_meta,
    save_project_state,
    validate_and_save_plan,
)
from app.queue_runner import QueueRunner
from app.storage import LocalStorage

DEFAULT_SERVER_URL = "http://127.0.0.1:8000"


def _configure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8")
            except Exception:
                pass


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _server_alive(base_url: str, timeout: float = 1.5) -> bool:
    try:
        resp = requests.get(f"{base_url.rstrip('/')}/api/health", timeout=timeout)
        return resp.status_code == 200
    except Exception:
        return False


def _api_request(
    base_url: str,
    method: str,
    path: str,
    *,
    json_body: Any = None,
    params: dict[str, Any] | None = None,
    timeout: float = 30.0,
) -> Any:
    url = f"{base_url.rstrip('/')}{path}"
    resp = requests.request(method, url, json=json_body, params=params, timeout=timeout)
    if resp.status_code >= 400:
        try:
            detail = resp.json().get("detail", resp.text)
        except Exception:
            detail = resp.text
        raise RuntimeError(f"HTTP {resp.status_code} {path}: {detail}")
    ctype = resp.headers.get("content-type", "")
    if "application/json" in ctype:
        return resp.json()
    return resp.content


def _local_runtime(data_dir: Path | str = DEFAULT_DATA_DIR) -> tuple[LocalStorage, DeviceManager, ScrcpyManager]:
    storage = LocalStorage(data_dir)
    settings = storage.load_settings()
    adb_path = Path(settings.adb_path) if settings.adb_path else DEFAULT_ADB_PATH
    try:
        ensure_adb_env(adb_path)
    except FileNotFoundError:
        pass
    backend = RealAdbBackend(adb_path=adb_path)
    dm = DeviceManager(backend)
    scrcpy = ScrcpyManager(adb_path=adb_path)
    return storage, dm, scrcpy


def _load_captions_file(path: Path) -> tuple[list[dict[str, Any]] | None, list[str] | None]:
    """Load either JSON list of objects, JSON list of strings, or newline-delimited TXT."""
    raw = path.read_text(encoding="utf-8-sig").strip()
    if not raw:
        return None, []
    if path.suffix.lower() == ".json" or raw.startswith("[") or raw.startswith("{"):
        data = json.loads(raw)
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            data = data["items"]
        if isinstance(data, list):
            if all(isinstance(x, dict) for x in data):
                return data, None
            return None, [str(x).strip() for x in data if str(x).strip()]
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    return None, lines


def cmd_status(args: argparse.Namespace) -> int:
    online = _server_alive(args.server)
    if online:
        health = _api_request(args.server, "GET", "/api/health")
        dev = _api_request(args.server, "GET", "/api/device")
        queue = _api_request(args.server, "GET", "/api/queue")
        scrcpy = _api_request(args.server, "GET", "/api/device/scrcpy")
        _print_json(
            {
                "mode": "server",
                "server_url": args.server,
                "health": health,
                "device": dev.get("device"),
                "devices": dev.get("devices"),
                "runner": queue.get("runner"),
                "scrcpy": scrcpy,
            }
        )
        return 0

    storage, dm, scrcpy = _local_runtime(args.data_dir)
    settings = storage.load_settings()
    current = dm.get_status(settings.preferred_serial or None)
    devices = dm.list_devices()
    _print_json(
        {
            "mode": "direct",
            "server_url": args.server,
            "server_running": False,
            "device": current.model_dump(mode="json"),
            "devices": [d.model_dump(mode="json") for d in devices],
            "runner": storage.build_runner_counts().model_dump(mode="json"),
            "scrcpy": scrcpy.status(),
        }
    )
    return 0


def cmd_device(args: argparse.Namespace) -> int:
    if _server_alive(args.server):
        params = {"serial": args.serial} if args.serial else None
        _print_json(_api_request(args.server, "GET", "/api/device", params=params))
        return 0

    storage, dm, _ = _local_runtime(args.data_dir)
    target = args.serial or storage.load_settings().preferred_serial or None
    _print_json(
        {
            "device": dm.get_status(target).model_dump(mode="json"),
            "devices": [d.model_dump(mode="json") for d in dm.list_devices()],
        }
    )
    return 0


def cmd_open_shopee(args: argparse.Namespace) -> int:
    if _server_alive(args.server):
        res = _api_request(
            args.server,
            "POST",
            "/api/device/open-shopee",
            json_body={"package": args.package, "serial": args.serial},
        )
        _print_json(res)
        return 0

    _, dm, _ = _local_runtime(args.data_dir)
    pkg = dm.open_app(package=args.package, serial=args.serial)
    _print_json({"status": "ok", "package": pkg})
    return 0


def cmd_screenshot(args: argparse.Namespace) -> int:
    out_path = Path(args.out).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if _server_alive(args.server):
        params = {"serial": args.serial} if args.serial else None
        png = _api_request(args.server, "GET", "/api/device/screenshot", params=params)
    else:
        _, dm, _ = _local_runtime(args.data_dir)
        png = dm.capture_screenshot(serial=args.serial)
    out_path.write_bytes(png)
    _print_json({"status": "ok", "path": str(out_path), "bytes": len(png)})
    return 0


def cmd_scrcpy(args: argparse.Namespace) -> int:
    action = args.action
    if _server_alive(args.server):
        if action == "status":
            _print_json(_api_request(args.server, "GET", "/api/device/scrcpy"))
        elif action == "start":
            _print_json(
                _api_request(
                    args.server,
                    "POST",
                    "/api/device/scrcpy/start",
                    json_body={"serial": args.serial, "max_fps": args.fps, "max_size": args.max_size},
                )
            )
        else:
            _print_json(_api_request(args.server, "POST", "/api/device/scrcpy/stop"))
        return 0

    storage, dm, scrcpy = _local_runtime(args.data_dir)
    if action == "status":
        _print_json(scrcpy.status())
    elif action == "start":
        serial = args.serial or dm.select_target_serial(storage.load_settings().preferred_serial)
        _print_json(scrcpy.start(serial, max_fps=args.fps, max_size=args.max_size))
    else:
        _print_json(scrcpy.stop())
    return 0


def cmd_scan_folder(args: argparse.Namespace) -> int:
    payload = {
        "folder_path": args.folder,
        "recursive": args.recursive,
        "skip_already_posted": not args.include_posted,
        "include_drafts_as_posted": args.include_drafts,
        "caption_mode": "filename",
        "product_name": args.product_name or "",
        "hashtags": args.hashtags or "",
    }
    if _server_alive(args.server):
        _print_json(_api_request(args.server, "POST", "/api/batch/scan-folder", json_body=payload))
        return 0

    storage, _, _ = _local_runtime(args.data_dir)
    posted_paths, posted_fps = storage.get_posted_sets(include_drafts=args.include_drafts)
    queued_paths = storage.get_active_queued_paths()
    scanned = scan_video_folder(
        args.folder,
        recursive=args.recursive,
        posted_paths=posted_paths,
        posted_fingerprints=posted_fps,
        queued_paths=queued_paths,
    )
    items = []
    for entry in scanned:
        selected = not (((not args.include_posted) and entry.already_posted) or entry.already_queued)
        items.append({**entry.model_dump(mode="json"), "selected": selected})
    _print_json(
        {
            "folder_path": str(Path(args.folder).expanduser().resolve()),
            "total_found": len(scanned),
            "already_posted_count": sum(1 for i in scanned if i.already_posted),
            "already_queued_count": sum(1 for i in scanned if i.already_queued),
            "ready_count": sum(1 for i in items if i["selected"]),
            "items": items,
        }
    )
    return 0


def cmd_batch_add(args: argparse.Namespace) -> int:
    storage, _, _ = _local_runtime(args.data_dir)
    posted_paths, posted_fps = storage.get_posted_sets(include_drafts=args.include_drafts)
    queued_paths = storage.get_active_queued_paths()

    scanned = scan_video_folder(
        args.folder,
        recursive=args.recursive,
        posted_paths=posted_paths,
        posted_fingerprints=posted_fps,
        queued_paths=queued_paths,
    )
    eligible = [
        f
        for f in scanned
        if (args.include_posted or not f.already_posted) and (args.include_queued or not f.already_queued)
    ]
    if not eligible:
        _print_json(
            {
                "added_count": 0,
                "message": "Không có video mới nào cần thêm (tất cả đã đăng hoặc đang trong hàng đợi).",
                "items": [],
            }
        )
        return 0

    shared_tags = normalize_hashtags(args.hashtags)
    product = ProductAttachment(
        mode=ProductSourceType(args.product_mode),
        query=args.product_query or "",
        product_url=args.product_url or "",
        item_index=args.item_index,
    )
    publish_mode = PublishMode(args.publish_mode)

    structured_items: list[dict[str, Any]] | None = None
    caption_lines: list[str] | None = None
    if args.captions_file:
        structured_items, caption_lines = _load_captions_file(Path(args.captions_file).expanduser().resolve())

    batch_entries: list[dict[str, Any]] = []
    if structured_items is not None:
        by_path = {
            str(Path(entry["video_path"]).expanduser().resolve()).lower(): entry
            for entry in structured_items
            if entry.get("video_path")
        }
        by_name = {
            str(entry.get("filename") or "").strip().lower(): entry
            for entry in structured_items
            if entry.get("filename")
        }
        for idx, file_info in enumerate(eligible):
            matched = (
                by_path.get(file_info.video_path.lower())
                or by_name.get(file_info.filename.lower())
                or (structured_items[idx] if idx < len(structured_items) else None)
            )
            if matched is None:
                batch_entries.append(
                    {
                        "video_path": file_info.video_path,
                        "title": file_info.suggested_title,
                        "caption": file_info.suggested_title,
                        "hashtags": shared_tags,
                    }
                )
            else:
                item_tags = (
                    normalize_hashtags(matched["hashtags"])
                    if "hashtags" in matched and matched["hashtags"] is not None
                    else shared_tags
                )
                batch_entries.append(
                    {
                        "video_path": file_info.video_path,
                        "title": str(matched.get("title") or file_info.suggested_title),
                        "caption": str(matched.get("caption") or ""),
                        "hashtags": item_tags,
                    }
                )
    else:
        mode = "list" if caption_lines is not None else args.caption_mode
        captions = generate_batch_captions(
            eligible,
            mode=mode,  # type: ignore[arg-type]
            product_name=args.product_name or "",
            template=args.spintax or DEFAULT_SPINTAX_TEMPLATE,
            caption_lines=caption_lines,
        )
        for file_info, cap in zip(eligible, captions):
            batch_entries.append(
                {
                    "video_path": file_info.video_path,
                    "title": file_info.suggested_title,
                    "caption": cap,
                    "hashtags": shared_tags,
                }
            )

    req_body: dict[str, Any] = {
        "items": batch_entries,
        "hashtags": shared_tags,
        "product": product.model_dump(mode="json"),
        "publish_mode": publish_mode.value,
    }
    if args.delay_min is not None:
        req_body["delay_between_videos_min"] = args.delay_min
    if args.delay_max is not None:
        req_body["delay_between_videos_max"] = args.delay_max

    if _server_alive(args.server):
        res = _api_request(args.server, "POST", "/api/batch/enqueue", json_body=req_body)
        _print_json(res)
        return 0

    create_payloads = [
        QueueItemCreate(
            title=entry["title"],
            video_source=VideoSourceType.LOCAL_PATH,
            video_path=entry["video_path"],
            caption=entry["caption"],
            hashtags=entry["hashtags"],
            product=product,
            publish_mode=publish_mode,
        )
        for entry in batch_entries
    ]
    added = storage.add_items_bulk(create_payloads)
    if args.delay_min is not None or args.delay_max is not None:
        cur = storage.load_settings()
        new_min = args.delay_min if args.delay_min is not None else cur.delay_between_videos_min
        new_max = args.delay_max if args.delay_max is not None else max(new_min, cur.delay_between_videos_max)
        storage.save_settings(
            cur.model_copy(
                update={"delay_between_videos_min": new_min, "delay_between_videos_max": max(new_min, new_max)}
            )
        )
    _print_json({"added_count": len(added), "items": [i.model_dump(mode="json") for i in added]})
    return 0


def cmd_queue(args: argparse.Namespace) -> int:
    online = _server_alive(args.server)
    if args.action == "list":
        if online:
            _print_json(_api_request(args.server, "GET", "/api/queue"))
        else:
            storage, _, _ = _local_runtime(args.data_dir)
            _print_json(
                {
                    "items": [i.model_dump(mode="json") for i in storage.list_items()],
                    "runner": storage.build_runner_counts().model_dump(mode="json"),
                }
            )
        return 0

    if args.action == "delete":
        if not args.item_id:
            raise ValueError("Cần cung cấp --item-id khi dùng queue delete.")
        if online:
            _print_json(_api_request(args.server, "DELETE", f"/api/queue/{args.item_id}"))
        else:
            storage, _, _ = _local_runtime(args.data_dir)
            _print_json({"deleted": storage.delete_item(args.item_id).model_dump(mode="json")})
        return 0

    if args.action == "retry":
        if not args.item_id:
            raise ValueError("Cần cung cấp --item-id khi dùng queue retry.")
        if online:
            _print_json(_api_request(args.server, "POST", f"/api/queue/{args.item_id}/retry"))
        else:
            storage, _, _ = _local_runtime(args.data_dir)
            _print_json(storage.retry_item(args.item_id).model_dump(mode="json"))
        return 0

    if args.action == "clear-completed":
        if online:
            q = _api_request(args.server, "GET", "/api/queue")
            removed = 0
            for item in q.get("items", []):
                if item.get("status") == TaskStatus.COMPLETED.value:
                    _api_request(args.server, "DELETE", f"/api/queue/{item['id']}")
                    removed += 1
            _print_json({"status": "ok", "removed_completed": removed})
        else:
            storage, _, _ = _local_runtime(args.data_dir)
            removed = 0
            for item in storage.list_items():
                if item.status == TaskStatus.COMPLETED:
                    storage.delete_item(item.id)
                    removed += 1
            _print_json({"status": "ok", "removed_completed": removed})
        return 0

    return 0


def cmd_run(args: argparse.Namespace) -> int:
    if _server_alive(args.server):
        body = {"item_id": args.item_id} if args.item_id else {}
        state = _api_request(args.server, "POST", "/api/runner/start", json_body=body)
        if not args.wait:
            _print_json({"mode": "server", "started": True, "runner": state})
            return 0

        while True:
            time.sleep(max(0.5, args.poll_interval))
            q = _api_request(args.server, "GET", "/api/queue")
            runner = q.get("runner", {})
            if not runner.get("is_running"):
                logs = _api_request(args.server, "GET", "/api/logs", params={"limit": 20}).get("logs", [])
                _print_json(
                    {
                        "mode": "server",
                        "runner": runner,
                        "items": q.get("items", []),
                        "recent_logs": logs,
                    }
                )
                return 2 if runner.get("captcha_paused") else 0

    # Direct local run when server is not running
    storage, dm, _ = _local_runtime(args.data_dir)
    cfg = load_selector_config()
    runner = QueueRunner(storage=storage, device_manager=dm, selector_config=cfg)

    async def _run_direct() -> dict[str, Any]:
        runner.attach_loop()
        if args.item_id:
            await runner.run_single(args.item_id)
        else:
            await runner.start_all()
        final_state = await runner.wait_until_idle()
        return {
            "mode": "direct",
            "runner": final_state.model_dump(mode="json"),
            "items": [i.model_dump(mode="json") for i in storage.list_items()],
            "recent_logs": [l.model_dump(mode="json") for l in runner.get_logs(25)],
        }

    result = asyncio.run(_run_direct())
    _print_json(result)
    return 2 if result["runner"].get("captcha_paused") else 0


def cmd_pause(args: argparse.Namespace) -> int:
    if not _server_alive(args.server):
        _print_json({"status": "server_not_running"})
        return 1
    _print_json(_api_request(args.server, "POST", "/api/runner/pause"))
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    if not _server_alive(args.server):
        _print_json({"status": "server_not_running"})
        return 1
    _print_json(_api_request(args.server, "POST", "/api/runner/stop"))
    return 0


def cmd_logs(args: argparse.Namespace) -> int:
    if not _server_alive(args.server):
        _print_json({"logs": [], "note": "Web UI server is not running"})
        return 0
    _print_json(_api_request(args.server, "GET", "/api/logs", params={"limit": args.limit}))
    return 0


def cmd_pipeline(args: argparse.Namespace) -> int:
    projects_root = Path(args.data_dir) / "projects"
    sub = args.pipeline_action

    if sub == "init":
        state = init_project(
            args.url,
            product_name=args.name or "",
            target_count=args.count,
            publish_mode=PublishMode(args.publish_mode),
            projects_root=projects_root,
        )
        _print_json(state.model_dump(mode="json"))
        return 0

    if sub == "status":
        if args.project:
            state = load_project_state(args.project)
            meta = load_product_meta(args.project)
            _print_json({"state": state.model_dump(mode="json"), "product": meta.model_dump(mode="json")})
        else:
            _print_json({"projects": list_projects(projects_root)})
        return 0

    if sub == "extract-phone":
        _, dm, _ = _local_runtime(args.data_dir)
        res = extract_product_from_phone(
            args.project,
            dm,
            serial=args.serial,
            wait_seconds=args.wait_seconds,
            swipe_gallery_shots=args.shots,
        )
        _print_json(res)
        return 0

    if sub == "save-product":
        meta = load_product_meta(args.project)
        if args.product_file:
            raw = json.loads(Path(args.product_file).expanduser().read_text(encoding="utf-8-sig"))
            merged = {**meta.model_dump(mode="json"), **raw}
            meta = ProductMeta.model_validate(merged)
        else:
            if args.name:
                meta.product_name = args.name
            if args.category:
                meta.category = args.category
            if args.shop_name:
                meta.shop_name = args.shop_name
            if args.price:
                meta.price_text = args.price
            if args.commission:
                meta.commission_rate = args.commission
            if args.rating:
                meta.rating_text = args.rating
            if args.sold:
                meta.sold_text = args.sold
            if args.liked:
                meta.liked_on_shopee = True
            if args.description:
                meta.description = args.description
            if args.highlights:
                meta.highlights = list(args.highlights)
            if args.reviews:
                meta.customer_reviews = list(args.reviews)
            if args.source:
                meta.extracted_from = args.source
        state = save_product_meta(args.project, meta)
        _print_json({"state": state.model_dump(mode="json"), "product": meta.model_dump(mode="json")})
        return 0

    if sub == "save-plan":
        raw = json.loads(Path(args.plan_file).expanduser().read_text(encoding="utf-8-sig"))
        scenes = raw.get("scenes", raw) if isinstance(raw, dict) else raw
        res = validate_and_save_plan(
            args.project,
            scenes,
            auto_trim_captions=args.auto_trim,
        )
        _print_json(res)
        return 0

    if sub == "collect-videos":
        res = collect_flow_videos(
            args.project,
            source_files=args.files or None,
            from_dir=args.from_dir or None,
            since_minutes=args.since_minutes,
            move_files=args.move,
        )
        _print_json(res)
        return 0

    if sub == "publish":
        pdir = Path(args.project).expanduser().resolve()
        state = load_project_state(pdir)
        videos_dir = pdir / "videos"
        captions_file = pdir / "captions.json"
        if not captions_file.is_file():
            collect_flow_videos(pdir)

        publish_mode = args.publish_mode or state.publish_mode.value
        meta = load_product_meta(pdir)
        chosen_product_mode = args.product_mode or ("liked" if meta.liked_on_shopee else "link")
        batch_ns = argparse.Namespace(
            server=args.server,
            data_dir=args.data_dir,
            folder=str(videos_dir),
            recursive=False,
            include_posted=args.include_posted,
            include_drafts=False,
            include_queued=False,
            product_mode=chosen_product_mode,
            product_url=state.product_url if chosen_product_mode == "link" else "",
            product_query=args.product_query or "",
            item_index=args.item_index,
            publish_mode=publish_mode,
            hashtags="",
            product_name=state.product_name,
            caption_mode="list",
            spintax="",
            captions_file=str(captions_file),
            delay_min=args.delay_min,
            delay_max=args.delay_max,
        )

        # Capture batch-add output so we can update project state cleanly
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cmd_batch_add(batch_ns)
        if rc != 0:
            print(buf.getvalue())
            return rc

        enqueued = json.loads(buf.getvalue())
        added_ids = [it["id"] for it in enqueued.get("items", []) if isinstance(it, dict) and it.get("id")]
        state.enqueued_item_ids.extend(added_ids)
        state.publish_mode = PublishMode(publish_mode)
        state.stage = "enqueued"
        save_project_state(state)

        if not args.run:
            _print_json({"state": state.model_dump(mode="json"), "enqueued": enqueued})
            return 0

        run_ns = argparse.Namespace(
            server=args.server,
            data_dir=args.data_dir,
            item_id=None,
            wait=args.wait,
            poll_interval=args.poll_interval,
        )
        run_buf = io.StringIO()
        with redirect_stdout(run_buf):
            run_rc = cmd_run(run_ns)
        run_data = json.loads(run_buf.getvalue())
        if run_rc == 0 and args.wait:
            state.stage = "published" if publish_mode == "publish" else "drafted"
            save_project_state(state)
        elif run_rc == 2:
            state.stage = "captcha_paused"
            save_project_state(state)
        _print_json({"state": state.model_dump(mode="json"), "enqueued": enqueued, "run": run_data})
        return run_rc

    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli",
        description="CLI điều khiển điện thoại Android đăng Shopee Video (tương thích Antigravity / AI Agent).",
    )
    parser.add_argument("--server", default=DEFAULT_SERVER_URL, help="Địa chỉ Web UI local (mặc định http://127.0.0.1:8000)")
    parser.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR), help="Thư mục dữ liệu local (dùng khi chạy trực tiếp)")

    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="Xem trạng thái máy chủ, điện thoại, hàng đợi và scrcpy")
    p_status.set_defaults(func=cmd_status)

    p_dev = sub.add_parser("device", help="Kiểm tra chi tiết điện thoại Android đang kết nối")
    p_dev.add_argument("--serial", default=None)
    p_dev.set_defaults(func=cmd_device)

    p_open = sub.add_parser("open-shopee", help="Đánh thức màn hình và mở app Shopee")
    p_open.add_argument("--package", default="com.shopee.vn")
    p_open.add_argument("--serial", default=None)
    p_open.set_defaults(func=cmd_open_shopee)

    p_shot = sub.add_parser("screenshot", help="Chụp ảnh màn hình điện thoại ra file PNG")
    p_shot.add_argument("--out", default=str(DEFAULT_DATA_DIR / "screenshots" / "cli_screen.png"))
    p_shot.add_argument("--serial", default=None)
    p_shot.set_defaults(func=cmd_screenshot)

    p_scrcpy = sub.add_parser("scrcpy", help="Mở/đóng cửa sổ truyền hình trực tiếp scrcpy 60 FPS")
    p_scrcpy.add_argument("action", choices=["start", "stop", "status"])
    p_scrcpy.add_argument("--serial", default=None)
    p_scrcpy.add_argument("--fps", type=int, default=60)
    p_scrcpy.add_argument("--max-size", type=int, default=1024)
    p_scrcpy.set_defaults(func=cmd_scrcpy)

    p_scan = sub.add_parser("scan-folder", help="Quét thư mục video sản phẩm và kiểm tra trùng lặp")
    p_scan.add_argument("folder", help="Đường dẫn thư mục chứa video sản phẩm")
    p_scan.add_argument("--recursive", action="store_true")
    p_scan.add_argument("--include-posted", action="store_true")
    p_scan.add_argument("--include-drafts", action="store_true")
    p_scan.add_argument("--product-name", default="")
    p_scan.add_argument("--hashtags", default="")
    p_scan.set_defaults(func=cmd_scan_folder)

    p_batch = sub.add_parser("batch-add", help="Thêm hàng loạt video từ thư mục sản phẩm vào hàng đợi")
    p_batch.add_argument("--folder", required=True, help="Đường dẫn thư mục sản phẩm")
    p_batch.add_argument("--recursive", action="store_true")
    p_batch.add_argument("--include-posted", action="store_true", help="Không bỏ qua video đã đăng trước đó")
    p_batch.add_argument("--include-drafts", action="store_true", help="Coi video đã lưu nháp là đã đăng")
    p_batch.add_argument("--include-queued", action="store_true", help="Cho phép thêm cả video đang chờ trong hàng đợi")
    p_batch.add_argument("--product-mode", choices=["none", "shop", "affiliate", "liked", "link"], default="none")
    p_batch.add_argument("--product-url", default="", help="Link sản phẩm Shopee (khi product-mode=link)")
    p_batch.add_argument("--product-query", default="", help="Từ khóa tìm sản phẩm (khi shop/affiliate)")
    p_batch.add_argument("--item-index", type=int, default=0)
    p_batch.add_argument("--publish-mode", choices=["draft", "publish"], default="draft")
    p_batch.add_argument("--hashtags", default="", help="Hashtag chung (vd: '#shopeevideo #review')")
    p_batch.add_argument("--product-name", default="", help="Tên sản phẩm dùng cho Spintax/Filename")
    p_batch.add_argument("--caption-mode", choices=["spintax", "list", "filename"], default="spintax")
    p_batch.add_argument("--spintax", default="", help="Mẫu Spintax (vd: '{Review|Test} {ten_sp}')")
    p_batch.add_argument("--captions-file", default="", help="File JSON/TXT chứa tiêu đề riêng cho từng video do AI/Agent tạo")
    p_batch.add_argument("--delay-min", type=int, default=None, help="Thời gian nghỉ tối thiểu giữa 2 video (giây)")
    p_batch.add_argument("--delay-max", type=int, default=None, help="Thời gian nghỉ tối đa giữa 2 video (giây)")
    p_batch.set_defaults(func=cmd_batch_add)

    p_q = sub.add_parser("queue", help="Xem và quản lý hàng đợi video")
    p_q.add_argument("action", choices=["list", "delete", "retry", "clear-completed"])
    p_q.add_argument("--item-id", default=None)
    p_q.set_defaults(func=cmd_queue)

    p_run = sub.add_parser("run", help="Chạy hàng đợi hoặc chạy 1 video đơn lẻ")
    p_run.add_argument("--item-id", default=None)
    p_run.add_argument("--wait", action="store_true", help="Chờ tới khi chạy xong hoặc tạm dừng vì CAPTCHA")
    p_run.add_argument("--poll-interval", type=float, default=2.0)
    p_run.set_defaults(func=cmd_run)

    p_pause = sub.add_parser("pause", help="Tạm dừng sau khi xong video hiện tại")
    p_pause.set_defaults(func=cmd_pause)

    p_stop = sub.add_parser("stop", help="Dừng khẩn cấp hàng đợi")
    p_stop.set_defaults(func=cmd_stop)

    p_logs = sub.add_parser("logs", help="Xem nhật ký chạy mới nhất")
    p_logs.add_argument("--limit", type=int, default=40)
    p_logs.set_defaults(func=cmd_logs)

    p_pipe = sub.add_parser(
        "pipeline",
        help="Quy trình khép kín: 1 Link Shopee -> Google Flow (15s/720p) -> Tự đăng Shopee Android",
    )
    pipe_sub = p_pipe.add_subparsers(dest="pipeline_action", required=True)

    pp_init = pipe_sub.add_parser("init", help="Khởi tạo dự án từ 1 Link sản phẩm Shopee")
    pp_init.add_argument("--url", required=True, help="Link sản phẩm Shopee gốc")
    pp_init.add_argument("--name", default="", help="Tên sản phẩm (tùy chọn)")
    pp_init.add_argument("--count", type=int, default=5, help="Số lượng video dự kiến tạo bằng Google Flow")
    pp_init.add_argument("--publish-mode", choices=["draft", "publish"], default="draft")
    pp_init.set_defaults(func=cmd_pipeline)

    pp_status = pipe_sub.add_parser("status", help="Xem trạng thái 1 dự án hoặc liệt kê các dự án gần đây")
    pp_status.add_argument("--project", default="", help="Đường dẫn thư mục dự án (để trống để liệt kê)")
    pp_status.set_defaults(func=cmd_pipeline)

    pp_ext = pipe_sub.add_parser("extract-phone", help="Mở link sản phẩm trên điện thoại Android để lấy thông tin & ảnh gốc")
    pp_ext.add_argument("--project", required=True)
    pp_ext.add_argument("--serial", default=None)
    pp_ext.add_argument("--wait-seconds", type=float, default=4.5)
    pp_ext.add_argument("--shots", type=int, default=3)
    pp_ext.set_defaults(func=cmd_pipeline)

    pp_meta = pipe_sub.add_parser("save-product", help="Lưu metadata & quét ảnh đã tải vào product.json")
    pp_meta.add_argument("--project", required=True)
    pp_meta.add_argument("--product-file", default="")
    pp_meta.add_argument("--name", default="")
    pp_meta.add_argument("--category", default="")
    pp_meta.add_argument("--shop-name", default="")
    pp_meta.add_argument("--price", default="")
    pp_meta.add_argument("--commission", default="")
    pp_meta.add_argument("--rating", default="")
    pp_meta.add_argument("--sold", default="")
    pp_meta.add_argument("--liked", action="store_true", help="Đánh dấu đã thả tim (❤️) sản phẩm này để ưu tiên gắn qua tab Đã thích")
    pp_meta.add_argument("--description", default="")
    pp_meta.add_argument("--highlights", nargs="*", default=None)
    pp_meta.add_argument("--reviews", nargs="*", default=None, help="Các nhận xét thật của khách mua để đưa vào kịch bản")
    pp_meta.add_argument("--source", default="browser")
    pp_meta.set_defaults(func=cmd_pipeline)

    pp_plan = pipe_sub.add_parser("save-plan", help="Kiểm tra giới hạn 150 ký tự và lưu bộ prompt Google Flow + caption Shopee")
    pp_plan.add_argument("--project", required=True)
    pp_plan.add_argument("--plan-file", required=True)
    pp_plan.add_argument("--auto-trim", action="store_true")
    pp_plan.set_defaults(func=cmd_pipeline)

    pp_collect = pipe_sub.add_parser("collect-videos", help="Thu gom & kiểm tra ffprobe các video 15s/720p tải từ Google Flow")
    pp_collect.add_argument("--project", required=True)
    pp_collect.add_argument("--from-dir", default="", help="Thư mục Downloads chứa file vừa tải từ Google Flow")
    pp_collect.add_argument("--files", nargs="*", default=None, help="Danh sách file .mp4 cụ thể")
    pp_collect.add_argument("--since-minutes", type=float, default=120.0)
    pp_collect.add_argument("--move", action="store_true", help="Di chuyển thay vì copy file vào thư mục dự án")
    pp_collect.set_defaults(func=cmd_pipeline)

    pp_pub = pipe_sub.add_parser("publish", help="Đưa toàn bộ video của dự án vào hàng đợi gắn đúng link/Đã thích và chạy đăng Shopee")
    pp_pub.add_argument("--project", required=True)
    pp_pub.add_argument("--product-mode", choices=["link", "liked", "affiliate", "shop", "none"], default=None, help="Mặc định: 'liked' nếu đã thả tim, ngược lại 'link'")
    pp_pub.add_argument("--product-query", default="")
    pp_pub.add_argument("--item-index", type=int, default=0)
    pp_pub.add_argument("--publish-mode", choices=["draft", "publish"], default=None)
    pp_pub.add_argument("--delay-min", type=int, default=60)
    pp_pub.add_argument("--delay-max", type=int, default=180)
    pp_pub.add_argument("--include-posted", action="store_true")
    pp_pub.add_argument("--run", action="store_true", help="Bấm chạy hàng đợi trên điện thoại ngay sau khi thêm")
    pp_pub.add_argument("--wait", action="store_true", help="Chờ tới khi chạy xong hoặc tạm dừng CAPTCHA")
    pp_pub.add_argument("--poll-interval", type=float, default=2.0)
    pp_pub.set_defaults(func=cmd_pipeline)

    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:
        _print_json({"error": str(exc)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
