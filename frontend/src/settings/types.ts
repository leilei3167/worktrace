// Data shapes mirrored from worktrace/config.py (pydantic AppConfig).
// Every field the server persists is listed here so a settings round-trip never
// drops values this page does not edit.

export interface WindowCollectorConfig {
  enabled: boolean
  poll_interval_sec: number
  afk_threshold_sec: number
  heartbeat_gap_sec: number
}

export interface UiaSemanticCollectorConfig {
  enabled: boolean
  poll_interval_sec: number
  max_depth: number
  max_nodes: number
}

export interface RamOcrCollectorConfig {
  enabled: boolean
  poll_interval_sec: number
  min_dhash_distance: number
  fallback_only: boolean
}

export interface KeyboardBufferCollectorConfig {
  enabled: boolean
  idle_flush_sec: number
  max_buffer_chars: number
  capture_raw_keys: boolean
}

export interface ClipboardCollectorConfig {
  enabled: boolean
  poll_interval_sec: number
  max_length: number
}

export interface FeishuLocalCollectorConfig {
  enabled: boolean
  poll_interval_sec: number
}

export interface FeishuOpenApiCollectorConfig {
  enabled: boolean
  poll_interval_min: number
}

export interface ImapMailCollectorConfig {
  enabled: boolean
  poll_interval_min: number
}

export interface GitCommitsCollectorConfig {
  enabled: boolean
  poll_interval_min: number
  author_filter: string
  auto_discover_common_dirs: boolean
}

export interface WorkspaceFilesCollectorConfig {
  enabled: boolean
  debounce_sec: number
}

export interface CustomAgentFieldMap {
  messages_path: string
  role_path: string
  content_path: string
  user_prompt_path: string
  assistant_reply_path: string
  timestamp_path: string
  workspace_path: string
  model_path: string
  session_id_path: string
  title_path: string
  user_roles: string[]
  assistant_roles: string[]
}

export interface CustomAgentSource {
  id: string
  name: string
  enabled: boolean
  parser: string
  paths: string[]
  include_globs: string[]
  exclude_globs: string[]
  max_file_size_mb: number
  field_map: CustomAgentFieldMap
}

export interface AiAgentsCollectorConfig {
  enabled: boolean
  poll_interval_sec: number
  agy: boolean
  dsh: boolean
  codex: boolean
  claude: boolean
  pi: boolean
  auto_discover: boolean
  auto_discover_exclude: string[]
  custom_paths: string[]
  custom_sources: CustomAgentSource[]
}

export interface CollectorsConfig {
  window: WindowCollectorConfig
  uia_semantic: UiaSemanticCollectorConfig
  ram_ocr: RamOcrCollectorConfig
  keyboard_buffer: KeyboardBufferCollectorConfig
  clipboard: ClipboardCollectorConfig
  feishu_local: FeishuLocalCollectorConfig
  feishu_openapi: FeishuOpenApiCollectorConfig
  imap_mail: ImapMailCollectorConfig
  git_commits: GitCommitsCollectorConfig
  workspace_files: WorkspaceFilesCollectorConfig
  ai_agents: AiAgentsCollectorConfig
}

export interface RedactionRule {
  name: string
  pattern: string
  replacement: string
  enabled: boolean
}

export interface PrivacyConfig {
  blacklisted_processes: string[]
  blacklisted_title_keywords: string[]
  blacklisted_domains: string[]
  redaction_rules: RedactionRule[]
  raw_retention_days: number
  enable_password_guard: boolean
}

export interface FeishuOpenApiConfig {
  app_id: string
  app_secret: string
  user_access_token: string
  sync_chats: boolean
  sync_mail: boolean
}

export interface ImapConfig {
  host: string
  port: number
  use_ssl: boolean
  username: string
  password: string
  mailbox: string
}

export interface LlmConfig {
  enabled: boolean
  base_url: string
  api_key: string
  model: string
  schedule_interval_min: number
  custom_prompt: string
  assist_extraction: boolean
  use_multimodal: boolean
  extraction_interval_min: number
  min_events_to_trigger: number
  min_trigger_interval_min: number
  max_stale_interval_min: number
  report_prompt: string
  weekly_report_prompt: string
  im_card_policy: string
  auto_daily_report_enabled: boolean
  auto_daily_report_time: string
}

export interface UserProfileConfig {
  display_name: string
  aliases: string[]
}

export interface ServerConfig {
  host: string
  port: number
  auto_start: boolean
}

export interface UpdateConfig {
  enabled: boolean
  repo: string
  check_interval_hours: number
  download_proxy_prefix: string
}

export interface AppConfig {
  collectors: CollectorsConfig
  privacy: PrivacyConfig
  watched_dirs: string[]
  feishu_openapi: FeishuOpenApiConfig
  imap: ImapConfig
  llm: LlmConfig
  user_profile: UserProfileConfig
  server: ServerConfig
  update: UpdateConfig
}

export interface LlmAutoTrigger {
  enabled: boolean
  new_events_since_last: number
  min_events_to_trigger: number
  seconds_since_last: number
  min_interval_sec: number
  cooldown_remaining_sec: number
  last_triggered_at: string
  signal_score: number
  score_threshold: number
  trigger_reason: string
  effective_interval_sec: number
  empty_streak: number
}

export interface UpdateBrief {
  state: string
  current_version: string
  latest_version: string
  has_update: boolean
  can_self_update: boolean
  progress_pct: number
}

export interface StatusInfo {
  version: string
  llm_configured: boolean
  llm_auto_trigger: LlmAutoTrigger
  update: UpdateBrief
}

export interface UpdateStatus {
  state: string
  enabled: boolean
  current_version: string
  latest_version: string
  target_version: string
  has_update: boolean
  can_self_update: boolean
  release_url: string
  release_notes: string
  last_checked_at: string
  last_error: string
  progress_pct: number
  busy_tasks: { name?: string; label?: string }[]
}

export interface AutostartStatus {
  status: string
  enabled: boolean
  can_auto_repair: boolean
  message: string
}

export interface McpSnippetEntry {
  label?: string
  streamable_http?: Record<string, unknown>
  stdio?: Record<string, unknown>
}

export interface McpSnippets {
  auto_setup_available?: boolean
  http_url: string
  stdio_command: string
  clients: Record<string, McpSnippetEntry>
  lark_mcp: { description: string; config: Record<string, unknown> }
}

export interface AiToolInfo {
  id: string
  name: string
  builtin: boolean
  enabled: boolean
  parser: string
}

export interface DiscoveredSource {
  id: string
  root_dir?: string
  file_count?: number
  excluded?: boolean
}

export interface AiToolsInfo {
  tools: AiToolInfo[]
  discovered: DiscoveredSource[]
}

export interface GitDefaults {
  detected_author: string
  detected_email: string
  suggested_dirs: string[]
  detected_repos: string[]
}

export interface SetupItem {
  client: string
  path?: string
  backup_path?: string
  status?: string
  error?: string
  reason?: string
}

export interface McpSetupResult {
  ok: boolean
  transport: string
  configured: SetupItem[]
  skipped: SetupItem[]
  errors: SetupItem[]
}

export interface AiSourcePreview {
  ok: boolean
  tool_id: string
  files_matched: number
  detected_formats: string[]
  sessions_found: number
  turns_found: number
  sample_titles: string[]
  errors: string[]
}

export interface OnboardingState {
  completed: boolean
  skipped: boolean
  banner_dismissed: boolean
  llm_configured: boolean
  should_show_wizard: boolean
  show_llm_banner: boolean
}

export interface LlmTestResult {
  ok: boolean
  model?: string
  message?: string
  error?: string
}

export function cloneConfig(cfg: AppConfig): AppConfig {
  return structuredClone(cfg)
}

export function linesToArr(value: string): string[] {
  return value
    .split(/\r?\n/)
    .map((s) => s.trim())
    .filter(Boolean)
}

export function formatVersion(ver: string | undefined | null): string {
  const s = String(ver || '').trim()
  if (!s) return ''
  return s.startsWith('v') ? s : `v${s}`
}

export function normalizeSlug(raw: string): string {
  const slug = String(raw || '')
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, '-')
    .replace(/-{2,}/g, '-')
    .replace(/^[-_]+|[-_]+$/g, '')
    .slice(0, 40)
  return slug || 'custom'
}
