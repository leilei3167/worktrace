import { X } from 'lucide-react'
import { Dialog } from 'radix-ui'
import { PROMPT_PRESETS } from './presets'
import type { PromptPair, ReportType } from './types'

interface PromptPanelProps {
  open: boolean
  promptTab: ReportType
  prompts: PromptPair
  saving: boolean
  onOpenChange: (open: boolean) => void
  onTabChange: (tab: ReportType) => void
  onPreset: (key: string) => void
  onPromptChange: (value: string) => void
  onSave: () => void
}

const PLACEHOLDERS: Record<ReportType, string> = {
  daily: '输入你的日报格式要求，例如：按项目分组、突出关键产出与明日计划、使用简洁要点...',
  weekly: '输入你的周报格式要求（可选，留空时自动沿用日报提示词或内置周报结构）...',
}

const HINTS: Record<ReportType, string> = {
  daily: '保存后将作为默认日报提示词持久化到配置中心',
  weekly: '周报提示词留空时默认沿用日报提示词或内置周报结构',
}

export function PromptPanel(props: PromptPanelProps) {
  const tab = props.promptTab
  return (
    <Dialog.Root open={props.open} onOpenChange={props.onOpenChange}>
      <Dialog.Portal>
        <Dialog.Overlay className="rep-prompt-overlay" />
        <Dialog.Content className="rep-prompt-sheet">
          <div className="rep-prompt-head">
            <div>
              <Dialog.Title className="rep-prompt-title">自定义提示词</Dialog.Title>
              <Dialog.Description className="muted rep-prompt-desc">
                配置日报和周报的默认生成要求，关闭面板不会丢失未保存修改。
              </Dialog.Description>
            </div>
            <Dialog.Close asChild>
              <button type="button" className="ghost rep-prompt-close" aria-label="关闭提示词">
                <X size={18} aria-hidden="true" />
              </button>
            </Dialog.Close>
          </div>
          <div className="rep-prompt-tabs">
            <button
              type="button"
              className={tab === 'daily' ? 'is-active' : ''}
              aria-pressed={tab === 'daily'}
              onClick={() => props.onTabChange('daily')}
            >
              日报提示词
            </button>
            <button
              type="button"
              className={tab === 'weekly' ? 'is-active' : ''}
              aria-pressed={tab === 'weekly'}
              onClick={() => props.onTabChange('weekly')}
            >
              周报提示词
            </button>
          </div>
          <div className="rep-presets">
            {PROMPT_PRESETS.map((preset) => (
              <button
                key={preset.key}
                type="button"
                className="ghost"
                onClick={() => props.onPreset(preset.key)}
              >
                {preset.label}
              </button>
            ))}
          </div>
          <textarea
            className="rep-prompt-textarea"
            aria-label={tab === 'weekly' ? '周报提示词' : '日报提示词'}
            rows={10}
            value={props.prompts[tab]}
            placeholder={PLACEHOLDERS[tab]}
            onChange={(event) => props.onPromptChange(event.target.value)}
          />
          <div className="rep-prompt-foot">
            <span className="muted">{HINTS[tab]}</span>
            <button type="button" className="primary" disabled={props.saving} onClick={props.onSave}>
              {tab === 'weekly' ? '保存周报提示词' : '保存日报提示词'}
            </button>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  )
}
