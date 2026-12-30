import { useMemo, useState } from 'react'
import { routeColor } from '../../visualizer/lib/colors'
import type { Itinerary, Network } from '../lib/schema'
import styles from '../Solver.module.css'

type Point = [number, number]
export default function NetworkMap({ network, itinerary, time, legIndex }: {
  network: Network; itinerary: Itinerary | null; time: number | null; legIndex: number | null
}) {
  const geometry = useMemo(() => {
    const located = network.stations.filter(s => s.lonLat)
    const raw = located.map(s => [s.lonLat![0] * Math.cos(40.7 * Math.PI / 180), -s.lonLat![1]])
    const xs = raw.map(p => p[0]), ys = raw.map(p => p[1])
    const minX = Math.min(...xs), minY = Math.min(...ys)
    const spanX = Math.max(...xs) - minX, spanY = Math.max(...ys) - minY
    const scale = Math.min(660 / Math.max(spanX, .001), 570 / Math.max(spanY, .001))
    const offsetX = (720 - spanX * scale) / 2, offsetY = (630 - spanY * scale) / 2
    const points = new Map<string, Point>(located.map((s, i) => [s.id, [offsetX + (raw[i][0] - minX) * scale, offsetY + (raw[i][1] - minY) * scale]]))
    return { located, points }
  }, [network])
  const [hover, setHover] = useState<string | null>(null)
  const selectedStation = geometry.located.find(s => s.id === hover)
  const visited = new Set(itinerary?.visits.filter(v => time == null || v.time <= time).map(v => v.target) ?? [])
  const point = (direction: string) => geometry.points.get(network.directions[direction]?.parent)
  const line = (points: Point[]) => points.map(p => p.join(',')).join(' ')
  let current: Point | undefined
  const legs = itinerary?.legs ?? []
  const rides = legs.map((leg, index) => {
    const all = leg.calls.map(point).filter((p): p is Point => !!p)
    if (time == null || time >= leg.arrive) {
      if (all.length) current = all.at(-1)
      return { all, played: all, leg, index }
    }
    if (time < leg.depart) return { all, played: [], leg, index }
    const played: Point[] = []
    const times = leg.callTimes ?? []
    for (let i = 0; i < leg.calls.length; i++) {
      const p = point(leg.calls[i])
      if (!p) continue
      const arr = times[i]?.[0] ?? leg.depart + (leg.arrive - leg.depart) * i / (leg.calls.length - 1)
      if (time >= arr) { played.push(p); current = p; continue }
      const prev = point(leg.calls[i - 1]), dep = times[i - 1]?.[1] ?? leg.depart
      if (prev && time > dep && arr > dep) {
        const t = Math.min(1, (time - dep) / (arr - dep))
        current = [prev[0] + (p[0] - prev[0]) * t, prev[1] + (p[1] - prev[1]) * t]
        played.push(current)
      }
      break
    }
    return { all, played, leg, index }
  })
  const streetWalks = legs.flatMap((leg, index) => {
    if (!leg.transfer || leg.transfer.movement.source !== 'street_walk') return []
    const a = point(leg.transfer.from), b = point(leg.transfer.to)
    if (!a || !b) return []
    const reached = time == null || time >= leg.depart
    return [{ a, b, index, reached }]
  })
  return <div className={styles.map}>
    <div className={styles.mapLabel}><span>Scheduled network</span><small>{network.required} station targets{network.streetLinks ? ` · ${network.streetLinks} street links` : ''}</small></div>
    <svg viewBox="0 0 720 630" role="img" aria-label="Geographic schematic showing visited subway stations and itinerary">
      <g stroke="#c6cbc4" strokeWidth="1.5" fill="none">
        {network.edges.map(([a, b]) => {
          const p = geometry.points.get(a), q = geometry.points.get(b)
          return p && q ? <line key={a + ':' + b} x1={p[0]} y1={p[1]} x2={q[0]} y2={q[1]}/> : null
        })}
      </g>
      {streetWalks.map(({ a, b, index, reached }) => <line key={'walk-' + index} x1={a[0]} y1={a[1]} x2={b[0]} y2={b[1]} stroke="#b06834" strokeWidth={index === legIndex ? 4 : 2.5} strokeDasharray="5 4" opacity={index === legIndex ? 1 : reached ? 0.9 : 0.28} strokeLinecap="round"/>)}
      {rides.map(({ all, leg, index }) => <polyline key={index} points={line(all)} fill="none" stroke={routeColor(leg.route)} strokeWidth={index === legIndex ? 5 : 3} opacity={index === legIndex ? .65 : .15} strokeLinecap="round" strokeLinejoin="round"/>)}
      {rides.map(({ played, leg, index }) => <polyline key={index} points={line(played)} fill="none" stroke={routeColor(leg.route)} strokeWidth={index === legIndex ? 5 : 3} strokeLinecap="round" strokeLinejoin="round"/>)}
      {geometry.located.map(station => {
        const p = geometry.points.get(station.id)!
        const hit = station.target != null && visited.has(station.target)
        return <circle key={station.id} cx={p[0]} cy={p[1]} r={hover === station.id ? 5 : hit ? 2.7 : 2}
          stroke={hit ? '#2b6757' : '#a4ada4'} strokeWidth={hit ? 1.5 : .8} fill={hit ? '#f9fcf7' : '#e7e8e1'}
          onMouseEnter={() => setHover(station.id)} onMouseLeave={() => setHover(null)}><title>{station.name}{hit ? ' — visited' : ' — not visited'}</title></circle>
      })}
      {current && <g><circle cx={current[0]} cy={current[1]} r="10" fill="#2b6757" opacity=".18"/><circle cx={current[0]} cy={current[1]} r="5" fill="#2b6757" stroke="white" strokeWidth="2"/></g>}
    </svg>
    <div className={styles.mapFooter}><span><i className={styles.dot}/>Visited</span><span><i className={styles.grayDot}/>Unvisited</span>{streetWalks.length > 0 && <span><i className={styles.walkDash}/>Street walk</span>}<span>{selectedStation?.name ?? 'Straight-line geographic schematic'}</span></div>
  </div>
}
