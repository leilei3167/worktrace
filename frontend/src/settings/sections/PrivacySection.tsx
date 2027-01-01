import { useState } from 'react'
import { apiPost } from '../api'
import { linesToArr } from '../types'
import { Field, Grid, Note, NumberField, Panel, Toggle } from '../ui'
import type { SectionProps } from './AiSection'

interface DeletedCounts {
  deleted?: Record<string, number>
}

function sumDeleted(res: DeletedCounts): number {
  return Object.values(res.deleted || {}).reduce((acc, n) => acc + Number(n || 0), 0)
}

export function PrivacySection({
  cfg,
  change,
  notify,
  redactionText,
  redactionError,
  onRedactionTextChange,
}: SectionProps & {
  redactionText: string
  redactionError: boolean
  onRedactionTextChange: (text: string) => void
}) {
  const privacy = cfg.privacy
  const [rangeStart, setRangeStart] = useState('')
  const [rangeEnd, setRangeEnd] = useState('')
  const [confirmRange, setConfirmRange] = useState(false)
  const [confirmCleanup, setConfirmCleanup] = useState(false)
  const [busy, setBusy] = useState(false)

  async function deleteRange() {
    if (!rangeStart || !rangeEnd) {
      notify('请选择完整的开始和结束时间')
      return
    }
    setBusy(true)
    try {
      const res = await apiPost<DeletedCounts>('/api/data/delete-range', {
        start_iso: new Date(rangeStart).toISOString(),
        end_iso: new Date(rangeEnd).toISOString(),
      })
      notify(`已清除 ${sumDeleted(res)} 条历史记录`)
      setConfirmRange(false)
    } catch (err) {
      notify(`清除历史数据失败: ${(err as Error).message}`)
    } finally {
      setBusy(false)
    }
  }

  async function cleanupOld() {
    setBusy(true)
    try {
      const res = await apiPost<DeletedCounts>('/api/data/cleanup')
      notify(`已清理 ${sumDeleted(res)} 条过期原始数据`)
      setConfirmCleanup(false)
    } catch (err) {
      notify(`清理过期数据失败: ${(err as Error).message}`)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="wt-s-stack">
      <Panel title="隐私规则与数据清理">
        <Toggle
          label="密码框硬熔断（检测到密码输入框立即跳过键盘与截屏采集）"
          checked={privacy.enable_password_guard}
          onChange={(checked) => change((d) => void (d.privacy.enable_password_guard = checked))}
        />
        <NumberField
          label="原始数据保留天数（超期自动清理）"
          min={1}
          max={3650}
          value={privacy.raw_retention_days}
          fallback={30}
          onCommit={(v) => change((d) => void (d.privacy.raw_retention_days = v))}
        />
        <Field label="进程黑名单（每行一个，如 1password.exe）">
          <textarea
            rows={3}
            value={privacy.blacklisted_processes.join('\n')}
            onChange={(e) =>
              change((d) => void (d.privacy.blacklisted_processes = linesToArr(e.target.value)))
            }
          />
        </Field>
        <Field label="窗口标题关键词黑名单（每行一个）">
          <textarea
            rows={3}
            value={privacy.blacklisted_title_keywords.join('\n')}
            onChange={(e) =>
              change(
                (d) => void (d.privacy.blacklisted_title_keywords = linesToArr(e.target.value)),
              )
            }
          />
        </Field>
        <Field label="域名黑名单（每行一个）">
          <textarea
            rows={2}
            value={privacy.blacklisted_domains.join('\n')}
            onChange={(e) =>
              change((d) => void (d.privacy.blacklisted_domains = linesToArr(e.target.value)))
            }
          />
        </Field>
        <details className="wt-s-sub">
          <summary className="wt-s-sub-title">高级设置：自定义正则脱敏规则</summary>
          <div className="wt-s-sub-body">
            <Field label="自定义正则脱敏规则（JSON 数组，含 name/pattern/replacement/enabled）">
              <textarea
                rows={3}
                className="wt-s-mono"
                value={redactionText}
                onChange={(e) => onRedactionTextChange(e.target.value)}
              />
            </Field>
            {redactionError ? (
              <Note tone="error">正则脱敏规则 JSON 格式有误，修正后才能保存配置。</Note>
            ) : null}
          </div>
        </details>

        <div className="wt-s-danger">
          <div className="wt-s-danger-title">按时间段清除历史数据</div>
          <Grid cols={2}>
            <Field label="开始时间">
              <input
                type="datetime-local"
                value={rangeStart}
                onChange={(e) => {
                  setRangeStart(e.target.value)
                  setConfirmRange(false)
                }}
              />
            </Field>
            <Field label="结束时间">
              <input
                type="datetime-local"
                value={rangeEnd}
                onChange={(e) => {
                  setRangeEnd(e.target.value)
                  setConfirmRange(false)
                }}
              />
            </Field>
          </Grid>
          {confirmRange ? (
            <div className="wt-s-modal-actions">
              <span className="wt-s-error">
                确认清除 {rangeStart.replace('T', ' ')} 至 {rangeEnd.replace('T', ' ')}{' '}
                之间的全部原始记录、AI 对话与报告？此操作不可恢复。
              </span>
              <button
                type="button"
                className="danger"
                disabled={busy}
                onClick={() => void deleteRange()}
              >
                确认清除
              </button>
              <button type="button" onClick={() => setConfirmRange(false)}>
                取消
              </button>
            </div>
          ) : (
            <div className="wt-s-btnrow">
              <button
                type="button"
                className="danger"
                onClick={() => {
                  if (!rangeStart || !rangeEnd) {
                    notify('请选择完整的开始和结束时间')
                    return
                  }
                  setConfirmRange(true)
                  setConfirmCleanup(false)
                }}
              >
                清除该时间段数据
              </button>
              <button
                type="button"
                onClick={() => {
                  setConfirmCleanup(true)
                  setConfirmRange(false)
                }}
              >
                立即清理过期原始数据
              </button>
            </div>
          )}
          {confirmCleanup ? (
            <div className="wt-s-modal-actions">
              <span className="wt-s-error">
                确认清理超过 {privacy.raw_retention_days} 天保留期的原始数据？此操作不可恢复。
              </span>
              <button
                type="button"
                className="danger"
                disabled={busy}
                onClick={() => void cleanupOld()}
              >
                确认清理
              </button>
              <button type="button" onClick={() => setConfirmCleanup(false)}>
                取消
              </button>
            </div>
          ) : null}
        </div>
      </Panel>
    </div>
  )
}
