import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import Library from './index'

interface StubResponse {
  ok?: boolean
  status?: number
  body: unknown
}

function stubFetch(handler: (url: string, init?: RequestInit) => StubResponse) {
  const calls: { url: string; method: string }[] = []
  const fn = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    calls.push({ url, method: init?.method || 'GET' })
    const res = handler(url, init)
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

const timelineItems = [
  {
    id: 11,
    source: 'window',
    timestamp: '2027-01-05T09:30:00',
    title: 'Visual Studio Code - library.tsx',
    detail: 'duration=25m',
  },
  {
    id: 12,
    source: 'ai_turn',
    timestamp: '2027-01-05T10:00:00',
    title: '[codex] #1 重构详情抽屉',
    detail: '回复：已拆分',
  },
  {
    id: 31,
    source: 'work_card',
    timestamp: '2027-01-05T11:00:00',
    title: '整理接口文档',
    detail: '产出 2 项',
  },
]

function detailBody(item: Record<string, unknown>) {
  return { body: { ok: true, item } }
}

function setup() {
  return stubFetch((url) => {
    if (url.includes('/api/timeline')) {
      return {
        body: {
          date: '2027-01-05',
          granularity: 'session',
          count: timelineItems.length,
          items: timelineItems,
        },
      }
    }
    if (url.includes('/api/item-detail?source=window')) {
      return detailBody({
        id: 11,
        source_type: 'window',
        title: 'Visual Studio Code - library.tsx',
        full_detail: 'App: Visual Studio Code\nWindow: library.tsx\nDuration: 25m',
        meta: { app_name: 'Visual Studio Code', duration_formatted: '25m' },
      })
    }
    if (url.includes('/api/item-detail?source=ai_turn')) {
      return detailBody({
        id: 12,
        source_type: 'ai_turn',
        session_title: '重构详情抽屉',
        turn_index: 0,
        tool: 'codex',
        user_prompt: '把详情抽屉拆成独立组件',
        assistant_reply: '已拆分为 DetailDrawer.tsx',
      })
    }
    if (url.includes('/api/item-detail?source=work_card')) {
      return detailBody({
        id: 31,
        source_type: 'work_card',
        title: '整理接口文档',
        full_detail: '写完 3 个接口的字段说明',
        key_outputs: ['接口字段说明', '错误码表'],
      })
    }
    if (url.includes('/api/work-cards/31')) {
      return { body: { ok: true, deleted_id: 31 } }
    }
    return detailBody({})
  })
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('详情抽屉', () => {
  it('点击记录从右侧打开详情并加载完整内容', async () => {
    const { calls } = setup()
    const user = userEvent.setup()
    render(<Library {...props()} />)

    await user.click(
      await screen.findByRole('button', { name: /Visual Studio Code - library\.tsx/ }),
    )

    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('Visual Studio Code - library.tsx')).toBeTruthy()
    expect(
      await within(dialog).findByText(/Window: library\.tsx/),
    ).toBeTruthy()
    expect(calls.some((c) => c.url.includes('/api/item-detail?source=window&id=11'))).toBe(
      true,
    )
  })

  it('Esc 关闭抽屉并把焦点还给触发项', async () => {
    setup()
    const user = userEvent.setup()
    render(<Library {...props()} />)

    const row = await screen.findByRole('button', { name: /整理接口文档/ })
    await user.click(row)
    await screen.findByRole('dialog')

    await user.keyboard('{Escape}')

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(document.activeElement).toBe(row)
  })

  it('Tab 在抽屉内循环，焦点始终可见可达', async () => {
    setup()
    const user = userEvent.setup()
    render(<Library {...props()} />)

    await user.click(await screen.findByRole('button', { name: /整理接口文档/ }))
    const dialog = await screen.findByRole('dialog')
    const closeX = within(dialog).getByRole('button', { name: '关闭抽屉' })
    const footerClose = within(dialog).getByRole('button', { name: '关闭' })
    expect(document.activeElement).toBe(closeX)

    // 从最后一个控件 Tab 回到第一个控件
    footerClose.focus()
    await user.tab()
    expect(document.activeElement).toBe(closeX)

    // 从第一个控件 Shift+Tab 回到最后一个控件
    await user.tab({ shift: true })
    expect(document.activeElement).toBe(footerClose)
  })

  it('AI 对话按提问与答复分区展示', async () => {
    setup()
    const user = userEvent.setup()
    render(<Library {...props()} />)

    await user.click(await screen.findByRole('button', { name: /重构详情抽屉/ }))
    const dialog = await screen.findByRole('dialog')

    expect(await within(dialog).findByText('把详情抽屉拆成独立组件')).toBeTruthy()
    expect(within(dialog).getByText('已拆分为 DetailDrawer.tsx')).toBeTruthy()
    expect(within(dialog).getByText('【用户提问】')).toBeTruthy()
    expect(within(dialog).getByText('【助手答复】')).toBeTruthy()
  })

  it('复制正文写入剪贴板并提示', async () => {
    setup()
    const user = userEvent.setup()
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    })
    const p = props()
    render(<Library {...p} />)

    await user.click(await screen.findByRole('button', { name: /Visual Studio Code/ }))
    const dialog = await screen.findByRole('dialog')
    await within(dialog).findByText(/Window: library\.tsx/)

    await user.click(within(dialog).getByRole('button', { name: '复制正文' }))

    expect(writeText).toHaveBeenCalledWith(
      expect.stringContaining('Window: library.tsx'),
    )
    expect(p.notify).toHaveBeenCalled()
  })

  it('删除工作卡片需确认对象与后果，确认后删除并刷新', async () => {
    const { calls } = setup()
    const user = userEvent.setup()
    const p = props()
    render(<Library {...p} />)

    await user.click(await screen.findByRole('button', { name: /整理接口文档/ }))
    const dialog = await screen.findByRole('dialog')
    await within(dialog).findByText(/写完 3 个接口的字段说明/)

    await user.click(within(dialog).getByRole('button', { name: '删除工作卡片' }))
    expect(within(dialog).getByText(/删除工作卡片「整理接口文档」？/)).toBeTruthy()
    expect(within(dialog).getByText(/无法恢复/)).toBeTruthy()

    // 取消不删除
    await user.click(within(dialog).getByRole('button', { name: '取消' }))
    expect(calls.some((c) => c.method === 'DELETE')).toBe(false)

    await user.click(within(dialog).getByRole('button', { name: '删除工作卡片' }))
    await user.click(within(dialog).getByRole('button', { name: '确认删除' }))

    await waitFor(() =>
      expect(calls.some((c) => c.method === 'DELETE' && c.url.includes('/api/work-cards/31'))).toBe(
        true,
      ),
    )
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(p.notify).toHaveBeenCalledWith(expect.stringContaining('已删除'))
    expect(calls.filter((c) => c.url.includes('/api/timeline')).length).toBeGreaterThan(1)
  })

  it('非工作卡片不显示删除按钮', async () => {
    setup()
    const user = userEvent.setup()
    render(<Library {...props()} />)

    await user.click(await screen.findByRole('button', { name: /Visual Studio Code/ }))
    const dialog = await screen.findByRole('dialog')
    await within(dialog).findByText(/Window: library\.tsx/)

    expect(within(dialog).queryByRole('button', { name: '删除工作卡片' })).toBeNull()
  })

  it('详情接口失败时显示列表摘要并提供重试', async () => {
    let fail = true
    const { calls } = stubFetch((url) => {
      if (url.includes('/api/timeline')) {
        return {
          body: { date: '2027-01-05', granularity: 'session', count: 1, items: timelineItems },
        }
      }
      if (fail) return { ok: false, status: 500, body: { detail: 'boom' } }
      return detailBody({
        id: 11,
        source_type: 'window',
        title: 'Visual Studio Code - library.tsx',
        full_detail: 'App: Visual Studio Code\nWindow: library.tsx',
      })
    })
    const user = userEvent.setup()
    render(<Library {...props()} />)

    await user.click(await screen.findByRole('button', { name: /Visual Studio Code/ }))
    const dialog = await screen.findByRole('dialog')

    expect(within(dialog).getByText('Visual Studio Code - library.tsx')).toBeTruthy()
    expect(await within(dialog).findByText(/完整内容加载失败/)).toBeTruthy()
    expect(within(dialog).getByText(/duration=25m/)).toBeTruthy()

    fail = false
    await user.click(within(dialog).getByRole('button', { name: '重试' }))

    expect(await within(dialog).findByText(/Window: library\.tsx/)).toBeTruthy()
    expect(calls.some((c) => c.url.includes('source=window&id=11'))).toBe(true)
  })
})
