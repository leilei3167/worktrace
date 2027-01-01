import type { PromptPair, ReportStyle, ReportType, SavedReportMeta } from './types'

export interface DraftSnapshot {
  markdown: string
  baseline: string
  activeId: number | null
  activeMeta: SavedReportMeta | null
  reportType: ReportType
  style: ReportStyle
  selectedDate: string
  promptTab: ReportType
  prompts: PromptPair
  promptBaseline: PromptPair
}

const DRAFT_KEY = 'worktrace.reports.draft.v1'

const isReportType = (value: unknown): value is ReportType => value === 'daily' || value === 'weekly'
const isReportStyle = (value: unknown): value is ReportStyle =>
  value === 'concise' || value === 'detailed'

function readPromptPair(value: unknown): PromptPair | null {
  if (!value || typeof value !== 'object') return null
  const raw = value as Record<string, unknown>
  if (typeof raw.daily !== 'string' || typeof raw.weekly !== 'string') return null
  return { daily: raw.daily, weekly: raw.weekly }
}

function readMeta(value: unknown): SavedReportMeta | null {
  if (!value || typeof value !== 'object') return null
  const raw = value as Record<string, unknown>
  if (typeof raw.id !== 'number') return null
  return {
    id: raw.id,
    report_type: isReportType(raw.report_type) ? raw.report_type : 'daily',
    report_date: typeof raw.report_date === 'string' ? raw.report_date : '',
    start_date: typeof raw.start_date === 'string' ? raw.start_date : '',
    end_date: typeof raw.end_date === 'string' ? raw.end_date : '',
    source: typeof raw.source === 'string' ? raw.source : 'manual',
    style: typeof raw.style === 'string' ? raw.style : 'concise',
    preview: typeof raw.preview === 'string' ? raw.preview : undefined,
    updated_at: typeof raw.updated_at === 'string' ? raw.updated_at : undefined,
  }
}

/** 在页面卸载或刷新后恢复未保存的草稿；存档损坏时当作没有草稿。 */
export function loadDraft(): DraftSnapshot | null {
  try {
    const raw = localStorage.getItem(DRAFT_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as Record<string, unknown>
    const prompts = readPromptPair(parsed.prompts)
    const promptBaseline = readPromptPair(parsed.promptBaseline)
    if (!prompts || !promptBaseline) return null
    return {
      markdown: typeof parsed.markdown === 'string' ? parsed.markdown : '',
      baseline: typeof parsed.baseline === 'string' ? parsed.baseline : '',
      activeId: typeof parsed.activeId === 'number' ? parsed.activeId : null,
      activeMeta: readMeta(parsed.activeMeta),
      reportType: isReportType(parsed.reportType) ? parsed.reportType : 'daily',
      style: isReportStyle(parsed.style) ? parsed.style : 'concise',
      selectedDate: typeof parsed.selectedDate === 'string' ? parsed.selectedDate : '',
      promptTab: isReportType(parsed.promptTab) ? parsed.promptTab : 'daily',
      prompts,
      promptBaseline,
    }
  } catch {
    return null
  }
}

export function saveDraft(snapshot: DraftSnapshot): void {
  try {
    localStorage.setItem(DRAFT_KEY, JSON.stringify(snapshot))
  } catch {
    // 存储不可用时仅丢失跨页恢复能力，不影响当前编辑
  }
}

export function clearDraft(): void {
  try {
    localStorage.removeItem(DRAFT_KEY)
  } catch {
    // 存储不可用时没有遗留草稿，忽略即可
  }
}

export function isDraftDirty(snapshot: Pick<DraftSnapshot, 'markdown' | 'baseline' | 'prompts' | 'promptBaseline'>): boolean {
  return (
    snapshot.markdown !== snapshot.baseline ||
    snapshot.prompts.daily !== snapshot.promptBaseline.daily ||
    snapshot.prompts.weekly !== snapshot.promptBaseline.weekly
  )
}
