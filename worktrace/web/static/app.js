(() => {
  "use strict";

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  const state = {
    tab: "dashboard",
    tlGranularity: "session",
    repType: "daily",
    mcpMode: "streamable_http",
    mcpSnippets: null,
    config: null,
    paused: false,
  };

  function todayStr() {
    const d = new Date();
    const off = d.getTimezoneOffset() * 60000;
    return new Date(d.getTime() - off).toISOString().slice(0, 10);
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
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

  // Theme
  function initTheme() {
    const saved = localStorage.getItem("worktrace-theme") || "dark";
    document.documentElement.setAttribute("data-theme", saved);
    $("#theme-toggle-btn").addEventListener("click", () => {
      const cur = document.documentElement.getAttribute("data-theme") || "dark";
      const next = cur === "dark" ? "light" : "dark";
      document.documentElement.setAttribute("data-theme", next);
      localStorage.setItem("worktrace-theme", next);
    });
  }

  // Navigation
  const TAB_TITLES = {
    dashboard: "工作总览",
    timeline: "时间线与检索",
    "ai-sessions": "AI 对话记录",
    "im-records": "飞书与邮件",
    report: "日报 / 周报预览",
    config: "配置中心与 MCP",
  };

  function switchTab(tab) {
    state.tab = tab;
    $$(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    $$(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tab}`));
    $("#page-title").textContent = TAB_TITLES[tab] || "WorkTrace";

    if (tab === "dashboard") loadDashboard();
    else if (tab === "timeline") loadTimeline();
    else if (tab === "ai-sessions") loadAISessions();
    else if (tab === "im-records") loadIMRecords();
    else if (tab === "report") loadReport();
    else if (tab === "config") {
      loadConfig();
      loadMCPSnippets();
    }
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
  }

  // Tab 1: Dashboard
  async function loadDashboard() {
    const date = $("#dash-date").value || todayStr();
    try {
      const data = await api(`/api/dashboard?date=${encodeURIComponent(date)}`);
      const s = data.summary || {};
      updatePrivacyUI(data.status);

      $("#m-active").textContent = s.total_active_formatted || "0s";
      $("#m-afk").textContent = s.total_afk_formatted || "0s";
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
            return `
              <div class="bar-row">
                <div class="bar-meta">
                  <span>${escapeHtml(a.app_name || a.process_name)}</span>
                  <span class="muted">${escapeHtml(a.duration_formatted || "")}</span>
                </div>
                <div class="bar-track"><div class="bar-fill" style="width:${pct}%"></div></div>
              </div>`;
          })
          .join("");
      }

      // Work cards
      const cards = data.work_cards || [];
      const cardsEl = $("#dash-work-cards");
      if (!cards.length) {
        cardsEl.innerHTML = `<div class="empty-state">暂无工作卡片，可点击右上角「生成今日工作卡片」</div>`;
      } else {
        cardsEl.innerHTML = cards
          .map(
            (c) => `
            <div class="timeline-item">
              <div class="timeline-head">
                <span class="source-pill">${escapeHtml(c.category || "other")}</span>
                <span>${escapeHtml(c.start_time || "")}${c.end_time ? " - " + escapeHtml(c.end_time) : ""}</span>
                ${c.project ? `<span>· ${escapeHtml(c.project)}</span>` : ""}
              </div>
              <div class="timeline-title">${escapeHtml(c.title)}</div>
              <div class="timeline-detail">${escapeHtml(c.summary)}</div>
            </div>`
          )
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
          return `
            <div class="health-badge" title="${escapeHtml(c.last_error || "")}">
              <span>${escapeHtml(c.name)}</span>
              <span class="badge-tag ${cls}">${label}</span>
            </div>`;
        })
        .join("");
    } catch (err) {
      toast(`加载总览失败: ${err.message}`, "error");
    }
  }

  // Tab 2: Timeline & Search
  async function loadTimeline() {
    const date = $("#tl-date").value || todayStr();
    try {
      const data = await api(
        `/api/timeline?date=${encodeURIComponent(date)}&granularity=${encodeURIComponent(state.tlGranularity)}`
      );
      $("#tl-panel-title").textContent = `${date} 工作时间线`;
      $("#tl-count").textContent = `${data.count || 0} 条`;
      renderTimelineItems(data.items || []);
    } catch (err) {
      toast(`加载时间线失败: ${err.message}`, "error");
    }
  }

  async function runSearch() {
    const q = $("#search-query").value.trim();
    if (!q) return loadTimeline();
    const sources = $$("#search-sources input:checked").map((el) => el.value);
    const params = new URLSearchParams({ q, limit: "60" });
    if (sources.length) params.set("sources", sources.join(","));
    try {
      const data = await api(`/api/search?${params.toString()}`);
      $("#tl-panel-title").textContent = `检索结果: "${q}"`;
      $("#tl-count").textContent = `${data.count || 0} 条`;
      const list = $("#tl-list");
      const items = data.results || [];
      if (!items.length) {
        list.innerHTML = `<div class="empty-state">未找到匹配「${escapeHtml(q)}」的记录</div>`;
        return;
      }
      list.innerHTML = items
        .map(
          (r) => `
          <div class="timeline-item">
            <div class="timeline-head">
              <span class="source-pill">${escapeHtml(r.source_type || r.source || "record")}</span>
              <span>${escapeHtml(r.timestamp || "")}</span>
            </div>
            <div class="timeline-title">${escapeHtml(r.title || "(无标题)")}</div>
            <div class="timeline-detail">${escapeHtml(r.snippet || r.content || "")}</div>
          </div>`
        )
        .join("");
    } catch (err) {
      toast(`检索失败: ${err.message}`, "error");
    }
  }

  function renderTimelineItems(items) {
    const list = $("#tl-list");
    if (!items.length) {
      list.innerHTML = `<div class="empty-state">该日期暂无时间线记录</div>`;
      return;
    }
    list.innerHTML = items
      .map(
        (it) => `
        <div class="timeline-item">
          <div class="timeline-head">
            <span class="source-pill">${escapeHtml(it.type || it.source || "event")}</span>
            <span>${escapeHtml((it.timestamp || it.started_at || "").slice(0, 19).replace("T", " "))}</span>
            ${it.duration_formatted ? `<span>· ${escapeHtml(it.duration_formatted)}</span>` : ""}
          </div>
          <div class="timeline-title">${escapeHtml(it.title || it.summary || "")}</div>
          ${it.detail ? `<div class="timeline-detail">${escapeHtml(it.detail)}</div>` : ""}
        </div>`
      )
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
        .map(
          (r) => `
          <div class="card">
            <div class="card-body">
              <div class="timeline-head">
                <span class="source-pill">${escapeHtml(r.platform)} / ${escapeHtml(r.category)}</span>
                <strong>${escapeHtml(r.peer_or_channel || "未知对象")}</strong>
                ${r.direction ? `<span>· ${escapeHtml(r.direction)}</span>` : ""}
                <span>· ${escapeHtml((r.timestamp || "").slice(0, 19).replace("T", " "))}</span>
              </div>
              <div class="timeline-detail">${escapeHtml(r.summary || r.content || "")}</div>
            </div>
          </div>`
        )
        .join("");
    } catch (err) {
      toast(`加载飞书/邮件记录失败: ${err.message}`, "error");
    }
  }

  // Tab 5: Report
  async function loadReport() {
    const date = $("#rep-date").value || todayStr();
    const style = $("#rep-style").value;
    try {
      const data = await api(
        `/api/report?report_type=${encodeURIComponent(state.repType)}&date=${encodeURIComponent(date)}&style=${encodeURIComponent(style)}`
      );
      const md = data.markdown_draft || "";
      $("#rep-markdown").value = md;
      $("#rep-preview").textContent = md;
    } catch (err) {
      toast(`生成报告失败: ${err.message}`, "error");
    }
  }

  // Tab 6: Config & MCP
  function linesToArr(val) {
    return val
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean);
  }

  async function loadConfig() {
    try {
      const cfg = await api("/api/config");
      state.config = cfg;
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

      $("#cfg-win-poll").value = c.window.poll_interval_sec;
      $("#cfg-win-afk").value = c.window.afk_threshold_sec;
      $("#cfg-ocr-poll").value = c.ram_ocr.poll_interval_sec;
      $("#cfg-kbd-idle").value = c.keyboard_buffer.idle_flush_sec;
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
      $("#cfg-ai-custom-paths").value = (c.ai_agents.custom_paths || []).join("\n");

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

      $("#cfg-llm-enabled").checked = Boolean(cfg.llm.enabled);
      $("#cfg-llm-url").value = cfg.llm.base_url || "";
      $("#cfg-llm-model").value = cfg.llm.model || "";
      $("#cfg-llm-key").value = cfg.llm.api_key || "";
      $("#cfg-llm-interval").value = cfg.llm.schedule_interval_min;
      $("#cfg-llm-prompt").value = cfg.llm.custom_prompt || "";
    } catch (err) {
      toast(`加载配置失败: ${err.message}`, "error");
    }
  }

  async function saveConfig() {
    if (!state.config) return;
    let redactionRules = [];
    try {
      const raw = $("#cfg-priv-redaction").value.trim();
      redactionRules = raw ? JSON.parse(raw) : [];
    } catch {
      toast("正则脱敏规则 JSON 格式有误", "error");
      return;
    }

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
    c.ai_agents.custom_paths = linesToArr($("#cfg-ai-custom-paths").value);

    c.window.poll_interval_sec = Number($("#cfg-win-poll").value || 2);
    c.window.afk_threshold_sec = Number($("#cfg-win-afk").value || 180);
    c.ram_ocr.poll_interval_sec = Number($("#cfg-ocr-poll").value || 10);
    c.keyboard_buffer.idle_flush_sec = Number($("#cfg-kbd-idle").value || 4);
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

    cfg.llm.enabled = $("#cfg-llm-enabled").checked;
    cfg.llm.base_url = $("#cfg-llm-url").value.trim();
    cfg.llm.model = $("#cfg-llm-model").value.trim();
    cfg.llm.api_key = $("#cfg-llm-key").value;
    cfg.llm.schedule_interval_min = Number($("#cfg-llm-interval").value || 60);
    cfg.llm.custom_prompt = $("#cfg-llm-prompt").value;

    try {
      const res = await api("/api/config", { method: "PUT", body: JSON.stringify(cfg) });
      state.config = res.config;
      toast("配置已保存并热重载生效", "success");
      loadMCPSnippets();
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

    $("#btn-gen-cards").addEventListener("click", async () => {
      const date = $("#dash-date").value || todayStr();
      const res = await api("/api/llm/generate-cards", {
        method: "POST",
        body: JSON.stringify({ date }),
      });
      if (res.ok) {
        toast(`已生成 ${res.cards_created} 张工作卡片`, "success");
        loadDashboard();
      } else {
        toast(res.message || res.error || "LLM 未启用或生成失败", "error");
      }
    });

    // Dashboard
    $("#btn-dash-refresh").addEventListener("click", loadDashboard);
    $("#dash-date").addEventListener("change", loadDashboard);

    // Timeline & Search
    $$("#tl-granularity .seg-btn").forEach((b) =>
      b.addEventListener("click", () => {
        $$("#tl-granularity .seg-btn").forEach((x) => x.classList.remove("active"));
        b.classList.add("active");
        state.tlGranularity = b.dataset.val;
        loadTimeline();
      })
    );
    $("#tl-date").addEventListener("change", loadTimeline);
    $("#btn-search").addEventListener("click", runSearch);
    $("#search-query").addEventListener("keydown", (e) => {
      if (e.key === "Enter") runSearch();
    });
    $("#btn-clear-search").addEventListener("click", () => {
      $("#search-query").value = "";
      $$("#search-sources input").forEach((el) => (el.checked = false));
      loadTimeline();
    });

    // AI & IM
    $("#btn-ai-search").addEventListener("click", loadAISessions);
    $("#btn-im-search").addEventListener("click", loadIMRecords);

    // Report
    $$("#rep-type .seg-btn").forEach((b) =>
      b.addEventListener("click", () => {
        $$("#rep-type .seg-btn").forEach((x) => x.classList.remove("active"));
        b.classList.add("active");
        state.repType = b.dataset.val;
        loadReport();
      })
    );
    $("#btn-rep-generate").addEventListener("click", loadReport);
    $("#rep-markdown").addEventListener("input", () => {
      $("#rep-preview").textContent = $("#rep-markdown").value;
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

    // Config & MCP
    $("#btn-save-config").addEventListener("click", saveConfig);
    $("#btn-llm-test").addEventListener("click", async () => {
      const res = await api("/api/llm/test", { method: "POST" });
      toast(
        res.ok ? `LLM 连接成功 (${res.model})` : `连接失败: ${res.message || res.error}`,
        res.ok ? "success" : "error"
      );
    });
    $("#btn-llm-gen").addEventListener("click", () => $("#btn-gen-cards").click());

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
  }

  document.addEventListener("DOMContentLoaded", () => {
    const today = todayStr();
    $("#dash-date").value = today;
    $("#tl-date").value = today;
    $("#rep-date").value = today;
    initTheme();
    bindEvents();
    loadDashboard();
  });
})();
