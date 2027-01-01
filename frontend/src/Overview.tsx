import { useEffect, useState } from 'react'
import { Dialog } from 'radix-ui'
import {
  ArrowRight,
  ChevronLeft,
  ChevronRight,
  Clock3,
  Coffee,
  GitCommitHorizontal,
  MessagesSquare,
  Bot,
  X,
  RefreshCw,
  FilePenLine,
} from 'lucide-react'
import type { PageProps } from './shared'
import { categoryLabel, normalizeKeyOutputs } from './timeline/cardModel'

type Card = {
  id: number
  title: string
  start_time: string
  end_time: string
  summary: string
  project: string
  category: string
  key_outputs?: string[]
  key_outputs_json?: string
  generated_by: string
}
type Collector = {
  name: string
  running: boolean
  enabled: boolean
  last_error: string
  captures_count?: number
  last_capture_method?: string
  last_trigger_reason?: string
  last_skip_reason?: string
}
type Dashboard = {
  date: string
  work_cards: Card[]
  status: { collectors: Record<string, Collector> }
  summary: {
    total_active_sec: number
    total_afk_sec: number
    live_duration?: { is_today: boolean; state: string }
    ai_sessions: unknown[]
    git_commits: unknown[]
    im_activities: { total: number }
    top_apps: { app_name: string; process_name: string; duration_sec: number; pct: number }[]
  }
}

export function dayKey(day = new Date()) {
  return [
    day.getFullYear(),
    String(day.getMonth() + 1).padStart(2, '0'),
    String(day.getDate()).padStart(2, '0'),
  ].join('-')
}
function duration(seconds: number) {
  return [seconds / 3600, (seconds / 60) % 60, seconds % 60]
    .map((v) => String(Math.floor(v)).padStart(2, '0'))
    .join(':')
}
function Metrics({ summary: s }: { summary: Dashboard['summary'] }) {
  const [ticks, setTicks] = useState(0)
  const state = s.live_duration?.is_today ? s.live_duration.state : ''
  useEffect(() => {
    setTicks(0)
    if (state !== 'active' && state !== 'afk') return
    const timer = setInterval(() => setTicks((n) => n + 1), 1000)
    return () => clearInterval(timer)
  }, [s, state])
  const metrics = [
    {
      label: '活跃时长',
      icon: Clock3,
      value: duration(s.total_active_sec + (state === 'active' ? ticks : 0)),
    },
    { label: '离开时长', icon: Coffee, value: duration(s.total_afk_sec + (state === 'afk' ? ticks : 0)) },
    { label: 'AI 对话', icon: Bot, value: s.ai_sessions.length },
    { label: '飞书与邮件', icon: MessagesSquare, value: s.im_activities.total },
    { label: 'Git 提交', icon: GitCommitHorizontal, value: s.git_commits.length },
  ]
  return (
    <div className="panel metrics">
      {metrics.map(({ label, icon: Icon, value }, i) => (
        <div key={label}>
          <span>
            <Icon />
            {label}
            {i === 0 && state && (
              <small>{{ active: '活跃', afk: '离开', paused: '暂停' }[state] ?? '待机'}</small>
            )}
          </span>
          <strong>{value}</strong>
        </div>
      ))}
    </div>
  )
}
function Entry({ card: c }: { card: Card }) {
  const time = c.start_time.slice(0, 5)
  const outputs = normalizeKeyOutputs(c.key_outputs ?? c.key_outputs_json)
  return (
    <Dialog.Root>
      <Dialog.Trigger className="entry ghost">
        <time>{time}</time>
        <span className="pin" />
        <span className="min-w-0">
          <span className="entryTitle">{c.title}</span>
          <span className="entrySummary">{c.summary}</span>
          <span className="tags">
            {c.project && <b>{c.project}</b>}
            {categoryLabel(c.category)} {c.generated_by === 'manual' && ' · 手动记录'}
          </span>
        </span>
        <ChevronRight />
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="veil" />
        <Dialog.Content className="detailSheet">
          <Dialog.Close aria-label="关闭" className="ghost float-right">
            <X />
          </Dialog.Close>
          <p className="muted">
            {time} {c.end_time && `至 ${c.end_time.slice(0, 5)}`} · {c.project}
          </p>
          <Dialog.Title>{c.title}</Dialog.Title>
          <Dialog.Description className="whitespace-pre-wrap">{c.summary}</Dialog.Description>
          {!!outputs.length && (
            <>
              <h3>关键产出</h3>
              <ul className="list-disc pl-5">
                {outputs.map((x, i) => (
                  <li key={i}>{x}</li>
                ))}
              </ul>
            </>
          )}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  )
}
export default function Overview({
  date,
  setDate,
  refresh,
  navigate,
}: Pick<PageProps, 'date' | 'setDate' | 'refresh' | 'navigate'>) {
  const [data, setData] = useState<Dashboard>()
  const [error, setError] = useState(false)
  const [retry, reload] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    async function load() {
      try {
        const response = await fetch(`/api/dashboard?date=${date}`, { signal: controller.signal })
        if (!response.ok) throw Error()
        const result = await response.json()
        if (!controller.signal.aborted) {
          setData(result)
          setError(false)
        }
      } catch {
        if (!controller.signal.aborted) setError(true)
      }
    }
    setError(false)
    void load()
    const sync = () => {
      if (!document.hidden && date === dayKey()) void load()
    }
    const timer = setInterval(sync, 15000)
    document.addEventListener('visibilitychange', sync)
    return () => {
      clearInterval(timer)
      controller.abort()
      document.removeEventListener('visibilitychange', sync)
    }
  }, [date, refresh, retry])
  const move = (n: number) => {
    const d = new Date(date + 'T12:00')
    d.setDate(d.getDate() + n)
    setDate(dayKey(d))
  }
  const apps = data?.summary.top_apps.slice(0, 8) ?? []
  const cards = data?.work_cards.slice().sort((a, b) => b.start_time.localeCompare(a.start_time)) ?? []
  return (
    <div className="overview">
      <div className="datebar flex flex-wrap items-center gap-2">
        <button aria-label="前一天" onClick={() => move(-1)}>
          <ChevronLeft />
        </button>
        <input
          aria-label="总览日期"
          type="date"
          value={date}
          onChange={(e) => e.target.value && setDate(e.target.value)}
        />
        <button aria-label="后一天" onClick={() => move(1)}>
          <ChevronRight />
        </button>
        <button onClick={() => setDate(dayKey())}>今天</button>
        <button aria-label="刷新总览" className="ghost" onClick={() => reload((n) => n + 1)}>
          <RefreshCw />
        </button>
        <button className="primary ml-auto" onClick={() => navigate('reports')}>
          <FilePenLine />
          写报告
        </button>
      </div>
      {error && (
        <p role="alert">
          总览加载失败，请检查本地服务。<button onClick={() => reload((n) => n + 1)}>重试</button>
        </p>
      )}
      {data?.date !== date ? (
        !error && (
          <div role="status" className="panel p-6">
            正在加载工作记录…
          </div>
        )
      ) : (
        <>
          <Metrics summary={data.summary} />
          <div className="overviewGrid">
            <section className="panel">
              <div className="panelHead">
                <h2>工作脉络</h2>
                <button className="ghost" onClick={() => navigate('timeline')}>
                  查看时间轴 <ArrowRight />
                </button>
              </div>
              {cards.map((c) => (
                <Entry key={c.id} card={c} />
              ))}
              {!cards.length && (
                <div className="blank">
                  当天还没有工作卡片。<button onClick={() => navigate('timeline')}>去时间轴添加记录</button>
                </div>
              )}
            </section>
            <div className="space-y-5 min-w-0">
              <section className="panel">
                <div className="panelHead">
                  <h2>应用耗时</h2>
                  <span className="muted">占活跃时长</span>
                </div>
                {!apps.length && <p className="blank">当天没有应用记录</p>}
                {apps.length > 0 && (
                  <div className="distribution">
                    {apps.map((app, i) => (
                      <div key={i} style={{ width: `${app.pct}%`, background: `var(--chart${i})` }} />
                    ))}
                  </div>
                )}
                {apps.map((app, i) => (
                  <div className="appRow" key={i}>
                    <i style={{ background: `var(--chart${i})` }} />
                    <span className="truncate">{app.app_name || app.process_name}</span>
                    <time>{duration(app.duration_sec)}</time>
                    <span className="muted text-right">{app.pct}%</span>
                  </div>
                ))}
              </section>
              <details className="panel health">
                <summary>采集器状态</summary>
                {Object.values(data.status.collectors).map((c) => (
                  <div key={c.name}>
                    <b>{c.name}</b> · {c.last_error || (c.running ? '运行中' : c.enabled ? '待命' : '已禁用')}
                    <p className="muted">
                      {[
                        c.captures_count != null ? `捕获 ${c.captures_count} 次` : '',
                        c.last_capture_method,
                        c.last_trigger_reason,
                        c.last_skip_reason,
                      ]
                        .filter(Boolean)
                        .join(' · ')}
                    </p>
                  </div>
                ))}
              </details>
            </div>
          </div>
        </>
      )}
    </div>
  )
}
