// Polling logic for the post-update server restart, mirrored from the legacy app.js
// waitForServerRestart: 90s deadline, 3s per-request abort timeout, reload on success.

export const RESTART_MAX_WAIT_MS = 90_000
export const RESTART_POLL_INTERVAL_MS = 1500
export const RESTART_REQUEST_TIMEOUT_MS = 3000
export const RESTART_RELOAD_DELAY_MS = 600

const IN_FLIGHT_STATES = ['quiescing', 'applying', 'ready_to_install']

export type RestartOutcome =
  | { kind: 'success'; version: string }
  | { kind: 'error'; message: string }
  | { kind: 'rollback'; version: string }
  | { kind: 'timeout' }

interface StatusPayload {
  version?: string
  update?: { state?: string; last_error?: string }
}

export function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

function normalizeVersion(value: unknown): string {
  return String(value || '').replace(/^v/i, '')
}

async function fetchUpdateError(fetchImpl: typeof fetch): Promise<string> {
  try {
    const res = await fetchImpl('/api/update/status', { cache: 'no-store' })
    if (!res.ok) return ''
    const detail = (await res.json()) as { last_error?: string }
    return String(detail?.last_error || '')
  } catch {
    return ''
  }
}

export async function waitForServerRestart(
  targetVersion: string,
  fetchImpl: typeof fetch = globalThis.fetch,
): Promise<RestartOutcome> {
  const targetNorm = normalizeVersion(targetVersion)
  const startedAt = Date.now()
  let sawDisconnect = false

  while (Date.now() - startedAt < RESTART_MAX_WAIT_MS) {
    await sleep(RESTART_POLL_INTERVAL_MS)
    const controller = typeof AbortController === 'function' ? new AbortController() : null
    const reqTimer = controller
      ? setTimeout(() => controller.abort(), RESTART_REQUEST_TIMEOUT_MS)
      : null
    try {
      const res = await fetchImpl(
        '/api/status',
        controller ? { cache: 'no-store', signal: controller.signal } : { cache: 'no-store' },
      )
      if (res.ok) {
        const data = (await res.json()) as StatusPayload
        const curNorm = normalizeVersion(data?.version)
        const updState = String(data?.update?.state || '')
        if (targetNorm && curNorm === targetNorm) {
          return { kind: 'success', version: targetVersion || data?.version || '' }
        }
        if (updState === 'error') {
          let errMsg = String(data?.update?.last_error || '')
          if (!errMsg) errMsg = await fetchUpdateError(fetchImpl)
          return { kind: 'error', message: errMsg }
        }
        if (
          sawDisconnect &&
          targetNorm &&
          curNorm &&
          curNorm !== targetNorm &&
          !IN_FLIGHT_STATES.includes(updState)
        ) {
          return { kind: 'rollback', version: curNorm }
        }
        if (sawDisconnect && !targetNorm) {
          return { kind: 'success', version: String(data?.version || '') }
        }
      } else {
        sawDisconnect = true
      }
    } catch {
      sawDisconnect = true
    } finally {
      if (reqTimer) clearTimeout(reqTimer)
    }
  }
  return { kind: 'timeout' }
}

export function reloadPage(): void {
  window.location.reload()
}
