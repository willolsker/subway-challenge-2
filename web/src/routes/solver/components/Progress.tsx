import type { LiveMetrics, Summary } from '../lib/schema'
import { clock, duration } from '../lib/schema'
import styles from '../Solver.module.css'

const strategies: Record<string, string> = {
  initial: 'Initial search', exploit: 'Refining prior routes', diversify: 'Exploring starts and times',
  deepen: 'Widening search', retime: 'Refining departure time',
  initial_lns: 'Seeding branch tours', smart_greedy: 'Branch-aware greedy', greedy: 'Greedy baseline',
  macro_tour: 'Macro-branch tour', deadhead_bridge: 'Bridging deadheads',
  tail_repair: 'Repairing tail legs', relocate: 'Relocating branch block',
  two_opt: 'Reversing segment order', ruin_recreate: 'Ruin & recreate',
}

export default function Progress({ history, selected, selection, onSelect, required, liveMetrics, isLns }: {
  history: Summary[]; selected?: number; selection: number | null; onSelect: (value: number | null) => void; required: number; liveMetrics?: LiveMetrics; isLns?: boolean
}) {
  const last = history.at(-1)
  const current = history.find(h => h.sequence === selected)
  const metrics = selection == null ? liveMetrics ?? current : current
  const maxTime = Math.max(1, last?.runtimeS ?? 1)
  const x = (h: Summary) => 8 + h.runtimeS / maxTime * 584
  const points = history.map(h => `${x(h)},${84 - h.partialVisited / Math.max(1, required) * 70}`).join(' ')
  const complete = history.filter(h => h.completeElapsedS != null)
  const first = complete[0]?.completeElapsedS ?? 0
  const best = complete.at(-1)?.completeElapsedS ?? first
  const spread = Math.max(1, first - best)
  const incumbentLine = complete.map(h => `${x(h)},${first === best ? 49 : 14 + (first - h.completeElapsedS!) / spread * 70}`).join(' ')
  return <section className={styles.progress}>
    <div className={styles.sectionHeading}><h2>Search history</h2><button type="button" className={selection == null ? styles.live : styles.secondary} onClick={() => onSelect(null)}> {selection == null ? '● Following latest' : 'Follow latest'}</button></div>
    <div className={styles.historyChart}>
      <svg viewBox="0 0 600 92" role="img" aria-label="Best partial beam coverage over search runtime" preserveAspectRatio="none">
        {[14, 49, 84].map(y => <line key={y} x1="8" x2="592" y1={y} y2={y} stroke="#dcddd6" strokeDasharray="3 4"/>)}
        <polyline points={points} fill="none" stroke="#2b6757" strokeWidth="2.4" vectorEffect="non-scaling-stroke"/>
        {current && <line x1={x(current)} x2={x(current)} y1="5" y2="87" stroke="#2b6757" strokeDasharray="4 3"/>}
      </svg>
      <div className={styles.chartLabels}><span>Best partial coverage</span><span>{duration(metrics?.runtimeS ?? 0)} compute time</span></div>
    </div>
    {complete.length > 0 && <div className={styles.historyChart}>
      <svg viewBox="0 0 600 92" role="img" aria-label="Best complete itinerary duration over search runtime, lower is better" preserveAspectRatio="none">
        {[14, 49, 84].map(y => <line key={y} x1="8" x2="592" y1={y} y2={y} stroke="#dcddd6" strokeDasharray="3 4"/>)}
        <polyline points={incumbentLine} fill="none" stroke="#86533e" strokeWidth="2.4" vectorEffect="non-scaling-stroke"/>
        {current && <line x1={x(current)} x2={x(current)} y1="5" y2="87" stroke="#86533e" strokeDasharray="4 3"/>}
      </svg>
      <div className={styles.chartLabels}><span>Best complete · {duration(first)} → {duration(best)}</span><span>↓ Lower is better</span></div>
    </div>}
    <label className={styles.scrubberLabel}><span>Checkpoint {selected ?? '—'} / {last?.sequence ?? '—'}</span><span>{current ? duration(current.runtimeS) : '—'}</span></label>
    <input aria-label="Search checkpoint" type="range" min={1} max={last?.sequence ?? 1} value={selected ?? 1} disabled={!last} onChange={e => onSelect(Number(e.target.value))}/>
    {metrics?.round != null && <div className={styles.chartLabels}><strong>{isLns ? 'Iter' : 'Round'} {metrics.round}{metrics.roundDate ? " · " + metrics.roundDate : ""} · {metrics.strategy ? (strategies[metrics.strategy] ?? metrics.strategy) : ''}</strong><span>{metrics.roundReady != null ? clock(metrics.roundLocalReady ?? metrics.roundReady) : ''}{isLns ? ` · ${metrics.roundWidth ?? '—'} segments` : ` · width ${metrics.roundWidth}`}</span></div>}
    {metrics?.roundStarts?.length ? <div className={styles.chartLabels}><span>Starting platforms</span><span>{metrics.roundStarts.join(", ")}</span></div> : null}
    {metrics?.scenarioStats && <div className={styles.scenarios}>
      <h3>Calendar scenarios</h3>
      <table><thead><tr><th>Launch date / service</th><th>Rounds</th><th>Coverage</th><th>Best</th></tr></thead>
        <tbody>{Object.entries(metrics.scenarioStats).map(([id, row]) => <tr key={id} data-current={id === metrics.roundScenario}>
          <td><strong>{row.date}</strong><small>{row.services.slice(1).map(ids => ids.join('+')).join(' → ')}</small></td>
          <td>{row.rounds}</td><td>{row.visited}/{required}</td><td>{row.bestElapsedS == null ? '—' : duration(row.bestElapsedS)}</td>
        </tr>)}</tbody>
      </table>
    </div>}
    <div className={styles.progressStats}><span>{isLns ? 'Legs' : 'Depth'} <b>{metrics?.depth ?? '—'}</b></span><span>{isLns ? 'Iterations' : 'Expanded'} <b>{metrics?.expanded.toLocaleString() ?? '—'}</b></span><span>{isLns ? 'Accepted' : 'Generated'} <b>{metrics?.generated.toLocaleString() ?? '—'}</b></span><span>{isLns ? 'Segments' : 'Beam'} <b>{metrics?.beamSize ?? '—'}</b></span></div>
  </section>
}
