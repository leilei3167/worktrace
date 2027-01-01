// Minimal fetch wrapper for the WorkTrace REST API used by the settings page.

function errorMessage(data: unknown, fallback: string): string {
  if (data && typeof data === 'object') {
    const rec = data as Record<string, unknown>
    for (const key of ['detail', 'message', 'error']) {
      const val = rec[key]
      if (typeof val === 'string' && val.trim()) return val
    }
  }
  return fallback
}

async function parseBody(res: Response): Promise<unknown> {
  const text = await res.text()
  if (!text.trim()) return {}
  try {
    return JSON.parse(text)
  } catch {
    return text
  }
}

async function request<T>(path: string, method: string, body?: unknown): Promise<T> {
  const init: RequestInit = { method, cache: 'no-store', headers: {} }
  if (body !== undefined) {
    init.body = JSON.stringify(body)
    ;(init.headers as Record<string, string>)['Content-Type'] = 'application/json'
  }
  const res = await fetch(path, init)
  const data = await parseBody(res)
  if (!res.ok) {
    throw new Error(errorMessage(data, `${method} ${path} 失败 (HTTP ${res.status})`))
  }
  return data as T
}

export function apiGet<T>(path: string): Promise<T> {
  return request<T>(path, 'GET')
}

export function apiPost<T>(path: string, body: unknown = {}): Promise<T> {
  return request<T>(path, 'POST', body)
}

export function apiPut<T>(path: string, body: unknown): Promise<T> {
  return request<T>(path, 'PUT', body)
}
