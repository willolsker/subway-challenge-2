import type { Prediction, StationLink } from './schema.ts'

export interface Step { index: number; from: string; to: string; link: StationLink }
export interface RouteResult { nodes: string[]; steps: Step[] }

/** Fewest-link paid path. Unknown, public and gate links are excluded. */
export function findPaidPath(prediction: Prediction, origin: string, destination: string): RouteResult | null {
  const ids = new Set(prediction.nodes.filter(node => node.kind === 'platform').map(node => node.id))
  if (!ids.has(origin) || !ids.has(destination)) return null
  const arcs = new Map<string, Step[]>()
  function add(step: Step) {
    const list = arcs.get(step.from) ?? []
    list.push(step)
    arcs.set(step.from, list)
  }
  prediction.links.forEach((link, index) => {
    if (link.fare !== 'paid') return
    add({ index, link, from: link.from, to: link.to })
    if (link.travel === 'both') add({ index, link, from: link.to, to: link.from })
  })
  const queue = [origin]
  const seen = new Set(queue)
  const previous = new Map<string, Step>()
  for (let i = 0; i < queue.length; i++) {
    const from = queue[i]
    if (from === destination) {
      const steps: Step[] = []
      for (let cursor = destination; cursor !== origin;) {
        const step = previous.get(cursor)!
        steps.unshift(step)
        cursor = step.from
      }
      return { nodes: [origin, ...steps.map(step => step.to)], steps }
    }
    for (const step of arcs.get(from) ?? []) {
      if (seen.has(step.to)) continue
      seen.add(step.to)
      previous.set(step.to, step)
      queue.push(step.to)
    }
  }
  return null
}

export function explicitlySeparated(prediction: Prediction, origin: string, destination: string): boolean {
  const directions = (node: string) => [...new Set(prediction.faces.filter(f => f.platform === node).map(f => f.direction))]
  const a = directions(origin), b = directions(destination)
  return a.length > 0 && b.length > 0 && a.every(x => b.every(y =>
    prediction.separate.some(s => (s.a === x && s.b === y) || (s.a === y && s.b === x))))
}

/** Rebuild the exact oriented solver path from proposal transition IDs. */
export function linkedSolverPath(prediction: Prediction, origin: string, destination: string, keys: string[]): RouteResult | null {
  const platforms = new Set(prediction.nodes.filter(n => n.kind === 'platform').map(n => n.id))
  if (!platforms.has(origin) || !platforms.has(destination)) return null
  const steps: Step[] = []
  const nodes = [origin]
  const events: string[] = []
  let current = origin
  for (const key of keys) {
    const match = /^proposal\.([0-9]+)\.([0-9]+)\.([01])$/.exec(key)
    if (!match || match[1] !== prediction.complex) return null
    const index = Number(match[2]), reverse = match[3] === '1', link = prediction.links[index]
    if (!link || (reverse && link.travel !== 'both')) return null
    const from = reverse ? link.to : link.from, to = reverse ? link.from : link.to
    if (from !== current || link.fare === 'unknown') return null
    const fare = reverse ? (link.fare === 'enter' ? 'exit' : link.fare === 'exit' ? 'enter' : link.fare) : link.fare
    if (fare === 'exit' || fare === 'enter') {
      if (fare !== (events.length === 0 ? 'exit' : events.length === 1 ? 'enter' : 'invalid')) return null
      events.push(fare)
    } else if (fare !== (events.length === 1 ? 'public' : 'paid')) return null
    steps.push({ index, from, to, link }); nodes.push(to); current = to
  }
  return current === destination && events.length !== 1 ? { nodes, steps } : null
}
