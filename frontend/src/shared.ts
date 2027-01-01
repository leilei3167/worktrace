export type Page = 'overview' | 'timeline' | 'reports' | 'records' | 'ai' | 'im' | 'settings'
export interface PageProps {
  date: string
  setDate: (iso: string) => void
  navigate: (page: Page) => void
  refresh: number
  notify: (message: string) => void
  setDirty: (dirty: boolean) => void
}
