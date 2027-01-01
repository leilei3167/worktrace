import type { ReportType, SavedReportMeta } from './types'

export function isAutoSource(source?: string | null): boolean {
  const value = String(source ?? '').toLowerCase()
  return value === 'auto' || value === 'ai_auto' || value === 'scheduled'
}

export function reportTypeLabel(type?: ReportType | string | null): string {
  return type === 'weekly' ? '周报' : '日报'
}

export function sourceLabel(source?: string | null): string {
  return isAutoSource(source) ? 'AI 自动生成' : '手动生成'
}

export function updatedTimeOf(iso?: string | null): string {
  return String(iso ?? '')
    .replace('T', ' ')
    .slice(11, 16)
}

export function previewOf(report: SavedReportMeta): string {
  return String(report.preview ?? '')
    .trim()
    .replace(/\s+/g, ' ')
    .slice(0, 88)
}

/** 日历格子上的报告类型标记，用于图例与无障碍名称。 */
export function dayMarkers(items: SavedReportMeta[]): string[] {
  const markers: string[] = []
  if (items.some((item) => !isAutoSource(item.source))) markers.push('手动生成')
  if (items.some((item) => isAutoSource(item.source))) markers.push('AI 自动生成')
  if (items.some((item) => item.report_type === 'weekly')) markers.push('周报')
  return markers
}

/** 当周日报引用：每天只留一份，手动生成优先于 AI 自动生成。 */
export function pickBestDailyRefs(reports: SavedReportMeta[]): SavedReportMeta[] {
  const bestByDate = new Map<string, SavedReportMeta>()
  for (const report of reports) {
    const date = String(report.report_date ?? '').slice(0, 10)
    if (!date) continue
    const existing = bestByDate.get(date)
    if (!existing || (!isAutoSource(report.source) && isAutoSource(existing.source))) {
      bestByDate.set(date, report)
    }
  }
  return Array.from(bestByDate.entries())
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([, report]) => report)
}

export function errorMessage(err: unknown): string {
  if (err instanceof Error) return err.message
  return String(err)
}
