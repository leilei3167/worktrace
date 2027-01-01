import { useState } from 'react'
import { apiPost } from '../api'
import { dayKey } from '../../Overview'
import type { AppConfig, LlmTestResult, StatusInfo } from '../types'
import { Field, Grid, Note, NumberField, Panel, SubSection, Toggle } from '../ui'

export interface SectionProps {
  cfg: AppConfig
  change: (mutator: (draft: AppConfig) => void) => void
  notify: (message: string) => void
}

function formatCooldown(sec: number): string {
  const s = Math.max(0, Math.round(Number(sec || 0)))
  if (s <= 0) return '已就绪'
  const m = Math.floor(s / 60)
  const rem = s % 60
  if (m > 0) return rem > 0 ? `${m}m ${rem}s` : `${m}m`
  return `${rem}s`
}

function triggerSummary(status: StatusInfo | null): string {
  const trig = status?.llm_auto_trigger
  if (!trig) return '触发规则：等待状态同步...'
  const minEvents = Number(trig.min_events_to_trigger ?? 20)
  const newEvents = Number(trig.new_events_since_last ?? 0)
  const score = Number(trig.signal_score ?? 0)
  const threshold = Number(trig.score_threshold ?? 80)
  const intervalMin = Math.max(
    10,
    Math.round(Number(trig.effective_interval_sec ?? trig.min_interval_sec ?? 600) / 60),
  )
  const cooldownText = formatCooldown(Number(trig.cooldown_remaining_sec ?? 0))
  const backoff = Number(trig.empty_streak ?? 0) > 0 ? ` · 退避 ${Math.min(3, 1 + Number(trig.empty_streak))}x` : ''
  const lastHM = String(trig.last_triggered_at || '').replace('T', ' ').slice(11, 16)
  const lastText = lastHM ? ` · 上次更新 ${lastHM}` : ''
  if (trig.enabled) {
    return `智能触发：信号分 ${score}/${threshold} · 活跃 ${newEvents}/${minEvents} 条 · 冷却 ${cooldownText}（周期 ${intervalMin}m${backoff}${lastText}）`
  }
  return `自动更新未开启（当前信号分 ${score}/${threshold} · 活跃 ${newEvents} 条，开启后自动识别里程碑/切换/停顿更新卡片）`
}

export function AiSection({
  cfg,
  change,
  notify,
  status,
}: SectionProps & { status: StatusInfo | null }) {
  const llm = cfg.llm
  const profile = cfg.user_profile
  const [testing, setTesting] = useState(false)
  const [generating, setGenerating] = useState(false)
  const [extracting, setExtracting] = useState(false)

  async function testLlm() {
    setTesting(true)
    try {
      const res = await apiPost<LlmTestResult>('/api/llm/test')
      notify(
        res.ok
          ? `LLM 连接成功 (${res.model || ''})`
          : `连接失败: ${res.message || res.error || '未知错误'}`,
      )
    } catch (err) {
      notify(`测试 LLM 失败: ${(err as Error).message}`)
    } finally {
      setTesting(false)
    }
  }

  async function generateTodayCards() {
    if (!window.confirm('重新生成会替换今天的自动卡片，保留手动记录。确定继续？')) return
    setGenerating(true)
    try {
      const date = dayKey()
      const res = await apiPost<{ ok?: boolean; cards_created?: number; message?: string }>(
        '/api/llm/generate-cards',
        { date, mode: 'regenerate' },
      )
      notify(
        res.ok === false
          ? `生成工作卡片失败: ${res.message || '未知错误'}`
          : `已为 ${date} 生成工作卡片`,
      )
    } catch (err) {
      notify(`生成工作卡片失败: ${(err as Error).message}`)
    } finally {
      setGenerating(false)
    }
  }

  async function extractNow() {
    setExtracting(true)
    try {
      const res = await apiPost<{ ok?: boolean; cards_created?: number; skipped?: string; reason?: string }>(
        '/api/llm/extract-now',
        {},
      )
      if (res.ok === false) {
        notify(`归纳失败: ${res.reason || res.skipped || '未知错误'}`)
      } else {
        notify(`已归纳近期活动，新增 ${res.cards_created ?? 0} 张卡片`)
      }
    } catch (err) {
      notify(`归纳近期活动失败: ${(err as Error).message}`)
    } finally {
      setExtracting(false)
    }
  }

  return (
    <div className="wt-s-stack">
      <Panel title="LLM 工作卡片提炼与辅助归纳（OpenAI 兼容）">
        <Toggle
          label="启用定时 LLM 工作事件卡片提炼"
          checked={llm.enabled}
          onChange={(checked) =>
            change((d) => {
              d.llm.enabled = checked
              if (checked) d.llm.assist_extraction = true
            })
          }
        />
        <Grid cols={2}>
          <Field label="Base URL">
            <input
              type="text"
              value={llm.base_url}
              placeholder="https://api.openai.com/v1"
              onChange={(e) => change((d) => void (d.llm.base_url = e.target.value))}
            />
          </Field>
          <Field label="Model">
            <input
              type="text"
              value={llm.model}
              placeholder="gpt-4o-mini"
              onChange={(e) => change((d) => void (d.llm.model = e.target.value))}
            />
          </Field>
        </Grid>
        <Grid cols={2}>
          <Field label="API Key">
            <input
              type="password"
              value={llm.api_key}
              onChange={(e) => change((d) => void (d.llm.api_key = e.target.value))}
            />
          </Field>
          <NumberField
            label="定时周期 (分钟)"
            min={5}
            value={llm.schedule_interval_min}
            fallback={60}
            onCommit={(v) => change((d) => void (d.llm.schedule_interval_min = v))}
          />
        </Grid>

        <SubSection title="LLM 辅助活动归纳（推荐多模态）">
          <Toggle
            label="自动增量更新 AI 工作卡片（智能识别里程碑/任务切换/停顿边界，自动新增或合并更新，防重复刷屏）"
            checked={llm.assist_extraction}
            onChange={(checked) => change((d) => void (d.llm.assist_extraction = checked))}
          />
          <Toggle
            label="附带纯内存画面截图供多模态模型理解（不落盘、受隐私黑名单与密码框保护）"
            checked={llm.use_multimodal}
            onChange={(checked) => change((d) => void (d.llm.use_multimodal = checked))}
          />
          <Grid cols={2}>
            <NumberField
              label="触发归纳的最小新活动条数"
              min={5}
              max={500}
              value={llm.min_events_to_trigger}
              fallback={20}
              onCommit={(v) => change((d) => void (d.llm.min_events_to_trigger = v))}
            />
            <NumberField
              label="距上次自动归纳最短间隔（分钟，≥10）"
              min={10}
              max={240}
              value={llm.min_trigger_interval_min}
              fallback={10}
              onCommit={(v) => change((d) => void (d.llm.min_trigger_interval_min = v))}
            />
          </Grid>
          <Note>{triggerSummary(status)}</Note>
          <NumberField
            label="定期归纳间隔（分钟）"
            min={1}
            value={llm.extraction_interval_min}
            fallback={15}
            onCommit={(v) => change((d) => void (d.llm.extraction_interval_min = v))}
          />
        </SubSection>

        <SubSection title="飞书 / IM 参与度过滤与本人身份">
          <Field label="飞书 / IM 生成工作卡片策略">
            <select
              value={llm.im_card_policy}
              onChange={(e) => change((d) => void (d.llm.im_card_policy = e.target.value))}
            >
              <option value="participated_only">
                仅本人主动发言/回复（推荐，不把纯看群聊算工作）
              </option>
              <option value="include_mentioned">主动参与 + 群内 @我的消息</option>
              <option value="all">全部（含仅浏览的聊天记录）</option>
            </select>
          </Field>
          <Grid cols={2}>
            <Field label="我的姓名（用于识别本人身份与 @提及）">
              <input
                type="text"
                value={profile.display_name}
                placeholder="如：张三"
                onChange={(e) => change((d) => void (d.user_profile.display_name = e.target.value))}
              />
            </Field>
            <Field label="别名 / 英文名（逗号分隔，可选）">
              <input
                type="text"
                value={profile.aliases.join(', ')}
                placeholder="如：zhangsan, san"
                onChange={(e) =>
                  change(
                    (d) =>
                      void (d.user_profile.aliases = e.target.value
                        .split(/[,，]/)
                        .map((s) => s.trim())
                        .filter(Boolean)),
                  )
                }
              />
            </Field>
          </Grid>
        </SubSection>

        <Field label="自定义 Prompt 补充要求（可选）">
          <textarea
            rows={2}
            value={llm.custom_prompt}
            onChange={(e) => change((d) => void (d.llm.custom_prompt = e.target.value))}
          />
        </Field>
        <Field label="默认日报自定义提示词">
          <textarea
            rows={3}
            value={llm.report_prompt}
            placeholder="用于日报生成的默认格式与风格指令..."
            onChange={(e) => change((d) => void (d.llm.report_prompt = e.target.value))}
          />
        </Field>
        <Field label="默认周报自定义提示词（可选，留空时沿用日报提示词）">
          <textarea
            rows={3}
            value={llm.weekly_report_prompt}
            placeholder="用于周报生成的专用格式与风格指令（留空则沿用日报提示词）..."
            onChange={(e) => change((d) => void (d.llm.weekly_report_prompt = e.target.value))}
          />
        </Field>

        <SubSection title="每日定时自动生成日报">
          <Toggle
            label="每日定时自动生成日报（当天有有效工作轨迹且尚未生成时自动执行）"
            checked={llm.auto_daily_report_enabled}
            onChange={(checked) => change((d) => void (d.llm.auto_daily_report_enabled = checked))}
          />
          <Grid cols={2}>
            <Field label="每日自动生成时间">
              <input
                type="time"
                value={llm.auto_daily_report_time}
                onChange={(e) =>
                  change((d) => void (d.llm.auto_daily_report_time = e.target.value || '20:00'))
                }
              />
            </Field>
          </Grid>
        </SubSection>

        <div className="wt-s-btnrow">
          <button type="button" disabled={testing} onClick={testLlm}>
            {testing ? '测试中...' : '测试连通性'}
          </button>
          <button type="button" disabled={generating} onClick={generateTodayCards}>
            {generating ? '生成中...' : '立即生成今日卡片'}
          </button>
          <button type="button" disabled={extracting} onClick={extractNow}>
            {extracting ? '归纳中...' : '立即归纳近期活动'}
          </button>
        </div>
      </Panel>
    </div>
  )
}
