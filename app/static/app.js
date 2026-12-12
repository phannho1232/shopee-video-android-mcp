"use strict";

(function () {
  const state = {
    device: null,
    devices: [],
    items: [],
    runner: {
      is_running: false,
      is_paused: false,
      captcha_paused: false,
      captcha_message: "",
      active_item_id: null,
      total_count: 0,
      pending_count: 0,
      completed_count: 0,
      failed_count: 0,
    },
    logs: [],
    settings: null,
    sourceTab: "single",
    uploadedVideo: null,
    batchItems: [],
    liveStreamActive: false,
    scrcpyStatus: { installed: false, running: false },
    pointerDown: null,
    ws: null,
    reconnectTimer: null,
  };

  const els = {
    wsBadge: document.getElementById("wsBadge"),
    runnerBadge: document.getElementById("runnerBadge"),
    toastContainer: document.getElementById("toastContainer"),

    deviceStateBadge: document.getElementById("deviceStateBadge"),
    refreshDeviceBtn: document.getElementById("refreshDeviceBtn"),
    deviceSelect: document.getElementById("deviceSelect"),
    usePreferredBtn: document.getElementById("usePreferredBtn"),
    metaSerial: document.getElementById("metaSerial"),
    metaTransport: document.getElementById("metaTransport"),
    metaModel: document.getElementById("metaModel"),
    metaAndroid: document.getElementById("metaAndroid"),
    metaResolution: document.getElementById("metaResolution"),
    metaPackage: document.getElementById("metaPackage"),
    metaU2: document.getElementById("metaU2"),

    wifiHost: document.getElementById("wifiHost"),
    wifiPort: document.getElementById("wifiPort"),
    connectWifiBtn: document.getElementById("connectWifiBtn"),
    disconnectWifiBtn: document.getElementById("disconnectWifiBtn"),
    enableTcpipBtn: document.getElementById("enableTcpipBtn"),

    pairHost: document.getElementById("pairHost"),
    pairPort: document.getElementById("pairPort"),
    pairCode: document.getElementById("pairCode"),
    pairWifiBtn: document.getElementById("pairWifiBtn"),

    liveStatusPill: document.getElementById("liveStatusPill"),
    toggleLiveBtn: document.getElementById("toggleLiveBtn"),
    screenshotBtn: document.getElementById("screenshotBtn"),
    scrcpyBtn: document.getElementById("scrcpyBtn"),
    openShopeeBtn: document.getElementById("openShopeeBtn"),
    clearGalleryBtn: document.getElementById("clearGalleryBtn"),
    deviceKeyButtons: document.querySelectorAll("[data-device-key]"),
    screenshotBox: document.getElementById("screenshotBox"),
    screenshotImg: document.getElementById("screenshotImg"),
    screenshotPlaceholder: document.getElementById("screenshotPlaceholder"),
    screenshotTime: document.getElementById("screenshotTime"),

    settingsForm: document.getElementById("settingsForm"),
    settingCleanup: document.getElementById("settingCleanup"),
    settingClearGallery: document.getElementById("settingClearGallery"),
    settingRestartShopee: document.getElementById("settingRestartShopee"),
    settingFallback: document.getElementById("settingFallback"),
    settingPauseCaptcha: document.getElementById("settingPauseCaptcha"),
    settingDelayMin: document.getElementById("settingDelayMin"),
    settingDelayMax: document.getElementById("settingDelayMax"),
    settingPreferredSerial: document.getElementById("settingPreferredSerial"),
    reloadSelectorsBtn: document.getElementById("reloadSelectorsBtn"),
    clearHistoryBtn: document.getElementById("clearHistoryBtn"),
    postedHistoryCount: document.getElementById("postedHistoryCount"),

    formHeading: document.getElementById("formHeading"),
    cancelEditBtn: document.getElementById("cancelEditBtn"),
    videoForm: document.getElementById("videoForm"),
    editItemId: document.getElementById("editItemId"),
    videoSourceSection: document.getElementById("videoSourceSection"),
    tabButtons: document.querySelectorAll("[data-source-tab]"),
    singleVideoPane: document.getElementById("singleVideoPane"),
    pickVideoFileBtn: document.getElementById("pickVideoFileBtn"),
    folderBatchPane: document.getElementById("folderBatchPane"),
    dropZone: document.getElementById("dropZone"),
    dropZoneText: document.getElementById("dropZoneText"),
    videoFileInput: document.getElementById("videoFileInput"),
    uploadedFileInfo: document.getElementById("uploadedFileInfo"),
    localVideoPath: document.getElementById("localVideoPath"),

    batchFolderPath: document.getElementById("batchFolderPath"),
    pickFolderBtn: document.getElementById("pickFolderBtn"),
    batchRecursive: document.getElementById("batchRecursive"),
    batchSkipPosted: document.getElementById("batchSkipPosted"),
    batchProductName: document.getElementById("batchProductName"),
    batchCaptionMode: document.getElementById("batchCaptionMode"),
    batchSpintaxGroup: document.getElementById("batchSpintaxGroup"),
    batchSpintaxTemplate: document.getElementById("batchSpintaxTemplate"),
    batchListGroup: document.getElementById("batchListGroup"),
    batchCaptionList: document.getElementById("batchCaptionList"),
    scanFolderBtn: document.getElementById("scanFolderBtn"),
    batchScanSummary: document.getElementById("batchScanSummary"),
    batchPreviewWrap: document.getElementById("batchPreviewWrap"),
    batchSelectAll: document.getElementById("batchSelectAll"),
    batchPreviewList: document.getElementById("batchPreviewList"),

    singleTitleGroup: document.getElementById("singleTitleGroup"),
    singleCaptionGroup: document.getElementById("singleCaptionGroup"),
    singleCaptionCount: document.getElementById("singleCaptionCount"),
    videoTitle: document.getElementById("videoTitle"),
    publishMode: document.getElementById("publishMode"),
    videoCaption: document.getElementById("videoCaption"),
    videoHashtags: document.getElementById("videoHashtags"),
    productMode: document.getElementById("productMode"),
    productQueryGroup: document.getElementById("productQueryGroup"),
    productQuery: document.getElementById("productQuery"),
    productUrlGroup: document.getElementById("productUrlGroup"),
    productUrl: document.getElementById("productUrl"),
    productIndexGroup: document.getElementById("productIndexGroup"),
    productItemIndex: document.getElementById("productItemIndex"),
    submitVideoBtn: document.getElementById("submitVideoBtn"),
    enqueueBatchBtn: document.getElementById("enqueueBatchBtn"),

    queueCounters: document.getElementById("queueCounters"),
    startAllBtn: document.getElementById("startAllBtn"),
    pauseRunnerBtn: document.getElementById("pauseRunnerBtn"),
    stopRunnerBtn: document.getElementById("stopRunnerBtn"),
    captchaBanner: document.getElementById("captchaBanner"),
    captchaBannerText: document.getElementById("captchaBannerText"),
    captchaScrcpyBtn: document.getElementById("captchaScrcpyBtn"),
    captchaResumeBtn: document.getElementById("captchaResumeBtn"),
    queueList: document.getElementById("queueList"),

    logFeed: document.getElementById("logFeed"),
    autoScrollLogs: document.getElementById("autoScrollLogs"),
    clearLogsBtn: document.getElementById("clearLogsBtn"),
  };

  function showToast(message, type = "info") {
    const toast = document.createElement("div");
    toast.className = `toast ${type === "error" ? "toast-error" : type === "success" ? "toast-success" : ""}`;
    toast.textContent = message;
    els.toastContainer.appendChild(toast);
    setTimeout(() => toast.remove(), 4500);
  }

  async function apiFetch(url, options = {}) {
    const resp = await fetch(url, options);
    const contentType = resp.headers.get("content-type") || "";
    let data = null;
    if (contentType.includes("application/json")) {
      data = await resp.json();
    }
    if (!resp.ok) {
      const detail = (data && (data.detail || data.message)) || `Lỗi HTTP ${resp.status}`;
      throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
    }
    return data;
  }

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function formatBytes(bytes) {
    const b = Number(bytes || 0);
    if (b >= 1024 * 1024) return `${(b / (1024 * 1024)).toFixed(1)} MB`;
    if (b >= 1024) return `${(b / 1024).toFixed(0)} KB`;
    return `${b} B`;
  }

  function computeFullCaptionLength(caption, hashtagsRaw) {
    const cleanCap = (caption || "").trim();
    const tags = (hashtagsRaw || "")
      .split(/[\s,]+/)
      .map((t) => t.trim().replace(/^#+/, ""))
      .filter(Boolean)
      .map((t) => `#${t}`);
    const tagStr = tags.join(" ");
    if (cleanCap && tagStr) return cleanCap.length + 2 + tagStr.length;
    return cleanCap.length + tagStr.length;
  }

  function updateSingleCaptionCounter() {
    const len = computeFullCaptionLength(els.videoCaption.value, els.videoHashtags.value);
    els.singleCaptionCount.textContent = `${len} / 150 ký tự (gồm hashtag)`;
    els.singleCaptionCount.classList.toggle("char-over", len > 150);
  }

  function deviceStateMeta(connState) {
    switch (connState) {
      case "device":
        return { text: "Đã kết nối", cls: "badge-device" };
      case "unauthorized":
        return { text: "Chưa cấp quyền", cls: "badge-unauthorized" };
      case "offline":
        return { text: "Offline", cls: "badge-offline" };
      default:
        return { text: "Mất kết nối", cls: "badge-disconnected" };
    }
  }

  function renderDevice() {
    const dev = state.device || { state: "disconnected" };
    const badge = deviceStateMeta(dev.state);
    els.deviceStateBadge.textContent = badge.text;
    els.deviceStateBadge.className = `badge ${badge.cls}`;

    els.metaSerial.textContent = dev.serial || "—";
    els.metaTransport.textContent =
      dev.transport === "wifi" ? "Wi-Fi ADB" : dev.transport === "usb" ? "Cáp USB" : "—";
    els.metaModel.textContent = dev.model || "—";
    els.metaAndroid.textContent = dev.android_version || "—";
    els.metaResolution.textContent =
      dev.screen_width && dev.screen_height ? `${dev.screen_width} × ${dev.screen_height}` : "—";
    els.metaPackage.textContent = dev.active_package || "—";
    els.metaU2.textContent = dev.state === "device" ? (dev.uiautomator_ready ? "Sẵn sàng" : "Chưa sẵn sàng") : "—";

    const currentSelection = dev.serial || "";
    els.deviceSelect.innerHTML = "";
    if (!state.devices || state.devices.length === 0) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "-- Chưa phát hiện thiết bị --";
      els.deviceSelect.appendChild(opt);
    } else {
      state.devices.forEach((d) => {
        const opt = document.createElement("option");
        opt.value = d.serial;
        const st = deviceStateMeta(d.state).text;
        const tp = d.transport === "wifi" ? "Wi-Fi" : "USB";
        opt.textContent = `${d.serial} (${tp} • ${st})`;
        if (d.serial === currentSelection) opt.selected = true;
        els.deviceSelect.appendChild(opt);
      });
    }
  }

  function renderScrcpyButton() {
    const st = state.scrcpyStatus || {};
    if (!st.installed) {
      els.scrcpyBtn.textContent = "📺 scrcpy (chưa cài)";
      els.scrcpyBtn.disabled = true;
      return;
    }
    els.scrcpyBtn.disabled = false;
    if (st.running) {
      els.scrcpyBtn.textContent = "⏹ Đóng scrcpy";
      els.scrcpyBtn.className = "btn btn-danger btn-sm";
    } else {
      els.scrcpyBtn.textContent = "📺 Mở scrcpy (60 FPS)";
      els.scrcpyBtn.className = "btn btn-secondary btn-sm";
    }
  }

  function renderRunner() {
    const r = state.runner || {};
    if (r.captcha_paused) {
      els.runnerBadge.textContent = "Hàng đợi: Chờ kéo Xác nhận (CAPTCHA)";
      els.runnerBadge.className = "pill pill-danger";
      els.captchaBanner.hidden = false;
      els.captchaBannerText.textContent =
        r.captcha_message ||
        "Vui lòng tự kéo xác nhận trực tiếp trên điện thoại (hoặc mở scrcpy), sau đó bấm Chạy tiếp.";
    } else {
      els.captchaBanner.hidden = true;
      if (r.is_running && r.is_paused) {
        els.runnerBadge.textContent = "Hàng đợi: Đang tạm dừng sau mục hiện tại";
        els.runnerBadge.className = "pill pill-warn";
      } else if (r.is_running) {
        els.runnerBadge.textContent = `Hàng đợi: Đang chạy (${r.active_item_id || "..."})`;
        els.runnerBadge.className = "pill pill-info";
      } else if (r.is_paused) {
        els.runnerBadge.textContent = "Hàng đợi: Tạm dừng";
        els.runnerBadge.className = "pill pill-warn";
      } else {
        els.runnerBadge.textContent = "Hàng đợi: Sẵn sàng";
        els.runnerBadge.className = "pill pill-ok";
      }
    }

    els.queueCounters.textContent = `Tổng: ${r.total_count ?? 0} • Chờ: ${r.pending_count ?? 0} • Hoàn tất: ${r.completed_count ?? 0} • Lỗi: ${r.failed_count ?? 0}`;
    els.startAllBtn.disabled = Boolean(r.is_running);
    els.pauseRunnerBtn.disabled = !r.is_running;
    els.stopRunnerBtn.disabled = !r.is_running;
  }

  function statusMeta(status) {
    switch (status) {
      case "pending":
        return { text: "Chờ xử lý", cls: "badge-pending" };
      case "running":
        return { text: "Đang chạy", cls: "badge-running" };
      case "completed":
        return { text: "Hoàn tất", cls: "badge-completed" };
      case "failed":
        return { text: "Thất bại", cls: "badge-failed" };
      case "cancelled":
        return { text: "Đã hủy", cls: "badge-cancelled" };
      default:
        return { text: status || "?", cls: "badge-neutral" };
    }
  }

  function productLabel(product) {
    if (!product || product.mode === "none") return "Không gắn SP";
    if (product.mode === "shop") {
      return product.query ? `Shop: ${product.query} (#${product.item_index})` : `Shop (#${product.item_index})`;
    }
    if (product.mode === "affiliate") {
      return product.query ? `Affiliate: ${product.query} (#${product.item_index})` : `Affiliate (#${product.item_index})`;
    }
    if (product.mode === "liked") {
      return `Đã thích ❤️ (#${product.item_index})`;
    }
    if (product.mode === "link") {
      return `Link SP: ${product.product_url}`;
    }
    return product.mode;
  }

  function renderQueue() {
    const items = state.items || [];
    if (items.length === 0) {
      els.queueList.innerHTML =
        '<div class="empty-state">Chưa có video nào trong hàng đợi. Hãy tải video lên hoặc quét thư mục sản phẩm ở biểu mẫu phía trên.</div>';
      return;
    }

    els.queueList.innerHTML = items
      .map((item, idx) => {
        const st = statusMeta(item.status);
        const pubBadge =
          item.publish_mode === "draft"
            ? '<span class="badge badge-draft">Lưu nháp</span>'
            : '<span class="badge badge-publish">Đăng ngay</span>';
        const isRunning = item.status === "running";
        const pct = Math.max(0, Math.min(100, Number(item.progress_percent || 0)));
        const fillCls =
          item.status === "completed" ? "completed" : item.status === "failed" ? "failed" : "";
        const hashtagsText = (item.hashtags || []).join(" ");
        const stepLabel = item.current_step ? `${item.current_step} (${pct}%)` : `${pct}%`;

        return `
          <div class="queue-item ${isRunning ? "is-running" : ""}" data-item-id="${escapeHtml(item.id)}">
            <div class="queue-item-top">
              <div class="queue-item-title">
                <span class="badge badge-neutral">#${idx + 1}</span>
                <strong>${escapeHtml(item.title || item.original_filename)}</strong>
                ${pubBadge}
                <span class="badge badge-neutral">${escapeHtml(productLabel(item.product))}</span>
              </div>
              <span class="badge ${st.cls}">${st.text}</span>
            </div>

            <div class="queue-item-meta">
              <div><strong>File:</strong> ${escapeHtml(item.original_filename)} (${item.video_source === "uploaded" ? "Đã tải lên" : "Đường dẫn PC"})</div>
              ${item.caption ? `<div><strong>Mô tả:</strong> ${escapeHtml(item.caption)}</div>` : ""}
              ${hashtagsText ? `<div><strong>Hashtags:</strong> ${escapeHtml(hashtagsText)}</div>` : ""}
            </div>

            <div class="progress-wrap">
              <div class="progress-bar">
                <div class="progress-fill ${fillCls}" style="width: ${pct}%"></div>
              </div>
              <span class="progress-label">${escapeHtml(stepLabel)}</span>
            </div>

            ${item.error_message ? `<div class="error-banner">${escapeHtml(item.error_message)}</div>` : ""}

            <div class="queue-actions">
              <button type="button" class="btn btn-sm btn-primary" data-action="run-single" data-id="${escapeHtml(item.id)}" ${state.runner.is_running ? "disabled" : ""}>Chạy mục này</button>
              <button type="button" class="btn btn-sm btn-secondary" data-action="edit" data-id="${escapeHtml(item.id)}" ${isRunning ? "disabled" : ""}>Sửa</button>
              ${item.status !== "pending" && !isRunning ? `<button type="button" class="btn btn-sm btn-secondary" data-action="retry" data-id="${escapeHtml(item.id)}">Thử lại</button>` : ""}
              <button type="button" class="btn btn-sm btn-secondary" data-action="move-up" data-id="${escapeHtml(item.id)}" ${idx === 0 || isRunning ? "disabled" : ""}>↑</button>
              <button type="button" class="btn btn-sm btn-secondary" data-action="move-down" data-id="${escapeHtml(item.id)}" ${idx === items.length - 1 || isRunning ? "disabled" : ""}>↓</button>
              <button type="button" class="btn btn-sm btn-danger" data-action="delete" data-id="${escapeHtml(item.id)}" ${isRunning ? "disabled" : ""}>Xóa</button>
            </div>
          </div>
        `;
      })
      .join("");
  }

  function renderLogs() {
    els.logFeed.innerHTML = "";
    (state.logs || []).forEach(appendLogElement);
    if (els.autoScrollLogs.checked) {
      els.logFeed.scrollTop = els.logFeed.scrollHeight;
    }
  }

  function appendLogElement(entry) {
    const div = document.createElement("div");
    const level = entry.level || "INFO";
    div.className = `log-line log-${level}`;
    let timeStr = "";
    if (entry.timestamp) {
      const d = new Date(entry.timestamp);
      timeStr = isNaN(d.getTime()) ? String(entry.timestamp) : d.toLocaleTimeString("vi-VN", { hour12: false });
    }
    const step = entry.step ? `[${entry.step}] ` : "";
    const itemTag = entry.item_id ? `(${entry.item_id}) ` : "";
    div.textContent = `[${timeStr}] [${level}] ${step}${itemTag}${entry.message || ""}`;
    els.logFeed.appendChild(div);
  }

  function pushLog(entry) {
    state.logs.push(entry);
    if (state.logs.length > 300) {
      state.logs = state.logs.slice(-300);
    }
    appendLogElement(entry);
    if (els.autoScrollLogs.checked) {
      els.logFeed.scrollTop = els.logFeed.scrollHeight;
    }
  }

  function applySettingsToForm(settings) {
    state.settings = settings;
    els.settingCleanup.checked = Boolean(settings.cleanup_remote_video);
    els.settingClearGallery.checked = Boolean(settings.clear_gallery_before_push);
    els.settingRestartShopee.checked = settings.restart_shopee_before_each !== false;
    els.settingFallback.checked = Boolean(settings.use_fallback_ratio);
    els.settingPauseCaptcha.checked = settings.pause_on_captcha !== false;
    els.settingDelayMin.value = String(settings.delay_between_videos_min ?? 0);
    els.settingDelayMax.value = String(settings.delay_between_videos_max ?? 0);
    els.settingPreferredSerial.value = settings.preferred_serial || "";
    if (settings.wifi_endpoint && !els.wifiHost.value) {
      const parts = settings.wifi_endpoint.split(":");
      if (parts.length === 2) {
        els.wifiHost.value = parts[0];
        els.wifiPort.value = parts[1];
      }
    }
  }

  function updateProductInputsVisibility() {
    const mode = els.productMode.value;
    els.productQueryGroup.hidden = !(mode === "shop" || mode === "affiliate");
    els.productIndexGroup.hidden = !(mode === "shop" || mode === "affiliate" || mode === "liked");
    els.productUrlGroup.hidden = mode !== "link";
    els.productUrl.required = mode === "link";
  }

  function updateBatchCaptionModeVisibility() {
    const mode = els.batchCaptionMode.value;
    els.batchSpintaxGroup.hidden = mode !== "spintax";
    els.batchListGroup.hidden = mode !== "list";
  }

  function switchSourceTab(tab) {
    state.sourceTab = tab;
    els.tabButtons.forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.sourceTab === tab);
    });
    const isBatch = tab === "folder_batch";
    els.singleVideoPane.hidden = isBatch;
    els.folderBatchPane.hidden = !isBatch;
    els.singleTitleGroup.hidden = isBatch;
    els.singleCaptionGroup.hidden = isBatch;
    els.submitVideoBtn.hidden = isBatch;
    els.enqueueBatchBtn.hidden = !isBatch;
    updateBatchEnqueueButtonLabel();
  }

  function updateBatchEnqueueButtonLabel() {
    const selectedCount = state.batchItems.filter((it) => it.selected).length;
    els.enqueueBatchBtn.textContent =
      selectedCount > 0
        ? `+ Thêm ${selectedCount} video đã chọn vào hàng đợi`
        : "+ Thêm tất cả video đã chọn vào hàng đợi";
    els.enqueueBatchBtn.disabled = selectedCount === 0;
  }

  function renderBatchPreview() {
    const items = state.batchItems || [];
    if (items.length === 0) {
      els.batchPreviewWrap.hidden = true;
      els.batchPreviewList.innerHTML = "";
      updateBatchEnqueueButtonLabel();
      return;
    }

    els.batchPreviewWrap.hidden = false;
    const hashtagsRaw = els.videoHashtags.value;
    els.batchPreviewList.innerHTML = items
      .map((item, idx) => {
        const totalLen = computeFullCaptionLength(item.caption, hashtagsRaw);
        const badges = [];
        if (item.already_posted) badges.push('<span class="badge badge-completed">Đã đăng</span>');
        if (item.already_queued) badges.push('<span class="badge badge-pending">Đang chờ</span>');
        if (!item.already_posted && !item.already_queued) badges.push('<span class="badge badge-info">Mới</span>');

        return `
          <div class="batch-item-row ${item.selected ? "" : "is-skipped"}" data-batch-idx="${idx}">
            <div class="batch-item-head">
              <label>
                <input type="checkbox" class="batch-item-check" data-batch-idx="${idx}" ${item.selected ? "checked" : ""} />
                <span>#${idx + 1} ${escapeHtml(item.filename)}</span>
              </label>
              <div class="header-actions">
                <span class="hint-text">${formatBytes(item.size_bytes)}</span>
                ${badges.join(" ")}
                <span class="hint-text ${totalLen > 150 ? "char-over" : ""}" data-batch-count="${idx}">${totalLen}/150</span>
              </div>
            </div>
            <input type="text" class="batch-caption-input" data-batch-idx="${idx}" value="${escapeHtml(item.caption || "")}" placeholder="Nhập mô tả cho video này..." />
          </div>
        `;
      })
      .join("");

    els.batchSelectAll.checked = items.length > 0 && items.every((it) => it.selected);
    updateBatchEnqueueButtonLabel();
  }

  // --- Live Stream & Interactive Touch / Swipe ---
  function stopLiveStream() {
    if (!state.liveStreamActive) return;
    state.liveStreamActive = false;
    els.toggleLiveBtn.textContent = "▶ Bật Live (Web)";
    els.toggleLiveBtn.className = "btn btn-primary btn-sm";
    els.liveStatusPill.textContent = "Tĩnh";
    els.liveStatusPill.className = "pill pill-muted";
    els.screenshotImg.src = "";
    els.screenshotImg.hidden = true;
    els.screenshotPlaceholder.hidden = false;
  }

  function startLiveStream() {
    const selected = els.deviceSelect.value || "";
    const qs = new URLSearchParams();
    if (selected) qs.set("serial", selected);
    qs.set("fps", "2.5");
    qs.set("t", String(Date.now()));

    if (els.screenshotImg.dataset.objUrl) {
      URL.revokeObjectURL(els.screenshotImg.dataset.objUrl);
      delete els.screenshotImg.dataset.objUrl;
    }

    state.liveStreamActive = true;
    els.toggleLiveBtn.textContent = "⏹ Tắt Live";
    els.toggleLiveBtn.className = "btn btn-danger btn-sm";
    els.liveStatusPill.textContent = "LIVE ~2.5 FPS";
    els.liveStatusPill.className = "pill pill-ok";
    els.screenshotImg.src = `/api/device/stream?${qs.toString()}`;
    els.screenshotImg.hidden = false;
    els.screenshotPlaceholder.hidden = true;
    els.screenshotTime.textContent = "Đang truyền màn hình trực tiếp — bấm hoặc kéo chuột lên ảnh để điều khiển điện thoại.";
  }

  function showTapRipple(clientX, clientY) {
    const boxRect = els.screenshotBox.getBoundingClientRect();
    const dot = document.createElement("div");
    dot.className = "tap-ripple";
    dot.style.left = `${clientX - boxRect.left}px`;
    dot.style.top = `${clientY - boxRect.top}px`;
    els.screenshotBox.appendChild(dot);
    setTimeout(() => dot.remove(), 460);
  }

  function eventToImageRatio(e) {
    const rect = els.screenshotImg.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return null;
    const rx = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
    const ry = Math.max(0, Math.min(1, (e.clientY - rect.top) / rect.height));
    return { rx, ry };
  }

  els.screenshotImg.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    const pt = eventToImageRatio(e);
    if (!pt) return;
    state.pointerDown = { ...pt, clientX: e.clientX, clientY: e.clientY, time: Date.now() };
  });

  els.screenshotImg.addEventListener("pointerup", async (e) => {
    const start = state.pointerDown;
    state.pointerDown = null;
    if (!start) return;
    const end = eventToImageRatio(e);
    if (!end) return;

    const dxPx = e.clientX - start.clientX;
    const dyPx = e.clientY - start.clientY;
    const dist = Math.hypot(dxPx, dyPx);
    const serial = els.deviceSelect.value || null;
    showTapRipple(e.clientX, e.clientY);

    try {
      if (dist < 14) {
        await apiFetch("/api/device/tap", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ rx: end.rx, ry: end.ry, serial }),
        });
      } else {
        const dur = Math.max(120, Math.min(900, Date.now() - start.time));
        await apiFetch("/api/device/swipe", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            rx1: start.rx,
            ry1: start.ry,
            rx2: end.rx,
            ry2: end.ry,
            duration_ms: dur,
            serial,
          }),
        });
      }
      if (!state.liveStreamActive) {
        setTimeout(refreshScreenshot, 450);
      }
    } catch (err) {
      showToast(`Điều khiển chạm/vuốt thất bại: ${err.message}`, "error");
    }
  });

  async function refreshScrcpyStatus() {
    try {
      state.scrcpyStatus = await apiFetch("/api/device/scrcpy");
      renderScrcpyButton();
    } catch (_) {}
  }

  async function toggleScrcpy() {
    const running = Boolean(state.scrcpyStatus && state.scrcpyStatus.running);
    els.scrcpyBtn.disabled = true;
    try {
      if (running) {
        state.scrcpyStatus = await apiFetch("/api/device/scrcpy/stop", { method: "POST" });
        showToast("Đã đóng cửa sổ scrcpy.", "info");
      } else {
        const serial = els.deviceSelect.value || null;
        state.scrcpyStatus = await apiFetch("/api/device/scrcpy/start", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ serial, max_fps: 60, max_size: 1024 }),
        });
        showToast(state.scrcpyStatus.message || "Đã mở cửa sổ scrcpy (60 FPS).", "success");
      }
    } catch (err) {
      showToast(`Lỗi scrcpy: ${err.message}`, "error");
    } finally {
      renderScrcpyButton();
    }
  }

  async function refreshPostedHistoryCount() {
    try {
      const data = await apiFetch("/api/history/posted");
      els.postedHistoryCount.textContent = String(data.count ?? 0);
    } catch (_) {}
  }

  async function uploadSelectedFile(file) {
    if (!file) return;
    els.uploadedFileInfo.hidden = false;
    els.uploadedFileInfo.textContent = `Đang tải lên "${file.name}"...`;
    const formData = new FormData();
    formData.append("file", file);
    try {
      const res = await apiFetch("/api/upload", { method: "POST", body: formData });
      state.uploadedVideo = res;
      els.uploadedFileInfo.textContent = `✓ Đã tải lên: ${res.original_filename}`;
      showToast(`Đã tải video "${res.original_filename}" lên máy chủ.`, "success");
    } catch (err) {
      state.uploadedVideo = null;
      els.uploadedFileInfo.textContent = `Lỗi tải lên: ${err.message}`;
      showToast(err.message, "error");
    }
  }

  function resetVideoForm() {
    els.editItemId.value = "";
    els.formHeading.textContent = "2. Thêm Video vào Hàng đợi";
    els.submitVideoBtn.textContent = "+ Thêm vào hàng đợi";
    els.cancelEditBtn.hidden = true;
    els.videoSourceSection.hidden = false;
    state.uploadedVideo = null;
    els.videoFileInput.value = "";
    els.uploadedFileInfo.hidden = true;
    els.uploadedFileInfo.textContent = "";
    els.localVideoPath.value = "";
    els.videoTitle.value = "";
    els.videoCaption.value = "";
    els.videoHashtags.value = "";
    els.publishMode.value = "draft";
    els.productMode.value = "none";
    els.productQuery.value = "";
    els.productUrl.value = "";
    els.productItemIndex.value = "0";
    updateProductInputsVisibility();
    updateSingleCaptionCounter();
    switchSourceTab(state.sourceTab);
  }

  function enterEditMode(item) {
    switchSourceTab("single");
    els.editItemId.value = item.id;
    els.formHeading.textContent = `Chỉnh sửa mục: ${item.title || item.original_filename}`;
    els.submitVideoBtn.textContent = "Lưu thay đổi";
    els.cancelEditBtn.hidden = false;
    els.videoSourceSection.hidden = true;
    els.videoTitle.value = item.title || "";
    els.videoCaption.value = item.caption || "";
    els.videoHashtags.value = (item.hashtags || []).join(" ");
    els.publishMode.value = item.publish_mode || "publish";
    const prod = item.product || { mode: "none", query: "", product_url: "", item_index: 0 };
    els.productMode.value = prod.mode || "none";
    els.productQuery.value = prod.query || "";
    els.productUrl.value = prod.product_url || "";
    els.productItemIndex.value = String(prod.item_index ?? 0);
    updateProductInputsVisibility();
    updateSingleCaptionCounter();
    els.videoForm.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  async function refreshDevice(serial = "") {
    try {
      const qs = serial ? `?serial=${encodeURIComponent(serial)}` : "";
      const data = await apiFetch(`/api/device${qs}`);
      state.device = data.device;
      state.devices = data.devices || [];
      renderDevice();
    } catch (err) {
      showToast(`Không kiểm tra được thiết bị: ${err.message}`, "error");
    }
  }

  async function refreshScreenshot() {
    if (state.liveStreamActive) stopLiveStream();
    const selected = els.deviceSelect.value || "";
    const qs = new URLSearchParams();
    if (selected) qs.set("serial", selected);
    qs.set("t", String(Date.now()));
    els.screenshotBtn.disabled = true;
    try {
      const resp = await fetch(`/api/device/screenshot?${qs.toString()}`);
      if (!resp.ok) {
        let msg = `Lỗi HTTP ${resp.status}`;
        try {
          const j = await resp.json();
          if (j.detail) msg = j.detail;
        } catch (_) {}
        throw new Error(msg);
      }
      const blob = await resp.blob();
      const objUrl = URL.createObjectURL(blob);
      if (els.screenshotImg.dataset.objUrl) {
        URL.revokeObjectURL(els.screenshotImg.dataset.objUrl);
      }
      els.screenshotImg.dataset.objUrl = objUrl;
      els.screenshotImg.src = objUrl;
      els.screenshotImg.hidden = false;
      els.screenshotPlaceholder.hidden = true;
      els.screenshotTime.textContent = `Cập nhật lúc ${new Date().toLocaleTimeString("vi-VN", { hour12: false })} (bấm/kéo lên ảnh để điều khiển)`;
    } catch (err) {
      showToast(`Chụp màn hình thất bại: ${err.message}`, "error");
    } finally {
      els.screenshotBtn.disabled = false;
    }
  }

  async function savePreferredSerial(serial) {
    try {
      const current = state.settings || (await apiFetch("/api/settings"));
      const next = { ...current, preferred_serial: serial };
      const saved = await apiFetch("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(next),
      });
      applySettingsToForm(saved);
      showToast(serial ? `Đã ưu tiên thiết bị ${serial}.` : "Đã xóa thiết bị ưu tiên.", "success");
      await refreshDevice(serial);
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  function connectWebSocket() {
    if (state.reconnectTimer) {
      clearTimeout(state.reconnectTimer);
      state.reconnectTimer = null;
    }
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${window.location.host}/ws`);
    state.ws = ws;

    ws.onopen = () => {
      els.wsBadge.textContent = "WS: Đã kết nối";
      els.wsBadge.className = "pill pill-ok";
    };

    ws.onmessage = (evt) => {
      let msg;
      try {
        msg = JSON.parse(evt.data);
      } catch (_) {
        return;
      }
      if (msg.type === "snapshot") {
        state.device = msg.device;
        state.devices = msg.devices || state.devices;
        state.runner = msg.runner || state.runner;
        state.items = msg.items || [];
        state.logs = msg.logs || [];
        renderDevice();
        renderRunner();
        renderQueue();
        renderLogs();
      } else if (msg.type === "queue_updated") {
        state.items = msg.items || [];
        if (msg.runner) state.runner = msg.runner;
        renderRunner();
        renderQueue();
        refreshPostedHistoryCount();
      } else if (msg.type === "runner_updated") {
        state.runner = msg.runner || state.runner;
        renderRunner();
        renderQueue();
      } else if (msg.type === "captcha_detected") {
        if (msg.runner) state.runner = msg.runner;
        renderRunner();
        showToast(msg.message || "Shopee yêu cầu kéo Xác nhận (CAPTCHA) — hàng đợi đã tạm dừng.", "error");
      } else if (msg.type === "device_updated") {
        state.device = msg.device;
        refreshDevice(msg.device?.serial || "");
      } else if (msg.type === "item_progress") {
        const updatedItem = msg.item;
        if (updatedItem) {
          const idx = state.items.findIndex((it) => it.id === updatedItem.id);
          if (idx >= 0) {
            state.items[idx] = updatedItem;
            renderQueue();
          }
        }
      } else if (msg.type === "log" && msg.log) {
        pushLog(msg.log);
      }
    };

    ws.onclose = () => {
      els.wsBadge.textContent = "WS: Mất kết nối — Đang thử lại...";
      els.wsBadge.className = "pill pill-danger";
      state.reconnectTimer = setTimeout(connectWebSocket, 2500);
    };

    ws.onerror = () => {
      ws.close();
    };
  }

  // Device & Live Screen bindings
  els.refreshDeviceBtn.addEventListener("click", () => {
    refreshDevice(els.deviceSelect.value);
    refreshScrcpyStatus();
  });
  els.deviceSelect.addEventListener("change", () => refreshDevice(els.deviceSelect.value));
  els.usePreferredBtn.addEventListener("click", () => savePreferredSerial(els.deviceSelect.value));
  els.screenshotBtn.addEventListener("click", refreshScreenshot);
  els.toggleLiveBtn.addEventListener("click", () => {
    if (state.liveStreamActive) stopLiveStream();
    else startLiveStream();
  });
  els.scrcpyBtn.addEventListener("click", toggleScrcpy);
  els.captchaScrcpyBtn.addEventListener("click", toggleScrcpy);

  els.deviceKeyButtons.forEach((btn) => {
    btn.addEventListener("click", async () => {
      const key = btn.dataset.deviceKey;
      const serial = els.deviceSelect.value || null;
      try {
        await apiFetch("/api/device/key", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ key, serial }),
        });
        if (!state.liveStreamActive) setTimeout(refreshScreenshot, 450);
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  });

  els.openShopeeBtn.addEventListener("click", async () => {
    const serial = els.deviceSelect.value || null;
    try {
      await apiFetch("/api/device/open-shopee", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ package: "com.shopee.vn", serial }),
      });
      showToast("Đã gửi lệnh mở Shopee trên điện thoại.", "success");
      if (!state.liveStreamActive) setTimeout(refreshScreenshot, 1600);
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  els.clearGalleryBtn.addEventListener("click", async () => {
    const serial = els.deviceSelect.value || null;
    els.clearGalleryBtn.disabled = true;
    try {
      const res = await apiFetch("/api/device/clear-gallery", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ serial }),
      });
      showToast(`Đã xóa sạch thư viện trên điện thoại (${res.deleted_count || 0} tệp).`, "success");
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      els.clearGalleryBtn.disabled = false;
    }
  });

  els.connectWifiBtn.addEventListener("click", async () => {
    const host = els.wifiHost.value.trim();
    const port = Number(els.wifiPort.value || 5555);
    if (!host) return showToast("Vui lòng nhập IP điện thoại.", "error");
    try {
      const dev = await apiFetch("/api/device/connect-wifi", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ host, port }),
      });
      state.device = dev;
      await refreshDevice(dev.serial);
      showToast(`Đã kết nối Wi-Fi ADB: ${dev.serial}`, "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  els.disconnectWifiBtn.addEventListener("click", async () => {
    const host = els.wifiHost.value.trim();
    const port = Number(els.wifiPort.value || 5555);
    const endpoint = host ? `${host}:${port}` : els.deviceSelect.value;
    if (!endpoint || !endpoint.includes(":")) {
      return showToast("Nhập IP:Port hoặc chọn thiết bị Wi-Fi để ngắt.", "error");
    }
    try {
      await apiFetch("/api/device/disconnect-wifi", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ endpoint }),
      });
      await refreshDevice();
      showToast(`Đã ngắt Wi-Fi ADB: ${endpoint}`, "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  els.enableTcpipBtn.addEventListener("click", async () => {
    const port = Number(els.wifiPort.value || 5555);
    const serial = els.deviceSelect.value || null;
    try {
      const res = await apiFetch("/api/device/tcpip", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ serial, port }),
      });
      showToast(res.message || `Đã bật TCP/IP cổng ${port}.`, "success");
      await refreshDevice();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  els.pairWifiBtn.addEventListener("click", async () => {
    const host = els.pairHost.value.trim();
    const port = Number(els.pairPort.value);
    const code = els.pairCode.value.trim();
    if (!host || !port || !code) {
      return showToast("Vui lòng nhập đủ IP, cổng ghép đôi và mã 6 số.", "error");
    }
    try {
      const res = await apiFetch("/api/device/pair", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ host, port, code }),
      });
      showToast(res.message || "Ghép đôi thành công.", "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // Settings bindings
  els.settingsForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const current = state.settings || (await apiFetch("/api/settings"));
      const dmin = Math.max(0, Number(els.settingDelayMin.value || 0));
      const dmax = Math.max(dmin, Number(els.settingDelayMax.value || dmin));
      const next = {
        ...current,
        cleanup_remote_video: els.settingCleanup.checked,
        clear_gallery_before_push: els.settingClearGallery.checked,
        restart_shopee_before_each: els.settingRestartShopee.checked,
        use_fallback_ratio: els.settingFallback.checked,
        pause_on_captcha: els.settingPauseCaptcha.checked,
        delay_between_videos_min: dmin,
        delay_between_videos_max: dmax,
        preferred_serial: els.settingPreferredSerial.value.trim(),
      };
      const saved = await apiFetch("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(next),
      });
      applySettingsToForm(saved);
      showToast("Đã lưu cài đặt vận hành.", "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  els.reloadSelectorsBtn.addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/selectors/reload", { method: "POST" });
      showToast(`Đã tải lại ${res.steps} bước selector từ config/shopee_selectors.json.`, "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  els.clearHistoryBtn.addEventListener("click", async () => {
    try {
      await apiFetch("/api/history/posted", { method: "DELETE" });
      await refreshPostedHistoryCount();
      showToast("Đã xóa lịch sử chống đăng trùng video.", "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // Video source tabs & single video picker / drag-drop bindings
  els.tabButtons.forEach((btn) => {
    btn.addEventListener("click", () => switchSourceTab(btn.dataset.sourceTab));
  });

  els.pickVideoFileBtn.addEventListener("click", async () => {
    els.pickVideoFileBtn.disabled = true;
    try {
      const res = await apiFetch("/api/batch/pick-file", { method: "POST" });
      if (res.video_path) {
        els.localVideoPath.value = res.video_path;
        state.uploadedVideo = null;
        els.uploadedFileInfo.hidden = true;
        els.uploadedFileInfo.textContent = "";
      }
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      els.pickVideoFileBtn.disabled = false;
    }
  });

  els.localVideoPath.addEventListener("input", () => {
    if (els.localVideoPath.value.trim()) {
      state.uploadedVideo = null;
      els.uploadedFileInfo.hidden = true;
    }
  });

  els.dropZone.addEventListener("click", () => els.videoFileInput.click());
  els.videoFileInput.addEventListener("change", () => {
    if (els.videoFileInput.files && els.videoFileInput.files[0]) {
      uploadSelectedFile(els.videoFileInput.files[0]);
    }
  });
  els.dropZone.addEventListener("dragover", (e) => {
    e.preventDefault();
    els.dropZone.classList.add("dragover");
  });
  els.dropZone.addEventListener("dragleave", () => {
    els.dropZone.classList.remove("dragover");
  });
  els.dropZone.addEventListener("drop", (e) => {
    e.preventDefault();
    els.dropZone.classList.remove("dragover");
    if (e.dataTransfer.files && e.dataTransfer.files[0]) {
      uploadSelectedFile(e.dataTransfer.files[0]);
    }
  });

  els.productMode.addEventListener("change", updateProductInputsVisibility);
  els.videoCaption.addEventListener("input", updateSingleCaptionCounter);
  els.videoHashtags.addEventListener("input", () => {
    updateSingleCaptionCounter();
    if (state.batchItems.length > 0) renderBatchPreview();
  });
  els.cancelEditBtn.addEventListener("click", resetVideoForm);

  // Bulk folder bindings
  els.batchCaptionMode.addEventListener("change", updateBatchCaptionModeVisibility);

  els.pickFolderBtn.addEventListener("click", async () => {
    els.pickFolderBtn.disabled = true;
    try {
      const res = await apiFetch("/api/batch/pick-folder", { method: "POST" });
      if (res.folder_path) {
        els.batchFolderPath.value = res.folder_path;
        if (!els.batchProductName.value.trim()) {
          const parts = res.folder_path.replace(/[\\/]+$/, "").split(/[\\/]/);
          els.batchProductName.value = parts[parts.length - 1] || "";
        }
      }
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      els.pickFolderBtn.disabled = false;
    }
  });

  els.scanFolderBtn.addEventListener("click", async () => {
    const folderPath = els.batchFolderPath.value.trim();
    if (!folderPath) {
      return showToast("Vui lòng chọn hoặc dán đường dẫn thư mục sản phẩm.", "error");
    }
    els.scanFolderBtn.disabled = true;
    try {
      const captionLines = els.batchCaptionList.value
        .split(/\r?\n/)
        .map((line) => line.trim())
        .filter(Boolean);
      const data = await apiFetch("/api/batch/scan-folder", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          folder_path: folderPath,
          recursive: els.batchRecursive.checked,
          skip_already_posted: els.batchSkipPosted.checked,
          caption_mode: els.batchCaptionMode.value,
          product_name: els.batchProductName.value.trim(),
          spintax_template: els.batchSpintaxTemplate.value,
          caption_lines: captionLines,
          hashtags: els.videoHashtags.value,
        }),
      });
      state.batchItems = data.items || [];
      els.batchScanSummary.textContent = `Tìm thấy ${data.total_found} video • Sẵn sàng thêm: ${data.ready_count} • Đã đăng: ${data.already_posted_count} • Đang chờ: ${data.already_queued_count}`;
      renderBatchPreview();
      if (data.total_found === 0) {
        showToast("Không tìm thấy file video hợp lệ (.mp4, .mov, .mkv...) trong thư mục này.", "error");
      } else {
        showToast(`Đã quét ${data.total_found} video từ thư mục sản phẩm.`, "success");
      }
    } catch (err) {
      showToast(`Quét thư mục thất bại: ${err.message}`, "error");
    } finally {
      els.scanFolderBtn.disabled = false;
    }
  });

  els.batchSelectAll.addEventListener("change", () => {
    const checked = els.batchSelectAll.checked;
    state.batchItems.forEach((it) => {
      it.selected = checked;
    });
    renderBatchPreview();
  });

  els.batchPreviewList.addEventListener("change", (e) => {
    const chk = e.target.closest(".batch-item-check");
    if (!chk) return;
    const idx = Number(chk.dataset.batchIdx);
    if (state.batchItems[idx]) {
      state.batchItems[idx].selected = chk.checked;
      chk.closest(".batch-item-row")?.classList.toggle("is-skipped", !chk.checked);
      updateBatchEnqueueButtonLabel();
    }
  });

  els.batchPreviewList.addEventListener("input", (e) => {
    const inp = e.target.closest(".batch-caption-input");
    if (!inp) return;
    const idx = Number(inp.dataset.batchIdx);
    if (state.batchItems[idx]) {
      state.batchItems[idx].caption = inp.value;
      const counter = els.batchPreviewList.querySelector(`[data-batch-count="${idx}"]`);
      if (counter) {
        const len = computeFullCaptionLength(inp.value, els.videoHashtags.value);
        counter.textContent = `${len}/150`;
        counter.classList.toggle("char-over", len > 150);
      }
    }
  });

  els.enqueueBatchBtn.addEventListener("click", async () => {
    const chosen = state.batchItems.filter((it) => it.selected);
    if (chosen.length === 0) {
      return showToast("Hãy quét thư mục và chọn ít nhất 1 video trước.", "error");
    }
    const product = {
      mode: els.productMode.value,
      query: els.productQuery.value.trim(),
      product_url: els.productUrl.value.trim(),
      item_index: Number(els.productItemIndex.value || 0),
    };
    if (product.mode === "link" && !product.product_url) {
      return showToast("Vui lòng nhập Link sản phẩm Shopee.", "error");
    }

    els.enqueueBatchBtn.disabled = true;
    try {
      const res = await apiFetch("/api/batch/enqueue", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          items: chosen.map((it) => ({
            video_path: it.video_path,
            title: it.suggested_title || it.filename,
            caption: it.caption || "",
          })),
          hashtags: els.videoHashtags.value,
          product,
          publish_mode: els.publishMode.value,
        }),
      });
      showToast(`Đã thêm hàng loạt ${res.added_count} video vào hàng đợi!`, "success");
      state.batchItems = [];
      els.batchScanSummary.textContent = "";
      renderBatchPreview();
    } catch (err) {
      showToast(`Thêm hàng loạt thất bại: ${err.message}`, "error");
    } finally {
      updateBatchEnqueueButtonLabel();
    }
  });

  // Single video form submit
  els.videoForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (state.sourceTab === "folder_batch" && !els.editItemId.value.trim()) {
      els.enqueueBatchBtn.click();
      return;
    }

    const editId = els.editItemId.value.trim();
    const hashtags = els.videoHashtags.value
      .split(/[\s,]+/)
      .map((t) => t.trim())
      .filter(Boolean);
    const product = {
      mode: els.productMode.value,
      query: els.productQuery.value.trim(),
      product_url: els.productUrl.value.trim(),
      item_index: Number(els.productItemIndex.value || 0),
    };

    try {
      if (editId) {
        await apiFetch(`/api/queue/${encodeURIComponent(editId)}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            title: els.videoTitle.value.trim(),
            caption: els.videoCaption.value,
            hashtags,
            product,
            publish_mode: els.publishMode.value,
          }),
        });
        showToast("Đã cập nhật thông tin video.", "success");
        resetVideoForm();
        return;
      }

      let payload;
      const rawPath = els.localVideoPath.value.trim();
      if (rawPath) {
        payload = {
          title: els.videoTitle.value.trim(),
          video_source: "local_path",
          video_path: rawPath,
          caption: els.videoCaption.value,
          hashtags,
          product,
          publish_mode: els.publishMode.value,
        };
      } else if (state.uploadedVideo) {
        payload = {
          title: els.videoTitle.value.trim(),
          video_source: "uploaded",
          video_path: state.uploadedVideo.video_path,
          original_filename: state.uploadedVideo.original_filename,
          caption: els.videoCaption.value,
          hashtags,
          product,
          publish_mode: els.publishMode.value,
        };
      } else {
        return showToast("Vui lòng bấm 'Chọn file video...', dán đường dẫn hoặc kéo thả file video trước.", "error");
      }

      await apiFetch("/api/queue", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      showToast("Đã thêm video vào hàng đợi.", "success");
      resetVideoForm();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  async function startRunnerAll() {
    try {
      await apiFetch("/api/runner/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  els.startAllBtn.addEventListener("click", startRunnerAll);
  els.captchaResumeBtn.addEventListener("click", startRunnerAll);

  els.pauseRunnerBtn.addEventListener("click", async () => {
    try {
      await apiFetch("/api/runner/pause", { method: "POST" });
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  els.stopRunnerBtn.addEventListener("click", async () => {
    try {
      await apiFetch("/api/runner/stop", { method: "POST" });
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  els.queueList.addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-action]");
    if (!btn) return;
    const action = btn.dataset.action;
    const itemId = btn.dataset.id;
    const item = state.items.find((it) => it.id === itemId);
    if (!item) return;

    try {
      if (action === "run-single") {
        await apiFetch("/api/runner/start", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ item_id: itemId }),
        });
      } else if (action === "edit") {
        enterEditMode(item);
      } else if (action === "retry") {
        await apiFetch(`/api/queue/${encodeURIComponent(itemId)}/retry`, { method: "POST" });
      } else if (action === "delete") {
        await apiFetch(`/api/queue/${encodeURIComponent(itemId)}`, { method: "DELETE" });
        if (els.editItemId.value === itemId) resetVideoForm();
      } else if (action === "move-up" || action === "move-down") {
        const ids = state.items.map((it) => it.id);
        const idx = ids.indexOf(itemId);
        const targetIdx = action === "move-up" ? idx - 1 : idx + 1;
        if (idx < 0 || targetIdx < 0 || targetIdx >= ids.length) return;
        const swapped = [...ids];
        [swapped[idx], swapped[targetIdx]] = [swapped[targetIdx], swapped[idx]];
        await apiFetch("/api/queue/reorder", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ item_ids: swapped }),
        });
      }
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  els.clearLogsBtn.addEventListener("click", () => {
    state.logs = [];
    els.logFeed.innerHTML = "";
  });

  async function init() {
    updateProductInputsVisibility();
    updateBatchCaptionModeVisibility();
    updateSingleCaptionCounter();
    try {
      const [settings, queueData] = await Promise.all([
        apiFetch("/api/settings"),
        apiFetch("/api/queue"),
      ]);
      applySettingsToForm(settings);
      state.items = queueData.items || [];
      state.runner = queueData.runner || state.runner;
      renderRunner();
      renderQueue();
    } catch (err) {
      showToast(`Khởi tạo dữ liệu lỗi: ${err.message}`, "error");
    }
    await Promise.all([
      refreshDevice(),
      refreshScrcpyStatus(),
      refreshPostedHistoryCount(),
    ]);
    connectWebSocket();
  }

  init();
})();
