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
    page: 'im' as const,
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

const recordsBody = {
  count: 3,
  records: [
    {
      id: 201,
      platform: 'feishu',
      category: 'group_chat',
      peer_or_channel: 'WorkTrace 同步群',
      direction: 'sent',
      timestamp: '2027-01-05T15:10:00',
      summary_text: '确认本周发布窗口',
    },
    {
      id: 202,
      platform: 'imap',
      category: 'mail',
      peer_or_channel: '产品评审邮件',
      direction: 'viewed',
      timestamp: '2027-01-05T11:00:00',
      summary_text: '收到需求变更说明',
    },
    {
      id: 203,
      platform: 'feishu',
      category: 'doc',
      peer_or_channel: '接口设计文档',
      direction: '',
      timestamp: '2027-01-05T09:00:00',
      summary_text: '补充字段定义',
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

describe('飞书与邮件页', () => {
  it('加载记录并显示平台分类、对象、参与方向与摘要', async () => {
    const { calls } = stubFetch((url) => {
      if (url.includes('/api/im-records')) return { body: recordsBody }
      return detailBody({})
    })

    render(<Library {...props()} />)

    expect(await screen.findByText('WorkTrace 同步群')).toBeTruthy()
    expect(screen.getByText('产品评审邮件')).toBeTruthy()
    expect(screen.getByText(/已参与/)).toBeTruthy()
    expect(screen.getByText(/仅浏览/)).toBeTruthy()
    expect(screen.getByText(/确认本周发布窗口/)).toBeTruthy()
    const list = screen.getByRole('list')
    expect(within(list).getAllByText('飞书').length).toBe(2)
    expect(within(list).getByText('群聊')).toBeTruthy()
    expect(within(list).getByText('IMAP 邮箱')).toBeTruthy()
    expect(calls[0]).toContain('/api/im-records?')
    expect(calls[0]).toContain('limit=50')
  })

  it('按平台、分类、日期与关键词筛选', async () => {
    const { calls } = stubFetch((url) => {
      if (url.includes('/api/im-records')) return { body: recordsBody }
      return detailBody({})
    })
    const user = userEvent.setup()
    render(<Library {...props()} />)
    await screen.findByText('WorkTrace 同步群')

    await user.selectOptions(screen.getByLabelText('平台'), 'feishu')
    await user.selectOptions(screen.getByLabelText('分类'), 'group_chat')
    fireEvent.change(screen.getByLabelText('开始日期'), { target: { value: '2027-01-01' } })
    fireEvent.change(screen.getByLabelText('结束日期'), { target: { value: '2027-01-05' } })
    await user.type(screen.getByLabelText('搜索飞书与邮件'), '发布窗口{Enter}')

    await waitFor(() => {
      const last = calls[calls.length - 1]
      expect(last).toContain('platform=feishu')
      expect(last).toContain('category=group_chat')
      expect(last).toContain('start_date=2027-01-01')
      expect(last).toContain('end_date=2027-01-05')
      expect(last).toContain('q=%E5%8F%91%E5%B8%83%E7%AA%97%E5%8F%A3')
    })
  })

  it('点击记录打开详情抽屉，Esc 关闭并恢复焦点', async () => {
    stubFetch((url) => {
      if (url.includes('/api/im-records')) return { body: recordsBody }
      if (url.includes('/api/item-detail?source=im_activity&id=201')) {
        return detailBody({
          id: 201,
          source_type: 'im_activity',
          platform: 'feishu',
          category: 'group_chat',
          peer_or_channel: 'WorkTrace 同步群',
          direction: 'sent',
          full_detail: '完整消息记录：确认本周发布窗口，周四 18:00 前合并。',
        })
      }
      return detailBody({})
    })
    const user = userEvent.setup()
    render(<Library {...props()} />)

    const row = await screen.findByRole('button', { name: /WorkTrace 同步群/ })
    await user.click(row)
    const dialog = await screen.findByRole('dialog')

    expect(await within(dialog).findByText(/完整消息记录/)).toBeTruthy()
    expect(within(dialog).getByText(/对象\/频道:/)).toBeTruthy()

    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(document.activeElement).toBe(row)
  })

  it('空态说明如何获得飞书与邮件记录', async () => {
    stubFetch((url) => {
      if (url.includes('/api/im-records')) return { body: { count: 0, records: [] } }
      return detailBody({})
    })
    render(<Library {...props()} />)

    expect(await screen.findByText(/暂无匹配的飞书或邮件记录/)).toBeTruthy()
    expect(screen.getByText(/邮箱采集/)).toBeTruthy()
  })

  it('加载失败保留筛选并重试', async () => {
    let fail = true
    const { calls } = stubFetch((url) => {
      if (url.includes('/api/im-records')) {
        if (fail) return { ok: false, status: 502, body: { detail: 'bad gateway' } }
        return { body: recordsBody }
      }
      return detailBody({})
    })
    const user = userEvent.setup()
    render(<Library {...props()} />)

    expect(await screen.findByRole('alert')).toBeTruthy()
    await user.selectOptions(screen.getByLabelText('平台'), 'imap')

    fail = false
    await user.click(screen.getByRole('button', { name: '重试' }))

    expect(await screen.findByText('WorkTrace 同步群')).toBeTruthy()
    expect((screen.getByLabelText('平台') as HTMLSelectElement).value).toBe('imap')
    expect(calls[calls.length - 1]).toContain('platform=imap')
  })
})
