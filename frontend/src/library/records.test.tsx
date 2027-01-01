import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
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
    page: 'records' as const,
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

const timelineBody = {
  date: '2027-01-05',
  granularity: 'session',
  count: 2,
  items: [
    {
      id: 11,
      source: 'window',
      timestamp: '2027-01-05T09:30:00',
      title: 'Visual Studio Code - library.tsx',
      detail: 'duration=25m',
      duration_formatted: '25m',
      meta: { app_name: 'Visual Studio Code' },
    },
    {
      id: 12,
      source: 'ai_turn',
      timestamp: '2027-01-05T10:00:00',
      title: '[codex] #1 重构详情抽屉',
      detail: '回复：已拆分为独立组件',
      meta: { tool: 'codex', session_title: '重构详情抽屉', turn_index: 0 },
    },
  ],
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('原始记录页', () => {
  it('按日期加载时间线并列出记录', async () => {
    const { calls } = stubFetch((url) =>
      url.includes('/api/timeline') ? { body: timelineBody } : { body: {} },
    )

    render(<Library {...props()} />)

    expect(await screen.findByText('Visual Studio Code - library.tsx')).toBeTruthy()
    expect(screen.getByText('[codex] #1 重构详情抽屉')).toBeTruthy()
    expect(screen.getByText('2 条')).toBeTruthy()
    expect(calls[0]).toContain('/api/timeline?')
    expect(calls[0]).toContain('date=2027-01-05')
    expect(calls[0]).toContain('granularity=session')
    // 时间线项带上会话名标签
    expect(screen.getByText(/会话: 重构详情抽屉/)).toBeTruthy()
  })

  it('切换原始明细粒度重新请求', async () => {
    const { calls } = stubFetch((url) =>
      url.includes('/api/timeline') ? { body: timelineBody } : { body: {} },
    )
    const user = userEvent.setup()
    render(<Library {...props()} />)
    await screen.findByText('Visual Studio Code - library.tsx')

    await user.click(screen.getByRole('button', { name: '原始明细' }))

    await waitFor(() =>
      expect(calls.some((u) => u.includes('granularity=raw'))).toBe(true),
    )
  })

  it('来源过滤只请求选中的来源', async () => {
    const { calls } = stubFetch((url) =>
      url.includes('/api/timeline') ? { body: timelineBody } : { body: {} },
    )
    const user = userEvent.setup()
    render(<Library {...props()} />)
    await screen.findByText('Visual Studio Code - library.tsx')

    await user.click(screen.getByRole('checkbox', { name: '窗口活动' }))

    await waitFor(() =>
      expect(calls.some((u) => u.includes('sources=window'))).toBe(true),
    )
  })

  it('修改日期通过 setDate 交回壳层', async () => {
    stubFetch((url) =>
      url.includes('/api/timeline') ? { body: timelineBody } : { body: {} },
    )
    const p = props()
    render(<Library {...p} />)
    await screen.findByText('Visual Studio Code - library.tsx')

    const dateInput = screen.getByLabelText('日期') as HTMLInputElement
    fireEvent.change(dateInput, { target: { value: '2027-01-06' } })

    expect(p.setDate).toHaveBeenCalledWith('2027-01-06')
  })

  it('从命令面板传入的初始搜索词直接检索', async () => {
    const { calls } = stubFetch((url) => {
      if (url.includes('/api/search')) {
        return {
          body: {
            query: '日报',
            count: 1,
            results: [
              {
                source_type: 'im_activity',
                source_id: 7,
                timestamp: '2027-01-04T18:00:00',
                title: '飞书群聊：日报同步',
                body: '已发送本周日报',
              },
            ],
          },
        }
      }
      return { body: timelineBody }
    })

    render(<Library {...props({ query: '日报' })} />)

    expect(await screen.findByText('飞书群聊：日报同步')).toBeTruthy()
    expect(screen.getByText(/检索结果/)).toBeTruthy()
    expect((screen.getByLabelText('全文检索') as HTMLInputElement).value).toBe('日报')
    const searchCall = calls.find((u) => u.includes('/api/search'))
    expect(searchCall).toContain('q=%E6%97%A5%E6%8A%A5')
    expect(searchCall).not.toContain('/api/timeline')
  })

  it('输入关键词回车检索，重置后回到时间线', async () => {
    const { calls } = stubFetch((url) => {
      if (url.includes('/api/search')) {
        return { body: { query: '飞书', count: 1, results: timelineBody.items } }
      }
      return { body: timelineBody }
    })
    const user = userEvent.setup()
    render(<Library {...props()} />)
    await screen.findByText('Visual Studio Code - library.tsx')

    const box = screen.getByLabelText('全文检索')
    await user.type(box, '飞书{Enter}')
    await waitFor(() =>
      expect(calls.some((u) => u.includes('/api/search') && u.includes('q='))).toBe(true),
    )

    await user.click(screen.getByRole('button', { name: '重置' }))
    await waitFor(() =>
      expect((screen.getByLabelText('全文检索') as HTMLInputElement).value).toBe(''),
    )
    expect(calls.filter((u) => u.includes('/api/timeline')).length).toBeGreaterThan(1)
  })

  it('壳层 refresh 变化时重新拉取当前视图', async () => {
    const { calls } = stubFetch((url) =>
      url.includes('/api/timeline') ? { body: timelineBody } : { body: {} },
    )
    const { rerender } = render(<Library {...props()} />)
    await screen.findByText('Visual Studio Code - library.tsx')
    const before = calls.filter((u) => u.includes('/api/timeline')).length

    rerender(<Library {...props({ refresh: 1 })} />)

    await waitFor(() =>
      expect(calls.filter((u) => u.includes('/api/timeline')).length).toBe(before + 1),
    )
  })

  it('空态说明如何获得记录', async () => {
    stubFetch((url) =>
      url.includes('/api/timeline')
        ? { body: { date: '2027-01-05', granularity: 'session', count: 0, items: [] } }
        : { body: {} },
    )
    render(<Library {...props()} />)

    expect(await screen.findByText(/该日期暂无时间线记录/)).toBeTruthy()
    expect(screen.getByText(/切换日期|采集/)).toBeTruthy()
  })

  it('加载失败保留输入并提供重试', async () => {
    let fail = true
    const { calls } = stubFetch((url) => {
      if (url.includes('/api/timeline')) {
        if (fail) return { ok: false, status: 500, body: { detail: 'boom' } }
        return { body: timelineBody }
      }
      return { body: {} }
    })
    const user = userEvent.setup()
    render(<Library {...props({ query: '' })} />)

    expect(await screen.findByRole('alert')).toBeTruthy()
    const box = screen.getByLabelText('全文检索') as HTMLInputElement
    await user.type(box, '日报')
    expect(box.value).toBe('日报')

    fail = false
    await user.click(screen.getByRole('button', { name: '重试' }))

    expect(await screen.findByText('Visual Studio Code - library.tsx')).toBeTruthy()
    expect(box.value).toBe('日报')
    expect(calls.length).toBeGreaterThan(1)
  })
})
