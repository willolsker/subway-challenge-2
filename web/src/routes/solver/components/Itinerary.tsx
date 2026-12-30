import { Link } from 'react-router-dom'
import { routeColor, routeInk } from '../../visualizer/lib/colors'
import { clock, duration, type Itinerary as Journey, type Leg, type Network } from '../lib/schema'
import styles from '../Solver.module.css'

const sourceLabel = (value: string) => ({
  inferred_paid: 'Inferred paid path', inferred_reentry: 'Inferred exit / reentry',
  reviewed_topology_scenario_time: 'Reviewed topology · estimated time',
  provisional_street: 'Provisional street connection', provisional_unknown_fare: 'Provisional connection · fare unknown',
  street_walk: 'Street walk shortcut',
} as Record<string, string>)[value] ?? value.replaceAll('_', ' ')

function TransferDetail({ leg, network }: { leg: Leg; network: Network }) {
  const t = leg.transfer!
  const m = t.movement
  const complex = m.complexId ?? network.directions[t.from]?.complexId
  return <div className={styles.transfer}>
    <strong>{sourceLabel(m.source)}</strong>
    <dl><dt>Estimated walk</dt><dd>{duration(t.timeS)}</dd><dt>Modeled range</dt><dd>{duration(Math.max(m.floor, m.low))}–{duration(Math.max(m.floor, m.high))}</dd><dt>Connection margin</dt><dd className={t.marginS < 45 ? styles.tight : ''}>{duration(t.marginS)}</dd><dt>Fare events</dt><dd>{m.gates.join(' → ') || (m.source === 'provisional_unknown_fare' ? 'Unknown' : 'None modeled')}</dd></dl>
    {m.fromPlatform && <p className={styles.micro}>{m.fromPlatform} → {m.toPlatform} · {m.path.length} segments</p>}
    {m.path.length > 0 && <details><summary>Path segments</summary><ol>{m.path.map((edge, i) => <li key={edge + i}>{edge}</li>)}</ol></details>}
    {m.evidence.length > 0 && <details><summary>Evidence ({m.evidence.length})</summary><ul>{m.evidence.map(ref => <li key={ref}>{ref}</li>)}</ul></details>}
    {complex && /^\d+$/.test(complex) && <Link to={'/visualizer/' + complex + (m.predictionHash ? '?' + new URLSearchParams({ prediction: m.predictionHash, from: m.fromPlatform ?? '', to: m.toPlatform ?? '', path: m.path.join(',') }) : '')} className={styles.stationLink}>Inspect station ↗</Link>}
  </div>
}

export default function Itinerary({ journey, network, selected, onSelect, time }: {
  journey: Journey; network: Network; selected: number | null; onSelect: (index: number | null) => void; time: number
}) {
  return <div className={styles.legs}>
    {journey.legs.map((leg, index) => {
      const from = network.directions[leg.from]?.name ?? leg.from
      const to = network.directions[leg.to]?.name ?? leg.to
      return <div key={index} className={`${styles.leg} ${time < leg.depart ? styles.future : ''} ${selected === index ? styles.selectedLeg : ''}`}>
        {leg.transfer && <button className={`${styles.transferButton} ${leg.transfer.movement.source === 'street_walk' ? styles.streetWalkButton : ''}`} onClick={() => onSelect(selected === index ? null : index)}>
          <span>{leg.transfer.movement.source === 'street_walk' ? '⤢ ' : '↳ '}{duration(leg.transfer.timeS)} {leg.transfer.movement.source === 'street_walk' ? 'street walk' : 'transfer'}</span><span className={leg.transfer.marginS < 45 ? styles.tight : ''}>{duration(leg.transfer.marginS)} margin</span>
        </button>}
        {leg.transfer && selected === index && <TransferDetail leg={leg} network={network}/>}
        <button className={styles.legButton} onClick={() => onSelect(selected === index ? null : index)}>
          <span className={styles.routeBadge} style={{ background: routeColor(leg.route), color: routeInk(leg.route) }}>{leg.route}</span>
          <span><strong>{from}</strong><span className={styles.legDestination}>→ {to}</span><small>{leg.new.length} new · {leg.calls.length} calls</small></span>
          <span className={styles.legTimes}>{clock(leg.depart - (journey.dateOffset ?? 0))}<br/>{clock(leg.arrive - (journey.dateOffset ?? 0))}</span>
        </button>
      </div>
    })}
    {journey.missing.length > 0 && <details className={styles.missing}><summary>{journey.missing.length} stations remaining</summary><ul>{journey.missing.map(id => <li key={id}>{network.stations.find(s => s.target === id)?.name ?? id}</li>)}</ul></details>}
  </div>
}
