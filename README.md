# Shopee Video Android MCP & Control Center

Công cụ mã nguồn mở chạy local trên Windows (`FastAPI` + `adbutils` + `uiautomator2` + **MCP Server v2**) để điều khiển **điện thoại Android thật** (qua cáp USB hoặc Wi-Fi ADB), tự động đăng / lưu nháp hàng loạt video lên **Shopee Video (`com.shopee.vn`)** kèm mô tả tiếng Việt có dấu, hashtag và gắn sản phẩm (**Link 🔗**, **Đã thích ❤️**, **Shop của tôi**, **Affiliate**).

Hỗ trợ điều khiển bằng **3 cách linh hoạt**:
1. **Web UI trực quan** (`http://127.0.0.1:8000`) với màn hình trực tiếp (MJPEG + chạm/vuốt chuột + `scrcpy` 60 FPS), quét thư mục hàng loạt và quản lý hàng đợi thời gian thực qua WebSocket.
2. **MCP Server chuẩn (20 tools)** cho mọi AI Agent (**Antigravity, Claude Desktop, Claude Code, Cursor, Windsurf, OpenClaw / VPS Agent từ xa** qua STDIO, Streamable HTTP hoặc HTTPS Tunnel có Token bảo mật) — **không cần API key AI bên thứ 3**.
3. **CLI Agent-first** (`python -m app.cli ...`) & Agent Skills sẵn có trong `.agents/skills/`.

---

## Tính năng nổi bật

- **Khớp nút chính xác trên Shopee VN thật**:
  - Tự động **xóa sạch thư viện ảnh/video + MediaStore** trên điện thoại trước khi đẩy mỗi video mới (`clear_gallery_before_push`) để *Bộ sưu tập* chỉ còn đúng 1 video vừa chép.
  - Tự động **thoát sạch app Shopee và mở lại từ Trang chủ** trước mỗi video (`restart_shopee_before_each`) giúp luôn khớp 100% selector.
  - Gắn sản phẩm chuẩn bằng **biểu tượng Link 🔗** trên Shopee VN (*Nhập liên kết sản phẩm → Nhập → Chọn tất cả → Thêm(1)*), hoặc tab **Đã thích ❤️**, **Shop của tôi**, **Affiliate**.
  - 5 lớp chống ghi đè tiêu đề & kiểm tra chắc chắn đã gắn sản phẩm trước khi bấm **Đăng / Bản nháp**.
- **An toàn & Tôn trọng xác minh Shopee**:
  - Tự động phát hiện màn hình Xác nhận (CAPTCHA) của Shopee và **tạm dừng hàng đợi an toàn** để người dùng tự thao tác trực tiếp trên điện thoại (không vượt hay phá CAPTCHA).
  - Hỗ trợ khoảng nghỉ ngẫu nhiên giữa các video (`delay_between_videos_min/max`), dọn file tạm chạy nền không chặn video kế tiếp và lưu lịch sử chống đăng trùng (`data/posted_history.json`).
- **Tối ưu tốc độ cho Remote MCP Agent**:
  - `shopee_status` gộp 1 lệnh duy nhất (`GET /api/snapshot`), `shopee_screenshot` nén JPEG `540px` (~60 KB — nhẹ hơn 20–30× so với PNG), xóa hàng đợi hàng loạt 1 lệnh (`clear_all` / `clear_completed` / `clear_failed`), và tải video trực tiếp từ URL (`shopee_download_video`).

---

## 1. Cài đặt nhanh 1 chạm trên Windows

Yêu cầu: **Windows 10/11** và **Python 3.11+** (tích *Add Python to PATH*).

```powershell
git clone https://github.com/phannho1232/shopee-video-android-mcp.git
cd shopee-video-android-mcp
```

Sau đó nhấp đúp **`install.bat`** (hoặc chạy `.\setup.ps1` trong PowerShell). Script sẽ tự động:
1. Tạo môi trường ảo `.venv` và cài toàn bộ thư viện trong `requirements.txt` (bao gồm `fastapi`, `uiautomator2`, `adbutils`, `mcp`).
2. Tải **Google Android Platform-Tools (`adb.exe`)** chính chủ vào `tools\platform-tools\`.
3. Tải **scrcpy** chính chủ vào `tools\scrcpy\` để xem màn hình điện thoại 60 FPS.
4. Chạy bộ kiểm thử tự động xác nhận cài đặt sạch.

---

## 2. Bước 1 — Bật Tùy chọn nhà phát triển & Gỡ lỗi USB trên điện thoại

Thực hiện trên điện thoại Android thật:

1. Mở **Cài đặt (Settings)** → **Giới thiệu điện thoại (About phone)** → **Thông tin phần mềm (Software information)**.
2. Chạm liên tục **7 lần** vào **Số hiệu bản tạo (Build number)** cho đến khi hiện thông báo *"Bạn đã là nhà phát triển"*.
3. Quay lại **Cài đặt** → mở **Tùy chọn nhà phát triển (Developer options)**.
4. Bật **Gỡ lỗi USB (USB Debugging)**.
   - *Lưu ý đối với máy Xiaomi / Redmi / POCO (MIUI / HyperOS)*: bật thêm **USB Debugging (Security settings)** / **Gỡ lỗi USB (Cài đặt bảo mật)** để `uiautomator2` được phép chạm nút và nhập chữ.
   - *Lưu ý đối với OPPO / Realme / vivo*: bật **Disable permission monitoring** (Tắt giám sát quyền) nếu có.
5. Cắm cáp USB nối điện thoại với máy tính (chọn chế độ **MTP / File Transfer**).
6. Trên màn hình điện thoại hiện hộp thoại **Cho phép gỡ lỗi USB? (Allow USB debugging?)** → tích **Luôn cho phép từ máy tính này** → bấm **Cho phép (Allow)**.

---

## 3. Bước 2 — Kết nối Wi-Fi ADB (Không cần cắm cáp liên tục)

Đảm bảo điện thoại và máy tính **cùng mạng Wi-Fi**. Có 2 cách thực hiện trực tiếp ngay trên Web UI:

### Cách A: Chuyển từ cáp USB sang Wi-Fi TCP/IP cổng `5555` (Khuyên dùng, hỗ trợ mọi Android)
1. Cắm cáp USB và kiểm tra Web UI hiện trạng thái **Đã kết nối**.
2. Ở mục **Thiết bị Android** → nhập cổng `5555` → bấm **Bật TCP/IP 5555**.
3. Xem địa chỉ IP điện thoại (*Cài đặt → Wi-Fi → Chi tiết mạng*, ví dụ `192.168.1.50`), sau đó rút cáp USB.
4. Nhập IP điện thoại và cổng `5555` → bấm **Kết nối Wi-Fi**.

### Cách B: Ghép đôi không dây trực tiếp trên Android 11+ (`adb pair`)
1. Trên điện thoại vào **Tùy chọn nhà phát triển** → bật **Gỡ lỗi không dây (Wireless debugging)** → chọn **Ghép đôi thiết bị bằng mã ghép đôi**.
2. Trên Web UI mở mục **Ghép đôi không dây Android 11+ (`adb pair`)** → nhập IP, Cổng ghép đôi và Mã 6 số → bấm **Ghép đôi (Pair)**.
3. Nhập **IP & Cổng kết nối chính** ở màn hình *Wireless debugging* rồi bấm **Kết nối Wi-Fi**.

---

## 4. Bước 3 — Chuẩn bị ứng dụng Shopee (`com.shopee.vn`)

1. Cài đặt **Shopee** (`com.shopee.vn`) bản chính thức trên điện thoại và đăng nhập sẵn tài khoản Shop / Affiliate.
2. Mở thử tab **Live & Video** → bấm nút tạo video một lần để cấp sẵn quyền **Ảnh & Video / Camera / Micro**.
3. Đặt thời gian sáng màn hình 5–10 phút hoặc bật **Luôn bật màn hình khi sạc** trong *Tùy chọn nhà phát triển*.

---

## 5. Bước 4 — Khởi chạy Web UI & Chạy thử Lưu nháp trước khi Đăng thật

### Khởi chạy ứng dụng
Chọn 1 trong 3 cách:
- Nhấp đúp **`run.bat`**
- Hoặc chạy PowerShell:
  ```powershell
  .\start.ps1
  ```
- Hoặc chạy trực tiếp bằng Python trong `.venv`:
  ```powershell
  .\.venv\Scripts\python.exe -m app
  ```

Sau đó mở trình duyệt tại **`http://127.0.0.1:8000`**.

### Quy trình chạy thử an toàn
1. Kiểm tra bảng **1. Thiết bị Android**: trạng thái **Đã kết nối** và **UiAutomator2: Sẵn sàng**.
2. Trong mục **Cài đặt vận hành**, bật khuyến nghị:
   - **Thoát hoàn toàn app Shopee và mở lại từ Trang chủ trước mỗi video** (mặc định bật).
   - **Xóa sạch toàn bộ thư viện trên điện thoại trước khi copy video mới** *(chỉ bật nếu dùng điện thoại chuyên đăng Shopee, không chứa ảnh cá nhân!)*.
3. Tại mục **2. Thêm Video vào Hàng đợi**:
   - Chọn **🎬 Đăng 1 video** hoặc **📁 Hàng loạt theo thư mục SP**.
   - Chọn chế độ **Lưu nháp (Khuyên dùng khi test)** cho lần chạy đầu tiên.
   - Nhập **Mô tả video** & **Hashtags** (tổng ≤ 150 ký tự) và chọn chế độ gắn sản phẩm (`Link sản phẩm`, `Đã thích ❤️`, `Shop của tôi`, `Affiliate`, hoặc `Không gắn`).
   - Bấm **+ Thêm vào hàng đợi** → bấm **Chạy mục này** hoặc **▶ Chạy tất cả**.

---

## 6. Điều khiển bằng AI Agent khác qua MCP Server (`shopee-video-android`)

Dự án tích hợp sẵn **MCP Server chuẩn (`app\mcp_server.py`)** gồm **20 tools, 3 resources và 1 prompt mẫu**, cho phép **Antigravity, Claude Desktop, Claude Code, Cursor, Windsurf, OpenClaw / VPS Agent** điều khiển trực tiếp công cụ này.

- Xem hướng dẫn đầy đủ & cấu hình copy-paste tại **[MCP_README.md](MCP_README.md)** và **[mcp_config.example.json](mcp_config.example.json)**.
- **Chế độ STDIO** (AI Client cùng máy Windows): `.\.venv\Scripts\python.exe -m app.mcp_server`
- **Chế độ Streamable HTTP local**: nhấp đúp **`run_mcp_http.bat`** (`http://127.0.0.1:8766/mcp`).
- **Chế độ Remote HTTPS Tunnel có Token bảo mật** (cho AI Agent chạy trên VPS/Linux từ xa): nhấp đúp **`run_mcp_tunnel.bat`** (tự mở Cloudflare Quick Tunnel và tự động chuyển sang `localhost.run` qua OpenSSH nếu Cloudflare gặp `429`).

---

## 7. Cấu trúc thư mục & Kiểm thử tự động

```text
├── app/
│   ├── main.py              # FastAPI Web UI, REST API & WebSocket /ws
│   ├── mcp_server.py        # Standard MCP Server (STDIO + Streamable HTTP + Token Auth)
│   ├── mcp_tunnel.py        # Remote HTTPS Tunnel launcher (Cloudflare / localhost.run)
│   ├── cli.py               # Agent-first CLI
│   ├── adb/                 # USB/Wi-Fi ADB, UiAutomator2, gallery wipe & scrcpy manager
│   ├── automation/          # Shopee UI state machine & selector_engine
│   ├── batch.py             # Bulk folder scanner, deduplication & spintax
│   ├── pipeline.py          # Resumable multi-video product project helper
│   └── static/              # Web UI (HTML/CSS/JS)
├── config/
│   └── shopee_selectors.json # Editable Shopee VN UI selectors & timings
├── tests/                   # 84 automated unit, API, WebSocket & real MCP protocol tests
├── .agents/skills/          # Ready-to-use Agent Skills
├── install.bat / setup.ps1  # One-click Windows environment + ADB + scrcpy installer
├── run.bat / start.ps1      # Launch Web UI (http://127.0.0.1:8000)
├── run_mcp_http.bat         # Launch local MCP Streamable HTTP server
└── run_mcp_tunnel.bat       # Launch authenticated remote HTTPS MCP tunnel
```

### Chạy toàn bộ bộ kiểm thử (không cần cắm điện thoại)
```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

### Xử lý sự cố thường gặp
1. **Không tìm thấy nút trên giao diện Shopee (`ElementNotFoundError`)**:
   - Bấm **Chụp 1 tấm** hoặc **▶ Bật Live (Web)** để xem màn hình điện thoại, sau đó cập nhật selector trong `config\shopee_selectors.json` và bấm **Tải lại Selector** (không cần khởi động lại server).
2. **Không nhập được tiếng Việt có dấu**:
   - Bot tự thử lần lượt `set_text()` → `send_keys(clear=True)` → `send_keys(clear=False)` → dán qua `clipboard` + phím `PASTE (279)`.
3. **Shopee hiện màn hình Xác nhận (CAPTCHA)**:
   - Bot tự động dừng hàng đợi; bạn tự kéo xác nhận trực tiếp trên điện thoại (hoặc qua `scrcpy`) rồi bấm **Chạy tiếp**.

## License

[MIT](LICENSE)
