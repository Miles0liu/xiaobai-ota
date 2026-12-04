/* Xiaobai Family iOS OTA — Private App Store Portal Logic (Module C)
 *
 * Pure ES6, zero external dependencies, zero hardcoded secrets or app names.
 * Strictly follows ARCHITECTURE_SPEC.md Section 4.2 API contracts.
 */
(function () {
  "use strict";

  const IN_APP_BROWSER_RE = /MicroMessenger|QQ\/|AlipayClient|Weibo/i;

  const state = {
    user: null,
    apps: [],
    health: null,
    releasesBySlug: new Map(),
    expandedSlugs: new Set(),
    inAppBrowser: false,
    adminToken: "", // Strictly in-memory only; never persisted to storage.
    pendingRollback: null,
    qrContext: null,
    qrActiveTab: "install",
    toastTimer: null,
  };

  // DOM helpers
  const $ = (id) => document.getElementById(id);

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function showToast(message, durationMs) {
    const toast = $("toast");
    if (!toast) return;
    toast.textContent = String(message || "");
    toast.hidden = false;
    if (state.toastTimer) {
      window.clearTimeout(state.toastTimer);
    }
    state.toastTimer = window.setTimeout(() => {
      toast.hidden = true;
    }, durationMs || 3200);
  }

  function openModal(id) {
    const modal = $(id);
    if (!modal) return;
    modal.hidden = false;
    const closeBtn = modal.querySelector("[data-close-modal]");
    if (closeBtn) closeBtn.focus();
  }

  function closeModal(id) {
    const modal = $(id);
    if (!modal) return;
    modal.hidden = true;
    if (id === "admin-token-modal") {
      state.pendingRollback = null;
    }
  }

  function closeAllModals() {
    closeModal("install-modal");
    closeModal("qr-modal");
    closeModal("admin-token-modal");
  }

  // Environment detection
  function detectInAppBrowser() {
    const ua = navigator.userAgent || "";
    return IN_APP_BROWSER_RE.test(ua);
  }

  function isIOSSafariNonStandalone() {
    const ua = navigator.userAgent || "";
    const isIOS =
      /iPhone|iPad|iPod/i.test(ua) ||
      (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    if (!isIOS) return false;
    if (detectInAppBrowser()) return false;
    // Exclude non-Safari iOS browsers (Chrome, Firefox, Edge, Opera)
    if (/CriOS|FxiOS|EdgiOS|OPiOS/i.test(ua)) return false;
    if (!/Safari/i.test(ua)) return false;

    const standalone =
      window.navigator.standalone === true ||
      (window.matchMedia && window.matchMedia("(display-mode: standalone)").matches);
    return !standalone;
  }

  // Formatting utilities
  function formatBytes(bytes) {
    const n = Number(bytes);
    if (!Number.isFinite(n) || n <= 0) return "";
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
    return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`;
  }

  function formatDateTime(isoStr) {
    if (!isoStr) return "";
    const dt = new Date(isoStr);
    if (Number.isNaN(dt.getTime())) return String(isoStr);
    const pad = (v) => String(v).padStart(2, "0");
    return (
      `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())} ` +
      `${pad(dt.getHours())}:${pad(dt.getMinutes())}`
    );
  }

  function formatTimeOnly(isoStr) {
    if (!isoStr) return "";
    const dt = new Date(isoStr);
    if (Number.isNaN(dt.getTime())) return String(isoStr);
    const pad = (v) => String(v).padStart(2, "0");
    return `${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
  }

  function isSafeImageUrl(url) {
    if (typeof url !== "string") return false;
    const trimmed = url.trim();
    if (!trimmed || trimmed.includes("\\")) return false;
    try {
      const origin = window.location && window.location.origin;
      if (!origin) return false;
      const parsed = new URL(trimmed, origin);
      return (
        (parsed.protocol === "https:" || parsed.protocol === "http:") &&
        parsed.origin === origin
      );
    } catch (_err) {
      return false;
    }
  }

  function isSafeInstallUrl(url) {
    return typeof url === "string" && url.startsWith("itms-services://");
  }

  function signingMethodLabel(method) {
    if (method === "debugging") return "Development 签名";
    if (method === "release-testing") return "Ad-Hoc 签名";
    return method || "";
  }

  // API request wrapper
  async function apiFetch(path, options) {
    const opts = options || {};
    const headers = Object.assign({ Accept: "application/json" }, opts.headers || {});
    let body = opts.body;
    if (body !== undefined && typeof body !== "string") {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(body);
    }

    const resp = await fetch(path, {
      method: opts.method || "GET",
      headers,
      body,
      credentials: "same-origin",
      cache: "no-store",
    });

    let data = null;
    const contentType = resp.headers.get("content-type") || "";
    if (contentType.includes("application/json")) {
      try {
        data = await resp.json();
      } catch (_err) {
        data = null;
      }
    } else {
      try {
        const text = await resp.text();
        if (text) {
          try {
            data = JSON.parse(text);
          } catch (_err2) {
            data = { detail: text };
          }
        }
      } catch (_err3) {
        data = null;
      }
    }

    return { ok: resp.ok, status: resp.status, data };
  }

  function extractErrorMessage(data, fallback) {
    if (!data) return fallback;
    if (typeof data.detail === "string" && data.detail.trim()) return data.detail.trim();
    if (typeof data.message === "string" && data.message.trim()) return data.message.trim();
    if (typeof data.error === "string" && data.error.trim()) return data.error.trim();
    return fallback;
  }

  // Response normalizers (tolerant to minor nesting differences from backend)
  function normalizeAppItem(raw) {
    if (!raw || typeof raw !== "object") return null;
    const slug = String(raw.slug || "").trim();
    if (!slug) return null;

    const cur = raw.current_release || raw.latest_release || raw.release || null;
    const hasCur = cur && typeof cur === "object";
    const hasFlatRelease = Boolean(
      raw.current_release_id || raw.latest_version || raw.version || raw.latest_build || raw.build_number
    );

    const release = hasCur
      ? {
          release_id: cur.release_id || raw.current_release_id || "",
          version: cur.version || cur.latest_version || "",
          build_number: cur.build_number ?? cur.build ?? cur.latest_build ?? null,
          channel: cur.channel || "stable",
          signing_method: cur.signing_method || "",
          ipa_size_bytes: cur.ipa_size_bytes ?? null,
          release_notes: cur.release_notes || "",
          created_at: cur.created_at || cur.published_at || raw.updated_at || "",
          icon_url: cur.icon_url || cur.icon_512_url || cur.icon_57_url || "",
        }
      : hasFlatRelease
      ? {
          release_id: raw.current_release_id || raw.release_id || "",
          version: raw.latest_version || raw.version || "",
          build_number: raw.latest_build ?? raw.build_number ?? null,
          channel: raw.channel || "stable",
          signing_method: raw.signing_method || "",
          ipa_size_bytes: raw.ipa_size_bytes ?? null,
          release_notes: raw.release_notes || "",
          created_at: raw.published_at || raw.updated_at || raw.created_at || "",
          icon_url: raw.icon_url || raw.icon_512_url || raw.icon_57_url || "",
        }
      : null;

    return {
      slug,
      display_name: String(raw.display_name || slug),
      bundle_id: String(raw.bundle_id || ""),
      audience: String(raw.audience || "family"),
      icon_url: raw.icon_url || raw.icon_512_url || (release && release.icon_url) || "",
      updated_at: raw.updated_at || (release && release.created_at) || "",
      current_release: release,
    };
  }

  function normalizeAppsPayload(data) {
    let rawApps = [];
    let health = null;

    if (Array.isArray(data)) {
      rawApps = data;
    } else if (data && typeof data === "object") {
      if (Array.isArray(data.apps)) rawApps = data.apps;
      else if (Array.isArray(data.items)) rawApps = data.items;

      health =
        data.health ||
        data.health_summary ||
        data.latest_health ||
        data.health_report ||
        (Array.isArray(data.health_reports) ? data.health_reports[0] || null : null) ||
        null;
    }

    const apps = rawApps.map(normalizeAppItem).filter(Boolean);
    return { apps, health };
  }

  function normalizeReleasesPayload(data) {
    let list = [];
    if (Array.isArray(data)) list = data;
    else if (data && typeof data === "object") {
      if (Array.isArray(data.releases)) list = data.releases;
      else if (Array.isArray(data.items)) list = data.items;
    }
    return list
      .filter((r) => r && typeof r === "object")
      .map((r) => ({
        release_id: String(r.release_id || ""),
        version: String(r.version || ""),
        build_number: r.build_number ?? r.build ?? null,
        channel: String(r.channel || "stable"),
        signing_method: String(r.signing_method || ""),
        ipa_size_bytes: r.ipa_size_bytes ?? null,
        release_notes: String(r.release_notes || ""),
        created_at: String(r.created_at || r.published_at || ""),
        is_current: Boolean(r.is_current),
        revoked: Boolean(r.revoked),
      }));
  }

  function normalizeHealthItems(health) {
    if (!health || typeof health !== "object") {
      return { items: [], updatedAt: "", overallStatus: "", reporter: "" };
    }

    const updatedAt =
      health.reported_at || health.checked_at || health.updated_at || health.created_at || "";
    const overallStatus = String(health.status || health.severity || "");
    const reporter = String(health.reporter || health.source || "");

    // Unwrap nested details/report/summary object (Module A sends health_summary.details)
    const source =
      health.details && typeof health.details === "object"
        ? health.details
        : health.report && typeof health.report === "object"
        ? health.report
        : health.summary && typeof health.summary === "object"
        ? health.summary
        : health;

    const rawList = source.items || source.checks || source.entries || source.alerts || null;
    if (Array.isArray(rawList) && rawList.length > 0) {
      return {
        updatedAt: updatedAt || source.checked_at || source.reported_at || "",
        overallStatus,
        reporter,
        items: rawList.map((entry) => ({
          kind: String(entry.kind || entry.type || "健康项"),
          name: String(entry.name || entry.subject || entry.target || "状态检查"),
          days_remaining: entry.days_remaining ?? entry.days_left ?? null,
          expires_at: String(entry.expires_at || ""),
          status: String(entry.status || entry.severity || overallStatus),
          message: String(entry.message || ""),
        })),
      };
    }

    // Structured buckets (certificate / profile / tls)
    const items = [];
    const pushBucket = (kindLabel, obj) => {
      if (!obj || typeof obj !== "object") return;
      items.push({
        kind: kindLabel,
        name: String(obj.name || obj.subject || obj.domain || kindLabel),
        days_remaining: obj.days_remaining ?? obj.days_left ?? null,
        expires_at: String(obj.expires_at || ""),
        status: String(obj.status || obj.severity || overallStatus),
        message: String(obj.message || ""),
      });
    };

    if (source.certificate) pushBucket("签名证书", source.certificate);
    if (Array.isArray(source.certificates)) {
      source.certificates.forEach((c) => pushBucket("签名证书", c));
    }
    if (source.profile) pushBucket("描述文件", source.profile);
    if (Array.isArray(source.profiles)) {
      source.profiles.forEach((p) => pushBucket("描述文件", p));
    }
    if (source.tls) pushBucket("TLS 证书", source.tls);
    if (Array.isArray(source.tls_certs)) {
      source.tls_certs.forEach((t) => pushBucket("TLS 证书", t));
    }

    // Flat days_remaining fields fallback
    if (items.length === 0) {
      if (source.cert_days_remaining !== undefined) {
        items.push({
          kind: "签名证书",
          name: String(source.signing_identity || "Apple Signing Certificate"),
          days_remaining: source.cert_days_remaining,
          expires_at: String(source.cert_expires_at || ""),
          status: String(source.status || overallStatus),
          message: "",
        });
      }
      if (source.profile_days_remaining !== undefined) {
        items.push({
          kind: "描述文件",
          name: String(source.profile_name || "Provisioning Profile"),
          days_remaining: source.profile_days_remaining,
          expires_at: String(source.profile_expires_at || ""),
          status: String(source.status || overallStatus),
          message: "",
        });
      }
      if (source.tls_days_remaining !== undefined) {
        items.push({
          kind: "TLS 证书",
          name: String(source.tls_domain || "HTTPS TLS"),
          days_remaining: source.tls_days_remaining,
          expires_at: String(source.tls_expires_at || ""),
          status: String(source.status || overallStatus),
          message: "",
        });
      }
    }

    // Overall watchdog summary fallback if health_summary exists with status but no structured sub-items
    if (items.length === 0 && (overallStatus || reporter)) {
      items.push({
        kind: "Watchdog 状态",
        name: reporter || "本机巡检",
        days_remaining: null,
        expires_at: "",
        status: overallStatus || "ok",
        message: String(source.message || source.summary || health.message || ""),
      });
    }

    return {
      updatedAt: updatedAt || source.checked_at || source.reported_at || "",
      overallStatus,
      reporter,
      items,
    };
  }

  // View switching
  function showLoading(message) {
    $("loading-text").textContent = message || "正在验证访问状态…";
    $("loading-view").hidden = false;
    $("gate-view").hidden = true;
    $("portal-view").hidden = true;
  }

  function showGate(errorMessage) {
    // Wipe all sensitive in-memory & rendered portal state immediately (Zero-Leak)
    state.user = null;
    state.apps = [];
    state.health = null;
    state.releasesBySlug.clear();
    state.expandedSlugs.clear();
    state.adminToken = "";
    state.pendingRollback = null;
    state.qrContext = null;

    $("app-list").replaceChildren();
    $("health-content").replaceChildren();
    $("health-updated-at").textContent = "";
    $("health-panel").hidden = true;
    $("portal-error").textContent = "";
    $("portal-error").hidden = true;
    $("member-label").textContent = "";
    $("role-badge").hidden = true;
    $("install-modal-title").textContent = "正在准备安装";
    $("install-retry-link").removeAttribute("href");
    $("qr-modal-title").textContent = "版本安装二维码";
    $("qr-frame").replaceChildren();
    $("qr-caption").textContent = "";
    $("qr-direct-install-btn").removeAttribute("href");
    $("admin-token-input").value = "";
    $("admin-token-error").textContent = "";
    $("admin-token-error").hidden = true;
    closeAllModals();

    document.title = "家庭私有入口";
    $("loading-view").hidden = true;
    $("portal-view").hidden = true;
    $("gate-view").hidden = false;

    const gateErr = $("gate-error");
    if (errorMessage) {
      gateErr.textContent = errorMessage;
      gateErr.hidden = false;
    } else {
      gateErr.textContent = "";
      gateErr.hidden = true;
    }
  }

  function showPortal() {
    const isOwner = state.user && state.user.role === "owner";
    document.title = "家庭应用中心";
    $("loading-view").hidden = true;
    $("gate-view").hidden = true;
    $("portal-view").hidden = false;

    const memberName = (state.user && state.user.member_name) || (isOwner ? "管理员" : "家庭成员");
    $("member-label").textContent = memberName;
    $("role-badge").hidden = !isOwner;
    $("a2hs-guide").hidden = !isIOSSafariNonStandalone();
  }

  // Render Owner Health Panel
  function renderHealthPanel() {
    const panel = $("health-panel");
    const isOwner = state.user && state.user.role === "owner";
    if (!isOwner) {
      panel.hidden = true;
      return;
    }

    panel.hidden = false;
    const container = $("health-content");
    container.replaceChildren();

    const { items, updatedAt } = normalizeHealthItems(state.health);
    $("health-updated-at").textContent = updatedAt ? `最近上报：${formatDateTime(updatedAt)}` : "";

    if (!items.length) {
      container.appendChild(
        el("p", "health-empty", "暂未收到本机 Watchdog 上报的证书、描述文件与 TLS 健康快照。")
      );
      return;
    }

    const grid = el("div", "health-grid");
    for (const item of items) {
      const card = el("div", "health-item");
      const top = el("div", "health-item__top");

      const kindMap = {
        certificate: "签名证书",
        profile: "描述文件",
        tls: "TLS 证书",
      };
      const kindText = kindMap[item.kind.toLowerCase()] || item.kind;
      top.appendChild(el("span", "health-item__kind", kindText));

      const statusInfo = resolveHealthStatus(item);
      top.appendChild(el("span", `pill ${statusInfo.pillClass}`, statusInfo.label));
      card.appendChild(top);

      card.appendChild(el("div", "health-item__name", item.name));

      const details = [];
      if (item.days_remaining !== null && item.days_remaining !== undefined) {
        const d = Number(item.days_remaining);
        if (Number.isFinite(d)) {
          details.push(d <= 0 ? `已过期 ${Math.abs(d)} 天` : `剩余 ${d} 天`);
        }
      }
      if (item.expires_at) {
        details.push(`到期 ${formatDateTime(item.expires_at)}`);
      }
      if (item.message) {
        details.push(item.message);
      }
      if (details.length) {
        card.appendChild(el("div", "health-item__detail", details.join(" · ")));
      }
      grid.appendChild(card);
    }

    container.appendChild(grid);
  }

  function resolveHealthStatus(item) {
    const raw = (item.status || "").toLowerCase();
    const days = item.days_remaining !== null && item.days_remaining !== undefined
      ? Number(item.days_remaining)
      : NaN;

    if (raw === "critical" || raw === "expired" || raw === "error" || (Number.isFinite(days) && days <= 7)) {
      return { label: "需立即处理", pillClass: "pill--danger" };
    }
    if (raw === "warning" || raw === "warn" || (Number.isFinite(days) && days <= 30)) {
      return { label: "即将到期", pillClass: "pill--warn" };
    }
    return { label: "正常", pillClass: "pill--safe" };
  }

  // Render App Cards
  function renderApps() {
    const listEl = $("app-list");
    listEl.replaceChildren();

    if (!state.apps.length) {
      const empty = el("div", "empty-state");
      empty.appendChild(el("p", "", "当前暂无可安装的家庭应用，请稍后刷新查看。"));
      listEl.appendChild(empty);
      return;
    }

    const isOwner = state.user && state.user.role === "owner";

    for (const app of state.apps) {
      const card = el("article", "app-card");
      card.dataset.slug = app.slug;

      const top = el("div", "app-card__top");

      // Icon box
      const iconBox = el("div", "app-icon-box");
      const fallbackLetter = (app.display_name || app.slug).slice(0, 1).toUpperCase();
      const trimmedIconUrl = typeof app.icon_url === "string" ? app.icon_url.trim() : "";
      if (isSafeImageUrl(trimmedIconUrl)) {
        const img = document.createElement("img");
        img.src = trimmedIconUrl;
        img.alt = `${app.display_name} 图标`;
        img.width = 64;
        img.height = 64;
        img.loading = "lazy";
        img.addEventListener("error", () => {
          iconBox.replaceChildren(document.createTextNode(fallbackLetter));
        });
        iconBox.appendChild(img);
      } else {
        iconBox.textContent = fallbackLetter;
      }
      top.appendChild(iconBox);

      // Info column
      const info = el("div", "app-card__info");
      const titleRow = el("div", "app-card__title-row");
      titleRow.appendChild(el("h2", "app-card__name", app.display_name));

      if (isOwner) {
        if (app.audience === "owner_only") {
          titleRow.appendChild(el("span", "pill pill--owner", "仅主人可见"));
        } else {
          titleRow.appendChild(el("span", "pill pill--neutral", "家庭可见"));
        }
      }
      info.appendChild(titleRow);

      const cur = app.current_release;
      const meta = el("div", "app-card__meta");
      if (cur && (cur.version || cur.build_number !== null)) {
        const verParts = [];
        if (cur.version) verParts.push(`v${cur.version}`);
        if (cur.build_number !== null && cur.build_number !== undefined) {
          verParts.push(`Build ${cur.build_number}`);
        }
        meta.appendChild(el("span", "pill pill--neutral", verParts.join(" · ")));

        const sizeStr = formatBytes(cur.ipa_size_bytes);
        if (sizeStr) meta.appendChild(el("span", "", sizeStr));

        const timeStr = formatDateTime(cur.created_at || app.updated_at);
        if (timeStr) meta.appendChild(el("span", "", `更新于 ${timeStr}`));
      } else {
        meta.appendChild(el("span", "", "暂未发布可用版本"));
      }
      info.appendChild(meta);

      // Green save-safety trust pill
      const trustRow = el("div", "app-card__trust");
      trustRow.appendChild(el("span", "pill pill--safe", "✓ 原位更新 · 存档保留"));
      if (isOwner && cur && cur.signing_method) {
        trustRow.appendChild(el("span", "pill pill--neutral", signingMethodLabel(cur.signing_method)));
      }
      info.appendChild(trustRow);

      top.appendChild(info);
      card.appendChild(top);

      // Release notes
      if (cur && cur.release_notes) {
        const notesBox = el("div", "app-card__notes");
        notesBox.appendChild(el("span", "app-card__notes-label", "本次更新说明"));
        notesBox.appendChild(document.createTextNode(cur.release_notes));
        card.appendChild(notesBox);
      }

      // Action buttons
      const actions = el("div", "app-card__actions");
      const installBtn = el("button", "btn btn--primary btn--install", "一键安装 / 更新");
      installBtn.type = "button";
      if (!cur) {
        installBtn.disabled = true;
        installBtn.textContent = "暂未发布版本";
      } else {
        installBtn.addEventListener("click", () => {
          handleInstallClick(app, cur.release_id || null, installBtn);
        });
      }
      actions.appendChild(installBtn);

      if (isOwner) {
        const isExpanded = state.expandedSlugs.has(app.slug);
        const historyBtn = el(
          "button",
          "btn btn--secondary",
          isExpanded ? "收起版本历史" : "版本历史"
        );
        historyBtn.type = "button";
        historyBtn.setAttribute("aria-expanded", String(isExpanded));
        historyBtn.addEventListener("click", () => toggleReleaseHistory(app, historyBtn, card));
        actions.appendChild(historyBtn);
      }

      card.appendChild(actions);

      // Owner Version History Drawer container
      if (isOwner) {
        const drawer = el("div", "history-drawer");
        drawer.dataset.drawerFor = app.slug;
        drawer.hidden = !state.expandedSlugs.has(app.slug);
        if (!drawer.hidden) {
          renderHistoryDrawerContent(app, drawer);
        }
        card.appendChild(drawer);
      }

      listEl.appendChild(card);
    }
  }

  // Install flow
  async function handleInstallClick(app, releaseId, buttonEl) {
    const originalText = buttonEl.textContent;
    buttonEl.disabled = true;
    buttonEl.replaceChildren(el("span", "spinner spinner--sm"), document.createTextNode("正在准备安装链接…"));

    try {
      const payload = releaseId ? { release_id: releaseId } : {};
      const res = await apiFetch(
        `/api/v1/portal/apps/${encodeURIComponent(app.slug)}/install-link`,
        { method: "POST", body: payload }
      );

      if (res.status === 401) {
        showGate("登录状态已过期，请重新输入访问码");
        return;
      }

      if (!res.ok || !res.data || !isSafeInstallUrl(res.data.install_url)) {
        const msg = extractErrorMessage(res.data, "无法生成安装链接，请稍后重试");
        showToast(msg, 4000);
        return;
      }

      const installUrl = res.data.install_url;
      $("install-modal-title").textContent = `正在安装 ${app.display_name}`;
      $("install-modal-inapp-warn").hidden = !state.inAppBrowser;
      const retryLink = $("install-retry-link");
      retryLink.setAttribute("href", installUrl);

      openModal("install-modal");

      // Let the guidance modal paint before triggering iOS itms-services:// prompt.
      if (!state.inAppBrowser) {
        window.setTimeout(() => {
          window.location.href = installUrl;
        }, 80);
      }
    } catch (_err) {
      showToast("网络连接异常，请检查网络后重试", 4000);
    } finally {
      buttonEl.disabled = false;
      buttonEl.textContent = originalText;
    }
  }

  // Owner Version History Drawer
  function findDrawerForSlug(slug) {
    const drawers = document.querySelectorAll("[data-drawer-for]");
    for (const node of drawers) {
      if (node.dataset.drawerFor === slug) return node;
    }
    return null;
  }

  async function toggleReleaseHistory(app, buttonEl, cardEl) {
    const drawer = cardEl.querySelector(".history-drawer") || findDrawerForSlug(app.slug);
    if (!drawer) return;

    const willExpand = !state.expandedSlugs.has(app.slug);
    if (!willExpand) {
      state.expandedSlugs.delete(app.slug);
      drawer.hidden = true;
      buttonEl.textContent = "版本历史";
      buttonEl.setAttribute("aria-expanded", "false");
      return;
    }

    state.expandedSlugs.add(app.slug);
    drawer.hidden = false;
    buttonEl.textContent = "收起版本历史";
    buttonEl.setAttribute("aria-expanded", "true");

    await loadReleasesForApp(app, drawer);
  }

  async function loadReleasesForApp(app, drawer) {
    drawer.replaceChildren(el("p", "health-empty", "正在加载版本历史…"));
    try {
      const res = await apiFetch(
        `/api/v1/portal/apps/${encodeURIComponent(app.slug)}/releases`
      );
      if (res.status === 401) {
        showGate("登录状态已过期，请重新输入访问码");
        return;
      }
      if (!res.ok) {
        drawer.replaceChildren(
          el("div", "alert-inline", extractErrorMessage(res.data, "加载版本历史失败"))
        );
        return;
      }
      const releases = normalizeReleasesPayload(res.data);
      state.releasesBySlug.set(app.slug, releases);
      renderHistoryDrawerContent(app, drawer);
    } catch (_err) {
      drawer.replaceChildren(el("div", "alert-inline", "网络异常，无法加载版本历史"));
    }
  }

  function renderHistoryDrawerContent(app, drawer) {
    drawer.replaceChildren();
    const releases = state.releasesBySlug.get(app.slug);
    if (!releases) {
      loadReleasesForApp(app, drawer);
      return;
    }
    if (!releases.length) {
      drawer.appendChild(el("p", "health-empty", "暂无历史发布记录。"));
      return;
    }

    const list = el("div", "history-list");
    for (const rel of releases) {
      const row = el("div", "history-row");

      const head = el("div", "history-row__head");
      const verLabel = `v${rel.version || "?"}` + (rel.build_number !== null ? ` (Build ${rel.build_number})` : "");
      head.appendChild(el("span", "history-row__ver", verLabel));

      const badges = el("div", "app-card__title-row");
      if (rel.is_current) {
        badges.appendChild(el("span", "pill pill--safe", "当前线上版本"));
      }
      if (rel.revoked) {
        badges.appendChild(el("span", "pill pill--danger", "已撤销"));
      }
      if (rel.channel && rel.channel !== "stable") {
        badges.appendChild(el("span", "pill pill--warn", rel.channel));
      }
      head.appendChild(badges);
      row.appendChild(head);

      const meta = el("div", "history-row__meta");
      if (rel.created_at) meta.appendChild(el("span", "", formatDateTime(rel.created_at)));
      const sz = formatBytes(rel.ipa_size_bytes);
      if (sz) meta.appendChild(el("span", "", sz));
      if (rel.signing_method) meta.appendChild(el("span", "", signingMethodLabel(rel.signing_method)));
      row.appendChild(meta);

      if (rel.release_notes) {
        row.appendChild(el("p", "history-row__notes", rel.release_notes));
      }

      if (!rel.revoked) {
        const rowActions = el("div", "history-row__actions");

        const qrBtn = el("button", "btn btn--secondary btn--sm", "生成此版本安装二维码");
        qrBtn.type = "button";
        qrBtn.addEventListener("click", () => openReleaseQrModal(app, rel, qrBtn));
        rowActions.appendChild(qrBtn);

        if (!rel.is_current) {
          const rbBtn = el("button", "btn btn--danger-outline btn--sm", "回滚到此版本");
          rbBtn.type = "button";
          rbBtn.addEventListener("click", () => requestRollback(app, rel, drawer));
          rowActions.appendChild(rbBtn);
        }

        row.appendChild(rowActions);
      }

      list.appendChild(row);
    }

    drawer.appendChild(list);
  }

  // Owner Local QR Code Modal
  async function openReleaseQrModal(app, rel, btnEl) {
    const orig = btnEl.textContent;
    btnEl.disabled = true;
    btnEl.textContent = "生成中…";

    try {
      const res = await apiFetch(
        `/api/v1/portal/apps/${encodeURIComponent(app.slug)}/install-link`,
        { method: "POST", body: { release_id: rel.release_id } }
      );

      if (res.status === 401) {
        showGate("登录状态已过期，请重新输入访问码");
        return;
      }

      if (!res.ok || !res.data || !isSafeInstallUrl(res.data.install_url)) {
        showToast(extractErrorMessage(res.data, "生成签名安装链接失败"), 4000);
        return;
      }

      state.qrContext = {
        appName: app.display_name,
        versionLabel: `v${rel.version || "?"} (Build ${rel.build_number ?? "?"})`,
        installUrl: res.data.install_url,
        portalUrl: `${window.location.origin}/`,
        expiresAt: res.data.expires_at || "",
      };
      state.qrActiveTab = "install";

      $("qr-modal-title").textContent = `${app.display_name} ${state.qrContext.versionLabel}`;
      $("qr-direct-install-btn").setAttribute("href", state.qrContext.installUrl);
      renderQrModalView();
      openModal("qr-modal");
    } catch (_err) {
      showToast("网络异常，无法生成二维码", 3500);
    } finally {
      btnEl.disabled = false;
      btnEl.textContent = orig;
    }
  }

  function renderQrModalView() {
    const ctx = state.qrContext;
    if (!ctx) return;

    const isInstallTab = state.qrActiveTab === "install";
    $("qr-tab-install").setAttribute("aria-selected", String(isInstallTab));
    $("qr-tab-portal").setAttribute("aria-selected", String(!isInstallTab));

    const targetUrl = isInstallTab ? ctx.installUrl : ctx.portalUrl;
    const ecc = isInstallTab ? "L" : "M";
    const frame = $("qr-frame");
    frame.replaceChildren();

    if (window.LocalQRCode && typeof window.LocalQRCode.toSVG === "function") {
      try {
        const svgStr = window.LocalQRCode.toSVG(targetUrl, {
          ecc,
          margin: 4,
          size: 228,
          title: `${ctx.appName} ${ctx.versionLabel} 二维码`,
        });
        const parsed = new DOMParser().parseFromString(svgStr, "image/svg+xml");
        const svgNode = parsed.documentElement;
        if (svgNode && svgNode.nodeName.toLowerCase() === "svg") {
          frame.appendChild(document.importNode(svgNode, true));
        }
      } catch (_err) {
        frame.appendChild(el("p", "health-empty", "二维码渲染失败，请使用下方复制链接功能。"));
      }
    } else {
      frame.appendChild(el("p", "health-empty", "本地二维码模块未加载。"));
    }

    const expNote = ctx.expiresAt ? `（短时签名链接有效期至 ${formatTimeOnly(ctx.expiresAt)}）` : "";
    $("qr-caption").textContent = isInstallTab
      ? `本机离线生成 · 扫码可获取该版本签名安装链接${expNote}`
      : "本机离线生成 · iPhone 相机扫码可直接用 Safari 打开家庭应用中心";
  }

  async function copyText(text) {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      try {
        await navigator.clipboard.writeText(text);
        return true;
      } catch (_err) {
        // Fallback below
      }
    }
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      document.body.removeChild(ta);
      return ok;
    } catch (_err2) {
      return false;
    }
  }

  // Owner Rollback Flow (LAN / Tailscale admin endpoint)
  async function requestRollback(app, rel, drawer) {
    const label = `${app.display_name} v${rel.version || "?"} (Build ${rel.build_number ?? "?"})`;
    const confirmed = window.confirm(
      `确定回滚到 ${label}？\n仅原子切换当前线上生效版本指针，不影响历史包与设备存档。`
    );
    if (!confirmed) return;

    await executeRollback(app, rel, drawer);
  }

  async function executeRollback(app, rel, drawer) {
    const headers = {};
    if (state.adminToken) {
      headers.Authorization = `Bearer ${state.adminToken}`;
    }

    try {
      const res = await apiFetch(
        `/api/v1/admin/apps/${encodeURIComponent(app.slug)}/rollback`,
        {
          method: "POST",
          headers,
          body: { release_id: rel.release_id },
        }
      );

      if (res.status === 403) {
        showToast("管理操作请在内网 / Tailscale 入口使用", 4500);
        return false;
      }

      if (res.status === 401) {
        state.pendingRollback = { app, rel, drawer };
        $("admin-token-error").hidden = true;
        $("admin-token-input").value = "";
        openModal("admin-token-modal");
        $("admin-token-input").focus();
        return false;
      }

      if (!res.ok) {
        showToast(extractErrorMessage(res.data, "回滚失败，请稍后重试"), 4000);
        return false;
      }

      showToast(`已回滚 ${app.display_name} 到 v${rel.version} (Build ${rel.build_number})`);
      await loadPortalApps();
      // Refresh currently open drawer if still present
      const newDrawer = findDrawerForSlug(app.slug);
      if (newDrawer && state.expandedSlugs.has(app.slug)) {
        await loadReleasesForApp(app, newDrawer);
      }
      return true;
    } catch (_err) {
      showToast("网络异常，回滚请求未完成", 4000);
      return false;
    }
  }

  // Data loading
  async function loadPortalApps() {
    const errEl = $("portal-error");
    errEl.hidden = true;

    try {
      const res = await apiFetch("/api/v1/portal/apps");
      if (res.status === 401) {
        showGate("登录状态已过期，请重新输入访问码");
        return;
      }
      if (!res.ok) {
        errEl.textContent = extractErrorMessage(res.data, "获取应用列表失败，请稍后刷新");
        errEl.hidden = false;
        return;
      }

      const normalized = normalizeAppsPayload(res.data);
      state.apps = normalized.apps;
      state.health = normalized.health;

      renderHealthPanel();
      renderApps();
    } catch (_err) {
      errEl.textContent = "网络连接失败，请稍后点击右上角「刷新」重试";
      errEl.hidden = false;
    }
  }

  // Authentication flows
  async function handleLoginSubmit(event) {
    event.preventDefault();
    const pinInput = $("pin-input");
    const submitBtn = $("login-submit-btn");
    const gateErr = $("gate-error");

    const pin = (pinInput.value || "").trim();
    if (!pin) {
      gateErr.textContent = "请输入访问码";
      gateErr.hidden = false;
      pinInput.focus();
      return;
    }

    gateErr.hidden = true;
    submitBtn.disabled = true;
    submitBtn.textContent = "验证中…";

    try {
      const res = await apiFetch("/api/v1/auth/login", {
        method: "POST",
        body: { pin },
      });

      if (res.status === 429) {
        gateErr.textContent = "尝试次数过多，请 5 分钟后再试";
        gateErr.hidden = false;
        return;
      }

      if (!res.ok) {
        gateErr.textContent = extractErrorMessage(res.data, "访问码不正确，请重试");
        gateErr.hidden = false;
        pinInput.select();
        return;
      }

      pinInput.value = "";
      state.user = {
        authenticated: true,
        role: (res.data && res.data.role) || "family",
        member_name: (res.data && res.data.member_name) || "",
      };

      // Confirm session via /api/v1/auth/me to keep role/member canonical
      const me = await apiFetch("/api/v1/auth/me");
      if (me.ok && me.data && me.data.authenticated) {
        state.user = me.data;
      }

      showPortal();
      await loadPortalApps();
    } catch (_err) {
      gateErr.textContent = "网络连接失败，请检查网络后重试";
      gateErr.hidden = false;
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = "进入";
    }
  }

  async function handleLogout() {
    try {
      await apiFetch("/api/v1/auth/logout", { method: "POST" });
    } catch (_err) {
      // Clear local view regardless of network status
    }
    $("pin-input").value = "";
    showGate("");
    showToast("已安全退出");
  }

  async function bootstrap() {
    state.inAppBrowser = detectInAppBrowser();
    $("inapp-guard").hidden = !state.inAppBrowser;

    // Register Service Worker (static shell only; APIs & OTA are strictly network-only in sw.js)
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {});
    }

    // Support both ?magic=<token> (query param) and #magic=<token> (hash fragment)
    const params = new URLSearchParams(window.location.search);
    let magicToken = params.get("magic");
    if (magicToken === null && window.location.hash) {
      const hashStr = window.location.hash.replace(/^#/, "");
      const hashParams = new URLSearchParams(hashStr);
      if (hashParams.has("magic")) {
        magicToken = hashParams.get("magic");
      }
    }

    let redeemedMagic = false;
    if (magicToken !== null) {
      // Immediately scrub ?magic=... / #magic=... from address bar and browser history
      window.history.replaceState({}, "", window.location.pathname);

      const trimmed = magicToken.trim();
      if (trimmed) {
        showLoading("正在验证家庭邀请链接…");
        try {
          const magicRes = await apiFetch("/api/v1/auth/magic", {
            method: "POST",
            body: { token: trimmed },
          });
          if (!magicRes.ok) {
            const msg =
              magicRes.status === 429
                ? "验证尝试过多，请稍后再试"
                : extractErrorMessage(magicRes.data, "邀请链接已失效或已撤销，请输入访问码继续");
            showGate(msg);
            return;
          }
          redeemedMagic = true;
        } catch (_err) {
          showGate("网络异常，无法验证邀请链接，请输入访问码或稍后重试");
          return;
        }
      }
    }

    showLoading("正在验证访问状态…");
    try {
      const meRes = await apiFetch("/api/v1/auth/me");
      if (meRes.ok && meRes.data && meRes.data.authenticated) {
        state.user = meRes.data;
        showPortal();
        await loadPortalApps();
      } else {
        showGate(
          redeemedMagic
            ? "邀请链接已验证，但浏览器未保存登录 Cookie，请使用 HTTPS 并在 Safari 中打开"
            : ""
        );
      }
    } catch (_err) {
      showGate("无法连接服务器，请检查网络后重试");
    }
  }

  // Event bindings
  function bindEvents() {
    $("login-form").addEventListener("submit", handleLoginSubmit);

    const pinInput = $("pin-input");
    const pinToggle = $("pin-toggle-btn");
    pinToggle.addEventListener("click", () => {
      const showing = pinInput.type === "text";
      pinInput.type = showing ? "password" : "text";
      pinToggle.textContent = showing ? "显示" : "隐藏";
      pinToggle.setAttribute("aria-pressed", String(!showing));
      pinToggle.setAttribute("aria-label", showing ? "显示访问码" : "隐藏访问码");
    });

    $("refresh-btn").addEventListener("click", async () => {
      state.releasesBySlug.clear();
      await loadPortalApps();
      showToast("已刷新应用列表", 1800);
    });

    $("logout-btn").addEventListener("click", handleLogout);

    // QR Modal tabs & copy
    $("qr-tab-install").addEventListener("click", () => {
      state.qrActiveTab = "install";
      renderQrModalView();
    });
    $("qr-tab-portal").addEventListener("click", () => {
      state.qrActiveTab = "portal";
      renderQrModalView();
    });
    $("qr-copy-btn").addEventListener("click", async () => {
      if (!state.qrContext) return;
      const target =
        state.qrActiveTab === "install"
          ? state.qrContext.installUrl
          : state.qrContext.portalUrl;
      const copied = await copyText(target);
      showToast(copied ? "链接已复制到剪贴板" : "复制失败，请手动长按复制");
    });

    // Admin token modal submit (in-memory only)
    $("admin-token-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      const input = $("admin-token-input");
      const errBox = $("admin-token-error");
      const token = (input.value || "").trim();
      if (!token) {
        errBox.textContent = "请输入 Admin Token";
        errBox.hidden = false;
        return;
      }
      errBox.hidden = true;
      state.adminToken = token;
      input.value = "";

      const pending = state.pendingRollback;
      state.pendingRollback = null;
      closeModal("admin-token-modal");

      if (pending) {
        const ok = await executeRollback(pending.app, pending.rel, pending.drawer);
        if (!ok && state.pendingRollback) {
          // 401 again -> token invalid
          state.adminToken = "";
          $("admin-token-error").textContent = "Admin Token 验证未通过，请重新输入";
          $("admin-token-error").hidden = false;
        }
      }
    });

    // Modal close buttons & backdrop clicks
    document.querySelectorAll("[data-close-modal]").forEach((btn) => {
      btn.addEventListener("click", () => {
        closeModal(btn.getAttribute("data-close-modal"));
      });
    });

    document.querySelectorAll(".modal-backdrop").forEach((backdrop) => {
      backdrop.addEventListener("click", (event) => {
        if (event.target === backdrop) {
          closeModal(backdrop.id);
        }
      });
    });

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        closeAllModals();
      }
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    bindEvents();
    bootstrap();
  });
})();
