import type {
  CardsResponse,
  CreateCardPayload,
  CreateCardResponse,
  DetailResponse,
  ExtractNowResponse,
  GenerateCardsResponse,
} from './types'

export class ApiError extends Error {
  readonly status?: number

  constructor(message: string, status?: number) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

export function apiErrorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message
  if (error instanceof Error && error.message) return error.message
  return '未知错误'
}

async function readErrorDetail(res: Response): Promise<string> {
  try {
    const data: unknown = await res.json()
    if (data && typeof data === 'object') {
      const body = data as Record<string, unknown>
      for (const key of ['detail', 'message', 'error']) {
        const value = body[key]
        if (typeof value === 'string' && value.trim()) return value
      }
    }
  } catch {
    // 错误响应不是 JSON，退回状态码文案
  }
  return `请求失败（HTTP ${res.status}）`
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response
  try {
    res = await fetch(path, init)
  } catch {
    throw new ApiError('无法连接到本地服务，请确认 WorkTrace 正在运行')
  }
  if (!res.ok) throw new ApiError(await readErrorDetail(res), res.status)
  try {
    return (await res.json()) as T
  } catch {
    throw new ApiError('服务返回的内容无法解析')
  }
}

function jsonPost(body: unknown): RequestInit {
  return {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }
}

export function fetchWorkCards(date: string): Promise<CardsResponse> {
  return request<CardsResponse>(`/api/work-cards?date=${encodeURIComponent(date)}`)
}

export function createWorkCard(payload: CreateCardPayload): Promise<CreateCardResponse> {
  return request<CreateCardResponse>('/api/work-cards', jsonPost(payload))
}

export function deleteWorkCard(id: number | string): Promise<{ ok?: boolean }> {
  return request<{ ok?: boolean }>(`/api/work-cards/${encodeURIComponent(String(id))}`, {
    method: 'DELETE',
  })
}

export function generateWorkCards(date: string): Promise<GenerateCardsResponse> {
  return request<GenerateCardsResponse>(
    '/api/llm/generate-cards',
    jsonPost({ date, force_regenerate: true }),
  )
}

export function extractNow(): Promise<ExtractNowResponse> {
  return request<ExtractNowResponse>('/api/llm/extract-now', jsonPost({}))
}

export function fetchItemDetail(
  source: string,
  id: number | string,
): Promise<DetailResponse> {
  const query = `source=${encodeURIComponent(source)}&id=${encodeURIComponent(String(id))}`
  return request<DetailResponse>(`/api/item-detail?${query}`)
}
