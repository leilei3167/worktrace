import { useCallback, useEffect, useRef, useState } from 'react'
import {
  deleteWorkCard,
  errorMessage,
  fetchItemDetail,
  formatTimestamp,
  itemTimestamp,
  sourceLabel,
  type DetailItem,
} from './api'
import { Pill } from './ui'

export interface DrawerTarget {
  source: string
  id?: number | string
  item: DetailItem
}

export function useDetailDrawer() {
  const [target, setTarget] = useState<DrawerTarget | null>(null)
  const triggerRef = useRef<HTMLElement | null>(null)

  const openDetail = useCallback(
    (next: DrawerTarget, trigger?: HTMLElement | null) => {
      triggerRef.current = trigger ?? null
      setTarget(next)
    },
    [],
  )

  const closeDetail = useCallback(() => setTarget(null), [])

  useEffect(() => {
    if (!target && triggerRef.current) {
      triggerRef.current.focus()
      triggerRef.current = null
    }
  }, [target])

  return { target, openDetail, closeDetail }
}

function metaChips(obj: DetailItem): { label: string; value: string }[] {
  const chips: { label: string; value: string }[] = []
  const add = (label: string, value: unknown) => {
    if (value !== undefined && value !== null && String(value).trim() !== '') {
      chips.push({ label, value: String(value) })
    }
  }
  const meta = (obj.meta || {}) as Record<string, unknown>
  add('工具', obj.tool ?? meta.tool)
  const turnIdx = obj.turn_index ?? meta.turn_index
  if (turnIdx !== undefined && turnIdx !== null && String(turnIdx).trim() !== '') {
    add('轮次', `#${String(turnIdx)}`)
  }
  const ts = itemTimestamp(obj)
  if (ts) add('时间', formatTimestamp(ts))
  if (obj.end_time) add('结束', formatTimestamp(String(obj.end_time)))
  if (obj.duration_formatted) add('时长', obj.duration_formatted)
  else if (obj.duration_sec) add('时长', `${obj.duration_sec} 秒`)
  add('模型', obj.model ?? meta.model)
  add('项目', obj.project)
  add('进程', obj.process_name ?? obj.app_name ?? meta.app_name)
  add('平台', obj.platform)
  add('分类', obj.category)
  add('对象/频道', obj.peer_or_channel)
  add('工作区', obj.workspace_path ?? meta.workspace_path)
  add('所属会话', obj.session_title ?? meta.session_title)
  add('URL', obj.url ?? meta.url)
  return chips
}

function aiTurnFields(obj: DetailItem): { prompt: string; reply: string } {
  const meta = (obj.meta || {}) as Record<string, unknown>
  return {
    prompt: String(obj.user_prompt ?? obj.full_prompt ?? meta.user_prompt ?? ''),
    reply: String(obj.assistant_reply ?? obj.full_reply ?? meta.assistant_reply ?? ''),
  }
}

function plainDetailText(obj: DetailItem): string {
  const main =
    obj.full_detail ||
    obj.full_text ||
    obj.body ||
    obj.detail ||
    obj.summary_text ||
    obj.summary ||
    obj.content ||
    ''
  const parts: string[] = []
  if (String(main).trim()) parts.push(String(main))
  const outputs = obj.key_outputs
  if (Array.isArray(outputs) && outputs.length) {
    parts.push(`关键产出:\n${outputs.map((x) => `- ${String(x)}`).join('\n')}`)
  } else if (typeof outputs === 'string' && outputs.trim()) {
    parts.push(`关键产出:\n${outputs}`)
  }
  return parts.join('\n\n')
}

function turnsText(turns: NonNullable<DetailItem['turns']>): string {
  return turns
    .map((t) => {
      const ts = formatTimestamp(String(t.timestamp || ''))
      const user = `[用户 #${t.turn_index ?? ''} ${ts}]\n${t.user_prompt || ''}`
      const reply = t.assistant_reply ? `\n\n[助手]\n${t.assistant_reply}` : ''
      return `${user}${reply}`
    })
    .join('\n\n----------------------------------------\n\n')
}

function isWorkCard(target: DrawerTarget, item: DetailItem): boolean {
  const source = String(item.source_type || target.source || '').toLowerCase()
  return (
    (source === 'work_card' || source === 'card') &&
    target.id !== undefined &&
    target.id !== null &&
    target.id !== ''
  )
}

const FOCUSABLE =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'

export interface DetailDrawerProps {
  target: DrawerTarget
  notify: (message: string) => void
  onClose: () => void
  onDeleted?: () => void
}

export default function DetailDrawer({
  target,
  notify,
  onClose,
  onDeleted,
}: DetailDrawerProps) {
  const [detail, setDetail] = useState<DetailItem | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  const [confirming, setConfirming] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const dialogRef = useRef<HTMLDivElement>(null)
  const closeButtonRef = useRef<HTMLButtonElement>(null)

  useEffect(() => {
    closeButtonRef.current?.focus()
  }, [])

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    setLoadError('')
    const id = target.id
    if (id === undefined || id === null || id === '') {
      setDetail(null)
      setLoading(false)
      return
    }
    fetchItemDetail(target.source, id)
      .then((raw) => {
        if (cancelled) return
        setDetail(raw)
      })
      .catch((err) => {
        if (cancelled) return
        setLoadError(errorMessage(err))
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [target.source, target.id, attempt])

  const merged: DetailItem = {
    ...target.item,
    ...(detail || {}),
    meta: {
      ...((target.item.meta || {}) as Record<string, unknown>),
      ...(((detail || {}).meta || {}) as Record<string, unknown>),
    },
  }
  const source = String(merged.source_type || target.source || 'record')
  const title = String(
    merged.title || merged.summary || merged.peer_or_channel || '(无标题)',
  )
  const chips = metaChips(merged)
  const turns = Array.isArray(merged.turns) ? merged.turns : []
  const aiFields = source === 'ai_turn' ? aiTurnFields(merged) : { prompt: '', reply: '' }
  const hasAiTurn = Boolean(aiFields.prompt || aiFields.reply)
  const plain = hasAiTurn || turns.length ? '' : plainDetailText(merged)
  const hasBody = hasAiTurn || turns.length > 0 || Boolean(plain)

  const copyText = hasAiTurn
    ? [
        aiFields.prompt ? `【用户提问】\n${aiFields.prompt}` : '',
        aiFields.reply ? `【助手答复】\n${aiFields.reply}` : '',
      ]
        .filter(Boolean)
        .join('\n\n')
    : turns.length
      ? turnsText(turns)
      : plain

  const handleClose = () => {
    if (deleting) return
    onClose()
  }

  const handleCopy = async () => {
    if (!copyText) {
      notify('暂无可复制的内容')
      return
    }
    try {
      if (!navigator.clipboard?.writeText) throw new Error('剪贴板不可用')
      await navigator.clipboard.writeText(copyText)
      notify('已复制正文内容')
    } catch (err) {
      notify(`复制失败：${errorMessage(err)}`)
    }
  }

  const handleDelete = async () => {
    if (target.id === undefined || target.id === null) return
    setDeleting(true)
    try {
      await deleteWorkCard(target.id)
      notify(`已删除工作卡片「${title}」`)
      if (onDeleted) onDeleted()
      else onClose()
    } catch (err) {
      notify(`删除失败：${errorMessage(err)}`)
      setDeleting(false)
      setConfirming(false)
    }
  }

  const onKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'Escape') {
      event.stopPropagation()
      handleClose()
      return
    }
    if (event.key !== 'Tab') return
    const root = dialogRef.current
    if (!root) return
    const focusables = Array.from(
      root.querySelectorAll<HTMLElement>(FOCUSABLE),
    )
    if (!focusables.length) return
    const first = focusables[0]
    const last = focusables[focusables.length - 1]
    const active = document.activeElement
    if (event.shiftKey && active === first) {
      event.preventDefault()
      last.focus()
    } else if (!event.shiftKey && active === last) {
      event.preventDefault()
      first.focus()
    }
  }

  const workCard = isWorkCard(target, merged)

  return (
    <div
      className="wt-drawer-overlay"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) handleClose()
      }}
      onKeyDown={onKeyDown}
    >
      <div
        className="wt-drawer"
        role="dialog"
        aria-modal="true"
        aria-labelledby="wt-drawer-title"
        ref={dialogRef}
      >
        <header className="wt-drawer-head">
          <div>
            <div className="wt-drawer-badges">
              <Pill title={source}>{sourceLabel(source)}</Pill>
              {Boolean(merged.category) && <Pill>{String(merged.category)}</Pill>}
            </div>
            <h2 className="wt-drawer-title" id="wt-drawer-title">
              {title}
            </h2>
          </div>
          <button
            type="button"
            className="ghost"
            aria-label="关闭抽屉"
            ref={closeButtonRef}
            onClick={handleClose}
          >
            ✕
          </button>
        </header>

        <div className="wt-drawer-meta">
          {chips.map((chip) => (
            <span className="wt-meta-chip" key={chip.label}>
              <strong>{chip.label}:</strong> {chip.value}
            </span>
          ))}
        </div>

        <div className="wt-drawer-body">
          {hasAiTurn && (
            <>
              {aiFields.prompt && (
                <div className="wt-turn-section">
                  <div className="wt-turn-heading">【用户提问】</div>
                  <div className="wt-turn-text">{aiFields.prompt}</div>
                </div>
              )}
              {aiFields.reply && (
                <div className="wt-turn-section">
                  <div className="wt-turn-heading">【助手答复】</div>
                  <div className="wt-turn-text">{aiFields.reply}</div>
                </div>
              )}
            </>
          )}
          {!hasAiTurn && turns.length > 0 && (
            <>
              {turns.map((turn, index) => (
                <div className="wt-turn-section" key={turn.id ?? index}>
                  <div className="wt-turn-heading">
                    用户提问 #{turn.turn_index ?? index} ·{' '}
                    {formatTimestamp(String(turn.timestamp || ''))}
                  </div>
                  <div className="wt-turn-text">{turn.user_prompt || ''}</div>
                  {turn.assistant_reply && (
                    <>
                      <div className="wt-turn-heading">助手答复</div>
                      <div className="wt-turn-text">{turn.assistant_reply}</div>
                    </>
                  )}
                </div>
              ))}
            </>
          )}
          {!hasAiTurn && turns.length === 0 && plain && <pre>{plain}</pre>}
          {!hasBody && loading && <div className="wt-loading">加载完整内容中…</div>}
          {!hasBody && !loading && loadError && (
            <div className="wt-notice wt-notice-error" role="alert">
              <span>详情加载失败：{loadError}</span>
              <button
                type="button"
                className="ghost"
                onClick={() => setAttempt((n) => n + 1)}
              >
                重试
              </button>
            </div>
          )}
          {!hasBody && !loading && !loadError && (
            <div className="wt-notice wt-notice-empty">(无正文内容)</div>
          )}
          {hasBody && loadError && (
            <div className="wt-notice wt-notice-error" role="status">
              <span>完整内容加载失败，已显示列表摘要。</span>
              <button
                type="button"
                className="ghost"
                onClick={() => setAttempt((n) => n + 1)}
              >
                重试
              </button>
            </div>
          )}
        </div>

        <footer className="wt-drawer-foot">
          {confirming ? (
            <div className="wt-confirm">
              <span>
                删除工作卡片「{title}」？删除后无法恢复，相关检索记录也会一并移除。
              </span>
              <div className="wt-confirm-actions">
                <button
                  type="button"
                  className="wt-danger"
                  disabled={deleting}
                  onClick={handleDelete}
                >
                  确认删除
                </button>
                <button
                  type="button"
                  className="ghost"
                  disabled={deleting}
                  onClick={() => setConfirming(false)}
                >
                  取消
                </button>
              </div>
            </div>
          ) : (
            <>
              {workCard && (
                <button
                  type="button"
                  className="wt-danger"
                  onClick={() => setConfirming(true)}
                >
                  删除工作卡片
                </button>
              )}
              <span className="wt-spacer" />
              <button type="button" className="ghost" onClick={handleCopy}>
                复制正文
              </button>
              <button type="button" className="primary" onClick={handleClose}>
                关闭
              </button>
            </>
          )}
        </footer>
      </div>
    </div>
  )
}
