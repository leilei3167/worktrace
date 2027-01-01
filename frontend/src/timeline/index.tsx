import { FileSearch, Plus, RefreshCw, Sparkles, Trash2 } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import type { KeyboardEvent } from 'react'
import type { PageProps } from '../shared'
import {
  apiErrorMessage,
  deleteWorkCard,
  extractNow,
  fetchWorkCards,
  generateWorkCards,
} from './api'
import {
  CATEGORY_LABELS,
  cardTimeLabel,
  categoryLabel,
  filterCards,
  isManualCard,
  normalizeKeyOutputs,
} from './cardModel'
import { ConfirmDialog } from './ConfirmDialog'
import { DetailDrawer } from './DetailDrawer'
import { ManualCardDialog } from './ManualCardDialog'
import type { WorkCard } from './types'
import './timeline.css'

type LoadStatus = 'loading' | 'ready' | 'error'
type Busy = null | 'generate' | 'extract'

function cardTitle(card: WorkCard): string {
  return card.title || '(无标题)'
}

export default function Timeline({ date, setDate, navigate, refresh, notify, setDirty }: PageProps) {
  const [cards, setCards] = useState<WorkCard[]>([])
  const [llmConfigured, setLlmConfigured] = useState(true)
  const [status, setStatus] = useState<LoadStatus>('loading')
  const [refreshing, setRefreshing] = useState(false)
  const [loadError, setLoadError] = useState('')
  const [reloadKey, setReloadKey] = useState(0)
  const [query, setQuery] = useState('')
  const [category, setCategory] = useState('')
  const [busy, setBusy] = useState<Busy>(null)
  const [drawerCard, setDrawerCard] = useState<WorkCard | null>(null)
  const [manualOpen, setManualOpen] = useState(false)
  const [pendingDelete, setPendingDelete] = useState<WorkCard | null>(null)
  const [pendingRegenerate, setPendingRegenerate] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const loadedOnce = useRef(false)

  useEffect(() => {
    let cancelled = false
    setLoadError('')
    if (loadedOnce.current) setRefreshing(true)
    else setStatus('loading')

    fetchWorkCards(date)
      .then((res) => {
        if (cancelled) return
        loadedOnce.current = true
        setCards(Array.isArray(res.cards) ? res.cards : [])
        if (typeof res.llm_configured === 'boolean') setLlmConfigured(res.llm_configured)
        setStatus('ready')
        setRefreshing(false)
      })
      .catch((error: unknown) => {
        if (cancelled) return
        setLoadError(apiErrorMessage(error))
        setStatus('error')
        setRefreshing(false)
      })

    return () => {
      cancelled = true
    }
  }, [date, refresh, reloadKey])

  const reload = () => setReloadKey((key) => key + 1)

  const categories = useMemo(() => {
    const seen: string[] = []
    for (const card of cards) {
      const key = String(card.category ?? '').trim().toLowerCase()
      if (key && !seen.includes(key)) seen.push(key)
    }
    return seen
  }, [cards])

  const filtered = useMemo(
    () => filterCards(cards, { query, category }),
    [cards, query, category],
  )
  const filtering = Boolean(query.trim() || category)

  async function runGenerate() {
    if (busy) return
    setPendingRegenerate(false)
    setBusy('generate')
    try {
      const res = await generateWorkCards(date)
      if (res.ok) {
        notify(`已生成 ${Number(res.cards_created ?? 0)} 张工作卡片`)
        reload()
      } else {
        notify(res.message || res.error || 'LLM 未启用或生成失败')
      }
    } catch (error) {
      notify(`生成工作卡片失败：${apiErrorMessage(error)}`)
    } finally {
      setBusy(null)
    }
  }

  function requestGenerate() {
    if (busy) return
    if (cards.length > 0) {
      setPendingRegenerate(true)
      return
    }
    void runGenerate()
  }

  async function runExtract() {
    if (busy) return
    setBusy('extract')
    try {
      const res = await extractNow()
      if (res.ok === false) {
        notify(res.message || res.error || '归纳失败')
        return
      }
      const created = Number(res.cards_created ?? 0)
      const updated = Number(res.cards_updated ?? 0)
      if (created > 0 || updated > 0) {
        notify(`增量归纳完成：新增 ${created} 张，合并更新 ${updated} 张`)
        reload()
      } else {
        notify(res.message || '暂无新增活动需要归纳')
      }
    } catch (error) {
      notify(`增量归纳失败：${apiErrorMessage(error)}`)
    } finally {
      setBusy(null)
    }
  }

  async function confirmDelete() {
    if (!pendingDelete || deleting) return
    const target = pendingDelete
    setDeleting(true)
    try {
      await deleteWorkCard(target.id)
      notify('已删除工作卡片')
      setPendingDelete(null)
      if (drawerCard && String(drawerCard.id) === String(target.id)) setDrawerCard(null)
      reload()
    } catch (error) {
      notify(`删除工作卡片失败：${apiErrorMessage(error)}`)
    } finally {
      setDeleting(false)
    }
  }

  function handleListKeyDown(event: KeyboardEvent<HTMLUListElement>) {
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
    const triggers = Array.from(
      event.currentTarget.querySelectorAll<HTMLButtonElement>('.wt-card-open'),
    )
    const current = triggers.indexOf(document.activeElement as HTMLButtonElement)
    if (current === -1) return
    const next = triggers[event.key === 'ArrowDown' ? current + 1 : current - 1]
    if (!next) return
    event.preventDefault()
    next.focus()
  }

  const countText = filtering
    ? `${filtered.length} / ${cards.length} 张卡片`
    : `${cards.length} 张卡片`

  return (
    <section className="wt-timeline" aria-label="工作时间轴">
      <div className="wt-toolbar panel" role="group" aria-label="时间轴操作">
        <label className="wt-field wt-field-date">
          <span className="wt-field-label">日期</span>
          <input
            type="date"
            value={date}
            onChange={(event) => {
              if (event.target.value) setDate(event.target.value)
            }}
          />
        </label>

        <label className="wt-field wt-field-grow">
          <span className="wt-field-label">筛选工作卡片</span>
          <input
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="按标题、项目、分类或产出筛选"
          />
        </label>

        <label className="wt-field wt-field-category">
          <span className="wt-field-label">按分类筛选</span>
          <select value={category} onChange={(event) => setCategory(event.target.value)}>
            <option value="">全部分类</option>
            {categories.map((key) => (
              <option key={key} value={key}>
                {CATEGORY_LABELS[key] || key}
              </option>
            ))}
          </select>
        </label>

        <div className="wt-toolbar-actions">
          <button type="button" className="ghost" onClick={() => navigate('records')}>
            <FileSearch size={16} aria-hidden="true" />
            查看原始记录
          </button>
          <button
            type="button"
            className="ghost"
            onClick={() => void runExtract()}
            disabled={busy !== null}
          >
            <Sparkles size={16} aria-hidden="true" />
            {busy === 'extract' ? '归纳中…' : '增量归纳新活动'}
          </button>
          <button
            type="button"
            onClick={requestGenerate}
            disabled={busy !== null}
          >
            <RefreshCw size={16} aria-hidden="true" />
            {busy === 'generate' ? '生成中…' : '重新生成今日卡片'}
          </button>
          <button type="button" className="primary" onClick={() => setManualOpen(true)}>
            <Plus size={16} aria-hidden="true" />
            手动记录工作
          </button>
        </div>
      </div>

      <div className="panel wt-panel">
        <header className="wt-panel-head">
          <h2 className="wt-panel-title">{date} 工作时间轴</h2>
          <span className="muted wt-count" aria-live="polite">
            {countText}
          </span>
        </header>

        {refreshing && cards.length > 0 && (
          <p className="muted wt-refreshing" role="status">
            正在更新…
          </p>
        )}

        <div className="wt-panel-body">
          {status === 'error' ? (
            <div className="wt-state wt-state-error" role="alert">
              <p>加载工作时间轴失败：{loadError}</p>
              <button type="button" onClick={reload}>
                重试
              </button>
            </div>
          ) : status === 'loading' && cards.length === 0 ? (
            <div className="wt-state" role="status">
              <p className="muted">加载中…</p>
              <div className="wt-skeleton" aria-hidden="true">
                <span />
                <span />
                <span />
              </div>
            </div>
          ) : cards.length === 0 ? (
            <div className="wt-state wt-empty">
              <h3 className="wt-section-title">这一天还没有工作卡片</h3>
              <p className="muted">
                {llmConfigured
                  ? '点击上方「手动记录工作」添加一条，或立即汇总当日活动自动生成。'
                  : '未配置 LLM 时可以直接手动记录工作；配置完成后也能自动汇总当日活动。'}
              </p>
              <div className="wt-state-actions">
                {llmConfigured ? (
                  <button type="button" onClick={requestGenerate} disabled={busy !== null}>
                    立即生成今日卡片
                  </button>
                ) : (
                  <button type="button" onClick={() => navigate('settings')}>
                    前往配置 LLM
                  </button>
                )}
              </div>
            </div>
          ) : filtered.length === 0 ? (
            <p className="wt-state muted">
              {query.trim()
                ? `没有匹配「${query.trim()}」的工作卡片`
                : '没有符合当前筛选的工作卡片'}
            </p>
          ) : (
            <ul className="wt-list" onKeyDown={handleListKeyDown}>
              {filtered.map((card) => {
                const title = cardTitle(card)
                const outputs = normalizeKeyOutputs(card.key_outputs)
                const preview = outputs.slice(0, 3)
                const more = outputs.length - preview.length
                const label = categoryLabel(card.category)
                return (
                  <li className="wt-node" key={card.id}>
                    <span className="wt-marker" aria-hidden="true" />
                    <div className="wt-node-body">
                      <div className="wt-node-meta">
                        <span className="wt-time">{cardTimeLabel(card)}</span>
                        {isManualCard(card) && (
                          <span className="wt-pill wt-pill-manual">手动记录</span>
                        )}
                        {card.project && <span className="wt-pill">{card.project}</span>}
                        {label && <span className="wt-pill">{label}</span>}
                      </div>
                      <article className="wt-card">
                        <button
                          type="button"
                          className="wt-card-open"
                          aria-label={`查看卡片详情：${title}`}
                          onClick={() => setDrawerCard(card)}
                        >
                          <span className="wt-card-title">{title}</span>
                          {card.summary && <span className="wt-card-summary">{card.summary}</span>}
                          {preview.length > 0 && (
                            <span className="wt-card-outputs">
                              {preview.map((entry, index) => (
                                <span className="wt-output-pill" key={`${entry}-${index}`}>
                                  {entry}
                                </span>
                              ))}
                              {more > 0 && <span className="wt-output-more">+{more} 项</span>}
                            </span>
                          )}
                        </button>
                        <button
                          type="button"
                          className="ghost wt-icon-btn"
                          aria-label={`删除工作卡片：${title}`}
                          onClick={() => setPendingDelete(card)}
                        >
                          <Trash2 size={16} aria-hidden="true" />
                        </button>
                      </article>
                    </div>
                  </li>
                )
              })}
            </ul>
          )}
        </div>
      </div>

      {drawerCard && (
        <DetailDrawer
          key={String(drawerCard.id)}
          card={drawerCard}
          notify={notify}
          onClose={() => setDrawerCard(null)}
          onRequestDelete={(card) => setPendingDelete(card)}
        />
      )}

      {manualOpen && (
        <ManualCardDialog
          date={date}
          notify={notify}
          setDirty={setDirty}
          onClose={() => setManualOpen(false)}
          onCreated={(result) => {
            setManualOpen(false)
            if (result.date && result.date !== date) setDate(result.date)
            reload()
          }}
        />
      )}

      {pendingRegenerate && (
        <ConfirmDialog
          title="重新生成今日工作卡片"
          description={`将重新生成 ${date} 的全部 AI 工作卡片，手工记录的卡片会保留，现有自动生成卡片会被覆盖。`}
          confirmLabel="确认重新生成"
          confirmClassName="primary"
          busy={busy === 'generate'}
          busyLabel="生成中…"
          onConfirm={() => void runGenerate()}
          onCancel={() => setPendingRegenerate(false)}
        />
      )}

      {pendingDelete && (
        <ConfirmDialog
          title="删除工作卡片"
          description={`将永久删除「${cardTitle(pendingDelete)}」这张${
            isManualCard(pendingDelete) ? '手动记录' : '自动生成'
          }的工作卡片，删除后无法恢复。`}
          confirmLabel="确认删除"
          confirmClassName="wt-danger"
          busy={deleting}
          busyLabel="删除中…"
          onConfirm={() => void confirmDelete()}
          onCancel={() => setPendingDelete(null)}
        />
      )}
    </section>
  )
}
