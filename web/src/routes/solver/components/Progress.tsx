import type { Summary } from '../lib/schema'
import { duration } from '../lib/schema'
import styles from '../Solver.module.css'

export default function Progress({ history, selected, selection, onSelect, required }: {
  history: Summary[]; selected?: number; selection: number | null; onSelect: (value: number | null) => void; required: number
}) {
  const last = history.at(-1)
  const current = history.find(h => h.sequence === selected)
  const maxTime = Math.max(1, last?.runtimeS ?? 1)
  const points = history.map(h => `${8 + h.runtimeS / maxTime * 584},${84 - h.partialVisited / Math.max(1, required) * 70}`).join(' ')
  return <section className={styles.progress}>
    <div className={styles.sectionHeading}><h2>Search history</h2><button type="button" className={selection == null ? styles.live : styles.secondary} onClick={() => onSelect(null)}> {selection == null ? '● Following latest' : 'Follow latest'}</button></div>
    <div className={styles.historyChart}>
      <svg viewBox="0 0 600 92" role="img" aria-label="Best partial beam coverage over search runtime" preserveAspectRatio="none">
        {[14, 49, 84].map(y => <line key={y} x1="8" x2="592" y1={y} y2={y} stroke="#dcddd6" strokeDasharray="3 4"/>)}
        <polyline points={points} fill="none" stroke="#2b6757" strokeWidth="2.4" vectorEffect="non-scaling-stroke"/>
        {current && <line x1={8 + current.runtimeS / maxTime * 584} x2={8 + current.runtimeS / maxTime * 584} y1="5" y2="87" stroke="#2b6757" strokeDasharray="4 3"/>}
      </svg>
      <div className={styles.chartLabels}><span>Partial coverage</span><span>{duration(last?.runtimeS ?? 0)} compute time</span></div>
    </div>
    <label className={styles.scrubberLabel}><span>Checkpoint {selected ?? '—'} / {last?.sequence ?? '—'}</span><span>{current ? duration(current.runtimeS) : '—'}</span></label>
    <input aria-label="Search checkpoint" type="range" min={1} max={last?.sequence ?? 1} value={selected ?? 1} disabled={!last} onChange={e => onSelect(Number(e.target.value))}/>
    {current?.completeElapsedS != null && <div className={styles.chartLabels}><span>Best complete itinerary</span><strong>{duration(current.completeElapsedS)}</strong></div>}
    <div className={styles.progressStats}><span>Depth <b>{current?.depth ?? '—'}</b></span><span>Expanded <b>{current?.expanded.toLocaleString() ?? '—'}</b></span><span>Generated <b>{current?.generated.toLocaleString() ?? '—'}</b></span><span>Beam <b>{current?.beamSize ?? '—'}</b></span></div>
  </section>
}
