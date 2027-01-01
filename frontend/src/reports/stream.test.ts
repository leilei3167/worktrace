import { describe, expect, it } from 'vitest'
import { createSseParser } from './stream'

function collect() {
  const events: unknown[] = []
  const parser = createSseParser((payload) => events.push(payload))
  return { events, parser }
}

describe('SSE 流解析', () => {
  it('跨 chunk 拆分的 data 行拼接后解析', () => {
    const { events, parser } = collect()
    parser.push('data: {"type":"delta","con')
    parser.push('tent":"第一"}')
    parser.push('\n\n')
    expect(events).toEqual([{ type: 'delta', content: '第一' }])
  })

  it('一个 chunk 内的多行事件全部解析，CRLF 同样适用', () => {
    const { events, parser } = collect()
    parser.push('data: {"type":"stage","message":"汇总"}\r\n\r\ndata: {"type":"delta","content":"A"}\n\n')
    expect(events).toEqual([
      { type: 'stage', message: '汇总' },
      { type: 'delta', content: 'A' },
    ])
  })

  it('忽略注释、空行、心跳与结束标记', () => {
    const { events, parser } = collect()
    parser.push(': keepalive\n\n')
    parser.push('data: [DONE]\n\n')
    parser.push('data: \n\n')
    parser.push('data: {"type":"done","markdown":"x"}\n\n')
    expect(events).toEqual([{ type: 'done', markdown: 'x' }])
  })

  it('忽略非法 JSON，不影响后续事件', () => {
    const { events, parser } = collect()
    parser.push('data: {broken\n\ndata: {"type":"delta","content":"ok"}\n\n')
    expect(events).toEqual([{ type: 'delta', content: 'ok' }])
  })

  it('flush 解析末尾没有换行的残行', () => {
    const { events, parser } = collect()
    parser.push('data: {"type":"delta","content":"tail"}')
    expect(events).toEqual([])
    parser.flush()
    expect(events).toEqual([{ type: 'delta', content: 'tail' }])
  })
})
