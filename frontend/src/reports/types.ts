export type ReportType = 'daily' | 'weekly'
export type ReportStyle = 'concise' | 'detailed'

export interface SavedReportMeta {
  id: number
  report_type: ReportType
  report_date: string
  start_date: string
  end_date: string
  source: string
  style: string
  model?: string
  updated_at?: string
  preview?: string
}

export interface SavedReportDetail extends SavedReportMeta {
  markdown: string
}

export interface CalendarPayload {
  month: string
  days: Record<string, SavedReportMeta[]>
}

export interface ReportContextPayload {
  llm_configured?: boolean
  report_prompt?: string
  weekly_report_prompt?: string
}

export interface StatusPayload {
  llm_configured?: boolean
  report_prompt?: string
  weekly_report_prompt?: string
}

export interface LlmConfig {
  report_prompt?: string
  weekly_report_prompt?: string
  [key: string]: unknown
}

export interface AppConfigPayload {
  llm?: LlmConfig
  [key: string]: unknown
}

export interface StreamEvent {
  type?: string
  stage?: string
  message?: string
  content?: string
  markdown?: string
  saved_report_id?: number
  source?: string
  report_date?: string
  report_type?: string
  referenced_daily_count?: number
}

export interface PromptPair {
  daily: string
  weekly: string
}
