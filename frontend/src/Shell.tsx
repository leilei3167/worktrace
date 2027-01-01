import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { Dialog, DropdownMenu } from 'radix-ui'
import {
  LayoutDashboard,
  ListTree,
  NotebookPen,
  Search,
  MessagesSquare,
  Bot,
  Settings2,
  ChevronsUpDown,
  AudioLines,
  RefreshCw,
  ArrowRight,
  ShieldCheck,
  Pause,
  Play,
  X,
} from 'lucide-react'
import { Button } from './ui/button'
import { dayKey } from './Overview'
import type { Page, PageProps } from './shared'

const pages = {
  overview: ['工作总览', LayoutDashboard],
  timeline: ['工作时间轴', ListTree],
  reports: ['日报与周报', NotebookPen],
  records: ['原始记录', Search],
  ai: ['AI 对话', Bot],
  im: ['飞书与邮件', MessagesSquare],
  settings: ['配置中心', Settings2],
} as const
const keys = Object.keys(pages) as Page[]
type Status = {
  version: string
  privacy_paused: boolean
  update?: { has_update: boolean; latest_version: string }
}
export type View = PageProps & { page: Page; query: string }

function Capture({
  notify,
  refresh,
  openUpdate,
}: {
  notify: PageProps['notify']
  refresh: () => void
  openUpdate: () => void
}) {
  const [status, setStatus] = useState<Status>()
  const [busy, setBusy] = useState(false)
  const [revision, update] = useState(0)
  const [dismissed, dismiss] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    async function load() {
      try {
        const r = await fetch('/api/status', { signal: controller.signal })
        if (!r.ok) throw Error()
        const data = await r.json()
        if (!controller.signal.aborted) setStatus(data)
      } catch {
        if (!controller.signal.aborted) setStatus(undefined)
      }
    }
    void load()
    const timer = setInterval(load, 15000)
    return () => {
      controller.abort()
      clearInterval(timer)
    }
  }, [revision])
  async function control(action: 'sync' | 'pause' | 'resume', minutes?: number) {
    setBusy(true)
    try {
      const r = await fetch(`/api/control/${action}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ minutes }),
      })
      if (!r.ok) throw Error()
      notify(action === 'sync' ? '同步完成' : action === 'resume' ? '已恢复采集' : `已暂停 ${minutes} 分钟`)
      refresh()
    } catch {
      notify('操作失败，请检查本地服务并重试')
    } finally {
      update((n) => n + 1)
      setBusy(false)
    }
  }
  const paused = status?.privacy_paused
  const latest = status?.update?.has_update && status.update.latest_version
  return (
    <>
      {latest && latest !== dismissed && (
        <div className="flex items-center">
          <button className="ghost text-xs" onClick={openUpdate}>
            发现新版本 {latest}
          </button>
          <button className="ghost" aria-label="稍后提醒" onClick={() => dismiss(latest)}>
            <X />
          </button>
        </div>
      )}
      <DropdownMenu.Root>
        <DropdownMenu.Trigger disabled={busy} className="capture">
          <i data-on={status && !paused} />
          <span>
            {busy ? '处理中…' : !status ? '等待连接' : paused ? '已暂停' : '采集中'}
            <small>WorkTrace {status?.version}</small>
          </span>
          <ChevronsUpDown />
        </DropdownMenu.Trigger>
        <DropdownMenu.Portal>
          <DropdownMenu.Content className="captureMenu" side="top" sideOffset={8}>
            <DropdownMenu.Item onSelect={() => control('pause', 30)}>
              <ShieldCheck />
              隐私模式 30 分钟
            </DropdownMenu.Item>
            <DropdownMenu.Item onSelect={() => (paused ? control('resume') : control('pause', 1440))}>
              {paused ? (
                <>
                  <Play />
                  恢复采集
                </>
              ) : (
                <>
                  <Pause />
                  暂停 24 小时
                </>
              )}
            </DropdownMenu.Item>
            <DropdownMenu.Item onSelect={() => control('sync')}>
              <RefreshCw />
              立即同步
            </DropdownMenu.Item>
          </DropdownMenu.Content>
        </DropdownMenu.Portal>
      </DropdownMenu.Root>
    </>
  )
}

export default function Shell({ children }: { children: (props: View) => ReactNode }) {
  const [page, setPage] = useState<Page>('overview')
  const [date, setDate] = useState(() => dayKey())
  const [dirty, setDirty] = useState(false)
  const [message, notify] = useState('')
  const [refresh, bump] = useState(0)
  const [open, setOpen] = useState(false)
  const [term, setTerm] = useState('')
  const [query, setQuery] = useState('')
  const navigate = useCallback(
    (next: Page, search = '') => {
      const warning =
        page === 'reports'
          ? '未保存的报告草稿会保留在此浏览器，确定离开？'
          : '当前修改尚未保存，放弃修改并离开？'
      if (next !== page && dirty && !window.confirm(warning)) return
      if (next !== page) setDirty(false)
      setPage(next)
      setQuery(search)
      setOpen(false)
      setTerm('')
    },
    [page, dirty],
  )
  useEffect(() => {
    function key(e: KeyboardEvent) {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        if (!document.querySelector('[aria-modal=true], [role=dialog], [role=alertdialog]')) setOpen(true)
      }
    }
    function leave(e: BeforeUnloadEvent) {
      if (dirty) {
        e.preventDefault()
        e.returnValue = true
      }
    }
    window.addEventListener('keydown', key)
    window.addEventListener('beforeunload', leave)
    return () => {
      window.removeEventListener('keydown', key)
      window.removeEventListener('beforeunload', leave)
    }
  }, [dirty])
  useEffect(() => {
    if (!message) return
    const timer = setTimeout(() => notify(''), 4000)
    return () => clearTimeout(timer)
  }, [message])
  function link(key: Page) {
    const [label, Icon] = pages[key]
    return (
      <button
        className="navLink ghost"
        key={key}
        aria-current={page === key ? 'page' : undefined}
        onClick={() => navigate(key)}
      >
        <Icon />
        <span>{label}</span>
      </button>
    )
  }
  return (
    <div className="workspace">
      <aside className="rail">
        <div className="brand">
          <i>
            <AudioLines />
          </i>
          WorkTrace
        </div>
        <nav aria-label="工作区">
          <p>工作台</p>
          {keys.slice(0, 3).map(link)}
          <p>轨迹库</p>
          {keys.slice(3, 6).map(link)}
        </nav>
        <div className="mt-auto">
          {link('settings')}
          <Capture
            notify={notify}
            openUpdate={() => navigate('settings', 'general')}
            refresh={() => bump((n) => n + 1)}
          />
        </div>
      </aside>
      <main className="desk">
        <header className="mast">
          <h1>{pages[page][0]}</h1>
          <Dialog.Root open={open} onOpenChange={setOpen}>
            <Dialog.Trigger asChild>
              <Button variant="outline" className="finder">
                <Search />
                搜索记录或跳转<kbd>Ctrl K</kbd>
              </Button>
            </Dialog.Trigger>
            <Dialog.Portal>
              <Dialog.Overlay className="veil" />
              <Dialog.Content className="palette" aria-describedby={undefined}>
                <Dialog.Title className="sr-only">搜索记录或跳转</Dialog.Title>
                <form
                  onSubmit={(e) => {
                    e.preventDefault()
                    navigate('records', term.trim())
                  }}
                >
                  <Search />
                  <input
                    autoFocus
                    type="search"
                    aria-label="搜索"
                    placeholder="输入关键词，回车搜索原始记录"
                    value={term}
                    onChange={(e) => setTerm(e.target.value)}
                  />
                  <Dialog.Close type="button" className="ghost" aria-label="关闭">
                    <X />
                  </Dialog.Close>
                </form>
                {term && (
                  <button className="ghost" onClick={() => navigate('records', term.trim())}>
                    <ArrowRight />
                    搜索“{term}”
                  </button>
                )}
                {keys
                  .filter((k) => pages[k][0].toLowerCase().includes(term.toLowerCase()))
                  .map((k) => {
                    const [title, Icon] = pages[k]
                    return (
                      <button key={k} className="ghost" onClick={() => navigate(k)}>
                        <Icon />
                        {title}
                      </button>
                    )
                  })}
              </Dialog.Content>
            </Dialog.Portal>
          </Dialog.Root>
        </header>
        <div className="stage">
          {children({ page, date, setDate, refresh, notify, navigate, query, setDirty })}
        </div>
      </main>
      {message && (
        <div className="notice" role="status">
          {message}
        </div>
      )}
    </div>
  )
}
