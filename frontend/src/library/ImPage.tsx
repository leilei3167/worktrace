import { useEffect, useRef, useState } from 'react'
import type { PageProps } from '../shared'
import DetailDrawer, { useDetailDrawer, type DrawerTarget } from './Drawer'
import {
  errorMessage,
  fetchImRecords,
  formatTimestamp,
  sortNewestFirst,
  type ImRecord,
} from './api'
import { EmptyNotice, ErrorNotice, LoadingNotice, Pill } from './ui'

const PLATFORMS = [
  { value: '', label: '全部平台' },
  { value: 'feishu', label: '飞书' },
  { value: 'imap', label: 'IMAP 邮箱' },
]

const CATEGORIES = [
  { value: '', label: '全部分类' },
  { value: 'chat', label: '单聊' },
  { value: 'group_chat', label: '群聊' },
  { value: 'doc', label: '文档' },
  { value: 'mail', label: '邮件' },
  { value: 'meeting', label: '会议' },
  { value: 'task', label: '任务' },
]

function labelOf(
  options: { value: string; label: string }[],
  value: string | undefined,
  fallback: string,
): string {
  const found = options.find((item) => item.value && item.value === value)
  return found ? found.label : value || fallback
}

function directionBadge(direction: string | undefined): {
  text: string
  participated: boolean
} | null {
  const dir = String(direction || '').toLowerCase()
  if (dir === 'sent' || dir === 'mixed') return { text: '已参与', participated: true }
  if (dir === 'viewed') return { text: '仅浏览', participated: false }
  if (dir) return { text: dir, participated: false }
  return null
}

type LoadState =
  | { status: 'loading' }
  | { status: 'error'; message: string }
  | { status: 'ready'; records: ImRecord[] }

function recordTarget(record: ImRecord): DrawerTarget {
  return {
    source: 'im_activity',
    id: record.id,
    item: {
      id: record.id,
      timestamp: record.timestamp || '',
      title: record.peer_or_channel || '未知对象',
      platform: record.platform,
      category: record.category,
      peer_or_channel: record.peer_or_channel,
      summary_text: record.summary_text,
      summary: record.summary,
      content: record.content,
    },
  }
}

export interface ImPageProps extends PageProps {
  query: string
}

export default function ImPage({ query, refresh, notify }: ImPageProps) {
  const [platform, setPlatform] = useState('')
  const [category, setCategory] = useState('')
  const [startDate, setStartDate] = useState('')
  const [endDate, setEndDate] = useState('')
  const [queryText, setQueryText] = useState(query)
  const [appliedQuery, setAppliedQuery] = useState(query)
  const [nonce, setNonce] = useState(0)
  const [state, setState] = useState<LoadState>({ status: 'loading' })
  const lastPropQuery = useRef(query)
  const drawer = useDetailDrawer()

  useEffect(() => {
    if (query !== lastPropQuery.current) {
      lastPropQuery.current = query
      setPlatform('')
      setCategory('')
      setStartDate('')
      setEndDate('')
      setQueryText(query)
      setAppliedQuery(query)
    }
  }, [query])

  useEffect(() => {
    let cancelled = false
    setState({ status: 'loading' })
    fetchImRecords({
      platform,
      category,
      startDate,
      endDate,
      q: appliedQuery,
      limit: 50,
    })
      .then((data) => {
        if (cancelled) return
        setState({ status: 'ready', records: sortNewestFirst(data.records) })
      })
      .catch((err) => {
        if (cancelled) return
        setState({ status: 'error', message: errorMessage(err) })
      })
    return () => {
      cancelled = true
    }
  }, [platform, category, startDate, endDate, appliedQuery, refresh, nonce])

  const submit = () => {
    setAppliedQuery(queryText.trim())
    setNonce((n) => n + 1)
  }

  return (
    <section className="wt-lib" aria-label="飞书与邮件">
      <div className="wt-toolbar panel">
        <div className="wt-toolbar-row">
          <label className="wt-field">
            <span>平台</span>
            <select
              aria-label="平台"
              value={platform}
              onChange={(event) => setPlatform(event.target.value)}
            >
              {PLATFORMS.map((item) => (
                <option key={item.value} value={item.value}>
                  {item.label}
                </option>
              ))}
            </select>
          </label>
          <label className="wt-field">
            <span>分类</span>
            <select
              aria-label="分类"
              value={category}
              onChange={(event) => setCategory(event.target.value)}
            >
              {CATEGORIES.map((item) => (
                <option key={item.value} value={item.value}>
                  {item.label}
                </option>
              ))}
            </select>
          </label>
          <label className="wt-field">
            <span>开始日期</span>
            <input
              type="date"
              aria-label="开始日期"
              value={startDate}
              onChange={(event) => setStartDate(event.target.value)}
            />
          </label>
          <label className="wt-field">
            <span>结束日期</span>
            <input
              type="date"
              aria-label="结束日期"
              value={endDate}
              onChange={(event) => setEndDate(event.target.value)}
            />
          </label>
          <input
            type="search"
            className="wt-grow"
            aria-label="搜索飞书与邮件"
            placeholder="搜索联系人、群名或摘要…"
            value={queryText}
            onChange={(event) => setQueryText(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter') {
                event.preventDefault()
                submit()
              }
            }}
          />
          <button type="button" className="ghost" onClick={submit}>
            查询
          </button>
        </div>
      </div>

      <div className="wt-panel panel">
        <header className="wt-panel-head">
          <h2>飞书与邮件</h2>
          <span className="muted">
            {state.status === 'ready' ? `${state.records.length} 条` : ''}
          </span>
        </header>
        <div className="wt-list">
          {state.status === 'loading' && <LoadingNotice />}
          {state.status === 'error' && (
            <ErrorNotice
              message={state.message}
              onRetry={() => setNonce((n) => n + 1)}
            />
          )}
          {state.status === 'ready' && state.records.length === 0 && (
            <EmptyNotice>
              暂无匹配的飞书或邮件记录。可调整筛选条件，或在设置中确认已配置飞书与邮箱采集。
            </EmptyNotice>
          )}
          {state.status === 'ready' && state.records.length > 0 && (
            <ul className="wt-rows">
              {state.records.map((record, index) => {
                const badge = directionBadge(record.direction)
                return (
                  <li key={record.id ?? index}>
                    <button
                      type="button"
                      className="wt-row"
                      onClick={(event) =>
                        drawer.openDetail(recordTarget(record), event.currentTarget)
                      }
                    >
                      <span className="wt-row-head">
                        <Pill>{labelOf(PLATFORMS, record.platform, '未知平台')}</Pill>
                        <Pill>{labelOf(CATEGORIES, record.category, '未知分类')}</Pill>
                        {badge && (
                          <span
                            className={
                              badge.participated
                                ? 'wt-badge wt-badge-participated'
                                : 'wt-badge'
                            }
                          >
                            {badge.text}
                          </span>
                        )}
                        <span className="wt-time">
                          {formatTimestamp(record.timestamp || '')}
                        </span>
                        <span className="wt-detail-hint">查看详情 →</span>
                      </span>
                      <span className="wt-row-title">
                        {record.peer_or_channel || '未知对象'}
                      </span>
                      <span className="wt-row-detail">
                        {record.summary_text || record.summary || record.content || ''}
                      </span>
                    </button>
                  </li>
                )
              })}
            </ul>
          )}
        </div>
      </div>

      {drawer.target && (
        <DetailDrawer
          target={drawer.target}
          notify={notify}
          onClose={drawer.closeDetail}
          onDeleted={() => {
            drawer.closeDetail()
            setNonce((n) => n + 1)
          }}
        />
      )}
    </section>
  )
}
