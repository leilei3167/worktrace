import { Dialog } from './Dialog'

interface ConfirmDialogProps {
  title: string
  description: string
  confirmLabel: string
  cancelLabel?: string
  confirmClassName?: string
  busy?: boolean
  busyLabel?: string
  onConfirm: () => void
  onCancel: () => void
}

export function ConfirmDialog({
  title,
  description,
  confirmLabel,
  cancelLabel = '取消',
  confirmClassName,
  busy = false,
  busyLabel,
  onConfirm,
  onCancel,
}: ConfirmDialogProps) {
  return (
    <Dialog
      role="alertdialog"
      labelledBy="wt-confirm-title"
      describedBy="wt-confirm-desc"
      className="wt-confirm"
      onClose={onCancel}
    >
      <h2 id="wt-confirm-title" className="wt-dialog-title">
        {title}
      </h2>
      <p id="wt-confirm-desc" className="wt-confirm-desc">
        {description}
      </p>
      <div className="wt-dialog-actions">
        <button type="button" onClick={onCancel} disabled={busy}>
          {cancelLabel}
        </button>
        <button
          type="button"
          className={confirmClassName}
          onClick={onConfirm}
          disabled={busy}
        >
          {busy && busyLabel ? busyLabel : confirmLabel}
        </button>
      </div>
    </Dialog>
  )
}
