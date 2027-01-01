import { vi } from 'vitest'
import type { AppConfig } from './types'

export function makeConfig(): AppConfig {
  return {
    collectors: {
      window: { enabled: true, poll_interval_sec: 2, afk_threshold_sec: 180, heartbeat_gap_sec: 30 },
      uia_semantic: { enabled: true, poll_interval_sec: 5, max_depth: 4, max_nodes: 80 },
      ram_ocr: { enabled: false, poll_interval_sec: 10, min_dhash_distance: 6, fallback_only: true },
      keyboard_buffer: { enabled: true, idle_flush_sec: 4, max_buffer_chars: 500, capture_raw_keys: false },
      clipboard: { enabled: true, poll_interval_sec: 1.5, max_length: 4000 },
      feishu_local: { enabled: true, poll_interval_sec: 3 },
      feishu_openapi: { enabled: false, poll_interval_min: 15 },
      imap_mail: { enabled: false, poll_interval_min: 15 },
      git_commits: { enabled: true, poll_interval_min: 10, author_filter: '', auto_discover_common_dirs: true },
      workspace_files: { enabled: true, debounce_sec: 3 },
      ai_agents: {
        enabled: true,
        poll_interval_sec: 30,
        agy: true,
        dsh: true,
        codex: true,
        claude: true,
        pi: true,
        auto_discover: true,
        auto_discover_exclude: [],
        custom_paths: [],
        custom_sources: [],
      },
    },
    privacy: {
      blacklisted_processes: ['1password.exe'],
      blacklisted_title_keywords: [],
      blacklisted_domains: [],
      redaction_rules: [],
      raw_retention_days: 30,
      enable_password_guard: true,
    },
    watched_dirs: [],
    feishu_openapi: { app_id: '', app_secret: '', user_access_token: '', sync_chats: true, sync_mail: true },
    imap: { host: '', port: 993, use_ssl: true, username: '', password: '', mailbox: 'INBOX' },
    llm: {
      enabled: false,
      base_url: 'https://api.openai.com/v1',
      api_key: '',
      model: 'gpt-4o-mini',
      schedule_interval_min: 60,
      custom_prompt: '',
      assist_extraction: true,
      use_multimodal: true,
      extraction_interval_min: 15,
      min_events_to_trigger: 20,
      min_trigger_interval_min: 10,
      max_stale_interval_min: 45,
      report_prompt: '',
      weekly_report_prompt: '',
      im_card_policy: 'participated_only',
      auto_daily_report_enabled: true,
      auto_daily_report_time: '20:00',
    },
    user_profile: { display_name: '', aliases: [] },
    server: { host: '127.0.0.1', port: 18765, auto_start: false },
    update: { enabled: true, repo: 'leilei3167/worktrace', check_interval_hours: 6, download_proxy_prefix: '' },
  }
}

export function makeStatus(overrides: Record<string, unknown> = {}) {
  return {
    version: '0.3.0',
    llm_configured: false,
    llm_auto_trigger: {
      enabled: false,
      new_events_since_last: 0,
      min_events_to_trigger: 20,
      seconds_since_last: 0,
      min_interval_sec: 600,
      cooldown_remaining_sec: 0,
      last_triggered_at: '',
      signal_score: 0,
      score_threshold: 80,
      trigger_reason: 'disabled',
      effective_interval_sec: 600,
      empty_streak: 0,
    },
    update: {
      state: 'idle',
      current_version: '0.3.0',
      latest_version: '',
      has_update: false,
      can_self_update: true,
      progress_pct: 0,
    },
    ...overrides,
  }
}

export function makeUpdateStatus(overrides: Record<string, unknown> = {}) {
  return {
    state: 'idle',
    enabled: true,
    repo: 'leilei3167/worktrace',
    current_version: '0.3.0',
    latest_version: '',
    target_version: '',
    has_update: false,
    can_self_update: true,
    install_dir: null,
    release_url: '',
    release_notes: '',
    published_at: '',
    asset_name: '',
    asset_url: '',
    checksum_url: '',
    downloaded_bytes: 0,
    total_bytes: 0,
    progress_pct: 0,
    staged_app_dir: null,
    last_checked_at: '',
    last_error: '',
    busy_tasks: [],
    ...overrides,
  }
}

type Route = (body: unknown, url: string, init?: RequestInit) => unknown | Promise<unknown>

export interface FakeServer {
  calls: { method: string; url: string; body: unknown }[]
  routes: Record<string, Route>
}

function jsonResponse(data: unknown, ok = true): Response {
  // SAFETY: the component only reads ok/status/json(); the cast gives fetch's Response
  // shape to a minimal stub without a full Response implementation in jsdom.
  return {
    ok,
    status: ok ? 200 : 500,
    json: async () => data,
    text: async () => JSON.stringify(data),
  } as unknown as Response
}

export function installFakeServer(routes: Record<string, Route>): FakeServer {
  const server: FakeServer = { calls: [], routes: {} }
  for (const [key, handler] of Object.entries(routes)) {
    const [method, ...rest] = key.split(' ')
    server.routes[`${method.toUpperCase()} ${rest.join(' ')}`] = handler
  }
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : String(input)
    const method = (init?.method || 'GET').toUpperCase()
    let body: unknown = undefined
    if (typeof init?.body === 'string' && init.body.trim()) {
      try {
        body = JSON.parse(init.body)
      } catch {
        body = init.body
      }
    }
    server.calls.push({ method, url, body })
    const handler = server.routes[`${method} ${url}`] ?? server.routes[`${method} ${url.split('?')[0]}`]
    if (!handler) {
      return jsonResponse({ detail: `no route ${method} ${url}` }, false)
    }
    const data = await handler(body, url, init)
    return jsonResponse(data)
  })
  vi.stubGlobal('fetch', fetchMock)
  return server
}

export function callsTo(server: FakeServer, method: string, url: string) {
  return server.calls.filter((c) => c.method === method.toUpperCase() && c.url.split('?')[0] === url)
}
