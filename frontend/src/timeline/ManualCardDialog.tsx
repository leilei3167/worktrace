import { X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { apiErrorMessage, createWorkCard } from './api'
import { CATEGORY_LABELS, normalizeKeyOutputs, nowHHMM } from './cardModel'
import { Dialog } from './Dialog'

interface ManualCardDialogProps {
  date: string
  onClose: () => void
  onCreated: (result: { date: string }) => void
  notify: (message: string) => void
  setDirty: (dirty: boolean) => void
}

const CATEGORY_OPTIONS = Object.entries(CATEGORY_LABELS)

export function ManualCardDialog({
  date,
  onClose,
  onCreated,
  notify,
  setDirty,
}: ManualCardDialogProps) {
  const initialDate = useRef(date).current
  const initialTime = useRef(nowHHMM()).current
  const titleRef = useRef<HTMLInputElement>(null)

  const [formDate, setFormDate] = useState(initialDate)
  const [time, setTime] = useState(initialTime)
  const [title, setTitle] = useState('')
  const [project, setProject] = useState('')
  const [category, setCategory] = useState('coding')
  const [summary, setSummary] = useState('')
  const [outputs, setOutputs] = useState('')
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)

  const dirty =
    formDate !== initialDate ||
    time !== initialTime ||
    Boolean(title.trim() || project.trim() || summary.trim() || outputs.trim())

  // 父层可能每次渲染都传入新的 setDirty，这里用 ref 保证只在内容或卸载变化时上报
  const setDirtyRef = useRef(setDirty)
  setDirtyRef.current = setDirty

  useEffect(() => {
    setDirtyRef.current(dirty)
  }, [dirty])

  useEffect(
    () => () => {
      setDirtyRef.current(false)
    },
    [],
  )

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (saving) return
    const cleanTitle = title.trim()
    if (!cleanTitle) {
      setError('请填写工作标题')
      titleRef.current?.focus()
      return
    }
    setError('')
    setSaving(true)
    const targetDate = formDate.trim() || date
    try {
      await createWorkCard({
        date: targetDate,
        time: time.trim() || nowHHMM(),
        title: cleanTitle,
        project: project.trim(),
        category: category.trim() || 'other',
        summary: summary.trim(),
        key_outputs: normalizeKeyOutputs(outputs),
      })
      notify('已添加手动工作卡片')
      onCreated({ date: targetDate })
    } catch (err) {
      setError(`保存工作卡片失败：${apiErrorMessage(err)}`)
      setSaving(false)
    }
  }

  return (
    <Dialog
      labelledBy="wt-manual-title"
      className="wt-manual"
      onClose={onClose}
      initialFocus={titleRef}
    >
      <form onSubmit={handleSubmit} noValidate>
        <header className="wt-drawer-head">
          <h2 id="wt-manual-title" className="wt-dialog-title">
            手动记录工作卡片
          </h2>
          <button
            type="button"
            className="ghost wt-icon-btn"
            aria-label="关闭手动记录"
            onClick={onClose}
          >
            <X size={16} aria-hidden="true" />
          </button>
        </header>

        <div className="wt-manual-body">
          <div className="wt-field-row">
            <label className="wt-field">
              <span className="wt-field-label">日期</span>
              <input
                type="date"
                value={formDate}
                onChange={(event) => setFormDate(event.target.value)}
                required
              />
            </label>
            <label className="wt-field">
              <span className="wt-field-label">时间点</span>
              <input
                type="time"
                value={time}
                onChange={(event) => setTime(event.target.value)}
                required
              />
            </label>
          </div>

          <label className="wt-field">
            <span className="wt-field-label">工作标题</span>
            <input
              ref={titleRef}
              type="text"
              value={title}
              onChange={(event) => setTitle(event.target.value)}
              placeholder="例如：评审接口方案 / 排查线上超时"
              required
            />
          </label>

          <div className="wt-field-row">
            <label className="wt-field">
              <span className="wt-field-label">所属项目</span>
              <input
                type="text"
                value={project}
                onChange={(event) => setProject(event.target.value)}
                placeholder="可选，如 WorkTrace"
              />
            </label>
            <label className="wt-field">
              <span className="wt-field-label">分类</span>
              <select value={category} onChange={(event) => setCategory(event.target.value)}>
                {CATEGORY_OPTIONS.map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
          </div>

          <label className="wt-field">
            <span className="wt-field-label">工作内容详情</span>
            <textarea
              rows={4}
              value={summary}
              onChange={(event) => setSummary(event.target.value)}
              placeholder="记录你具体做了什么、结论或进展"
            />
          </label>

          <label className="wt-field">
            <span className="wt-field-label">关键产出（每行一条）</span>
            <textarea
              rows={3}
              value={outputs}
              onChange={(event) => setOutputs(event.target.value)}
              placeholder="可选，每行一条产出要点"
            />
          </label>

          {error && (
            <p className="wt-inline-error-text" role="alert">
              {error}
            </p>
          )}
        </div>

        <footer className="wt-dialog-footer">
          <span className="muted wt-hint">
            手动添加的卡片不会被重新生成覆盖，只能由你手动删除
          </span>
          <div className="wt-dialog-actions">
            <button type="button" onClick={onClose} disabled={saving}>
              取消
            </button>
            <button type="submit" className="primary" disabled={saving}>
              {saving ? '保存中…' : '保存工作卡片'}
            </button>
          </div>
        </footer>
      </form>
    </Dialog>
  )
}
