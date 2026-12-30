import { useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api } from './lib/api'
import { useRun } from './lib/useRun'
import { active, clock, duration, type Options, type Run, type Scope } from './lib/schema'
import NetworkMap from './components/NetworkMap'
import Progress from './components/Progress'
import Itinerary from './components/Itinerary'
import styles from './Solver.module.css'

const defaults: Options = { scope: 'city', ready: 10800, start: '', width: 48, maxSeconds: null, adaptive: true, exploreTimes: true, exploreDates: true, inferred: true, seedIncumbent: true }
const statusLabel = (run: Run) => run.status === 'cancelled' ? 'Stopped' : run.status === 'partial' ? 'Incomplete' : run.status === 'completed' ? 'Complete' : run.status[0].toUpperCase() + run.status.slice(1)

export default function Solver() {
  const { runId } = useParams()
  const navigate = useNavigate()
  const { run, network, history, checkpoint, selection, setSelection, liveMetrics, error: runError, reconnect } = useRun(runId)
  const [runs, setRuns] = useState<Run[]>([])
  const [options, setOptions] = useState(defaults)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [cancelRequested, setCancelRequested] = useState(false)
  const [mode, setMode] = useState<'auto' | 'partial' | 'complete' | 'current'>('auto')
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
  useEffect(() => { if (run) setOptions({ ...defaults, ...run.options, adaptive: run.options.adaptive ?? false, exploreTimes: run.options.exploreTimes ?? false, exploreDates: run.options.exploreDates ?? false, maxSeconds: run.sessionMaxSeconds === undefined ? run.options.maxSeconds : run.sessionMaxSeconds }) }, [run?.id, run?.attempt])
  const journey = mode === 'partial' ? checkpoint?.partial : mode === 'complete' ? checkpoint?.complete : mode === 'current' ? checkpoint?.current : active(run) ? checkpoint?.current ?? checkpoint?.partial ?? checkpoint?.complete : checkpoint?.complete ?? checkpoint?.partial
  const journeyClock = (seconds: number) => clock(seconds - (journey?.dateOffset ?? 0))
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
  const resume = async () => {
    if (!run) return
    setBusy(true); setError('')
    try {
      const resumed = await api.resume(run.id, options.maxSeconds)
      setCancelRequested(false); setMode('auto'); setJourneyTime(null); setPlaying(false); setLegIndex(null)
      reconnect(resumed)
    } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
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
  const metrics = active(run) && liveMetrics && (!latest || liveMetrics.runtimeS >= latest.runtimeS) ? liveMetrics : latest
  return <main className={styles.page}>
    <header className={styles.header}><Link to="/">← Subway Challenge</Link><nav><Link to="/visualizer">Station explorer</Link><span>Solver</span></nav></header>
    <div className={styles.title}><div><h1>Challenge solver</h1><p>Historical timetable · {run ? (run.options.adaptive ? "Adaptive search" : "Beam search") : "Adaptive search"}</p></div>{run && <div className={styles.status} data-active={active(run)}><i/>{statusLabel(run)}{(run.attempt ?? 1) > 1 && <small>Session {run.attempt}</small>}{active(run) && run.phase ? <small>{run.phase}</small> : null}</div>}</div>
    {(error || runError || run?.error) && <div className={styles.error} role="alert">{error || runError || run?.error}{error?.includes('API') && <div><code>python3 -B subway_solver/server.py</code></div>}</div>}
    <div className={styles.workspace}>
      <aside className={styles.settings}>
        <h2>Run parameters</h2>
        <form onSubmit={e => { e.preventDefault(); launch() }}>
          <label>Network<select value={options.scope} onChange={e => setOptions(old => ({ ...old, scope: e.target.value as Scope, ready: e.target.value === 'L' ? 21600 : 10800, start: '' }))}><option value="city">All NYC subway stations</option><option value="L">L line</option></select></label>
          <label>{options.adaptive && options.exploreTimes ? "Initial ready time" : "Ready time"}<input required type="time" value={clock(options.ready)} onChange={e => { const [h, m] = e.target.value.split(':').map(Number); if (Number.isFinite(h + m)) update('ready', h * 3600 + m * 60) }}/></label>
          <label>Starting platform<input placeholder={options.adaptive ? "All boardable directions" : "Automatic seeds"} value={options.start} onChange={e => update('start', e.target.value)} list="platform-options"/></label>
          <datalist id="platform-options">{Object.entries(network?.directions ?? {}).filter(([, d]) => d.canBoard).map(([id, d]) => <option key={id} value={id}>{d.name} · {d.routes.join(' ')}</option>)}</datalist>
          <label>Initial beam width<input required type="number" min="1" max="256" value={options.width} onChange={e => update('width', Number(e.target.value))}/></label>
          <label>Search mode<select value={options.adaptive ? 'adaptive' : 'fixed'} onChange={e => { const adaptive = e.target.value === 'adaptive'; setOptions(old => ({ ...old, adaptive, exploreTimes: adaptive, exploreDates: adaptive, maxSeconds: adaptive ? null : 60 })) }}><option value="adaptive">Adaptive</option><option value="fixed">Single beam</option></select></label>
          {options.adaptive && <label className={styles.check}><input type="checkbox" checked={!!options.exploreDates} onChange={e => update('exploreDates', e.target.checked)}/> Explore calendar scenarios</label>}
          {options.adaptive && <label className={styles.check}><input type="checkbox" checked={options.exploreTimes} onChange={e => update('exploreTimes', e.target.checked)}/> Explore departure times</label>}
          {options.adaptive && <label className={styles.check}><input type="checkbox" checked={options.maxSeconds == null} onChange={e => update('maxSeconds', e.target.checked ? null : 60)}/> Run until stopped</label>}
          {options.maxSeconds != null && <label>Runtime budget (s)<input required type="number" min="1" max="900" value={options.maxSeconds} onChange={e => update('maxSeconds', Number(e.target.value))}/></label>}
          <label className={styles.check}><input type="checkbox" checked={options.inferred} onChange={e => update('inferred', e.target.checked)}/> Use inferred station paths</label>
          <label className={styles.check}><input type="checkbox" checked={options.seedIncumbent} onChange={e => update('seedIncumbent', e.target.checked)}/> Greedy incumbent &amp; rollouts</label>
          {run?.options.adaptive && !active(run) && <>
            <button type="button" className={styles.primary} disabled={busy || runs.some(active)} onClick={resume}>{busy ? 'Starting…' : 'Resume search'}</button>
            <small className={styles.resumeNote}>Uses saved search settings and the selected additional runtime budget.</small>
          </>}
          {active(run) ? <button type="button" className={styles.stop} disabled={cancelRequested} onClick={cancel}>{cancelRequested ? 'Stopping…' : 'Stop search'}</button> : <button type="submit" className={styles.primary} disabled={busy || runs.some(active)}>{busy ? 'Starting…' : run ? 'Start new search' : 'Start search'}</button>}
        </form>
        <div className={styles.runList}><h2>Run history</h2>{!runs.length && <p>No saved runs.</p>}{runs.map(item => <Link className={runId === item.id ? styles.activeRun : ''} to={'/solver/' + item.id} key={item.id}><span>{item.options.scope === 'city' ? 'Citywide' : 'L line'} · {statusLabel(item)}</span><small>{new Date(item.createdAt).toLocaleString()} · {item.options.adaptive ? "adaptive" : "beam"}</small></Link>)}</div>
      </aside>
      <section className={styles.center}>
        <div className={styles.metrics}>
          <div><span>Candidate coverage</span><strong>{shownCoverage}<small>/{required}</small></strong></div>
          <div><span>Best complete</span><strong>{metrics?.completeElapsedS != null ? duration(metrics.completeElapsedS) : '—'}</strong></div>
          <div><span>States expanded</span><strong>{metrics?.expanded.toLocaleString() ?? '—'}</strong></div>
        </div>
        {network ? <NetworkMap network={network} itinerary={journey ?? null} time={journey ? time : null} legIndex={legIndex}/> : <div className={styles.empty}><h2>{run ? 'Preparing the network' : 'Start a search'}</h2><p>{run ? run.phase ?? 'Loading timetable…' : 'Explore intermediate routes as the solver runs. Choose a previous run to replay its checkpoints.'}</p></div>}
        <Progress liveMetrics={metrics} history={history} selected={checkpoint?.sequence ?? selection ?? latest?.sequence} selection={selection} onSelect={value => { setSelection(value); setJourneyTime(null); setPlaying(false); setLegIndex(null) }} required={required}/>
      </section>
      <aside className={styles.inspector}>
        <div className={styles.sectionHeading}><h2>Itinerary</h2>{checkpoint && <small>Checkpoint {checkpoint.sequence}</small>}</div>
        {checkpoint && <div className={styles.tabs}><button className={journey === checkpoint.partial && mode !== "current" ? styles.tabActive : ''} disabled={!checkpoint.partial} onClick={() => { setMode('partial'); setJourneyTime(null); setPlaying(false); setLegIndex(null) }}>Best partial</button><button className={journey === checkpoint.complete ? styles.tabActive : ''} disabled={!checkpoint.complete} onClick={() => { setMode('complete'); setJourneyTime(null); setPlaying(false); setLegIndex(null) }}>Best complete</button>{run?.options.adaptive && <button className={journey === checkpoint.current ? styles.tabActive : ''} disabled={!checkpoint.current} onClick={() => { setMode('current'); setJourneyTime(null); setPlaying(false); setLegIndex(null) }}>Current round</button>}</div>}
        {journey && network ? <>
          <div className={styles.playback}>
            <div className={styles.sectionHeading}><span>{journey.serviceDate && <small>{journey.serviceDate} · </small>}{journeyClock(time)} <small>service time</small></span><button className={styles.secondary} onClick={() => { if (playing) setPlaying(false); else { if (time >= journey.arrive) setJourneyTime(journey.depart); setPlaying(true) } }}>{playing ? 'Pause' : 'Play'}</button></div>
            <input aria-label="Itinerary time" type="range" min={journey.depart} max={journey.arrive} value={time} step={1} onChange={e => { setPlaying(false); setJourneyTime(Number(e.target.value)) }}/>
            <div className={styles.chartLabels}><span>{journeyClock(journey.depart)}</span><span>{journeyClock(journey.arrive)}</span></div>
            <p>{network.directions[journey.start]?.name ?? journey.start} · {journeyClock(journey.depart)} departure · {duration(journey.elapsedS)}<br/>{journey.visits.filter(v => v.time <= time).length} visited by this point · {journey.legs.length} rides · {journey.strategy === 'greedy' ? 'Greedy incumbent' : journey.strategy === 'beam_rollout' ? 'Beam + greedy completion' : 'Beam candidate'}</p>
          </div>
          <Itinerary journey={journey} network={network} selected={legIndex} onSelect={setLegIndex} time={time}/>
        </> : <p className={styles.placeholder}>The first independently replayed candidate will appear here.</p>}
      </aside>
    </div>
    <footer className={styles.footer}><span>{run?.scenarios?.length ? run.scenarios.length + ' calendar scenarios · 2025 GTFS' : run?.dates?.join(' – ') ?? 'Pinned October 2025 service'} · New York service time</span><span>Experimental itineraries · Not for navigation</span></footer>
  </main>
}
