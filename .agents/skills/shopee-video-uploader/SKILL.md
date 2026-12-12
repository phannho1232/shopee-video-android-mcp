---
name: shopee-video-uploader
description: >-
  Control a real Android phone via USB or Wi-Fi ADB to automatically upload and post
  Shopee Videos (com.shopee.vn), including bulk product folder scanning, writing unique
  Vietnamese captions and hashtags per video directly as the AI agent (no external AI API
  key needed), attaching Shop/Affiliate/Link products, live screen viewing (MJPEG / scrcpy),
  and safe CAPTCHA auto-pause. Use this skill whenever the user asks to post videos to
  Shopee, batch-upload a product video folder to Shopee Video, attach Shopee product links
  or cart items, inspect or mirror their connected Android phone screen, or calibrate
  Shopee UI selectors.
---

# Shopee Video Uploader (Android ADB Skill)

Use the local controller in the project root directory to control a real Android phone and batch-post videos to Shopee (`com.shopee.vn`).

> **Key design principle:** You (the AI agent) write unique, engaging Vietnamese titles, captions, and hashtags directly—no external OpenAI/Gemini API keys are used inside the tool.

## Environment & CLI Entrypoint

- **Project root**: repository root (`<PROJECT_ROOT>`)
- **Python binary**: `.\.venv\Scripts\python.exe`
- **Bundled ADB**: `.\tools\platform-tools\adb.exe`
- **Bundled scrcpy (60 FPS)**: `.\tools\scrcpy\scrcpy.exe`
- **Local Web UI**: `http://127.0.0.1:8000` (auto-synced in realtime when running)
- **CLI invocation** (run from `<PROJECT_ROOT>`):

```powershell
.\.venv\Scripts\python.exe -m app.cli <subcommand> [options]
```

## Standard Workflow: Bulk-Post a Product Folder to Shopee

Follow these steps whenever the user asks to upload a folder of videos for a product (e.g., *"đăng hết thư mục D:\Videos\SanPhamA lên Shopee, gắn link https://shopee.vn/..."*):

### 1. Check Phone Connection & Status
```powershell
.\.venv\Scripts\python.exe -m app.cli status
```
- Verify `device.state == "device"` and `device.uiautomator_ready == true`.
- If `unauthorized`, ask the user to tap **Allow USB Debugging** on the phone.
- If `disconnected`, ask the user to connect the USB cable or provide their Wi-Fi ADB `IP:port`.

### 2. Scan the Product Folder (Skip Already-Posted Videos)
```powershell
.\.venv\Scripts\python.exe -m app.cli scan-folder "<FOLDER_PATH>"
```
- Inspect the returned JSON list (`items`, `already_posted_count`, `already_queued_count`, `ready_count`).
- By default, already-posted files (matched by path or file fingerprint in `data/posted_history.json`) are flagged so you never double-post.

### 3. Author Unique Vietnamese Captions & Hashtags Directly (As the Agent)
Shopee Video caps descriptions (caption + hashtags combined) at **150 characters**.
For every eligible video from Step 2, craft a **distinct, natural Vietnamese caption + relevant hashtags** tailored to the product name/highlights and video filename:
- Vary the hook on every video (review thực tế, mở hộp, test nhanh, lên dáng, săn deal, so sánh, tip dùng...).
- Keep total length (`caption + "\n\n" + hashtags`) **<= 150 characters** so nothing gets truncated by Shopee.
- Write the generated list to a UTF-8 JSON file (e.g., `data\agent_captions.json`):

```json
[
  {
    "video_path": "D:\\Videos\\SanPhamA\\video_01.mp4",
    "title": "Áo thun A - Review chất vải",
    "caption": "Chất cotton mát mịn, mặc cả ngày không bí! Bấm giỏ hàng săn sale ngay nhé",
    "hashtags": ["#shopeevideo", "#reviewthat", "#thoitrang"]
  }
]
```

### 4. Enqueue the Batch with Product Attachment & Safe Delays
```powershell
.\.venv\Scripts\python.exe -m app.cli batch-add `
  --folder "<FOLDER_PATH>" `
  --captions-file "data\agent_captions.json" `
  --product-mode link `
  --product-url "<SHOPEE_PRODUCT_URL>" `
  --publish-mode draft `
  --delay-min 60 `
  --delay-max 180
```
- `--product-mode`: `link` (with `--product-url`), `liked` (Đã thích ❤️), `shop` (with optional `--product-query`), `affiliate` (with optional `--product-query`), or `none`.
- `--publish-mode`: default to `draft` (`Lưu nháp`) on the first run for a new product/device unless the user explicitly confirmed `publish` (`Đăng ngay`).
- For bulk runs of 2+ videos, set a safe random delay (`--delay-min 60 --delay-max 180`) to reduce Shopee verification prompts.

### 5. Run the Queue & Handle CAPTCHA Safely
```powershell
.\.venv\Scripts\python.exe -m app.cli run --wait
```
- If exit code is `2` or `runner.captcha_paused == true`:
  - **NEVER** attempt to solve, swipe, or bypass a Shopee CAPTCHA/slider verification.
  - Immediately notify the user that Shopee showed the **Xác nhận** slider puzzle and the queue paused automatically on that video.
  - Once the user confirms they solved it on the phone, run `run --wait` again to resume seamlessly from that exact video.

## Quick Helper Commands

- **Open Shopee on phone**: `.\.venv\Scripts\python.exe -m app.cli open-shopee`
- **Take phone screenshot**: `.\.venv\Scripts\python.exe -m app.cli screenshot --out data\screenshots\check.png`
- **Launch 60 FPS scrcpy mirror window**: `.\.venv\Scripts\python.exe -m app.cli scrcpy start` (stop with `scrcpy stop`)
- **View queue / logs**: `.\.venv\Scripts\python.exe -m app.cli queue list` / `.\.venv\Scripts\python.exe -m app.cli logs --limit 30`
- **Pause / emergency stop**: `.\.venv\Scripts\python.exe -m app.cli pause` / `.\.venv\Scripts\python.exe -m app.cli stop`

## Selector Calibration (If Shopee Updates UI)
- Selectors live in `config\shopee_selectors.json`.
- After editing selectors, hot-reload them without restarting the server via `POST http://127.0.0.1:8000/api/selectors/reload`.
