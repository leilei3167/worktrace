import { useEffect, useState, type ReactNode } from 'react'

export function Panel({
  title,
  children,
  actions,
}: {
  title: string
  children: ReactNode
  actions?: ReactNode
}) {
  return (
    <section className="panel wt-s-panel">
      <header className="wt-s-panel-head">
        <h2 className="wt-s-panel-title">{title}</h2>
        {actions ? <div className="wt-s-panel-actions">{actions}</div> : null}
      </header>
      <div className="wt-s-panel-body">{children}</div>
    </section>
  )
}

export function SubSection({
  title,
  children,
  actions,
}: {
  title: string
  children: ReactNode
  actions?: ReactNode
}) {
  return (
    <section className="wt-s-sub">
      <header className="wt-s-sub-head">
        <h3 className="wt-s-sub-title">{title}</h3>
        {actions ? <div className="wt-s-panel-actions">{actions}</div> : null}
      </header>
      <div className="wt-s-sub-body">{children}</div>
    </section>
  )
}

export function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label className="wt-s-field">
      <span className="wt-s-field-label">{label}</span>
      {children}
    </label>
  )
}

export function Toggle({
  label,
  checked,
  onChange,
  disabled,
}: {
  label: string
  checked: boolean
  onChange: (checked: boolean) => void
  disabled?: boolean
}) {
  return (
    <label className="wt-s-check">
      <input
        type="checkbox"
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
      />
      <span>{label}</span>
    </label>
  )
}

export function Grid({ cols = 2, children }: { cols?: 2 | 3; children: ReactNode }) {
  return <div className={`wt-s-grid wt-s-grid-${cols}`}>{children}</div>
}

export function Note({
  children,
  tone = 'muted',
}: {
  children: ReactNode
  tone?: 'muted' | 'ok' | 'warn' | 'error'
}) {
  return <p className={`wt-s-note wt-s-note-${tone}`}>{children}</p>
}

export function Badge({
  children,
  tone = 'off',
}: {
  children: ReactNode
  tone?: 'on' | 'off' | 'warn' | 'error'
}) {
  return <span className={`wt-s-badge wt-s-badge-${tone}`}>{children}</span>
}

// Number inputs keep a local text draft so clearing or typing a partial value does
// not fight the min/max clamping done on commit.
export function NumberField({
  label,
  value,
  min,
  max,
  step,
  fallback,
  placeholder,
  onCommit,
}: {
  label: string
  value: number
  min?: number
  max?: number
  step?: number
  fallback: number
  placeholder?: string
  onCommit: (value: number) => void
}) {
  const [text, setText] = useState(String(value))

  useEffect(() => {
    setText((prev) => (prev.trim() !== '' && Number(prev) === value ? prev : String(value)))
  }, [value])

  function clamp(n: number): number {
    let next = n
    if (min !== undefined) next = Math.max(min, next)
    if (max !== undefined) next = Math.min(max, next)
    return next
  }

  return (
    <Field label={label}>
      <input
        type="number"
        min={min}
        max={max}
        step={step}
        placeholder={placeholder}
        value={text}
        onChange={(e) => {
          const raw = e.target.value
          setText(raw)
          const n = Number(raw)
          if (raw.trim() !== '' && Number.isFinite(n)) onCommit(clamp(n))
        }}
        onBlur={() => {
          const n = Number(text)
          const next = text.trim() !== '' && Number.isFinite(n) ? clamp(n) : fallback
          onCommit(next)
          setText(String(next))
        }}
      />
    </Field>
  )
}
