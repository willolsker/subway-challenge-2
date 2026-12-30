import type { StationData } from '../lib/schema'
import type { StationSceneData } from '../lib/layout'
import type { Inspection } from './StationScene'
import styles from './EvidenceInspector.module.css'

export default function EvidenceInspector({ data, scene, inspection, onInspect }: {
  data: StationData; scene: StationSceneData; inspection: Inspection | null; onInspect: (selection: Inspection) => void
}) {
  const node = inspection?.kind === 'node' ? scene.nodes.find(n => n.source.id === inspection.id) : undefined
  const link = inspection?.kind === 'link' ? data.prediction.links[inspection.index] : undefined
  const claim = node?.source ?? link
  return <section className={styles.panel}>
    <h2>Reconstruction</h2>
    <p className={styles.meta}>{data.station.batch} · {data.evidence.date}</p>
    <label className={styles.label}>Inspect a node or connection
      <select value={inspection?.kind === 'node' ? 'node:' + inspection.id : inspection?.kind === 'link' ? 'link:' + inspection.index : ''}
        onChange={e => { const value = e.target.value; if (value.startsWith('node:')) onInspect({ kind: 'node', id: value.slice(5) }); else if (value.startsWith('link:')) onInspect({ kind: 'link', index: Number(value.slice(5)) }) }}>
        <option value="">Choose an element</option>
        <optgroup label="Nodes">{scene.nodes.map(n => <option key={n.source.id} value={'node:' + n.source.id}>{n.source.kind} · {n.label}</option>)}</optgroup>
        <optgroup label="Links">{data.prediction.links.map((l, i) => <option key={i} value={'link:' + i}>{l.mode} · {l.from} → {l.to}</option>)}</optgroup>
      </select>
    </label>
    {claim && <>
      <div className={styles.claim}><strong>{node?.source.id ?? (link && `${link.from} → ${link.to}`)}</strong><span className={styles.status}>{claim.status}</span></div>
      {node && <p className={styles.meta}>Position: {node.xyMethod} · Level: {node.levelMethod}</p>}
      {link && <p className={styles.meta}>{link.mode} · {link.travel} · {link.fare}{link.asset ? ' · ' + link.asset : ''}</p>}
      {node?.faces.map((face, i) => <details key={i}><summary>{face.direction}{face.route ? ' · ' + face.route : ''} · {face.status}</summary><ul>{face.evidence.map((key, j) => <li key={j}>{key} · {data.evidence.sources[key]}</li>)}</ul></details>)}
      <ul className={styles.sources}>{claim.evidence.map((key, i) => <li key={i}><code>{key}</code><span>{data.evidence.sources[key]}</span></li>)}</ul>
    </>}
    <details><summary>Reconstruction notes ({data.prediction.notes.length})</summary>{data.prediction.notes.map((note, i) => <p key={i}>{note}</p>)}</details>
    <p className={styles.meta}>All claims are proposals for review. Drawn dimensions, spacing and missing levels are illustrative.</p>
  </section>
}
