import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync, readdirSync } from 'node:fs'
import { compileScene } from './layout.ts'
import { explicitlySeparated, findPaidPath, linkedSolverPath } from './routing.ts'
import type { Prediction, StationData, StationLink, StationNode } from './schema.ts'

const station = (id: string) => JSON.parse(readFileSync(new URL(`../../../../public/data/stations/${id}.json`, import.meta.url), 'utf8')) as StationData
const node = (id: string): StationNode => ({ id, kind: 'platform', status: 'inferred', evidence: ['test'] })
const link = (from: string, to: string, fare: StationLink['fare'], travel: StationLink['travel']): StationLink =>
  ({ from, to, fare, travel, mode: 'walk', status: 'inferred', evidence: ['test'] })
const prediction: Prediction = {
  v: 1, complex: '1', bundle: 'test', layouts: [], faces: [], separate: [], notes: [],
  nodes: ['a', 'b', 'c', 'd'].map(node),
  links: [link('a', 'b', 'paid', 'forward'), link('b', 'c', 'paid', 'both'), link('a', 'c', 'unknown', 'both'), link('c', 'd', 'public', 'both')],
}

test('paid traversal preserves directionality and excludes unknown/public connections', () => {
  assert.deepEqual(findPaidPath(prediction, 'a', 'c')?.steps.map(s => s.index), [0, 1])
  assert.equal(findPaidPath(prediction, 'c', 'a'), null)
  assert.equal(findPaidPath(prediction, 'c', 'd'), null)
  assert.deepEqual(findPaidPath(prediction, 'a', 'a'), { nodes: ['a'], steps: [] })
  assert.equal(findPaidPath(prediction, 'x', 'x'), null)
})

test('every exported station compiles finite geometry and preserves its exact node/link IDs', () => {
  const dir = new URL('../../../../public/data/stations/', import.meta.url)
  const files = readdirSync(dir).filter(f => f.endsWith('.json'))
  assert.ok(files.length >= 5)
  for (const file of files) {
    const data = JSON.parse(readFileSync(new URL(file, dir), 'utf8')) as StationData
    const scene = compileScene(data)
    assert.equal(scene.nodes.length, data.prediction.nodes.length, file)
    assert.equal(scene.links.length, data.prediction.links.length, file)
    assert.ok(Number.isFinite(scene.span) && scene.span > 0, file)
    assert.ok(scene.center.every(Number.isFinite), file)
    for (const n of scene.nodes) {
      assert.ok(n.position.every(Number.isFinite) && Number.isFinite(n.heading) && n.length > 0 && n.width > 0, file)
      if (n.source.xy) assert.equal(n.xyMethod, 'provided', file)
      if (n.source.level !== undefined) assert.equal(n.level, n.source.level, file)
    }
    for (const l of scene.links) assert.ok(l.a.every(Number.isFinite) && l.b.every(Number.isFinite), file)
  }
})

test('Bedford has a shared platform, Graham has explicitly separated platforms', () => {
  const bedford = station('120')
  const graham = station('122')
  assert.equal(new Set(bedford.prediction.faces.map(f => f.platform)).size, 1)
  const platforms = graham.prediction.nodes.filter(n => n.kind === 'platform')
  assert.equal(platforms.length, 2)
  assert.equal(findPaidPath(graham.prediction, platforms[0].id, platforms[1].id), null)
  assert.equal(explicitlySeparated(graham.prediction, platforms[0].id, platforms[1].id), true)
})

test('Broadway Junction exposes a paid path from an A platform to an L platform', () => {
  const { prediction } = station('621')
  const a = prediction.faces.find(f => f.direction.startsWith('A51'))!
  const l = prediction.faces.find(f => f.direction.startsWith('L22'))!
  assert.ok(findPaidPath(prediction, a.platform, l.platform))
})

test('saved solver paths preserve exact directed link indices and reject invalid versions of paths', () => {
  assert.deepEqual(linkedSolverPath(prediction, 'a', 'c', ['proposal.1.0.0', 'proposal.1.1.0'])?.nodes, ['a', 'b', 'c'])
  assert.equal(linkedSolverPath(prediction, 'c', 'a', ['proposal.1.1.1', 'proposal.1.0.1']), null)
  assert.equal(linkedSolverPath(prediction, 'a', 'c', ['proposal.1.2.0']), null)
  assert.equal(linkedSolverPath(prediction, 'a', 'c', ['proposal.2.0.0', 'proposal.2.1.0']), null)
})
