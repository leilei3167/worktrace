import type {
  AppConfigPayload,
  CalendarPayload,
  ReportContextPayload,
  ReportStyle,
  ReportType,
  SavedReportDetail,
  SavedReportMeta,
  StatusPayload,
} from './types'

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init)
  if (!response.ok) {
    const text = await response.text().catch(() => '')
    throw new Error(`${response.status} ${text}`.trim())
  }
  return (await response.json()) as T
}

const jsonInit = (method: string, body: unknown): RequestInit => ({
  method,
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body),
})

export function fetchReportContext(params: {
  reportType: ReportType
  date: string
  style: ReportStyle
}): Promise<ReportContextPayload> {
  const query = new URLSearchParams({
    report_type: params.reportType,
    date: params.date,
    style: params.style,
  })
  return requestJson<ReportContextPayload>(`/api/report?${query.toString()}`)
}

export function fetchStatus(): Promise<StatusPayload> {
  return requestJson<StatusPayload>('/api/status')
}

export function fetchReportCalendar(month: string): Promise<CalendarPayload> {
  return requestJson<CalendarPayload>(`/api/reports/calendar?month=${encodeURIComponent(month)}`)
}

export function fetchDailyReportsInRange(
  startDate: string,
  endDate: string,
): Promise<{ count?: number; reports?: SavedReportMeta[] }> {
  const query = new URLSearchParams({
    report_type: 'daily',
    start_date: startDate,
    end_date: endDate,
    limit: '50',
  })
  return requestJson<{ count?: number; reports?: SavedReportMeta[] }>(
    `/api/reports?${query.toString()}`,
  )
}

export async function fetchSavedReport(id: number): Promise<SavedReportDetail | null> {
  const data = await requestJson<{ report?: SavedReportDetail }>(
    `/api/reports/${encodeURIComponent(String(id))}`,
  )
  return data?.report ?? null
}

export function createSavedReport(payload: {
  reportType: ReportType
  date: string
  startDate: string
  endDate: string
  markdown: string
  style: ReportStyle
}): Promise<{ id?: number; report?: SavedReportMeta }> {
  return requestJson<{ id?: number; report?: SavedReportMeta }>(
    '/api/reports',
    jsonInit('POST', {
      report_type: payload.reportType,
      date: payload.date,
      start_date: payload.startDate,
      end_date: payload.endDate,
      markdown: payload.markdown,
      style: payload.style,
      source: 'manual',
    }),
  )
}

export function updateSavedReport(
  id: number,
  payload: { markdown: string },
): Promise<{ report?: SavedReportMeta }> {
  return requestJson<{ report?: SavedReportMeta }>(
    `/api/reports/${encodeURIComponent(String(id))}`,
    jsonInit('PUT', { markdown: payload.markdown, source: 'manual' }),
  )
}

export function deleteSavedReport(id: number): Promise<{ ok?: boolean }> {
  return requestJson<{ ok?: boolean }>(`/api/reports/${encodeURIComponent(String(id))}`, {
    method: 'DELETE',
  })
}

export function writeDailyMemory(date: string): Promise<{ memory_path?: string }> {
  return requestJson<{ memory_path?: string }>('/api/memory/write', jsonInit('POST', { date }))
}

export function fetchConfig(): Promise<AppConfigPayload> {
  return requestJson<AppConfigPayload>('/api/config')
}

export function saveConfig(config: AppConfigPayload): Promise<{ config?: AppConfigPayload }> {
  return requestJson<{ config?: AppConfigPayload }>('/api/config', jsonInit('PUT', config))
}

export function startReportStream(
  payload: {
    reportType: ReportType
    date: string
    style: ReportStyle
    customPrompt: string
  },
  signal: AbortSignal,
): Promise<Response> {
  return fetch('/api/report/generate-llm-stream', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      report_type: payload.reportType,
      date: payload.date,
      style: payload.style,
      custom_prompt: payload.customPrompt,
      save_prompt: false,
    }),
    signal,
  })
}
