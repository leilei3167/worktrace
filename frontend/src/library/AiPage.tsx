import { useEffect, useRef, useState } from 'react'
import type { PageProps } from '../shared'
import DetailDrawer, { useDetailDrawer, type DrawerTarget } from './Drawer'
import {
  errorMessage,
  fetchAiSessions,
  formatTimestamp,
  sortNewestFirst,
  type AiSession,
} from './api'
import { EmptyNotice, ErrorNotice, LoadingNotice, Pill } from './ui'

const AI_TOOLS = [
  { value: '', label: '全部 AI 工具' },
  { value: 'agy', label: 'Antigravity (agy)' },
  { value: 'dsh', label: 'DSH (dsh)' },
  { value: 'codex', label: 'Codex' },
  { value: 'claude', label: 'Claude Code' },
  { value: 'pi', label: 'Pi Agent (pi)' },
]

type LoadState =
  | { status: 'loading' }
  | { status: 'error'; message: string }
  | { status: 'ready'; sessions: AiSession[] }

function sessionTarget(session: AiSession): DrawerTarget {
  return {
    source: 'ai_session',
    id: session.id,
    item: {
      id: session.id,
      timestamp: session.updated_at || session.started_at || '',
      title: session.title || String(session.id),
      meta: {
        tool: session.tool || '',
        workspace_path: session.workspace_path || '',
      },
      turns: session.turns || [],
    },
  }
}

export interface AiPageProps extends PageProps {
  query: string
}

export default function AiPage({ query, refresh, notify }: AiPageProps) {
  const [tool, setTool] = useState('')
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
      setTool('')
      setStartDate('')
      setEndDate('')
      setQueryText(query)
      setAppliedQuery(query)
    }
  }, [query])

  useEffect(() => {
    let cancelled = false
    setState({ status: 'loading' })
    fetchAiSessions({
      tool,
      startDate,
      endDate,
      q: appliedQuery,
      limit: 30,
    })
      .then((data) => {
        if (cancelled) return
        setState({ status: 'ready', sessions: sortNewestFirst(data.sessions) })
      })
      .catch((err) => {
        if (cancelled) return
        setState({ status: 'error', message: errorMessage(err) })
      })
    return () => {
      cancelled = true
    }
  }, [tool, startDate, endDate, appliedQuery, refresh, nonce])

  const [tools, setTools] = useState(AI_TOOLS)
  useEffect(() => {
    const controller = new AbortController()
    fetch('/api/ai-sources/tools', {signal: controller.signal})
      .then(response => response.json())
      .then(({tools}: {tools?: {id:string; name:string}[]}) => {
        if (tools?.length) setTools([AI_TOOLS[0], ...tools.map(t => ({value:t.id, label:t.name}))])
      })
      .catch(() => setTools(AI_TOOLS))
    return () => controller.abort()
  }, [refresh])

  const submit = () => {
    setAppliedQuery(queryText.trim())
    setNonce((n) => n + 1)
  }

  return (
    <section className="wt-lib" aria-label="AI 对话">
      <div className="wt-toolbar panel">
        <div className="wt-toolbar-row">
          <label className="wt-field">
            <span>AI 工具</span>
            <select
              aria-label="AI 工具"
              value={tool}
              onChange={(event) => setTool(event.target.value)}
            >
              {tools.map((item) => (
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
            aria-label="搜索 AI 对话"
            placeholder="搜索对话标题、工作区或内容…"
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
          <h2>AI 对话记录</h2>
          <span className="muted">
            {state.status === 'ready' ? `${state.sessions.length} 条` : ''}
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
          {state.status === 'ready' && state.sessions.length === 0 && (
            <EmptyNotice>
              暂无匹配的 AI 对话记录。可调整筛选条件，或在设置中确认已开启 AI 采集。
            </EmptyNotice>
          )}
          {state.status === 'ready' && state.sessions.length > 0 && (
            <ul className="wt-rows">
              {state.sessions.map((session) => {
                const turnCount = (session.turns || []).length || session.turn_count || 0
                return (
                  <li key={session.id}>
                    <button
                      type="button"
                      className="wt-row"
                      onClick={(event) =>
                        drawer.openDetail(sessionTarget(session), event.currentTarget)
                      }
                    >
                      <span className="wt-row-head">
                        <Pill title={session.tool || ''}>
                          {session.tool || 'AI 工具'}
                        </Pill>
                        <span className="wt-time">
                          {formatTimestamp(session.updated_at || session.started_at || '')}
                        </span>
                        <span className="wt-session-count">{turnCount} 轮</span>
                        <span className="wt-detail-hint">查看详情 →</span>
                      </span>
                      <span className="wt-row-title">
                        {session.title || String(session.id)}
                      </span>
                      <span className="wt-row-detail">
                        {session.workspace_path || '无工作区路径'}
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
