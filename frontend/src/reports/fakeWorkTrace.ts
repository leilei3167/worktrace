import { vi } from 'vitest'
import type {
  AppConfigPayload,
  SavedReportDetail,
  SavedReportMeta,
  StreamEvent,
} from './types'

export interface FakeCall {
  method: string
  path: string
  query: Record<string, string>
  body: unknown
}

export interface FakeWorkTraceOptions {
  llmConfigured?: boolean
  dailyPrompt?: string
  weeklyPrompt?: string
  days?: Record<string, SavedReportMeta[]>
  details?: Record<number, SavedReportDetail>
  config?: AppConfigPayload
  streamEvents?: StreamEvent[]
  streamStatus?: number
  streamRawBody?: string
  streamHold?: boolean
  failRoutes?: string[]
  memoryPath?: string
}

function sseBody(events: StreamEvent[]): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder()
  const text = events.map((ev) => `data: ${JSON.stringify(ev)}\n\n`).join('')
  return new ReadableStream({
    start(controller) {
      controller.enqueue(encoder.encode(text))
      controller.close()
    },
  })
}

function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

export function reportMeta(overrides: Partial<SavedReportMeta> & { id: number }): SavedReportMeta {
  const reportDate = overrides.report_date ?? '2027-01-05'
  return {
    report_type: 'daily',
    report_date: reportDate,
    start_date: reportDate,
    end_date: reportDate,
    source: 'manual',
    style: 'concise',
    model: '',
    updated_at: `${reportDate}T09:30:00+08:00`,
    preview: '',
    ...overrides,
  }
}

export function reportDetail(
  overrides: Partial<SavedReportDetail> & { id: number },
): SavedReportDetail {
  const meta = reportMeta(overrides)
  const markdown = overrides.markdown ?? `## 草稿 ${overrides.id}\n- 已完成事项`
  return { ...meta, markdown }
}

/** done 事件里的已保存报告要落到日历和详情里，模拟后端自动保存。 */
function registerDoneEvents(state: { details: Map<number, SavedReportDetail>; days: Map<string, SavedReportMeta[]> }, events: StreamEvent[]): void {
  for (const event of events) {
    if (event.type !== 'done' || !event.saved_report_id) continue
    const reportDate = event.report_date ?? ''
    const detail = reportDetail({
      id: event.saved_report_id,
      report_type: event.report_type === 'weekly' ? 'weekly' : 'daily',
      report_date: reportDate,
      start_date: reportDate,
      end_date: reportDate,
      source: event.source ?? 'manual',
      markdown: event.markdown ?? '',
    })
    state.details.set(detail.id, detail)
    const list = state.days.get(detail.report_date) ?? []
    const meta: SavedReportMeta = { ...detail, preview: detail.markdown.slice(0, 120) }
    const index = list.findIndex((item) => item.id === detail.id)
    if (index >= 0) list[index] = meta
    else list.push(meta)
    state.days.set(detail.report_date, list)
  }
}

/** 模拟 WorkTrace Web API，记录每个请求供断言。 */
export function installFakeWorkTrace(options: FakeWorkTraceOptions = {}) {
  const calls: FakeCall[] = []
  const failRoutes = options.failRoutes ?? []
  const held: { push: (event: StreamEvent) => void; close: () => void }[] = []
  const streamEvents = options.streamEvents ?? []
  const state = {
    llmConfigured: options.llmConfigured ?? true,
    dailyPrompt: options.dailyPrompt ?? '默认日报提示词',
    weeklyPrompt: options.weeklyPrompt ?? '默认周报提示词',
    details: new Map<number, SavedReportDetail>(
      Object.entries(options.details ?? {}).map(([id, detail]) => [Number(id), { ...detail }]),
    ),
    days: new Map<string, SavedReportMeta[]>(
      Object.entries(options.days ?? {}).map(([date, items]) => [date, [...items]]),
    ),
    config: options.config ?? { llm: { report_prompt: '', weekly_report_prompt: '' } },
    streamEvents,
    nextId:
      1 +
      Math.max(
        0,
        ...Array.from(
          new Set([
            ...Object.keys(options.days ?? {}).flatMap((date) =>
              (options.days?.[date] ?? []).map((item) => item.id),
            ),
            ...Object.keys(options.details ?? {}).map(Number),
          ]),
        ),
      ),
  }

  const routeFailure = (method: string, path: string): boolean =>
    failRoutes.includes(`${method} ${path}`) || failRoutes.includes(path)

  const putDetail = (detail: SavedReportDetail): void => {
    state.details.set(detail.id, detail)
    const list = state.days.get(detail.report_date) ?? []
    const meta: SavedReportMeta = { ...detail, preview: detail.markdown.slice(0, 120) }
    const index = list.findIndex((item) => item.id === detail.id)
    if (index >= 0) list[index] = meta
    else list.push(meta)
    state.days.set(detail.report_date, list)
  }

  const removeDetail = (id: number): boolean => {
    const detail = state.details.get(id)
    if (!detail) return false
    state.details.delete(id)
    const list = state.days.get(detail.report_date) ?? []
    state.days.set(
      detail.report_date,
      list.filter((item) => item.id !== id),
    )
    return true
  }

  const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const rawUrl =
      typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url
    const parsed = new URL(rawUrl, 'http://127.0.0.1')
    const method = (init?.method ?? 'GET').toUpperCase()
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined
    const query: Record<string, string> = {}
    parsed.searchParams.forEach((value, key) => {
      query[key] = value
    })
    calls.push({ method, path: parsed.pathname, query, body })

    if (routeFailure(method, parsed.pathname)) {
      return new Response('服务不可用', { status: 500 })
    }

    if (parsed.pathname === '/api/report' && method === 'GET') {
      return jsonResponse({
        llm_configured: state.llmConfigured,
        report_prompt: state.dailyPrompt,
        weekly_report_prompt: state.weeklyPrompt,
      })
    }
    if (parsed.pathname === '/api/status' && method === 'GET') {
      return jsonResponse({
        llm_configured: state.llmConfigured,
        report_prompt: state.dailyPrompt,
        weekly_report_prompt: state.weeklyPrompt,
      })
    }
    if (parsed.pathname === '/api/reports/calendar' && method === 'GET') {
      const month = query.month ?? ''
      const days: Record<string, SavedReportMeta[]> = {}
      for (const [date, items] of state.days.entries()) {
        if (date.startsWith(`${month}-`) && items.length > 0) days[date] = [...items]
      }
      return jsonResponse({ month, days })
    }
    if (parsed.pathname === '/api/reports' && method === 'GET') {
      const startDate = query.start_date ?? ''
      const endDate = query.end_date ?? ''
      const reportType = query.report_type
      const reports: SavedReportMeta[] = []
      for (const items of state.days.values()) {
        for (const item of items) {
          if (reportType && item.report_type !== reportType) continue
          if (startDate && item.report_date < startDate) continue
          if (endDate && item.report_date > endDate) continue
          reports.push(item)
        }
      }
      reports.sort((a, b) => a.report_date.localeCompare(b.report_date))
      return jsonResponse({ count: reports.length, reports })
    }
    if (parsed.pathname === '/api/reports' && method === 'POST') {
      const payload = (body ?? {}) as Record<string, unknown>
      const id = state.nextId
      state.nextId += 1
      const detail = reportDetail({
        id,
        report_type: (payload.report_type as 'daily' | 'weekly') ?? 'daily',
        report_date: String(payload.date ?? ''),
        start_date: String(payload.start_date ?? payload.date ?? ''),
        end_date: String(payload.end_date ?? payload.date ?? ''),
        source: String(payload.source ?? 'manual'),
        style: String(payload.style ?? 'concise'),
        markdown: String(payload.markdown ?? ''),
      })
      putDetail(detail)
      return jsonResponse({ ok: true, id, report: detail })
    }
    const detailMatch = /^\/api\/reports\/(\d+)$/.exec(parsed.pathname)
    if (detailMatch) {
      const id = Number(detailMatch[1])
      if (method === 'GET') {
        const detail = state.details.get(id)
        if (!detail) return jsonResponse({ detail: 'Saved report not found' }, 404)
        return jsonResponse({ ok: true, report: detail })
      }
      if (method === 'PUT') {
        const detail = state.details.get(id)
        if (!detail) return jsonResponse({ detail: 'Saved report not found' }, 404)
        const payload = (body ?? {}) as Record<string, unknown>
        const updated: SavedReportDetail = {
          ...detail,
          markdown: String(payload.markdown ?? ''),
          source: String(payload.source ?? detail.source),
          updated_at: `${detail.report_date}T10:15:00+08:00`,
        }
        putDetail(updated)
        return jsonResponse({ ok: true, report: updated })
      }
      if (method === 'DELETE') {
        if (!removeDetail(id)) return jsonResponse({ detail: 'Saved report not found' }, 404)
        return jsonResponse({ ok: true, deleted_id: id })
      }
    }
    if (parsed.pathname === '/api/config' && method === 'GET') {
      return jsonResponse(state.config)
    }
    if (parsed.pathname === '/api/config' && method === 'PUT') {
      state.config = (body ?? {}) as AppConfigPayload
      return jsonResponse({ ok: true, config: state.config })
    }
    if (parsed.pathname === '/api/memory/write' && method === 'POST') {
      const payload = (body ?? {}) as Record<string, unknown>
      return jsonResponse({
        ok: true,
        memory_path: options.memoryPath ?? `C:/WorkTrace/memory/${String(payload.date ?? '')}.md`,
      })
    }
    if (parsed.pathname === '/api/report/generate-llm-stream' && method === 'POST') {
      const status = options.streamStatus ?? 200
      if (status !== 200) {
        return new Response(options.streamRawBody ?? '生成失败', { status })
      }
      if (options.streamRawBody !== undefined) {
        return new Response(options.streamRawBody, {
          status: 200,
          headers: { 'Content-Type': 'text/event-stream' },
        })
      }
      registerDoneEvents(state, state.streamEvents)
      if (options.streamHold) {
        const encoder = new TextEncoder()
        let controller: ReadableStreamDefaultController<Uint8Array> | null = null
        const stream = new ReadableStream<Uint8Array>({
          start(ctrl) {
            controller = ctrl
          },
        })
        init?.signal?.addEventListener('abort', () => {
          try {
            controller?.error(new DOMException('Aborted', 'AbortError'))
          } catch {
            // 流已经结束
          }
        })
        held.push({
          push(event) {
            controller?.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`))
          },
          close() {
            controller?.close()
          },
        })
        return new Response(stream, {
          status: 200,
          headers: { 'Content-Type': 'text/event-stream' },
        })
      }
      return new Response(sseBody(state.streamEvents), {
        status: 200,
        headers: { 'Content-Type': 'text/event-stream' },
      })
    }
    return jsonResponse({ detail: `未模拟的接口 ${method} ${parsed.pathname}` }, 404)
  })

  vi.stubGlobal('fetch', fetchImpl)

  return {
    calls,
    state,
    held,
    fetchImpl,
    callsTo: (path: string, method?: string) =>
      calls.filter(
        (call) => call.path === path && (method ? call.method === method.toUpperCase() : true),
      ),
  }
}

/** 统一的页面 props 构造，setDate 会写入 holder 供断言。 */
export function pageProps(overrides: Partial<import('../shared').PageProps> = {}) {
  const holder = {
    date: overrides.date ?? '2027-01-05',
    dirty: false as boolean,
    messages: [] as string[],
    navigated: [] as string[],
  }
  const props: import('../shared').PageProps = {
    date: holder.date,
    setDate: vi.fn((iso: string) => {
      holder.date = iso
      props.date = iso
    }),
    navigate: vi.fn((page) => {
      holder.navigated.push(page)
    }),
    refresh: 0,
    notify: vi.fn((message: string) => {
      holder.messages.push(message)
    }),
    setDirty: vi.fn((dirty: boolean) => {
      holder.dirty = dirty
    }),
    ...overrides,
  }
  return { props, holder }
}
