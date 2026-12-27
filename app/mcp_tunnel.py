"""One-click remote MCP tunnel launcher (Streamable HTTP + Auth Token + HTTPS Tunnel).

Exposes the local Shopee Video Android MCP server safely to remote AI agents (e.g. agents
running on a separate Linux VPS or cloud host) over HTTPS with mandatory secret-token auth.

Providers (`--provider auto`, default):
  1. Cloudflare Quick Tunnel (`cloudflared`, tries http2) — fast fail on HTTP 429 rate-limit.
  2. Automatic fallback to `localhost.run` over built-in Windows OpenSSH (`ssh.exe`) — zero
     install, zero account, instant HTTPS (`https://<id>.lhr.life`) when Cloudflare 429s.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

from app.config import DEFAULT_DATA_DIR, PROJECT_ROOT

CLOUDFLARED_CANDIDATES = [
    Path(r"C:\Program Files (x86)\cloudflared\cloudflared.exe"),
    Path(r"C:\Program Files\cloudflared\cloudflared.exe"),
    PROJECT_ROOT / "tools" / "cloudflared" / "cloudflared.exe",
]

TRYCLOUDFLARE_RE = re.compile(r"https://(?!api\.)[a-zA-Z0-9-]+\.trycloudflare\.com")
LHR_URL_RE = re.compile(r"https://[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*\.lhr\.life")


def find_cloudflared() -> Path | None:
    found = shutil.which("cloudflared")
    if found:
        return Path(found)
    for candidate in CLOUDFLARED_CANDIDATES:
        if candidate.is_file():
            return candidate
    return None


def find_ssh() -> Path | None:
    found = shutil.which("ssh")
    if found:
        return Path(found)
    win_ssh = Path(r"C:\Windows\System32\OpenSSH\ssh.exe")
    if win_ssh.is_file():
        return win_ssh
    return None


def load_or_create_token(data_dir: Path, *, explicit_token: str = "", rotate: bool = False) -> str:
    if explicit_token.strip():
        return explicit_token.strip()
    token_file = data_dir / "mcp_token.txt"
    data_dir.mkdir(parents=True, exist_ok=True)
    if not rotate and token_file.is_file():
        existing = token_file.read_text(encoding="utf-8").strip()
        if len(existing) >= 16:
            return existing
    token = secrets.token_urlsafe(24)
    token_file.write_text(token + "\n", encoding="utf-8")
    return token


def wait_for_local_health(port: int, timeout_s: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout_s
    url = f"http://127.0.0.1:{port}/health"
    while time.monotonic() < deadline:
        try:
            resp = requests.get(url, timeout=1.5)
            if resp.status_code == 200:
                return True
        except Exception:
            pass
        time.sleep(0.25)
    return False


def pick_available_port(preferred_port: int, max_tries: int = 20) -> int:
    for offset in range(max_tries):
        candidate = preferred_port + offset
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", candidate))
                return candidate
            except OSError:
                continue
    raise RuntimeError(f"Không tìm thấy cổng trống từ {preferred_port} đến {preferred_port + max_tries - 1}.")


def _terminate_proc(proc: subprocess.Popen | None) -> None:
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=4)
        except Exception:
            proc.kill()


def _start_cloudflare_tunnel(
    listen_port: int,
    timeout_s: float = 18.0,
) -> tuple[subprocess.Popen[str] | None, str | None, str]:
    """Start Cloudflare Quick Tunnel; fails fast if cloudflared exits (e.g. HTTP 429)."""
    cloudflared = find_cloudflared()
    if cloudflared is None:
        return None, None, "Không tìm thấy cloudflared.exe."

    print(f"[mcp-tunnel] Đang thử mở Cloudflare Quick Tunnel ({cloudflared}) ...", flush=True)
    cmd = [
        str(cloudflared),
        "tunnel",
        "--url",
        f"http://127.0.0.1:{listen_port}",
        "--no-autoupdate",
        "--protocol",
        "http2",
    ]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )

    url_holder: list[str] = []
    error_lines: list[str] = []
    done_event = threading.Event()

    def _pump() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            stripped = line.strip()
            if not stripped:
                continue
            m = TRYCLOUDFLARE_RE.search(stripped)
            if m and not url_holder:
                url_holder.append(m.group(0))
                done_event.set()
            elif any(k in stripped.lower() for k in ("failed", "429", "error", "err ", "refused", "timeout")):
                error_lines.append(stripped)
        done_event.set()

    threading.Thread(target=_pump, daemon=True).start()
    done_event.wait(timeout=timeout_s)

    if url_holder:
        return proc, url_holder[0].rstrip("/"), ""

    _terminate_proc(proc)
    reason = error_lines[-1] if error_lines else f"Hết thời gian chờ ({int(timeout_s)}s) không nhận được URL trycloudflare.com."
    return None, None, reason


def _start_localhost_run_tunnel(
    listen_port: int,
    timeout_s: float = 20.0,
) -> tuple[subprocess.Popen[str] | None, str | None, str]:
    """Start zero-install HTTPS tunnel via `localhost.run` using built-in Windows OpenSSH."""
    ssh_exe = find_ssh()
    if ssh_exe is None:
        return None, None, "Không tìm thấy ssh.exe trên Windows."

    print(f"[mcp-tunnel] Đang mở HTTPS Tunnel dự phòng qua localhost.run ({ssh_exe}) ...", flush=True)
    null_known = "NUL" if os.name == "nt" else "/dev/null"
    cmd = [
        str(ssh_exe),
        "-o", "StrictHostKeyChecking=no",
        "-o", f"UserKnownHostsFile={null_known}",
        "-o", "BatchMode=yes",
        "-o", "ServerAliveInterval=30",
        "-o", "ServerAliveCountMax=3",
        "-o", "ExitOnForwardFailure=yes",
        "-R", f"80:127.0.0.1:{listen_port}",
        "nokey@localhost.run",
        "--", "--output", "json",
    ]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )

    url_holder: list[str] = []
    error_lines: list[str] = []
    done_event = threading.Event()

    def _pump() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            stripped = line.strip()
            if not stripped:
                continue
            if not url_holder:
                if stripped.startswith("{"):
                    try:
                        payload = json.loads(stripped)
                        if payload.get("type") == "run.localhost.tunnel.registered":
                            addr = (payload.get("data") or {}).get("address") or payload.get("subject") or ""
                            if addr and "." in addr:
                                url_holder.append(f"https://{addr.strip().lstrip('https://').lstrip('http://')}")
                                done_event.set()
                                continue
                    except Exception:
                        pass
                m = LHR_URL_RE.search(stripped)
                if m:
                    url_holder.append(m.group(0))
                    done_event.set()
                    continue
                if any(k in stripped.lower() for k in ("denied", "failed", "refused", "error", "timed out")):
                    error_lines.append(stripped)
        done_event.set()

    threading.Thread(target=_pump, daemon=True).start()
    done_event.wait(timeout=timeout_s)

    if url_holder:
        return proc, url_holder[0].rstrip("/"), ""

    _terminate_proc(proc)
    reason = error_lines[-1] if error_lines else f"Hết thời gian chờ ({int(timeout_s)}s) kết nối localhost.run."
    return None, None, reason


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.mcp_tunnel",
        description="Start Shopee Video MCP HTTP server behind an authenticated HTTPS tunnel.",
    )
    parser.add_argument("--port", type=int, default=int(os.environ.get("SHOPEE_MCP_TUNNEL_PORT", "8767")))
    parser.add_argument("--server-url", default=os.environ.get("SHOPEE_SERVER_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--data-dir", default=os.environ.get("SHOPEE_DATA_DIR", str(DEFAULT_DATA_DIR)))
    parser.add_argument("--token", default=os.environ.get("SHOPEE_MCP_TOKEN", ""))
    parser.add_argument("--rotate-token", action="store_true", help="Generate a brand-new secret token.")
    parser.add_argument(
        "--provider",
        choices=["auto", "cloudflare", "localhost.run"],
        default=os.environ.get("SHOPEE_MCP_TUNNEL_PROVIDER", "auto"),
        help="Tunnel provider: 'auto' (Cloudflare first, auto-fallback to localhost.run on 429), 'cloudflare', or 'localhost.run'.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    data_dir = Path(args.data_dir).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)

    token = load_or_create_token(data_dir, explicit_token=args.token, rotate=args.rotate_token)
    info_path = data_dir / "mcp_tunnel_info.json"
    listen_port = pick_available_port(args.port)
    if listen_port != args.port:
        print(f"[mcp-tunnel] Cổng {args.port} đang bận, tự động chuyển sang cổng {listen_port}.", flush=True)

    env = os.environ.copy()
    env["PYTHONPATH"] = str(PROJECT_ROOT)
    env["SHOPEE_SERVER_URL"] = args.server_url

    mcp_cmd = [
        sys.executable,
        "-m",
        "app.mcp_server",
        "--transport",
        "streamable-http",
        "--host",
        "127.0.0.1",
        "--port",
        str(listen_port),
        "--server-url",
        args.server_url,
        "--data-dir",
        str(data_dir),
        "--allow-remote-hosts",
        "--stateless",
        "--auth-token",
        token,
    ]
    print(f"[mcp-tunnel] Đang khởi động Shopee MCP HTTP Server tại 127.0.0.1:{listen_port} ...", flush=True)
    mcp_proc = subprocess.Popen(mcp_cmd, cwd=str(PROJECT_ROOT), env=env)

    tunnel_proc: subprocess.Popen[str] | None = None
    try:
        if not wait_for_local_health(listen_port, timeout_s=20.0):
            print("[mcp-tunnel] LỖI: MCP HTTP Server không phản hồi /health.", file=sys.stderr, flush=True)
            return 1

        public_base: str | None = None
        active_provider = ""

        if args.provider in ("auto", "cloudflare"):
            tunnel_proc, public_base, cf_err = _start_cloudflare_tunnel(listen_port)
            if public_base:
                active_provider = "cloudflare"
            else:
                print(f"[mcp-tunnel] Cloudflare Quick Tunnel không tạo được ({cf_err}).", flush=True)
                if args.provider == "cloudflare":
                    return 1

        if not public_base and args.provider in ("auto", "localhost.run"):
            tunnel_proc, public_base, lhr_err = _start_localhost_run_tunnel(listen_port)
            if public_base:
                active_provider = "localhost.run"
            else:
                print(f"[mcp-tunnel] LỖI localhost.run: {lhr_err}", file=sys.stderr, flush=True)
                return 1

        assert public_base is not None and tunnel_proc is not None
        info = {
            "provider": active_provider,
            "public_base_url": public_base,
            "mcp_url_recommended": f"{public_base}/t/{token}/mcp",
            "mcp_url_query": f"{public_base}/mcp?token={token}",
            "mcp_url_bearer": f"{public_base}/mcp",
            "auth_token": token,
            "local_port": listen_port,
            "webui_server_url": args.server_url,
            "started_at": datetime.now(timezone.utc).isoformat(),
        }
        info_path.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")

        print("", flush=True)
        print("=" * 78, flush=True)
        print(f"  SHOPEE VIDEO ANDROID MCP — REMOTE HTTPS TUNNEL READY ({active_provider})", flush=True)
        print("=" * 78, flush=True)
        print("  [Khuyên dùng - 1 dòng URL cho mọi Agent]:", flush=True)
        print(f"    {info['mcp_url_recommended']}", flush=True)
        print("", flush=True)
        print("  [Hoặc URL + Header Authorization: Bearer]:", flush=True)
        print(f"    URL   : {info['mcp_url_bearer']}", flush=True)
        print(f"    Token : {token}", flush=True)
        print("", flush=True)
        print(f"  Đã lưu thông tin kết nối tại: {info_path}", flush=True)
        print("  LƯU Ý BẢO MẬT: Giữ bí mật URL/Token này. Đóng cửa sổ này để tắt tunnel.", flush=True)
        print("=" * 78, flush=True)
        print("", flush=True)

        # Keep running while both child processes are alive
        while True:
            if mcp_proc.poll() is not None:
                print(f"[mcp-tunnel] MCP Server đã dừng (code={mcp_proc.returncode}).", file=sys.stderr, flush=True)
                return mcp_proc.returncode or 1
            if tunnel_proc.poll() is not None:
                print(
                    f"[mcp-tunnel] Tunnel ({active_provider}) đã ngắt (code={tunnel_proc.returncode}).",
                    file=sys.stderr,
                    flush=True,
                )
                return tunnel_proc.returncode or 1
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n[mcp-tunnel] Đang tắt HTTPS Tunnel & MCP Server...", flush=True)
        return 0
    finally:
        _terminate_proc(tunnel_proc)
        _terminate_proc(mcp_proc)


if __name__ == "__main__":
    signal.signal(signal.SIGINT, signal.default_int_handler)
    raise SystemExit(main())
