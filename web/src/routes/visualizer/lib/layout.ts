import type { BoardingFace, Parent, Point, StationData, StationNode, Vec3 } from './schema.ts'

export interface SceneNode {
  source: StationNode
  position: Vec3
  heading: number
  length: number
  width: number
  level: number
  xyMethod: 'recorded' | 'provided' | 'derived' | 'schematic'
  levelMethod: 'provided' | 'schematic'
  faces: BoardingFace[]
  routes: string[]
  label: string
}
export interface SceneLink { index: number; a: Vec3; b: Vec3 }
export interface StationSceneData {
  nodes: SceneNode[]
  links: SceneLink[]
  center: Vec3
  span: number
  levels: number[]
}
const SCALE = .085
const LEVEL_HEIGHT = 2.7
const clamp = (v: number, min: number, max: number) => Math.max(min, Math.min(max, v))
const dist = (a: Point, b: Point) => Math.hypot(a[0] - b[0], a[1] - b[1])
const average = (points: Point[]): Point => [
  points.reduce((s, p) => s + p[0], 0) / points.length,
  points.reduce((s, p) => s + p[1], 0) / points.length,
]
export const readable = (id: string) => id.replace(/([a-z])([A-Z])/g, '$1 $2').replace(/[-_]+/g, ' ')
const defaultLevel = (parent?: Parent) => /elevated|viaduct/i.test(parent?.structure ?? '') ? 2 : /at grade|surface/i.test(parent?.structure ?? '') ? 0 : -2

function headingFor(parent: Parent | undefined, tracks: Set<string>) {
  if (!parent) return 0
  const choices = parent.tracks.flatMap(track => track.segmentsM.flatMap(line => line.slice(1).map((end, i) => {
    const start = line[i]
    const delta: Point = [end[0] - start[0], end[1] - start[1]]
    const length = Math.hypot(...delta)
    const t = length > 0 ? clamp(((parent.positionM[0] - start[0]) * delta[0] + (parent.positionM[1] - start[1]) * delta[1]) / length ** 2, 0, 1) : 0
    const closest: Point = [start[0] + t * delta[0], start[1] + t * delta[1]]
    return { heading: Math.atan2(delta[1], delta[0]), score: dist(closest, parent.positionM) + (tracks.size && !tracks.has(track.id) ? 1000 : 0), length }
  }))).filter(segment => segment.length > 5)
  const angle = choices.sort((a, b) => a.score - b.score)[0]?.heading ?? 0
  return ((angle + Math.PI / 2) % Math.PI + Math.PI) % Math.PI - Math.PI / 2
}

function nearestAttachment(node: SceneNode, other: SceneNode): Vec3 {
  if (node.source.kind !== 'platform' && node.source.kind !== 'passage') return [...node.position]
  const dx = other.position[0] - node.position[0], dz = other.position[2] - node.position[2]
  const along = clamp(dx * Math.cos(node.heading) - dz * Math.sin(node.heading), -node.length * .42, node.length * .42)
  return [node.position[0] + along * Math.cos(node.heading), node.position[1], node.position[2] - along * Math.sin(node.heading)]
}

/** Illustrative geometry. The topology is preserved, physical dimensions and unrecorded levels are provisional. */
export function compileScene(data: StationData): StationSceneData {
  const { prediction: p, evidence: e } = data
  const parentByDirection = new Map(e.parents.flatMap(parent => Object.keys(parent.directions).map(d => [d, parent] as const)))
  const portalById = new Map(e.portals.map(portal => [portal.id, portal]))
  const neighbors = new Map(p.nodes.map(node => [node.id, new Set<string>()]))
  p.links.forEach(link => { neighbors.get(link.from)?.add(link.to); neighbors.get(link.to)?.add(link.from) })
  const positions = new Map<string, Point>()
  const levels = new Map<string, number>()
  const methods = new Map<string, SceneNode['xyMethod']>()
  const nodeParents = new Map<string, Parent | undefined>()
  const headings = new Map<string, number>()
  const facesByNode = new Map(p.nodes.map(n => [n.id, p.faces.filter(f => f.platform === n.id)]))
  const platformsByParent = new Map<string, string[]>()
  for (const node of p.nodes) {
    const faces = facesByNode.get(node.id)!
    const parent = parentByDirection.get(faces[0]?.direction)
      ?? e.parents.find(parent => portalById.get(node.id)?.parent === parent.id)
    nodeParents.set(node.id, parent)
    if (node.kind === 'platform' && parent) {
      const group = platformsByParent.get(parent.id) ?? []
      group.push(node.id)
      platformsByParent.set(parent.id, group)
    }
    headings.set(node.id, headingFor(parent, new Set(faces.flatMap(f => f.track ? [f.track] : []))))
    if (node.xy) { positions.set(node.id, node.xy); methods.set(node.id, 'provided') }
    else if (portalById.has(node.id)) { positions.set(node.id, portalById.get(node.id)!.positionM); methods.set(node.id, 'recorded') }
    else if (node.kind === 'platform' && parent) { positions.set(node.id, parent.positionM); methods.set(node.id, 'derived') }
    if (node.level !== undefined) levels.set(node.id, node.level)
    else if (node.kind === 'portal' || node.kind === 'public') levels.set(node.id, 0)
    else if (node.kind === 'platform') levels.set(node.id, defaultLevel(parent))
  }
  // Spread side platforms associated with the same parent, without moving recorded positions.
  for (const [parentId, group] of platformsByParent) {
    const kind = p.layouts.find(l => l.parent === parentId)?.kind
    if (group.length <= 1) continue
    group.forEach((id, i) => {
      const node = p.nodes.find(n => n.id === id)!
      if (kind === 'stacked') {
        if (node.level === undefined) levels.set(id, levels.get(id)! - i)
        return
      }
      if (methods.get(id) !== 'derived') return
      const position = positions.get(id)!
      const angle = headings.get(id)!
      const offset = (i - (group.length - 1) / 2) * 24
      positions.set(id, [position[0] - Math.sin(angle) * offset, position[1] + Math.cos(angle) * offset])
    })
  }
  // All graph connections are used as placement hints, never as added routing links.
  for (let pass = 0; pass < p.nodes.length; pass++) {
    let changed = false
    const next: [string, Point][] = []
    for (const node of p.nodes) {
      if (positions.has(node.id)) continue
      const anchors = [...(neighbors.get(node.id) ?? [])].flatMap(id => positions.has(id) ? [positions.get(id)!] : [])
      if (anchors.length) next.push([node.id, average(anchors)])
    }
    for (const [id, xy] of next) { positions.set(id, xy); methods.set(id, 'schematic'); changed = true }
    if (!changed) break
  }
  // Relax schematic landings toward their entrance clusters and platform attachment points.
  // Fixed XY anchors never move.
  const nodeById = new Map(p.nodes.map(n => [n.id, n]))
  for (let pass = 0; pass < 12; pass++) {
    const next: [string, Point][] = []
    for (const node of p.nodes) {
      if (methods.get(node.id) !== 'schematic') continue
      const current = positions.get(node.id)!
      const anchors: Point[] = []
      for (const id of neighbors.get(node.id) ?? []) {
        const xy = positions.get(id)
        if (!xy) continue
        if (nodeById.get(id)?.kind === 'platform') {
          const heading = headings.get(id) ?? 0
          const x = Math.cos(heading), y = Math.sin(heading)
          const along = clamp((current[0] - xy[0]) * x + (current[1] - xy[1]) * y, -70, 70)
          anchors.push([xy[0] + x * along, xy[1] + y * along])
        } else anchors.push(xy)
      }
      if (anchors.length) {
        const mean = average(anchors)
        next.push([node.id, [(current[0] + mean[0]) / 2, (current[1] + mean[1]) / 2]])
      }
    }
    for (const [id, xy] of next) positions.set(id, xy)
  }
  // Interpolate unspecified mezzanine/landing levels from known neighbours.
  for (let pass = 0; pass < p.nodes.length; pass++) {
    const next: [string, number][] = []
    for (const node of p.nodes) {
      if (levels.has(node.id)) continue
      const adjacent = [...(neighbors.get(node.id) ?? [])].flatMap(id => levels.has(id) ? [levels.get(id)!] : [])
      if (adjacent.length) {
        let level = Math.round(adjacent.reduce((s, v) => s + v, 0) / adjacent.length)
        if (adjacent.every(v => v === level) && node.kind === 'mezzanine' && level !== 0) level += level < 0 ? 1 : -1
        next.push([node.id, level])
      }
    }
    for (const [id, level] of next) levels.set(id, level)
    if (!next.length) break
  }
  const parentsCenter = e.parents.length ? average(e.parents.map(x => x.positionM)) : [0, 0] as Point
  const nodes: SceneNode[] = p.nodes.map((source, index) => {
    const xy = positions.get(source.id) ?? [parentsCenter[0] + (index % 5) * 25, parentsCenter[1] + Math.floor(index / 5) * 25]
    const level = levels.get(source.id) ?? 0
    const faces = facesByNode.get(source.id)!
    const parent = nodeParents.get(source.id)
    const routes = [...new Set(faces.flatMap(face => face.route ? [face.route] : parentByDirection.get(face.direction)?.directions[face.direction]?.services.map(s => s[0]) ?? []))]
    const heading = headings.get(source.id)!
    const outline = parent?.envelope ? e.envelopes[parent.envelope]?.flat() : undefined
    const projected = outline?.map(v => v[0] * Math.cos(heading) + v[1] * Math.sin(heading))
    const length = source.kind === 'platform' ? clamp((projected?.length ? Math.max(...projected) - Math.min(...projected) : 135) * SCALE, 6, 21)
      : source.kind === 'mezzanine' ? 2.7 : source.kind === 'passage' ? 2.2 : source.kind === 'portal' ? .8 : 1.5
    const width = source.kind === 'platform' ? (new Set(faces.map(f => f.direction)).size > 1 ? 1.65 : 1.2) : source.kind === 'portal' ? .75 : source.kind === 'mezzanine' ? 1.8 : 1
    const directions = [...new Set(faces.map(face => {
      const owner = parentByDirection.get(face.direction)
      return owner?.directionLabels[face.direction.slice(owner.id.length)] ?? face.direction
    }))]
    const label = source.kind === 'platform' ? (directions.join(' / ') || readable(source.id))
      : source.kind === 'portal' ? (portalById.get(source.id)?.kind ?? 'Entrance') : readable(source.id)
    return { source, position: [xy[0] * SCALE, level * LEVEL_HEIGHT, -xy[1] * SCALE],
      heading, length, width, level, xyMethod: methods.get(source.id) ?? 'schematic',
      levelMethod: source.level !== undefined ? 'provided' : 'schematic', faces, routes, label }
  })
  // Avoid exact overlap of inferred small landings while retaining recorded coordinates.
  for (let i = 0; i < nodes.length; i++) {
    const node = nodes[i]
    if (node.xyMethod !== 'schematic' || node.source.kind === 'platform') continue
    const original = [...node.position] as Vec3
    for (let attempt = 0; attempt < 48; attempt++) {
      const collision = nodes.slice(0, i).some(other => other.level === node.level &&
        Math.hypot(other.position[0] - node.position[0], other.position[2] - node.position[2]) < 1.05)
      if (!collision) break
      const angle = attempt * 2.39996
      const radius = .75 + .45 * Math.sqrt(attempt)
      node.position = [original[0] + Math.cos(angle) * radius, original[1], original[2] + Math.sin(angle) * radius]
    }
  }
  const byId = new Map(nodes.map(node => [node.source.id, node]))
  const parallel = new Map<string, number[]>()
  const pair = (a: string, b: string) => JSON.stringify([a, b].sort())
  p.links.forEach((link, index) => {
    const key = pair(link.from, link.to)
    parallel.set(key, [...(parallel.get(key) ?? []), index])
  })
  const links = p.links.flatMap((link, index) => {
    const a = byId.get(link.from), b = byId.get(link.to)
    if (!a || !b) return []
    const start = nearestAttachment(a, b), end = nearestAttachment(b, a)
    const group = parallel.get(pair(link.from, link.to))!
    if (group.length > 1) {
      const direction = link.from < link.to ? 1 : -1
      const dx = (end[0] - start[0]) * direction, dz = (end[2] - start[2]) * direction
      const magnitude = Math.hypot(dx, dz)
      const offset = (group.indexOf(index) - (group.length - 1) / 2) * Math.min(.32, 1.2 / group.length)
      const nx = magnitude > .01 ? -dz / magnitude : 1, nz = magnitude > .01 ? dx / magnitude : 0
      for (const point of [start, end]) { point[0] += nx * offset; point[2] += nz * offset }
    }
    return [{ index, a: start, b: end }]
  })
  const lower = [0, 1, 2].map(axis => Math.min(...nodes.map(n => n.position[axis] - (axis === 1 ? .5 : n.length / 2))))
  const upper = [0, 1, 2].map(axis => Math.max(...nodes.map(n => n.position[axis] + (axis === 1 ? .5 : n.length / 2))))
  const center = (nodes.length ? lower.map((v, i) => (v + upper[i]) / 2) : [0, 0, 0]) as Vec3
  const span = nodes.length ? Math.max(12, ...upper.map((v, i) => v - lower[i])) : 12
  return { nodes, links, center, span, levels: [...new Set(nodes.map(node => node.level))].sort((a, b) => b - a) }
}
