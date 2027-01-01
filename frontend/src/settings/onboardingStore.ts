// The onboarding wizard is mounted once by the shell while the "reopen" lead lives
// in the settings page, so opening the wizard goes through this tiny store.

type OpenListener = (step: number) => void

const listeners = new Set<OpenListener>()

export function openOnboarding(step = 1): void {
  for (const listener of listeners) listener(step)
}

export function subscribeOnboarding(listener: OpenListener): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}
