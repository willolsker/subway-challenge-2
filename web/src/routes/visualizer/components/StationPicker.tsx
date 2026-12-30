import { useMemo, useRef, useState } from 'react'
import type { StationSummary } from '../lib/schema'
import RouteBadges from './RouteBadges'
import styles from './StationPicker.module.css'

// Native modal dialog provides keyboard focus containment, Escape and focus restoration.
export default function StationPicker({ stations, current, onSelect }: {
  stations: StationSummary[]; current?: StationSummary; onSelect: (id: string) => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const input = useRef<HTMLInputElement>(null)
  const [query, setQuery] = useState('')
  const results = useMemo(() => {
    const search = query.trim().toLowerCase()
    return stations.filter(s => !search || s.name.toLowerCase().includes(search) || s.id === search || s.routes.some(r => r.toLowerCase() === search))
  }, [stations, query])
  const close = () => dialog.current?.close()
  const select = (id: string) => { onSelect(id); close(); setQuery('') }
  return <>
    <button className={styles.trigger} aria-haspopup="dialog" onClick={() => { dialog.current?.showModal(); input.current?.focus() }}>
      <span>{current?.name ?? 'Find a station'}</span><span className={styles.searchIcon} aria-hidden="true">⌕</span>
    </button>
    <dialog ref={dialog} className={styles.popup} aria-labelledby="station-search-title" onClose={() => setQuery('')} onClick={e => {
      if (e.target !== e.currentTarget) return
      const rect = e.currentTarget.getBoundingClientRect()
      if (e.clientX < rect.left || e.clientX > rect.right || e.clientY < rect.top || e.clientY > rect.bottom) close()
    }}>
      <div className={styles.top}><h2 id="station-search-title" className={styles.title}>Find a station</h2><button onClick={close} className={styles.close} aria-label="Close station search">×</button></div>
      <input ref={input} className={styles.input} aria-label="Search by station name, line, or complex ID" placeholder="Name, line or complex ID" value={query} onChange={e => setQuery(e.target.value)}
        onKeyDown={e => { if (e.key === 'Enter' && results.length) { e.preventDefault(); select(results[0].id) } }} />
      <div className={styles.results} role="region" aria-label="Station search results">
        {results.map(s => <button type="button" key={s.id} className={styles.result} onClick={() => select(s.id)} aria-current={current?.id === s.id ? 'true' : undefined}><span>{s.name}</span><RouteBadges routes={s.routes} /></button>)}
        {!results.length && <p className={styles.empty}>No matching stations.</p>}
      </div>
      <div className={styles.count}>{results.length} of {stations.length} complexes</div>
    </dialog>
  </>
}
