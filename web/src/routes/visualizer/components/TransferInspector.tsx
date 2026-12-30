import type { StationData } from '../lib/schema'
import type { SceneNode } from '../lib/layout'
import type { RouteResult } from '../lib/routing'
import { explicitlySeparated } from '../lib/routing'
import styles from './TransferInspector.module.css'

export default function TransferInspector({ data, platforms, origin, destination, onOrigin, onDestination, path, onStep, onClear, solverPath = false }: {
  data: StationData; platforms: SceneNode[]; origin: string; destination: string
  onOrigin: (id: string) => void; onDestination: (id: string) => void; path: RouteResult | null
  onStep: (index: number) => void; onClear: () => void; solverPath?: boolean
}) {
  const options = platforms.map(node => <option key={node.source.id} value={node.source.id}>
    {node.routes.join(' ')} · {node.label} ({node.source.id})
  </option>)
  return <section className={styles.panel} aria-label="Transfer planner">
    <div className={styles.heading}><h2>Transfer</h2>{(origin || destination) && <button onClick={onClear}>Clear</button>}</div>
    <div className={styles.fields}>
      <label><span>From</span><select value={origin} onChange={e => onOrigin(e.target.value)}><option value="">Select platform</option>{options}</select></label>
      <label><span>To</span><select value={destination} onChange={e => onDestination(e.target.value)}><option value="">Select platform</option>{options}</select></label>
    </div>
    {(!origin || !destination) ? <p className={styles.muted}>Choose two platforms or click them in the model.</p> :
      path ? <div aria-live="polite">
        <p className={styles.result}>{path.steps.length ? `${solverPath ? 'Solver path' : 'Paid connection'} · ${path.steps.length} segments` : 'Same platform'}</p>
        {path.steps.length > 0 && <ol className={styles.steps}>{path.steps.map(step =>
          <li key={step.index}><button onClick={() => onStep(step.index)}><span>{step.link.mode.replaceAll('_', ' ')}</span><small>{step.link.asset ?? step.to}</small></button></li>
        )}</ol>}
        <p className={styles.muted}>{solverPath ? 'Exact inferred path selected by the saved solver checkpoint. See the itinerary for estimated traversal time and fare events.' : 'Proposed path with the fewest links. Travel time is not estimated.'}</p>
      </div> : <div aria-live="polite"><p className={styles.result}>{explicitlySeparated(data.prediction, origin, destination) ? 'Platforms explicitly separated' : 'No paid path found'}</p>
        <p className={styles.muted}>Missing connections may reflect incomplete reconstruction. Fare exits and unknown links are excluded.</p></div>}
  </section>
}
