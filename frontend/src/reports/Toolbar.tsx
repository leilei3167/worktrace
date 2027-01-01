import { PanelLeftClose, PanelLeftOpen, SlidersHorizontal } from 'lucide-react'
import { isAutoSource, sourceLabel } from './model'
import type { ReportStyle, ReportType, SavedReportMeta } from './types'

interface ToolbarProps {
  selectedDate: string
  style: ReportStyle
  reportType: ReportType
  llmConfigured: boolean
  historyOpen: boolean
  promptDirty: boolean
  streaming: boolean
  saving: boolean
  memoryWriting: boolean
  weekStart: string
  weekEnd: string
  weekRefs: SavedReportMeta[]
  onDateChange: (iso: string) => void
  onStyleChange: (style: ReportStyle) => void
  onToggleHistory: () => void
  onOpenPrompts: () => void
  onOpenSettings: () => void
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
  const { streaming, llmConfigured } = props
  const generateDisabled = streaming || !llmConfigured
  const generateTitle = llmConfigured ? undefined : '请先在配置中心设置 LLM'

  return (
    <div className="panel rep-toolbar">
      <div className="rep-toolbar-row">
        <button
          type="button"
          className="ghost rep-tool-btn"
          aria-expanded={props.historyOpen}
          aria-label={props.historyOpen ? '收起历史' : '展开历史'}
          onClick={props.onToggleHistory}
        >
          {props.historyOpen ? (
            <PanelLeftClose size={16} aria-hidden="true" />
          ) : (
            <PanelLeftOpen size={16} aria-hidden="true" />
          )}
          <span>{props.historyOpen ? '收起历史' : '展开历史'}</span>
        </button>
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
          disabled={generateDisabled}
          title={generateTitle}
          onClick={() => props.onGenerate('daily')}
        >
          {generateLabel('daily', props.reportType, streaming)}
        </button>
        <button
          type="button"
          disabled={generateDisabled}
          title={generateTitle}
          onClick={() => props.onGenerate('weekly')}
        >
          {generateLabel('weekly', props.reportType, streaming)}
        </button>
        <button
          type="button"
          className="ghost rep-tool-btn"
          aria-label="自定义提示词"
          onClick={props.onOpenPrompts}
        >
          <SlidersHorizontal size={16} aria-hidden="true" />
          <span>提示词</span>
          {props.promptDirty && <span className="rep-dirty-dot" aria-hidden="true" />}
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
      {!llmConfigured && (
        <div className="rep-llm-banner" role="status">
          <span>尚未配置大模型（LLM），当前仅禁用自动生成；你仍可编辑、保存草稿及查阅或复制历史报告。</span>
          <button type="button" className="ghost rep-llm-link" onClick={props.onOpenSettings}>
            前往配置中心设置 LLM
          </button>
        </div>
      )}
      <div className="rep-scope">
        <span>
          日报：<b>{props.selectedDate}</b>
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
