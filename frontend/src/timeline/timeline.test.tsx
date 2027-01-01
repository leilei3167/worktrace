import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import Timeline from './index'
import type { WorkCard } from './types'

interface ApiRequest {
  url: string
  method: string
  body?: Record<string, unknown>
}
interface ApiReply {
  status?: number
  body?: unknown
}
type ApiHandler = (req: ApiRequest) => ApiReply

let calls: ApiRequest[] = []

function installApi(handler: ApiHandler) {
  calls = []
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const req: ApiRequest = {
      url: String(input),
      method: (init?.method || 'GET').toUpperCase(),
      body: init?.body ? JSON.parse(String(init.body)) : undefined,
    }
    calls.push(req)
    const reply = handler(req)
    const status = reply.status ?? 200
    return {
      ok: status < 400,
      status,
      json: async () => reply.body,
      text: async () => JSON.stringify(reply.body ?? ''),
    } as unknown as Response
  })
  vi.stubGlobal('fetch', fetchMock)
  return { fetchMock }
}

interface ServerOptions {
  cards?: WorkCard[]
  llmConfigured?: boolean
  detail?: Record<string, unknown>
  evidence?: Record<string, Record<string, unknown>>
}

function makeServer(options: ServerOptions = {}) {
  const state = {
    cards: [...(options.cards ?? [])],
    llmConfigured: options.llmConfigured ?? true,
    nextId: 100,
  }
  const handler: ApiHandler = (req) => {
    const url = new URL(req.url, 'http://localhost')
    if (url.pathname === '/api/work-cards' && req.method === 'GET') {
      return {
        body: {
          date: url.searchParams.get('date'),
          count: state.cards.length,
          llm_configured: state.llmConfigured,
          cards: state.cards,
        },
      }
    }
    if (url.pathname === '/api/work-cards' && req.method === 'POST') {
      const payload = req.body ?? {}
      const card = {
        id: state.nextId++,
        source: 'work_card',
        date: payload.date,
        time_point: payload.time,
        is_manual: true,
        generated_by: 'manual',
        ...payload,
      } as WorkCard
      state.cards = [card, ...state.cards]
      return { body: { ok: true, id: card.id, card } }
    }
    if (url.pathname.startsWith('/api/work-cards/') && req.method === 'DELETE') {
      const id = Number(url.pathname.split('/').pop())
      const before = state.cards.length
      state.cards = state.cards.filter((card) => String(card.id) !== String(id))
      if (state.cards.length === before) {
        return { status: 404, body: { detail: 'Work card not found' } }
      }
      return { body: { ok: true, deleted_id: id } }
    }
    if (url.pathname === '/api/llm/generate-cards') {
      return { body: { ok: true, cards_created: 3 } }
    }
    if (url.pathname === '/api/llm/extract-now') {
      return { body: { ok: true, cards_created: 1, cards_updated: 2 } }
    }
    if (url.pathname === '/api/item-detail') {
      const source = url.searchParams.get('source') || ''
      const id = url.searchParams.get('id') || ''
      const evidence = options.evidence?.[`${source}:${id}`]
      if (evidence) return { body: { ok: true, item: evidence } }
      if (source === 'work_card' || source === 'card') {
        return {
          body: {
            ok: true,
            item: options.detail ?? { id: Number(id), source_type: 'work_card' },
          },
        }
      }
      return { status: 404, body: { detail: 'Item not found' } }
    }
    return { status: 404, body: { detail: 'not found' } }
  }
  return { state, handler }
}

const CARD_REVIEW: WorkCard = {
  id: 7,
  source: 'work_card',
  date: '2026-05-08',
  time_point: '09:30',
  title: '评审接口方案',
  project: 'WorkTrace',
  category: 'coding',
  summary: '评审了工作时间轴接口',
  key_outputs: ['接口草案', '字段清单', '错误码', '测试计划'],
  source_refs: [],
  generated_by: 'rule',
}

const CARD_STANDUP: WorkCard = {
  id: 8,
  source: 'work_card',
  date: '2026-05-08',
  time_point: '14:05',
  title: '站会同步',
  project: '',
  category: 'meeting',
  summary: '同步了当天进度',
  key_outputs: ['进度同步'],
  is_manual: true,
  generated_by: 'manual',
  source_refs: [],
}

interface HarnessOptions {
  date?: string
  refresh?: number
}

function renderTimeline(options: HarnessOptions = {}) {
  const notify = vi.fn()
  const setDirty = vi.fn()
  const navigate = vi.fn()
  function Harness({ refresh }: { refresh: number }) {
    const [date, setDate] = useState(options.date ?? '2026-05-08')
    return (
      <Timeline
        date={date}
        setDate={setDate}
        navigate={navigate}
        refresh={refresh}
        notify={notify}
        setDirty={setDirty}
      />
    )
  }
  const view = render(<Harness refresh={options.refresh ?? 0} />)
  return {
    notify,
    setDirty,
    navigate,
    rerenderWithRefresh: (refresh: number) =>
      view.rerender(<Harness refresh={refresh} />),
  }
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('工作时间轴：加载与列表', () => {
  it('按日期加载工作卡片并展示时间、标签、产出与数量', async () => {
    const { handler } = makeServer({ cards: [CARD_REVIEW, CARD_STANDUP] })
    installApi(handler)
    renderTimeline()

    expect(await screen.findByText('评审接口方案')).toBeTruthy()
    expect(calls[0].url).toBe('/api/work-cards?date=2026-05-08')

    const items = screen.getAllByRole('listitem')
    expect(items).toHaveLength(2)

    const first = within(items[0])
    expect(first.getByText('09:30')).toBeTruthy()
    expect(first.getByText('研发/编码')).toBeTruthy()
    expect(first.getByText('WorkTrace')).toBeTruthy()
    expect(first.getByText('接口草案')).toBeTruthy()
    expect(first.getByText('+1 项')).toBeTruthy()

    const second = within(items[1])
    expect(second.getByText('手动记录')).toBeTruthy()
    expect(second.getByText('会议')).toBeTruthy()

    expect(screen.getByText('2 张卡片')).toBeTruthy()
  })

  it('工具栏只有一个实心主按钮', async () => {
    const { handler } = makeServer({ cards: [CARD_REVIEW] })
    installApi(handler)
    renderTimeline()
    await screen.findByText('评审接口方案')

    const toolbar = screen.getByRole('group', { name: '时间轴操作' })
    const primaries = within(toolbar)
      .getAllByRole('button')
      .filter((button) => button.classList.contains('primary'))
    expect(primaries).toHaveLength(1)
    expect(primaries[0].textContent).toContain('手动记录工作')
  })

  it('加载时给出状态提示，空态说明如何获得记录', async () => {
    const { handler } = makeServer({ cards: [], llmConfigured: false })
    installApi(handler)
    renderTimeline()

    expect(screen.getByRole('status').textContent).toContain('加载中')

    expect(await screen.findByText(/这一天还没有工作卡片/)).toBeTruthy()
    expect(screen.getByText(/未配置 LLM 时可以直接手动记录工作/)).toBeTruthy()
    expect(screen.getByRole('button', { name: '前往配置 LLM' })).toBeTruthy()
  })

  it('未配置 LLM 时提供前往配置入口', async () => {
    const { handler } = makeServer({ cards: [], llmConfigured: false })
    installApi(handler)
    const { navigate } = renderTimeline()
    await screen.findByText(/这一天还没有工作卡片/)

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '前往配置 LLM' }))
    expect(navigate).toHaveBeenCalledWith('settings')
  })
})

describe('工作时间轴：加载失败', () => {
  it('加载失败保留筛选输入并提供重试', async () => {
    let fail = true
    const { handler } = makeServer({ cards: [CARD_REVIEW] })
    installApi((req) => {
      if (req.url.startsWith('/api/work-cards') && fail) {
        return { status: 500, body: { detail: '数据库忙' } }
      }
      return handler(req)
    })
    renderTimeline()

    expect(await screen.findByText(/加载工作时间轴失败：数据库忙/)).toBeTruthy()

    const user = userEvent.setup()
    const query = screen.getByLabelText('筛选工作卡片')
    await user.type(query, '评审')
    expect((query as HTMLInputElement).value).toBe('评审')

    fail = false
    await user.click(screen.getByRole('button', { name: '重试' }))
    expect(await screen.findByText('评审接口方案')).toBeTruthy()
    expect((screen.getByLabelText('筛选工作卡片') as HTMLInputElement).value).toBe('评审')
  })
})

describe('工作时间轴：筛选', () => {
  it('关键词匹配标题、摘要、项目、分类和产出，并更新数量', async () => {
    const { handler } = makeServer({ cards: [CARD_REVIEW, CARD_STANDUP] })
    installApi(handler)
    renderTimeline()
    await screen.findByText('评审接口方案')

    const user = userEvent.setup()
    const query = screen.getByLabelText('筛选工作卡片')

    await user.type(query, '错误码')
    expect(screen.getByText('1 / 2 张卡片')).toBeTruthy()
    expect(screen.queryByText('站会同步')).toBeNull()

    await user.clear(query)
    await user.type(query, '站会')
    expect(screen.getByText('站会同步')).toBeTruthy()
    expect(screen.queryByText('评审接口方案')).toBeNull()

    await user.clear(query)
    await user.type(query, '不存在的关键词')
    expect(screen.getByText(/没有匹配「不存在的关键词」的工作卡片/)).toBeTruthy()

    await user.clear(query)
    expect(screen.getByText('2 张卡片')).toBeTruthy()
  })

  it('分类下拉只列出当天卡片已有的分类，并按分类过滤', async () => {
    const { handler } = makeServer({ cards: [CARD_REVIEW, CARD_STANDUP] })
    installApi(handler)
    renderTimeline()
    await screen.findByText('评审接口方案')

    const user = userEvent.setup()
    const select = screen.getByLabelText('按分类筛选')
    const options = within(select)
      .getAllByRole('option')
      .map((option) => option.textContent)
    expect(options).toEqual(['全部分类', '研发/编码', '会议'])

    await user.selectOptions(select, 'meeting')
    expect(screen.getByText('站会同步')).toBeTruthy()
    expect(screen.queryByText('评审接口方案')).toBeNull()
    expect(screen.getByText('1 / 2 张卡片')).toBeTruthy()
  })
})

describe('工作时间轴：日期与刷新', () => {
  it('日期控件把新日期交给壳，并按新日期重新加载', async () => {
    const { handler } = makeServer({ cards: [CARD_REVIEW] })
    installApi(handler)
    renderTimeline()

    await screen.findByText('评审接口方案')
    const dateInput = screen.getByLabelText('日期')
    fireEvent.change(dateInput, { target: { value: '2026-05-09' } })

    await waitFor(() => {
      expect(calls.some((call) => call.url === '/api/work-cards?date=2026-05-09')).toBe(true)
    })
  })

  it('壳层 refresh 变化时重新加载', async () => {
    const { handler } = makeServer({ cards: [CARD_REVIEW] })
    installApi(handler)
    const { rerenderWithRefresh } = renderTimeline()
    await screen.findByText('评审接口方案')
    const before = calls.length
    rerenderWithRefresh(1)
    await waitFor(() => expect(calls.length).toBeGreaterThan(before))
  })
})

describe('工作时间轴：手动记录', () => {
  it('表单默认带上当天日期与时间，空标题不提交并聚焦标题', async () => {
    const { handler } = makeServer({ cards: [CARD_REVIEW] })
    installApi(handler)
    renderTimeline()
    await screen.findByText('评审接口方案')

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '手动记录工作' }))

    const dialog = await screen.findByRole('dialog', { name: '手动记录工作卡片' })
    const dateInput = within(dialog).getByLabelText('日期') as HTMLInputElement
    const timeInput = within(dialog).getByLabelText('时间点') as HTMLInputElement
    expect(dateInput.value).toBe('2026-05-08')
    expect(timeInput.value).toMatch(/^\d{2}:\d{2}$/)

    await user.click(within(dialog).getByRole('button', { name: '保存工作卡片' }))
    expect(within(dialog).getByText('请填写工作标题')).toBeTruthy()
    expect(document.activeElement).toBe(within(dialog).getByLabelText('工作标题'))
    expect(calls.some((call) => call.method === 'POST')).toBe(false)
  })

  it('提交手动卡片后刷新时间轴并提示成功', async () => {
    const { handler } = makeServer({ cards: [CARD_REVIEW] })
    installApi(handler)
    const { notify, setDirty } = renderTimeline()
    await screen.findByText('评审接口方案')

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '手动记录工作' }))
    const dialog = await screen.findByRole('dialog', { name: '手动记录工作卡片' })

    await user.type(within(dialog).getByLabelText('工作标题'), '排查同步超时')
    await user.type(within(dialog).getByLabelText('所属项目'), 'WorkTrace')
    await user.selectOptions(within(dialog).getByLabelText('分类'), 'ops')
    await user.type(within(dialog).getByLabelText('工作内容详情'), '定位了同步接口超时')
    await user.type(within(dialog).getByLabelText(/关键产出/), '超时日志{enter}修复补丁')
    expect(setDirty).toHaveBeenCalledWith(true)

    await user.click(within(dialog).getByRole('button', { name: '保存工作卡片' }))

    await waitFor(() => {
      const post = calls.find((call) => call.method === 'POST' && call.url === '/api/work-cards')
      expect(post).toBeTruthy()
      expect(post?.body).toMatchObject({
        date: '2026-05-08',
        title: '排查同步超时',
        project: 'WorkTrace',
        category: 'ops',
        summary: '定位了同步接口超时',
        key_outputs: ['超时日志', '修复补丁'],
      })
      expect(String(post?.body?.time)).toMatch(/^\d{2}:\d{2}$/)
    })

    await waitFor(() => expect(notify).toHaveBeenCalledWith('已添加手动工作卡片'))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(await screen.findByText('排查同步超时')).toBeTruthy()
    expect(setDirty).toHaveBeenLastCalledWith(false)
  })

  it('保存失败时保留已填内容并提示原因，可再次保存', async () => {
    let fail = true
    const { handler } = makeServer({ cards: [CARD_REVIEW] })
    installApi((req) => {
      if (req.method === 'POST' && req.url === '/api/work-cards' && fail) {
        return { status: 400, body: { detail: 'title must not be empty' } }
      }
      return handler(req)
    })
    renderTimeline()
    await screen.findByText('评审接口方案')

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '手动记录工作' }))
    const dialog = await screen.findByRole('dialog', { name: '手动记录工作卡片' })
    const titleInput = within(dialog).getByLabelText('工作标题') as HTMLInputElement
    await user.type(titleInput, '排查同步超时')
    await user.click(within(dialog).getByRole('button', { name: '保存工作卡片' }))

    expect(await within(dialog).findByText(/保存工作卡片失败：title must not be empty/)).toBeTruthy()
    expect(titleInput.value).toBe('排查同步超时')

    fail = false
    await user.click(within(dialog).getByRole('button', { name: '保存工作卡片' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(calls.filter((call) => call.method === 'POST')).toHaveLength(2)
  })

  it('父层重渲染时不会把未保存的编辑标成已保存', async () => {
    const { handler } = makeServer({ cards: [CARD_REVIEW] })
    installApi(handler)
    const notify = vi.fn()
    const navigate = vi.fn()
    const setDirty = vi.fn()
    function Wrapper({ tick }: { tick: number }) {
      const [date, setDate] = useState('2026-05-08')
      return (
        <Timeline
          date={date}
          setDate={setDate}
          navigate={navigate}
          refresh={tick}
          notify={notify}
          setDirty={(value) => setDirty(value)}
        />
      )
    }
    const view = render(<Wrapper tick={0} />)
    await screen.findByText('评审接口方案')

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '手动记录工作' }))
    const dialog = await screen.findByRole('dialog', { name: '手动记录工作卡片' })
    await user.type(within(dialog).getByLabelText('工作标题'), '还没保存的草稿')
    expect(setDirty).toHaveBeenLastCalledWith(true)

    setDirty.mockClear()
    view.rerender(<Wrapper tick={1} />)
    expect(setDirty).not.toHaveBeenCalledWith(false)
  })

  it('Esc 关闭手动记录弹窗并把焦点还给触发按钮', async () => {    const { handler } = makeServer({ cards: [CARD_REVIEW] })
    installApi(handler)
    const { setDirty } = renderTimeline()
    await screen.findByText('评审接口方案')

    const user = userEvent.setup()
    const openButton = screen.getByRole('button', { name: '手动记录工作' })
    await user.click(openButton)
    await screen.findByRole('dialog', { name: '手动记录工作卡片' })
    await user.keyboard('{Escape}')

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(document.activeElement).toBe(openButton)
    expect(setDirty).toHaveBeenLastCalledWith(false)
  })
})

describe('工作时间轴：重新生成与增量归纳', () => {
  it('已有卡片时重新生成需确认，确认后带上 force_regenerate 并刷新', async () => {
    const { handler } = makeServer({ cards: [CARD_REVIEW, CARD_STANDUP] })
    installApi(handler)
    const { notify } = renderTimeline()
    await screen.findByText('评审接口方案')

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '重新生成今日卡片' }))

    const dialog = await screen.findByRole('alertdialog', { name: '重新生成今日工作卡片' })
    expect(within(dialog).getByText(/手工记录的卡片会保留/)).toBeTruthy()

    await user.click(within(dialog).getByRole('button', { name: '取消' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
    expect(calls.some((call) => call.url === '/api/llm/generate-cards')).toBe(false)

    await user.click(screen.getByRole('button', { name: '重新生成今日卡片' }))
    const confirmDialog = await screen.findByRole('alertdialog', { name: '重新生成今日工作卡片' })
    await user.click(within(confirmDialog).getByRole('button', { name: '确认重新生成' }))

    await waitFor(() => {
      const post = calls.find((call) => call.url === '/api/llm/generate-cards')
      expect(post?.method).toBe('POST')
      expect(post?.body).toEqual({ date: '2026-05-08', force_regenerate: true })
    })
    await waitFor(() => expect(notify).toHaveBeenCalledWith('已生成 3 张工作卡片'))
  })

  it('已有卡片时生成成功后重新拉取列表', async () => {
    const { handler } = makeServer({ cards: [CARD_REVIEW] })
    installApi(handler)
    renderTimeline()
    await screen.findByText('评审接口方案')
    const before = calls.filter((call) => call.url.startsWith('/api/work-cards?')).length

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '重新生成今日卡片' }))
    const dialog = await screen.findByRole('alertdialog', { name: '重新生成今日工作卡片' })
    await user.click(within(dialog).getByRole('button', { name: '确认重新生成' }))

    await waitFor(() => {
      const after = calls.filter((call) => call.url.startsWith('/api/work-cards?')).length
      expect(after).toBeGreaterThan(before)
    })
  })

  it('没有卡片时直接生成，不弹确认', async () => {
    const { handler } = makeServer({ cards: [] })
    installApi(handler)
    const { notify } = renderTimeline()
    await screen.findByText(/这一天还没有工作卡片/)

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '重新生成今日卡片' }))

    await waitFor(() => {
      expect(calls.some((call) => call.url === '/api/llm/generate-cards')).toBe(true)
    })
    expect(screen.queryByRole('alertdialog')).toBeNull()
    await waitFor(() => expect(notify).toHaveBeenCalledWith('已生成 3 张工作卡片'))
  })

  it('生成返回未成功时把原因提示给用户', async () => {
    const { handler } = makeServer({ cards: [CARD_REVIEW] })
    installApi((req) => {
      if (req.url === '/api/llm/generate-cards') {
        return { body: { ok: false, message: 'LLM 未配置' } }
      }
      return handler(req)
    })
    const { notify } = renderTimeline()
    await screen.findByText('评审接口方案')

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '重新生成今日卡片' }))
    const dialog = await screen.findByRole('alertdialog', { name: '重新生成今日工作卡片' })
    await user.click(within(dialog).getByRole('button', { name: '确认重新生成' }))

    await waitFor(() => expect(notify).toHaveBeenCalledWith('LLM 未配置'))
  })

  it('增量归纳调用 extract-now 并汇报新增与合并数量', async () => {
    const { handler } = makeServer({ cards: [CARD_REVIEW] })
    installApi(handler)
    const { notify } = renderTimeline()
    await screen.findByText('评审接口方案')

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '增量归纳新活动' }))

    await waitFor(() => {
      const post = calls.find((call) => call.url === '/api/llm/extract-now')
      expect(post?.method).toBe('POST')
    })
    await waitFor(() => expect(notify).toHaveBeenCalledWith('增量归纳完成：新增 1 张，合并更新 2 张'))
  })
})

describe('工作时间轴：删除', () => {
  it('删除前明确对象与后果，取消不发请求', async () => {
    const { handler } = makeServer({ cards: [CARD_REVIEW, CARD_STANDUP] })
    installApi(handler)
    renderTimeline()
    await screen.findByText('评审接口方案')

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '删除工作卡片：评审接口方案' }))

    const dialog = await screen.findByRole('alertdialog', { name: '删除工作卡片' })
    expect(within(dialog).getByText(/评审接口方案/)).toBeTruthy()
    expect(within(dialog).getByText(/无法恢复/)).toBeTruthy()

    await user.click(within(dialog).getByRole('button', { name: '取消' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
    expect(calls.some((call) => call.method === 'DELETE')).toBe(false)
    expect(screen.getByText('评审接口方案')).toBeTruthy()
  })

  it('确认删除后调用 DELETE、提示并刷新列表', async () => {
    const { handler } = makeServer({ cards: [CARD_REVIEW, CARD_STANDUP] })
    installApi(handler)
    const { notify } = renderTimeline()
    await screen.findByText('评审接口方案')

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '删除工作卡片：评审接口方案' }))
    const dialog = await screen.findByRole('alertdialog', { name: '删除工作卡片' })
    await user.click(within(dialog).getByRole('button', { name: '确认删除' }))

    await waitFor(() => {
      const del = calls.find((call) => call.method === 'DELETE')
      expect(del?.url).toBe('/api/work-cards/7')
    })
    await waitFor(() => expect(notify).toHaveBeenCalledWith('已删除工作卡片'))
    await waitFor(() => expect(screen.queryByText('评审接口方案')).toBeNull())
    expect(screen.getByText('站会同步')).toBeTruthy()
  })

  it('删除失败时提示原因并保留卡片', async () => {
    const { handler } = makeServer({ cards: [CARD_REVIEW] })
    installApi((req) => {
      if (req.method === 'DELETE') {
        return { status: 404, body: { detail: 'Work card not found' } }
      }
      return handler(req)
    })
    const { notify } = renderTimeline()
    await screen.findByText('评审接口方案')

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '删除工作卡片：评审接口方案' }))
    const dialog = await screen.findByRole('alertdialog', { name: '删除工作卡片' })
    await user.click(within(dialog).getByRole('button', { name: '确认删除' }))

    await waitFor(() => expect(notify).toHaveBeenCalledWith('删除工作卡片失败：Work card not found'))
    expect(screen.getByText('评审接口方案')).toBeTruthy()
  })
})

describe('工作时间轴：详情抽屉与原始证据', () => {
  it('点击卡片从右侧打开详情抽屉并展示完整记录与关键产出', async () => {
    const { handler } = makeServer({
      cards: [CARD_REVIEW],
      detail: {
        id: 7,
        source_type: 'work_card',
        summary: '评审了工作时间轴接口',
        full_detail: '逐条核对了接口字段与错误码约定',
        key_outputs: ['接口草案', '字段清单'],
      },
    })
    installApi(handler)
    renderTimeline()
    await screen.findByText('评审接口方案')

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '查看卡片详情：评审接口方案' }))

    const drawer = await screen.findByRole('dialog', { name: '评审接口方案' })
    expect(within(drawer).getByText('评审了工作时间轴接口')).toBeTruthy()
    expect(within(drawer).getByText('接口草案')).toBeTruthy()
    expect(await within(drawer).findByText('逐条核对了接口字段与错误码约定')).toBeTruthy()

    await waitFor(() => {
      expect(
        calls.some((call) => call.url.startsWith('/api/item-detail?source=work_card&id=7')),
      ).toBe(true)
    })
  })

  it('展示并加载卡片关联的原始证据', async () => {
    const cardWithRefs: WorkCard = {
      ...CARD_REVIEW,
      source_refs: [
        { source: 'ai_turn', id: 42 },
        { source: 'window', id: 9 },
      ],
    }
    const { handler } = makeServer({
      cards: [cardWithRefs],
      evidence: {
        'ai_turn:42': {
          id: 42,
          source_type: 'ai_turn',
          user_prompt: '把时间轴接口字段补齐',
          assistant_reply: '已补齐 source_refs 字段',
        },
        'window:9': {
          id: 9,
          source_type: 'window',
          window_title: 'DESIGN.md - Visual Studio Code',
          process_name: 'Code.exe',
        },
      },
    })
    installApi(handler)
    renderTimeline()
    await screen.findByText('评审接口方案')

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '查看卡片详情：评审接口方案' }))
    const drawer = await screen.findByRole('dialog', { name: '评审接口方案' })

    expect(await within(drawer).findByText('把时间轴接口字段补齐')).toBeTruthy()
    expect(within(drawer).getByText('已补齐 source_refs 字段')).toBeTruthy()
    expect(await within(drawer).findByText('DESIGN.md - Visual Studio Code')).toBeTruthy()
    await waitFor(() => {
      expect(calls.some((call) => call.url === '/api/item-detail?source=ai_turn&id=42')).toBe(true)
      expect(calls.some((call) => call.url === '/api/item-detail?source=window&id=9')).toBe(true)
    })
  })

  it('没有关联原始记录时说明清楚', async () => {
    const { handler } = makeServer({ cards: [CARD_REVIEW] })
    installApi(handler)
    renderTimeline()
    await screen.findByText('评审接口方案')

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '查看卡片详情：评审接口方案' }))
    const drawer = await screen.findByRole('dialog', { name: '评审接口方案' })
    expect(within(drawer).getByText(/没有关联的原始记录/)).toBeTruthy()
  })

  it('复制正文写入剪贴板并提示', async () => {
    const { handler } = makeServer({ cards: [CARD_REVIEW] })
    installApi(handler)
    const { notify } = renderTimeline()
    await screen.findByText('评审接口方案')

    const user = userEvent.setup()
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    })
    await user.click(screen.getByRole('button', { name: '查看卡片详情：评审接口方案' }))
    const drawer = await screen.findByRole('dialog', { name: '评审接口方案' })
    await user.click(within(drawer).getByRole('button', { name: '复制正文' }))

    await waitFor(() => {
      expect(writeText).toHaveBeenCalledTimes(1)
      const copied = String(writeText.mock.calls[0][0])
      expect(copied).toContain('评审接口方案')
      expect(copied).toContain('评审了工作时间轴接口')
      expect(copied).toContain('- 接口草案')
    })
    expect(notify).toHaveBeenCalledWith('已复制正文')
  })

  it('关闭按钮关闭抽屉并把焦点还给触发的卡片', async () => {
    const { handler } = makeServer({ cards: [CARD_REVIEW] })
    installApi(handler)
    renderTimeline()
    await screen.findByText('评审接口方案')

    const user = userEvent.setup()
    const trigger = screen.getByRole('button', { name: '查看卡片详情：评审接口方案' })
    await user.click(trigger)
    const drawer = await screen.findByRole('dialog', { name: '评审接口方案' })
    await user.click(within(drawer).getByRole('button', { name: '关闭' }))

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(document.activeElement).toBe(trigger)
  })

  it('抽屉内删除卡片：确认框只关闭自身，删除成功后一起关闭', async () => {
    const { handler } = makeServer({ cards: [CARD_REVIEW, CARD_STANDUP] })
    installApi(handler)
    const { notify } = renderTimeline()
    await screen.findByText('评审接口方案')

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '查看卡片详情：评审接口方案' }))
    const drawer = await screen.findByRole('dialog', { name: '评审接口方案' })
    await user.click(await within(drawer).findByRole('button', { name: '删除卡片' }))

    await screen.findByRole('alertdialog', { name: '删除工作卡片' })
    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
    expect(screen.getByRole('dialog', { name: '评审接口方案' })).toBeTruthy()

    await user.click(within(drawer).getByRole('button', { name: '删除卡片' }))
    const confirmAgain = await screen.findByRole('alertdialog', { name: '删除工作卡片' })
    await user.click(within(confirmAgain).getByRole('button', { name: '确认删除' }))

    await waitFor(() => expect(notify).toHaveBeenCalledWith('已删除工作卡片'))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(calls.some((call) => call.method === 'DELETE' && call.url === '/api/work-cards/7')).toBe(true)
  })
})

describe('工作时间轴：键盘操作', () => {
  it('上下方向键在卡片之间移动焦点', async () => {
    const { handler } = makeServer({ cards: [CARD_REVIEW, CARD_STANDUP] })
    installApi(handler)
    renderTimeline()
    await screen.findByText('评审接口方案')

    const user = userEvent.setup()
    const first = screen.getByRole('button', { name: '查看卡片详情：评审接口方案' })
    const second = screen.getByRole('button', { name: '查看卡片详情：站会同步' })
    first.focus()
    await user.keyboard('{ArrowDown}')
    expect(document.activeElement).toBe(second)
    await user.keyboard('{ArrowUp}')
    expect(document.activeElement).toBe(first)
  })

  it('详情抽屉内 Tab 不会跑出抽屉', async () => {
    const { handler } = makeServer({ cards: [CARD_REVIEW] })
    installApi(handler)
    renderTimeline()
    await screen.findByText('评审接口方案')

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '查看卡片详情：评审接口方案' }))
    const drawer = await screen.findByRole('dialog', { name: '评审接口方案' })

    const buttons = within(drawer).getAllByRole('button')
    const last = buttons[buttons.length - 1]
    last.focus()
    await user.tab()
    expect(drawer.contains(document.activeElement)).toBe(true)
    expect(document.activeElement).toBe(buttons[0])
  })

  it('Esc 先关闭最上层的确认框', async () => {
    const { handler } = makeServer({ cards: [CARD_REVIEW] })
    installApi(handler)
    renderTimeline()
    await screen.findByText('评审接口方案')

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '删除工作卡片：评审接口方案' }))
    await screen.findByRole('alertdialog', { name: '删除工作卡片' })
    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
    expect(
      document.activeElement,
    ).toBe(screen.getByRole('button', { name: '删除工作卡片：评审接口方案' }))
  })

  it('查看原始记录跳转到记录页', async () => {
    const { handler } = makeServer({ cards: [CARD_REVIEW] })
    installApi(handler)
    const { navigate } = renderTimeline()
    await screen.findByText('评审接口方案')

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '查看原始记录' }))
    expect(navigate).toHaveBeenCalledWith('records')
  })
})
