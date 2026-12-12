---
name: shopee-flow-pipeline
description: >-
  End-to-end automated Shopee Affiliate & Video pipeline: optionally hunt high-commission
  winning products directly on Shopee Affiliate (affiliate.shopee.vn), extract HD product
  images and real buyer reviews, author 4-layer 15-second Omni 2 / 720p vertical (9:16)
  Google Flow scripts and prompts, generate videos in Google Flow Web (no extra
  post-processing), and auto-upload to Shopee Video on a connected Android phone attaching
  the exact Extra-commission shop via Liked (Đã thích ❤️) or Link mode. Use this skill
  whenever the user sends a Shopee product link, asks to hunt affiliate products and make
  Google Flow videos, or asks to run the full Affiliate → Google Flow → Shopee Video workflow.
---

# Shopee Affiliate → Google Flow (15s / Omni 2 / 720p) → Android Shopee Pipeline

Run the full automated workflow starting from **either** a Shopee Affiliate hunt (`affiliate.shopee.vn`) **or** a direct Shopee product URL, using Google Flow Web (`https://labs.google/fx/tools/flow`) + the local Android controller in this repository (`<PROJECT_ROOT>`).

> **Locked-in operating rules:**
> - **Video Engine**: Google Flow Web (`labs.google/fx/tools/flow`) using the user's Google AI Pro / Ultra credits.
> - **Video Spec**: **15 seconds**, **Omni 2** (or highest 15s model available in Flow), **720p**, **9:16 vertical** — **NO FFmpeg re-editing/post-processing**; only `ffprobe` sanity check before uploading to Shopee.
> - **Prompt Quality**: ALWAYS read [references/prompt_playbook.md](./references/prompt_playbook.md) before authoring `plan_input.json` so every clip follows the 4-layer Vietnam UGC + 3-beat 15s + Shopee Safe-Zone + Visual Lock standard.
> - **Zero External AI API Keys**: You (the AI agent) write all prompts, scripts, and ≤ 150-char Shopee captions directly.
> - **Auth & CAPTCHA Safety**: NEVER bypass Google sign-in, Shopee login, 2FA, or slider CAPTCHAs. Pause cleanly and ask the user to complete verification directly in the visible browser or on the phone.

## CLI Prefix

Always run commands from the repository root (`<PROJECT_ROOT>`):

```powershell
.\.venv\Scripts\python.exe -m app.cli <args>
```

## Full 6-Stage Procedure

### Stage 0 (Optional): Auto-Hunt Winning Products on Shopee Affiliate (`affiliate.shopee.vn`)
Run this stage when the user did NOT give a specific product link and asked to auto-select products from Shopee Affiliate:
1. First inspect past projects to avoid duplicate products:
   ```powershell
   .\.venv\Scripts\python.exe -m app.cli pipeline status
   ```
2. Open `https://affiliate.shopee.vn` in the browser (if not logged in, pause and ask the user to sign in once in the visible browser pane).
3. Browse **Hoa hồng Xtra / Sản phẩm bán chạy / Offer** filtering by user criteria (defaults if unspecified: **Hoa hồng ≥ 10%**, **Giá 50.000₫–350.000₫**, **Đánh giá ≥ 4.8★**, lượt bán tốt, ảnh sản phẩm rõ nét, chưa có trong `pipeline status`).
4. **Credit-Protection Gate**:
   - **Semi-Auto (DEFAULT)**: Present a compact table of **Top 3–5 candidates** (Tên SP, Shop, Giá, % Hoa hồng, Lượt bán, 2 góc video đề xuất) and wait for the user to approve which product(s) to spend Google Flow credits on (e.g. *"Chạy SP 1"*).
   - **Full-Auto**: Only proceed without confirmation when the user explicitly instructed full-auto selection (with clear product count limit, e.g. *"tự chọn 1 SP ngon nhất rồi làm luôn"*).
5. **Exact Extra-Commission Shop Lock**: Open the approved product page on `shopee.vn` (exact shop from Affiliate) and click **Thả tim (❤️ / Yêu thích)** so it jumps to **position #0** in Shopee's **`Đã thích`** tab — guaranteeing 100% accurate attachment to that exact high-commission shop!

### Stage 1: Initialize Resumable Project Folder
```powershell
.\.venv\Scripts\python.exe -m app.cli pipeline init `
  --url "<SHOPEE_PRODUCT_URL>" `
  --name "<PRODUCT_NAME>" `
  --count <N_VIDEOS> `
  --publish-mode draft
```
- Saves checkpoint state in `data\projects\<YYYYMMDD>_<slug>\state.json`.

### Stage 2: Extract Product HD Images & Real Buyer Review Insights
1. **Option A — Browser (Preferred)**:
   - From the open Shopee product page, download **3–5 crisp HD product images** (front, close-up material, in-use/lifestyle, color variants) into `<project_dir>\images\`.
   - Also extract **3–5 genuine 5★ buyer reviews** (exact Vietnamese words buyers praise — e.g., *"vải mát lắm"*, *"gấp gọn mang đi làm tiện cực"*) for hyper-authentic UGC scripts.
   - Persist metadata (pass `--liked` if you liked the product ❤️ in Stage 0):
     ```powershell
     .\.venv\Scripts\python.exe -m app.cli pipeline save-product `
       --project "<project_dir>" `
       --name "<NAME>" --category "<CATEGORY>" --shop-name "<SHOP>" `
       --price "<PRICE>" --commission "<COMMISSION%>" --rating "<RATING>" --sold "<SOLD>" `
       --liked `
       --highlights "<POINT 1>" "<POINT 2>" `
       --reviews "<BUYER QUOTE 1>" "<BUYER QUOTE 2>" `
       --source browser
     ```
2. **Option B — Connected Android Phone (Fallback if Shopee Web blocks/asks login)**:
   ```powershell
   .\.venv\Scripts\python.exe -m app.cli pipeline extract-phone `
     --project "<project_dir>" --shots 3
   ```

### Stage 3: Author 4-Layer 15s / Omni 2 / 720p Prompts & Shopee Captions
1. **Read [references/prompt_playbook.md](./references/prompt_playbook.md)** and inspect the downloaded images in `<project_dir>\images\` via `read_file`.
2. Build `<project_dir>\plan_input.json` applying all 4 layers:
   - Distinct angle per video from the Anti-Duplicate Angle Matrix.
   - Multi-beat 15-second timeline (`0–3s Hook`, `3–10s Demo & Proof`, `10–15s Hero Payoff`) honoring **Shopee Safe-Zone**.
   - English technical cinematography + **Visual Lock** to reference images + **No on-screen AI text** + Vietnamese spoken voiceover in quotes (or ASMR/ambient per user preference).
   - Unique Vietnamese Shopee caption + 3–4 hashtags (**total ≤ 150 chars**).
3. Validate & save:
   ```powershell
   .\.venv\Scripts\python.exe -m app.cli pipeline save-plan `
     --project "<project_dir>" `
     --plan-file "<project_dir>\plan_input.json"
   ```

### Stage 4: Generate 15s / Omni 2 / 720p Videos in Google Flow Web & Verify
1. Open `https://labs.google/fx/tools/flow` (pause if Google sign-in is needed so the user signs in directly).
2. Create a new Flow project, upload product reference image(s) from `<project_dir>\images\` (stage to `<Artifact Dir>/browser_sandbox/uploads/` when using the browser subagent).
3. Configure **Thành phần (Ingredients)** (or **Khung hình / Frames**), **Portrait 9:16**, **Omni 1.2 Flash — 15 giây — 720p — x1** (60 credits/video), with the prompt-rewriter toggle **OFF** so the exact 4-layer prompt & Vietnamese dialogue are preserved. Note: if the built-in browser sandbox blocks programmatic file upload on `flow.google.com`, stage all clean cropped product photos into `data\flow_upload_ready\` and ask the user once to select all files via **`Tải nội dung nghe nhìn lên`**, then run the entire batch automatically.
4. Submit each prompt in `prompts.json`, wait for renders, download each `.mp4` at **720p**.
5. Collect & verify all downloaded files with `ffprobe` (zero re-encoding, auto-builds 1-to-1 `captions.json`):
   ```powershell
   .\.venv\Scripts\python.exe -m app.cli pipeline collect-videos `
     --project "<project_dir>" `
     --from-dir "$env:USERPROFILE\Downloads" `
     --since-minutes 90
   ```

### Stage 5: Auto-Post to Shopee Video on Android (Exact High-Commission Shop)
1. Check phone readiness:
   ```powershell
   .\.venv\Scripts\python.exe -m app.cli status
   ```
2. Enqueue & run on the connected Android phone:
   - If the product was liked (❤️), `pipeline publish` automatically selects **`--product-mode liked` (`item_index=0`)** to attach the exact Extra-commission shop via Shopee's **`Đã thích`** tab! Otherwise it uses `--product-mode link` with the exact original Shopee URL.
   ```powershell
   .\.venv\Scripts\python.exe -m app.cli pipeline publish `
     --project "<project_dir>" `
     --publish-mode draft `
     --delay-min 60 `
     --delay-max 180 `
     --run --wait
   ```
   - Default to `--publish-mode draft` unless the user explicitly requested `--publish-mode publish`.
   - If exit code is `2` (`captcha_paused: true`), STOP immediately and notify the user to complete the Shopee slider puzzle on the phone, then resume with `python -m app.cli run --wait`.
