# Shopee Video Android — MCP Server Guide

`shopee-video-android` là một **MCP Server chuẩn (Model Context Protocol — Python SDK `mcp` v2)** cho phép **mọi AI Agent** (Antigravity, Claude Desktop, Claude Code, Cursor, Windsurf, Codex, OpenClaw hoặc hệ thống đa Agent tự xây) điều khiển trực tiếp điện thoại Android thật để quét thư mục video, tải video từ URL từ xa, tự viết caption/hashtag tiếng Việt (≤ 150 ký tự), gắn sản phẩm (**Link 🔗** / **Đã thích ❤️** / **Shop** / **Affiliate**), xem ảnh màn hình trực tiếp (JPEG gọn nhẹ ~60 KB) và đăng hoặc lưu nháp lên **Shopee Video (`com.shopee.vn`)**.

- **Đồng bộ thời gian thực với Web UI**: Nếu bạn đang mở `run.bat` (`http://127.0.0.1:8000`), mọi thao tác AI Agent gọi qua MCP sẽ hiện trực tiếp trên giao diện Web. Nếu Web UI chưa bật, MCP Server tự động điều khiển trực tiếp ADB & `data/queue.json`.
- **Hỗ trợ đầy đủ 3 chế độ kết nối**:
  - **STDIO** (mặc định — chạy trực tiếp bởi mọi AI Client cùng máy): `python -m app.mcp_server`
  - **Streamable HTTP nội bộ**: chạy `run_mcp_http.bat` → endpoint `http://127.0.0.1:8766/mcp`
  - **Remote HTTPS Tunnel có Token bảo mật** (cho AI Agent chạy trên VPS/Linux/Cloud từ xa): chạy `run_mcp_tunnel.bat` → tự mở Cloudflare Quick Tunnel (tự chuyển sang `localhost.run` qua OpenSSH nếu Cloudflare gặp 429) kèm xác thực Token bí mật (HTTP `401` cho mọi truy cập lạ).

---

## 1. Cách gắn vào các AI Agent khác nhau

*(Thay `C:\path\to\shopee-video-android-mcp` bằng đường dẫn thư mục bạn đã clone repo và chạy `install.bat`.)*

### A. Antigravity (`~/.gemini/config/mcp_config.json`), Claude Desktop (`%APPDATA%\Claude\claude_desktop_config.json`) & Cursor (`.cursor/mcp.json`)
Copy từ [mcp_config.example.json](mcp_config.example.json):

```json
{
  "mcpServers": {
    "shopee-video-android": {
      "command": "C:\\path\\to\\shopee-video-android-mcp\\.venv\\Scripts\\python.exe",
      "args": ["-m", "app.mcp_server"],
      "env": {
        "PYTHONPATH": "C:\\path\\to\\shopee-video-android-mcp",
        "SHOPEE_SERVER_URL": "http://127.0.0.1:8000"
      }
    }
  }
}
```

### B. Claude Code (CLI)
Chạy 1 lệnh trong PowerShell:

```powershell
claude mcp add shopee-video-android -e PYTHONPATH=C:\path\to\shopee-video-android-mcp -e SHOPEE_SERVER_URL=http://127.0.0.1:8000 -- C:\path\to\shopee-video-android-mcp\.venv\Scripts\python.exe -m app.mcp_server
```

### C. Kết nối nhiều Agent cùng máy Windows qua Streamable HTTP (`/mcp`)
1. Nhấp đúp `run_mcp_http.bat` (chạy tại `http://127.0.0.1:8766/mcp`).
2. Khai báo trong MCP Client:

```json
{
  "mcpServers": {
    "shopee-video-android": {
      "url": "http://127.0.0.1:8766/mcp"
    }
  }
}
```

### D. Kết nối từ AI Agent trên VPS / Linux / Cloud từ xa qua HTTPS Tunnel có Token bảo mật
Khi AI Agent chạy ở máy chủ khác (không cùng máy Windows nên không gọi được `127.0.0.1`):
1. Nhấp đúp **`run_mcp_tunnel.bat`** (hoặc chạy `python -m app.mcp_tunnel --port 8767`).
2. Script tự động:
   - Tạo và lưu **Token bí mật** tại `data\mcp_token.txt` (chặn truy cập lạ từ Internet bằng HTTP `401`).
   - Bật MCP HTTP ở chế độ `--allow-remote-hosts --stateless` (vượt chặn `Host` header của reverse proxy & chống mất session).
   - Mở **Cloudflare Quick Tunnel** (`cloudflared --protocol http2`), hoặc tự động chuyển sang **`localhost.run`** qua OpenSSH có sẵn trên Windows nếu Cloudflare giới hạn `429`.
   - Lưu thông tin kết nối tại `data\mcp_tunnel_info.json`.
3. Gửi đường dẫn 1 dòng in trên màn hình cho Agent từ xa:
   - Dạng 1 dòng (tương thích mọi MCP Client): `https://<domain>/t/<TOKEN>/mcp`
   - Hoặc dạng Header chuẩn: `https://<domain>/mcp` kèm `Authorization: Bearer <TOKEN>` (hoặc `?token=<TOKEN>`).
4. Muốn đổi Token mới, chạy: `python -m app.mcp_tunnel --rotate-token`.

---

## 2. Danh sách 20 MCP Tools, 3 Resources & 1 Prompt tích hợp

### Nhóm 1 — Điều khiển thiết bị & Màn hình Android (9 tools)
| Tool | Chức năng |
| :--- | :--- |
| `shopee_status` | **Snapshot 1 lệnh duy nhất**: trả gộp máy chủ Web UI, điện thoại (USB/Wi-Fi, UiAutomator2), danh sách hàng đợi, trạng thái runner, cài đặt, log gần nhất, `scrcpy` và đường dẫn thư mục Windows. |
| `shopee_list_devices` | Liệt kê tất cả thiết bị Android đang kết nối ADB. |
| `shopee_connect_wifi` | Kết nối điện thoại qua Wi-Fi ADB (`host`, `port`). |
| `shopee_enable_tcpip` | Bật cổng TCP/IP 5555 trên điện thoại cắm cáp USB. |
| `shopee_open_app` | Đánh thức màn hình và mở Shopee (`com.shopee.vn`). |
| `shopee_clear_gallery` | Xóa sạch toàn bộ ảnh/video cũ trong thư viện điện thoại và làm sạch Android MediaStore để khi đẩy video mới chỉ còn duy nhất 1 clip. |
| `shopee_screenshot` | Chụp màn hình điện thoại (mặc định nén **JPEG `540px` ~60 KB** siêu nhanh qua mạng, tùy chọn `image_format="png"` gốc) và trả về **ảnh trực tiếp (MCP Image)** cho AI Vision. |
| `shopee_screen_control` | Chạm (`tap`), vuốt (`swipe`) theo tỷ lệ `0.0..1.0`, hoặc bấm phím (`back`, `home`, `recents`, `enter`, `wakeup`). |
| `shopee_scrcpy` | Kiểm tra, mở hoặc đóng cửa sổ truyền màn hình mượt 60 FPS (`scrcpy`). |

### Nhóm 2 — Quét thư mục, Tải video từ xa, Hàng đợi & Gắn sản phẩm (6 tools)
| Tool | Chức năng |
| :--- | :--- |
| `shopee_scan_folder` | Quét thư mục video trên PC (bỏ trống sẽ quét `data\uploads`), tự sắp xếp tự nhiên & đánh dấu video đã đăng / đang chờ chống đăng trùng. |
| `shopee_download_video` | **Dành cho Agent chạy từ xa (Linux/VPS)**: tải video từ link `http://` hoặc `https://` về thẳng máy Windows (`data\uploads\`), kiểm tra file và tùy chọn thêm ngay vào hàng đợi (`enqueue=true`). |
| `shopee_add_video` | Thêm 1 video vào hàng đợi kèm kiểm tra giới hạn 150 ký tự và chế độ gắn SP (`none`, `shop`, `affiliate`, `liked`, `link`). |
| `shopee_batch_enqueue` | **Thêm hàng loạt video** do AI Agent tự viết tiêu đề + caption + hashtag riêng cho từng clip, gắn chung 1 sản phẩm & cấu hình nghỉ ngẫu nhiên `delay_min`–`delay_max`. |
| `shopee_queue_list` | Xem toàn bộ danh sách video trong hàng đợi, tiến độ `%`, bước hiện tại và lỗi nếu có. |
| `shopee_queue_manage` | Quản lý mục trong hàng đợi: `retry`, `update`, `delete`, hoặc xóa hàng loạt trong 1 lệnh (`clear_completed`, `clear_failed`, `clear_all`). |

### Nhóm 3 — Chạy tự động, Nhật ký, Cài đặt & Pipeline (5 tools)
| Tool | Chức năng |
| :--- | :--- |
| `shopee_run_queue` | Chạy toàn bộ hàng đợi hoặc 1 `item_id` đơn lẻ (`wait=True` hoặc `wait=False`). Tự dừng an toàn & trả về `captcha_paused: true` nếu Shopee hiện màn hình Xác nhận kéo mảnh ghép. |
| `shopee_runner_control` | Tạm dừng sau video hiện tại (`pause`) hoặc dừng khẩn cấp (`stop`). |
| `shopee_get_logs` | Đọc log hoạt động gần nhất. |
| `shopee_settings` | Đọc/cập nhật cài đặt (`delay_min`, `delay_max`, `clear_gallery_before_push`, `restart_shopee_before_each`, `pause_on_captcha`, `cleanup_remote_video`), nạp lại selector (`reload_selectors`), hoặc xóa lịch sử chống trùng (`clear_posted_history`). |
| `shopee_pipeline` | Quản lý thư mục dự án nhiều video theo từng link SP (`list`, `init`, `status`, `save_product`, `save_plan`, `collect_videos`, `probe_video`). |

### MCP Resources & Prompt
- **Resources**: `shopee://status`, `shopee://queue`, `shopee://selectors`
- **Prompt mẫu**: `shopee_bulk_upload_workflow` (hướng dẫn sẵn quy trình chuẩn cho mọi AI Agent).

---

## 3. Ví dụ câu lệnh gửi cho AI Agent sau khi gắn MCP
> *"Dùng MCP `shopee-video-android` kiểm tra `shopee_status`, quét thư mục `D:\Videos\SanPhamA`, tự viết tiêu đề & hashtag tiếng Việt khác nhau (≤ 150 ký tự) cho từng video, thêm hết vào hàng đợi gắn link `https://shopee.vn/product/...` (chế độ `link` hoặc `liked`), đặt nghỉ 60–120 giây rồi chạy lưu nháp (hoặc đăng công khai)."*
