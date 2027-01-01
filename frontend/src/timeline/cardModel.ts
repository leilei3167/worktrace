import type { CardSourceRef, WorkCard } from './types'

export const CATEGORY_LABELS: Record<string, string> = {
  coding: '研发/编码',
  communication: '沟通协作',
  docs: '文档',
  writing: '文档撰写',
  meeting: '会议',
  ops: '运维/发布',
  other: '其他',
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {}
}

function firstText(item: Record<string, unknown>, keys: string[]): string {
  for (const key of keys) {
    const value = item[key]
    if (typeof value === 'string' && value.trim()) return value
  }
  return ''
}

export function normalizeKeyOutputs(raw: unknown): string[] {
  if (Array.isArray(raw)) {
    return raw.map((entry) => String(entry ?? '').trim()).filter(Boolean)
  }
  if (typeof raw !== 'string' || !raw.trim()) return []
  const trimmed = raw.trim()
  if (trimmed.startsWith('[')) {
    try {
      const parsed: unknown = JSON.parse(trimmed)
      if (Array.isArray(parsed)) {
        return parsed.map((entry) => String(entry ?? '').trim()).filter(Boolean)
      }
    } catch {
      // 不是合法 JSON，按行拆分
    }
  }
  return trimmed
    .split(/\r?\n/)
    .map((line) => line.replace(/^[-*•]\s*/, '').trim())
    .filter(Boolean)
}

export function isManualCard(card: WorkCard): boolean {
  return Boolean(card.is_manual || card.generated_by === 'manual')
}

function extractHHMM(value: unknown): string {
  const match = String(value ?? '').match(/(\d{2}:\d{2})/)
  return match ? match[1] : ''
}

export function cardTimeLabel(card: WorkCard): string {
  const point = String(card.time_point ?? '').trim()
  if (point) return point
  return (
    extractHHMM(card.end_time) ||
    extractHHMM(card.start_time) ||
    extractHHMM(card.created_at) ||
    '--:--'
  )
}

export function categoryLabel(raw: string | undefined): string {
  const key = String(raw ?? '').trim().toLowerCase()
  if (!key) return ''
  return CATEGORY_LABELS[key] || key
}

export function cardSearchText(card: WorkCard): string {
  return [
    card.title,
    card.summary,
    card.project,
    card.category,
    categoryLabel(card.category),
    normalizeKeyOutputs(card.key_outputs).join(' '),
  ]
    .filter(Boolean)
    .join(' ')
    .toLowerCase()
}

export interface CardFilter {
  query?: string
  category?: string
}

export function filterCards(cards: WorkCard[], filter: CardFilter): WorkCard[] {
  const query = String(filter.query ?? '').trim().toLowerCase()
  const category = String(filter.category ?? '').trim().toLowerCase()
  return cards.filter((card) => {
    if (category && String(card.category ?? '').toLowerCase() !== category) return false
    if (!query) return true
    return cardSearchText(card).includes(query)
  })
}

export function cardText(card: WorkCard): string {
  const parts: string[] = []
  if (card.title) parts.push(String(card.title))
  if (card.summary) parts.push(String(card.summary))
  const outputs = normalizeKeyOutputs(card.key_outputs)
  if (outputs.length) parts.push(`关键产出:\n${outputs.map((item) => `- ${item}`).join('\n')}`)
  return parts.join('\n\n')
}

export function normalizeSourceRefs(raw: unknown): CardSourceRef[] {
  const list = Array.isArray(raw) ? raw : []
  const refs: CardSourceRef[] = []
  for (const entry of list) {
    const record = asRecord(entry)
    const source = String(record.source ?? '').trim()
    const id = record.id
    if (!source || id === undefined || id === null || String(id).trim() === '') continue
    refs.push({ source, id: id as number | string })
  }
  return refs
}

export interface DetailSection {
  heading: string
  text: string
}

export function detailSections(
  item: Record<string, unknown> | null | undefined,
  source = '',
): DetailSection[] {
  if (!item) return []
  const sections: DetailSection[] = []
  const meta = asRecord(item.meta)
  const turns = Array.isArray(item.turns) ? item.turns.map(asRecord) : []

  for (const turn of turns) {
    const stamp = String(turn.timestamp ?? '').slice(0, 19).replace('T', ' ')
    const heading = `轮次 #${turn.turn_index ?? ''}${stamp ? ` · ${stamp}` : ''}`
    const text = [
      String(turn.user_prompt ?? ''),
      turn.assistant_reply ? `助手：${String(turn.assistant_reply)}` : '',
    ]
      .filter((part) => part.trim())
      .join('\n\n')
    if (text) sections.push({ heading, text })
  }

  const kind = String(source || item.source_type || item.source || '').toLowerCase()
  if (!sections.length && kind === 'ai_turn') {
    const prompt = String(item.user_prompt ?? meta.user_prompt ?? '')
    const reply = String(item.assistant_reply ?? meta.assistant_reply ?? '')
    if (prompt.trim()) sections.push({ heading: '用户提问', text: prompt })
    if (reply.trim()) sections.push({ heading: '助手答复', text: reply })
  }

  if (!sections.length) {
    const main = firstText(item, [
      'full_detail',
      'full_text',
      'body',
      'detail',
      'summary_text',
      'summary',
      'content',
    ])
    const fallback = firstText(item, ['window_title', 'peer_or_channel', 'url', 'title'])
    const text = main || fallback
    if (text.trim()) sections.push({ heading: '', text })
  }

  const outputs = normalizeKeyOutputs(item.key_outputs)
  if (outputs.length) {
    sections.push({ heading: '关键产出', text: outputs.map((entry) => `- ${entry}`).join('\n') })
  }
  return sections
}

export function detailExtraText(
  item: Record<string, unknown> | null | undefined,
  cardSummary = '',
): string {
  if (!item) return ''
  const main = firstText(item, ['full_detail', 'full_text', 'body', 'detail']).trim()
  if (!main) return ''
  return main === cardSummary.trim() ? '' : main
}

export function nowHHMM(now: Date = new Date()): string {
  const hours = String(now.getHours()).padStart(2, '0')
  const minutes = String(now.getMinutes()).padStart(2, '0')
  return `${hours}:${minutes}`
}

const SOURCE_LABELS: Record<string, string> = {
  ai_turn: 'AI 对话',
  ai_session: 'AI 会话',
  window: '窗口活动',
  screen_ocr: '屏幕文字',
  input_buffer: '输入记录',
  im_activity: '沟通记录',
  git_file: '代码与文件',
  work_card: '工作卡片',
}

export function sourceLabel(source: string): string {
  const key = String(source ?? '').trim().toLowerCase()
  return SOURCE_LABELS[key] || key
}

export function formatTimestamp(value: unknown): string {
  const text = String(value ?? '').trim()
  if (!text) return ''
  return text.replace('T', ' ').slice(0, 16)
}
