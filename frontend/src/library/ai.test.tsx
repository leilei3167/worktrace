import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import Library from './index'

interface StubResponse {
  ok?: boolean
  status?: number
  body: unknown
}

function stubFetch(handler: (url: string) => StubResponse) {
  const calls: string[] = []
  const fn = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input)
    calls.push(url)
    const res = handler(url)
    return {
      ok: res.ok !== false,
      status: res.status ?? (res.ok === false ? 500 : 200),
      json: async () => res.body,
      text: async () => JSON.stringify(res.body),
    }
  })
  vi.stubGlobal('fetch', fn)
  return { calls, fn }
}

function props(overrides: Partial<Parameters<typeof Library>[0]> = {}) {
  return {
    page: 'ai' as const,
    query: '',
    date: '2027-01-05',
    setDate: vi.fn(),
    navigate: vi.fn(),
    refresh: 0,
    notify: vi.fn(),
    setDirty: vi.fn(),
    ...overrides,
  }
}

const sessionsBody = {
  count: 2,
  sessions: [
    {
      id: 101,
      tool: 'codex',
      title: '重构详情抽屉',
      workspace_path: 'D:/work/worktrace',
      updated_at: '2027-01-05T10:20:00',
      started_at: '2027-01-05T09:50:00',
      turns: [
        {
          id: 1,
          turn_index: 0,
          timestamp: '2027-01-05T09:55:00',
          user_prompt: '把详情抽屉拆成独立组件',
          assistant_reply: '已完成拆分',
        },
      ],
    },
    {
      id: 102,
      tool: 'claude',
      title: '排查检索超时',
      workspace_path: '',
      updated_at: '2027-01-05T08:00:00',
      turns: [],
    },
  ],
}

function detailBody(item: Record<string, unknown>) {
  return { body: { ok: true, item } }
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('AI 对话页', () => {
  it('可选择自定义工具筛选对话', async () => {
    const { calls } = stubFetch(url => url.includes('/api/ai-sources/tools')
      ? { body: { tools: [{ id:'custom', name:'自定义终端' }] } }
      : { body: sessionsBody })
    render(<Library {...props()} />)
    await userEvent.selectOptions(screen.getByLabelText('AI 工具'), await screen.findByText('自定义终端'))
    await waitFor(() => expect(calls.at(-1)).toContain('tool=custom'))
  })
  it('加载 AI 会话列表并显示工具、工作区与轮数', async () => {
    const { calls } = stubFetch((url) => {
      if (url.includes('/api/ai-sessions')) return { body: sessionsBody }
      return detailBody({})
    })

    render(<Library {...props()} />)

    expect(await screen.findByText('重构详情抽屉')).toBeTruthy()
    expect(screen.getByText('D:/work/worktrace')).toBeTruthy()
    expect(screen.getByText(/1 轮/)).toBeTruthy()
    expect(screen.getAllByText(/无工作区路径/).length).toBe(1)
    expect(calls[0]).toContain('/api/ai-sessions?')
    expect(calls[0]).toContain('limit=30')
  })

  it('按工具、日期区间与关键词筛选后提交', async () => {
    const { calls } = stubFetch((url) => {
      if (url.includes('/api/ai-sessions')) return { body: sessionsBody }
      return detailBody({})
    })
    const user = userEvent.setup()
    render(<Library {...props()} />)
    await screen.findByText('重构详情抽屉')

    await user.selectOptions(screen.getByLabelText('AI 工具'), 'codex')
    fireEvent.change(screen.getByLabelText('开始日期'), { target: { value: '2027-01-01' } })
    fireEvent.change(screen.getByLabelText('结束日期'), { target: { value: '2027-01-05' } })
    await user.type(screen.getByLabelText('搜索 AI 对话'), '抽屉')
    await user.click(screen.getByRole('button', { name: '查询' }))

    await waitFor(() => {
      const last = calls[calls.length - 1]
      expect(last).toContain('tool=codex')
      expect(last).toContain('start_date=2027-01-01')
      expect(last).toContain('end_date=2027-01-05')
      expect(last).toContain('q=%E6%8A%BD%E5%B1%89')
    })
  })

  it('命令面板传入的初始搜索词直接用于查询', async () => {
    const { calls } = stubFetch((url) => {
      if (url.includes('/api/ai-sessions')) return { body: sessionsBody }
      return detailBody({})
    })

    render(<Library {...props({ query: '检索' })} />)

    await screen.findByText('重构详情抽屉')
    expect((screen.getByLabelText('搜索 AI 对话') as HTMLInputElement).value).toBe('检索')
    expect(calls[0]).toContain('q=%E6%A3%80%E7%B4%A2')
  })

  it('点击会话打开抽屉显示对话轮次，Esc 关闭并恢复焦点', async () => {
    stubFetch((url) => {
      if (url.includes('/api/ai-sessions')) return { body: sessionsBody }
      if (url.includes('/api/item-detail?source=ai_session&id=101')) {
        return detailBody({
          id: 101,
          source_type: 'ai_session',
          tool: 'codex',
          title: '重构详情抽屉',
          workspace_path: 'D:/work/worktrace',
          turns: [
            {
              id: 1,
              turn_index: 0,
              timestamp: '2027-01-05T09:55:00',
              user_prompt: '把详情抽屉拆成独立组件',
              assistant_reply: '已完成拆分',
            },
          ],
        })
      }
      return detailBody({})
    })
    const user = userEvent.setup()
    render(<Library {...props()} />)

    const row = await screen.findByRole('button', { name: /重构详情抽屉/ })
    await user.click(row)
    const dialog = await screen.findByRole('dialog')

    expect(await within(dialog).findByText('把详情抽屉拆成独立组件')).toBeTruthy()
    expect(within(dialog).getByText('已完成拆分')).toBeTruthy()
    expect(within(dialog).getByText(/用户提问 #0/)).toBeTruthy()

    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(document.activeElement).toBe(row)
  })

  it('空态说明如何获得 AI 对话记录', async () => {
    stubFetch((url) => {
      if (url.includes('/api/ai-sessions')) return { body: { count: 0, sessions: [] } }
      return detailBody({})
    })
    render(<Library {...props()} />)

    expect(await screen.findByText(/暂无匹配的 AI 对话记录/)).toBeTruthy()
    expect(screen.getByText(/AI 采集/)).toBeTruthy()
  })

  it('加载失败保留筛选条件并可重试', async () => {
    let fail = true
    const { calls } = stubFetch((url) => {
      if (url.includes('/api/ai-sessions')) {
        if (fail) return { ok: false, status: 503, body: { detail: 'down' } }
        return { body: sessionsBody }
      }
      return detailBody({})
    })
    const user = userEvent.setup()
    render(<Library {...props()} />)

    expect(await screen.findByRole('alert')).toBeTruthy()
    await user.selectOptions(screen.getByLabelText('AI 工具'), 'claude')
    expect((screen.getByLabelText('AI 工具') as HTMLSelectElement).value).toBe('claude')

    fail = false
    await user.click(screen.getByRole('button', { name: '重试' }))

    expect(await screen.findByText('重构详情抽屉')).toBeTruthy()
    expect((screen.getByLabelText('AI 工具') as HTMLSelectElement).value).toBe('claude')
    expect(calls[calls.length - 1]).toContain('tool=claude')
  })
})
