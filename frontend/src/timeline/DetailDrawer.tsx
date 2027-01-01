import { X } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { apiErrorMessage, fetchItemDetail } from './api'
import {
  cardText,
  cardTimeLabel,
  categoryLabel,
  detailExtraText,
  detailSections,
  formatTimestamp,
  isManualCard,
  normalizeKeyOutputs,
  normalizeSourceRefs,
  sourceLabel,
} from './cardModel'
import { Dialog } from './Dialog'
import type { WorkCard } from './types'

interface LoadState {
  status: 'loading' | 'ready' | 'error'
  item?: Record<string, unknown>
  error?: string
}

interface DetailDrawerProps {
  card: WorkCard
  onClose: () => void
  onRequestDelete: (card: WorkCard) => void
  notify: (message: string) => void
}

export function DetailDrawer({ card, onClose, onRequestDelete, notify }: DetailDrawerProps) {
  const [detail, setDetail] = useState<LoadState>({ status: 'loading' })
  const [detailRetry, setDetailRetry] = useState(0)
  const [detailRefs, setDetailRefs] = useState<ReturnType<typeof normalizeSourceRefs>>([])
  const [evidence, setEvidence] = useState<Record<string, LoadState>>({})
  const [evidenceRetry, setEvidenceRetry] = useState(0)
  const requestedRefs = useRef(new Set<string>())

  useEffect(() => {
    let cancelled = false
    setDetail({ status: 'loading' })
    fetchItemDetail('work_card', card.id)
      .then((res) => {
        if (cancelled) return
        const item = res.item ?? {}
        setDetail({ status: 'ready', item })
        setDetailRefs(normalizeSourceRefs(item.source_refs))
      })
      .catch((error: unknown) => {
        if (!cancelled) setDetail({ status: 'error', error: apiErrorMessage(error) })
      })
    return () => {
      cancelled = true
    }
  }, [card.id, detailRetry])

  const cardRefs = useMemo(() => normalizeSourceRefs(card.source_refs), [card.source_refs])
  const refs = detailRefs.length ? detailRefs : cardRefs

  useEffect(() => {
    let cancelled = false
    for (const ref of refs) {
      const key = `${ref.source}:${ref.id}`
      if (requestedRefs.current.has(key)) continue
      requestedRefs.current.add(key)
      setEvidence((prev) => ({ ...prev, [key]: { status: 'loading' } }))
      fetchItemDetail(ref.source, ref.id)
        .then((res) => {
          if (cancelled) return
          setEvidence((prev) => ({ ...prev, [key]: { status: 'ready', item: res.item ?? {} } }))
        })
        .catch((error: unknown) => {
          if (cancelled) return
          setEvidence((prev) => ({
            ...prev,
            [key]: { status: 'error', error: apiErrorMessage(error) },
          }))
        })
    }
    return () => {
      cancelled = true
    }
  }, [refs, evidenceRetry])

  const outputs = normalizeKeyOutputs(card.key_outputs)
  const detailItem = detail.item ?? null
  const outputsForDisplay = outputs.length
    ? outputs
    : normalizeKeyOutputs(detailItem?.key_outputs)
  const summary = String(card.summary ?? '') || String(detailItem?.summary ?? '')
  const extraText = detailExtraText(detailItem, summary)
  const title = card.title || '(无标题)'
  const createdAt = formatTimestamp(detailItem?.created_at)
  const generatedBy = String(detailItem?.generated_by ?? '').trim()
  const failedEvidence = Object.entries(evidence).filter(([, state]) => state.status === 'error')

  async function copyBody() {
    const parts = [cardText({ ...card, summary: summary || undefined })]
    if (extraText) parts.push(extraText)
    const text = parts.filter(Boolean).join('\n\n')
    try {
      await navigator.clipboard.writeText(text)
      notify('已复制正文')
    } catch {
      notify('复制失败，请手动选择正文')
    }
  }

  function retryEvidence() {
    requestedRefs.current.clear()
    setEvidence({})
    setEvidenceRetry((count) => count + 1)
  }

  return (
    <Dialog labelledBy="wt-drawer-title" className="wt-drawer" onClose={onClose} initialFocus="container">
      <header className="wt-drawer-head">
        <div className="wt-drawer-head-text">
          <div className="wt-node-meta">
            <span className="wt-pill">{sourceLabel('work_card')}</span>
            {isManualCard(card) && <span className="wt-pill wt-pill-manual">手动记录</span>}
            <span className="wt-time">{cardTimeLabel(card)}</span>
            {card.project && <span className="wt-pill">{card.project}</span>}
            {categoryLabel(card.category) && (
              <span className="wt-pill">{categoryLabel(card.category)}</span>
            )}
          </div>
          <h2 id="wt-drawer-title" className="wt-drawer-title">
            {title}
          </h2>
        </div>
        <button type="button" className="ghost wt-icon-btn" aria-label="关闭详情" onClick={onClose}>
          <X size={16} aria-hidden="true" />
        </button>
      </header>

      <div className="wt-drawer-body">
        {summary && (
          <section className="wt-section">
            <h3 className="wt-section-title">工作内容</h3>
            <p className="wt-pre">{summary}</p>
          </section>
        )}

        {outputsForDisplay.length > 0 && (
          <section className="wt-section">
            <h3 className="wt-section-title">关键产出</h3>
            <ul className="wt-output-list">
              {outputsForDisplay.map((entry, index) => (
                <li key={`${entry}-${index}`}>{entry}</li>
              ))}
            </ul>
          </section>
        )}

        {detail.status === 'loading' && (
          <p className="muted" role="status">
            加载详情中…
          </p>
        )}

        {detail.status === 'error' && (
          <div className="wt-inline-error">
            <span>详情加载失败：{detail.error}</span>
            <button type="button" className="ghost" onClick={() => setDetailRetry((count) => count + 1)}>
              重试
            </button>
          </div>
        )}

        {extraText && (
          <section className="wt-section">
            <h3 className="wt-section-title">完整记录</h3>
            <p className="wt-pre">{extraText}</p>
          </section>
        )}

        <section className="wt-section">
          <h3 className="wt-section-title">原始证据</h3>
          {refs.length === 0 ? (
            <p className="muted">这张卡片没有关联的原始记录。</p>
          ) : (
            <div className="wt-evidence-list">
              {refs.map((ref) => {
                const key = `${ref.source}:${ref.id}`
                const state = evidence[key]
                const sections = state?.status === 'ready' ? detailSections(state.item, ref.source) : []
                return (
                  <article className="wt-evidence" key={key}>
                    <div className="wt-node-meta">
                      <span className="wt-pill">{sourceLabel(ref.source)}</span>
                      <span className="muted">#{ref.id}</span>
                    </div>
                    {state?.status === 'error' ? (
                      <p className="wt-inline-error-text">原始记录加载失败：{state.error}</p>
                    ) : state?.status === 'ready' ? (
                      sections.length ? (
                        sections.map((section, index) => (
                          <div className="wt-evidence-part" key={`${key}-${index}`}>
                            {section.heading && (
                              <div className="wt-evidence-heading">{section.heading}</div>
                            )}
                            <p className="wt-pre">{section.text}</p>
                          </div>
                        ))
                      ) : (
                        <p className="muted">这条原始记录没有可展示的正文。</p>
                      )
                    ) : (
                      <p className="muted">加载原始记录中…</p>
                    )}
                  </article>
                )
              })}
              {failedEvidence.length > 0 && (
                <button type="button" className="ghost" onClick={retryEvidence}>
                  重试加载原始记录
                </button>
              )}
            </div>
          )}
        </section>

        {detailItem && (createdAt || generatedBy) && (
          <section className="wt-section">
            <h3 className="wt-section-title">记录信息</h3>
            <dl className="wt-meta-list">
              {createdAt && (
                <div className="wt-meta-row">
                  <dt className="muted">创建时间</dt>
                  <dd className="wt-num">{createdAt}</dd>
                </div>
              )}
              {generatedBy && (
                <div className="wt-meta-row">
                  <dt className="muted">生成方式</dt>
                  <dd>{generatedBy}</dd>
                </div>
              )}
            </dl>
          </section>
        )}
      </div>

      <footer className="wt-drawer-foot">
        <button type="button" className="wt-danger" onClick={() => onRequestDelete(card)}>
          删除卡片
        </button>
        <div className="wt-drawer-foot-right">
          <button type="button" onClick={() => void copyBody()}>
            复制正文
          </button>
          <button type="button" onClick={onClose}>
            关闭
          </button>
        </div>
      </footer>
    </Dialog>
  )
}
