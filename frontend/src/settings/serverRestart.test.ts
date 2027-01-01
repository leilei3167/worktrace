import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  RESTART_MAX_WAIT_MS,
  RESTART_REQUEST_TIMEOUT_MS,
  waitForServerRestart,
} from './serverRestart'

function jsonResponse(data: unknown): Response {
  return {
    ok: true,
    status: 200,
    json: async () => data,
    text: async () => JSON.stringify(data),
  } as unknown as Response
}

function hangingResponse(init?: RequestInit): Promise<Response> {
  return new Promise((_, reject) => {
    init?.signal?.addEventListener('abort', () =>
      reject(Object.assign(new Error('aborted'), { name: 'AbortError' })),
    )
  })
}

beforeEach(() => {
  vi.useFakeTimers()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('waitForServerRestart', () => {
  it('reports success once the restarted server serves the target version', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValue(jsonResponse({ version: '0.4.0', update: { state: 'idle' } }))

    const pending = waitForServerRestart('v0.4.0', fetchMock)
    await vi.advanceTimersByTimeAsync(1500)

    await expect(pending).resolves.toEqual({ kind: 'success', version: 'v0.4.0' })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock.mock.calls[0][0]).toBe('/api/status')
    expect(fetchMock.mock.calls[0][1]).toMatchObject({ cache: 'no-store' })
    expect(fetchMock.mock.calls[0][1].signal).toBeInstanceOf(AbortSignal)
    expect(vi.getTimerCount()).toBe(0)
  })

  it('aborts a single stalled request after 3s, clears the timer, and keeps polling', async () => {
    const fetchMock = vi
      .fn()
      .mockImplementationOnce((_input: RequestInfo | URL, init?: RequestInit) => hangingResponse(init))
      .mockResolvedValueOnce(jsonResponse({ version: '0.4.0', update: { state: 'idle' } }))

    const pending = waitForServerRestart('0.4.0', fetchMock)
    await vi.advanceTimersByTimeAsync(1500)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    const firstSignal = fetchMock.mock.calls[0][1].signal as AbortSignal
    expect(firstSignal.aborted).toBe(false)

    await vi.advanceTimersByTimeAsync(RESTART_REQUEST_TIMEOUT_MS)
    expect(firstSignal.aborted).toBe(true)

    await vi.advanceTimersByTimeAsync(1500)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    await expect(pending).resolves.toEqual({ kind: 'success', version: '0.4.0' })
    expect(vi.getTimerCount()).toBe(0)
  })

  it('treats a stalled request as a disconnect and detects rollback to the old version', async () => {
    const fetchMock = vi
      .fn()
      .mockImplementationOnce((_input: RequestInfo | URL, init?: RequestInit) => hangingResponse(init))
      .mockResolvedValue(jsonResponse({ version: '0.3.0', update: { state: 'idle' } }))

    const pending = waitForServerRestart('0.4.0', fetchMock)
    await vi.advanceTimersByTimeAsync(1500 + RESTART_REQUEST_TIMEOUT_MS + 1500)

    await expect(pending).resolves.toEqual({ kind: 'rollback', version: '0.3.0' })
    expect(vi.getTimerCount()).toBe(0)
  })

  it('reports the updater error and falls back to the update status for a missing message', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      if (input === '/api/status') {
        return jsonResponse({ version: '0.3.0', update: { state: 'error', last_error: '' } })
      }
      return jsonResponse({ last_error: 'checksum mismatch' })
    })

    const pending = waitForServerRestart('0.4.0', fetchMock)
    await vi.advanceTimersByTimeAsync(1500)

    await expect(pending).resolves.toEqual({ kind: 'error', message: 'checksum mismatch' })
    expect(fetchMock).toHaveBeenCalledWith('/api/update/status', { cache: 'no-store' })
  })

  it('gives up after the 90s total deadline', async () => {
    const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) =>
      hangingResponse(init),
    )

    const pending = waitForServerRestart('0.4.0', fetchMock)
    await vi.advanceTimersByTimeAsync(RESTART_MAX_WAIT_MS + 6000)

    await expect(pending).resolves.toEqual({ kind: 'timeout' })
    expect(vi.getTimerCount()).toBe(0)
  })
})
