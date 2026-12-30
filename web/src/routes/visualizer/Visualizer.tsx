import { Component, useEffect, useMemo, useState, type ReactNode } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { AnimatePresence, motion } from 'motion/react'
import { reveal } from '../../lib/motion'
import { loadIndex, loadStation } from './lib/data'
import { compileScene } from './lib/layout'
import { findPaidPath, linkedSolverPath } from './lib/routing'
import type { StationData, StationSummary } from './lib/schema'
import StationScene, { type Inspection } from './components/StationScene'
import StationPicker from './components/StationPicker'
import RouteBadges from './components/RouteBadges'
import TransferInspector from './components/TransferInspector'
import EvidenceInspector from './components/EvidenceInspector'
import styles from './Visualizer.module.css'

class SceneBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() { return { failed: true } }
  render() { return this.state.failed ? <div className={styles.message}>3D rendering is unavailable. Transfer and evidence inspection remain accessible.</div> : this.props.children }
}

function StationView({ data }: { data: StationData }) {
  const scene = useMemo(() => compileScene(data), [data])
  const platforms = scene.nodes.filter(n => n.source.kind === 'platform')
  const [params] = useSearchParams()
  const requestedHash = params.get('prediction')
  const linked = useMemo(() => requestedHash && requestedHash === data.predictionHash ?
    linkedSolverPath(data.prediction, params.get('from') ?? '', params.get('to') ?? '',
      (params.get('path') ?? '').split(',').filter(Boolean)) : null, [data, params, requestedHash])
  const [origin, setOrigin] = useState(linked?.nodes[0] ?? '')
  const [destination, setDestination] = useState(linked?.nodes.at(-1) ?? '')
  const [useLinked, setUseLinked] = useState(!!linked)
  const chooseOrigin = (id: string) => { setUseLinked(false); setOrigin(id) }
  const chooseDestination = (id: string) => { setUseLinked(false); setDestination(id) }
  const [inspection, setInspection] = useState<Inspection | null>(null)
  const [evidence, setEvidence] = useState(false)
  const [street, setStreet] = useState(true)
  const [reset, setReset] = useState(0)
  const path = useMemo(() => useLinked && linked ? linked : origin && destination ? findPaidPath(data.prediction, origin, destination) : null, [data, origin, destination, useLinked, linked])
  const inspect = (selection: Inspection) => setInspection(selection)
  const onSceneClick = (selection: Inspection) => {
    inspect(selection)
    if (selection.kind === 'node' && platforms.some(n => n.source.id === selection.id)) {
      if (!origin || destination) { chooseOrigin(selection.id); chooseDestination('') }
      else chooseDestination(selection.id)
    } else setEvidence(true)
  }
  return <>
    <section className={styles.stage}>
      <SceneBoundary><StationScene data={data} scene={scene} path={path} inspection={inspection} evidence={evidence} showStreet={street} reset={reset} onInspect={onSceneClick} /></SceneBoundary>
      <div className={styles.stageTop}><span className={styles.modelLabel}>Schematic model</span><button className={styles.reset} onClick={() => setReset(x => x + 1)} aria-label="Reset camera">Reset view ↺</button></div>
      <div className={styles.stageBottom}><span>Drag to rotate · Scroll to zoom</span><span>{scene.levels.length} level{scene.levels.length === 1 ? '' : 's'} shown</span></div>
    </section>
    <aside className={styles.sidebar}>
      <div className={styles.stats}><div><strong>{platforms.length}</strong><span>Platforms</span></div><div><strong>{data.prediction.links.length}</strong><span>Connections</span></div><div><strong>{data.evidence.portals.length}</strong><span>Entrance records</span></div></div>
      <div className={styles.controls}>
        <label><input type="checkbox" checked={street} onChange={e => setStreet(e.target.checked)} /> Street access</label>
        <label><input type="checkbox" checked={evidence} onChange={e => setEvidence(e.target.checked)} /> Evidence overlay</label>
        {evidence && <div className={styles.legend}><span><i className={styles.documented}/>Documented</span><span><i className={styles.inferred}/>Inferred</span></div>}
      </div>
      {requestedHash && !linked && <p role="status" style={{color: 'var(--muted)', fontSize: 12}}>The saved solver path does not match this exported station version. Refresh station data or inspect the model independently.</p>}
      <TransferInspector solverPath={useLinked && !!linked} data={data} platforms={platforms} origin={origin} destination={destination} onOrigin={chooseOrigin} onDestination={chooseDestination} path={path}
        onClear={() => { chooseOrigin(''); chooseDestination(''); setInspection(null) }} onStep={index => { inspect({ kind: 'link', index }); setEvidence(true) }} />
      <AnimatePresence initial={false}>{evidence && <motion.div key="evidence" {...reveal}><EvidenceInspector data={data} scene={scene} inspection={inspection} onInspect={inspect}/></motion.div>}</AnimatePresence>
    </aside>
  </>
}

export default function Visualizer() {
  const { complexId } = useParams()
  const [searchParams] = useSearchParams()
  const navigate = useNavigate()
  const [stations, setStations] = useState<StationSummary[]>([])
  const [data, setData] = useState<StationData | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    loadIndex(controller.signal).then(setStations).catch(e => { if (!controller.signal.aborted) setError(e.message) })
    return () => controller.abort()
  }, [])
  useEffect(() => {
    if (!complexId && stations.length) navigate('/visualizer/' + (stations.some(s => s.id === '621') ? '621' : stations[0].id), { replace: true })
  }, [complexId, stations, navigate])
  useEffect(() => {
    if (!complexId) return
    const controller = new AbortController()
    setError(''); setData(null)
    loadStation(complexId, controller.signal).then(setData).catch(e => { if (!controller.signal.aborted) setError(e.message) })
    return () => controller.abort()
  }, [complexId])
  const current = stations.find(s => s.id === complexId)
  const active = data?.station.id === complexId ? data : null
  return <main className={styles.page}>
    <header className={styles.header}>
      <Link className={styles.brand} to="/">← Subway Challenge</Link>
      <span className={styles.headerRight}><Link to="/solver">Solver ↗</Link> <span className={styles.separator}>/</span> Station explorer <span className={styles.separator}>/</span> {stations.length || '…'} complexes</span>
    </header>
    <div className={styles.titleRow}>
      <div><StationPicker stations={stations} current={current} onSelect={id => navigate('/visualizer/' + id)} /><div className={styles.identity}><RouteBadges routes={current?.routes ?? []} />{current && <span>Complex {current.id}</span>}</div></div>
      <div className={styles.caption}>Provisional reconstruction<br/>Spatial relationships are schematic</div>
    </div>
    <div className={styles.workspace}>
      {active ? <StationView key={active.station.id + searchParams.toString()} data={active}/> : <div className={styles.message} role="status">{error || 'Loading station…'}</div>}
    </div>
    <footer className={styles.footer}><span>Subway Challenge · Station graph research</span><span>Independent project. Not for navigation.</span></footer>
  </main>
}
