import type { ReactNode } from 'react'

export function Pill({ children, title }: { children: ReactNode; title?: string }) {
  return (
    <span className="wt-pill" title={title}>
      {children}
    </span>
  )
}

export function ErrorNotice({
  message,
  onRetry,
}: {
  message: string
  onRetry: () => void
}) {
  return (
    <div className="wt-notice wt-notice-error" role="alert">
      <span>加载失败：{message}</span>
      <button type="button" className="ghost" onClick={onRetry}>
        重试
      </button>
    </div>
  )
}

export function EmptyNotice({ children }: { children: ReactNode }) {
  return <div className="wt-notice wt-notice-empty">{children}</div>
}

export function LoadingNotice() {
  return <div className="wt-notice wt-notice-loading">加载中…</div>
}
