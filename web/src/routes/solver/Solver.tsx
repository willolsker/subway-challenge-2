import { useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api } from './lib/api'
import { useRun } from './lib/useRun'
import { active, clock, duration, type Algorithm, type Options, type Run, type Scope } from './lib/schema'
import NetworkMap from './components/NetworkMap'
import Progress from './components/Progress'
import Itinerary from './components/Itinerary'
import styles from './Solver.module.css'

const defaults: Options = {
  scope: 'city',
  ready: 18000,
  start: '',
  width: 48,
  maxSeconds: null,
  adaptive: true,
  algorithm: 'lns',
  exploreTimes: true,
  exploreDates: true,
  inferred: true,
  seedIncumbent: true,
  useGtfsFloors: false,
  maxStreetWalkM: 1000,
  walkSpeedMps: 1.4,
  optimizeMargin: false,
  useSa: true,
}

const strategyNames: Record<string, string> = {
  greedy: 'Greedy incumbent',
  beam_rollout: 'Beam + greedy completion',
  beam: 'Beam candidate',
  smart_greedy: 'Branch-aware greedy',
  macro_tour: 'Macro-branch tour',
  deadhead_bridge: 'LNS · deadhead bridge',
  tail_repair: 'LNS · tail repair',
  relocate: 'LNS · block relocate',
  two_opt: 'LNS · 2-opt reversal',
  retime: 'LNS · retimed start',
}

const algoOf = (opts: Options): Algorithm => opts.algorithm ?? (opts.adaptive ? 'adaptive' : 'fixed')
const algoLabel = (opts: Options) => {
  const a = algoOf(opts)
  return a === 'lns' ? 'Branch LNS' : a === 'adaptive' ? 'Adaptive beam' : 'Single beam'
}
const modelBadge = (opts: Options) => {
  const floor = opts.useGtfsFloors === false ? 'Physical' : 'GTFS 3m'
  const walk = (opts.maxStreetWalkM ?? 0) > 0 ? `${opts.maxStreetWalkM! >= 1000 ? (opts.maxStreetWalkM! / 1000).toFixed(opts.maxStreetWalkM! % 1000 === 0 ? 0 : 1) + 'km' : opts.maxStreetWalkM + 'm'} walk` : 'No street walk'
  return `${algoLabel(opts)} · ${floor} · ${walk}`
}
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
  useEffect(() => {
    if (!run) return
    const alg = algoOf(run.options)
    setOptions({
      ...defaults,
      ...run.options,
      algorithm: alg,
      adaptive: alg !== 'fixed',
      exploreTimes: run.options.exploreTimes ?? false,
      exploreDates: run.options.exploreDates ?? false,
      useGtfsFloors: run.options.useGtfsFloors ?? true,
      maxStreetWalkM: run.options.maxStreetWalkM ?? 0,
      walkSpeedMps: run.options.walkSpeedMps ?? 1.4,
      optimizeMargin: run.options.optimizeMargin ?? (alg !== 'lns'),
      useSa: run.options.useSa ?? true,
      maxSeconds: run.sessionMaxSeconds === undefined ? run.options.maxSeconds : run.sessionMaxSeconds,
    })
  }, [run?.id, run?.attempt])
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
  const selectedAlg = algoOf(options)
  const activeAlg = run ? algoOf(run.options) : selectedAlg
  const isLnsRun = activeAlg === 'lns'
  const breakdown = journey ? (() => {
    const rideS = journey.legs.reduce((sum, leg) => sum + (leg.arrive - leg.depart), 0)
    const waitS = journey.legs.reduce((sum, leg) => sum + (leg.transfer?.waitS ?? 0), 0)
    const deadheads = journey.legs.filter(leg => leg.new.length === 0).length
    const walks = journey.legs.filter(leg => leg.transfer?.movement.source === 'street_walk').length
    return { rideS, waitS, deadheads, walks }
  })() : null
  return <main className={styles.page}>
    <header className={styles.header}><Link to="/">← Subway Challenge</Link><nav><Link to="/visualizer">Station explorer</Link><span>Solver</span></nav></header>
    <div className={styles.title}><div><h1>Challenge solver</h1><p>Historical timetable · {run ? modelBadge(run.options) : modelBadge(options)}</p></div>{run && <div className={styles.status} data-active={active(run)}><i/>{statusLabel(run)}{(run.attempt ?? 1) > 1 && <small>Session {run.attempt}</small>}{active(run) && run.phase ? <small>{run.phase}</small> : null}</div>}</div>
    {(error || runError || run?.error) && <div className={styles.error} role="alert">{error || runError || run?.error}{error?.includes('API') && <div><code>python3 -B subway_solver/server.py</code></div>}</div>}
    <div className={styles.workspace}>
      <aside className={styles.settings}>
        <form onSubmit={e => { e.preventDefault(); launch() }}>
          <fieldset className={styles.group}>
            <legend>Challenge model</legend>
            <label>Network<select value={options.scope} onChange={e => setOptions(old => ({ ...old, scope: e.target.value as Scope, ready: e.target.value === 'L' ? 21600 : 18000, start: '' }))}><option value="city">All NYC subway stations</option><option value="L">L line</option></select></label>
            <label>Transfer floors
              <div className={styles.segmented} role="group" aria-label="Transfer floors">
                <button type="button" className={!options.useGtfsFloors ? styles.segActive : ''} onClick={() => update('useGtfsFloors', false)}>Physical</button>
                <button type="button" className={options.useGtfsFloors ? styles.segActive : ''} onClick={() => update('useGtfsFloors', true)}>GTFS 3m</button>
              </div>
              <small className={styles.hint}>{options.useGtfsFloors ? 'Enforces GTFS min_transfer_time floors (e.g. 180s same-station).' : 'Removes artificial 180s floors while keeping forbidden transfers blocked.'}</small>
            </label>
            <label>Street transfers<select value={options.maxStreetWalkM ?? 0} onChange={e => update('maxStreetWalkM', Number(e.target.value))}>
              <option value={0}>Off (complex transfers only)</option>
              <option value={500}>Up to 500 m</option>
              <option value={1000}>Up to 1,000 m</option>
              <option value={1500}>Up to 1,500 m</option>
              <option value={2000}>Up to 2,000 m</option>
            </select></label>
            {(options.maxStreetWalkM ?? 0) > 0 && <label>Street pace<select value={options.walkSpeedMps ?? 1.4} onChange={e => update('walkSpeedMps', Number(e.target.value))}>
              <option value={1.4}>Walk · 1.4 m/s (19 min/mi)</option>
              <option value={1.9}>Brisk · 1.9 m/s (14 min/mi)</option>
              <option value={2.7}>Jog · 2.7 m/s (10 min/mi)</option>
              <option value={3.61}>Run (3:15 marathon) · 3.6 m/s (7:26 min/mi)</option>
            </select></label>}
            <label className={styles.check}><input type="checkbox" checked={options.inferred} onChange={e => update('inferred', e.target.checked)}/> Use inferred station paths</label>
          </fieldset>

          <fieldset className={styles.group}>
            <legend>Schedule window</legend>
            <label>{selectedAlg !== 'fixed' && options.exploreTimes ? "Initial ready time" : "Ready time"}<input required type="time" value={clock(options.ready)} onChange={e => { const [h, m] = e.target.value.split(':').map(Number); if (Number.isFinite(h + m)) update('ready', h * 3600 + m * 60) }}/></label>
            <label>Starting platform<input placeholder="Automatic outer seeds" value={options.start} onChange={e => update('start', e.target.value)} list="platform-options"/></label>
            <datalist id="platform-options">{Object.entries(network?.directions ?? {}).filter(([, d]) => d.canBoard).map(([id, d]) => <option key={id} value={id}>{d.name} · {d.routes.join(' ')}</option>)}</datalist>
            {selectedAlg !== 'fixed' && <label className={styles.check}><input type="checkbox" checked={!!options.exploreDates} onChange={e => update('exploreDates', e.target.checked)}/> Explore calendar scenarios</label>}
            {selectedAlg !== 'fixed' && <label className={styles.check}><input type="checkbox" checked={options.exploreTimes} onChange={e => update('exploreTimes', e.target.checked)}/> Explore departure hours</label>}
          </fieldset>

          <fieldset className={styles.group}>
            <legend>Search strategy</legend>
            <label>Algorithm<select value={selectedAlg} onChange={e => {
              const algorithm = e.target.value as Algorithm
              const adaptive = algorithm !== 'fixed'
              setOptions(old => ({
                ...old, algorithm, adaptive,
                exploreTimes: adaptive, exploreDates: adaptive ? old.exploreDates : false,
                optimizeMargin: algorithm !== 'lns',
                maxSeconds: adaptive ? null : 60,
              }))
            }}>
              <option value="lns">Branch LNS (recommended)</option>
              <option value="adaptive">Adaptive beam (legacy)</option>
              <option value="fixed">Single beam benchmark</option>
            </select></label>
            <label className={styles.check}><input type="checkbox" checked={!!options.optimizeMargin} onChange={e => update('optimizeMargin', e.target.checked)}/> Penalize tight transfers (&lt;45s)</label>
            {selectedAlg !== 'fixed' && <label className={styles.check}><input type="checkbox" checked={options.maxSeconds == null} onChange={e => update('maxSeconds', e.target.checked ? null : 120)}/> Run until stopped</label>}
            {options.maxSeconds != null && <label>Runtime budget (s)<input required type="number" min="1" max="900" value={options.maxSeconds} onChange={e => update('maxSeconds', Number(e.target.value))}/></label>}
            <details className={styles.advanced}>
              <summary>Advanced</summary>
              {selectedAlg === 'lns' && <label className={styles.check}><input type="checkbox" checked={options.useSa ?? true} onChange={e => update('useSa', e.target.checked)}/> Simulated annealing escapes</label>}
              {selectedAlg !== 'lns' && <label>Beam width<input required type="number" min="1" max="256" value={options.width} onChange={e => update('width', Number(e.target.value))}/></label>}
              {selectedAlg !== 'lns' && <label className={styles.check}><input type="checkbox" checked={options.seedIncumbent} onChange={e => update('seedIncumbent', e.target.checked)}/> Greedy incumbent &amp; rollouts</label>}
            </details>
          </fieldset>

          {run?.options.adaptive && !active(run) && <>
            <button type="button" className={styles.primary} disabled={busy || runs.some(active)} onClick={resume}>{busy ? 'Starting…' : 'Resume search'}</button>
            <small className={styles.resumeNote}>Uses saved model settings and the runtime budget above.</small>
          </>}
          {active(run) ? <button type="button" className={styles.stop} disabled={cancelRequested} onClick={cancel}>{cancelRequested ? 'Stopping…' : 'Stop search'}</button> : <button type="submit" className={styles.primary} disabled={busy || runs.some(active)}>{busy ? 'Starting…' : run ? 'Start new search' : 'Start search'}</button>}
        </form>
        <div className={styles.runList}><h2>Run history</h2>{!runs.length && <p>No saved runs.</p>}{runs.map(item => <Link className={runId === item.id ? styles.activeRun : ''} to={'/solver/' + item.id} key={item.id}><span>{item.options.scope === 'city' ? 'Citywide' : 'L line'} · {statusLabel(item)}</span><small>{modelBadge(item.options)}</small><small>{new Date(item.createdAt).toLocaleString()}</small></Link>)}</div>
      </aside>
      <section className={styles.center}>
        <div className={styles.metrics}>
          <div><span>Candidate coverage</span><strong>{shownCoverage}<small>/{required}</small></strong></div>
          <div><span>Best complete</span><strong>{metrics?.completeElapsedS != null ? duration(metrics.completeElapsedS) : '—'}</strong>{breakdown && <small className={styles.metricSub}>{duration(breakdown.rideS)} ride · {duration(breakdown.waitS)} wait · {breakdown.deadheads} deadheads{breakdown.walks ? ` · ${breakdown.walks} walks` : ''}</small>}</div>
          <div><span>{isLnsRun ? 'LNS iterations' : 'States expanded'}</span><strong>{metrics?.expanded.toLocaleString() ?? '—'}</strong>{isLnsRun && metrics?.generated != null && <small className={styles.metricSub}>{metrics.generated.toLocaleString()} accepted moves</small>}</div>
        </div>
        {network ? <NetworkMap network={network} itinerary={journey ?? null} time={journey ? time : null} legIndex={legIndex}/> : <div className={styles.empty}><h2>{run ? 'Preparing the network' : 'Start a search'}</h2><p>{run ? run.phase ?? 'Loading timetable…' : 'Run Branch LNS with physical walk times and optional street transfers to beat the 31h baseline.'}</p></div>}
        <Progress liveMetrics={metrics} history={history} selected={checkpoint?.sequence ?? selection ?? latest?.sequence} selection={selection} onSelect={value => { setSelection(value); setJourneyTime(null); setPlaying(false); setLegIndex(null) }} required={required} isLns={isLnsRun}/>
      </section>
      <aside className={styles.inspector}>
        <div className={styles.sectionHeading}><h2>Itinerary</h2>{checkpoint && <small>Checkpoint {checkpoint.sequence}</small>}</div>
        {checkpoint && <div className={styles.tabs}><button className={journey === checkpoint.partial && mode !== "current" ? styles.tabActive : ''} disabled={!checkpoint.partial} onClick={() => { setMode('partial'); setJourneyTime(null); setPlaying(false); setLegIndex(null) }}>Best partial</button><button className={journey === checkpoint.complete ? styles.tabActive : ''} disabled={!checkpoint.complete} onClick={() => { setMode('complete'); setJourneyTime(null); setPlaying(false); setLegIndex(null) }}>Best complete</button>{run?.options.adaptive && <button className={journey === checkpoint.current ? styles.tabActive : ''} disabled={!checkpoint.current} onClick={() => { setMode('current'); setJourneyTime(null); setPlaying(false); setLegIndex(null) }}>{isLnsRun ? 'Current SA' : 'Current round'}</button>}</div>}
        {journey && network ? <>
          <div className={styles.playback}>
            <div className={styles.sectionHeading}><span>{journey.serviceDate && <small>{journey.serviceDate} · </small>}{journeyClock(time)} <small>service time</small></span><button className={styles.secondary} onClick={() => { if (playing) setPlaying(false); else { if (time >= journey.arrive) setJourneyTime(journey.depart); setPlaying(true) } }}>{playing ? 'Pause' : 'Play'}</button></div>
            <input aria-label="Itinerary time" type="range" min={journey.depart} max={journey.arrive} value={time} step={1} onChange={e => { setPlaying(false); setJourneyTime(Number(e.target.value)) }}/>
            <div className={styles.chartLabels}><span>{journeyClock(journey.depart)}</span><span>{journeyClock(journey.arrive)}</span></div>
            <p>{network.directions[journey.start]?.name ?? journey.start} · {journeyClock(journey.depart)} departure · {duration(journey.elapsedS)}<br/>{journey.visits.filter(v => v.time <= time).length} visited by this point · {journey.legs.length} rides · {strategyNames[journey.strategy ?? ''] ?? journey.strategy ?? 'Candidate'}</p>
          </div>
          <Itinerary journey={journey} network={network} selected={legIndex} onSelect={setLegIndex} time={time}/>
        </> : <p className={styles.placeholder}>The first independently replayed candidate will appear here.</p>}
      </aside>
    </div>
    <footer className={styles.footer}><span>{run?.scenarios?.length ? run.scenarios.length + ' calendar scenarios · 2025 GTFS' : run?.dates?.join(' – ') ?? 'Pinned October 2025 service'} · New York service time</span><span>Experimental itineraries · Not for navigation</span></footer>
  </main>
}
