import { useEffect, useRef, useState } from 'react'
import type { PageProps } from '../shared'
import {
  errorMessage,
  fetchSearch,
  fetchTimeline,
  formatTimestamp,
  itemTimestamp,
  sortNewestFirst,
  sourceLabel,
  type Granularity,
  type SearchResult,
  type TimelineItem,
} from './api'
import { EmptyNotice, ErrorNotice, LoadingNotice, Pill } from './ui'
import DetailDrawer, { useDetailDrawer } from './Drawer'

const SOURCE_FILTERS: { value: string; label: string }[] = [
  { value: 'window', label: '窗口活动' },
  { value: 'ocr', label: '屏幕OCR' },
  { value: 'input', label: '输入框文本' },
  { value: 'clipboard', label: '剪贴板' },
  { value: 'ai', label: 'AI对话' },
  { value: 'im', label: '飞书/邮件' },
  { value: 'git', label: 'Git/文件' },
  { value: 'card', label: '工作卡片' },
]

export interface RecordRow {
  key: string
  source: string
  id: number | string | undefined
  timestamp: string
  title: string
  detail: string
  duration: string
  sessionTag: string
  item: TimelineItem & SearchResult
}

function timelineRow(item: TimelineItem, index: number): RecordRow {
  const source = item.source || item.source_type || 'record'
  const meta = (item.meta || {}) as Record<string, unknown>
  const title = item.title || item.summary || '(无标题)'
  const sessionTitle = String(meta.session_title || '').trim()
  return {
    key: `tl-${source}-${item.id ?? index}`,
    source,
    id: item.id,
    timestamp: itemTimestamp(item),
    title,
    detail: item.detail || item.full_detail || '',
    duration: item.duration_formatted || '',
    sessionTag:
      source === 'ai_turn' && sessionTitle && sessionTitle !== title
        ? sessionTitle
        : '',
    item,
  }
}

function searchRow(result: SearchResult, index: number): RecordRow {
  const source = result.source_type || 'record'
  const id = result.source_id ?? result.id
  return {
    key: `se-${source}-${id ?? index}`,
    source,
    id,
    timestamp: result.timestamp || '',
    title: result.title || '(无标题)',
    detail: result.body || result.snippet || result.content || '',
    duration: '',
    sessionTag: '',
    item: result,
  }
}

type LoadState =
  | { status: 'loading' }
  | { status: 'error'; message: string }
  | { status: 'ready'; mode: 'timeline' | 'search'; count: number; rows: RecordRow[] }

export interface RecordsPageProps extends PageProps {
  query: string
}

export default function RecordsPage({
  date,
  setDate,
  query,
  refresh,
  notify,
}: RecordsPageProps) {
  const drawer = useDetailDrawer()
  const [granularity, setGranularity] = useState<Granularity>('session')
  const [sources, setSources] = useState<string[]>([])
  const [searchText, setSearchText] = useState(query)
  const [submitted, setSubmitted] = useState(query)
  const [nonce, setNonce] = useState(0)
  const [state, setState] = useState<LoadState>({ status: 'loading' })
  const lastPropQuery = useRef(query)

  useEffect(() => {
    if (query !== lastPropQuery.current) {
      lastPropQuery.current = query
      setSearchText(query)
      setSubmitted(query)
      setSources([])
    }
  }, [query])

  useEffect(() => {
    let cancelled = false
    setState({ status: 'loading' })
    const run = async () => {
      try {
        if (submitted) {
          const data = await fetchSearch({ q: submitted, sources })
          if (cancelled) return
          setState({
            status: 'ready',
            mode: 'search',
            count: data.count,
            rows: sortNewestFirst(data.results).map(searchRow),
          })
        } else {
          const data = await fetchTimeline({ date, granularity, sources })
          if (cancelled) return
          setState({
            status: 'ready',
            mode: 'timeline',
            count: data.count,
            rows: sortNewestFirst(data.items).map(timelineRow),
          })
        }
      } catch (err) {
        if (cancelled) return
        setState({ status: 'error', message: errorMessage(err) })
      }
    }
    void run()
    return () => {
      cancelled = true
    }
  }, [date, granularity, sources, submitted, refresh, nonce])

  const submitSearch = () => {
    setSubmitted(searchText.trim())
    setNonce((n) => n + 1)
  }

  const resetSearch = () => {
    setSearchText('')
    setSubmitted('')
    setSources([])
    setNonce((n) => n + 1)
  }

  const toggleSource = (value: string, checked: boolean) => {
    setSources((prev) =>
      checked ? [...prev, value] : prev.filter((item) => item !== value),
    )
  }

  const title =
    state.status === 'ready' && state.mode === 'search'
      ? `检索结果：${submitted}`
      : `${date} 工作时间线`

  return (
    <section className="wt-lib" aria-label="原始记录">
      <div className="wt-toolbar panel">
        <div className="wt-toolbar-row">
          <label className="wt-field">
            <span>日期</span>
            <input
              type="date"
              aria-label="日期"
              value={date}
              onChange={(event) => {
                if (event.target.value) setDate(event.target.value)
              }}
            />
          </label>
          <div className="wt-segmented" role="group" aria-label="时间线粒度">
            <button
              type="button"
              className="wt-seg"
              aria-pressed={granularity === 'session'}
              onClick={() => setGranularity('session')}
            >
              合并会话
            </button>
            <button
              type="button"
              className="wt-seg"
              aria-pressed={granularity === 'raw'}
              onClick={() => setGranularity('raw')}
            >
              原始明细
            </button>
          </div>
          <input
            type="search"
            className="wt-grow"
            aria-label="全文检索"
            placeholder="输入关键词进行全文检索（支持中文，如：日报、飞书）"
            value={searchText}
            onChange={(event) => setSearchText(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter') {
                event.preventDefault()
                submitSearch()
              }
            }}
          />
          <button type="button" className="ghost" onClick={submitSearch}>
            检索
          </button>
          <button type="button" className="ghost" onClick={resetSearch}>
            重置
          </button>
        </div>
        <fieldset className="wt-source-filters">
          <legend>来源过滤</legend>
          {SOURCE_FILTERS.map((item) => (
            <label key={item.value} className="wt-chip">
              <input
                type="checkbox"
                checked={sources.includes(item.value)}
                onChange={(event) => toggleSource(item.value, event.target.checked)}
              />
              {item.label}
            </label>
          ))}
        </fieldset>
      </div>

      <div className="wt-panel panel">
        <header className="wt-panel-head">
          <h2>{title}</h2>
          <span className="muted">
            {state.status === 'ready' ? `${state.count} 条` : ''}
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
          {state.status === 'ready' && state.rows.length === 0 && (
            <EmptyNotice>
              {state.mode === 'search'
                ? `未找到匹配「${submitted}」的记录，可调整关键词或来源过滤。`
                : '该日期暂无时间线记录。可切换到其他日期，或检查采集是否已开启。'}
            </EmptyNotice>
          )}
          {state.status === 'ready' && state.rows.length > 0 && (
            <ul className="wt-rows">
              {state.rows.map((row) => (
                <li key={row.key}>
                  <button
                    type="button"
                    className="wt-row"
                    onClick={(event) =>
                      drawer.openDetail(
                        {
                          source: row.source,
                          id: row.id,
                          item: row.item,
                        },
                        event.currentTarget,
                      )
                    }
                  >
                    <span className="wt-row-head">
                      <Pill title={row.source}>{sourceLabel(row.source)}</Pill>
                      <span className="wt-time">{formatTimestamp(row.timestamp)}</span>
                      {row.duration && <span className="muted">· {row.duration}</span>}
                      {row.sessionTag && (
                        <span className="wt-session-tag" title={row.sessionTag}>
                          会话: {row.sessionTag}
                        </span>
                      )}
                      <span className="wt-detail-hint">查看详情 →</span>
                    </span>
                    <span className="wt-row-title">{row.title}</span>
                    {row.detail && <span className="wt-row-detail">{row.detail}</span>}
                  </button>
                </li>
              ))}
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
