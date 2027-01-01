export type Granularity = 'session' | 'raw'

export interface TimelineItem {
  id?: number | string
  source?: string
  source_type?: string
  timestamp?: string
  started_at?: string
  updated_at?: string
  title?: string
  summary?: string
  detail?: string
  full_detail?: string
  duration_formatted?: string
  project?: string
  meta?: Record<string, unknown>
}

export interface SearchResult {
  source_type?: string
  source_id?: number | string
  id?: number | string
  timestamp?: string
  title?: string
  body?: string
  snippet?: string
  content?: string
  metadata?: Record<string, unknown>
}

export interface AiTurn {
  id?: number
  turn_index?: number
  timestamp?: string
  user_prompt?: string
  assistant_reply?: string
  model?: string
}

export interface AiSession {
  id: number | string
  tool?: string
  title?: string
  workspace_path?: string
  started_at?: string
  updated_at?: string
  turn_count?: number
  turns?: AiTurn[]
}

export interface ImRecord {
  id?: number | string
  platform?: string
  category?: string
  peer_or_channel?: string
  direction?: string
  timestamp?: string
  summary_text?: string
  summary?: string
  content?: string
}

export interface DetailItem extends TimelineItem, SearchResult {
  turns?: AiTurn[]
  key_outputs?: string[] | string
  summary_text?: string
  tool?: string
  model?: string
  turn_index?: number
  session_title?: string
  workspace_path?: string
  end_time?: string
  duration_sec?: number
  process_name?: string
  app_name?: string
  platform?: string
  category?: string
  peer_or_channel?: string
  url?: string
  user_prompt?: string
  assistant_reply?: string
  full_prompt?: string
  full_reply?: string
  full_text?: string
}

export interface DetailTarget {
  source: string
  id: number | string
  item: DetailItem
}

export class ApiError extends Error {
  status: number

  constructor(status: number) {
    super(`请求失败（${status}）`)
    this.status = status
  }
}

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json' },
    ...init,
  })
  if (!res.ok) {
    throw new ApiError(res.status)
  }
  return (await res.json()) as T
}

function withParams(path: string, params: Record<string, string>): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value) search.set(key, value)
  }
  const qs = search.toString()
  return qs ? `${path}?${qs}` : path
}

export async function fetchTimeline(opts: {
  date: string
  granularity: Granularity
  sources: string[]
}): Promise<{ count: number; items: TimelineItem[] }> {
  const url = withParams('/api/timeline', {
    date: opts.date,
    granularity: opts.granularity,
    sources: opts.sources.join(','),
  })
  const data = await request<{ count?: number; items?: TimelineItem[] }>(url)
  return { count: data.count ?? (data.items || []).length, items: data.items || [] }
}

export async function fetchSearch(opts: {
  q: string
  sources: string[]
  limit?: number
}): Promise<{ count: number; results: SearchResult[] }> {
  const url = withParams('/api/search', {
    q: opts.q,
    limit: String(opts.limit ?? 60),
    sources: opts.sources.join(','),
  })
  const data = await request<{ count?: number; results?: SearchResult[] }>(url)
  return { count: data.count ?? (data.results || []).length, results: data.results || [] }
}

export async function fetchAiSessions(opts: {
  tool?: string
  startDate?: string
  endDate?: string
  q?: string
  limit?: number
}): Promise<{ count: number; sessions: AiSession[] }> {
  const url = withParams('/api/ai-sessions', {
    limit: String(opts.limit ?? 30),
    tool: opts.tool || '',
    start_date: opts.startDate || '',
    end_date: opts.endDate || '',
    q: opts.q || '',
  })
  const data = await request<{ count?: number; sessions?: AiSession[] }>(url)
  return { count: data.count ?? (data.sessions || []).length, sessions: data.sessions || [] }
}

export async function fetchImRecords(opts: {
  platform?: string
  category?: string
  startDate?: string
  endDate?: string
  q?: string
  limit?: number
}): Promise<{ count: number; records: ImRecord[] }> {
  const url = withParams('/api/im-records', {
    limit: String(opts.limit ?? 50),
    platform: opts.platform || '',
    category: opts.category || '',
    start_date: opts.startDate || '',
    end_date: opts.endDate || '',
    q: opts.q || '',
  })
  const data = await request<{ count?: number; records?: ImRecord[] }>(url)
  return { count: data.count ?? (data.records || []).length, records: data.records || [] }
}

export async function fetchItemDetail(
  source: string,
  id: number | string,
): Promise<DetailItem | null> {
  const url = withParams('/api/item-detail', { source, id: String(id) })
  const data = await request<{ item?: DetailItem }>(url)
  return data.item ?? null
}

export async function deleteWorkCard(id: number | string): Promise<void> {
  await request<{ ok: boolean }>(`/api/work-cards/${encodeURIComponent(String(id))}`, {
    method: 'DELETE',
  })
}

const SOURCE_LABELS: Record<string, string> = {
  window: '窗口活动',
  window_events: '窗口活动',
  screen_ocr: '屏幕OCR',
  ocr: '屏幕OCR',
  input_buffer: '输入框文本',
  input: '输入框文本',
  clipboard: '剪贴板',
  ai_turn: 'AI 对话',
  ai_session: 'AI 对话',
  ai: 'AI 对话',
  im_activity: '飞书/邮件',
  im: '飞书/邮件',
  feishu: '飞书/邮件',
  git_file: 'Git/文件',
  git_commit: 'Git/文件',
  file_modified: 'Git/文件',
  file_created: 'Git/文件',
  file_deleted: 'Git/文件',
  git: 'Git/文件',
  work_card: '工作卡片',
  card: '工作卡片',
  saved_report: '日报/周报',
  report: '日报/周报',
}

export function sourceLabel(source: string): string {
  return SOURCE_LABELS[source] ?? (source || '记录')
}

export function itemTimestamp(item: TimelineItem & SearchResult): string {
  return String(
    item.timestamp ||
      item.updated_at ||
      item.started_at ||
      (item as { created_at?: string }).created_at ||
      '',
  )
}

export function formatTimestamp(ts: string): string {
  return ts ? ts.slice(0, 19).replace('T', ' ') : ''
}

export function sortNewestFirst<T extends TimelineItem & SearchResult>(items: T[]): T[] {
  return [...items].sort((a, b) =>
    itemTimestamp(b).localeCompare(itemTimestamp(a)),
  )
}

export function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err)
}
