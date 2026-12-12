"""Unit, live-sync, and real STDIO protocol tests for the Shopee Video Android MCP Server."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
import requests
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

from app.config import PROJECT_ROOT, load_selector_config
from app.main import create_app
from app.mcp_server import build_streamable_http_asgi_app, create_mcp_server
from tests.fakes import FakeAdbBackend, FakeNode, FakeUiDevice, build_shopee_screens
from tests.test_api_ws import _UvicornTestServer


def _fast_cfg():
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
                    "cleanup_delay": 0.0,
                }
            )
        }
    )


def _extract_blocks(result) -> list:
    """Return content blocks from a CallToolResult, tuple, or list."""
    if hasattr(result, "content"):
        return list(result.content)
    if isinstance(result, tuple):
        return list(result[0])
    return list(result)


def _extract_json_from_tool_result(result) -> dict:
    """Extract JSON payload from mcp.server.mcpserver.MCPServer.call_tool return value."""
    if getattr(result, "is_error", False):
        raise AssertionError(f"Tool returned error: {result!r}")
    structured = getattr(result, "structured_content", None)
    if isinstance(structured, dict):
        return structured
    if isinstance(result, tuple) and len(result) == 2 and isinstance(result[1], dict):
        return result[1]
    for block in _extract_blocks(result):
        text = getattr(block, "text", None)
        if text:
            return json.loads(text)
    raise AssertionError(f"Could not extract JSON from tool result: {result!r}")


class TestShopeeMcpServerDirectAndLiveSync(unittest.IsolatedAsyncioTestCase):
    async def test_direct_tools_screenshot_batch_run_and_captcha_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "AoPhao"
            folder.mkdir()
            v1 = folder / "clip_1.mp4"
            v2 = folder / "clip_2.mp4"
            v1.write_bytes(b"video-one-bytes")
            v2.write_bytes(b"video-two-bytes")

            screens = build_shopee_screens()
            screens["product_picker"] = [
                FakeNode(text="Đã thích", next_screen="liked_list", tag="tab_liked"),
            ]
            screens["liked_list"] = [
                FakeNode(text="Thêm", tag="liked_add_0"),
                FakeNode(text="Xong", next_screen="caption_screen", tag="liked_done"),
            ]
            backend = FakeAdbBackend(
                default_serial="USB-MCP-01",
                default_device=FakeUiDevice(serial="USB-MCP-01", screens=screens),
            )
            srv = create_mcp_server(
                use_live_server=False,
                data_dir=root / "data",
                backend=backend,
                selector_config=_fast_cfg(),
                sleep_fn=lambda _: None,
            )

            tools = await srv.list_tools()
            tool_names = {t.name for t in tools}
            self.assertEqual(len(tool_names), 20)
            self.assertIn("shopee_batch_enqueue", tool_names)
            self.assertIn("shopee_clear_gallery", tool_names)
            self.assertIn("shopee_download_video", tool_names)
            self.assertIn("shopee_run_queue", tool_names)

            # Status + device controls (all-in-one snapshot includes settings, items, recent_logs)
            st = _extract_json_from_tool_result(await srv.call_tool("shopee_status", {}))
            self.assertEqual(st["mode"], "direct_local")
            self.assertEqual(st["device"]["serial"], "USB-MCP-01")
            self.assertIn("settings", st)
            self.assertIn("items", st)
            self.assertIn("recent_logs", st)

            self.assertEqual(
                _extract_json_from_tool_result(await srv.call_tool("shopee_open_app", {}))["package"],
                "com.shopee.vn",
            )
            self.assertEqual(
                _extract_json_from_tool_result(
                    await srv.call_tool("shopee_screen_control", {"action": "tap", "rx": 0.5, "ry": 0.5})
                )["status"],
                "ok",
            )
            self.assertEqual(
                _extract_json_from_tool_result(
                    await srv.call_tool("shopee_screen_control", {"action": "key", "key": "back"})
                )["keycode"],
                "4",
            )

            # Screenshot returns compact JPEG by default + native MCP ImageContent
            shot_res = await srv.call_tool("shopee_screenshot", {"return_image": True})
            shot_blocks = _extract_blocks(shot_res)
            self.assertTrue(any(getattr(b, "type", "") == "image" for b in shot_blocks))
            shot_meta = _extract_json_from_tool_result(shot_res)
            self.assertEqual(shot_meta["format"], "jpeg")
            self.assertTrue(Path(shot_meta["path"]).is_file())

            # Scan folder -> batch enqueue (liked mode) -> run queue
            scan = _extract_json_from_tool_result(
                await srv.call_tool("shopee_scan_folder", {"folder_path": str(folder)})
            )
            self.assertEqual(scan["total_found"], 2)

            enq = _extract_json_from_tool_result(
                await srv.call_tool(
                    "shopee_batch_enqueue",
                    {
                        "items": [
                            {"video_path": str(v1), "caption": "Review áo phao clip 1", "hashtags": ["#shopeevideo"]},
                            {"video_path": str(v2), "caption": "Review áo phao clip 2", "hashtags": ["#shopeevideo"]},
                        ],
                        "product_mode": "liked",
                        "item_index": 0,
                        "publish_mode": "draft",
                    },
                )
            )
            self.assertEqual(enq["added_count"], 2)
            self.assertEqual(enq["warnings"], [])

            run_out = _extract_json_from_tool_result(
                await srv.call_tool("shopee_run_queue", {"wait": True})
            )
            self.assertEqual(run_out["runner"]["completed_count"], 2)
            self.assertFalse(run_out["runner"]["captcha_paused"])

            # Clear completed
            cleared = _extract_json_from_tool_result(
                await srv.call_tool("shopee_queue_manage", {"action": "clear_completed"})
            )
            self.assertEqual(cleared["removed_completed"], 2)

            # Verify CAPTCHA auto-pause over MCP
            cap_screens = build_shopee_screens()
            cap_screens["home"] = [
                FakeNode(text="Xác nhận", tag="cap_h"),
                FakeNode(text="Kéo qua để hoàn thiện bức hình", tag="cap_p"),
            ]
            backend.ui_devices["USB-MCP-01"].screens = cap_screens
            await srv.call_tool(
                "shopee_add_video",
                {"video_path": str(v1), "caption": "Test CAPTCHA", "publish_mode": "draft"},
            )
            cap_run = _extract_json_from_tool_result(
                await srv.call_tool("shopee_run_queue", {"wait": True})
            )
            self.assertTrue(cap_run["runner"]["captcha_paused"])

    async def test_live_webui_sync_via_mcp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clip = root / "sync_clip.mp4"
            clip.write_bytes(b"sync-video-bytes")

            backend = FakeAdbBackend(default_serial="USB-SYNC-01")
            app = create_app(
                backend=backend,
                data_dir=root / "data",
                selector_config=_fast_cfg(),
                sleep_fn=lambda _: None,
            )
            http_srv = _UvicornTestServer(app)
            http_srv.start()
            try:
                mcp_srv = create_mcp_server(
                    server_url=http_srv.base_url,
                    use_live_server=True,
                    data_dir=root / "data",
                )
                st = _extract_json_from_tool_result(await mcp_srv.call_tool("shopee_status", {}))
                self.assertEqual(st["mode"], "live_webui_server")
                self.assertEqual(st["device"]["serial"], "USB-SYNC-01")

                added = _extract_json_from_tool_result(
                    await mcp_srv.call_tool(
                        "shopee_add_video",
                        {
                            "video_path": str(clip),
                            "caption": "MCP synced to Web UI",
                            "hashtags": "#shopeevideo",
                            "publish_mode": "draft",
                        },
                    )
                )
                self.assertEqual(added["item"]["caption"], "MCP synced to Web UI")

                run_out = _extract_json_from_tool_result(
                    await mcp_srv.call_tool("shopee_run_queue", {"wait": True, "poll_interval": 0.5})
                )
                self.assertEqual(run_out["mode"], "live_webui_server")
                self.assertEqual(run_out["runner"]["completed_count"], 1)

                # Bulk clear_all via single DELETE /api/queue?scope=all
                cleared_all = _extract_json_from_tool_result(
                    await mcp_srv.call_tool("shopee_queue_manage", {"action": "clear_all"})
                )
                self.assertEqual(cleared_all["removed"], 1)
            finally:
                http_srv.stop()


class TestRealStdioMcpProtocol(unittest.IsolatedAsyncioTestCase):
    async def test_real_stdio_client_handshake_tools_resources_and_batch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "ProdFolder"
            folder.mkdir()
            vid = folder / "demo_01.mp4"
            vid.write_bytes(b"real-stdio-video-bytes")
            data_dir = root / "mcp_data"

            env = os.environ.copy()
            env["PYTHONPATH"] = str(PROJECT_ROOT)
            params = StdioServerParameters(
                command=sys.executable,
                args=[
                    "-m",
                    "app.mcp_server",
                    "--no-live-server",
                    "--data-dir",
                    str(data_dir),
                ],
                env=env,
            )

            async with stdio_client(params) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    init_res = await session.initialize()
                    server_info = getattr(init_res, "server_info", None) or getattr(init_res, "serverInfo", None)
                    self.assertEqual(server_info.name, "shopee-video-android")

                    tools_res = await session.list_tools()
                    names = {t.name for t in tools_res.tools}
                    self.assertEqual(len(names), 20)
                    self.assertIn("shopee_scan_folder", names)
                    self.assertIn("shopee_clear_gallery", names)
                    self.assertIn("shopee_download_video", names)
                    self.assertIn("shopee_pipeline", names)

                    res_list = await session.list_resources()
                    uris = {str(r.uri) for r in res_list.resources}
                    self.assertIn("shopee://selectors", uris)

                    sel_content = await session.read_resource("shopee://selectors")
                    self.assertIn("com.shopee.vn", sel_content.contents[0].text)

                    prompts_res = await session.list_prompts()
                    self.assertTrue(any(p.name == "shopee_bulk_upload_workflow" for p in prompts_res.prompts))

                    # Real STDIO call_tool: scan_folder -> batch_enqueue -> queue_list
                    scan_call = await session.call_tool("shopee_scan_folder", {"folder_path": str(folder)})
                    scan_data = json.loads(scan_call.content[0].text)
                    self.assertEqual(scan_data["total_found"], 1)

                    enq_call = await session.call_tool(
                        "shopee_batch_enqueue",
                        {
                            "items": [
                                {
                                    "video_path": str(vid),
                                    "caption": "Video thêm qua STDIO MCP chuẩn",
                                    "hashtags": ["#shopeevideo", "#mcp"],
                                }
                            ],
                            "product_mode": "link",
                            "product_url": "https://shopee.vn/product/507721220/53602914900",
                            "publish_mode": "draft",
                        },
                    )
                    enq_data = json.loads(enq_call.content[0].text)
                    self.assertEqual(enq_data["added_count"], 1)

                    q_call = await session.call_tool("shopee_queue_list", {})
                    q_data = json.loads(q_call.content[0].text)
                    self.assertEqual(len(q_data["items"]), 1)
                    self.assertEqual(q_data["items"][0]["caption"], "Video thêm qua STDIO MCP chuẩn")

    async def test_remote_streamable_http_auth_host_header_and_download_video(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            backend = FakeAdbBackend(default_serial="USB-REMOTE-01")
            mcp_srv = create_mcp_server(
                use_live_server=False,
                data_dir=root / "data",
                backend=backend,
                selector_config=_fast_cfg(),
                sleep_fn=lambda _: None,
            )
            token = "test-secret-token-98765"
            asgi_app = build_streamable_http_asgi_app(
                mcp_srv,
                allow_remote_hosts=True,
                auth_token=token,
                stateless_http=True,
            )
            http_srv = _UvicornTestServer(asgi_app)
            http_srv.start()

            # Tiny local HTTP server hosting a fake mp4 file for shopee_download_video
            class _VideoHandler(BaseHTTPRequestHandler):
                def do_GET(self):
                    payload = b"fake-mp4-video-content-from-remote-agent"
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)

                def log_message(self, format, *args):
                    return

            file_srv = ThreadingHTTPServer(("127.0.0.1", 0), _VideoHandler)
            file_port = file_srv.server_address[1]
            file_thread = threading.Thread(target=file_srv.serve_forever, daemon=True)
            file_thread.start()

            try:
                # 1. /health reports auth_required=True
                h = requests.get(f"{http_srv.base_url}/health", timeout=5)
                self.assertEqual(h.status_code, 200)
                self.assertTrue(h.json()["auth_required"])

                # 2. Unauthenticated POST /mcp is rejected with 401
                init_body = {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "remote-test", "version": "1.0"},
                    },
                }
                headers_base = {
                    "Accept": "application/json, text/event-stream",
                    "Host": "demo-agent.trycloudflare.com",
                }
                unauth = requests.post(
                    f"{http_srv.base_url}/mcp",
                    json=init_body,
                    headers=headers_base,
                    timeout=5,
                )
                self.assertEqual(unauth.status_code, 401)

                # 3. Bearer token + external Host header (Cloudflare Tunnel) succeeds (no 421!)
                bearer_ok = requests.post(
                    f"{http_srv.base_url}/mcp",
                    json=init_body,
                    headers={**headers_base, "Authorization": f"Bearer {token}"},
                    timeout=5,
                )
                self.assertEqual(bearer_ok.status_code, 200)

                # 4. Query parameter ?token= also succeeds
                query_ok = requests.post(
                    f"{http_srv.base_url}/mcp?token={token}",
                    json=init_body,
                    headers=headers_base,
                    timeout=5,
                )
                self.assertEqual(query_ok.status_code, 200)

                # 5. Full official MCP Streamable HTTP client via secret path /t/<token>/mcp
                secret_url = f"{http_srv.base_url}/t/{token}/mcp"
                async with streamable_http_client(secret_url) as (read_stream, write_stream):
                    async with ClientSession(read_stream, write_stream) as session:
                        init_res = await session.initialize()
                        info = getattr(init_res, "server_info", None) or getattr(init_res, "serverInfo", None)
                        self.assertEqual(info.name, "shopee-video-android")

                        dl_call = await session.call_tool(
                            "shopee_download_video",
                            {
                                "url": f"http://127.0.0.1:{file_port}/remote_clip.mp4",
                                "enqueue": True,
                                "caption": "Video gửi từ Linux server",
                                "hashtags": ["#shopeevideo"],
                                "product_mode": "liked",
                                "publish_mode": "draft",
                            },
                        )
                        dl_data = json.loads(dl_call.content[0].text)
                        self.assertEqual(dl_data["status"], "ok")
                        self.assertTrue(Path(dl_data["video_path"]).is_file())
                        self.assertEqual(dl_data["queued"]["item"]["caption"], "Video gửi từ Linux server")
            finally:
                file_srv.shutdown()
                file_srv.server_close()
                http_srv.stop()


if __name__ == "__main__":
    unittest.main()
