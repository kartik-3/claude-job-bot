import { useCallback, useEffect, useState } from 'react'
import { api } from './api'
import { STATUSES, CLEAR_CONFIRM } from './constants'
import ConfirmModal from './ConfirmModal'

// Status counts, company breakdown, report table + CSV download, and Clear.
export default function StatusReport({ refreshKey, busy, onToast, onCleared }) {
  const [status, setStatus] = useState(null)
  const [showCompanies, setShowCompanies] = useState(false)
  const [filter, setFilter] = useState('')
  const [rows, setRows] = useState(null)
  const [confirmClear, setConfirmClear] = useState(false)

  const load = useCallback(async () => {
    try {
      setStatus(await api(`/api/status/?companies=${showCompanies ? 1 : 0}`))
    } catch (e) { onToast(e.message, true) }
  }, [showCompanies, onToast])

  useEffect(() => { load() }, [load, refreshKey])

  useEffect(() => {
    let live = true
    api(`/api/report/${filter ? `?status=${filter}` : ''}`)
      .then(r => { if (live) setRows(r) })
      .catch(e => onToast(e.message, true))
    return () => { live = false }
  }, [filter, refreshKey, onToast])

  async function clearAll() {
    setConfirmClear(false)
    try {
      const { deleted } = await api('/api/jobs/clear/', { method: 'DELETE', body: { confirm: CLEAR_CONFIRM } })
      onToast(`Deleted ${deleted} jobs`)
      onCleared()
    } catch (e) { onToast(e.message, true) }
  }

  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Status</h2>
        <label className="check">
          <input type="checkbox" checked={showCompanies} onChange={e => setShowCompanies(e.target.checked)} />
          per-company breakdown
        </label>
      </div>

      {status && (
        <>
          <div className="chips">
            <span className="chip chip-total">total <strong>{status.total}</strong></span>
            {Object.entries(status.by_status).map(([s, n]) => (
              <span key={s} className={`chip s-${s}`}>{s.replace(/_/g, ' ')} <strong>{n}</strong></span>
            ))}
          </div>
          {showCompanies && status.companies && (
            <div className="table-scroll">
              <table className="mini">
                <thead><tr><th>Company</th><th>ATS</th><th>Total</th><th>Apply</th><th>Reject</th><th>Pending</th></tr></thead>
                <tbody>
                  {status.companies.map(c => (
                    <tr key={`${c.company}/${c.ats}`}>
                      <td>{c.company}</td><td>{c.ats}</td><td>{c.total}</td>
                      <td>{c.to_apply}</td><td>{c.rejected}</td><td>{c.pending}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}

      <div className="panel-head report-head">
        <h2>Report</h2>
        <div className="row">
          <select value={filter} onChange={e => setFilter(e.target.value)}>
            <option value="">all evaluated</option>
            {STATUSES.filter(s => s !== 'new').map(s => <option key={s} value={s}>{s}</option>)}
          </select>
          <a className="btn" href={`/api/report/?format=csv${filter ? `&status=${filter}` : ''}`} download>
            Download CSV
          </a>
        </div>
      </div>
      {rows === null ? <p className="muted">Loading…</p> : rows.length === 0 ? (
        <p className="muted">No evaluated jobs found.</p>
      ) : (
        <div className="table-scroll">
          <table className="mini">
            <thead><tr><th>Score</th><th>Status</th><th>Company</th><th>Title</th><th>Link</th></tr></thead>
            <tbody>
              {rows.slice(0, 200).map((r, i) => (
                <tr key={i}>
                  <td>{r.score === '' ? '–' : r.score}</td>
                  <td><span className={`chip s-${r.status}`}>{r.status}</span></td>
                  <td>{r.company}</td><td>{r.title}</td>
                  <td>{r.url && <a href={r.url} target="_blank" rel="noreferrer">Open</a>}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {rows.length > 200 && <p className="muted">Showing 200 of {rows.length} — download the CSV for all.</p>}
        </div>
      )}

      <div className="danger-zone">
        <div>
          <strong>Clear database</strong>
          <p className="muted">Permanently deletes every job. This cannot be undone.</p>
        </div>
        <button className="btn btn-danger" disabled={busy || !status?.total} onClick={() => setConfirmClear(true)}>
          Clear all jobs…
        </button>
      </div>

      {confirmClear && (
        <ConfirmModal
          title="Delete all jobs?"
          message={`This permanently deletes all ${status?.total ?? ''} jobs from the database.`}
          token={CLEAR_CONFIRM}
          confirmLabel="Delete everything"
          danger
          onConfirm={clearAll}
          onCancel={() => setConfirmClear(false)}
        />
      )}
    </section>
  )
}
