import { useState } from 'react'

// Requires the user to type `token` exactly before the confirm button enables.
export default function ConfirmModal({ title, message, token, confirmLabel, danger, onConfirm, onCancel }) {
  const [text, setText] = useState('')
  const ok = text === token
  return (
    <div className="modal-backdrop" onMouseDown={onCancel}>
      <div className="modal" role="dialog" aria-modal="true" onMouseDown={e => e.stopPropagation()}>
        <h2>{title}</h2>
        <p>{message}</p>
        <label className="modal-label">
          Type <code>{token}</code> to continue
          <input
            autoFocus
            value={text}
            onChange={e => setText(e.target.value)}
            onKeyDown={e => { if (e.key === 'Enter' && ok) onConfirm() }}
          />
        </label>
        <div className="modal-actions">
          <button className="btn" onClick={onCancel}>Cancel</button>
          <button className={`btn ${danger ? 'btn-danger' : 'btn-primary'}`} disabled={!ok} onClick={onConfirm}>
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  )
}
