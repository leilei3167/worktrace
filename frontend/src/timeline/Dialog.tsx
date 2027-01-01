import { useEffect, useRef } from 'react'
import type { KeyboardEvent, ReactNode, RefObject } from 'react'

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'

interface DialogProps {
  labelledBy: string
  describedBy?: string
  role?: 'dialog' | 'alertdialog'
  className?: string
  onClose: () => void
  initialFocus?: 'first' | 'container' | RefObject<HTMLElement | null>
  children: ReactNode
}

/**
 * 模态浮层：打开时移入焦点，Tab 在浮层内循环，Esc 关闭，卸载时把焦点还给打开它的元素。
 */
export function Dialog({
  labelledBy,
  describedBy,
  role = 'dialog',
  className,
  onClose,
  initialFocus = 'first',
  children,
}: DialogProps) {
  const ref = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const node = ref.current
    if (node) {
      if (initialFocus === 'container') {
        node.focus()
      } else if (initialFocus === 'first') {
        node.querySelector<HTMLElement>(FOCUSABLE)?.focus()
      } else {
        initialFocus.current?.focus()
      }
    }
    return () => {
      opener?.focus()
    }
    // 只在挂载/卸载时执行，initialFocus 是打开时的意图
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  function handleKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key === 'Escape') {
      event.preventDefault()
      event.stopPropagation()
      onClose()
      return
    }
    if (event.key !== 'Tab') return
    const node = ref.current
    if (!node) return
    const items = Array.from(node.querySelectorAll<HTMLElement>(FOCUSABLE))
    if (!items.length) {
      event.preventDefault()
      return
    }
    const first = items[0]
    const last = items[items.length - 1]
    const active = document.activeElement
    if (event.shiftKey && (active === first || active === node)) {
      event.preventDefault()
      last.focus()
    } else if (!event.shiftKey && active === last) {
      event.preventDefault()
      first.focus()
    }
  }

  const panelClass = className ? `wt-dialog ${className}` : 'wt-dialog'

  return (
    <div className="wt-overlay">
      <div className="wt-scrim" aria-hidden="true" onClick={onClose} />
      {role === 'alertdialog' ? (
        <div
          ref={ref}
          role="alertdialog"
          aria-modal="true"
          aria-labelledby={labelledBy}
          aria-describedby={describedBy}
          tabIndex={-1}
          className={panelClass}
          onKeyDown={handleKeyDown}
        >
          {children}
        </div>
      ) : (
        <div
          ref={ref}
          role="dialog"
          aria-modal="true"
          aria-labelledby={labelledBy}
          aria-describedby={describedBy}
          tabIndex={-1}
          className={panelClass}
          onKeyDown={handleKeyDown}
        >
          {children}
        </div>
      )}
    </div>
  )
}
