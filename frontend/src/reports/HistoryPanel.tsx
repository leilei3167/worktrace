import { ChevronLeft, ChevronRight } from 'lucide-react'
import { monthLabel, todayIso, type CalendarCell } from './dates'
import {
  dayMarkers,
  isAutoSource,
  previewOf,
  reportTypeLabel,
  sourceLabel,
  updatedTimeOf,
} from './model'
import type { SavedReportMeta } from './types'

const WEEKDAYS = ['一', '二', '三', '四', '五', '六', '日']

interface HistoryPanelProps {
  calMonth: string
  cells: CalendarCell[]
  calDays: Record<string, SavedReportMeta[]>
  selectedDate: string
  dayItems: SavedReportMeta[]
  activeId: number | null
  onShiftMonth: (delta: number) => void
  onToday: () => void
  onSelectDate: (date: string) => void
  onOpen: (id: number) => void
  onDelete: (id: number) => void
}

function cellLabel(date: string, items: SavedReportMeta[]): string {
  if (items.length === 0) return `${date}（无报告）`
  return `${date}（${items.length} 份报告：${dayMarkers(items).join('、')}）`
}

function cellClassNames(cell: CalendarCell, selectedDate: string, hasReport: boolean): string {
  const names = ['rep-cal-cell']
  if (!cell.inMonth) names.push('is-other-month')
  if (cell.date === todayIso()) names.push('is-today')
  if (cell.date === selectedDate) names.push('is-selected')
  if (hasReport) names.push('has-report')
  return names.join(' ')
}

export function HistoryPanel(props: HistoryPanelProps) {
  return (
    <div className="panel rep-history">
      <div className="rep-panel-head">
        <h2>历史日报 / 周报日历</h2>
        <ul className="rep-legend">
          <li>
            <span className="rep-dot is-manual" aria-hidden="true" />
            手动生成
          </li>
          <li>
            <span className="rep-dot is-auto" aria-hidden="true" />
            AI 自动生成
          </li>
          <li>
            <span className="rep-dot is-weekly" aria-hidden="true" />
            周报
          </li>
        </ul>
      </div>
      <div className="rep-history-grid">
        <div className="rep-cal">
          <div className="rep-cal-head">
            <button
              type="button"
              className="ghost"
              aria-label="上个月"
              onClick={() => props.onShiftMonth(-1)}
            >
              <ChevronLeft size={16} aria-hidden="true" />
            </button>
            <span className="rep-cal-title">{monthLabel(props.calMonth)}</span>
            <button
              type="button"
              className="ghost"
              aria-label="下个月"
              onClick={() => props.onShiftMonth(1)}
            >
              <ChevronRight size={16} aria-hidden="true" />
            </button>
            <button type="button" className="ghost" onClick={props.onToday}>
              今天
            </button>
          </div>
          <div className="rep-cal-grid">
            {WEEKDAYS.map((weekday) => (
              <div key={weekday} className="rep-cal-weekday" aria-hidden="true">
                {weekday}
              </div>
            ))}
            {props.cells.map((cell) => {
              const items = props.calDays[cell.date] ?? []
              const markers = dayMarkers(items)
              return (
                <button
                  key={cell.date}
                  type="button"
                  className={cellClassNames(cell, props.selectedDate, items.length > 0)}
                  aria-label={cellLabel(cell.date, items)}
                  aria-pressed={cell.date === props.selectedDate}
                  onClick={() => props.onSelectDate(cell.date)}
                >
                  <span className="rep-cal-day">{cell.day}</span>
                  {items.length > 0 && (
                    <span className="rep-cal-dots" aria-hidden="true">
                      {markers.includes('手动生成') && <span className="rep-dot is-manual" />}
                      {markers.includes('AI 自动生成') && <span className="rep-dot is-auto" />}
                      {markers.includes('周报') && <span className="rep-dot is-weekly" />}
                    </span>
                  )}
                </button>
              )
            })}
          </div>
        </div>
        <div className="rep-day">
          <div className="rep-day-head">
            <span>{props.selectedDate} 已保存报告</span>
            <span className="muted">{props.dayItems.length} 份</span>
          </div>
          {props.dayItems.length === 0 ? (
            <p className="muted rep-day-empty">当日暂无已保存的日报 / 周报</p>
          ) : (
            <ul className="rep-day-list">
              {props.dayItems.map((item) => {
                const time = updatedTimeOf(item.updated_at)
                const preview = previewOf(item)
                const active = props.activeId === item.id
                return (
                  <li key={item.id} className={active ? 'rep-day-item is-active' : 'rep-day-item'}>
                    <button
                      type="button"
                      className="rep-day-open"
                      aria-label={`打开 ${item.report_date} ${reportTypeLabel(item.report_type)}（${sourceLabel(item.source)}）`}
                      aria-current={active ? 'true' : undefined}
                      onClick={() => props.onOpen(item.id)}
                    >
                      <span className="rep-day-badges">
                        <span className="rep-badge">{reportTypeLabel(item.report_type)}</span>
                        <span className={isAutoSource(item.source) ? 'rep-badge is-auto' : 'rep-badge'}>
                          {sourceLabel(item.source)}
                        </span>
                        {time && <span className="muted rep-day-time">{time}</span>}
                      </span>
                      <span className="rep-day-preview">
                        {preview || `点击查看 ${reportTypeLabel(item.report_type)} 内容`}
                      </span>
                    </button>
                    <button
                      type="button"
                      className="ghost rep-day-delete"
                      aria-label={`删除 ${item.report_date} ${reportTypeLabel(item.report_type)}（${sourceLabel(item.source)}）`}
                      onClick={() => props.onDelete(item.id)}
                    >
                      删除
                    </button>
                  </li>
                )
              })}
            </ul>
          )}
        </div>
      </div>
    </div>
  )
}
