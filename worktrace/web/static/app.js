(() => {
  "use strict";

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  const REPORT_PRESETS = {
    standard:
      "请按以下结构生成标准研发日报：\n1. 今日核心进展（按项目/模块分组，突出代码提交、问题定位与关键产出）\n2. 沟通与协作（飞书/会议/邮件中的关键结论与待办）\n3. 阻塞与风险\n4. 明日工作计划\n要求：客观精炼、避免流水账，使用 Markdown 列表输出。",
    outcome:
      "请以成果为导向生成本周工作周报：\n1. 本周核心交付与量化成果（突出上线/完成的功能、解决的关键问题）\n2. 重点项目推进与跨团队协同\n3. 技术沉淀与效率改进\n4. 下周重点目标与排期\n要求：面向团队管理者阅读，语言专业、条理清晰。",
    minimal:
      "请用极简三点式总结工作内容：\n- **已完成**：不超过 3 条核心产出\n- **进行中**：当前推进事项与进度\n- **下一步**：接下来最优先的 1-2 件事\n要求：每条一句话，总字数控制在 250 字以内。",
  };

  const state = {
    tab: "dashboard",
    tlGranularity: "session",
    repType: "daily",
    repPromptTab: "daily",
    dailyReportPrompt: "",
    weeklyReportPrompt: "",
    weeklyDailyRefs: [],
    mcpMode: "streamable_http",
    mcpSnippets: null,
    config: null,
    paused: false,
    timelineItems: [],
    workCards: [],
    timelineWorkCards: [],
    filteredWorkCards: [],
    llmConfigured: false,
    llmAutoTrigger: null,
    gitDefaults: null,
    activeDetailCard: null,
    activeDetailText: "",
    reportPromptInitialized: false,
    reportAbortController: null,
    reportStreaming: false,
    repCalMonth: "",
    repCalData: {},
    repSelectedDate: "",
    activeSavedReportId: null,
    activeSavedReportMeta: null,
    lastPollAt: 0,
    lastAutoTriggeredAt: null,
    lastWorkCardCount: null,
    autoRefreshTimer: null,
    updateInfo: null,
    updateBannerDismissed: false,
    updateBusy: false,
    updatePollTimer: null,
    updateReconnecting: false,
    updateChecking: false,
    customAiSources: [],
    autoDiscoverExclude: [],
    editingAiSourceIndex: -1,
    aiSourceTools: [],
  };

  function todayStr() {
    const d = new Date();
    const off = d.getTimezoneOffset() * 60000;
    return new Date(d.getTime() - off).toISOString().slice(0, 10);
  }

  function formatSeconds(sec) {
    const total = Math.max(0, Math.round(Number(sec || 0)));
    if (total < 60) return `${total}s`;
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    if (h > 0) return m > 0 ? `${h}h ${m}m` : `${h}h`;
    return s > 0 ? `${m}m ${s}s` : `${m}m`;
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function renderInlineMarkdown(escapedLine) {
    return escapedLine
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  }

  function renderMarkdown(mdText) {
    const raw = String(mdText ?? "");
    if (!raw.trim()) {
      return '<div class="empty-state">暂无预览内容</div>';
    }

    const lines = raw.replace(/\r\n/g, "\n").split("\n");
    const out = [];
    let inCodeBlock = false;
    let codeLines = [];
    let listType = null; // "ul" | "ol"

    const closeList = () => {
      if (listType) {
        out.push(`</${listType}>`);
        listType = null;
      }
    };

    for (const line of lines) {
      if (line.trim().startsWith("```")) {
        closeList();
        if (!inCodeBlock) {
          inCodeBlock = true;
          codeLines = [];
        } else {
          out.push(`<pre><code>${escapeHtml(codeLines.join("\n"))}</code></pre>`);
          inCodeBlock = false;
          codeLines = [];
        }
        continue;
      }

      if (inCodeBlock) {
        codeLines.push(line);
        continue;
      }

      const trimmed = line.trim();
      if (!trimmed) {
        closeList();
        continue;
      }

      if (/^---+$/.test(trimmed) || /^\*\*\*+$/.test(trimmed)) {
        closeList();
        out.push("<hr />");
        continue;
      }

      const hMatch = trimmed.match(/^(#{1,3})\s+(.+)$/);
      if (hMatch) {
        closeList();
        const level = hMatch[1].length;
        out.push(`<h${level}>${renderInlineMarkdown(escapeHtml(hMatch[2]))}</h${level}>`);
        continue;
      }

      const bqMatch = trimmed.match(/^>\s?(.*)$/);
      if (bqMatch) {
        closeList();
        out.push(`<blockquote>${renderInlineMarkdown(escapeHtml(bqMatch[1]))}</blockquote>`);
        continue;
      }

      const ulMatch = trimmed.match(/^[-*]\s+(.+)$/);
      if (ulMatch) {
        if (listType !== "ul") {
          closeList();
          listType = "ul";
          out.push("<ul>");
        }
        out.push(`<li>${renderInlineMarkdown(escapeHtml(ulMatch[1]))}</li>`);
        continue;
      }

      const olMatch = trimmed.match(/^\d+\.\s+(.+)$/);
      if (olMatch) {
        if (listType !== "ol") {
          closeList();
          listType = "ol";
          out.push("<ol>");
        }
        out.push(`<li>${renderInlineMarkdown(escapeHtml(olMatch[1]))}</li>`);
        continue;
      }

      closeList();
      out.push(`<p>${renderInlineMarkdown(escapeHtml(trimmed))}</p>`);
    }

    if (inCodeBlock) {
      out.push(`<pre><code>${escapeHtml(codeLines.join("\n"))}</code></pre>`);
    }
    closeList();
    return out.join("\n");
  }

  function toast(msg, kind = "info") {
    const box = $("#toast-container");
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = msg;
    box.appendChild(el);
    setTimeout(() => el.remove(), 3500);
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
      ...opts,
    });
    if (!res.ok) {
      const txt = await res.text();
      throw new Error(`${res.status} ${txt}`);
    }
    return res.json();
  }

  function getItemTimestamp(item) {
    return String(
      item?.timestamp ||
        item?.updated_at ||
        item?.started_at ||
        item?.start_time ||
        item?.created_at ||
        ""
    );
  }

  function sortNewestFirst(items) {
    return [...(items || [])].sort((a, b) =>
      getItemTimestamp(b).localeCompare(getItemTimestamp(a))
    );
  }

  // Navigation
  const TAB_TITLES = {
    dashboard: "工作总览",
    timeline: "工作时间轴",
    "raw-explorer": "原始记录与检索",
    "ai-sessions": "AI 对话记录",
    "im-records": "飞书与邮件",
    report: "日报 / 周报",
    config: "配置中心与 MCP",
  };

  function switchConfigSubTab(subtab) {
    const target = subtab || "ai";
    $$("#cfg-subtabs .cfg-subtab").forEach((btn) => {
      const active = btn.dataset.cfgTab === target;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    $$(".cfg-pane").forEach((pane) => {
      pane.classList.toggle("active", pane.id === `cfg-pane-${target}`);
    });
  }

  function jumpToLlmConfig() {
    switchTab("config");
    switchConfigSubTab("ai");
    setTimeout(() => {
      $("#cfg-llm-card")?.scrollIntoView({ behavior: "smooth", block: "start" });
    }, 60);
  }

  function switchTab(tab) {
    state.tab = tab;
    $$(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    $$(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tab}`));
    $("#page-title").textContent = TAB_TITLES[tab] || "WorkTrace";

    if (tab === "dashboard") loadDashboard();
    else if (tab === "timeline") loadWorkCardsTimeline();
    else if (tab === "raw-explorer") {
      if ($("#search-query").value.trim()) runSearch();
      else loadTimeline();
    } else if (tab === "ai-sessions") {
      loadAiSourceTools();
      loadAISessions();
    } else if (tab === "im-records") loadIMRecords();
    else if (tab === "report") loadReport();
    else if (tab === "config") {
      loadConfig();
      loadAiSourceTools();
      loadMCPSnippets();
      scanGitDefaults(false);
    }
  }

  function formatCooldown(sec) {
    const s = Math.max(0, Math.round(Number(sec || 0)));
    if (s <= 0) return "已就绪";
    const m = Math.floor(s / 60);
    const rem = s % 60;
    if (m > 0) return rem > 0 ? `${m}m ${rem}s` : `${m}m`;
    return `${rem}s`;
  }

  function updateLlmTriggerUI(status) {
    if (typeof status?.llm_configured === "boolean") {
      state.llmConfigured = status.llm_configured;
    }
    const info = status?.llm_auto_trigger;
    if (info && typeof info === "object") {
      state.llmAutoTrigger = info;
    }
    const trig = state.llmAutoTrigger;
    const cfgPill = $("#llm-trigger-status");
    const wcPill = $("#wc-llm-trigger-pill");
    if (!trig) return;

    const minEvents = Number(trig.min_events_to_trigger ?? 20);
    const newEvents = Number(trig.new_events_since_last ?? 0);
    const score = Number(trig.signal_score ?? 0);
    const scoreThreshold = Number(trig.score_threshold ?? 80);
    const effectiveIntervalMin = Math.max(
      10,
      Math.round(Number(trig.effective_interval_sec ?? trig.min_interval_sec ?? 600) / 60)
    );
    const emptyStreak = Number(trig.empty_streak ?? 0);
    const cooldownSec = Math.max(0, Number(trig.cooldown_remaining_sec ?? 0));
    const cooldownText = formatCooldown(cooldownSec);
    const lastHM = extractHM(trig.last_triggered_at || "");
    const triggerReason = String(trig.trigger_reason || "");
    const isReady = Boolean(
      trig.enabled &&
        cooldownSec <= 0 &&
        triggerReason &&
        triggerReason !== "cooldown" &&
        triggerReason !== "low_signal_waiting"
    );
    const backoffText = emptyStreak > 0 ? ` · 退避 ${Math.min(3, 1 + emptyStreak)}x` : "";
    const lastText = lastHM ? ` · 上次更新 ${lastHM}` : "";

    if (cfgPill) {
      cfgPill.classList.toggle("is-off", !trig.enabled);
      cfgPill.classList.toggle("is-ready", isReady);
      if (trig.enabled) {
        cfgPill.textContent = `智能触发：信号分 ${score}/${scoreThreshold} · 活跃 ${newEvents}/${minEvents} 条 · 冷却 ${cooldownText}（周期 ${effectiveIntervalMin}m${backoffText}${lastText}）`;
      } else {
        cfgPill.textContent = `自动更新未开启（当前信号分 ${score}/${scoreThreshold} · 活跃 ${newEvents} 条，开启后自动识别里程碑/切换/停顿更新卡片）`;
      }
    }

    if (wcPill) {
      const showPill = Boolean(state.llmConfigured || trig.enabled);
      wcPill.classList.toggle("hidden", !showPill);
      wcPill.classList.toggle("is-off", !trig.enabled);
      wcPill.classList.toggle("is-ready", isReady);
      if (trig.enabled) {
        wcPill.textContent = isReady
          ? `✨ 自动更新就绪（信号分 ${score}/${scoreThreshold}${lastText}）`
          : `🤖 信号分 ${score}/${scoreThreshold} · 冷却 ${cooldownText}${backoffText}${lastText}`;
      } else if (showPill) {
        wcPill.textContent = "自动更新未开启（点击配置）";
      }
    }
  }

  function isAnyModalOpen() {
    const detailOpen = Boolean($("#detail-modal-overlay") && !$("#detail-modal-overlay").classList.contains("hidden"));
    const manualOpen = Boolean($("#manual-card-modal") && !$("#manual-card-modal").classList.contains("hidden"));
    const updateOpen = Boolean($("#update-modal") && !$("#update-modal").classList.contains("hidden"));
    return detailOpen || manualOpen || updateOpen;
  }

  async function pollStatusOnce() {
    if (document.visibilityState !== "visible") return;
    state.lastPollAt = Date.now();
    try {
      const status = await api("/api/status");
      const newTriggeredAt = status?.llm_auto_trigger?.last_triggered_at || null;
      const newCardCount = Number(status?.db_stats?.tables?.work_cards ?? 0);
      const prevTriggeredAt = state.lastAutoTriggeredAt;
      const prevCardCount = state.lastWorkCardCount;

      updatePrivacyUI(status);

      const triggeredAdvanced = Boolean(newTriggeredAt && prevTriggeredAt !== null && newTriggeredAt !== prevTriggeredAt);
      const countChanged = Boolean(prevCardCount !== null && newCardCount !== prevCardCount);

      state.lastAutoTriggeredAt = newTriggeredAt;
      state.lastWorkCardCount = newCardCount;

      if ((triggeredAdvanced || countChanged) && !isAnyModalOpen() && !state.reportStreaming) {
        if (state.tab === "timeline") {
          await loadWorkCardsTimeline();
        } else if (state.tab === "dashboard") {
          await loadDashboard();
        }
        if (triggeredAdvanced) {
          toast("✨ 工作时间轴已自动更新", "info");
        }
      }
    } catch {
      // silent background poll failure
    }
  }

  function startAutoRefreshLoop() {
    if (state.autoRefreshTimer) {
      clearInterval(state.autoRefreshTimer);
    }
    state.autoRefreshTimer = setInterval(() => {
      if (document.visibilityState === "visible") {
        pollStatusOnce();
      }
    }, 30000);
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible" && Date.now() - state.lastPollAt > 15000) {
        pollStatusOnce();
      }
    });
  }

  function updatePrivacyUI(status) {
    const paused = Boolean(status?.privacy_paused);
    state.paused = paused;
    $("#privacy-dot").classList.toggle("paused", paused);
    $("#privacy-label").textContent = paused ? "隐私暂停中" : "正常采集中";
    const chip = $("#topbar-status-chip");
    chip.textContent = paused ? "隐私暂停" : "运行中";
    chip.classList.toggle("paused", paused);
    $("#btn-toggle-pause").textContent = paused ? "▶️ 恢复采集" : "⏸️ 暂停采集";

    const tables = status?.db_stats?.tables || {};
    const total = Object.values(tables).reduce((a, b) => a + Number(b || 0), 0);
    $("#sidebar-db-mini").textContent = `本地记录: ${total} 条`;
    if (status?.db_stats?.tables?.work_cards !== undefined && state.lastWorkCardCount === null) {
      state.lastWorkCardCount = Number(status.db_stats.tables.work_cards);
    }
    if (status?.llm_auto_trigger?.last_triggered_at && state.lastAutoTriggeredAt === null) {
      state.lastAutoTriggeredAt = status.llm_auto_trigger.last_triggered_at;
    }
    updateLlmTriggerUI(status);
    updateVersionUI(status);
    if (status?.auto_start_status) {
      updateAutoStartUI(status.auto_start_status);
    }
  }

  function updateAutoStartUI(st) {
    const badge = $("#autostart-status-badge");
    const repairBtn = $("#btn-autostart-repair");
    const msgEl = $("#autostart-status-msg");
    if (!badge || !st || typeof st !== "object") return;

    const status = String(st.status || "disabled");
    const labelMap = {
      enabled: { text: "已启用", cls: "badge-on" },
      path_mismatch: { text: "路径不一致", cls: "badge-warn" },
      missing_target: { text: "目标不存在", cls: "badge-err" },
      disabled_by_windows: { text: "被系统启动项禁用", cls: "badge-err" },
      unsupported: { text: "不支持", cls: "badge-off" },
      disabled: { text: "未启用", cls: "badge-off" },
    };
    const meta = labelMap[status] || labelMap.disabled;
    badge.className = `badge-tag autostart-badge ${meta.cls}`;
    badge.textContent = meta.text;

    if (repairBtn) {
      repairBtn.classList.toggle("hidden", !st.can_auto_repair);
    }
    if (msgEl) {
      const msg = String(st.message || "").trim();
      const showMsg = Boolean(msg && status !== "enabled" && status !== "disabled");
      msgEl.textContent = showMsg ? msg : "";
      msgEl.classList.toggle("hidden", !showMsg);
    }
  }

  async function refreshAutoStartStatus(showToast = false) {
    const btn = $("#btn-autostart-refresh");
    if (btn && showToast) btn.disabled = true;
    try {
      const st = await api("/api/autostart/status");
      updateAutoStartUI(st);
      if (showToast) {
        toast(st.message || "已完成开机自启状态校验", st.status === "enabled" ? "success" : "info");
      }
    } catch (err) {
      if (showToast) toast(`校验开机自启失败: ${err.message}`, "error");
    } finally {
      if (btn && showToast) btn.disabled = false;
    }
  }

  async function repairAutoStart() {
    const btn = $("#btn-autostart-repair");
    if (btn) btn.disabled = true;
    try {
      const res = await api("/api/autostart/repair", { method: "POST" });
      if (res?.status) updateAutoStartUI(res.status);
      if (res?.ok && res?.repaired) {
        if ($("#cfg-auto-start")) $("#cfg-auto-start").checked = true;
        if (state.config?.server) state.config.server.auto_start = true;
        toast("已修复 Windows 开机自启路径", "success");
      } else {
        toast(`修复未完成: ${res?.status?.message || res?.error || "未知原因"}`, "warning");
      }
    } catch (err) {
      toast(`修复开机自启失败: ${err.message}`, "error");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  // Software Update UX
  function formatVersion(ver) {
    const s = String(ver || "").trim();
    if (!s) return "";
    return s.startsWith("v") ? s : `v${s}`;
  }

  function clearUpdatePollTimer() {
    if (state.updatePollTimer) {
      clearTimeout(state.updatePollTimer);
      state.updatePollTimer = null;
    }
  }

  function updateVersionUI(status) {
    const upd = status?.update && typeof status.update === "object" ? status.update : null;
    if (upd) {
      state.updateInfo = { ...(state.updateInfo || {}), ...upd };
    }
    const info = state.updateInfo || {};
    const curVer = status?.version || info.current_version || "0.2.0";
    const latestVer = info.latest_version || "";
    const hasUpdate = Boolean(info.has_update);

    const verEl = $("#sidebar-version");
    if (verEl) {
      verEl.textContent = formatVersion(curVer);
    }

    const cfgStatusEl = $("#cfg-update-status");
    if (cfgStatusEl) {
      if (hasUpdate && latestVer) {
        cfgStatusEl.textContent = `当前版本 ${formatVersion(curVer)} · 发现新版本 ${formatVersion(latestVer)}`;
        cfgStatusEl.classList.add("has-update");
      } else if (info.state === "checking") {
        cfgStatusEl.textContent = `当前版本 ${formatVersion(curVer)} · 正在检查更新...`;
        cfgStatusEl.classList.remove("has-update");
      } else if (info.state === "error" && info.last_error) {
        cfgStatusEl.textContent = `当前版本 ${formatVersion(curVer)} · 检查失败: ${info.last_error}`;
        cfgStatusEl.classList.remove("has-update");
      } else {
        const checkedHint = info.last_checked_at
          ? `（上次检查: ${String(info.last_checked_at).replace("T", " ").slice(0, 19)}）`
          : "";
        cfgStatusEl.textContent = `当前已是最新版本 ${formatVersion(curVer)}${checkedHint}`;
        cfgStatusEl.classList.remove("has-update");
      }
    }

    const applyBtn = $("#btn-cfg-apply-update");
    if (applyBtn) {
      applyBtn.classList.toggle("hidden", !hasUpdate);
    }

    const banner = $("#update-banner");
    const bannerText = $("#update-banner-text");
    if (banner) {
      const showBanner = Boolean(hasUpdate && !state.updateBannerDismissed);
      banner.classList.toggle("hidden", !showBanner);
      if (bannerText && latestVer) {
        bannerText.textContent = `🎉 发现新版本 ${formatVersion(latestVer)}（当前 ${formatVersion(curVer)}）`;
      }
    }
  }

  function setUpdateProgressUI(visible, pct, stageText, opts = {}) {
    const wrap = $("#upd-progress-wrap");
    const bar = $("#upd-progress-bar");
    const stage = $("#upd-progress-stage");
    if (!wrap || !bar || !stage) return;

    wrap.classList.toggle("hidden", !visible);
    if (!visible) return;

    const indeterminate = Boolean(opts.indeterminate);
    const isError = Boolean(opts.isError);
    bar.classList.toggle("is-indeterminate", indeterminate);
    bar.classList.toggle("is-error", isError);
    if (indeterminate) {
      bar.style.width = "100%";
    } else {
      const clamped = Math.max(0, Math.min(100, Number(pct ?? 0)));
      bar.style.width = `${clamped}%`;
    }
    if (stageText !== undefined) {
      stage.textContent = String(stageText);
    }
  }

  function applyUpdateModalButtons() {
    const closeX = $("#upd-modal-close-x");
    const cancelBtn = $("#btn-upd-cancel");
    const startBtn = $("#btn-upd-start");
    const info = state.updateInfo || {};
    const canSelfUpdate = info.can_self_update !== false;

    const locked = Boolean(state.updateReconnecting);
    if (closeX) closeX.disabled = locked;
    if (cancelBtn) cancelBtn.disabled = locked;

    if (startBtn) {
      if (state.updateReconnecting) {
        startBtn.disabled = true;
        startBtn.textContent = "正在重启更新...";
      } else if (state.updateBusy) {
        startBtn.disabled = true;
        startBtn.textContent = "更新处理中...";
      } else if (!canSelfUpdate) {
        startBtn.disabled = true;
        startBtn.textContent = "源码模式不支持一键更新";
      } else if (info.state === "ready_to_install") {
        startBtn.disabled = false;
        startBtn.textContent = "立即重启并完成更新";
      } else if (info.state === "error") {
        startBtn.disabled = false;
        startBtn.textContent = "重试安全更新";
      } else {
        startBtn.disabled = false;
        startBtn.textContent = "确认并安全更新";
      }
    }
  }

  function renderUpdateModalFromInfo(info) {
    if (!info || typeof info !== "object") return;
    state.updateInfo = { ...(state.updateInfo || {}), ...info };
    const curVer = formatVersion(info.current_version || "0.2.0");
    const latestVer = formatVersion(info.latest_version || info.current_version || "0.2.0");

    const jumpEl = $("#upd-version-jump");
    if (jumpEl) {
      jumpEl.textContent = `${curVer} → ${latestVer}`;
    }

    const busyTasks = Array.isArray(info.busy_tasks) ? info.busy_tasks : [];
    const busyBox = $("#upd-busy-warning");
    const busyText = $("#upd-busy-warning-text");
    if (busyBox) {
      busyBox.classList.toggle("hidden", busyTasks.length === 0);
      if (busyText && busyTasks.length > 0) {
        const names = busyTasks
          .map((t) => (typeof t === "string" ? t : t?.name || t?.label || "后台任务"))
          .join("、");
        busyText.textContent = `当前正在执行：${names}。点击确认更新后，系统会等待任务平稳完成并保存 SQLite 数据库，再自动重启切换至 ${latestVer}。`;
      }
    }

    const canSelfUpdate = Boolean(info.can_self_update);
    const sourceHint = $("#upd-source-hint");
    if (sourceHint) {
      sourceHint.classList.toggle("hidden", canSelfUpdate);
    }

    const notesEl = $("#upd-release-notes");
    if (notesEl) {
      const notes = String(info.release_notes || "").trim();
      notesEl.innerHTML = notes
        ? renderMarkdown(notes)
        : '<div class="empty-state">暂无发布说明</div>';
    }

    const ghLink = $("#upd-github-link");
    if (ghLink) {
      const url = String(info.release_url || "").trim();
      if (url && /^https?:\/\//i.test(url)) {
        ghLink.href = url;
      } else {
        ghLink.href = "https://github.com/leilei3167/worktrace/releases";
      }
    }

    const st = String(info.state || "idle");
    const pct = Number(info.progress_pct ?? 0);
    if (st === "downloading") {
      setUpdateProgressUI(true, pct, `正在下载更新包... ${Math.round(pct)}%`);
    } else if (st === "verifying") {
      setUpdateProgressUI(true, 100, "正在校验 SHA256 并解压更新包...", { indeterminate: true });
    } else if (st === "ready_to_install") {
      setUpdateProgressUI(true, 100, "更新包已就绪，正在准备安全替换...");
    } else if (st === "quiescing" || st === "applying") {
      setUpdateProgressUI(
        true,
        100,
        `正在等待后台任务完成、保存数据库并重启至 ${latestVer}...`,
        { indeterminate: true }
      );
    } else if (st === "error") {
      setUpdateProgressUI(
        true,
        pct,
        `更新失败：${info.last_error || "未知错误"}`,
        { isError: true }
      );
    } else {
      setUpdateProgressUI(false, 0, "");
    }

    applyUpdateModalButtons();
  }

  async function checkForUpdates(manual = true) {
    if (state.updateChecking) return;
    state.updateChecking = true;
    const miniBtn = $("#btn-check-update-mini");
    const cfgBtn = $("#btn-cfg-check-update");
    const miniOrig = miniBtn ? miniBtn.textContent : "";
    const cfgOrig = cfgBtn ? cfgBtn.textContent : "";
    if (miniBtn) {
      miniBtn.disabled = true;
      miniBtn.textContent = "检查中...";
    }
    if (cfgBtn) {
      cfgBtn.disabled = true;
      cfgBtn.textContent = "⏳ 检查中...";
    }
    try {
      const info = await api("/api/update/check", { method: "POST", body: "{}" });
      state.updateInfo = info;
      if (info?.has_update) {
        state.updateBannerDismissed = false;
      }
      updateVersionUI({ version: info?.current_version, update: info });
      if (manual) {
        if (info?.state === "error" && info?.last_error) {
          toast(`检查更新失败: ${info.last_error}`, "error");
        } else if (info?.has_update) {
          toast(`发现新版本 ${formatVersion(info.latest_version)}`, "info");
        } else {
          toast(`当前已是最新版本 ${formatVersion(info?.current_version || "0.2.0")}`, "success");
        }
      }
    } catch (err) {
      if (manual) {
        toast(`检查更新失败: ${err.message}`, "error");
      }
    } finally {
      state.updateChecking = false;
      if (miniBtn) {
        miniBtn.disabled = false;
        miniBtn.textContent = miniOrig;
      }
      if (cfgBtn) {
        cfgBtn.disabled = false;
        cfgBtn.textContent = cfgOrig;
      }
    }
  }

  async function openUpdateModal() {
    const modal = $("#update-modal");
    if (!modal) return;
    modal.classList.remove("hidden");
    try {
      const info = await api("/api/update/status");
      renderUpdateModalFromInfo(info);
      updateVersionUI({ version: info?.current_version, update: info });
    } catch (err) {
      toast(`获取更新信息失败: ${err.message}`, "error");
      renderUpdateModalFromInfo(state.updateInfo || {});
    }
  }

  function closeUpdateModal() {
    if (state.updateReconnecting) return;
    clearUpdatePollTimer();
    $("#update-modal")?.classList.add("hidden");
  }

  async function waitForServerRestart(targetVersion) {
    state.updateReconnecting = true;
    state.updateBusy = true;
    const labelVer = formatVersion(targetVersion || state.updateInfo?.latest_version || "");
    setUpdateProgressUI(
      true,
      100,
      `正在等待后台任务完成、保存数据库并重启至 ${labelVer}...`,
      { indeterminate: true }
    );
    applyUpdateModalButtons();

    const targetNorm = String(targetVersion || "").replace(/^v/i, "");
    const startedAt = Date.now();
    const maxWaitMs = 90000;
    let sawDisconnect = false;

    while (Date.now() - startedAt < maxWaitMs) {
      await new Promise((r) => setTimeout(r, 1500));
      const controller = typeof AbortController === "function" ? new AbortController() : null;
      const reqTimer = controller ? setTimeout(() => controller.abort(), 3000) : null;
      try {
        const fetchOpts = controller
          ? { cache: "no-store", signal: controller.signal }
          : { cache: "no-store" };
        const res = await fetch("/api/status", fetchOpts);
        if (res.ok) {
          const data = await res.json();
          const curNorm = String(data?.version || "").replace(/^v/i, "");
          const updState = String(data?.update?.state || "");
          if (targetNorm && curNorm === targetNorm) {
            state.updateReconnecting = false;
            state.updateBusy = false;
            toast(`✅ 已成功更新至 ${formatVersion(targetVersion || data?.version)}`, "success");
            setTimeout(() => window.location.reload(), 600);
            return;
          }
          if (updState === "error") {
            let errMsg = String(data?.update?.last_error || "");
            if (!errMsg) {
              try {
                const detailRes = await fetch("/api/update/status", { cache: "no-store" });
                if (detailRes.ok) {
                  const detailData = await detailRes.json();
                  errMsg = String(detailData?.last_error || "");
                }
              } catch {
                // ignore detail fetch failure
              }
            }
            state.updateReconnecting = false;
            state.updateBusy = false;
            setUpdateProgressUI(
              true,
              100,
              `更新失败：${errMsg || "请查看 logs/updater.log"}`,
              { isError: true }
            );
            applyUpdateModalButtons();
            toast(`更新失败：${errMsg || "请查看日志"}`, "error");
            return;
          }
          if (
            sawDisconnect &&
            targetNorm &&
            curNorm &&
            curNorm !== targetNorm &&
            !["quiescing", "applying", "ready_to_install"].includes(updState)
          ) {
            state.updateReconnecting = false;
            state.updateBusy = false;
            setUpdateProgressUI(
              true,
              100,
              `更新未生效，服务已回滚至 ${formatVersion(curNorm)}，请查看 logs/updater.log。`,
              { isError: true }
            );
            applyUpdateModalButtons();
            toast(`更新未生效，已回滚至 ${formatVersion(curNorm)}`, "error");
            return;
          }
          if (sawDisconnect && !targetNorm) {
            state.updateReconnecting = false;
            state.updateBusy = false;
            toast(`✅ 已成功更新至 ${formatVersion(data?.version)}`, "success");
            setTimeout(() => window.location.reload(), 600);
            return;
          }
        } else {
          sawDisconnect = true;
        }
      } catch {
        sawDisconnect = true;
      } finally {
        if (reqTimer) clearTimeout(reqTimer);
      }
    }

    state.updateReconnecting = false;
    state.updateBusy = false;
    setUpdateProgressUI(
      true,
      100,
      "等待重启超时，请稍后手动刷新页面确认版本状态。",
      { isError: true }
    );
    applyUpdateModalButtons();
    toast("等待服务重启超时，请稍后手动刷新页面", "error");
  }

  async function startSafeUpdate() {
    if (state.updateBusy || state.updateReconnecting) return;
    let info = state.updateInfo || {};
    if (info.can_self_update === false) return;

    clearUpdatePollTimer();
    state.updateBusy = true;
    applyUpdateModalButtons();

    try {
      // Refresh latest state once before acting
      try {
        info = await api("/api/update/status");
        renderUpdateModalFromInfo(info);
      } catch {
        // continue with cached info
      }

      if (info.can_self_update === false) {
        state.updateBusy = false;
        applyUpdateModalButtons();
        return;
      }

      // Step 1: Download + verify + extract if not yet ready_to_install
      if (info.state !== "ready_to_install" && info.state !== "quiescing" && info.state !== "applying") {
        setUpdateProgressUI(true, 0, "正在启动下载任务...");
        const dlRes = await api("/api/update/download", { method: "POST", body: "{}" });
        if (dlRes && dlRes.ok === false) {
          throw new Error(dlRes.error || dlRes.last_error || "启动下载失败");
        }

        // Poll download progress every 500ms
        while (true) {
          await new Promise((r) => {
            state.updatePollTimer = setTimeout(r, 500);
          });
          state.updatePollTimer = null;

          const stInfo = await api("/api/update/status");
          renderUpdateModalFromInfo(stInfo);
          info = stInfo;

          if (stInfo.state === "ready_to_install") {
            break;
          }
          if (stInfo.state === "quiescing" || stInfo.state === "applying") {
            break;
          }
          if (stInfo.state === "error") {
            throw new Error(stInfo.last_error || "下载或校验更新包失败");
          }
          if (stInfo.state === "idle" || stInfo.state === "up_to_date") {
            throw new Error("更新状态异常重置，请重试");
          }
        }
      }

      // Step 2: Apply update (graceful shutdown + atomic swap)
      let targetVersion = info.latest_version || state.updateInfo?.latest_version || "";
      if (info.state === "ready_to_install") {
        setUpdateProgressUI(
          true,
          100,
          `正在等待后台任务完成、保存数据库并重启至 ${formatVersion(targetVersion)}...`,
          { indeterminate: true }
        );
        const applyRes = await api("/api/update/apply", { method: "POST", body: "{}" });
        if (applyRes && applyRes.ok === false) {
          throw new Error(applyRes.error || "应用更新失败");
        }
        targetVersion = applyRes?.target_version || targetVersion;
      }

      // Step 3: Poll /api/status waiting for graceful restart
      await waitForServerRestart(targetVersion);
    } catch (err) {
      clearUpdatePollTimer();
      state.updateBusy = false;
      state.updateReconnecting = false;
      const msg = err?.message || "更新失败";
      state.updateInfo = { ...(state.updateInfo || {}), state: "error", last_error: msg };
      setUpdateProgressUI(true, Number(state.updateInfo?.progress_pct ?? 0), `更新失败：${msg}`, { isError: true });
      applyUpdateModalButtons();
      toast(`更新失败: ${msg}`, "error");
    }
  }

  // Detail Modal
  function isAiTurnItem(obj, source = "") {
    const src = String(source || obj?.source_type || obj?.source || obj?.type || "").toLowerCase();
    return src === "ai_turn";
  }

  function buildMetaChips(obj) {
    const chips = [];
    const meta = obj?.meta && typeof obj.meta === "object" ? obj.meta : {};
    const addChip = (label, val) => {
      if (val !== undefined && val !== null && String(val).trim() !== "") {
        chips.push(`<span class="meta-chip"><strong>${escapeHtml(label)}:</strong> ${escapeHtml(val)}</span>`);
      }
    };
    const tool = obj.tool || meta.tool;
    const turnIdx = obj.turn_index ?? meta.turn_index;
    const model = obj.model || meta.model;
    const workspace = obj.workspace_path || obj.repo_path || meta.workspace_path;
    const sessionTitle = obj.session_title || meta.session_title;

    addChip("工具", tool);
    if (turnIdx !== undefined && turnIdx !== null && String(turnIdx).trim() !== "") {
      addChip("轮次", `#${turnIdx}`);
    }
    const ts = getItemTimestamp(obj);
    if (ts) addChip("时间", ts.replace("T", " ").slice(0, 19));
    if (obj.end_time) addChip("结束", String(obj.end_time).replace("T", " ").slice(0, 19));
    if (obj.duration_formatted) addChip("时长", obj.duration_formatted);
    else if (obj.duration_sec) addChip("时长", formatSeconds(obj.duration_sec));
    addChip("模型", model);
    addChip("项目", obj.project);
    addChip("进程", obj.process_name || obj.app_name);
    addChip("平台", obj.platform);
    addChip("分类", obj.category);
    addChip("对象/频道", obj.peer_or_channel);
    addChip("工作区", workspace);
    addChip("所属会话", sessionTitle);
    addChip("URL", obj.url);
    return chips.join("");
  }

  function getAiTurnFields(obj) {
    const meta = obj?.meta && typeof obj.meta === "object" ? obj.meta : {};
    const prompt = String(
      obj?.user_prompt ?? obj?.full_prompt ?? meta.user_prompt ?? ""
    );
    const reply = String(
      obj?.assistant_reply ?? obj?.full_reply ?? meta.assistant_reply ?? ""
    );
    return { prompt, reply };
  }

  function renderDetailBody(contentEl, obj, source) {
    if (isAiTurnItem(obj, source)) {
      const { prompt, reply } = getAiTurnFields(obj);
      if (prompt || reply) {
        contentEl.classList.add("is-structured");
        const sections = [];
        const plainParts = [];
        if (prompt) {
          sections.push(
            `<div class="turn-detail-section is-prompt"><div class="turn-detail-heading">【用户提问】</div><div class="turn-detail-text">${escapeHtml(prompt)}</div></div>`
          );
          plainParts.push(`【用户提问】\n${prompt}`);
        }
        if (reply) {
          sections.push(
            `<div class="turn-detail-section is-reply"><div class="turn-detail-heading">【助手答复】</div><div class="turn-detail-text">${escapeHtml(reply)}</div></div>`
          );
          plainParts.push(`【助手答复】\n${reply}`);
        }
        contentEl.innerHTML = sections.join("");
        state.activeDetailText = plainParts.join("\n\n");
        return true;
      }
    }
    contentEl.classList.remove("is-structured");
    const text = extractDetailText(obj);
    state.activeDetailText = text;
    if (text) {
      contentEl.textContent = text;
      return true;
    }
    return false;
  }

  function extractDetailText(obj) {
    if (!obj) return "";
    if (Array.isArray(obj.turns) && obj.turns.length) {
      return obj.turns
        .map((t) => {
          const ts = (t.timestamp || "").slice(0, 19).replace("T", " ");
          const userPart = `[用户 #${t.turn_index ?? ""} ${ts}]\n${t.user_prompt || ""}`;
          const replyPart = t.assistant_reply ? `\n\n[助手]\n${t.assistant_reply}` : "";
          return `${userPart}${replyPart}`;
        })
        .join("\n\n----------------------------------------\n\n");
    }
    const parts = [];
    const main =
      obj.full_detail ||
      obj.full_text ||
      obj.body ||
      obj.detail ||
      obj.summary_text ||
      obj.summary ||
      obj.content ||
      "";
    if (main) parts.push(String(main));
    if (Array.isArray(obj.key_outputs) && obj.key_outputs.length) {
      parts.push(`关键产出:\n${obj.key_outputs.map((x) => `- ${x}`).join("\n")}`);
    } else if (typeof obj.key_outputs === "string" && obj.key_outputs.trim()) {
      parts.push(`关键产出:\n${obj.key_outputs}`);
    }
    return parts.join("\n\n");
  }

  function closeDetailModal() {
    state.activeDetailCard = null;
    state.activeDetailText = "";
    const contentEl = $("#detail-modal-content");
    contentEl?.classList.remove("is-structured");
    $("#btn-detail-delete")?.classList.add("hidden");
    $("#detail-modal-overlay").classList.add("hidden");
  }

  async function openDetailModal(item, isCard = false) {
    const overlay = $("#detail-modal-overlay");
    const badgesEl = $("#detail-modal-badges");
    const titleEl = $("#detail-modal-title");
    const metaEl = $("#detail-modal-meta");
    const contentEl = $("#detail-modal-content");
    const delBtn = $("#btn-detail-delete");

    const source = isCard
      ? "card"
      : item.source_type || item.source || item.type || "record";
    const id = item.id ?? item.record_id ?? "";
    const isWorkCard = Boolean(
      (isCard || source === "card" || source === "work_card") &&
        id !== "" &&
        id !== null &&
        id !== undefined
    );
    state.activeDetailCard = isWorkCard ? { id, title: item.title || "" } : null;
    if (delBtn) delBtn.classList.toggle("hidden", !isWorkCard);

    badgesEl.innerHTML = `<span class="source-pill">${escapeHtml(source)}</span>`;
    if (item.category) {
      badgesEl.innerHTML += `<span class="source-pill">${escapeHtml(item.category)}</span>`;
    }
    titleEl.textContent = item.title || item.summary || item.peer_or_channel || "(无标题)";
    metaEl.innerHTML = buildMetaChips(item);

    const hasFallback = renderDetailBody(contentEl, item, source);
    if (!hasFallback) {
      contentEl.textContent = "加载完整内容中...";
    }
    overlay.classList.remove("hidden");

    if (source && id !== "" && id !== null && id !== undefined) {
      try {
        const detailData = await api(
          `/api/item-detail?source=${encodeURIComponent(source)}&id=${encodeURIComponent(id)}`
        );
        const rawDetail = detailData?.item || detailData || {};
        const merged = {
          ...item,
          ...rawDetail,
          meta: {
            ...(item?.meta && typeof item.meta === "object" ? item.meta : {}),
            ...(rawDetail?.meta && typeof rawDetail.meta === "object" ? rawDetail.meta : {}),
          },
        };
        titleEl.textContent = merged.title || titleEl.textContent;
        const chipsHtml = buildMetaChips(merged);
        if (chipsHtml) metaEl.innerHTML = chipsHtml;
        if (!renderDetailBody(contentEl, merged, source)) {
          if (!hasFallback) {
            contentEl.textContent = "(无正文内容)";
            state.activeDetailText = "";
          }
        }
      } catch {
        if (!hasFallback) {
          contentEl.textContent = "(暂无更多正文内容)";
          state.activeDetailText = "";
        }
      }
    } else if (!hasFallback) {
      contentEl.textContent = "(暂无更多正文内容)";
      state.activeDetailText = "";
    }
  }

  // Live duration ticking counter (today only)
  const MAX_TICK_DELTA_SEC = 5.0;
  const LIVE_SYNC_INTERVAL_MS = 30000;
  const liveDurationState = {
    state: "idle",
    totalActiveSec: 0,
    totalAfkSec: 0,
    isToday: false,
    lastTickMs: 0,
    tickTimer: null,
    syncTimer: null,
  };

  function formatDurationHms(seconds) {
    const total = Math.max(0, Math.floor(Number(seconds || 0)));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    return `${h}h ${m}m ${s}s`;
  }

  function renderLiveDurationBadge(liveState, isToday) {
    const badge = $("#m-active-badge");
    if (!badge) return;
    if (!isToday || liveState === "idle") {
      badge.className = "live-status-badge hidden";
      badge.textContent = "";
      return;
    }
    if (liveState === "active") {
      badge.className = "live-status-badge is-active";
      badge.textContent = "活跃中";
    } else if (liveState === "afk") {
      badge.className = "live-status-badge is-afk";
      badge.textContent = "AFK中";
    } else if (liveState === "paused") {
      badge.className = "live-status-badge is-paused";
      badge.textContent = "已暂停";
    } else {
      badge.className = "live-status-badge hidden";
      badge.textContent = "";
    }
  }

  function stopLiveDurationTimers() {
    if (liveDurationState.tickTimer) {
      clearInterval(liveDurationState.tickTimer);
      liveDurationState.tickTimer = null;
    }
    if (liveDurationState.syncTimer) {
      clearInterval(liveDurationState.syncTimer);
      liveDurationState.syncTimer = null;
    }
  }

  function renderLiveDurationValues() {
    const activeEl = $("#m-active");
    const afkEl = $("#m-afk");
    if (activeEl) activeEl.textContent = formatDurationHms(liveDurationState.totalActiveSec);
    if (afkEl) afkEl.textContent = formatDurationHms(liveDurationState.totalAfkSec);
  }

  async function syncLiveDurationFromServer() {
    const date = $("#dash-date")?.value || todayStr();
    if (date !== todayStr()) {
      stopLiveDurationTimers();
      return;
    }
    try {
      const summary = await api(`/api/summary?date=${encodeURIComponent(date)}`);
      if (summary && summary.live_duration) {
        applyLiveDurationSnapshot(summary.live_duration, summary);
      }
    } catch (_) {
      // Ignore transient network errors; next tick/sync will retry.
    }
  }

  function applyLiveDurationSnapshot(live, summaryFallback) {
    const selectedDate = $("#dash-date")?.value || todayStr();
    const isToday = Boolean(live && live.is_today) && selectedDate === todayStr();
    if (!isToday) {
      stopLiveDurationTimers();
      liveDurationState.isToday = false;
      liveDurationState.state = "idle";
      renderLiveDurationBadge("idle", false);
      $("#m-active").textContent = (summaryFallback && summaryFallback.total_active_formatted) || "0s";
      $("#m-afk").textContent = (summaryFallback && summaryFallback.total_afk_formatted) || "0s";
      return;
    }

    liveDurationState.isToday = true;
    liveDurationState.state = live.state || "idle";
    liveDurationState.totalActiveSec = Number(live.total_active_sec || 0);
    liveDurationState.totalAfkSec = Number(live.total_afk_sec || 0);
    liveDurationState.lastTickMs = Date.now();

    renderLiveDurationBadge(liveDurationState.state, true);
    renderLiveDurationValues();

    if (!liveDurationState.tickTimer) {
      liveDurationState.tickTimer = setInterval(() => {
        if (!liveDurationState.isToday) {
          stopLiveDurationTimers();
          return;
        }
        const nowMs = Date.now();
        const rawDeltaSec = Math.max(0, (nowMs - liveDurationState.lastTickMs) / 1000);
        liveDurationState.lastTickMs = nowMs;
        // Cap delta to avoid inflating counters across browser throttling or PC sleep jumps.
        const deltaSec = Math.min(rawDeltaSec, MAX_TICK_DELTA_SEC);
        if (liveDurationState.state === "active") {
          liveDurationState.totalActiveSec += deltaSec;
        } else if (liveDurationState.state === "afk") {
          liveDurationState.totalAfkSec += deltaSec;
        }
        renderLiveDurationValues();
      }, 1000);
    }

    if (!liveDurationState.syncTimer) {
      liveDurationState.syncTimer = setInterval(() => {
        if (document.visibilityState === "visible") {
          syncLiveDurationFromServer();
        }
      }, LIVE_SYNC_INTERVAL_MS);
    }
  }

  // Tab 1: Dashboard
  async function loadDashboard() {
    const date = $("#dash-date").value || todayStr();
    try {
      const data = await api(`/api/dashboard?date=${encodeURIComponent(date)}`);
      const s = data.summary || {};
      updatePrivacyUI(data.status);

      if (s.live_duration) {
        applyLiveDurationSnapshot(s.live_duration, s);
      } else {
        stopLiveDurationTimers();
        renderLiveDurationBadge("idle", false);
        $("#m-active").textContent = s.total_active_formatted || "0s";
        $("#m-afk").textContent = s.total_afk_formatted || "0s";
      }
      $("#m-ai").textContent = String((s.ai_sessions || []).length);
      const imCount = Object.values(s.im_activities || {}).reduce(
        (acc, arr) => acc + (Array.isArray(arr) ? arr.length : 0),
        0
      );
      $("#m-im").textContent = String(imCount);
      $("#m-git").textContent = String((s.git_commits || []).length);

      // Top apps
      const apps = s.top_apps || [];
      const appsEl = $("#dash-top-apps");
      if (!apps.length) {
        appsEl.innerHTML = `<div class="empty-state">暂无应用使用记录</div>`;
      } else {
        const maxSec = Math.max(...apps.map((a) => Number(a.duration_sec || 0)), 1);
        appsEl.innerHTML = apps
          .slice(0, 8)
          .map((a) => {
            const pct = Math.max(4, Math.round((Number(a.duration_sec || 0) / maxSec) * 100));
            const durText = a.duration_formatted || formatSeconds(a.duration_sec);
            return `
              <div class="bar-row">
                <div class="bar-meta">
                  <span>${escapeHtml(a.app_name || a.process_name)}</span>
                  <span class="muted">${escapeHtml(durText)}</span>
                </div>
                <div class="bar-track"><div class="bar-fill" style="width:${pct}%"></div></div>
              </div>`;
          })
          .join("");
      }

      // Work cards
      const cards = sortNewestFirst(data.work_cards || []);
      state.workCards = cards;
      const cardsEl = $("#dash-work-cards");
      if (!cards.length) {
        cardsEl.innerHTML = `<div class="empty-state">暂无工作卡片，可点击右上角「生成今日工作卡片」</div>`;
      } else {
        cardsEl.innerHTML = cards
          .map((c, idx) => {
            const manual = isManualCard(c);
            const timeLabel = formatCardTimeLabel(c).text;
            return `
            <div class="timeline-item clickable ${manual ? "is-manual" : ""}" data-card-idx="${idx}">
              <div class="timeline-head">
                <span class="source-pill">${escapeHtml(c.category || "other")}</span>
                <span>${escapeHtml(timeLabel)}</span>
                ${manual ? `<span class="v-manual-pill">✍️ 手动记录</span>` : ""}
                ${c.project ? `<span>· ${escapeHtml(c.project)}</span>` : ""}
                <span class="detail-hint">查看详情 →</span>
              </div>
              <div class="timeline-title">${escapeHtml(c.title)}</div>
              <div class="timeline-detail">${escapeHtml(c.summary)}</div>
            </div>`;
          })
          .join("");
      }

      // Collector health
      const cols = data.status?.collectors || {};
      const healthEl = $("#dash-collector-health");
      healthEl.innerHTML = Object.values(cols)
        .map((c) => {
          let cls = "badge-off";
          let label = "已禁用";
          if (c.last_error) {
            cls = "badge-err";
            label = "异常";
          } else if (c.running) {
            cls = "badge-on";
            label = "运行中";
          } else if (c.enabled) {
            cls = "badge-off";
            label = "待命";
          }
          let subtext = "";
          if (c.name === "screen_content") {
            const parts = [];
            if (c.captures_count !== undefined && c.captures_count !== null) {
              parts.push(`已捕获 ${c.captures_count} 次`);
            }
            if (c.last_capture_method) parts.push(`方式: ${c.last_capture_method}`);
            if (c.last_trigger_reason) parts.push(`触发: ${c.last_trigger_reason}`);
            if (c.last_skip_reason) parts.push(`跳过: ${c.last_skip_reason}`);
            if (parts.length) {
              subtext = `<div class="health-subtext">${escapeHtml(parts.join(" · "))}</div>`;
            }
          }
          return `
            <div class="health-badge" title="${escapeHtml(c.last_error || "")}">
              <div class="health-badge-main">
                <span>${escapeHtml(c.name)}</span>
                <span class="badge-tag ${cls}">${label}</span>
              </div>
              ${subtext}
            </div>`;
        })
        .join("");
    } catch (err) {
      toast(`加载总览失败: ${err.message}`, "error");
    }
  }

  // Tab 2: Vertical Work Cards Timeline
  function normalizeKeyOutputs(raw) {
    if (Array.isArray(raw)) {
      return raw.map((x) => String(x || "").trim()).filter(Boolean);
    }
    if (typeof raw === "string" && raw.trim()) {
      const trimmed = raw.trim();
      if (trimmed.startsWith("[")) {
        try {
          const parsed = JSON.parse(trimmed);
          if (Array.isArray(parsed)) {
            return parsed.map((x) => String(x || "").trim()).filter(Boolean);
          }
        } catch {
          // fallback to splitting lines
        }
      }
      return trimmed
        .split(/\r?\n/)
        .map((x) => x.replace(/^[-*•]\s*/, "").trim())
        .filter(Boolean);
    }
    return [];
  }

  function isManualCard(card) {
    return Boolean(card?.is_manual || card?.generated_by === "manual");
  }

  function currentHM() {
    const d = new Date();
    const hh = String(d.getHours()).padStart(2, "0");
    const mm = String(d.getMinutes()).padStart(2, "0");
    return `${hh}:${mm}`;
  }

  function extractHM(val) {
    if (!val) return "";
    const match = String(val).match(/(\d{2}:\d{2})/);
    return match ? match[1] : "";
  }

  function formatCardTimeLabel(card) {
    const timePoint = String(card?.time_point || "").trim();
    const text =
      timePoint ||
      extractHM(card?.end_time || card?.ended_at) ||
      extractHM(card?.start_time || card?.started_at) ||
      extractHM(card?.created_at) ||
      "--:--";
    return { text, isCrossDay: false };
  }

  function openManualCardModal() {
    const modal = $("#manual-card-modal");
    if (!modal) return;
    $("#mc-date").value = $("#wc-date")?.value || todayStr();
    $("#mc-time").value = currentHM();
    $("#mc-title").value = "";
    $("#mc-project").value = "";
    $("#mc-category").value = "coding";
    $("#mc-summary").value = "";
    $("#mc-outputs").value = "";
    modal.classList.remove("hidden");
    setTimeout(() => $("#mc-title")?.focus(), 40);
  }

  function closeManualCardModal() {
    $("#manual-card-modal")?.classList.add("hidden");
  }

  async function submitManualCard(e) {
    e.preventDefault();
    const submitBtn = $("#btn-mc-submit");
    const date = ($("#mc-date").value || "").trim() || todayStr();
    const time = ($("#mc-time").value || "").trim() || currentHM();
    const title = ($("#mc-title").value || "").trim();
    const project = ($("#mc-project").value || "").trim();
    const category = ($("#mc-category").value || "other").trim();
    const summary = ($("#mc-summary").value || "").trim();
    const keyOutputs = normalizeKeyOutputs($("#mc-outputs").value || "");

    if (!title) {
      toast("请填写工作标题", "error");
      $("#mc-title")?.focus();
      return;
    }

    const origText = submitBtn ? submitBtn.textContent : "";
    if (submitBtn) {
      submitBtn.disabled = true;
      submitBtn.textContent = "保存中...";
    }
    try {
      await api("/api/work-cards", {
        method: "POST",
        body: JSON.stringify({
          date,
          time,
          title,
          project,
          category,
          summary,
          key_outputs: keyOutputs,
        }),
      });
      toast("已添加手动工作卡片", "success");
      closeManualCardModal();
      if ($("#wc-date") && $("#wc-date").value !== date) {
        $("#wc-date").value = date;
      }
      await Promise.all([loadWorkCardsTimeline(), loadDashboard()]);
    } catch (err) {
      toast(`保存工作卡片失败: ${err.message}`, "error");
    } finally {
      if (submitBtn) {
        submitBtn.disabled = false;
        submitBtn.textContent = origText;
      }
    }
  }

  function renderWorkCardsTimeline() {
    const container = $("#wc-timeline-body");
    const date = $("#wc-date").value || todayStr();
    const filterQ = ($("#wc-filter-query").value || "").trim().toLowerCase();
    const allCards = state.timelineWorkCards || [];
    const filtered = filterQ
      ? allCards.filter((c) => {
          const outputs = normalizeKeyOutputs(c.key_outputs).join(" ");
          const hay = [c.title, c.summary, c.project, c.category, outputs]
            .filter(Boolean)
            .join(" ")
            .toLowerCase();
          return hay.includes(filterQ);
        })
      : allCards;

    state.filteredWorkCards = filtered;
    $("#wc-panel-title").textContent = `${date} 工作时间轴`;
    $("#wc-count").textContent = filterQ
      ? `${filtered.length} / ${allCards.length} 张卡片`
      : `${filtered.length} 张卡片`;

    if (!allCards.length) {
      const actionBtn = state.llmConfigured
        ? `<button class="btn btn-primary btn-sm" id="btn-wc-empty-action" data-action="generate">✨ 立即生成今日工作卡片</button>`
        : `<button class="btn btn-primary btn-sm" id="btn-wc-empty-action" data-action="config">前往配置 LLM</button>`;
      const desc = state.llmConfigured
        ? "当前日期尚未生成 AI 工作卡片，可手动记录一条工作，或点击下方按钮自动汇总当日活动。"
        : "尚未配置大模型（LLM），你仍可直接手动记录工作到时间轴；配置完成后也可自动汇总生成卡片。";
      container.innerHTML = `
        <div class="v-card-empty">
          <div class="v-card-empty-icon">🕒</div>
          <h3 class="v-card-empty-title">暂无工作卡片</h3>
          <p class="v-card-empty-desc">${desc}</p>
          <div class="btn-row">
            <button class="btn btn-teal btn-sm" id="btn-wc-empty-manual">＋ 手动记录工作</button>
            ${actionBtn}
          </div>
        </div>`;
      return;
    }

    if (!filtered.length) {
      container.innerHTML = `<div class="empty-state">未找到匹配「${escapeHtml(filterQ)}」的工作卡片</div>`;
      return;
    }

    const nodesHtml = filtered
      .map((card, idx) => {
        const manual = isManualCard(card);
        const timeInfo = formatCardTimeLabel(card);
        const outputs = normalizeKeyOutputs(card.key_outputs);
        const previewOutputs = outputs.slice(0, 3);
        const moreCount = Math.max(0, outputs.length - previewOutputs.length);
        const outputsHtml = previewOutputs.length
          ? `<div class="v-card-outputs">
              ${previewOutputs.map((o) => `<span class="v-output-pill">• ${escapeHtml(o)}</span>`).join("")}
              ${moreCount > 0 ? `<span class="v-output-more">+${moreCount} 项</span>` : ""}
            </div>`
          : "";
        return `
          <div class="v-timeline-node ${idx === 0 ? "is-latest" : ""} ${manual ? "is-manual" : ""}">
            <span class="v-timeline-marker" aria-hidden="true"></span>
            <div class="v-timeline-meta">
              <span class="v-time-badge">${escapeHtml(timeInfo.text)}</span>
              ${manual ? `<span class="v-manual-pill">✍️ 手动记录</span>` : ""}
              ${card.project ? `<span class="v-project-pill">${escapeHtml(card.project)}</span>` : ""}
              <span class="v-category-pill">${escapeHtml(card.category || "other")}</span>
            </div>
            <div class="v-timeline-card" data-wc-idx="${idx}">
              <div class="v-card-head">
                <h3 class="v-card-title">${escapeHtml(card.title || "(无标题)")}</h3>
                <div class="v-card-head-actions">
                  ${
                    card.id !== undefined && card.id !== null && card.id !== ""
                      ? `<button type="button" class="btn-card-delete" data-delete-card-id="${escapeHtml(card.id)}" title="删除这张工作卡片" aria-label="删除工作卡片">🗑️ 删除</button>`
                      : ""
                  }
                  <span class="detail-hint">查看详情 →</span>
                </div>
              </div>
              <p class="v-card-summary">${escapeHtml(card.summary || "")}</p>
              ${outputsHtml}
            </div>
          </div>`;
      })
      .join("");

    container.innerHTML = `<div class="v-timeline">${nodesHtml}</div>`;
  }

  async function loadWorkCardsTimeline() {
    const date = $("#wc-date").value || todayStr();
    try {
      const [cardsRes, statusRes] = await Promise.all([
        api(`/api/work-cards?date=${encodeURIComponent(date)}`),
        api("/api/status").catch(() => null),
      ]);
      if (statusRes) {
        updatePrivacyUI(statusRes);
        state.llmConfigured = Boolean(statusRes.llm_configured);
      }
      if (typeof cardsRes.llm_configured === "boolean") {
        state.llmConfigured = cardsRes.llm_configured;
      }
      const list = Array.isArray(cardsRes)
        ? cardsRes
        : cardsRes.cards || cardsRes.work_cards || [];
      state.timelineWorkCards = [...list];
      renderWorkCardsTimeline();
    } catch (err) {
      toast(`加载工作时间轴失败: ${err.message}`, "error");
    }
  }

  async function deleteWorkCard(cardId) {
    if (cardId === undefined || cardId === null || String(cardId).trim() === "") return;
    if (!confirm("确定删除这张工作卡片？")) return;
    try {
      await api(`/api/work-cards/${encodeURIComponent(cardId)}`, {
        method: "DELETE",
      });
      toast("已删除工作卡片", "success");
      if (!$("#detail-modal-overlay").classList.contains("hidden")) {
        closeDetailModal();
      }
      await Promise.all([loadWorkCardsTimeline(), loadDashboard()]);
    } catch (err) {
      toast(`删除工作卡片失败: ${err.message}`, "error");
    }
  }

  function hasExistingCardsForDate(date) {
    if (state.tab === "timeline" && ($("#wc-date").value || todayStr()) === date) {
      return (state.timelineWorkCards || []).length > 0;
    }
    if (state.tab === "dashboard" && ($("#dash-date").value || todayStr()) === date) {
      return (state.workCards || []).length > 0;
    }
    return false;
  }

  async function generateCardsForDate(date, triggerBtn, forceRegenerate = true) {
    if (forceRegenerate && hasExistingCardsForDate(date)) {
      if (!confirm("将重新生成当日所有 AI 工作卡片（手工记录的卡片会保留），确认继续？")) {
        return;
      }
    }
    const origText = triggerBtn ? triggerBtn.textContent : "";
    if (triggerBtn) {
      triggerBtn.disabled = true;
      triggerBtn.textContent = "⏳ 生成中...";
    }
    try {
      const res = await api("/api/llm/generate-cards", {
        method: "POST",
        body: JSON.stringify({ date, force_regenerate: forceRegenerate }),
      });
      if (res.ok) {
        toast(`已生成 ${res.cards_created} 张工作卡片`, "success");
        if (state.tab === "dashboard") loadDashboard();
        else if (state.tab === "timeline") loadWorkCardsTimeline();
      } else {
        toast(res.message || res.error || "LLM 未启用或生成失败", "error");
      }
    } catch (err) {
      toast(`生成工作卡片失败: ${err.message}`, "error");
    } finally {
      if (triggerBtn) {
        triggerBtn.disabled = false;
        triggerBtn.textContent = origText;
      }
    }
  }

  async function runIncrementalExtract(triggerBtn) {
    const origText = triggerBtn ? triggerBtn.textContent : "";
    if (triggerBtn) {
      triggerBtn.disabled = true;
      triggerBtn.textContent = "⏳ 归纳中...";
    }
    try {
      const res = await api("/api/llm/extract-now", { method: "POST", body: "{}" });
      if (res.ok === false) {
        toast(res.message || res.error || "归纳失败", "error");
      } else {
        const created = Number(res.cards_created ?? res.created ?? 0);
        const updated = Number(res.cards_updated ?? 0);
        if (created > 0 || updated > 0) {
          toast(`增量归纳完成：新增 ${created} 张，合并更新 ${updated} 张`, "success");
        } else {
          toast(res.message || "暂无新增活动需要归纳", "info");
        }
        if (state.tab === "timeline") await loadWorkCardsTimeline();
        else if (state.tab === "dashboard") await loadDashboard();
        else api("/api/status").then(updatePrivacyUI).catch(() => null);
      }
    } catch (err) {
      toast(`增量归纳失败: ${err.message}`, "error");
    } finally {
      if (triggerBtn) {
        triggerBtn.disabled = false;
        triggerBtn.textContent = origText;
      }
    }
  }

  // Tab 3: Raw Records & Search
  function getSelectedSources() {
    return $$("#search-sources input:checked").map((el) => el.value);
  }

  async function loadTimeline() {
    const date = $("#tl-date").value || todayStr();
    const sources = getSelectedSources();
    const params = new URLSearchParams({
      date,
      granularity: state.tlGranularity,
    });
    if (sources.length) params.set("sources", sources.join(","));

    try {
      const data = await api(`/api/timeline?${params.toString()}`);
      const sourceLabel = sources.length ? `（已筛选: ${sources.join(", ")}）` : "";
      $("#tl-panel-title").textContent = `${date} 工作时间线${sourceLabel}`;
      const sorted = sortNewestFirst(data.items || []);
      $("#tl-count").textContent = `${data.count ?? sorted.length} 条`;
      renderTimelineItems(sorted);
    } catch (err) {
      toast(`加载时间线失败: ${err.message}`, "error");
    }
  }

  async function runSearch() {
    const q = $("#search-query").value.trim();
    if (!q) return loadTimeline();
    const sources = getSelectedSources();
    const params = new URLSearchParams({ q, limit: "60" });
    if (sources.length) params.set("sources", sources.join(","));
    try {
      const data = await api(`/api/search?${params.toString()}`);
      $("#tl-panel-title").textContent = `检索结果: "${q}"`;
      const items = sortNewestFirst(data.results || []);
      state.timelineItems = items;
      $("#tl-count").textContent = `${data.count ?? items.length} 条`;
      const list = $("#tl-list");
      if (!items.length) {
        list.innerHTML = `<div class="empty-state">未找到匹配「${escapeHtml(q)}」的记录</div>`;
        return;
      }
      list.innerHTML = items
        .map(
          (r, idx) => `
          <div class="timeline-item clickable" data-tl-idx="${idx}">
            <div class="timeline-head">
              <span class="source-pill">${escapeHtml(r.source_type || r.source || "record")}</span>
              <span>${escapeHtml((r.timestamp || "").slice(0, 19).replace("T", " "))}</span>
              <span class="detail-hint">查看详情 →</span>
            </div>
            <div class="timeline-title">${escapeHtml(r.title || "(无标题)")}</div>
            <div class="timeline-detail">${escapeHtml(r.body || r.snippet || r.content || "")}</div>
          </div>`
        )
        .join("");
    } catch (err) {
      toast(`检索失败: ${err.message}`, "error");
    }
  }

  function renderTimelineItems(items) {
    const list = $("#tl-list");
    state.timelineItems = items;
    if (!items.length) {
      list.innerHTML = `<div class="empty-state">该日期暂无时间线记录</div>`;
      return;
    }
    list.innerHTML = items
      .map((it, idx) => {
        const src = it.source_type || it.type || it.source || "event";
        const sessionTitle = String(it.meta?.session_title || "").trim();
        const itemTitle = String(it.title || it.summary || "").trim();
        const showSessionTag =
          isAiTurnItem(it, src) && sessionTitle && sessionTitle !== itemTitle;
        return `
        <div class="timeline-item clickable" data-tl-idx="${idx}">
          <div class="timeline-head">
            <span class="source-pill">${escapeHtml(src)}</span>
            <span>${escapeHtml((it.timestamp || it.started_at || "").slice(0, 19).replace("T", " "))}</span>
            ${it.duration_formatted ? `<span>· ${escapeHtml(it.duration_formatted)}</span>` : ""}
            ${showSessionTag ? `<span class="session-tag" title="${escapeHtml(sessionTitle)}">会话: ${escapeHtml(sessionTitle)}</span>` : ""}
            <span class="detail-hint">查看详情 →</span>
          </div>
          <div class="timeline-title">${escapeHtml(it.title || it.summary || "")}</div>
          ${it.detail || it.body ? `<div class="timeline-detail">${escapeHtml(it.detail || it.body)}</div>` : ""}
        </div>`;
      })
      .join("");
  }

  // Tab 3: AI Sessions
  async function loadAISessions() {
    const params = new URLSearchParams({ limit: "30" });
    const tool = $("#ai-tool-filter").value;
    const s = $("#ai-start-date").value;
    const e = $("#ai-end-date").value;
    const q = $("#ai-query").value.trim();
    if (tool) params.set("tool", tool);
    if (s) params.set("start_date", s);
    if (e) params.set("end_date", e);
    if (q) params.set("q", q);
    try {
      const data = await api(`/api/ai-sessions?${params.toString()}`);
      const list = $("#ai-sessions-list");
      const sessions = data.sessions || [];
      if (!sessions.length) {
        list.innerHTML = `<div class="empty-state">暂无匹配的 AI 对话记录</div>`;
        return;
      }
      list.innerHTML = sessions
        .map((sess) => {
          const turnsHtml = (sess.turns || [])
            .map(
              (t) => `
              <div class="turn-box">
                <div class="turn-role">用户提问 #${escapeHtml(t.turn_index ?? "")} · ${escapeHtml((t.timestamp || "").slice(0, 19).replace("T", " "))}</div>
                <div class="turn-text">${escapeHtml(t.user_prompt || "")}</div>
                ${
                  t.assistant_reply
                    ? `<div class="turn-role" style="margin-top:8px;">助手答复</div><div class="turn-text">${escapeHtml(t.assistant_reply)}</div>`
                    : ""
                }
              </div>`
            )
            .join("");
          return `
            <div class="card session-card">
              <div class="card-body">
                <details>
                  <summary>
                    <div>
                      <span class="source-pill">${escapeHtml(sess.tool)}</span>
                      <strong>${escapeHtml(sess.title || sess.id)}</strong>
                      <div class="muted small-text">${escapeHtml(sess.workspace_path || "无工作区路径")}</div>
                    </div>
                    <span class="muted">${escapeHtml((sess.updated_at || sess.started_at || "").slice(0, 16).replace("T", " "))} · ${(sess.turns || []).length} 轮</span>
                  </summary>
                  ${turnsHtml || '<div class="empty-state">无对话轮次</div>'}
                </details>
              </div>
            </div>`;
        })
        .join("");
    } catch (err) {
      toast(`加载 AI 对话失败: ${err.message}`, "error");
    }
  }

  // Tab 4: IM & Mail
  async function loadIMRecords() {
    const params = new URLSearchParams({ limit: "50" });
    const platform = $("#im-platform-filter").value;
    const category = $("#im-category-filter").value;
    const s = $("#im-start-date").value;
    const e = $("#im-end-date").value;
    const q = $("#im-query").value.trim();
    if (platform) params.set("platform", platform);
    if (category) params.set("category", category);
    if (s) params.set("start_date", s);
    if (e) params.set("end_date", e);
    if (q) params.set("q", q);
    try {
      const data = await api(`/api/im-records?${params.toString()}`);
      const list = $("#im-records-list");
      const rows = data.records || [];
      if (!rows.length) {
        list.innerHTML = `<div class="empty-state">暂无匹配的飞书或邮件记录</div>`;
        return;
      }
      list.innerHTML = rows
        .map((r) => {
          const dir = String(r.direction || "").toLowerCase();
          let dirBadge = "";
          if (dir === "sent" || dir === "mixed") {
            dirBadge = `<span class="badge-im-participated">💬 已参与</span>`;
          } else if (dir === "viewed") {
            dirBadge = `<span class="badge-im-viewed">👀 仅浏览</span>`;
          } else if (r.direction) {
            dirBadge = `<span>· ${escapeHtml(r.direction)}</span>`;
          }
          return `
          <div class="card">
            <div class="card-body">
              <div class="timeline-head">
                <span class="source-pill">${escapeHtml(r.platform)} / ${escapeHtml(r.category)}</span>
                <strong>${escapeHtml(r.peer_or_channel || "未知对象")}</strong>
                ${dirBadge}
                <span>· ${escapeHtml((r.timestamp || "").slice(0, 19).replace("T", " "))}</span>
              </div>
              <div class="timeline-detail">${escapeHtml(r.summary_text || r.summary || r.content || "")}</div>
            </div>
          </div>`;
        })
        .join("");
    } catch (err) {
      toast(`加载飞书/邮件记录失败: ${err.message}`, "error");
    }
  }

  // Tab 5: Report (LLM-Only)
  function getMonthStr(dateStr) {
    const s = String(dateStr || todayStr());
    return s.slice(0, 7);
  }

  function shiftMonthStr(monthStr, delta) {
    const [yStr, mStr] = String(monthStr || getMonthStr()).split("-");
    const y = Number(yStr) || new Date().getFullYear();
    const m = Number(mStr) || new Date().getMonth() + 1;
    const d = new Date(y, m - 1 + delta, 1);
    const yy = d.getFullYear();
    const mm = String(d.getMonth() + 1).padStart(2, "0");
    return `${yy}-${mm}`;
  }

  function formatMonthLabel(monthStr) {
    const [y, m] = String(monthStr || getMonthStr()).split("-");
    return `${y} 年 ${Number(m)} 月`;
  }

  function formatDateYMD(dateObj) {
    const yy = dateObj.getFullYear();
    const mm = String(dateObj.getMonth() + 1).padStart(2, "0");
    const dd = String(dateObj.getDate()).padStart(2, "0");
    return `${yy}-${mm}-${dd}`;
  }

  function getWeekRangeForDate(dateStr) {
    const [y, m, d] = String(dateStr || todayStr()).split("-").map(Number);
    const dt = new Date(y, (m || 1) - 1, d || 1);
    const day = dt.getDay(); // 0=Sun, 1=Mon
    const diffToMon = day === 0 ? -6 : 1 - day;
    const mon = new Date(dt);
    mon.setDate(dt.getDate() + diffToMon);
    const sun = new Date(mon);
    sun.setDate(mon.getDate() + 6);
    return { start_date: formatDateYMD(mon), end_date: formatDateYMD(sun) };
  }

  function isAutoReportSource(source) {
    const s = String(source || "").toLowerCase();
    return s === "auto" || s === "ai_auto" || s === "scheduled";
  }

  function formatReportTypeLabel(reportType) {
    return reportType === "weekly" ? "周报" : "日报";
  }

  function updateActiveReportBadge() {
    const badge = $("#rep-active-badge");
    if (!badge) return;
    const meta = state.activeSavedReportMeta;
    if (!state.activeSavedReportId || !meta) {
      badge.className = "rep-active-badge";
      badge.textContent = `未保存${formatReportTypeLabel(state.repType)}草稿`;
      return;
    }
    const rDate = meta.report_date || $("#rep-date").value || todayStr();
    const rTypeLabel = formatReportTypeLabel(meta.report_type);
    const auto = isAutoReportSource(meta.source);
    const srcText = auto ? "🤖 AI 自动生成" : "✍️ 手动生成";
    badge.className = `rep-active-badge ${auto ? "is-auto" : "is-manual"}`;
    badge.textContent = `${rDate} ${rTypeLabel} · ${srcText}`;
  }

  function renderReportCalendar() {
    const grid = $("#rep-calendar-grid");
    const titleEl = $("#rep-cal-title");
    if (!grid) return;

    const monthStr = state.repCalMonth || getMonthStr($("#rep-date").value || todayStr());
    if (titleEl) {
      titleEl.textContent = formatMonthLabel(monthStr);
    }

    const [yStr, mStr] = monthStr.split("-");
    const year = Number(yStr) || new Date().getFullYear();
    const month = (Number(mStr) || 1) - 1; // 0-indexed
    const firstDay = new Date(year, month, 1);
    const firstWeekday = (firstDay.getDay() + 6) % 7; // Mon=0 .. Sun=6
    const daysInMonth = new Date(year, month + 1, 0).getDate();
    const daysInPrevMonth = new Date(year, month, 0).getDate();

    const today = todayStr();
    const selected = state.repSelectedDate || $("#rep-date").value || today;
    const daysMap = state.repCalData || {};

    const weekdays = ["一", "二", "三", "四", "五", "六", "日"];
    const cells = weekdays.map((w) => `<div class="rep-cal-weekday">${w}</div>`);

    const totalCells = Math.ceil((firstWeekday + daysInMonth) / 7) * 7;
    for (let i = 0; i < totalCells; i++) {
      let cellDate;
      let isOtherMonth = false;
      if (i < firstWeekday) {
        const dayNum = daysInPrevMonth - firstWeekday + 1 + i;
        cellDate = new Date(year, month - 1, dayNum);
        isOtherMonth = true;
      } else if (i >= firstWeekday + daysInMonth) {
        const dayNum = i - (firstWeekday + daysInMonth) + 1;
        cellDate = new Date(year, month + 1, dayNum);
        isOtherMonth = true;
      } else {
        const dayNum = i - firstWeekday + 1;
        cellDate = new Date(year, month, dayNum);
      }

      const dateStr = formatDateYMD(cellDate);
      const dayItems = Array.isArray(daysMap[dateStr]) ? daysMap[dateStr] : [];
      const hasReport = dayItems.length > 0;
      const hasManual = dayItems.some((r) => !isAutoReportSource(r.source));
      const hasAuto = dayItems.some((r) => isAutoReportSource(r.source));
      const hasWeekly = dayItems.some((r) => r.report_type === "weekly");

      const classes = ["rep-cal-cell"];
      if (isOtherMonth) classes.push("is-other-month");
      if (dateStr === today) classes.push("is-today");
      if (dateStr === selected) classes.push("is-selected");
      if (hasReport) classes.push("has-report");

      let dotsHtml = "";
      if (hasReport) {
        const dots = [];
        if (hasManual) dots.push('<span class="dot-manual" title="手动生成"></span>');
        if (hasAuto) dots.push('<span class="dot-auto" title="AI 自动生成"></span>');
        if (hasWeekly) dots.push('<span class="dot-weekly" title="周报"></span>');
        dotsHtml = `<div class="rep-cal-dots">${dots.join("")}</div>`;
      }

      cells.push(
        `<button type="button" class="${classes.join(" ")}" data-cal-date="${dateStr}" title="${dateStr}${hasReport ? `（${dayItems.length} 份报告）` : ""}">
          <span class="rep-cal-day-num">${cellDate.getDate()}</span>
          ${dotsHtml}
        </button>`
      );
    }

    grid.innerHTML = cells.join("");
  }

  function renderReportDayList(dateStr) {
    const listEl = $("#rep-day-list");
    const titleEl = $("#rep-day-panel-title");
    const countEl = $("#rep-day-count");
    if (!listEl) return;

    const targetDate = dateStr || state.repSelectedDate || $("#rep-date").value || todayStr();
    const items = Array.isArray(state.repCalData?.[targetDate]) ? state.repCalData[targetDate] : [];

    if (titleEl) {
      titleEl.textContent = `${targetDate} 已保存报告`;
    }
    if (countEl) {
      countEl.textContent = `${items.length} 份`;
    }

    if (!items.length) {
      listEl.innerHTML = '<div class="empty-state">当日暂无已保存的日报 / 周报</div>';
      return;
    }

    listEl.innerHTML = items
      .map((r) => {
        const auto = isAutoReportSource(r.source);
        const typeLabel = formatReportTypeLabel(r.report_type);
        const srcBadge = auto
          ? '<span class="badge-rep-auto">🤖 AI 自动生成</span>'
          : '<span class="badge-rep-manual">✍️ 手动生成</span>';
        const weeklyBadge =
          r.report_type === "weekly"
            ? '<span class="badge-rep-weekly">周报</span>'
            : '<span class="badge-rep-type">日报</span>';
        const isActive = String(state.activeSavedReportId) === String(r.id);
        const updatedTime = String(r.updated_at || "").replace("T", " ").slice(11, 16);
        const preview = String(r.preview || "").trim().replace(/\s+/g, " ").slice(0, 88);
        return `
          <div class="rep-day-item${isActive ? " is-active" : ""}" data-report-id="${escapeHtml(r.id)}">
            <div class="rep-day-item-head">
              <div class="rep-day-item-badges">
                ${weeklyBadge}
                ${srcBadge}
              </div>
              <div class="rep-day-item-actions">
                ${updatedTime ? `<span class="rep-day-time">${escapeHtml(updatedTime)}</span>` : ""}
                <button type="button" class="btn-card-delete" data-delete-report-id="${escapeHtml(r.id)}" title="删除该报告">🗑️</button>
              </div>
            </div>
            <div class="rep-day-item-preview">${escapeHtml(preview || `点击查看 ${typeLabel} 内容`)}</div>
          </div>
        `;
      })
      .join("");
  }

  async function loadReportCalendar(monthStr) {
    const targetMonth = monthStr || state.repCalMonth || getMonthStr($("#rep-date").value || todayStr());
    try {
      const data = await api(`/api/reports/calendar?month=${encodeURIComponent(targetMonth)}`);
      state.repCalMonth = data?.month || targetMonth;
      state.repCalData = data?.days && typeof data.days === "object" ? data.days : {};
      if (!state.repSelectedDate) {
        state.repSelectedDate = $("#rep-date").value || todayStr();
      }
      renderReportCalendar();
      renderReportDayList(state.repSelectedDate);
    } catch (err) {
      toast(`加载报告日历失败: ${err.message}`, "error");
    }
  }

  async function openSavedReport(id) {
    if (!id) return;
    try {
      const data = await api(`/api/reports/${encodeURIComponent(id)}`);
      const rep = data?.report;
      if (!rep) {
        toast("未找到该报告记录", "error");
        return;
      }
      state.activeSavedReportId = rep.id;
      state.activeSavedReportMeta = rep;
      const md = String(rep.markdown ?? "");
      $("#rep-markdown").value = md;
      $("#rep-preview").innerHTML = renderMarkdown(md);
      if (rep.report_date) {
        $("#rep-date").value = rep.report_date;
        state.repSelectedDate = rep.report_date;
      }
      if (rep.report_type) {
        state.repType = rep.report_type;
      }
      if (rep.style && $("#rep-style")) {
        $("#rep-style").value = rep.style;
      }
      updateActiveReportBadge();
      renderReportCalendar();
      renderReportDayList(state.repSelectedDate);
      refreshWeeklyScopeHint(state.repSelectedDate);
    } catch (err) {
      toast(`读取报告失败: ${err.message}`, "error");
    }
  }

  async function selectReportCalendarDate(dateStr) {
    if (!dateStr) return;
    state.repSelectedDate = dateStr;
    $("#rep-date").value = dateStr;

    const targetMonth = getMonthStr(dateStr);
    if (targetMonth !== state.repCalMonth) {
      await loadReportCalendar(targetMonth);
    } else {
      renderReportCalendar();
      renderReportDayList(dateStr);
    }

    const items = Array.isArray(state.repCalData?.[dateStr]) ? state.repCalData[dateStr] : [];
    if (items.length > 0) {
      await openSavedReport(items[0].id);
    } else {
      state.activeSavedReportId = null;
      state.activeSavedReportMeta = null;
      updateActiveReportBadge();
      renderReportDayList(dateStr);
    }
    refreshWeeklyScopeHint(dateStr);
  }

  async function saveReportDraft() {
    const markdown = $("#rep-markdown").value;
    if (!String(markdown || "").trim()) {
      toast("报告内容为空，请先生成或输入内容", "error");
      return;
    }

    const btn = $("#btn-rep-save-draft");
    const origText = btn ? btn.textContent : "";
    if (btn) {
      btn.disabled = true;
      btn.textContent = "保存中...";
    }

    try {
      let savedReport = null;
      let savedId = null;
      if (state.activeSavedReportId) {
        const res = await api(`/api/reports/${encodeURIComponent(state.activeSavedReportId)}`, {
          method: "PUT",
          body: JSON.stringify({ markdown, source: "manual" }),
        });
        savedReport = res?.report || null;
        savedId = savedReport?.id ?? state.activeSavedReportId;
      } else {
        const date = $("#rep-date").value || todayStr();
        const style = $("#rep-style").value;
        const range =
          state.repType === "weekly"
            ? getWeekRangeForDate(date)
            : { start_date: date, end_date: date };
        const res = await api("/api/reports", {
          method: "POST",
          body: JSON.stringify({
            report_type: state.repType,
            date,
            start_date: range.start_date,
            end_date: range.end_date,
            markdown,
            style,
            source: "manual",
          }),
        });
        savedReport = res?.report || null;
        savedId = res?.id ?? savedReport?.id ?? null;
      }

      if (savedId) {
        state.activeSavedReportId = savedId;
        state.activeSavedReportMeta = savedReport || {
          ...(state.activeSavedReportMeta || {}),
          id: savedId,
          report_type: state.repType,
          report_date: $("#rep-date").value || todayStr(),
          source: "manual",
        };
      }
      updateActiveReportBadge();
      const targetMonth = getMonthStr(
        state.activeSavedReportMeta?.report_date || $("#rep-date").value || todayStr()
      );
      await loadReportCalendar(targetMonth);
      await refreshWeeklyScopeHint(state.repSelectedDate || $("#rep-date").value || todayStr());
      toast("报告修改已保存", "success");
    } catch (err) {
      toast(`保存报告失败: ${err.message}`, "error");
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = origText;
      }
    }
  }

  async function deleteSavedReport(id) {
    if (!id) return;
    if (!window.confirm("确定要删除这份已保存的报告吗？删除后无法恢复。")) {
      return;
    }
    try {
      await api(`/api/reports/${encodeURIComponent(id)}`, { method: "DELETE" });
      if (String(state.activeSavedReportId) === String(id)) {
        state.activeSavedReportId = null;
        state.activeSavedReportMeta = null;
        $("#rep-markdown").value = "";
        $("#rep-preview").innerHTML = renderMarkdown("");
        updateActiveReportBadge();
      }
      await loadReportCalendar(state.repCalMonth || getMonthStr($("#rep-date").value || todayStr()));
      await refreshWeeklyScopeHint(state.repSelectedDate || $("#rep-date").value || todayStr());
      toast("已删除报告", "success");
    } catch (err) {
      toast(`删除报告失败: ${err.message}`, "error");
    }
  }

  function storeActivePromptToState() {
    const el = $("#rep-custom-prompt");
    if (!el) return;
    if (state.repPromptTab === "weekly") {
      state.weeklyReportPrompt = el.value;
    } else {
      state.dailyReportPrompt = el.value;
    }
  }

  function renderPromptEditorForTab(tabType) {
    const resolved = tabType === "weekly" ? "weekly" : "daily";
    state.repPromptTab = resolved;
    $$("#rep-prompt-tabs .seg-btn").forEach((b) =>
      b.classList.toggle("active", b.dataset.promptType === resolved)
    );
    const ta = $("#rep-custom-prompt");
    if (ta) {
      ta.value = resolved === "weekly" ? state.weeklyReportPrompt : state.dailyReportPrompt;
      ta.placeholder =
        resolved === "weekly"
          ? "输入你的周报格式要求（可选，留空时自动沿用日报提示词或内置周报结构）..."
          : "输入你的日报格式要求，例如：按项目分组、突出关键产出与明日计划、使用简洁要点...";
    }
    const saveBtn = $("#btn-rep-save-prompt");
    if (saveBtn) {
      saveBtn.textContent = resolved === "weekly" ? "💾 保存周报提示词" : "💾 保存日报提示词";
    }
    const hint = $("#rep-prompt-hint");
    if (hint) {
      hint.textContent =
        resolved === "weekly"
          ? "周报提示词留空时默认沿用日报提示词或内置周报结构"
          : "保存后将作为默认日报提示词持久化到配置中心";
    }
  }

  async function refreshWeeklyScopeHint(dateStr) {
    const bar = $("#rep-scope-bar");
    if (!bar) return;
    const targetDate = dateStr || $("#rep-date").value || todayStr();
    const { start_date, end_date } = getWeekRangeForDate(targetDate);

    let refs = [];
    try {
      const data = await api(
        `/api/reports?report_type=daily&start_date=${encodeURIComponent(start_date)}&end_date=${encodeURIComponent(end_date)}&limit=50`
      );
      const list = Array.isArray(data?.reports) ? data.reports : [];
      const bestByDate = new Map();
      for (const r of list) {
        const d = String(r.report_date || "").slice(0, 10);
        if (!d) continue;
        const existing = bestByDate.get(d);
        if (!existing) {
          bestByDate.set(d, r);
          continue;
        }
        const curManual = !isAutoReportSource(r.source);
        const exManual = !isAutoReportSource(existing.source);
        if (curManual && !exManual) {
          bestByDate.set(d, r);
        }
      }
      refs = Array.from(bestByDate.entries())
        .sort((a, b) => a[0].localeCompare(b[0]))
        .map(([, r]) => r);
    } catch {
      refs = [];
    }

    state.weeklyDailyRefs = refs;
    const refHtml = refs.length
      ? `<span class="rep-scope-item">将结合本周工作轨迹 + <span class="rep-scope-highlight">${refs.length} 份当周日报</span> ${refs
          .map((r) => {
            const d = String(r.report_date || "").slice(0, 10);
            const auto = isAutoReportSource(r.source);
            const srcLabel = auto ? "AI 自动" : "手动";
            return `<span class="rep-scope-chip${auto ? " is-auto" : ""}" title="${escapeHtml(d)}（${srcLabel}）">${escapeHtml(d.slice(5))}</span>`;
          })
          .join("")}</span>`
      : `<span class="rep-scope-item">当周暂无已保存日报，将直接基于本周工作轨迹生成</span>`;

    bar.innerHTML =
      `<span class="rep-scope-item">📅 日报目标：<span class="rep-scope-highlight">${escapeHtml(targetDate)}</span></span>` +
      `<span class="rep-scope-item">📊 周报范围：<span class="rep-scope-highlight">${escapeHtml(start_date)} ~ ${escapeHtml(end_date)}</span></span>` +
      refHtml;
  }

  async function loadReport() {
    const date = $("#rep-date").value || todayStr();
    const style = $("#rep-style").value;
    try {
      const [repData, statusData] = await Promise.all([
        api(
          `/api/report?report_type=${encodeURIComponent(state.repType)}&date=${encodeURIComponent(date)}&style=${encodeURIComponent(style)}`
        ),
        api("/api/status").catch(() => null),
      ]);

      const llmConfigured = Boolean(
        repData.llm_configured ?? statusData?.llm_configured
      );
      state.llmConfigured = llmConfigured;
      const dailyPrompt =
        repData.report_prompt ??
        statusData?.report_prompt ??
        state.config?.llm?.report_prompt ??
        "";
      const weeklyPrompt =
        repData.weekly_report_prompt ??
        statusData?.weekly_report_prompt ??
        state.config?.llm?.weekly_report_prompt ??
        "";

      if (!llmConfigured) {
        $("#rep-no-llm-card").classList.remove("hidden");
        $("#rep-llm-workspace").classList.add("hidden");
        return;
      }

      $("#rep-no-llm-card").classList.add("hidden");
      $("#rep-llm-workspace").classList.remove("hidden");

      if (!state.reportPromptInitialized) {
        state.dailyReportPrompt = dailyPrompt;
        state.weeklyReportPrompt = weeklyPrompt;
        state.reportPromptInitialized = true;
        renderPromptEditorForTab(state.repPromptTab);
      }

      if (!$("#rep-markdown").value.trim()) {
        $("#rep-preview").innerHTML = renderMarkdown("");
      }

      state.repSelectedDate = date;
      updateActiveReportBadge();
      await Promise.all([
        loadReportCalendar(getMonthStr(date)),
        refreshWeeklyScopeHint(date),
      ]);
    } catch (err) {
      toast(`加载报表状态失败: ${err.message}`, "error");
    }
  }

  function renderReportPreviewWithCursor(mdText, showCursor) {
    const preview = $("#rep-preview");
    const html = renderMarkdown(mdText);
    if (!showCursor) {
      preview.innerHTML = html;
      return;
    }
    if (!String(mdText || "").trim()) {
      preview.innerHTML = `<p><span class="stream-cursor"></span></p>`;
      return;
    }
    preview.innerHTML = html;
    const lastEl = preview.lastElementChild;
    const cursor = document.createElement("span");
    cursor.className = "stream-cursor";
    if (lastEl && (lastEl.tagName === "UL" || lastEl.tagName === "OL") && lastEl.lastElementChild) {
      lastEl.lastElementChild.appendChild(cursor);
    } else if (lastEl && lastEl.tagName === "PRE" && lastEl.firstElementChild) {
      lastEl.firstElementChild.appendChild(cursor);
    } else if (lastEl) {
      lastEl.appendChild(cursor);
    } else {
      preview.appendChild(cursor);
    }
  }

  function setStreamingBanner(visible, stageText = "") {
    const banner = $("#rep-stream-banner");
    if (!banner) return;
    banner.classList.toggle("hidden", !visible);
    if (stageText && $("#rep-stream-stage")) {
      $("#rep-stream-stage").textContent = stageText;
    }
  }

  function stopReportStream() {
    if (state.reportAbortController) {
      state.reportAbortController.abort();
      state.reportAbortController = null;
    }
  }

  async function generateLLMReport(targetType) {
    if (state.reportStreaming) return;
    const reportType = targetType === "weekly" ? "weekly" : "daily";
    state.repType = reportType;
    storeActivePromptToState();

    const btnDaily = $("#btn-rep-generate-daily");
    const btnWeekly = $("#btn-rep-generate-weekly");
    const activeBtn = reportType === "weekly" ? btnWeekly : btnDaily;
    const origDailyText = btnDaily ? btnDaily.textContent : "";
    const origWeeklyText = btnWeekly ? btnWeekly.textContent : "";

    const mdEl = $("#rep-markdown");
    const date = $("#rep-date").value || todayStr();
    const style = $("#rep-style").value;
    const customPrompt =
      reportType === "weekly" ? state.weeklyReportPrompt : state.dailyReportPrompt;

    const controller = new AbortController();
    state.reportAbortController = controller;
    state.reportStreaming = true;

    if (btnDaily) btnDaily.disabled = true;
    if (btnWeekly) btnWeekly.disabled = true;
    if (activeBtn) {
      activeBtn.textContent = reportType === "weekly" ? "⏳ 正在生成周报..." : "⏳ 正在生成日报...";
    }
    mdEl.value = "";
    setStreamingBanner(
      true,
      reportType === "weekly"
        ? "正在汇总本周工作轨迹与当周已保存日报..."
        : "正在汇总当日工作轨迹..."
    );
    renderReportPreviewWithCursor("", true);

    let fullMarkdown = "";
    let charCount = 0;
    let streamError = null;
    let aborted = false;
    let savedReportInfo = null;

    const handleEvent = (payload) => {
      if (!payload || typeof payload !== "object") return;
      if (payload.type === "stage" || payload.type === "status") {
        if (payload.message || payload.stage) {
          setStreamingBanner(true, payload.message || payload.stage);
        }
      } else if (payload.type === "delta") {
        const chunk = String(payload.content ?? "");
        if (chunk) {
          fullMarkdown += chunk;
          charCount = fullMarkdown.length;
          mdEl.value = fullMarkdown;
          mdEl.scrollTop = mdEl.scrollHeight;
          setStreamingBanner(true, `大模型流式生成中 · 已输出 ${charCount} 字`);
          renderReportPreviewWithCursor(fullMarkdown, true);
        }
      } else if (payload.type === "error") {
        streamError = payload.message || payload.error || "生成失败";
      } else if (payload.type === "done") {
        const finalMd = payload.markdown || payload.markdown_draft || payload.report;
        if (typeof finalMd === "string" && finalMd.length >= fullMarkdown.length) {
          fullMarkdown = finalMd;
          mdEl.value = fullMarkdown;
        }
        if (payload.saved_report_id) {
          savedReportInfo = {
            id: payload.saved_report_id,
            source: payload.source || "manual",
            report_date: payload.report_date || date,
            report_type: payload.report_type || reportType,
            referenced_daily_count: payload.referenced_daily_count || 0,
            referenced_daily_dates: Array.isArray(payload.referenced_daily_dates)
              ? payload.referenced_daily_dates
              : [],
          };
        }
      }
    };

    try {
      const response = await fetch("/api/report/generate-llm-stream", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          report_type: reportType,
          date,
          style,
          custom_prompt: customPrompt,
          save_prompt: false,
        }),
        signal: controller.signal,
      });

      if (!response.ok) {
        const errTxt = await response.text();
        throw new Error(`${response.status} ${errTxt}`);
      }

      if (!response.body) {
        throw new Error("当前浏览器不支持流式响应");
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });

        const lines = buffer.split(/\r?\n/);
        buffer = lines.pop() ?? "";

        for (const rawLine of lines) {
          const line = rawLine.trim();
          if (!line || !line.startsWith("data:")) continue;
          const dataStr = line.slice(5).trim();
          if (!dataStr || dataStr === "[DONE]") continue;
          try {
            const payload = JSON.parse(dataStr);
            handleEvent(payload);
          } catch {
            // ignore malformed keepalive chunk
          }
        }
      }

      // flush remaining buffered line if any
      const rem = buffer.trim();
      if (rem.startsWith("data:")) {
        const dataStr = rem.slice(5).trim();
        if (dataStr && dataStr !== "[DONE]") {
          try {
            handleEvent(JSON.parse(dataStr));
          } catch {
            // ignore
          }
        }
      }

      if (streamError) {
        throw new Error(streamError);
      }

      if (savedReportInfo?.id) {
        state.activeSavedReportId = savedReportInfo.id;
        state.activeSavedReportMeta = savedReportInfo;
        state.repSelectedDate = savedReportInfo.report_date || date;
        updateActiveReportBadge();
        await Promise.all([
          loadReportCalendar(getMonthStr(state.repSelectedDate)),
          refreshWeeklyScopeHint(state.repSelectedDate),
        ]);
        if (reportType === "weekly" && savedReportInfo.referenced_daily_count > 0) {
          toast(
            `周报生成成功并已自动保存（已参考当周 ${savedReportInfo.referenced_daily_count} 份日报）`,
            "success"
          );
        } else {
          toast(`${formatReportTypeLabel(reportType)}生成成功并已自动保存`, "success");
        }
      } else {
        toast(`${formatReportTypeLabel(reportType)}生成成功`, "success");
      }
    } catch (err) {
      if (err && err.name === "AbortError") {
        aborted = true;
        toast(`已停止生成，保留已输出的 ${fullMarkdown.length} 字`, "info");
      } else {
        toast(`LLM 生成报告失败: ${err.message}`, "error");
      }
    } finally {
      state.reportStreaming = false;
      state.reportAbortController = null;
      setStreamingBanner(false);
      renderReportPreviewWithCursor(mdEl.value, false);
      if (btnDaily) {
        btnDaily.disabled = false;
        btnDaily.textContent = origDailyText;
      }
      if (btnWeekly) {
        btnWeekly.disabled = false;
        btnWeekly.textContent = origWeeklyText;
      }
      if (aborted && !mdEl.value.trim()) {
        $("#rep-preview").innerHTML = renderMarkdown("");
      }
    }
  }

  async function saveReportPrompt() {
    storeActivePromptToState();
    const isWeekly = state.repPromptTab === "weekly";
    const promptVal = isWeekly ? state.weeklyReportPrompt : state.dailyReportPrompt;
    try {
      if (!state.config) {
        state.config = await api("/api/config");
      }
      const cfg = structuredClone(state.config);
      cfg.llm = cfg.llm || {};
      if (isWeekly) {
        cfg.llm.weekly_report_prompt = promptVal;
      } else {
        cfg.llm.report_prompt = promptVal;
      }
      const res = await api("/api/config", { method: "PUT", body: JSON.stringify(cfg) });
      state.config = res.config;
      if (isWeekly && $("#cfg-llm-weekly-report-prompt")) {
        $("#cfg-llm-weekly-report-prompt").value = promptVal;
      } else if (!isWeekly && $("#cfg-llm-report-prompt")) {
        $("#cfg-llm-report-prompt").value = promptVal;
      }
      toast(isWeekly ? "默认周报提示词已保存" : "默认日报提示词已保存", "success");
    } catch (err) {
      toast(`保存提示词失败: ${err.message}`, "error");
    }
  }

  // Tab 6: Config & MCP
  function linesToArr(val) {
    return val
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean);
  }

  function populateConfigForm(cfg) {
    const c = cfg.collectors;
    $("#cfg-col-window").checked = Boolean(c.window.enabled);
    $("#cfg-col-uia").checked = Boolean(c.uia_semantic.enabled);
    $("#cfg-col-ocr").checked = Boolean(c.ram_ocr.enabled);
    $("#cfg-col-kbd").checked = Boolean(c.keyboard_buffer.enabled);
    $("#cfg-col-clip").checked = Boolean(c.clipboard.enabled);
    $("#cfg-col-feishu-local").checked = Boolean(c.feishu_local.enabled);
    $("#cfg-col-feishu-api").checked = Boolean(c.feishu_openapi.enabled);
    $("#cfg-col-imap").checked = Boolean(c.imap_mail.enabled);
    $("#cfg-col-git").checked = Boolean(c.git_commits.enabled);
    $("#cfg-col-files").checked = Boolean(c.workspace_files.enabled);
    $("#cfg-col-ai").checked = Boolean(c.ai_agents.enabled);

    $("#cfg-ai-agy").checked = Boolean(c.ai_agents.agy);
    $("#cfg-ai-dsh").checked = Boolean(c.ai_agents.dsh);
    $("#cfg-ai-codex").checked = Boolean(c.ai_agents.codex);
    $("#cfg-ai-claude").checked = Boolean(c.ai_agents.claude);
    if ($("#cfg-ai-pi")) {
      $("#cfg-ai-pi").checked = c.ai_agents.pi !== false;
    }

    $("#cfg-win-poll").value = c.window.poll_interval_sec;
    $("#cfg-win-afk").value = c.window.afk_threshold_sec;
    $("#cfg-ocr-poll").value = c.ram_ocr.poll_interval_sec;
    $("#cfg-kbd-idle").value = c.keyboard_buffer.idle_flush_sec;
    if ($("#cfg-kbd-raw")) {
      $("#cfg-kbd-raw").checked = Boolean(c.keyboard_buffer.capture_raw_keys);
    }
    $("#cfg-ai-poll").value = c.ai_agents.poll_interval_sec;
    $("#cfg-git-poll").value = c.git_commits.poll_interval_min;
    $("#cfg-auto-start").checked = Boolean(cfg.server.auto_start);

    $("#cfg-priv-pwd-guard").checked = Boolean(cfg.privacy.enable_password_guard);
    $("#cfg-priv-retention").value = cfg.privacy.raw_retention_days;
    $("#cfg-priv-procs").value = (cfg.privacy.blacklisted_processes || []).join("\n");
    $("#cfg-priv-titles").value = (cfg.privacy.blacklisted_title_keywords || []).join("\n");
    $("#cfg-priv-domains").value = (cfg.privacy.blacklisted_domains || []).join("\n");
    $("#cfg-priv-redaction").value = JSON.stringify(cfg.privacy.redaction_rules || [], null, 2);

    $("#cfg-watched-dirs").value = (cfg.watched_dirs || []).join("\n");
    if ($("#cfg-git-author")) {
      $("#cfg-git-author").value = c.git_commits?.author_filter ?? "";
    }
    if ($("#cfg-git-autodiscover")) {
      $("#cfg-git-autodiscover").checked = c.git_commits?.auto_discover_common_dirs !== false;
    }
    $("#cfg-ai-custom-paths").value = (c.ai_agents.custom_paths || []).join("\n");
    if ($("#cfg-ai-auto-discover")) {
      $("#cfg-ai-auto-discover").checked = c.ai_agents.auto_discover !== false;
    }
    state.autoDiscoverExclude = Array.isArray(c.ai_agents.auto_discover_exclude)
      ? [...c.ai_agents.auto_discover_exclude]
      : [];
    state.customAiSources = Array.isArray(c.ai_agents.custom_sources)
      ? c.ai_agents.custom_sources.map((s) => ({ ...s, field_map: { ...(s.field_map || {}) } }))
      : [];
    renderCustomAiSources();

    $("#cfg-fs-appid").value = cfg.feishu_openapi.app_id || "";
    $("#cfg-fs-secret").value = cfg.feishu_openapi.app_secret || "";
    $("#cfg-fs-token").value = cfg.feishu_openapi.user_access_token || "";
    $("#cfg-fs-chats").checked = Boolean(cfg.feishu_openapi.sync_chats);
    $("#cfg-fs-mail").checked = Boolean(cfg.feishu_openapi.sync_mail);

    $("#cfg-imap-host").value = cfg.imap.host || "";
    $("#cfg-imap-port").value = cfg.imap.port;
    $("#cfg-imap-box").value = cfg.imap.mailbox || "INBOX";
    $("#cfg-imap-user").value = cfg.imap.username || "";
    $("#cfg-imap-pass").value = cfg.imap.password || "";
    $("#cfg-imap-ssl").checked = Boolean(cfg.imap.use_ssl);

    const llm = cfg.llm || {};
    $("#cfg-llm-enabled").checked = Boolean(llm.enabled);
    $("#cfg-llm-url").value = llm.base_url || "";
    $("#cfg-llm-model").value = llm.model || "";
    $("#cfg-llm-key").value = llm.api_key || "";
    $("#cfg-llm-interval").value = llm.schedule_interval_min;
    $("#cfg-llm-prompt").value = llm.custom_prompt || "";
    $("#cfg-llm-assist").checked = Boolean(llm.assist_extraction);
    $("#cfg-llm-multimodal").checked = Boolean(llm.use_multimodal);
    $("#cfg-llm-extract-interval").value = llm.extraction_interval_min ?? 15;
    if ($("#cfg-llm-min-events")) {
      $("#cfg-llm-min-events").value = llm.min_events_to_trigger ?? 20;
    }
    if ($("#cfg-llm-min-interval")) {
      $("#cfg-llm-min-interval").value = Math.max(10, Number(llm.min_trigger_interval_min ?? 10));
    }
    if ($("#cfg-llm-im-policy")) {
      $("#cfg-llm-im-policy").value = llm.im_card_policy || "participated_only";
    }
    const profile = cfg.user_profile || {};
    if ($("#cfg-user-display-name")) {
      $("#cfg-user-display-name").value = profile.display_name || "";
    }
    if ($("#cfg-user-aliases")) {
      $("#cfg-user-aliases").value = Array.isArray(profile.aliases)
        ? profile.aliases.filter(Boolean).join(", ")
        : "";
    }
    $("#cfg-llm-report-prompt").value = llm.report_prompt || "";
    if ($("#cfg-llm-weekly-report-prompt")) {
      $("#cfg-llm-weekly-report-prompt").value = llm.weekly_report_prompt || "";
    }
    if ($("#cfg-llm-auto-daily")) {
      $("#cfg-llm-auto-daily").checked = llm.auto_daily_report_enabled !== false;
    }
    if ($("#cfg-llm-auto-daily-time")) {
      $("#cfg-llm-auto-daily-time").value = llm.auto_daily_report_time || "20:00";
    }

    const upd = cfg.update || {};
    if ($("#cfg-update-enabled")) {
      $("#cfg-update-enabled").checked = upd.enabled !== false;
    }
    if ($("#cfg-update-interval")) {
      $("#cfg-update-interval").value = upd.check_interval_hours ?? 6;
    }
    if ($("#cfg-update-proxy")) {
      $("#cfg-update-proxy").value = upd.download_proxy_prefix || "";
    }
  }

  function collectConfigFromForm() {
    let redactionRules = [];
    const raw = $("#cfg-priv-redaction").value.trim();
    redactionRules = raw ? JSON.parse(raw) : [];

    const cfg = structuredClone(state.config);
    const c = cfg.collectors;
    c.window.enabled = $("#cfg-col-window").checked;
    c.uia_semantic.enabled = $("#cfg-col-uia").checked;
    c.ram_ocr.enabled = $("#cfg-col-ocr").checked;
    c.keyboard_buffer.enabled = $("#cfg-col-kbd").checked;
    c.clipboard.enabled = $("#cfg-col-clip").checked;
    c.feishu_local.enabled = $("#cfg-col-feishu-local").checked;
    c.feishu_openapi.enabled = $("#cfg-col-feishu-api").checked;
    c.imap_mail.enabled = $("#cfg-col-imap").checked;
    c.git_commits.enabled = $("#cfg-col-git").checked;
    c.workspace_files.enabled = $("#cfg-col-files").checked;
    c.ai_agents.enabled = $("#cfg-col-ai").checked;

    c.ai_agents.agy = $("#cfg-ai-agy").checked;
    c.ai_agents.dsh = $("#cfg-ai-dsh").checked;
    c.ai_agents.codex = $("#cfg-ai-codex").checked;
    c.ai_agents.claude = $("#cfg-ai-claude").checked;
    if ($("#cfg-ai-pi")) {
      c.ai_agents.pi = $("#cfg-ai-pi").checked;
    }
    c.ai_agents.custom_paths = linesToArr($("#cfg-ai-custom-paths").value);
    if ($("#cfg-ai-auto-discover")) {
      c.ai_agents.auto_discover = $("#cfg-ai-auto-discover").checked;
    }
    c.ai_agents.auto_discover_exclude = [...(state.autoDiscoverExclude || [])];
    c.ai_agents.custom_sources = (state.customAiSources || []).map((s) => ({ ...s }));

    c.window.poll_interval_sec = Number($("#cfg-win-poll").value || 2);
    c.window.afk_threshold_sec = Number($("#cfg-win-afk").value || 180);
    c.ram_ocr.poll_interval_sec = Number($("#cfg-ocr-poll").value || 10);
    c.keyboard_buffer.idle_flush_sec = Number($("#cfg-kbd-idle").value || 4);
    if ($("#cfg-kbd-raw")) {
      c.keyboard_buffer.capture_raw_keys = $("#cfg-kbd-raw").checked;
    }
    c.ai_agents.poll_interval_sec = Number($("#cfg-ai-poll").value || 30);
    c.git_commits.poll_interval_min = Number($("#cfg-git-poll").value || 10);

    cfg.server.auto_start = $("#cfg-auto-start").checked;

    cfg.privacy.enable_password_guard = $("#cfg-priv-pwd-guard").checked;
    cfg.privacy.raw_retention_days = Number($("#cfg-priv-retention").value || 30);
    cfg.privacy.blacklisted_processes = linesToArr($("#cfg-priv-procs").value);
    cfg.privacy.blacklisted_title_keywords = linesToArr($("#cfg-priv-titles").value);
    cfg.privacy.blacklisted_domains = linesToArr($("#cfg-priv-domains").value);
    cfg.privacy.redaction_rules = redactionRules;

    cfg.watched_dirs = linesToArr($("#cfg-watched-dirs").value);
    if ($("#cfg-git-author")) {
      c.git_commits.author_filter = $("#cfg-git-author").value.trim();
    }
    if ($("#cfg-git-autodiscover")) {
      c.git_commits.auto_discover_common_dirs = $("#cfg-git-autodiscover").checked;
    }

    cfg.feishu_openapi.app_id = $("#cfg-fs-appid").value.trim();
    cfg.feishu_openapi.app_secret = $("#cfg-fs-secret").value.trim();
    cfg.feishu_openapi.user_access_token = $("#cfg-fs-token").value.trim();
    cfg.feishu_openapi.sync_chats = $("#cfg-fs-chats").checked;
    cfg.feishu_openapi.sync_mail = $("#cfg-fs-mail").checked;

    cfg.imap.host = $("#cfg-imap-host").value.trim();
    cfg.imap.port = Number($("#cfg-imap-port").value || 993);
    cfg.imap.mailbox = $("#cfg-imap-box").value.trim() || "INBOX";
    cfg.imap.username = $("#cfg-imap-user").value.trim();
    cfg.imap.password = $("#cfg-imap-pass").value;
    cfg.imap.use_ssl = $("#cfg-imap-ssl").checked;

    cfg.llm = cfg.llm || {};
    cfg.llm.enabled = $("#cfg-llm-enabled").checked;
    cfg.llm.base_url = $("#cfg-llm-url").value.trim();
    cfg.llm.model = $("#cfg-llm-model").value.trim();
    cfg.llm.api_key = $("#cfg-llm-key").value;
    cfg.llm.schedule_interval_min = Number($("#cfg-llm-interval").value || 60);
    cfg.llm.custom_prompt = $("#cfg-llm-prompt").value;
    cfg.llm.assist_extraction = $("#cfg-llm-assist").checked;
    cfg.llm.use_multimodal = $("#cfg-llm-multimodal").checked;
    cfg.llm.extraction_interval_min = Number($("#cfg-llm-extract-interval").value || 15);
    if ($("#cfg-llm-min-events")) {
      cfg.llm.min_events_to_trigger = Math.max(5, Math.min(500, Number($("#cfg-llm-min-events").value || 20)));
    }
    if ($("#cfg-llm-min-interval")) {
      cfg.llm.min_trigger_interval_min = Math.max(10, Math.min(240, Number($("#cfg-llm-min-interval").value || 10)));
    }
    if ($("#cfg-llm-im-policy")) {
      cfg.llm.im_card_policy = $("#cfg-llm-im-policy").value || "participated_only";
    }
    cfg.user_profile = cfg.user_profile || {};
    if ($("#cfg-user-display-name")) {
      cfg.user_profile.display_name = $("#cfg-user-display-name").value.trim();
    }
    if ($("#cfg-user-aliases")) {
      cfg.user_profile.aliases = $("#cfg-user-aliases")
        .value.split(/[,，]/)
        .map((s) => s.trim())
        .filter(Boolean);
    }
    cfg.llm.report_prompt = $("#cfg-llm-report-prompt").value;
    if ($("#cfg-llm-weekly-report-prompt")) {
      cfg.llm.weekly_report_prompt = $("#cfg-llm-weekly-report-prompt").value;
    }
    if ($("#cfg-llm-auto-daily")) {
      cfg.llm.auto_daily_report_enabled = $("#cfg-llm-auto-daily").checked;
    }
    if ($("#cfg-llm-auto-daily-time")) {
      cfg.llm.auto_daily_report_time = $("#cfg-llm-auto-daily-time").value || "20:00";
    }

    cfg.update = cfg.update || {};
    if ($("#cfg-update-enabled")) {
      cfg.update.enabled = $("#cfg-update-enabled").checked;
    }
    if ($("#cfg-update-interval")) {
      cfg.update.check_interval_hours = Math.max(
        1,
        Math.min(168, Number($("#cfg-update-interval").value || 6))
      );
    }
    if ($("#cfg-update-proxy")) {
      cfg.update.download_proxy_prefix = $("#cfg-update-proxy").value.trim();
    }
    return cfg;
  }

  function _escAi(val) {
    return String(val ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function _normalizeSlug(raw) {
    return String(raw || "")
      .trim()
      .toLowerCase()
      .replace(/[^a-z0-9_-]+/g, "-")
      .replace(/-{2,}/g, "-")
      .replace(/^[-_]+|[-_]+$/g, "")
      .slice(0, 40) || "custom";
  }

  async function loadAiSourceTools() {
    try {
      const data = await api("/api/ai-sources/tools");
      const tools = Array.isArray(data?.tools) ? data.tools : [];
      state.aiSourceTools = tools;

      const sel = $("#ai-tool-filter");
      if (sel) {
        const prev = sel.value;
        const opts = ['<option value="">全部 AI 工具</option>'];
        const seen = new Set();
        for (const t of tools) {
          const id = String(t?.id || "").trim();
          if (!id || seen.has(id)) continue;
          seen.add(id);
          opts.push(`<option value="${_escAi(id)}">${_escAi(t.name || id)}</option>`);
        }
        sel.innerHTML = opts.join("");
        if (prev && seen.has(prev)) sel.value = prev;
      }

      const box = $("#ai-autodiscovered-box");
      const list = $("#ai-autodiscovered-list");
      const discovered = Array.isArray(data?.discovered) ? data.discovered : [];
      if (box && list) {
        if (!discovered.length) {
          box.classList.add("hidden");
          list.innerHTML = "";
        } else {
          box.classList.remove("hidden");
          list.innerHTML = discovered
            .map((item) => {
              const id = String(item.id || "");
              const excluded = Boolean(item.excluded);
              const count = Number(item.file_count || 0);
              return `<span class="chip-check" title="${_escAi(item.root_dir || "")}">
                <span>${_escAi(id)} (${count})</span>
                <button type="button" class="btn btn-ghost btn-xs" data-auto-toggle="${_escAi(id)}">${excluded ? "恢复" : "忽略"}</button>
              </span>`;
            })
            .join("");
          list.querySelectorAll("[data-auto-toggle]").forEach((btn) => {
            btn.addEventListener("click", () => {
              const tid = btn.dataset.autoToggle;
              const set = new Set(state.autoDiscoverExclude || []);
              if (set.has(tid)) set.delete(tid);
              else set.add(tid);
              state.autoDiscoverExclude = Array.from(set);
              toast("已更新自动发现忽略列表，点击「保存配置」生效");
              loadAiSourceTools();
            });
          });
        }
      }
    } catch (_) {
      // keep existing static options if request fails
    }
  }

  function renderCustomAiSources() {
    const list = $("#cfg-custom-ai-sources-list");
    if (!list) return;
    const sources = state.customAiSources || [];
    if (!sources.length) {
      list.innerHTML = '<div class="muted small-text">暂无自定义源（默认已启用自动发现）。</div>';
      return;
    }
    list.innerHTML = sources
      .map((s, idx) => {
        const label = s.name || s.id || "custom";
        const pathsText = Array.isArray(s.paths) ? s.paths.join(" ; ") : "";
        return `<div class="ai-source-item">
          <div class="ai-source-meta">
            <strong>${_escAi(label)} <span class="muted small-text">(${_escAi(s.id || "custom")} · ${_escAi(s.parser || "auto")})</span></strong>
            <span class="muted small-text">${_escAi(pathsText)}</span>
          </div>
          <div class="ai-source-actions">
            <label class="chip-check"><input type="checkbox" data-src-toggle="${idx}" ${s.enabled !== false ? "checked" : ""} /> 启用</label>
            <button type="button" class="btn btn-secondary btn-xs" data-src-edit="${idx}">编辑</button>
            <button type="button" class="btn btn-ghost btn-xs" data-src-del="${idx}">删除</button>
          </div>
        </div>`;
      })
      .join("");

    list.querySelectorAll("[data-src-toggle]").forEach((el) => {
      el.addEventListener("change", () => {
        const i = Number(el.dataset.srcToggle);
        if (state.customAiSources[i]) state.customAiSources[i].enabled = el.checked;
      });
    });
    list.querySelectorAll("[data-src-edit]").forEach((el) => {
      el.addEventListener("click", () => openAiSourceEditor(Number(el.dataset.srcEdit)));
    });
    list.querySelectorAll("[data-src-del]").forEach((el) => {
      el.addEventListener("click", () => {
        const i = Number(el.dataset.srcDel);
        state.customAiSources.splice(i, 1);
        renderCustomAiSources();
        toast("已移除该自定义源，点击「保存配置」生效");
      });
    });
  }

  function openAiSourceEditor(idx = -1) {
    const editor = $("#ai-source-editor");
    const preview = $("#ai-src-preview");
    if (!editor) return;
    state.editingAiSourceIndex = idx;
    if (preview) {
      preview.classList.add("hidden");
      preview.innerHTML = "";
    }
    const existing = idx >= 0 ? state.customAiSources[idx] : null;
    $("#ai-src-name").value = existing?.name || "";
    $("#ai-src-id").value = existing?.id || "";
    $("#ai-src-paths").value = (existing?.paths || []).join("\n");
    $("#ai-src-parser").value = existing?.parser || "auto";
    $("#ai-src-include").value = (existing?.include_globs || ["**/*.jsonl", "**/*.jsonl.zst", "**/*.jsonl.zstd"]).join("\n");
    $("#ai-src-exclude").value = (existing?.exclude_globs || ["**/cache/**", "**/Cache/**", "**/logs/**", "**/node_modules/**"]).join("\n");
    const fm = existing?.field_map || {};
    $("#ai-src-fm-messages").value = fm.messages_path || "";
    $("#ai-src-fm-ts").value = fm.timestamp_path || "";
    $("#ai-src-fm-role").value = fm.role_path || "";
    $("#ai-src-fm-content").value = fm.content_path || "";
    editor.classList.remove("hidden");
  }

  function readAiSourceEditorPayload() {
    const name = $("#ai-src-name").value.trim();
    const rawId = $("#ai-src-id").value.trim() || name;
    return {
      id: _normalizeSlug(rawId),
      name: name || _normalizeSlug(rawId),
      enabled: true,
      parser: $("#ai-src-parser").value || "auto",
      paths: linesToArr($("#ai-src-paths").value),
      include_globs: linesToArr($("#ai-src-include").value),
      exclude_globs: linesToArr($("#ai-src-exclude").value),
      max_file_size_mb: 50,
      field_map: {
        messages_path: $("#ai-src-fm-messages").value.trim(),
        timestamp_path: $("#ai-src-fm-ts").value.trim(),
        role_path: $("#ai-src-fm-role").value.trim(),
        content_path: $("#ai-src-fm-content").value.trim(),
      },
    };
  }

  async function testAiSourcePreview() {
    const preview = $("#ai-src-preview");
    if (!preview) return;
    const payload = readAiSourceEditorPayload();
    if (!payload.paths.length) {
      preview.className = "ai-preview-box warn";
      preview.textContent = "请至少填写一个目录或文件路径。";
      return;
    }
    preview.className = "ai-preview-box";
    preview.textContent = "正在扫描与试解析...";
    try {
      const res = await api("/api/ai-sources/test", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      preview.className = res.ok ? "ai-preview-box ok" : "ai-preview-box warn";
      const fmts = (res.detected_formats || []).join(", ") || "无";
      const titles = (res.sample_titles || [])
        .map((t) => `<li>${_escAi(t)}</li>`)
        .join("");
      const errs = (res.errors || []).map((e) => `<div class="muted">${_escAi(e)}</div>`).join("");
      preview.innerHTML = `<div><strong>${res.ok ? "✅ 发现成功" : "⚠️ 未解析到有效对话"}</strong> · ID: <code>${_escAi(res.tool_id)}</code> · 命中 ${res.files_matched} 个文件 · 格式: <code>${_escAi(fmts)}</code> · 会话 ${res.sessions_found} 个 / ${res.turns_found} 轮</div>` +
        (titles ? `<ul style="margin:6px 0 0 18px;">${titles}</ul>` : "") +
        errs;
    } catch (err) {
      preview.className = "ai-preview-box warn";
      preview.textContent = `测试失败: ${err.message || err}`;
    }
  }

  function saveAiSourceFromEditor() {
    const payload = readAiSourceEditorPayload();
    if (!payload.paths.length) {
      toast("请填写至少一个日志路径");
      return;
    }
    if (state.editingAiSourceIndex >= 0) {
      const prev = state.customAiSources[state.editingAiSourceIndex];
      payload.enabled = prev?.enabled !== false;
      state.customAiSources[state.editingAiSourceIndex] = payload;
    } else {
      state.customAiSources.push(payload);
    }
    $("#ai-source-editor")?.classList.add("hidden");
    renderCustomAiSources();
    toast("已暂存自定义源，点击「保存配置」持久化并生效");
  }

  function bindCustomAiSourceEvents() {
    $("#btn-add-ai-source")?.addEventListener("click", () => openAiSourceEditor(-1));
    $("#btn-ai-src-cancel")?.addEventListener("click", () => {
      $("#ai-source-editor")?.classList.add("hidden");
    });
    $("#btn-ai-src-test")?.addEventListener("click", testAiSourcePreview);
    $("#btn-ai-src-save")?.addEventListener("click", saveAiSourceFromEditor);
  }

  function renderGitDefaultsPanel(data) {
    const panel = $("#git-defaults-panel");
    const authorInput = $("#cfg-git-author");
    if (!panel) return;

    const author = String(data?.detected_author || "").trim();
    const email = String(data?.detected_email || "").trim();
    const suggestedDirs = Array.isArray(data?.suggested_dirs) ? data.suggested_dirs : [];
    const detectedRepos = Array.isArray(data?.detected_repos) ? data.detected_repos : [];

    if (author && authorInput) {
      authorInput.placeholder = `留空自动使用本机 git user.name: ${author}`;
    }

    const identityText = author
      ? email
        ? `本机 Git 用户：${author} <${email}>`
        : `本机 Git 用户：${author}`
      : "未检测到本机全局 git user.name";

    const fillBtnHtml =
      author && authorInput && !authorInput.value.trim()
        ? `<button type="button" class="btn btn-secondary btn-xs" id="btn-git-fill-author">填入本机用户名</button>`
        : "";

    const dirsHtml = suggestedDirs.length
      ? `<ul class="git-dir-list">${suggestedDirs.map((d) => `<li>${escapeHtml(d)}</li>`).join("")}</ul>`
      : `<div class="muted small-text">暂未在常见开发目录发现包含 .git 的工作区</div>`;

    const addDirsBtnHtml = suggestedDirs.length
      ? `<button type="button" class="btn btn-primary btn-xs" id="btn-git-add-dirs">一键添加到监听目录</button>`
      : "";

    panel.innerHTML = `
      <div class="git-defaults-row">
        <span class="git-identity-badge">${escapeHtml(identityText)}</span>
        ${fillBtnHtml}
      </div>
      <div class="git-defaults-row">
        <span class="muted small-text">发现 ${suggestedDirs.length} 个常见工作区目录 · 共检测到 ${detectedRepos.length} 个 Git 仓库</span>
        ${addDirsBtnHtml}
      </div>
      ${dirsHtml}
    `;
    panel.classList.remove("hidden");
  }

  async function scanGitDefaults(showToast = true) {
    const btn = $("#btn-git-scan-defaults");
    const origText = btn ? btn.textContent : "";
    if (btn && showToast) {
      btn.disabled = true;
      btn.textContent = "⏳ 扫描中...";
    }
    try {
      const data = await api("/api/git/defaults");
      state.gitDefaults = data;
      renderGitDefaultsPanel(data);
      if (showToast) {
        const repoCount = (data?.detected_repos || []).length;
        toast(`扫描完成：发现 ${repoCount} 个 Git 仓库`, "success");
      }
    } catch (err) {
      if (showToast) toast(`扫描本机 Git 配置失败: ${err.message}`, "error");
    } finally {
      if (btn && showToast) {
        btn.disabled = false;
        btn.textContent = origText;
      }
    }
  }

  async function loadConfig() {
    try {
      const [cfg, status] = await Promise.all([
        api("/api/config"),
        api("/api/status").catch(() => null),
      ]);
      state.config = cfg;
      populateConfigForm(cfg);
      if (status) updatePrivacyUI(status);
      if (state.gitDefaults) renderGitDefaultsPanel(state.gitDefaults);
    } catch (err) {
      toast(`加载配置失败: ${err.message}`, "error");
    }
  }

  async function saveConfig() {
    if (!state.config) return;
    let cfg;
    try {
      cfg = collectConfigFromForm();
    } catch {
      toast("正则脱敏规则 JSON 格式有误", "error");
      return;
    }

    try {
      const res = await api("/api/config", { method: "PUT", body: JSON.stringify(cfg) });
      state.config = res.config;
      toast("配置已保存并热重载生效", "success");
      loadMCPSnippets();
      api("/api/status").then(updatePrivacyUI).catch(() => null);
    } catch (err) {
      toast(`保存配置失败: ${err.message}`, "error");
    }
  }

  async function loadMCPSnippets() {
    try {
      const data = await api("/api/mcp-snippets");
      state.mcpSnippets = data;
      renderMCPSnippet();
      $("#lark-mcp-desc").textContent = data.lark_mcp?.description || "";
      $("#lark-mcp-pre").textContent = JSON.stringify(data.lark_mcp?.config || {}, null, 2);
    } catch (err) {
      toast(`加载 MCP 配置失败: ${err.message}`, "error");
    }
  }

  function renderMCPSnippet() {
    if (!state.mcpSnippets) return;
    const client = $("#mcp-client-select").value;
    const entry = state.mcpSnippets.clients?.[client];
    const obj = entry?.[state.mcpMode] || {};
    $("#mcp-snippet-pre").textContent = JSON.stringify(obj, null, 2);
  }

  async function runAutoSetupMcp() {
    const btn = $("#btn-auto-setup-mcp");
    const box = $("#mcp-auto-setup-result");
    const transport = state.mcpMode === "stdio" ? "stdio" : "http";
    if (btn) btn.disabled = true;
    try {
      const res = await api("/api/mcp/auto-setup", {
        method: "POST",
        body: JSON.stringify({ client: "all", transport, dry_run: false }),
      });
      if (box) {
        box.classList.remove("hidden");
        box.innerHTML = "";
        const title = document.createElement("div");
        title.className = "sub-title";
        title.textContent = `自动配置结果（传输模式: ${res.transport || transport}）`;
        box.appendChild(title);

        const list = document.createElement("ul");
        list.className = "muted small-text";
        (res.configured || []).forEach((item) => {
          const li = document.createElement("li");
          const bak = item.backup_path ? `，已备份至 ${item.backup_path}` : "";
          li.textContent = `✅ ${item.client}: ${item.status} (${item.path}${bak})`;
          list.appendChild(li);
        });
        (res.skipped || []).forEach((item) => {
          const li = document.createElement("li");
          li.textContent = `⏭️ ${item.client}: 未检测到本地目录，已跳过 (${item.path})`;
          list.appendChild(li);
        });
        (res.errors || []).forEach((item) => {
          const li = document.createElement("li");
          li.textContent = `❌ ${item.client}: ${item.error} (${item.path})`;
          list.appendChild(li);
        });
        if (!list.children.length) {
          const li = document.createElement("li");
          li.textContent = "未检测到可配置的 AI 客户端。";
          list.appendChild(li);
        }
        box.appendChild(list);
      }
      const cfgCount = (res.configured || []).length;
      const errCount = (res.errors || []).length;
      toast(
        errCount ? `自动配置完成，${cfgCount} 个成功，${errCount} 个失败` : `已自动配置 ${cfgCount} 个 AI 客户端`,
        errCount ? "error" : "success"
      );
    } catch (err) {
      toast(`自动配置失败: ${err.message}`, "error");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function copyText(text, label) {
    try {
      await navigator.clipboard.writeText(text);
      toast(`已复制${label}`, "success");
    } catch {
      toast("复制失败，请手动选中复制", "error");
    }
  }

  function bindEvents() {
    $$("#nav-list .nav-item").forEach((btn) =>
      btn.addEventListener("click", () => switchTab(btn.dataset.tab))
    );

    // Topbar quick actions
    $("#btn-privacy-30").addEventListener("click", async () => {
      const res = await api("/api/control/pause", {
        method: "POST",
        body: JSON.stringify({ minutes: 30 }),
      });
      updatePrivacyUI(res);
      toast("已开启 30 分钟隐私模式", "success");
    });

    $("#btn-toggle-pause").addEventListener("click", async () => {
      const res = state.paused
        ? await api("/api/control/resume", { method: "POST" })
        : await api("/api/control/pause", {
            method: "POST",
            body: JSON.stringify({ minutes: 1440 }),
          });
      updatePrivacyUI(res);
      toast(res.privacy_paused ? "采集已暂停" : "采集已恢复", "success");
    });

    $("#btn-sync-now").addEventListener("click", async () => {
      toast("正在同步数据...");
      const res = await api("/api/control/sync", { method: "POST", body: "{}" });
      toast(`同步完成 (${(res.targets || []).length} 项)`, "success");
      if (state.tab === "dashboard") loadDashboard();
    });

    $("#btn-gen-cards").addEventListener("click", () => {
      const date =
        state.tab === "timeline"
          ? $("#wc-date").value || todayStr()
          : $("#dash-date").value || todayStr();
      generateCardsForDate(date, $("#btn-gen-cards"), true);
    });

    // Dashboard & Work Card Click
    $("#btn-dash-refresh").addEventListener("click", loadDashboard);
    $("#dash-date").addEventListener("change", loadDashboard);
    $("#dash-work-cards").addEventListener("click", (e) => {
      const cardEl = e.target.closest("[data-card-idx]");
      if (!cardEl) return;
      const item = state.workCards[Number(cardEl.dataset.cardIdx)];
      if (item) openDetailModal(item, true);
    });

    // Tab 2: Vertical Work Cards Timeline
    $("#wc-date").addEventListener("change", loadWorkCardsTimeline);
    $("#wc-filter-query").addEventListener("input", renderWorkCardsTimeline);
    $("#btn-wc-incremental")?.addEventListener("click", () => {
      runIncrementalExtract($("#btn-wc-incremental"));
    });
    $("#btn-wc-generate").addEventListener("click", () => {
      const date = $("#wc-date").value || todayStr();
      generateCardsForDate(date, $("#btn-wc-generate"), true);
    });
    $("#btn-wc-add-manual")?.addEventListener("click", openManualCardModal);
    $("#btn-jump-raw-explorer").addEventListener("click", () => {
      const date = $("#wc-date").value || todayStr();
      $("#tl-date").value = date;
      switchTab("raw-explorer");
    });
    $("#wc-timeline-body").addEventListener("click", (e) => {
      const delBtn = e.target.closest("[data-delete-card-id]");
      if (delBtn) {
        e.stopPropagation();
        deleteWorkCard(delBtn.dataset.deleteCardId);
        return;
      }
      const emptyManualBtn = e.target.closest("#btn-wc-empty-manual");
      if (emptyManualBtn) {
        openManualCardModal();
        return;
      }
      const emptyBtn = e.target.closest("#btn-wc-empty-action");
      if (emptyBtn) {
        if (emptyBtn.dataset.action === "config") {
          jumpToLlmConfig();
        } else {
          const date = $("#wc-date").value || todayStr();
          generateCardsForDate(date, emptyBtn, true);
        }
        return;
      }
      const cardEl = e.target.closest("[data-wc-idx]");
      if (!cardEl) return;
      const item = state.filteredWorkCards[Number(cardEl.dataset.wcIdx)];
      if (item) openDetailModal(item, true);
    });

    // Tab 3: Raw Records & Search
    $$("#tl-granularity .seg-btn").forEach((b) =>
      b.addEventListener("click", () => {
        $$("#tl-granularity .seg-btn").forEach((x) => x.classList.remove("active"));
        b.classList.add("active");
        state.tlGranularity = b.dataset.val;
        if ($("#search-query").value.trim()) runSearch();
        else loadTimeline();
      })
    );
    $("#tl-date").addEventListener("change", () => {
      if (!$("#search-query").value.trim()) loadTimeline();
    });
    $("#btn-search").addEventListener("click", runSearch);
    $("#search-query").addEventListener("keydown", (e) => {
      if (e.key === "Enter") runSearch();
    });
    $$("#search-sources input").forEach((el) =>
      el.addEventListener("change", () => {
        if ($("#search-query").value.trim()) runSearch();
        else loadTimeline();
      })
    );
    $("#btn-clear-search").addEventListener("click", () => {
      $("#search-query").value = "";
      $$("#search-sources input").forEach((el) => (el.checked = false));
      loadTimeline();
    });
    $("#tl-list").addEventListener("click", (e) => {
      const itemEl = e.target.closest("[data-tl-idx]");
      if (!itemEl) return;
      const item = state.timelineItems[Number(itemEl.dataset.tlIdx)];
      if (item) openDetailModal(item, false);
    });

    // Detail Modal
    $("#detail-modal-close-x").addEventListener("click", closeDetailModal);
    $("#btn-detail-close").addEventListener("click", closeDetailModal);
    $("#detail-modal-overlay").addEventListener("click", (e) => {
      if (e.target === $("#detail-modal-overlay")) closeDetailModal();
    });
    $("#btn-detail-delete")?.addEventListener("click", () => {
      if (state.activeDetailCard) {
        deleteWorkCard(state.activeDetailCard.id);
      }
    });
    $("#btn-detail-copy").addEventListener("click", () =>
      copyText(state.activeDetailText || $("#detail-modal-content").textContent, "正文内容")
    );
    // Manual Work Card Modal
    $("#mc-modal-close-x")?.addEventListener("click", closeManualCardModal);
    $("#btn-mc-cancel")?.addEventListener("click", closeManualCardModal);
    $("#manual-card-modal")?.addEventListener("click", (e) => {
      if (e.target === $("#manual-card-modal")) closeManualCardModal();
    });
    $("#manual-card-form")?.addEventListener("submit", submitManualCard);

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        if (!$("#update-modal")?.classList.contains("hidden")) {
          if (!state.updateReconnecting) closeUpdateModal();
        } else if (!$("#manual-card-modal")?.classList.contains("hidden")) {
          closeManualCardModal();
        } else if (!$("#detail-modal-overlay").classList.contains("hidden")) {
          closeDetailModal();
        }
      }
    });

    // Software Update UX
    $("#btn-check-update-mini")?.addEventListener("click", () => checkForUpdates(true));
    $("#btn-update-banner-open")?.addEventListener("click", openUpdateModal);
    $("#btn-update-banner-dismiss")?.addEventListener("click", () => {
      state.updateBannerDismissed = true;
      $("#update-banner")?.classList.add("hidden");
    });
    $("#btn-cfg-check-update")?.addEventListener("click", () => checkForUpdates(true));
    $("#btn-cfg-apply-update")?.addEventListener("click", openUpdateModal);
    $("#upd-modal-close-x")?.addEventListener("click", closeUpdateModal);
    $("#btn-upd-cancel")?.addEventListener("click", closeUpdateModal);
    $("#update-modal")?.addEventListener("click", (e) => {
      if (e.target === $("#update-modal") && !state.updateReconnecting) {
        closeUpdateModal();
      }
    });
    $("#btn-upd-start")?.addEventListener("click", startSafeUpdate);

    // AI & IM
    $("#btn-ai-search").addEventListener("click", loadAISessions);
    $("#btn-im-search").addEventListener("click", loadIMRecords);
    bindCustomAiSourceEvents();

    // Report
    $("#btn-go-llm-config").addEventListener("click", jumpToLlmConfig);
    $$("#rep-prompt-tabs .seg-btn").forEach((b) =>
      b.addEventListener("click", () => {
        storeActivePromptToState();
        renderPromptEditorForTab(b.dataset.promptType);
      })
    );
    $$(".rep-preset-btn").forEach((b) =>
      b.addEventListener("click", () => {
        const presetKey = b.dataset.preset;
        const preset = REPORT_PRESETS[presetKey];
        if (!preset) return;
        storeActivePromptToState();
        if (presetKey === "outcome") {
          renderPromptEditorForTab("weekly");
        } else if (presetKey === "standard") {
          renderPromptEditorForTab("daily");
        }
        $("#rep-custom-prompt").value = preset;
        storeActivePromptToState();
        toast(`已填充「${b.textContent}」提示词`);
      })
    );
    $("#rep-custom-prompt")?.addEventListener("input", storeActivePromptToState);
    $("#btn-rep-save-prompt").addEventListener("click", saveReportPrompt);
    $("#btn-rep-generate-daily")?.addEventListener("click", () => generateLLMReport("daily"));
    $("#btn-rep-generate-weekly")?.addEventListener("click", () => generateLLMReport("weekly"));
    $("#btn-rep-stop").addEventListener("click", stopReportStream);
    $("#btn-rep-save-draft")?.addEventListener("click", saveReportDraft);
    $("#rep-date")?.addEventListener("change", () => {
      const d = $("#rep-date").value || todayStr();
      state.repSelectedDate = d;
      const m = getMonthStr(d);
      if (m !== state.repCalMonth) {
        loadReportCalendar(m);
      } else {
        renderReportCalendar();
        renderReportDayList(d);
      }
      refreshWeeklyScopeHint(d);
    });
    $("#rep-cal-prev")?.addEventListener("click", () => {
      const nextM = shiftMonthStr(state.repCalMonth || getMonthStr($("#rep-date").value), -1);
      loadReportCalendar(nextM);
    });
    $("#rep-cal-next")?.addEventListener("click", () => {
      const nextM = shiftMonthStr(state.repCalMonth || getMonthStr($("#rep-date").value), 1);
      loadReportCalendar(nextM);
    });
    $("#rep-cal-today")?.addEventListener("click", () => {
      selectReportCalendarDate(todayStr());
    });
    $("#rep-calendar-grid")?.addEventListener("click", (e) => {
      const cell = e.target.closest("[data-cal-date]");
      if (!cell) return;
      selectReportCalendarDate(cell.dataset.calDate);
    });
    $("#rep-day-list")?.addEventListener("click", (e) => {
      const delBtn = e.target.closest("[data-delete-report-id]");
      if (delBtn) {
        e.stopPropagation();
        deleteSavedReport(delBtn.dataset.deleteReportId);
        return;
      }
      const item = e.target.closest("[data-report-id]");
      if (!item) return;
      openSavedReport(item.dataset.reportId);
    });
    $("#rep-markdown").addEventListener("input", () => {
      if (!state.reportStreaming) {
        $("#rep-preview").innerHTML = renderMarkdown($("#rep-markdown").value);
      }
    });
    $("#btn-rep-copy").addEventListener("click", () =>
      copyText($("#rep-markdown").value, "报告内容")
    );
    $("#btn-rep-write-memory").addEventListener("click", async () => {
      const date = $("#rep-date").value || todayStr();
      const res = await api("/api/memory/write", {
        method: "POST",
        body: JSON.stringify({ date }),
      });
      toast(`已写入每日记忆: ${res.memory_path}`, "success");
    });

    // Config sub-tabs
    $$("#cfg-subtabs .cfg-subtab").forEach((btn) =>
      btn.addEventListener("click", () => switchConfigSubTab(btn.dataset.cfgTab))
    );

    // Config & MCP
    $("#btn-save-config").addEventListener("click", saveConfig);
    $("#btn-reopen-onboarding")?.addEventListener("click", () => openOnboardingWizard(1));
    $("#btn-autostart-refresh")?.addEventListener("click", () => refreshAutoStartStatus(true));
    $("#btn-autostart-repair")?.addEventListener("click", repairAutoStart);
    $("#btn-git-scan-defaults")?.addEventListener("click", () => scanGitDefaults(true));
    $("#cfg-git-author")?.addEventListener("input", () => {
      if (state.gitDefaults) renderGitDefaultsPanel(state.gitDefaults);
    });
    $("#git-defaults-panel")?.addEventListener("click", (e) => {
      if (e.target.closest("#btn-git-fill-author")) {
        const author = String(state.gitDefaults?.detected_author || "").trim();
        if (author && $("#cfg-git-author")) {
          $("#cfg-git-author").value = author;
          renderGitDefaultsPanel(state.gitDefaults);
          toast(`已填入本机 Git 用户名：${author}`, "success");
        }
        return;
      }
      if (e.target.closest("#btn-git-add-dirs")) {
        const suggested = Array.isArray(state.gitDefaults?.suggested_dirs)
          ? state.gitDefaults.suggested_dirs
          : [];
        if (!suggested.length) return;
        const existing = linesToArr($("#cfg-watched-dirs").value);
        const seen = new Set(existing.map((p) => p.replace(/[\\/]+$/, "").toLowerCase()));
        let added = 0;
        for (const dir of suggested) {
          const norm = String(dir || "").trim().replace(/[\\/]+$/, "").toLowerCase();
          if (norm && !seen.has(norm)) {
            existing.push(String(dir).trim());
            seen.add(norm);
            added += 1;
          }
        }
        $("#cfg-watched-dirs").value = existing.join("\n");
        toast(
          added > 0 ? `已添加 ${added} 个监听目录，记得点击「保存配置并热重载」` : "发现的目录均已在监听列表中",
          added > 0 ? "success" : "info"
        );
      }
    });
    $("#btn-llm-test").addEventListener("click", async () => {
      const res = await api("/api/llm/test", { method: "POST" });
      toast(
        res.ok ? `LLM 连接成功 (${res.model})` : `连接失败: ${res.message || res.error}`,
        res.ok ? "success" : "error"
      );
    });
    $("#btn-llm-gen").addEventListener("click", () => $("#btn-gen-cards").click());
    $("#btn-llm-extract-now").addEventListener("click", () => {
      runIncrementalExtract($("#btn-llm-extract-now"));
    });
    $("#cfg-llm-enabled")?.addEventListener("change", (e) => {
      if (e.target.checked && $("#cfg-llm-assist")) {
        $("#cfg-llm-assist").checked = true;
      }
    });
    $("#wc-llm-trigger-pill")?.addEventListener("click", () => {
      if (!state.llmAutoTrigger?.enabled) {
        jumpToLlmConfig();
      }
    });

    $("#btn-delete-range").addEventListener("click", async () => {
      const s = $("#del-start").value;
      const e = $("#del-end").value;
      if (!s || !e) {
        toast("请选择完整的开始和结束时间", "error");
        return;
      }
      const res = await api("/api/data/delete-range", {
        method: "POST",
        body: JSON.stringify({
          start_iso: new Date(s).toISOString(),
          end_iso: new Date(e).toISOString(),
        }),
      });
      const total = Object.values(res.deleted || {}).reduce((a, b) => a + Number(b), 0);
      toast(`已清除 ${total} 条历史记录`, "success");
    });

    $("#btn-cleanup-old").addEventListener("click", async () => {
      const res = await api("/api/data/cleanup", { method: "POST" });
      const total = Object.values(res.deleted || {}).reduce((a, b) => a + Number(b), 0);
      toast(`已清理 ${total} 条过期原始数据`, "success");
    });

    $$("#mcp-mode-seg .seg-btn").forEach((b) =>
      b.addEventListener("click", () => {
        $$("#mcp-mode-seg .seg-btn").forEach((x) => x.classList.remove("active"));
        b.classList.add("active");
        state.mcpMode = b.dataset.val;
        renderMCPSnippet();
      })
    );
    $("#mcp-client-select").addEventListener("change", renderMCPSnippet);
    $("#btn-auto-setup-mcp")?.addEventListener("click", runAutoSetupMcp);
    $("#btn-copy-mcp").addEventListener("click", () =>
      copyText($("#mcp-snippet-pre").textContent, " MCP 配置 JSON")
    );
    $("#btn-copy-lark-mcp").addEventListener("click", () =>
      copyText($("#lark-mcp-pre").textContent, "飞书 MCP 配置 JSON")
    );

    // Onboarding banner & 3-step wizard
    $("#btn-ob-banner-config")?.addEventListener("click", () => openOnboardingWizard(1));
    $("#btn-ob-banner-dismiss")?.addEventListener("click", async () => {
      try {
        const res = await api("/api/onboarding", {
          method: "POST",
          body: JSON.stringify({ banner_dismissed: true }),
        });
        applyOnboardingBanner(res);
      } catch (err) {
        toast(`操作失败: ${err.message}`, "error");
      }
    });
    $("#btn-ob-prev")?.addEventListener("click", () => setOnboardingStep(onboardingStep - 1));
    $("#btn-ob-next")?.addEventListener("click", () => handleOnboardingNext());
    $("#btn-ob-skip")?.addEventListener("click", () => skipOnboarding());
    $("#ob-modal-close-x")?.addEventListener("click", () => skipOnboarding());
    $("#btn-ob-finish")?.addEventListener("click", () => finishOnboarding());
    $("#btn-ob-llm-test")?.addEventListener("click", () => testOnboardingLlm());
    $("#btn-ob-mcp-setup")?.addEventListener("click", () => runOnboardingMcpSetup());
    $("#btn-ob-autostart-repair")?.addEventListener("click", () => repairOnboardingAutostart());
  }

  let onboardingStep = 1;
  let onboardingAutoChecked = false;

  function applyOnboardingBanner(ob) {
    const banner = $("#onboarding-llm-banner");
    if (!banner) return;
    banner.classList.toggle("hidden", !ob?.show_llm_banner);
  }

  function setOnboardingStep(step) {
    onboardingStep = Math.max(1, Math.min(3, Number(step) || 1));
    $$("#onboarding-modal .ob-step-pane").forEach((pane) => {
      pane.classList.toggle("active", Number(pane.dataset.obStep) === onboardingStep);
    });
    $$("#ob-stepper .ob-step-pill").forEach((pill) => {
      const idx = Number(pill.dataset.obIndicator);
      pill.classList.toggle("active", idx === onboardingStep);
      pill.classList.toggle("done", idx < onboardingStep);
    });
    $("#btn-ob-prev")?.classList.toggle("hidden", onboardingStep === 1);
    $("#btn-ob-next")?.classList.toggle("hidden", onboardingStep === 3);
    $("#btn-ob-finish")?.classList.toggle("hidden", onboardingStep !== 3);
  }

  function renderOnboardingAutostart(st) {
    const badge = $("#ob-autostart-badge");
    const repairBtn = $("#btn-ob-autostart-repair");
    const msg = $("#ob-autostart-msg");
    if (!badge) return;
    const statusKey = st?.status || "disabled";
    const labels = {
      enabled: ["已启用", "badge-on"],
      disabled: ["未启用", "badge-off"],
      path_mismatch: ["路径不一致", "badge-warn"],
      missing_target: ["目标不存在", "badge-warn"],
      disabled_by_windows: ["被系统启动项禁用", "badge-warn"],
      unsupported: ["不支持", "badge-off"],
    };
    const [text, cls] = labels[statusKey] || ["未启用", "badge-off"];
    badge.textContent = text;
    badge.className = `badge-tag autostart-badge ${cls}`;
    if (repairBtn) {
      repairBtn.classList.toggle("hidden", !st?.can_auto_repair);
    }
    if (msg) {
      const m = st?.message || "";
      msg.textContent = m;
      msg.classList.toggle("hidden", !m);
    }
  }

  async function openOnboardingWizard(step = 1) {
    try {
      const [cfg, autostart] = await Promise.all([
        api("/api/config"),
        api("/api/autostart/status").catch(() => null),
      ]);
      state.config = cfg;
      if ($("#ob-llm-url")) $("#ob-llm-url").value = cfg.llm?.base_url || "";
      if ($("#ob-llm-model")) $("#ob-llm-model").value = cfg.llm?.model || "";
      if ($("#ob-llm-key")) $("#ob-llm-key").value = cfg.llm?.api_key || "";
      if ($("#ob-watched-dirs")) $("#ob-watched-dirs").value = (cfg.watched_dirs || []).join("\n");
      if ($("#ob-auto-start")) $("#ob-auto-start").checked = Boolean(cfg.server?.auto_start);
      if ($("#ob-llm-test-status")) $("#ob-llm-test-status").textContent = "";
      if (autostart) renderOnboardingAutostart(autostart);
    } catch (err) {
      toast(`加载引导配置失败: ${err.message}`, "error");
    }
    setOnboardingStep(step);
    $("#onboarding-modal")?.classList.remove("hidden");
  }

  function closeOnboardingWizard() {
    $("#onboarding-modal")?.classList.add("hidden");
  }

  async function saveOnboardingLlmIfEntered() {
    if (!state.config) return;
    const url = ($("#ob-llm-url")?.value || "").trim();
    const model = ($("#ob-llm-model")?.value || "").trim();
    const key = $("#ob-llm-key")?.value || "";
    if (!url && !model && !key) return;
    const cfg = JSON.parse(JSON.stringify(state.config));
    cfg.llm.base_url = url;
    cfg.llm.model = model;
    cfg.llm.api_key = key;
    if (url || key) {
      cfg.llm.enabled = true;
      cfg.llm.assist_extraction = true;
    }
    const res = await api("/api/config", { method: "PUT", body: JSON.stringify(cfg) });
    state.config = res.config;
    populateConfigForm(res.config);
  }

  async function testOnboardingLlm() {
    const statusEl = $("#ob-llm-test-status");
    const btn = $("#btn-ob-llm-test");
    if (btn) btn.disabled = true;
    if (statusEl) statusEl.textContent = "正在保存并测试连通性...";
    try {
      await saveOnboardingLlmIfEntered();
      const res = await api("/api/llm/test", { method: "POST" });
      if (res.ok) {
        if (statusEl) statusEl.textContent = `✅ 连接成功 (${res.model || ""})`;
        toast("LLM 连接测试成功", "success");
      } else {
        if (statusEl) statusEl.textContent = `❌ ${res.message || res.error || "连接失败"}`;
      }
    } catch (err) {
      if (statusEl) statusEl.textContent = `❌ ${err.message}`;
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function runOnboardingMcpSetup() {
    const btn = $("#btn-ob-mcp-setup");
    const box = $("#ob-mcp-result");
    if (btn) btn.disabled = true;
    try {
      const res = await api("/api/mcp/auto-setup", {
        method: "POST",
        body: JSON.stringify({ client: "all", transport: "http", dry_run: false }),
      });
      if (box) {
        box.classList.remove("hidden");
        box.innerHTML = "";
        const list = document.createElement("ul");
        list.className = "muted small-text";
        (res.configured || []).forEach((item) => {
          const li = document.createElement("li");
          li.textContent = `✅ ${item.client}: ${item.status}`;
          list.appendChild(li);
        });
        (res.skipped || []).forEach((item) => {
          const li = document.createElement("li");
          li.textContent = `⏭️ ${item.client}: 未检测到，已跳过`;
          list.appendChild(li);
        });
        (res.errors || []).forEach((item) => {
          const li = document.createElement("li");
          li.textContent = `❌ ${item.client}: ${item.error}`;
          list.appendChild(li);
        });
        if (!list.children.length) {
          const li = document.createElement("li");
          li.textContent = "未检测到可自动配置的 AI 客户端。";
          list.appendChild(li);
        }
        box.appendChild(list);
      }
      toast("MCP 自动检测完成", "success");
    } catch (err) {
      toast(`MCP 自动接入失败: ${err.message}`, "error");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function repairOnboardingAutostart() {
    const btn = $("#btn-ob-autostart-repair");
    if (btn) btn.disabled = true;
    try {
      const res = await api("/api/autostart/repair", { method: "POST" });
      if (res.status) renderOnboardingAutostart(res.status);
      else {
        const fresh = await api("/api/autostart/status").catch(() => null);
        if (fresh) renderOnboardingAutostart(fresh);
      }
      toast(res.ok ? "开机自启已修复" : (res.message || "修复失败"), res.ok ? "success" : "error");
    } catch (err) {
      toast(`修复失败: ${err.message}`, "error");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function handleOnboardingNext() {
    if (onboardingStep === 1) {
      try {
        await saveOnboardingLlmIfEntered();
      } catch (err) {
        toast(`保存 LLM 配置失败: ${err.message}`, "error");
      }
    }
    setOnboardingStep(onboardingStep + 1);
  }

  async function skipOnboarding() {
    closeOnboardingWizard();
    try {
      const res = await api("/api/onboarding", {
        method: "POST",
        body: JSON.stringify({ skipped: true }),
      });
      applyOnboardingBanner(res);
    } catch {
      // ignore transient error when dismissing
    }
  }

  async function finishOnboarding() {
    try {
      if (state.config) {
        const cfg = JSON.parse(JSON.stringify(state.config));
        if ($("#ob-watched-dirs")) {
          cfg.watched_dirs = linesToArr($("#ob-watched-dirs").value);
        }
        if ($("#ob-auto-start")) {
          cfg.server.auto_start = $("#ob-auto-start").checked;
        }
        const saved = await api("/api/config", { method: "PUT", body: JSON.stringify(cfg) });
        state.config = saved.config;
        populateConfigForm(saved.config);
      }
      const res = await api("/api/onboarding", {
        method: "POST",
        body: JSON.stringify({ completed: true, skipped: false }),
      });
      applyOnboardingBanner(res);
      closeOnboardingWizard();
      toast("新手引导已完成", "success");
    } catch (err) {
      toast(`保存引导设置失败: ${err.message}`, "error");
    }
  }

  async function checkOnboardingOnBoot() {
    if (onboardingAutoChecked) return;
    onboardingAutoChecked = true;
    try {
      const ob = await api("/api/onboarding");
      applyOnboardingBanner(ob);
      if (ob?.should_show_wizard) {
        openOnboardingWizard(1);
      }
    } catch {
      // ignore if offline during startup
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    const today = todayStr();
    $("#dash-date").value = today;
    $("#wc-date").value = today;
    $("#tl-date").value = today;
    $("#rep-date").value = today;
    bindEvents();
    loadDashboard();
    checkOnboardingOnBoot();
    startAutoRefreshLoop();
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible" && ($("#dash-date")?.value || todayStr()) === todayStr()) {
        syncLiveDurationFromServer();
      }
    });
  });
})();
