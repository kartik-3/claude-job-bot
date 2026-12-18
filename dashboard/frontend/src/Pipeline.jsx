import { useCallback, useEffect, useRef, useState } from 'react'
import { api, splitCsv } from './api'
import { APPLY_CONFIRM } from './constants'
import ConfirmModal from './ConfirmModal'
import TaskPanel from './TaskPanel'
import StatusReport from './StatusReport'
import './Pipeline.css'

const POLL_MS = 1000

export default function Pipeline({ onToast, onTaskFinished }) {
  // Keep callbacks stable so child effects don't refetch on every parent render.
  const toastRef = useRef(onToast)
  const finishedRef = useRef(onTaskFinished)
  toastRef.current = onToast
  finishedRef.current = onTaskFinished
  const toast = useCallback((m, err) => toastRef.current(m, err), [])

  const [task, setTask] = useState(null)
  const [lines, setLines] = useState([])
  const [history, setHistory] = useState([])
  const [refreshKey, setRefreshKey] = useState(0)
  const [pendingApply, setPendingApply] = useState(null) // { ats } while confirming

  const nextRef = useRef(0)
  const taskIdRef = useRef(null)

  const busy = task?.status === 'running'

  const loadHistory = useCallback(async () => {
    try { setHistory(await api('/api/tasks/')) } catch { /* shown elsewhere */ }
  }, [])

  const track = useCallback(id => {
    taskIdRef.current = id
    nextRef.current = 0
    setLines([])
  }, [])

  // Poll the tracked task while it runs.
  useEffect(() => {
    if (!task || task.status !== 'running') return
    const id = task.id
    const timer = setInterval(async () => {
      try {
        const d = await api(`/api/tasks/${id}/?since=${nextRef.current}`)
        if (taskIdRef.current !== id) return
        nextRef.current = d.next
        if (d.lines.length) setLines(l => [...l, ...d.lines])
        setTask(d.task)
        if (d.task.status !== 'running') {
          loadHistory()
          setRefreshKey(k => k + 1)
          finishedRef.current?.()
          toastRef.current(`${d.task.command}: ${d.task.status}`, d.task.status === 'failed')
        }
      } catch (e) { toastRef.current(e.message, true) }
    }, POLL_MS)
    return () => clearInterval(timer)
  }, [task?.id, task?.status, loadHistory])

  const select = useCallback(async id => {
    try {
      track(id)
      const d = await api(`/api/tasks/${id}/`)
      nextRef.current = d.next
      setLines(d.lines)
      setTask(d.task)
    } catch (e) { toast(e.message, true) }
  }, [track, toast])

  // On mount: resume the most recent task (it may still be running).
  useEffect(() => {
    api('/api/tasks/').then(list => {
      setHistory(list)
      if (list.length) select(list[0].id)
    }).catch(e => toast(e.message, true))
  }, [select, toast])

  async function start(command, body) {
    try {
      const t = await api(`/api/tasks/${command}/`, { method: 'POST', body })
      track(t.id)
      setTask(t)
      loadHistory()
    } catch (e) {
      toast(e.message, true)
    }
  }

  async function cancel() {
    try { setTask(await api(`/api/tasks/${task.id}/cancel/`, { method: 'POST' })) }
    catch (e) { toast(e.message, true) }
  }

  return (
    <div className="pipeline">
      <div className="cards">
        <DiscoverCard busy={busy} onRun={b => start('discover', b)} />
        <EvaluateCard busy={busy} onRun={b => start('evaluate', b)} />
        <RegateCard busy={busy} onRun={apply => start('regate', { apply })} />
        <TailorCard busy={busy} onRun={() => start('tailor', {})} />
        <ApplyCard busy={busy} onDryRun={ats => start('apply', { ats })} onLive={ats => setPendingApply({ ats })} />
      </div>

      {pendingApply && (
        <ApplyLiveModal
          ats={pendingApply.ats}
          onCancel={() => setPendingApply(null)}
          onConfirm={() => { setPendingApply(null); start('apply', { ats: pendingApply.ats, submit: true, confirm: APPLY_CONFIRM }) }}
        />
      )}

      <TaskPanel task={task} lines={lines} history={history} onCancel={cancel} onSelect={select} />
      <StatusReport
        refreshKey={refreshKey}
        busy={busy}
        onToast={toast}
        onCleared={() => { setRefreshKey(k => k + 1); finishedRef.current?.() }}
      />
    </div>
  )
}

function Card({ title, desc, children }) {
  return (
    <section className="panel card">
      <h2>{title}</h2>
      <p className="muted">{desc}</p>
      {children}
    </section>
  )
}

function DiscoverCard({ busy, onRun }) {
  const [companies, setCompanies] = useState('')
  return (
    <Card title="Discover" desc="Pull new jobs from the ATS sources in sources.yaml.">
      <label>Companies <input placeholder="comma-separated, blank = all" value={companies} onChange={e => setCompanies(e.target.value)} /></label>
      <button className="btn btn-primary" disabled={busy} onClick={() => onRun({ companies: splitCsv(companies) })}>Run discover</button>
    </Card>
  )
}

function EvaluateCard({ busy, onRun }) {
  const [f, setF] = useState({ companies: '', days: '', locations: '', job_id: '' })
  const set = k => e => setF(s => ({ ...s, [k]: e.target.value }))
  function run() {
    const days = f.days.trim() === '' ? null : Number(f.days)
    if (days !== null && (!Number.isInteger(days) || days < 0)) return alert('Days must be a whole number')
    onRun({ companies: splitCsv(f.companies), days, locations: splitCsv(f.locations), job_id: f.job_id.trim() || null })
  }
  return (
    <Card title="Evaluate" desc="Score new jobs against your resume with the LLM.">
      <label>Companies <input placeholder="comma-separated" value={f.companies} onChange={set('companies')} /></label>
      <label>Added in last N days <input inputMode="numeric" value={f.days} onChange={set('days')} /></label>
      <label>Locations <input placeholder="comma-separated" value={f.locations} onChange={set('locations')} /></label>
      <label>Single job ID <input value={f.job_id} onChange={set('job_id')} /></label>
      <button className="btn btn-primary" disabled={busy} onClick={run}>Run evaluate</button>
    </Card>
  )
}

function RegateCard({ busy, onRun }) {
  function apply() {
    const ok = window.confirm(
      'Mark every job that fails your current filters as should_not_apply?\n\n' +
      'The database is backed up first. Jobs you have tailored or applied to are never touched. ' +
      'Run Preview first to see what would change.'
    )
    if (ok) onRun(true)
  }
  return (
    <Card title="Re-apply filters" desc="Re-check jobs already in the database against your current location, seniority and role filters. Preview lists what would change; Apply marks them should_not_apply after backing up the database.">
      <div className="row">
        <button className="btn btn-primary" disabled={busy} onClick={() => onRun(false)}>Preview</button>
        <button className="btn btn-danger" disabled={busy} onClick={apply}>Apply changes…</button>
      </div>
    </Card>
  )
}

function TailorCard({ busy, onRun }) {
  return (
    <Card title="Tailor" desc="Generate tailored resumes and cover letters for should_apply jobs. Runs without per-document review for now.">
      <button className="btn btn-primary" disabled={busy} onClick={onRun}>Run tailor</button>
    </Card>
  )
}

function ApplyCard({ busy, onDryRun, onLive }) {
  const [ats, setAts] = useState('')
  const val = ats.trim() || null
  return (
    <Card title="Apply" desc="Fill application forms for tailored jobs. Dry run fills and screenshots but never submits.">
      <label>ATS filter <input placeholder="e.g. greenhouse, blank = all" value={ats} onChange={e => setAts(e.target.value)} /></label>
      <div className="row">
        <button className="btn btn-primary" disabled={busy} onClick={() => onDryRun(val)}>Dry run</button>
        <button className="btn btn-danger" disabled={busy} onClick={() => onLive(val)}>Submit for real…</button>
      </div>
    </Card>
  )
}

function ApplyLiveModal({ ats, onConfirm, onCancel }) {
  return (
    <ConfirmModal
      title="Submit real applications?"
      message={`This submits live applications to every tailored job${ats ? ` on ${ats}` : ''}, one every 30 seconds. Applications cannot be unsent.`}
      token={APPLY_CONFIRM}
      confirmLabel="Submit applications"
      danger
      onConfirm={onConfirm}
      onCancel={onCancel}
    />
  )
}
