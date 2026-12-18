import { useEffect, useRef } from 'react'

const LABEL = { running: 'Running…', succeeded: 'Succeeded', failed: 'Failed', cancelled: 'Cancelled' }

function fmtTime(iso) {
  return iso ? new Date(iso).toLocaleTimeString() : ''
}

// Live status + log of the current/last task, plus recent runs.
export default function TaskPanel({ task, lines, history, onCancel, onSelect }) {
  const logRef = useRef(null)
  const stick = useRef(true)

  useEffect(() => {
    const el = logRef.current
    if (el && stick.current) el.scrollTop = el.scrollHeight
  }, [lines])

  function onScroll(e) {
    const el = e.target
    stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24
  }

  if (!task) {
    return <section className="panel"><h2>Task log</h2><p className="muted">No tasks yet. Start one above.</p></section>
  }

  return (
    <section className="panel">
      <div className="panel-head">
        <h2>
          {task.command} <span className={`pill pill-${task.status}`}>{LABEL[task.status]}</span>
          {task.status === 'running' && task.cancel_requested && <span className="muted"> cancelling…</span>}
        </h2>
        {task.status === 'running' && (
          <button className="btn" disabled={task.cancel_requested} onClick={onCancel}>Cancel</button>
        )}
      </div>
      {task.summary && <p className="task-summary">{task.summary}</p>}
      {task.error && <p className="task-error">{task.error}</p>}
      <pre className="log" ref={logRef} onScroll={onScroll}>
        {lines.length ? lines.join('\n') : <span className="muted">Waiting for output…</span>}
      </pre>
      {history.length > 1 && (
        <div className="history">
          <h3>Recent runs</h3>
          <ul>
            {history.map(t => (
              <li key={t.id}>
                <button className={`link-btn${t.id === task.id ? ' active' : ''}`} onClick={() => onSelect(t.id)}>
                  {fmtTime(t.started_at)} · {t.command}
                </button>
                <span className={`pill pill-${t.status}`}>{t.status}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  )
}
