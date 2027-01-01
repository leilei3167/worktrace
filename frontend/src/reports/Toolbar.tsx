import { isAutoSource, sourceLabel } from './model'
import type { ReportStyle, ReportType, SavedReportMeta } from './types'

interface ToolbarProps {
  selectedDate: string
  style: ReportStyle
  reportType: ReportType
  streaming: boolean
  saving: boolean
  memoryWriting: boolean
  weekStart: string
  weekEnd: string
  weekRefs: SavedReportMeta[]
  onDateChange: (iso: string) => void
  onStyleChange: (style: ReportStyle) => void
  onGenerate: (type: ReportType) => void
  onWriteMemory: () => void
  onSave: () => void
  onCopy: () => void
}

function generateLabel(type: ReportType, reportType: ReportType, streaming: boolean): string {
  const label = type === 'weekly' ? '生成周报' : '生成日报'
  if (!streaming || reportType !== type) return label
  return type === 'weekly' ? '正在生成周报...' : '正在生成日报...'
}

export function Toolbar(props: ToolbarProps) {
  const { streaming } = props
  return (
    <div className="panel rep-toolbar">
      <div className="rep-toolbar-row">
        <label className="rep-field">
          <span className="muted">日期</span>
          <input
            type="date"
            aria-label="报告日期"
            value={props.selectedDate}
            onChange={(event) => props.onDateChange(event.target.value)}
          />
        </label>
        <label className="rep-field">
          <span className="muted">风格</span>
          <select
            aria-label="生成风格"
            value={props.style}
            onChange={(event) => props.onStyleChange(event.target.value as ReportStyle)}
          >
            <option value="concise">精简模式</option>
            <option value="detailed">详细模式</option>
          </select>
        </label>
        <button
          type="button"
          className="primary"
          disabled={streaming}
          onClick={() => props.onGenerate('daily')}
        >
          {generateLabel('daily', props.reportType, streaming)}
        </button>
        <button
          type="button"
          disabled={streaming}
          onClick={() => props.onGenerate('weekly')}
        >
          {generateLabel('weekly', props.reportType, streaming)}
        </button>
        <span className="rep-spacer" />
        <button
          type="button"
          className="ghost"
          disabled={props.memoryWriting}
          onClick={props.onWriteMemory}
        >
          写入每日记忆 Markdown
        </button>
        <button type="button" disabled={props.saving || streaming} onClick={props.onSave}>
          {props.saving ? '保存中...' : '保存修改'}
        </button>
        <button type="button" onClick={props.onCopy}>
          一键复制
        </button>
      </div>
      <div className="rep-scope">
        <span>
          日报目标：<b>{props.selectedDate}</b>
        </span>
        <span>
          周报范围：<b>{props.weekStart} ~ {props.weekEnd}</b>
        </span>
        {props.weekRefs.length > 0 ? (
          <span>
            将结合本周工作轨迹 + <b>{props.weekRefs.length} 份当周日报</b>
            {props.weekRefs.map((ref) => (
              <span
                key={ref.id}
                className={isAutoSource(ref.source) ? 'rep-chip is-auto' : 'rep-chip'}
                title={`${ref.report_date}（${sourceLabel(ref.source)}）`}
              >
                {ref.report_date.slice(5)}
              </span>
            ))}
          </span>
        ) : (
          <span>当周暂无已保存日报，将直接基于本周工作轨迹生成</span>
        )}
      </div>
    </div>
  )
}
