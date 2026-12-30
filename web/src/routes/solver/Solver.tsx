import { useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api } from './lib/api'
import { useRun } from './lib/useRun'
import { active, clock, duration, type Options, type Run, type Scope } from './lib/schema'
import NetworkMap from './components/NetworkMap'
import Progress from './components/Progress'
import Itinerary from './components/Itinerary'
import styles from './Solver.module.css'

const defaults: Options = { scope: 'city', ready: 10800, start: '', width: 48, maxSeconds: 60, inferred: true, seedIncumbent: true }
const statusLabel = (run: Run) => run.status === 'partial' ? 'Incomplete' : run.status === 'completed' ? 'Complete' : run.status[0].toUpperCase() + run.status.slice(1)

export default function Solver() {
  const { runId } = useParams()
  const navigate = useNavigate()
  const { run, network, history, checkpoint, selection, setSelection, error: runError } = useRun(runId)
  const [runs, setRuns] = useState<Run[]>([])
  const [options, setOptions] = useState(defaults)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [cancelRequested, setCancelRequested] = useState(false)
  const [mode, setMode] = useState<'auto' | 'partial' | 'complete'>('auto')
  const [journeyTime, setJourneyTime] = useState<number | null>(null)
  const [playing, setPlaying] = useState(false)
  const [legIndex, setLegIndex] = useState<number | null>(null)
  useEffect(() => {
    api.list().then(rows => {
      setRuns(rows)
      if (!runId && rows.some(active)) navigate('/solver/' + rows.find(active)!.id, { replace: true })
    }).catch(e => setError(e.message))
  }, [runId, run?.status, navigate])
  useEffect(() => { setMode('auto'); setJourneyTime(null); setPlaying(false); setLegIndex(null); setCancelRequested(false) }, [runId])
  useEffect(() => { if (run) setOptions({ ...defaults, ...run.options }) }, [run?.id])
  const journey = mode === 'partial' ? checkpoint?.partial : mode === 'complete' ? checkpoint?.complete : active(run) ? checkpoint?.partial ?? checkpoint?.complete : checkpoint?.complete ?? checkpoint?.partial
  const time = journey ? Math.max(journey.depart, Math.min(journey.arrive, journeyTime ?? journey.arrive)) : 0
  useEffect(() => {
    if (!playing || !journey) return
    const timer = window.setInterval(() => setJourneyTime(prev => {
      const next = Math.min(journey.arrive, (prev ?? journey.depart) + 60)
      return next
    }), 100)
    return () => window.clearInterval(timer)
  }, [playing, journey?.depart, journey?.arrive])
  useEffect(() => { if (playing && journey && time >= journey.arrive) setPlaying(false) }, [time, journey?.arrive, playing])
  const update = <K extends keyof Options>(key: K, value: Options[K]) => setOptions(previous => ({ ...previous, [key]: value }))
  const launch = async () => {
    setBusy(true); setError('')
    try { const created = await api.start(options); navigate('/solver/' + created.id) }
    catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  const cancel = async () => {
    if (!run) return
    setCancelRequested(true)
    try { await api.cancel(run.id) } catch (e) { setError((e as Error).message); setCancelRequested(false) }
  }
  const required = network?.required ?? run?.required ?? (options.scope === 'L' ? 24 : 472)
  const progress = checkpoint?.complete?.visited ?? checkpoint?.partial?.visited ?? 0
  const shownCoverage = journey?.visited ?? progress
  const latest = history.at(-1)
  return <main className={styles.page}>
    <header className={styles.header}><Link to="/">← Subway Challenge</Link><nav><Link to="/visualizer">Station explorer</Link><span>Solver</span></nav></header>
    <div className={styles.title}><div><h1>Challenge solver</h1><p>Historical timetable · Beam search</p></div>{run && <div className={styles.status} data-active={active(run)}><i/>{statusLabel(run)}{active(run) && run.phase ? <small>{run.phase}</small> : null}</div>}</div>
    {(error || runError || run?.error) && <div className={styles.error} role="alert">{error || runError || run?.error}{error?.includes('API') && <div><code>python3 -B subway_solver/server.py</code></div>}</div>}
    <div className={styles.workspace}>
      <aside className={styles.settings}>
        <h2>Run parameters</h2>
        <form onSubmit={e => { e.preventDefault(); launch() }}>
          <label>Network<select value={options.scope} onChange={e => setOptions(old => ({ ...old, scope: e.target.value as Scope, ready: e.target.value === 'L' ? 21600 : 10800, start: '' }))}><option value="city">All NYC subway stations</option><option value="L">L line</option></select></label>
          <label>Ready time<input required type="time" value={clock(options.ready)} onChange={e => { const [h, m] = e.target.value.split(':').map(Number); if (Number.isFinite(h + m)) update('ready', h * 3600 + m * 60) }}/></label>
          <label>Starting platform<input placeholder="Automatic seeds" value={options.start} onChange={e => update('start', e.target.value)} list="platform-options"/></label>
          <datalist id="platform-options">{Object.entries(network?.directions ?? {}).filter(([, d]) => d.canBoard).map(([id, d]) => <option key={id} value={id}>{d.name} · {d.routes.join(' ')}</option>)}</datalist>
          <label>Beam width<input required type="number" min="1" max="256" value={options.width} onChange={e => update('width', Number(e.target.value))}/></label>
          <label>Runtime budget (s)<input required type="number" min="1" max="900" value={options.maxSeconds} onChange={e => update('maxSeconds', Number(e.target.value))}/></label>
          <label className={styles.check}><input type="checkbox" checked={options.inferred} onChange={e => update('inferred', e.target.checked)}/> Use inferred station paths</label>
          <label className={styles.check}><input type="checkbox" checked={options.seedIncumbent} onChange={e => update('seedIncumbent', e.target.checked)}/> Greedy incumbent &amp; rollouts</label>
          {active(run) ? <button type="button" className={styles.stop} disabled={cancelRequested} onClick={cancel}>{cancelRequested ? 'Stopping…' : 'Stop search'}</button> : <button type="submit" className={styles.primary} disabled={busy || runs.some(active)}>{busy ? 'Starting…' : 'Start search'}</button>}
        </form>
        <div className={styles.runList}><h2>Run history</h2>{!runs.length && <p>No saved runs.</p>}{runs.map(item => <Link className={runId === item.id ? styles.activeRun : ''} to={'/solver/' + item.id} key={item.id}><span>{item.options.scope === 'city' ? 'Citywide' : 'L line'} · {statusLabel(item)}</span><small>{new Date(item.createdAt).toLocaleString()} · width {item.options.width}</small></Link>)}</div>
      </aside>
      <section className={styles.center}>
        <div className={styles.metrics}>
          <div><span>Candidate coverage</span><strong>{shownCoverage}<small>/{required}</small></strong></div>
          <div><span>Journey duration</span><strong>{journey ? duration(journey.elapsedS) : '—'}</strong></div>
          <div><span>States expanded</span><strong>{latest?.expanded.toLocaleString() ?? '—'}</strong></div>
        </div>
        {network ? <NetworkMap network={network} itinerary={journey ?? null} time={journey ? time : null} legIndex={legIndex}/> : <div className={styles.empty}><h2>{run ? 'Preparing the network' : 'Start a search'}</h2><p>{run ? run.phase ?? 'Loading timetable…' : 'Explore intermediate routes as the solver runs. Choose a previous run to replay its checkpoints.'}</p></div>}
        <Progress history={history} selected={checkpoint?.sequence ?? selection ?? latest?.sequence} selection={selection} onSelect={value => { setSelection(value); setJourneyTime(null); setPlaying(false); setLegIndex(null) }} required={required}/>
      </section>
      <aside className={styles.inspector}>
        <div className={styles.sectionHeading}><h2>Itinerary</h2>{checkpoint && <small>Checkpoint {checkpoint.sequence}</small>}</div>
        {checkpoint && <div className={styles.tabs}><button className={journey === checkpoint.partial ? styles.tabActive : ''} disabled={!checkpoint.partial} onClick={() => { setMode('partial'); setJourneyTime(null); setPlaying(false); setLegIndex(null) }}>Partial</button><button className={journey === checkpoint.complete ? styles.tabActive : ''} disabled={!checkpoint.complete} onClick={() => { setMode('complete'); setJourneyTime(null); setPlaying(false); setLegIndex(null) }}>Complete</button></div>}
        {journey && network ? <>
          <div className={styles.playback}>
            <div className={styles.sectionHeading}><span>{clock(time)} <small>service time</small></span><button className={styles.secondary} onClick={() => { if (playing) setPlaying(false); else { if (time >= journey.arrive) setJourneyTime(journey.depart); setPlaying(true) } }}>{playing ? 'Pause' : 'Play'}</button></div>
            <input aria-label="Itinerary time" type="range" min={journey.depart} max={journey.arrive} value={time} step={1} onChange={e => { setPlaying(false); setJourneyTime(Number(e.target.value)) }}/>
            <div className={styles.chartLabels}><span>{clock(journey.depart)}</span><span>{clock(journey.arrive)}</span></div>
            <p>{journey.visits.filter(v => v.time <= time).length} visited by this point · {journey.legs.length} rides · {journey.strategy === 'greedy' ? 'Greedy incumbent' : journey.strategy === 'beam_rollout' ? 'Beam + greedy completion' : 'Beam candidate'}</p>
          </div>
          <Itinerary journey={journey} network={network} selected={legIndex} onSelect={setLegIndex} time={time}/>
        </> : <p className={styles.placeholder}>The first independently replayed candidate will appear here.</p>}
      </aside>
    </div>
    <footer className={styles.footer}><span>{run?.dates?.join(' – ') ?? 'Pinned October 2025 service'} · New York service time</span><span>Experimental itineraries · Not for navigation</span></footer>
  </main>
}
