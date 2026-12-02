(() => {
  "use strict";

  const nowDate = new Date();

  const state = {
    activeTab: "events",
    grade: "all",
    major: "all",
    onlySuitable: false,
    customKeywords: [],
    keywordMaxAgeDays: 30,
    priority: "",
    category: "",
    sourceId: "",
    q: "",
    sort: "deadline",
    unreadOnly: false,
    starredOnly: false,
    includeDismissed: false,
    showExpiredTimeline: false,
    recycleStage: "all",
    recycleSource: "",
    recycleQ: "",
    eventsCache: [],
    starredCache: [],
    keywordMatchesCache: [],
    keywordAlertsCache: [],
    startupAlertChecked: false,
    calYear: nowDate.getFullYear(),
    calMonth: nowDate.getMonth(), // 0-indexed
    selectedCalDate: "",
  };

  const $ = (id) => document.getElementById(id);

  function escapeHtml(text) {
    return String(text || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function showToast(message, type = "info") {
    const container = $("toastContainer");
    const el = document.createElement("div");
    el.className = `toast ${type === "ok" ? "toast-ok" : type === "err" ? "toast-err" : ""}`;
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => el.remove(), 3600);
  }

  async function apiJson(url, options = {}) {
    let resp;
    try {
      resp = await fetch(url, {
        headers: { "Content-Type": "application/json", ...(options.headers || {}) },
        ...options,
      });
    } catch (netErr) {
      throw new Error("无法连接本地看板服务，请确认 start_dashboard.bat 黑框未关闭（可最小化）");
    }
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      const err = new Error(data.detail || `请求失败 (${resp.status})`);
      err.status = resp.status;
      throw err;
    }
    return data;
  }

  function statusLabel(status, sourceId = "") {
    if (status === "offline") {
      return sourceId === "szu_board" ? "离线/非校园网" : "连接超时";
    }
    const map = {
      ok: "正常",
      auth_expired: "登录已过期",
      rate_limited: "频控冷却中",
      empty: "空源/未配置",
      error: "异常",
      never: "待首次同步",
    };
    return map[status] || status;
  }

  function formatCountdown(daysLeft, isExpired, earliestStr) {
    if (!earliestStr) return "";
    if (isExpired) {
      return `<span class="countdown-pill countdown-expired">已截止 · ${escapeHtml(earliestStr)}</span>`;
    }
    if (daysLeft === 0) {
      return `<span class="countdown-pill countdown-urgent">T-0D 今日截止 · ${escapeHtml(earliestStr)}</span>`;
    }
    if (daysLeft <= 3) {
      return `<span class="countdown-pill countdown-urgent">T-${daysLeft}D 仅剩 ${daysLeft} 天 · ${escapeHtml(earliestStr)}</span>`;
    }
    if (daysLeft <= 7) {
      return `<span class="countdown-pill countdown-soon">T-${daysLeft}D 还有 ${daysLeft} 天 · ${escapeHtml(earliestStr)}</span>`;
    }
    return `<span class="countdown-pill countdown-normal">T-${daysLeft}D 还有 ${daysLeft} 天 · ${escapeHtml(earliestStr)}</span>`;
  }

  function priorityLabel(p) {
    if (p === "P0") return "P0 // 紧急必看";
    if (p === "P1") return "P1 // 重要关注";
    return "P2 // 一般参考";
  }

  function gradeTagHtml(ev) {
    if (!ev.grade_reason_tag) return "";
    let cls = "pill-grade-info";
    if (!ev.grade_suitable || ev.grade_downgraded) {
      cls = "pill-grade-muted";
    } else if (ev.grade_reason_tag.includes("🔥") || ev.grade_upgraded) {
      cls = "pill-grade-boost";
    }
    return `<span class="pill ${cls}">${escapeHtml(ev.grade_reason_tag)}</span>`;
  }

  function majorTagHtml(ev) {
    if (!ev.major_matched || !ev.major_badge_tag) return "";
    const terms = (ev.major_matched_terms || []).join("、");
    const tip = terms
      ? `专业相关性加权 (+${ev.major_boost_score || 0}) · 命中词：${terms}`
      : `专业相关性加权 (+${ev.major_boost_score || 0})`;
    return `<span class="pill pill-major-match" title="${escapeHtml(tip)}">${escapeHtml(ev.major_badge_tag)}</span>`;
  }

  function keywordTagHtml(ev) {
    const kws = ev.matched_keywords || [];
    if (!kws.length) return "";
    const label = kws.slice(0, 3).join(" / ");
    const hiTag = ev.is_keyword_high_match ? " · 高度匹配提权P0" : "";
    return `<span class="pill pill-keyword-match" title="命中自定义重点关注词：${escapeHtml(kws.join("、"))}${hiTag}">🎯 命中关注词: ${escapeHtml(label)}</span>`;
  }

  function dateSpanHtml(ev) {
    if (!ev.start_at && !ev.earliest_deadline) return "";
    const parts = [];
    if (ev.start_at) {
      parts.push(`<span>START // <strong>${escapeHtml(ev.start_at)}</strong></span>`);
    }
    if (ev.earliest_deadline) {
      parts.push(`<span>DEADLINE // <strong>${escapeHtml(ev.earliest_deadline)}</strong></span>`);
    }
    return `<div class="date-span-bar">${parts.join(" <span>→</span> ")}</div>`;
  }

  function toDatetimeLocalValue(str) {
    if (!str) return "";
    return String(str).trim().replace(" ", "T").slice(0, 16);
  }

  function fromDatetimeLocalValue(val) {
    if (!val) return "";
    return String(val).trim().replace("T", " ").slice(0, 16);
  }

  function dateOnlyKey(dtStr) {
    if (!dtStr) return "";
    return String(dtStr).trim().slice(0, 10);
  }

  function formatYmd(year, month0, day) {
    const m = String(month0 + 1).padStart(2, "0");
    const d = String(day).padStart(2, "0");
    return `${year}-${m}-${d}`;
  }

  /* ================== 年级、专业与自定义关注词偏好 ================== */
  async function loadPreferences() {
    const prefs = await apiJson("/api/preferences");
    state.grade = prefs.grade || "all";
    state.major = prefs.major || "all";
    state.onlySuitable = Boolean(prefs.only_suitable);
    state.customKeywords = Array.isArray(prefs.custom_keywords) ? prefs.custom_keywords : [];
    state.keywordMaxAgeDays = Number(prefs.keyword_max_age_days) || 30;
    $("gradeSelect").value = state.grade;
    if ($("majorSelect")) {
      $("majorSelect").value = state.major;
    }
    if ($("keywordAgeSelect")) {
      $("keywordAgeSelect").value = String(state.keywordMaxAgeDays);
    }
    $("checkOnlySuitable").checked = state.onlySuitable;
    updateKeywordCountBadges();
  }

  function updateKeywordCountBadges() {
    const kwCount = state.customKeywords.length;
    if ($("quickKwCount")) $("quickKwCount").textContent = String(kwCount);
    if ($("tabBadgeKeywords")) $("tabBadgeKeywords").textContent = String(kwCount);
  }

  async function saveGradePreferences(trigger = "grade") {
    const saved = await apiJson("/api/preferences", {
      method: "PUT",
      body: JSON.stringify({
        grade: state.grade,
        major: state.major,
        only_suitable: state.onlySuitable,
        custom_keywords: state.customKeywords,
        keyword_max_age_days: state.keywordMaxAgeDays,
      }),
    });
    state.customKeywords = Array.isArray(saved.custom_keywords) ? saved.custom_keywords : [];
    state.keywordMaxAgeDays = Number(saved.keyword_max_age_days) || 30;
    if ($("keywordAgeSelect")) {
      $("keywordAgeSelect").value = String(state.keywordMaxAgeDays);
    }
    updateKeywordCountBadges();
    if (trigger === "major") {
      const mLabel = saved.major_label || state.major;
      const hint = state.major === "all" ? "" : "（仅加强本专业相关性权重，其他通知不变）";
      showToast(`🎯 已设置专业为「${mLabel}」${hint}`, "ok");
    } else if (trigger === "keywords") {
      showToast(`🎯 已保存 ${state.customKeywords.length} 个自定义关注词（匹配近 ${state.keywordMaxAgeDays} 天未截止通知）`, "ok");
    } else if (trigger === "keyword_age") {
      showToast(`⏱️ 已将自定义关注词匹配时效调整为「近 ${state.keywordMaxAgeDays} 天」（已截止旧闻自动排除）`, "ok");
    } else {
      const label = saved.grade_label || state.grade;
      const filterMsg = state.onlySuitable && state.grade !== "all" ? "（仅显示本年级适用项）" : "";
      showToast(`🎓 已切换为「${label}」视图${filterMsg}`, "ok");
    }
    await Promise.all([loadStats(), loadEvents(), loadStarredCalendar(), loadKeywordMatches()]);
  }

  /* ================== 统计与信源状态 ================== */
  function applySiteBranding(siteCfg) {
    if (!siteCfg || typeof siteCfg !== "object") return;
    if (siteCfg.page_title) document.title = siteCfg.page_title;
    const ribbonTagEl = document.querySelector(".ribbon-tag");
    const ribbonTitleEl = document.querySelector(".ribbon-title");
    const eyebrowEl = document.querySelector(".brand-eyebrow");
    const titleEl = document.querySelector(".brand-title");
    const subEl = document.querySelector(".brand-subtitle");
    if (ribbonTagEl && siteCfg.ribbon_tag) ribbonTagEl.textContent = siteCfg.ribbon_tag;
    if (ribbonTitleEl && siteCfg.ribbon_title) ribbonTitleEl.textContent = siteCfg.ribbon_title;
    if (eyebrowEl && siteCfg.eyebrow) eyebrowEl.textContent = siteCfg.eyebrow;
    if (titleEl && siteCfg.app_name) titleEl.textContent = siteCfg.app_name;
    if (subEl && siteCfg.subtitle) subEl.textContent = siteCfg.subtitle;
  }

  async function loadStats() {
    const data = await apiJson("/api/stats");
    applySiteBranding(data.site);
    $("statImportant").textContent = data.important_events;
    $("statUpcoming7d").textContent = data.upcoming_7d_count;
    $("statFiltered").textContent = data.filtered_total;
    $("statFilterRate").textContent = `拦截率 ${data.filter_rate}%`;

    const pc = data.priority_counts || {};
    $("statPriorityBreakdown").innerHTML = `
      <span class="mini-badge p0">P0: ${pc.P0 || 0}</span>
      <span class="mini-badge p1">P1: ${pc.P1 || 0}</span>
      <span class="mini-badge p2">P2: ${pc.P2 || 0}</span>
    `;
    $("statUnreadSub").textContent = `未办结共 ${data.unread_count} 项 · 星标日历 ${data.starred_count} 项`;

    const fb = data.filtered_breakdown || {};
    $("statFilterBreakdown").textContent =
      `L1硬拦: ${fb.filtered_l1 || 0} · L2噪音: ${fb.filtered_l2 || 0} · L3语义: ${fb.filtered_l3 || 0}`;

    const isDeepSeek = data.llm_mode === "deepseek";
    $("llmModePill").textContent = isDeepSeek ? "DEEPSEEK_ACTIVE" : "RULE_FALLBACK";
    $("llmModePill").className = `pill ${isDeepSeek ? "pill-grade-info" : "pill-neutral"}`;
    $("statEngine").textContent = isDeepSeek ? `${data.llm_model}` : "本地规则回退";

    const pch = data.push_channels || {};
    const enabledPush = [];
    if (pch.pushplus) enabledPush.push("PushPlus");
    if (pch.email_smtp) enabledPush.push("QQ邮箱/SMTP");
    if (pch.wecom_bot) enabledPush.push("企微机器人");
    if (pch.serverchan) enabledPush.push("Server酱");
    $("statPushChannels").textContent = enabledPush.length
      ? `已启推送：${enabledPush.join(" / ")}`
      : "推送未配置（点击右上角「🔔 测试推送」查看免企微30秒配置指引）";

    $("tabBadgeEvents").textContent = data.important_events;
    $("tabBadgeStarred").textContent = data.starred_count;
    $("tabBadgeRecycle").textContent = data.filtered_total;

    const dismissedCount = data.dismissed_events || 0;
    const dismissLabel = $("labelIncludeDismissed");
    if (dismissLabel) {
      dismissLabel.textContent = `不感兴趣 (${dismissedCount})`;
    }

    const demoBanner = $("demoBanner");
    if (demoBanner) {
      if (data.has_demo_data) {
        $("demoBannerMsg").textContent =
          `当前展示包含模拟演示数据（用于预览交互效果，共 ${data.demo_count || 0} 条模拟记录）`;
        demoBanner.classList.remove("hidden");
      } else {
        demoBanner.classList.add("hidden");
      }
    }

    const pillsHtml = (data.sources || [])
      .map((s) => {
        const labelText = statusLabel(s.last_status, s.source_id);
        const tip = [
          `${s.source_name}`,
          `状态：${labelText}`,
          s.last_sync_at ? `上次同步：${s.last_sync_at}` : "尚未同步",
          s.total_fetched ? `累计抓取：${s.total_fetched} 条` : "",
          s.last_error ? `提示：${s.last_error}` : "",
        ]
          .filter(Boolean)
          .join("\n");
        const needsSzuLogin =
          s.source_id === "szu_board" && s.last_status !== "ok";
        const loginBtnHtml = needsSzuLogin
          ? `<button class="btn-szu-login" data-action="szu-board-login" type="button" title="弹出深大统一身份认证窗口扫码续期（勾选7天免登录可自动换票）">🔑 扫码续期</button>`
          : "";
        return `
          <span class="source-pill status-${escapeHtml(s.last_status)}" title="${escapeHtml(tip)}">
            <span class="status-dot"></span>
            <span>${escapeHtml(s.short_label)}</span>
            <span class="muted" style="margin:0;font-size:11.5px;">${escapeHtml(labelText)}</span>
            ${loginBtnHtml}
          </span>
        `;
      })
      .join("");
    $("sourcePills").innerHTML = pillsHtml;
  }

  /* ================== 视图一：重点待办与比赛流 ================== */
  async function loadEvents() {
    const params = new URLSearchParams();
    if (state.priority) params.set("priority", state.priority);
    if (state.category) params.set("category", state.category);
    if (state.sourceId) params.set("source_id", state.sourceId);
    if (state.q) params.set("q", state.q);
    if (state.unreadOnly) params.set("unread_only", "true");
    if (state.starredOnly) params.set("starred_only", "true");
    params.set("include_dismissed", String(state.includeDismissed));
    params.set("grade", state.grade);
    params.set("major", state.major);
    params.set("only_suitable", String(state.onlySuitable));
    params.set("sort", state.sort);

    const data = await apiJson(`/api/events?${params.toString()}`);
    state.eventsCache = data.items || [];
    renderEvents(state.eventsCache);
    renderTimeline(state.eventsCache);
  }

  function renderEventCardHtml(ev, drawerPrefix = "ev") {
    const effPrio = ev.effective_priority || ev.priority;
    const prioClass = `pill-${effPrio.toLowerCase()}`;
    const countdownHtml = formatCountdown(ev.days_left, ev.is_expired, ev.earliest_deadline);
    const aggHtml =
      ev.source_count > 1
        ? `<span class="pill pill-agg">聚合 ${ev.source_count} 信源</span>`
        : "";

    const deadlinesHtml = (ev.deadlines || []).length
      ? `<div class="deadlines-strip">
          ${ev.deadlines
            .map(
              (d) =>
                `<span class="deadline-chip"><span>${escapeHtml(d.label)}</span><strong>${escapeHtml(d.datetime)}</strong></span>`
            )
            .join("")}
        </div>`
      : "";

    const evidenceHtml = ev.evidence_quote
      ? `<div class="evidence-quote"><span class="evidence-label">[EVIDENCE]</span>${escapeHtml(ev.evidence_quote)}</div>`
      : "";

    const rawSourcesWithBody = (ev.sources || []).filter(
      (src) => src.content_text && String(src.content_text).trim()
    );
    const totalChars = rawSourcesWithBody.reduce(
      (acc, src) => acc + String(src.content_text || "").trim().length,
      0
    );
    const drawerId = `raw-drawer-${drawerPrefix}-${String(ev.event_key || ev.primary_curated_id).replace(/[^a-zA-Z0-9_-]/g, "_")}`;

    let rawDrawerSectionHtml = "";
    if (ev.evidence_quote || rawSourcesWithBody.length) {
      const rawBlocksHtml = rawSourcesWithBody.length
        ? rawSourcesWithBody
            .map(
              (src) => `
              <div class="raw-source-block">
                <div class="raw-source-header">
                  <div>
                    <span class="source-tag">${escapeHtml(src.source_label)}</span>
                    <strong>${escapeHtml(src.title || src.raw_title)}</strong>
                  </div>
                  <span class="muted" style="margin:0;">${escapeHtml(src.published_at || "")}</span>
                </div>
                <div class="raw-content-body">${escapeHtml(src.content_text)}</div>
              </div>
            `
            )
            .join("")
        : `<div class="muted">当前信源未返回正文全文，请点击下方原文链接查看网页详情。</div>`;

      const metaHint = totalChars > 0
        ? `RAW_TEXT // ${totalChars} 字${rawSourcesWithBody.length > 1 ? ` · ${rawSourcesWithBody.length} 源` : ""}`
        : "EVIDENCE_SLICE";

      rawDrawerSectionHtml = `
        <div class="raw-content-bar">
          <button class="btn-toggle-content" data-action="toggle-content" data-drawer-id="${escapeHtml(drawerId)}" type="button" aria-expanded="false">▸ 展开通知原文</button>
          <span class="raw-content-meta">${escapeHtml(metaHint)}</span>
        </div>
        <div id="${escapeHtml(drawerId)}" class="original-content-drawer hidden">
          ${evidenceHtml}
          ${rawBlocksHtml}
        </div>
      `;
    }

    const sourcesHtml = (ev.sources || [])
      .map(
        (src) => `
        <div class="source-link-row">
          <div>
            <span class="source-tag">${escapeHtml(src.source_label)}</span>
            <a href="${escapeHtml(src.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(src.title || src.raw_title)}</a>
          </div>
          <span class="muted" style="margin:0;">${escapeHtml(src.department || "")} ${escapeHtml(src.published_at || "")}</span>
        </div>
      `
      )
      .join("");

    const attachmentsHtml = (ev.attachments || []).length
      ? `<div class="attachments-row">
          ${ev.attachments
            .map(
              (att) =>
                `<a class="att-chip" href="${escapeHtml(att.url)}" target="_blank" rel="noopener noreferrer">📎 ${escapeHtml(att.name)}</a>`
            )
            .join("")}
        </div>`
      : "";

    const dismissBadgeHtml = ev.is_dismissed
      ? `<span class="pill pill-dismissed">🚫 已设不感兴趣</span>`
      : "";

    const dismissBtnHtml = ev.is_dismissed
      ? `<button class="btn btn-ghost btn-undismiss" data-action="dismiss" data-id="${ev.primary_curated_id}" data-val="false" type="button">↩ 恢复感兴趣</button>`
      : `<button class="btn btn-ghost btn-dismiss" data-action="dismiss" data-id="${ev.primary_curated_id}" data-val="true" type="button">🚫 不感兴趣</button>`;

    return `
      <article class="notice-card prio-${escapeHtml(effPrio)} ${ev.is_read ? "is-read" : ""} ${ev.is_dismissed ? "is-dismissed" : ""}" data-event-key="${escapeHtml(ev.event_key || "")}">
        <div class="card-header">
          <div class="card-badges">
            <span class="pill ${prioClass}">${escapeHtml(priorityLabel(effPrio))}</span>
            <span class="pill pill-cat">${escapeHtml(ev.category)}</span>
            ${keywordTagHtml(ev)}
            ${majorTagHtml(ev)}
            ${gradeTagHtml(ev)}
            ${aggHtml}
            ${dismissBadgeHtml}
            ${countdownHtml}
          </div>
          <div class="card-actions">
            <button class="btn btn-ghost ${ev.is_starred ? "active-star" : ""}" data-action="star" data-id="${ev.primary_curated_id}" data-val="${!ev.is_starred}" type="button">
              ${ev.is_starred ? "★ 已在个人日历" : "☆ 星标入日历"}
            </button>
            <button class="btn btn-ghost ${ev.is_read ? "active-read" : ""}" data-action="read" data-id="${ev.primary_curated_id}" data-val="${!ev.is_read}" type="button">
              ${ev.is_read ? "✓ 已办结" : "○ 标为已办结"}
            </button>
            ${dismissBtnHtml}
          </div>
        </div>

        <h3 class="card-title">${escapeHtml(ev.canonical_title)}</h3>
        ${dateSpanHtml(ev)}
        <p class="card-summary">${escapeHtml(ev.summary || "")}</p>
        ${ev.target_audience ? `<div class="muted" style="margin-bottom:6px;">🎯 适用对象：${escapeHtml(ev.target_audience)}</div>` : ""}
        ${deadlinesHtml}
        ${rawDrawerSectionHtml}

        <div class="sources-box">
          ${sourcesHtml}
          ${attachmentsHtml}
        </div>
      </article>
    `;
  }

  function renderEvents(items) {
    const container = $("eventsContainer");
    if (!items.length) {
      container.innerHTML = `
        <div class="empty-state">
          当前筛选条件下暂无重要通知。<br/>
          <span class="muted">可切换上方年级或筛选条件，或点击右上角「立即同步」拉取最新通知。</span>
        </div>
      `;
      return;
    }

    container.innerHTML = items.map((ev) => renderEventCardHtml(ev, "ev")).join("");
  }

  /* ================== 视图五：🎯 自定义关注词监控舱 & 开屏预警弹窗 ================== */
  async function loadKeywordMatches() {
    if (!state.customKeywords.length) {
      state.keywordMatchesCache = [];
      renderKeywordManager();
      return;
    }
    const params = new URLSearchParams({
      keyword_only: "true",
      grade: state.grade,
      major: state.major,
      only_suitable: "false",
      sort: "deadline",
    });
    const data = await apiJson(`/api/events?${params.toString()}`);
    state.keywordMatchesCache = data.items || [];
    renderKeywordManager();
  }

  function renderKeywordManager() {
    updateKeywordCountBadges();
    const wall = $("keywordPillsWall");
    const container = $("keywordMatchesContainer");
    const countEl = $("keywordMatchesCount");
    if (!wall || !container) return;

    if (!state.customKeywords.length) {
      wall.innerHTML = `<span class="muted">暂未添加自定义关注词，请在上方输入或点击快捷词添加。</span>`;
      if (countEl) countEl.textContent = "共 0 项";
      container.innerHTML = `<div class="empty-state">添加自定义关注词后，此处将实时展示命中的重要通知。</div>`;
      return;
    }

    // 计算每个词当前在库内命中的条数
    const hitCounts = {};
    for (const kw of state.customKeywords) {
      hitCounts[kw.toLowerCase()] = 0;
    }
    for (const ev of state.keywordMatchesCache) {
      for (const mk of ev.matched_keywords || []) {
        const k = String(mk).toLowerCase();
        hitCounts[k] = (hitCounts[k] || 0) + 1;
      }
    }

    wall.innerHTML = state.customKeywords
      .map((kw) => {
        const cnt = hitCounts[kw.toLowerCase()] || 0;
        return `
          <span class="kw-pill">
            <span>🎯 ${escapeHtml(kw)}</span>
            <span class="kw-pill-count" title="当前命中通知数">${cnt} 条</span>
            <button class="kw-pill-del" data-remove-kw="${escapeHtml(kw)}" type="button" title="移除「${escapeHtml(kw)}」" aria-label="移除 ${escapeHtml(kw)}">×</button>
          </span>
        `;
      })
      .join("");

    if (countEl) countEl.textContent = `共 ${state.keywordMatchesCache.length} 项`;
    if (!state.keywordMatchesCache.length) {
      container.innerHTML = `<div class="empty-state">当前库内暂无命中上述关注词的通知；下次同步抓到匹配通知将自动提权并单独推送！</div>`;
      return;
    }
    container.innerHTML = state.keywordMatchesCache
      .map((ev) => renderEventCardHtml(ev, "kw"))
      .join("");
  }

  async function addCustomKeywordsFromString(rawText) {
    const parts = String(rawText || "")
      .split(/[,，、\n;；]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (!parts.length) {
      showToast("请输入要监控的关键词", "info");
      return;
    }
    const existingLower = new Set(state.customKeywords.map((k) => k.toLowerCase()));
    let added = 0;
    for (const p of parts) {
      if (!existingLower.has(p.toLowerCase())) {
        state.customKeywords.push(p);
        existingLower.add(p.toLowerCase());
        added += 1;
      }
    }
    if (!added) {
      showToast("输入的关键词已在监控列表中", "info");
      return;
    }
    await saveGradePreferences("keywords");
    await checkKeywordAlerts(true);
  }

  async function checkKeywordAlerts(openModalIfFound = true) {
    try {
      const data = await apiJson("/api/keyword-alerts");
      state.keywordAlertsCache = data.items || [];
      if (openModalIfFound && state.keywordAlertsCache.length > 0) {
        renderKeywordAlertModal(state.keywordAlertsCache);
        $("keywordAlertModal").classList.remove("hidden");
      }
    } catch {
      // 静默忽略开屏探测异常，不阻断主界面
    }
  }

  function renderKeywordAlertModal(items) {
    const body = $("keywordAlertModalBody");
    if (!body) return;
    body.innerHTML = `
      <p class="muted" style="margin-top:0;margin-bottom:12px;">
        检测到 <strong>${items.length}</strong> 条未办结通知与你的重点关注词高度匹配（点击下方「✓ 已知悉，不再重复弹出」后将静默记录）：
      </p>
      ${items
        .map((it) => {
          const kwBadges = (it.matched_keywords || [])
            .map((k) => `<span class="pill pill-keyword-match">🎯 ${escapeHtml(k)}</span>`)
            .join(" ");
          const dlHtml = it.earliest_deadline
            ? `<span class="countdown-pill countdown-urgent">⏰ 截止 ${escapeHtml(it.earliest_deadline)}</span>`
            : "";
          return `
            <div class="alert-modal-item">
              <div class="card-badges">
                <span class="pill pill-p0">P0 // WATCHLIST</span>
                <span class="pill pill-cat">${escapeHtml(it.category)}</span>
                ${kwBadges}
                ${dlHtml}
              </div>
              <div class="alert-modal-item-title">${escapeHtml(it.title)}</div>
              <p class="card-summary" style="margin-bottom:6px;">${escapeHtml(it.summary || "")}</p>
              <div class="alert-modal-actions">
                <button class="btn btn-ghost ${it.is_starred ? "active-star" : ""}" data-alert-action="star" data-id="${it.primary_curated_id}" data-val="${!it.is_starred}" type="button">
                  ${it.is_starred ? "★ 已在个人日历" : "☆ 星标入日历"}
                </button>
                <button class="btn btn-ghost" data-alert-action="locate" data-event-key="${escapeHtml(it.event_key)}" type="button">
                  🔍 定位查看
                </button>
                <a class="btn btn-ghost" href="${escapeHtml(it.url)}" target="_blank" rel="noopener noreferrer">↗ 原文直达</a>
              </div>
            </div>
          `;
        })
        .join("")}
    `;
  }

  /* ================== 视图二：⭐ 个人日历清单（月历网格 + 清单） ================== */
  async function loadStarredCalendar() {
    const params = new URLSearchParams({
      starred_only: "true",
      grade: state.grade,
      major: state.major,
      sort: "deadline",
    });
    const data = await apiJson(`/api/events?${params.toString()}`);
    state.starredCache = data.items || [];
    $("tabBadgeStarred").textContent = state.starredCache.length;
    $("starredListCount").textContent = `共 ${state.starredCache.length} 项`;
    renderMonthCalendar(state.starredCache);
    renderStarredChecklist(state.starredCache);
  }

  function buildCalendarDayMap(items) {
    const dayMap = {};
    const addEntry = (ymd, entry) => {
      if (!ymd) return;
      if (!dayMap[ymd]) dayMap[ymd] = [];
      dayMap[ymd].push(entry);
    };

    for (const ev of items) {
      const startKey = dateOnlyKey(ev.start_at);
      const endKey = dateOnlyKey(ev.earliest_deadline);

      if (startKey && endKey && startKey < endKey) {
        const cur = new Date(`${startKey}T00:00:00`);
        const end = new Date(`${endKey}T00:00:00`);
        let guard = 0;
        while (cur <= end && guard < 90) {
          const ymd = formatYmd(cur.getFullYear(), cur.getMonth(), cur.getDate());
          let kind = "span";
          let prefix = "•";
          if (ymd === startKey) {
            kind = "start";
            prefix = "▶";
          } else if (ymd === endKey) {
            kind = "end";
            prefix = "⏰";
          }
          addEntry(ymd, { kind, prefix, ev });
          cur.setDate(cur.getDate() + 1);
          guard += 1;
        }
      } else if (endKey) {
        addEntry(endKey, { kind: "end", prefix: "⏰", ev });
      } else if (startKey) {
        addEntry(startKey, { kind: "start", prefix: "▶", ev });
      }
    }
    return dayMap;
  }

  function renderMonthCalendar(items) {
    const year = state.calYear;
    const month = state.calMonth;
    $("calMonthTitle").textContent = `${year}年 ${String(month + 1).padStart(2, "0")}月`;

    const dayMap = buildCalendarDayMap(items);
    const firstDay = new Date(year, month, 1);
    const startWeekday = (firstDay.getDay() + 6) % 7; // Monday=0 .. Sunday=6
    const gridStart = new Date(year, month, 1 - startWeekday);
    const todayKey = formatYmd(nowDate.getFullYear(), nowDate.getMonth(), nowDate.getDate());

    const cellsHtml = [];
    for (let i = 0; i < 42; i++) {
      const d = new Date(gridStart);
      d.setDate(gridStart.getDate() + i);
      const ymd = formatYmd(d.getFullYear(), d.getMonth(), d.getDate());
      const isOtherMonth = d.getMonth() !== month;
      const isToday = ymd === todayKey;
      const isSelected = ymd === state.selectedCalDate;
      const entries = dayMap[ymd] || [];

      const pillsHtml = entries
        .slice(0, 3)
        .map(
          (ent) => `
          <div class="cal-event-pill cal-ev-${ent.kind}" title="${escapeHtml(ent.ev.canonical_title)}">
            ${ent.prefix} ${escapeHtml(ent.ev.canonical_title)}
          </div>`
        )
        .join("");
      const moreHtml =
        entries.length > 3
          ? `<div class="muted" style="font-size:10.5px;margin:0;">+${entries.length - 3} 项</div>`
          : "";

      cellsHtml.push(`
        <div class="cal-cell ${isOtherMonth ? "other-month" : ""} ${isToday ? "is-today" : ""} ${isSelected ? "is-selected" : ""}" data-cal-date="${ymd}">
          <div class="cal-day-num">
            <span>${d.getDate()}</span>
            ${isToday ? '<span class="cal-today-tag">今</span>' : ""}
          </div>
          ${pillsHtml}
          ${moreHtml}
        </div>
      `);
    }
    $("calGrid").innerHTML = cellsHtml.join("");

    if (state.selectedCalDate) {
      renderCalendarDayDetail(state.selectedCalDate, dayMap[state.selectedCalDate] || []);
    } else {
      $("calDayDetail").classList.add("hidden");
    }
  }

  function renderCalendarDayDetail(ymd, entries) {
    const box = $("calDayDetail");
    box.classList.remove("hidden");
    if (!entries.length) {
      box.innerHTML = `<strong>📅 ${escapeHtml(ymd)}</strong> <span class="muted">当天暂无星标日程</span>`;
      return;
    }
    const kindText = { start: "开始日", span: "进行中", end: "截止/举办日" };
    box.innerHTML = `
      <div style="font-weight:700;margin-bottom:8px;">📅 ${escapeHtml(ymd)} 当日星标日程（${entries.length} 项）</div>
      ${entries
        .map((ent) => {
          const ev = ent.ev;
          const url = ev.sources && ev.sources[0] ? ev.sources[0].url : "#";
          return `
            <div class="source-link-row" style="padding:6px 0;border-top:1px dashed var(--border);">
              <div>
                <span class="pill cal-ev-${ent.kind}" style="margin-right:6px;">${kindText[ent.kind]}</span>
                <span class="pill pill-${ev.priority.toLowerCase()}" style="margin-right:6px;">${escapeHtml(ev.priority)}</span>
                <a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(ev.canonical_title)}</a>
              </div>
              <span class="muted" style="margin:0;">${escapeHtml(ev.start_at || "-")} → ${escapeHtml(ev.earliest_deadline || "-")}</span>
            </div>
          `;
        })
        .join("")}
    `;
  }

  function renderStarredChecklist(items) {
    const container = $("starredChecklistContainer");
    if (!items.length) {
      container.innerHTML = `
        <div class="empty-state">
          暂未星标任何事项。<br/>
          <span class="muted">在「📋 重点待办与比赛流」中点击任意卡片的「☆ 星标入日历」，即可自动带起止日期排入个人日历！</span>
        </div>
      `;
      return;
    }

    container.innerHTML = items
      .map((ev) => {
        const effPrio = ev.effective_priority || ev.priority;
        const countdownHtml = formatCountdown(ev.days_left, ev.is_expired, ev.earliest_deadline);
        const sourcesHtml = (ev.sources || [])
          .map(
            (src) => `
            <div class="source-link-row">
              <div>
                <span class="source-tag">${escapeHtml(src.source_label)}</span>
                <a href="${escapeHtml(src.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(src.raw_title || src.title)}</a>
              </div>
              <span class="muted" style="margin:0;">${escapeHtml(src.published_at || "")}</span>
            </div>`
          )
          .join("");

        return `
          <article class="notice-card prio-${escapeHtml(effPrio)} ${ev.is_read ? "is-read" : ""}">
            <div class="card-header">
              <div class="card-badges">
                <span class="pill pill-${effPrio.toLowerCase()}">${escapeHtml(priorityLabel(effPrio))}</span>
                <span class="pill pill-cat">${escapeHtml(ev.category)}</span>
                ${gradeTagHtml(ev)}
                ${countdownHtml}
              </div>
              <div class="card-actions">
                <button class="btn btn-ghost" data-action="toggle-editor" data-id="${ev.primary_curated_id}" type="button">
                  ✎ 微调起止时间 / 备忘
                </button>
                <button class="btn btn-ghost ${ev.is_read ? "active-read" : ""}" data-action="read" data-id="${ev.primary_curated_id}" data-val="${!ev.is_read}" type="button">
                  ${ev.is_read ? "✓ 已完成" : "○ 标为已完成"}
                </button>
                <button class="btn btn-ghost active-star" data-action="unstar" data-id="${ev.primary_curated_id}" type="button">
                  ✕ 移出日历
                </button>
              </div>
            </div>

            <h3 class="card-title">${escapeHtml(ev.canonical_title)}</h3>
            ${dateSpanHtml(ev)}
            ${ev.user_note ? `<div class="evidence-quote"><span class="evidence-label">📝 我的备忘</span>${escapeHtml(ev.user_note)}</div>` : ""}
            <p class="card-summary">${escapeHtml(ev.summary || "")}</p>

            <div id="editor-${ev.primary_curated_id}" class="inline-editor hidden">
              <label>
                开始日期时间
                <input type="datetime-local" id="edit-start-${ev.primary_curated_id}" value="${escapeHtml(toDatetimeLocalValue(ev.start_at))}" />
              </label>
              <label>
                截止 / 结束日期时间
                <input type="datetime-local" id="edit-end-${ev.primary_curated_id}" value="${escapeHtml(toDatetimeLocalValue(ev.earliest_deadline))}" />
              </label>
              <label class="editor-full">
                个人备忘（例如：需找导师签字 / 提前打印简历）
                <input type="text" id="edit-note-${ev.primary_curated_id}" value="${escapeHtml(ev.user_note || "")}" placeholder="填写个人行动备忘..." />
              </label>
              <div class="editor-actions">
                <button class="btn btn-ghost" data-action="toggle-editor" data-id="${ev.primary_curated_id}" type="button">取消</button>
                <button class="btn btn-primary" data-action="save-schedule" data-id="${ev.primary_curated_id}" type="button">保存并同步日历</button>
              </div>
            </div>

            <div class="sources-box">${sourcesHtml}</div>
          </article>
        `;
      })
      .join("");
  }

  /* ================== 视图三：截止时间轴 ================== */
  function renderTimeline(events) {
    const container = $("timelineContainer");
    const now = new Date();
    const flat = [];

    for (const ev of events) {
      const leadUrl = ev.sources && ev.sources[0] ? ev.sources[0].url : "#";
      const srcUrlById = {};
      for (const s of ev.sources || []) {
        srcUrlById[s.curated_id] = s.url;
      }
      for (const d of ev.deadlines || []) {
        const dt = new Date(String(d.datetime || "").replace(" ", "T"));
        if (Number.isNaN(dt.getTime())) continue;
        const diffDays = Math.floor((dt.getTime() - now.getTime()) / 86400000);
        const expired = dt.getTime() < now.getTime();
        if (expired && !state.showExpiredTimeline) continue;
        flat.push({
          dt,
          datetimeStr: d.datetime,
          label: d.label,
          diffDays,
          expired,
          title: ev.canonical_title,
          priority: ev.effective_priority || ev.priority,
          category: ev.category,
          isRead: ev.is_read,
          url: srcUrlById[d.notice_id] || leadUrl,
        });
      }
    }

    flat.sort((a, b) => a.dt - b.dt);
    $("tabBadgeTimeline").textContent = flat.length;

    if (!flat.length) {
      container.innerHTML = `<div class="empty-state">暂无即将到期的截止时间节点</div>`;
      return;
    }

    const groups = [
      { title: "ALERT // 7 天内紧急截止", kind: "urgent", items: flat.filter((x) => !x.expired && x.diffDays <= 7) },
      { title: "UPCOMING // 近期节点（8 ~ 30 天）", kind: "soon", items: flat.filter((x) => !x.expired && x.diffDays > 7 && x.diffDays <= 30) },
      { title: "PLANNED // 远期规划（30 天以上）", kind: "normal", items: flat.filter((x) => !x.expired && x.diffDays > 30) },
      { title: "ARCHIVED // 已截止节点", kind: "expired", items: flat.filter((x) => x.expired) },
    ].filter((g) => g.items.length > 0);

    container.innerHTML = groups
      .map(
        (g) => `
        <div class="timeline-group-title">${g.title}（${g.items.length}）</div>
        <div class="timeline-rail">
        ${g.items
          .map(
            (item) => `
          <div class="timeline-item tl-${g.kind}" style="${item.isRead ? "opacity:0.58;" : ""}">
            <div class="timeline-date">${escapeHtml(item.datetimeStr)}</div>
            <div>
              <div class="timeline-title">
                <span class="pill pill-${item.priority.toLowerCase()}" style="margin-right:6px;">${escapeHtml(item.priority)}</span>
                <a href="${escapeHtml(item.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(item.title)}</a>
              </div>
              <div class="timeline-meta">${escapeHtml(item.label)} // ${escapeHtml(item.category)}${item.isRead ? " // 已办结" : ""}</div>
            </div>
            <div>${formatCountdown(item.diffDays, item.expired, item.expired ? "已过期" : item.datetimeStr.slice(5, 16))}</div>
          </div>
        `
          )
          .join("")}
        </div>
      `
      )
      .join("");
  }

  /* ================== 视图四：已过滤日常回收站 ================== */
  async function loadRecycleBin() {
    const params = new URLSearchParams();
    params.set("stage", state.recycleStage);
    if (state.recycleSource) params.set("source_id", state.recycleSource);
    if (state.recycleQ) params.set("q", state.recycleQ);
    params.set("page_size", "50");

    const data = await apiJson(`/api/recycle-bin?${params.toString()}`);
    renderRecycleBin(data.items || []);
  }

  function stageBadgeText(status) {
    if (status === "filtered_l1") return "L1 单位/后勤硬拦";
    if (status === "filtered_l2") return "L2 关键词噪音扣分";
    if (status === "filtered_l3") return "L3 语义/外院剔除";
    return status;
  }

  function renderRecycleBin(items) {
    const container = $("recycleContainer");
    if (!items.length) {
      container.innerHTML = `<div class="empty-state">回收站当前筛选条件下无拦截记录</div>`;
      return;
    }

    container.innerHTML = items
      .map((item) => {
        const scoreTag =
          item.l2_score !== null && item.l2_score !== undefined
            ? `<span class="pill pill-neutral">L2得分: ${item.l2_score} / 阈值 ${item.l2_threshold ?? 15}</span>`
            : "";

        const hitsHtml = (item.l2_hits || []).length
          ? `<div class="hits-row">
              ${item.l2_hits
                .map((hit) => {
                  const cls = hit.startsWith("+")
                    ? "hit-pos"
                    : hit.startsWith("-")
                    ? "hit-neg"
                    : "hit-blk";
                  return `<span class="hit-pill ${cls}">${escapeHtml(hit)}</span>`;
                })
                .join("")}
            </div>`
          : "";

        return `
          <article class="notice-card">
            <div class="card-header">
              <div class="card-badges">
                <span class="pill pill-p1">${escapeHtml(stageBadgeText(item.status))}</span>
                <span class="pill pill-neutral">${escapeHtml(item.source_label)}</span>
                ${scoreTag}
              </div>
              <div class="card-actions">
                <button class="btn btn-restore" data-action="restore" data-raw-id="${item.id}" type="button">
                  ↩ 捞回至待办
                </button>
              </div>
            </div>
            <h3 class="card-title">
              <a href="${escapeHtml(item.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(item.title)}</a>
            </h3>
            <div class="muted">
              发文单位：${escapeHtml(item.department || "未知")} · 日期：${escapeHtml(item.published_at || "未知")} · 拦截原因：<strong>${escapeHtml(item.filter_reason || "规则拦截")}</strong>
            </div>
            ${hitsHtml}
          </article>
        `;
      })
      .join("");
  }

  /* ================== 交互事件绑定 ================== */
  function switchTab(tab) {
    state.activeTab = tab;
    document.querySelectorAll(".tab-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tab);
      b.setAttribute("aria-selected", String(b.dataset.tab === tab));
    });
    document.querySelectorAll(".view-panel").forEach((p) => {
      p.classList.toggle("active", p.id === `view-${tab}`);
    });
    if (tab === "starred") {
      loadStarredCalendar();
    } else if (tab === "keywords") {
      loadKeywordMatches();
    }
  }

  async function refreshAll() {
    try {
      await loadPreferences();
      await Promise.all([
        loadStats(),
        loadEvents(),
        loadStarredCalendar(),
        loadRecycleBin(),
        loadKeywordMatches(),
      ]);
      if (!state.startupAlertChecked) {
        state.startupAlertChecked = true;
        await checkKeywordAlerts(true);
      }
    } catch (err) {
      showToast(`数据加载失败：${err.message}`, "err");
    }
  }

  function initTheme() {
    const saved = localStorage.getItem("noisecut_theme") || localStorage.getItem("szu_notice_theme_v2");
    if (saved === "light") {
      document.documentElement.setAttribute("data-theme", "light");
    } else {
      document.documentElement.removeAttribute("data-theme");
    }
    $("btnThemeToggle").addEventListener("click", () => {
      const current = document.documentElement.getAttribute("data-theme");
      const next = current === "light" ? "dark" : "light";
      if (next === "light") {
        document.documentElement.setAttribute("data-theme", "light");
      } else {
        document.documentElement.removeAttribute("data-theme");
      }
      localStorage.setItem("noisecut_theme", next);
      localStorage.setItem("szu_notice_theme_v2", next);
      showToast(next === "light" ? "已切换至工程蓝图浅色模式" : "已切换至赛博遥测暗黑指挥舱", "info");
    });
  }

  /* ================== 动态赛博点阵背景 & 顶部猩红数据流矩阵 ================== */
  function initCyberAnimations() {
    // 1. 顶部实时遥测时钟
    const clockEl = $("ribbonClock");
    const updateClock = () => {
      if (!clockEl) return;
      const d = new Date();
      const hh = String(d.getHours()).padStart(2, "0");
      const mm = String(d.getMinutes()).padStart(2, "0");
      const ss = String(d.getSeconds()).padStart(2, "0");
      clockEl.textContent = `SYS_ONLINE // ${hh}:${mm}:${ss}`;
    };
    updateClock();
    setInterval(updateClock, 1000);

    const reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const isLight = () => document.documentElement.getAttribute("data-theme") === "light";

    // 2. 全局背景 Canvas：工程点阵 + 游走遥测信号脉冲 + 鼠标邻近雷达微光
    const bgCanvas = $("cyberBgCanvas");
    if (bgCanvas && bgCanvas.getContext) {
      const ctx = bgCanvas.getContext("2d");
      const gridStep = 28;
      let width = 0;
      let height = 0;
      const mouse = { x: -9999, y: -9999 };
      const packets = [];

      const spawnPacket = () => {
        const horiz = Math.random() > 0.45;
        const cols = Math.max(1, Math.floor(width / gridStep));
        const rows = Math.max(1, Math.floor(height / gridStep));
        const palette = [
          { r: 239, g: 35, b: 60 },   // Crimson
          { r: 34, g: 211, b: 238 },  // Cyan
          { r: 245, g: 158, b: 11 },  // Amber
        ];
        const color = palette[Math.floor(Math.random() * palette.length)];
        const dir = Math.random() > 0.5 ? 1 : -1;
        return {
          horiz,
          dir,
          color,
          speed: 0.9 + Math.random() * 1.4,
          tail: 46 + Math.random() * 68,
          x: horiz ? (dir > 0 ? -80 : width + 80) : Math.floor(Math.random() * cols) * gridStep,
          y: horiz ? Math.floor(Math.random() * rows) * gridStep : (dir > 0 ? -80 : height + 80),
        };
      };

      const resizeBg = () => {
        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        width = window.innerWidth;
        height = window.innerHeight;
        bgCanvas.width = Math.floor(width * dpr);
        bgCanvas.height = Math.floor(height * dpr);
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        if (!packets.length) {
          for (let i = 0; i < 14; i++) {
            const p = spawnPacket();
            if (p.horiz) p.x = Math.random() * width;
            else p.y = Math.random() * height;
            packets.push(p);
          }
        }
      };

      window.addEventListener("resize", resizeBg);
      window.addEventListener("mousemove", (e) => {
        mouse.x = e.clientX;
        mouse.y = e.clientY;
      });
      window.addEventListener("mouseleave", () => {
        mouse.x = -9999;
        mouse.y = -9999;
      });
      resizeBg();

      let tick = 0;
      const drawBg = () => {
        if (!document.hidden) {
          tick += 1;
          ctx.clearRect(0, 0, width, height);
          const light = isLight();

          // 工程点阵网格 + 鼠标邻近微光激活
          const dotColor = light ? "rgba(15, 23, 42, 0.11)" : "rgba(255, 255, 255, 0.085)";
          ctx.fillStyle = dotColor;
          for (let y = gridStep / 2; y < height; y += gridStep) {
            for (let x = gridStep / 2; x < width; x += gridStep) {
              ctx.fillRect(x, y, 1.3, 1.3);
            }
          }

          if (mouse.x > -1000) {
            const radius = 170;
            const startX = Math.max(gridStep / 2, Math.floor((mouse.x - radius) / gridStep) * gridStep + gridStep / 2);
            const endX = Math.min(width, mouse.x + radius);
            const startY = Math.max(gridStep / 2, Math.floor((mouse.y - radius) / gridStep) * gridStep + gridStep / 2);
            const endY = Math.min(height, mouse.y + radius);
            for (let y = startY; y <= endY; y += gridStep) {
              for (let x = startX; x <= endX; x += gridStep) {
                const dist = Math.hypot(x - mouse.x, y - mouse.y);
                if (dist < radius) {
                  const alpha = (1 - dist / radius) * (light ? 0.36 : 0.55);
                  ctx.fillStyle = light
                    ? `rgba(220, 38, 38, ${alpha.toFixed(3)})`
                    : `rgba(34, 211, 238, ${alpha.toFixed(3)})`;
                  ctx.fillRect(x - 0.5, y - 0.5, 2.2, 2.2);
                }
              }
            }
          }

          // 游走遥测信号数据包
          if (!reduceMotion) {
            for (let i = 0; i < packets.length; i++) {
              const p = packets[i];
              if (p.horiz) p.x += p.speed * p.dir;
              else p.y += p.speed * p.dir;

              const out =
                (p.horiz && ((p.dir > 0 && p.x - p.tail > width) || (p.dir < 0 && p.x + p.tail < 0))) ||
                (!p.horiz && ((p.dir > 0 && p.y - p.tail > height) || (p.dir < 0 && p.y + p.tail < 0)));
              if (out) {
                packets[i] = spawnPacket();
                continue;
              }

              const x2 = p.horiz ? p.x - p.tail * p.dir : p.x;
              const y2 = p.horiz ? p.y : p.y - p.tail * p.dir;
              const grad = ctx.createLinearGradient(p.x, p.y, x2, y2);
              const peak = light ? 0.45 : 0.72;
              grad.addColorStop(0, `rgba(${p.color.r}, ${p.color.g}, ${p.color.b}, ${peak})`);
              grad.addColorStop(1, `rgba(${p.color.r}, ${p.color.g}, ${p.color.b}, 0)`);

              ctx.strokeStyle = grad;
              ctx.lineWidth = 1.5;
              ctx.beginPath();
              ctx.moveTo(p.x, p.y);
              ctx.lineTo(x2, y2);
              ctx.stroke();

              ctx.fillStyle = `rgba(${p.color.r}, ${p.color.g}, ${p.color.b}, ${light ? 0.65 : 0.95})`;
              ctx.fillRect(p.x - 1.2, p.y - 1.2, 2.5, 2.5);
            }
          }
        }
        if (!reduceMotion) {
          requestAnimationFrame(drawBg);
        }
      };
      drawBg();
    }

    // 3. 顶部指挥舱 Header（图二）动态 Cyber Layer 猩红竖纹数据流矩阵
    const hdrCanvas = $("headerMatrixCanvas");
    if (hdrCanvas && hdrCanvas.getContext) {
      const hctx = hdrCanvas.getContext("2d");
      let hw = 0;
      let hh = 0;
      const colGap = 11;
      let streams = [];

      const resizeHeader = () => {
        const rect = hdrCanvas.parentElement.getBoundingClientRect();
        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        hw = Math.max(300, Math.floor(rect.width));
        hh = Math.max(96, Math.floor(rect.height));
        hdrCanvas.width = Math.floor(hw * dpr);
        hdrCanvas.height = Math.floor(hh * dpr);
        hctx.setTransform(dpr, 0, 0, dpr, 0, 0);

        const count = Math.ceil(hw / colGap);
        streams = [];
        for (let i = 0; i < count; i++) {
          const x = i * colGap + 3;
          const ratio = x / hw; // 右侧更密集高亮，左侧克制保证标题清晰
          streams.push({
            x,
            ratio,
            y: Math.random() * hh,
            speed: 0.45 + Math.random() * 1.15,
            segLen: 18 + Math.random() * 44,
            phase: Math.random() * Math.PI * 2,
            isCyan: Math.random() < 0.14,
          });
        }
      };

      window.addEventListener("resize", resizeHeader);
      resizeHeader();

      let hFrame = 0;
      const drawHeader = () => {
        if (!document.hidden) {
          hFrame += 0.035;
          hctx.clearRect(0, 0, hw, hh);
          const light = isLight();

          // 右上角动态呼吸猩红雷达辉光
          const glowAlpha = (light ? 0.12 : 0.28) + Math.sin(hFrame * 0.9) * (light ? 0.03 : 0.06);
          const rg = hctx.createRadialGradient(hw * 0.88, hh * 0.35, 10, hw * 0.88, hh * 0.35, hw * 0.42);
          rg.addColorStop(0, `rgba(239, 35, 60, ${glowAlpha.toFixed(3)})`);
          rg.addColorStop(0.55, `rgba(239, 35, 60, ${(glowAlpha * 0.3).toFixed(3)})`);
          rg.addColorStop(1, "rgba(239, 35, 60, 0)");
          hctx.fillStyle = rg;
          hctx.fillRect(0, 0, hw, hh);

          for (let i = 0; i < streams.length; i++) {
            const s = streams[i];
            // 从左到右渐强权重（左侧 0.04 -> 右侧 1.0）
            const weight = Math.pow(Math.max(0, (s.ratio - 0.18) / 0.82), 1.45);
            if (weight <= 0.02) continue;

            // 静态微弱猩红竖纹基底
            const baseAlpha = weight * (light ? 0.12 : 0.22);
            hctx.fillStyle = s.isCyan
              ? `rgba(34, 211, 238, ${(baseAlpha * 0.7).toFixed(3)})`
              : `rgba(239, 35, 60, ${baseAlpha.toFixed(3)})`;
            hctx.fillRect(s.x, 0, 1.5, hh);

            // 动态流动脉冲像素块（Cyber Layer circuit waterfall）
            if (!reduceMotion) {
              s.y += s.speed;
              if (s.y - s.segLen > hh) {
                s.y = -Math.random() * 36;
                s.speed = 0.45 + Math.random() * 1.15;
              }
            }

            const pulse = 0.55 + 0.45 * Math.sin(hFrame * 1.6 + s.phase);
            const g = hctx.createLinearGradient(s.x, s.y - s.segLen, s.x, s.y);
            const rgb = s.isCyan ? "34, 211, 238" : "239, 35, 60";
            const headRgb = s.isCyan ? "165, 243, 252" : "255, 130, 148";
            g.addColorStop(0, `rgba(${rgb}, 0)`);
            g.addColorStop(0.75, `rgba(${rgb}, ${(weight * pulse * (light ? 0.42 : 0.72)).toFixed(3)})`);
            g.addColorStop(1, `rgba(${headRgb}, ${(weight * (light ? 0.65 : 0.95)).toFixed(3)})`);

            hctx.fillStyle = g;
            hctx.fillRect(s.x - 0.5, s.y - s.segLen, 2.5, s.segLen);

            // 像素块头节点
            hctx.fillStyle = `rgba(${headRgb}, ${(weight * (light ? 0.7 : 0.98)).toFixed(3)})`;
            hctx.fillRect(s.x - 1, s.y - 2, 3.5, 3);
          }
        }
        if (!reduceMotion) {
          requestAnimationFrame(drawHeader);
        }
      };
      drawHeader();
    }
  }

  function bindEvents() {
    // Tabs 切换
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    if ($("btnJumpKeywords")) {
      $("btnJumpKeywords").addEventListener("click", () => {
        switchTab("keywords");
        const input = $("keywordInput");
        if (input) input.focus();
      });
    }

    // 顶部信源栏：校公文通一键弹窗扫码续期（7天免登录 CASTGC，支持 409 冲突一键强制重开）
    if ($("sourcePills")) {
      $("sourcePills").addEventListener("click", async (e) => {
        const szuBtn = e.target.closest('button[data-action="szu-board-login"]');
        if (!szuBtn) return;

        const runSzuLogin = async (force = false) => {
          szuBtn.disabled = true;
          szuBtn.textContent = force ? "强制重开中..." : "扫码登录中...";
          showToast(
            "已弹出深大统一认证窗口（直连校园网），请勾选【7天免登录】扫码，完成后将自动关闭并同步公文通",
            "info"
          );
          try {
            const url = force
              ? "/api/sources/szu_board/login?force=true"
              : "/api/sources/szu_board/login";
            const res = await apiJson(url, { method: "POST" });
            if (res.ok) {
              const syncPart = res.sync
                ? `，已同步新增 ${res.sync.new_total || 0} 条公文`
                : "";
              showToast(`✅ ${res.message}${syncPart}`, "ok");
              await refreshAll();
            } else {
              showToast(`⚠️ ${res.message || "未完成登录"}`, "err");
              szuBtn.disabled = false;
              szuBtn.textContent = "🔑 扫码续期";
            }
          } catch (err) {
            if (!force && err.status === 409) {
              const shouldForce = confirm(
                "检测到已有深大公文通扫码窗口正在运行。\n\n" +
                  "点击「确定」立即强制关闭旧窗口并重新弹出；\n" +
                  "如仍未弹出可见窗口，请直接双击项目目录下的 login_szu_board.bat（或重启 start_dashboard.bat）。"
              );
              if (shouldForce) {
                await runSzuLogin(true);
                return;
              }
              showToast(
                "提示：如未弹出窗口，请直接双击项目目录下的 login_szu_board.bat 或重启 start_dashboard.bat",
                "info"
              );
            } else {
              showToast(`登录失败：${err.message}`, "err");
            }
            szuBtn.disabled = false;
            szuBtn.textContent = "🔑 扫码续期";
          }
        };

        await runSzuLogin(false);
      });
    }

    // 年级、专业选择器与仅看适用开关
    $("gradeSelect").addEventListener("change", (e) => {
      state.grade = e.target.value;
      saveGradePreferences("grade");
    });
    if ($("majorSelect")) {
      $("majorSelect").addEventListener("change", (e) => {
        state.major = e.target.value;
        saveGradePreferences("major");
      });
    }
    $("checkOnlySuitable").addEventListener("change", (e) => {
      state.onlySuitable = e.target.checked;
      saveGradePreferences("grade");
    });

    // 优先级筛选芯片
    document.querySelectorAll(".priority-chips .chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        state.priority = chip.dataset.priority || "";
        document.querySelectorAll(".priority-chips .chip").forEach((c) => c.classList.remove("active"));
        chip.classList.add("active");
        loadEvents();
      });
    });

    let searchTimer = null;
    $("eventSearch").addEventListener("input", (e) => {
      state.q = e.target.value.trim();
      clearTimeout(searchTimer);
      searchTimer = setTimeout(loadEvents, 220);
    });
    $("filterCategory").addEventListener("change", (e) => {
      state.category = e.target.value;
      loadEvents();
    });
    $("filterSource").addEventListener("change", (e) => {
      state.sourceId = e.target.value;
      loadEvents();
    });
    $("sortEvents").addEventListener("change", (e) => {
      state.sort = e.target.value;
      loadEvents();
    });
    $("checkUnreadOnly").addEventListener("change", (e) => {
      state.unreadOnly = e.target.checked;
      loadEvents();
    });
    $("checkStarredOnly").addEventListener("change", (e) => {
      state.starredOnly = e.target.checked;
      loadEvents();
    });
    $("checkIncludeDismissed").addEventListener("change", (e) => {
      state.includeDismissed = e.target.checked;
      loadEvents();
    });
    $("btnClearDemoAndSync").addEventListener("click", async () => {
      if (!confirm("确定清空所有模拟演示数据，并立即同步已配置信源的真实通知吗？")) {
        return;
      }
      const btn = $("btnClearDemoAndSync");
      const label = $("clearDemoBtnText");
      btn.disabled = true;
      label.textContent = "正在清空并同步真实通知...";
      try {
        await apiJson("/api/demo/clear", { method: "POST" });
        const syncRes = await apiJson("/api/sync", {
          method: "POST",
          body: JSON.stringify({ sources: ["all"] }),
        });
        const newSum = (syncRes.sources || []).reduce((acc, s) => acc + (s.new_total || 0), 0);
        const curated = syncRes.l3 ? syncRes.l3.curated_count || 0 : 0;
        showToast(`✅ 已清空模拟数据并完成真实同步：抓取 ${newSum} 条，入选重要 ${curated} 条`, "ok");
        await refreshAll();
      } catch (err) {
        showToast(`切换真实数据失败：${err.message}`, "err");
      } finally {
        btn.disabled = false;
        label.textContent = "清空模拟数据并同步真实通知";
      }
    });
    $("checkShowExpiredTimeline").addEventListener("change", (e) => {
      state.showExpiredTimeline = e.target.checked;
      renderTimeline(state.eventsCache);
    });

    // 回收站筛选
    let recycleTimer = null;
    $("recycleSearch").addEventListener("input", (e) => {
      state.recycleQ = e.target.value.trim();
      clearTimeout(recycleTimer);
      recycleTimer = setTimeout(loadRecycleBin, 220);
    });
    $("recycleStage").addEventListener("change", (e) => {
      state.recycleStage = e.target.value;
      loadRecycleBin();
    });
    $("recycleSource").addEventListener("change", (e) => {
      state.recycleSource = e.target.value;
      loadRecycleBin();
    });

    // 重点待办流 & [05] 关注词命中流：共享卡片交互（展开原文 / 星标 / 已办结 / 不感兴趣）
    const handleCardClick = async (e) => {
      const btn = e.target.closest("button[data-action]");
      if (!btn) return;
      const action = btn.dataset.action;

      if (action === "toggle-content") {
        const drawerId = btn.dataset.drawerId;
        const drawer = drawerId ? $(drawerId) : null;
        if (!drawer) return;
        const willExpand = drawer.classList.contains("hidden");
        drawer.classList.toggle("hidden", !willExpand);
        btn.classList.toggle("is-expanded", willExpand);
        btn.setAttribute("aria-expanded", String(willExpand));
        btn.textContent = willExpand ? "▾ 收起通知原文" : "▸ 展开通知原文";
        return;
      }

      const id = btn.dataset.id;
      const val = btn.dataset.val === "true";
      try {
        let body;
        if (action === "read") {
          body = { is_read: val, apply_to_group: true };
        } else if (action === "dismiss") {
          body = { is_dismissed: val, apply_to_group: true };
        } else {
          body = { is_starred: val, apply_to_group: true };
        }
        await apiJson(`/api/notices/${id}`, {
          method: "PATCH",
          body: JSON.stringify(body),
        });
        if (action === "star") {
          showToast(
            val ? "⭐ 已星标并自动排入「⭐ 个人日历清单」" : "已取消星标并移出个人日历",
            "ok"
          );
        } else if (action === "dismiss") {
          showToast(
            val
              ? "已标记为不感兴趣（勾选上方「不感兴趣」可重新查看）"
              : "已恢复为感兴趣，回到正常待办流",
            "ok"
          );
        }
        await Promise.all([loadStats(), loadEvents(), loadStarredCalendar(), loadKeywordMatches()]);
      } catch (err) {
        showToast(`操作失败：${err.message}`, "err");
      }
    };
    $("eventsContainer").addEventListener("click", handleCardClick);
    if ($("keywordMatchesContainer")) {
      $("keywordMatchesContainer").addEventListener("click", handleCardClick);
    }

    // [05] 自定义关注词管理交互
    if ($("btnAddKeywords")) {
      $("btnAddKeywords").addEventListener("click", async () => {
        const inp = $("keywordInput");
        const val = inp ? inp.value : "";
        if (inp) inp.value = "";
        await addCustomKeywordsFromString(val);
      });
    }
    if ($("keywordInput")) {
      $("keywordInput").addEventListener("keydown", async (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          const val = e.target.value;
          e.target.value = "";
          await addCustomKeywordsFromString(val);
        }
      });
    }
    if ($("keywordAgeSelect")) {
      $("keywordAgeSelect").addEventListener("change", async (e) => {
        state.keywordMaxAgeDays = Number(e.target.value) || 30;
        await saveGradePreferences("keyword_age");
      });
    }
    if ($("btnClearKeywords")) {
      $("btnClearKeywords").addEventListener("click", async () => {
        if (!state.customKeywords.length) return;
        if (!confirm("确定清空所有自定义关注词吗？")) return;
        state.customKeywords = [];
        await saveGradePreferences("keywords");
      });
    }
    document.querySelectorAll(".preset-kw-chip").forEach((chip) => {
      chip.addEventListener("click", async () => {
        await addCustomKeywordsFromString(chip.dataset.presetKw || "");
      });
    });
    if ($("keywordPillsWall")) {
      $("keywordPillsWall").addEventListener("click", async (e) => {
        const delBtn = e.target.closest("button[data-remove-kw]");
        if (!delBtn) return;
        const targetKw = delBtn.dataset.removeKw;
        state.customKeywords = state.customKeywords.filter(
          (k) => k.toLowerCase() !== String(targetKw || "").toLowerCase()
        );
        await saveGradePreferences("keywords");
      });
    }

    // 开屏重点关注词预警弹窗交互
    const kwModal = $("keywordAlertModal");
    const closeKwModal = () => kwModal && kwModal.classList.add("hidden");
    if ($("btnCloseKeywordAlertModal")) {
      $("btnCloseKeywordAlertModal").addEventListener("click", closeKwModal);
    }
    if ($("btnSnoozeKeywordAlerts")) {
      $("btnSnoozeKeywordAlerts").addEventListener("click", closeKwModal);
    }
    if (kwModal) {
      kwModal.addEventListener("click", (e) => {
        if (e.target === kwModal) closeKwModal();
      });
    }
    if ($("btnAckKeywordAlerts")) {
      $("btnAckKeywordAlerts").addEventListener("click", async () => {
        const btn = $("btnAckKeywordAlerts");
        btn.disabled = true;
        try {
          await apiJson("/api/keyword-alerts/ack", {
            method: "POST",
            body: JSON.stringify({ ack_all: true }),
          });
          closeKwModal();
          showToast("✓ 已确认本批重点关注词提醒，后续不再重复弹出", "ok");
        } catch (err) {
          showToast(`确认失败：${err.message}`, "err");
        } finally {
          btn.disabled = false;
        }
      });
    }
    if ($("keywordAlertModalBody")) {
      $("keywordAlertModalBody").addEventListener("click", async (e) => {
        const btn = e.target.closest("button[data-alert-action]");
        if (!btn) return;
        const act = btn.dataset.alertAction;
        if (act === "star") {
          const id = btn.dataset.id;
          const val = btn.dataset.val === "true";
          try {
            await apiJson(`/api/notices/${id}`, {
              method: "PATCH",
              body: JSON.stringify({ is_starred: val, apply_to_group: true }),
            });
            btn.dataset.val = String(!val);
            btn.classList.toggle("active-star", val);
            btn.textContent = val ? "★ 已在个人日历" : "☆ 星标入日历";
            showToast(val ? "⭐ 已星标入个人日历" : "已取消星标", "ok");
            await Promise.all([loadStats(), loadEvents(), loadStarredCalendar(), loadKeywordMatches()]);
          } catch (err) {
            showToast(`操作失败：${err.message}`, "err");
          }
        } else if (act === "locate") {
          const evKey = btn.dataset.eventKey;
          closeKwModal();
          switchTab("events");
          setTimeout(() => {
            const card = document.querySelector(`#eventsContainer .notice-card[data-event-key="${evKey}"]`);
            if (card) {
              card.scrollIntoView({ behavior: "smooth", block: "center" });
              card.classList.add("flash-locate");
              setTimeout(() => card.classList.remove("flash-locate"), 2200);
            }
          }, 80);
        }
      });
    }

    // 个人月历导航与点击日期
    $("btnCalPrev").addEventListener("click", () => {
      state.calMonth -= 1;
      if (state.calMonth < 0) {
        state.calMonth = 11;
        state.calYear -= 1;
      }
      renderMonthCalendar(state.starredCache);
    });
    $("btnCalNext").addEventListener("click", () => {
      state.calMonth += 1;
      if (state.calMonth > 11) {
        state.calMonth = 0;
        state.calYear += 1;
      }
      renderMonthCalendar(state.starredCache);
    });
    $("btnCalToday").addEventListener("click", () => {
      state.calYear = nowDate.getFullYear();
      state.calMonth = nowDate.getMonth();
      state.selectedCalDate = formatYmd(nowDate.getFullYear(), nowDate.getMonth(), nowDate.getDate());
      renderMonthCalendar(state.starredCache);
    });
    $("calGrid").addEventListener("click", (e) => {
      const cell = e.target.closest(".cal-cell");
      if (!cell) return;
      state.selectedCalDate = cell.dataset.calDate || "";
      renderMonthCalendar(state.starredCache);
    });

    // 个人星标清单内交互（展开微调、保存起止时间与备忘、完成、移出）
    $("starredChecklistContainer").addEventListener("click", async (e) => {
      const btn = e.target.closest("button[data-action]");
      if (!btn) return;
      const action = btn.dataset.action;
      const id = btn.dataset.id;

      if (action === "toggle-editor") {
        const panel = $(`editor-${id}`);
        if (panel) panel.classList.toggle("hidden");
        return;
      }

      try {
        if (action === "save-schedule") {
          const startVal = fromDatetimeLocalValue($(`edit-start-${id}`).value);
          const endVal = fromDatetimeLocalValue($(`edit-end-${id}`).value);
          const noteVal = $(`edit-note-${id}`).value.trim();
          await apiJson(`/api/notices/${id}`, {
            method: "PATCH",
            body: JSON.stringify({
              apply_to_group: true,
              custom_start_at: startVal,
              custom_deadline_at: endVal,
              user_note: noteVal,
            }),
          });
          showToast("✅ 个人日程起止时间与备忘已更新并同步至日历", "ok");
        } else if (action === "unstar") {
          await apiJson(`/api/notices/${id}`, {
            method: "PATCH",
            body: JSON.stringify({ is_starred: false, apply_to_group: true }),
          });
          showToast("已从个人日历清单移出", "ok");
        } else if (action === "read") {
          const val = btn.dataset.val === "true";
          await apiJson(`/api/notices/${id}`, {
            method: "PATCH",
            body: JSON.stringify({ is_read: val, apply_to_group: true }),
          });
        }
        await Promise.all([loadStats(), loadEvents(), loadStarredCalendar()]);
      } catch (err) {
        showToast(`更新失败：${err.message}`, "err");
      }
    });

    // 回收站捞回
    $("recycleContainer").addEventListener("click", async (e) => {
      const btn = e.target.closest('button[data-action="restore"]');
      if (!btn) return;
      const rawId = btn.dataset.rawId;
      btn.disabled = true;
      btn.textContent = "正在捞回...";
      try {
        const res = await apiJson(`/api/recycle-bin/${rawId}/restore`, { method: "POST" });
        showToast(`已捞回「${res.title}」至重点待办流`, "ok");
        await refreshAll();
      } catch (err) {
        showToast(`捞回失败：${err.message}`, "err");
        btn.disabled = false;
        btn.textContent = "↩ 捞回至待办";
      }
    });

    // 手动同步
    $("btnSyncNow").addEventListener("click", async () => {
      const btn = $("btnSyncNow");
      const spinner = $("syncSpinner");
      const label = $("syncBtnText");
      btn.disabled = true;
      spinner.classList.add("spinning");
      label.textContent = "同步中...";
      try {
        const res = await apiJson("/api/sync", {
          method: "POST",
          body: JSON.stringify({ sources: ["all"] }),
        });
        const newSum = (res.sources || []).reduce((acc, s) => acc + (s.new_total || 0), 0);
        const curated = res.l3 ? res.l3.curated_count || 0 : 0;
        showToast(`同步完成：新增抓取 ${newSum} 条，入选重要 ${curated} 条`, "ok");
        await refreshAll();
      } catch (err) {
        showToast(`同步提示：${err.message}`, "err");
      } finally {
        btn.disabled = false;
        spinner.classList.remove("spinning");
        label.textContent = "立即同步 SYNC";
      }
    });

    // 一键测试推送
    const pushModal = $("pushTestModal");
    const closePushModal = () => pushModal.classList.add("hidden");
    $("btnClosePushModal").addEventListener("click", closePushModal);
    $("btnClosePushModalFooter").addEventListener("click", closePushModal);
    pushModal.addEventListener("click", (e) => {
      if (e.target === pushModal) closePushModal();
    });

    const channelDisplay = {
      pushplus: "PushPlus（个人微信直推）",
      email_smtp: "QQ邮箱 / SMTP（微信QQ邮箱提醒）",
      wecom_bot: "企业微信群机器人",
      serverchan: "Server酱（SCT）",
    };

    $("btnTestPush").addEventListener("click", async () => {
      const btn = $("btnTestPush");
      btn.disabled = true;
      try {
        const res = await apiJson("/api/push/test", { method: "POST" });
        const bodyEl = $("pushTestModalBody");
        if (!res.configured) {
          const guideHtml = (res.setup_guide || [])
            .map(
              (g) => `
              <div class="evidence-quote" style="margin:10px 0;">
                <div style="font-weight:700;color:var(--text);margin-bottom:4px;">${escapeHtml(g.name)}</div>
                <div>${escapeHtml(g.steps)}</div>
              </div>`
            )
            .join("");
          bodyEl.innerHTML = `
            <p style="margin-top:0;font-weight:600;color:var(--warn-text);">⚠️ ${escapeHtml(res.message)}</p>
            <p class="muted">若学校/单位企业微信限制普通成员添加群机器人，推荐任选以下免管理员方案：</p>
            ${guideHtml}
          `;
          pushModal.classList.remove("hidden");
        } else {
          const rowsHtml = (res.channels || [])
            .map(
              (ch) => `
              <div class="source-link-row" style="padding:8px 10px;border:1px solid var(--border);border-radius:8px;margin-bottom:8px;">
                <strong>${ch.success ? "✅" : "❌"} ${escapeHtml(channelDisplay[ch.channel] || ch.channel)}</strong>
                <span class="muted" style="margin:0;">${escapeHtml(ch.message || "")}</span>
              </div>`
            )
            .join("");
          bodyEl.innerHTML = `
            <p style="margin-top:0;font-weight:600;color:${res.ok ? "var(--ok-text)" : "var(--err-text)"};">${escapeHtml(res.message)}</p>
            ${rowsHtml}
          `;
          pushModal.classList.remove("hidden");
          showToast(res.message, res.ok ? "ok" : "err");
        }
      } catch (err) {
        showToast(`测试推送失败：${err.message}`, "err");
      } finally {
        btn.disabled = false;
      }
    });

    // ICS 弹窗（优先个人星标日历 + 全量日历）
    const modal = $("calendarModal");
    const openModal = () => {
      $("icsStarredUrlInput").value = `${window.location.origin}/api/calendar.ics?starred_only=true`;
      $("icsUrlInput").value = `${window.location.origin}/api/calendar.ics`;
      modal.classList.remove("hidden");
    };
    const closeModal = () => modal.classList.add("hidden");
    $("btnCalendar").addEventListener("click", openModal);
    $("btnCloseModal").addEventListener("click", closeModal);
    $("btnCloseModalFooter").addEventListener("click", closeModal);
    modal.addEventListener("click", (e) => {
      if (e.target === modal) closeModal();
    });

    const copyInput = async (inputId, msg) => {
      const el = $(inputId);
      try {
        await navigator.clipboard.writeText(el.value);
      } catch {
        el.select();
        document.execCommand("copy");
      }
      showToast(msg, "ok");
    };
    $("btnCopyStarredIcsUrl").addEventListener("click", () =>
      copyInput("icsStarredUrlInput", "已复制个人星标日历订阅链接")
    );
    $("btnCopyIcsUrl").addEventListener("click", () =>
      copyInput("icsUrlInput", "已复制全部重要截止日历订阅链接")
    );
  }

  initTheme();
  initCyberAnimations();
  bindEvents();
  refreshAll();
})();
