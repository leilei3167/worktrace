export type SseEventHandler = (payload: unknown) => void

export interface SseParser {
  push: (chunk: string) => void
  flush: () => void
}

/** 解码 `text/event-stream` 的 data 行，允许任意 chunk 边界与 CRLF。 */
export function createSseParser(onEvent: SseEventHandler): SseParser {
  let buffer = ''

  const handleLine = (rawLine: string): void => {
    const line = rawLine.trim()
    if (!line || line.startsWith(':') || !line.startsWith('data:')) return
    const payloadText = line.slice(5).trim()
    if (!payloadText || payloadText === '[DONE]') return
    try {
      onEvent(JSON.parse(payloadText))
    } catch {
      // 心跳或截断的半行，跳过即可，后续事件不受影响
    }
  }

  const drain = (): void => {
    const lines = buffer.split(/\r?\n/)
    buffer = lines.pop() ?? ''
    for (const line of lines) handleLine(line)
  }

  return {
    push(chunk: string) {
      buffer += chunk
      drain()
    },
    flush() {
      if (buffer.trim()) handleLine(buffer)
      buffer = ''
    },
  }
}

/** 逐块读取 fetch 响应体并解析 SSE 事件，结束或中断都会正确收尾。 */
export async function readSseResponse(
  response: Response,
  onEvent: SseEventHandler,
): Promise<void> {
  if (!response.body) throw new Error('当前浏览器不支持流式响应')
  const reader = response.body.getReader()
  const decoder = new TextDecoder('utf-8')
  const parser = createSseParser(onEvent)
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    if (value) parser.push(decoder.decode(value, { stream: true }))
  }
  const tail = decoder.decode()
  if (tail) parser.push(tail)
  parser.flush()
}
