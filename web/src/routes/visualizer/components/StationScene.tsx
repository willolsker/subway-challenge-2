import { Canvas, useFrame, useThree } from '@react-three/fiber'
import { Html, OrbitControls } from '@react-three/drei'
import { easing } from 'maath'
import { useEffect, useMemo, useRef, type ComponentRef } from 'react'
import { OrthographicCamera, Vector3, Quaternion } from 'three'
import type { StationData, Vec3 } from '../lib/schema'
import type { SceneNode, StationSceneData } from '../lib/layout'
import type { RouteResult } from '../lib/routing'
import { routeColor } from '../lib/colors'
import RouteBadges from './RouteBadges'
import styles from './StationScene.module.css'

export type Inspection = { kind: 'node'; id: string } | { kind: 'link'; index: number }
const palette = { platform: '#d5d5cc', mezzanine: '#bbbfb4', passage: '#bdc4bb', landing: '#c3c5b9', portal: '#7d8980', public: '#dedbd0' }

function Beam({ a, b, color, width = .18, onClick }: { a: Vec3; b: Vec3; color: string; width?: number; onClick?: () => void }) {
  const { midpoint, length, rotation } = useMemo(() => {
    const v = new Vector3(...b).sub(new Vector3(...a))
    return { midpoint: new Vector3(...a).addScaledVector(v, .5), length: v.length(), rotation: new Quaternion().setFromUnitVectors(new Vector3(0, 1, 0), v.clone().normalize()) }
  }, [a, b])
  if (length < .001) return null
  return <mesh position={midpoint} quaternion={rotation} onClick={e => { if (onClick) { e.stopPropagation(); onClick() } }} castShadow>
    <boxGeometry args={[width, length, width]} />
    <meshStandardMaterial color={color} roughness={.86} />
  </mesh>
}

function Connection({ a, b, mode, color, forward, onClick }: {
  a: Vec3; b: Vec3; mode: string; color: string; forward: boolean; onClick: () => void
}) {
  const horizontal = Math.hypot(b[0] - a[0], b[2] - a[2])
  const vertical = Math.abs(b[1] - a[1])
  const stair = (mode === 'stairs' || mode === 'escalator') && vertical > .3 && horizontal > .4
  const steps = Math.min(24, Math.max(4, Math.round(vertical * 4 + horizontal * .4)))
  const heading = Math.atan2(-(b[2] - a[2]), b[0] - a[0])
  const direction = new Vector3(b[0] - a[0], b[1] - a[1], b[2] - a[2])
  const arrow = new Quaternion().setFromUnitVectors(new Vector3(0, 1, 0), direction.clone().normalize())
  const click = (e: { stopPropagation: () => void }) => { e.stopPropagation(); onClick() }
  return <group>
    {stair ? <>
      <Beam a={a} b={b} color={color} width={mode === 'escalator' ? .37 : .24} onClick={onClick} />
      {Array.from({ length: steps }, (_, i) => {
        const t = (i + .5) / steps
        const position: Vec3 = [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t]
        return <mesh key={i} position={position} rotation={[0, heading, 0]} onClick={click} castShadow>
          <boxGeometry args={[horizontal / steps + .04, .13, .62]}/><meshStandardMaterial color={color} roughness={.92}/>
        </mesh>
      })}
    </> : mode === 'elevator' ? <>
      <Beam a={a} b={b} color={color} width={.33} onClick={onClick}/>
      <mesh position={[(a[0] + b[0]) / 2, (a[1] + b[1]) / 2, (a[2] + b[2]) / 2]} quaternion={arrow} onClick={click}>
        <boxGeometry args={[.6, Math.max(.15, direction.length()), .6]} /><meshStandardMaterial color={color} transparent opacity={.25} depthWrite={false}/>
      </mesh>
    </> : <Beam a={a} b={b} color={color} width={mode === 'gate' ? .45 : .21} onClick={onClick} />}
    {forward && direction.length() > .2 && <mesh position={[a[0] + (b[0]-a[0])*.68, a[1]+(b[1]-a[1])*.68+.16, a[2]+(b[2]-a[2])*.68]} quaternion={arrow} onClick={click}>
      <coneGeometry args={[.19, .38, 5]}/><meshStandardMaterial color={color}/>
    </mesh>}
  </group>
}

function NodeModel({ node, active, selected, evidence, onClick }: {
  node: SceneNode; active: boolean; selected: boolean; evidence: boolean; onClick: () => void
}) {
  const platform = node.source.kind === 'platform'
  const color = active ? '#78ae93' : selected ? '#8aac9b' : evidence ? (node.source.status === 'documented' ? '#9db6a7' : '#d9c4a2') : palette[node.source.kind]
  const height = platform ? .34 : node.source.kind === 'portal' ? .25 : .2
  return <group position={node.position}>
    <group rotation={[0, node.heading, 0]}>
      <mesh position={[0, -height / 2, 0]} castShadow receiveShadow onClick={e => { e.stopPropagation(); onClick() }}>
        <boxGeometry args={[node.length, height, node.width]} />
        <meshStandardMaterial color={color} roughness={.92} />
      </mesh>
      {platform && <>
        {[-1, 1].map((side, i) => <mesh key={side} position={[0, .017, side * (node.width / 2 - .09)]} onClick={e => { e.stopPropagation(); onClick() }}>
          <boxGeometry args={[node.length - .08, .035, .11]} /><meshStandardMaterial color={routeColor(node.routes[i % node.routes.length] ?? 'S')} />
        </mesh>)}
        <Html position={[0, .45, 0]} center zIndexRange={[5, 0]} pointerEvents="none" className={styles.sceneLabel}>
          <RouteBadges routes={node.routes} />
          {(selected || active) && <span className={styles.sceneName}>{node.label}</span>}
        </Html>
      </>}
    </group>
  </group>
}

function CameraRig({ scene, reset }: { scene: StationSceneData; reset: number }) {
  const controls = useRef<ComponentRef<typeof OrbitControls>>(null)
  const { camera, size } = useThree()
  const target = useMemo(() => new Vector3(...scene.center), [scene.center])
  const goal = useMemo(() => target.clone().add(new Vector3(.9, .72, 1).multiplyScalar(scene.span * 1.4)), [target, scene.span])
  const zoom = Math.min(size.width, size.height) / (scene.span * 1.42)
  const animating = useRef(false)
  useEffect(() => {
    if (!(camera instanceof OrthographicCamera)) return
    camera.position.copy(goal)
    camera.zoom = zoom
    camera.updateProjectionMatrix()
    controls.current?.target.copy(target)
    controls.current?.update()
  }, [camera, goal, target, zoom])
  useEffect(() => { if (reset > 0) animating.current = true }, [reset])
  useFrame((_, delta) => {
    if (!animating.current || !(camera instanceof OrthographicCamera) || !controls.current) return
    const targetMoving = easing.damp3(controls.current.target, target, .22, delta)
    const moving = easing.damp3(camera.position, goal, .22, delta)
    const zooming = easing.damp(camera, 'zoom', zoom, .22, delta)
    camera.updateProjectionMatrix()
    controls.current.update()
    if (!moving && !targetMoving && !zooming) animating.current = false
  })
  return <OrbitControls ref={controls} enableDamping dampingFactor={.08} minZoom={zoom * .35} maxZoom={zoom * 5} maxPolarAngle={Math.PI * .88} onStart={() => { animating.current = false }} />
}

function Geometry({ data, scene, path, inspection, evidence, onInspect, showStreet, reset }: {
  data: StationData; scene: StationSceneData; path: RouteResult | null; inspection: Inspection | null; evidence: boolean
  onInspect: (selection: Inspection) => void; showStreet: boolean; reset: number
}) {
  const highlighted = new Set(path?.steps.map(step => step.index))
  const nodes = new Set(path?.nodes)
  const publicNodes = new Set(scene.nodes.filter(n => ['portal', 'public'].includes(n.source.kind)).map(n => n.source.id))
  return <>
    <color attach="background" args={['#f4f3ef']} />
    <ambientLight intensity={1.55} />
    <directionalLight intensity={2.6} position={[scene.center[0] + scene.span, scene.center[1] + scene.span * 2, scene.center[2] + scene.span]} />
    <directionalLight intensity={.55} position={[-12, 8, -20]} />
    <gridHelper args={[scene.span * 2.2, 24, '#d9dbd3', '#e4e5dd']} position={[scene.center[0], Math.min(...scene.nodes.map(n => n.position[1]), 0) - 1, scene.center[2]]}/>
    {scene.links.map(({ index, a, b }) => {
      const link = data.prediction.links[index]
      if (!showStreet && (publicNodes.has(link.from) || publicNodes.has(link.to))) return null
      const color = highlighted.has(index) || (inspection?.kind === 'link' && inspection.index === index) ? '#2b6757' :
        evidence ? (link.status === 'documented' ? '#719584' : '#bc9c6d') :
        link.fare === 'unknown' ? '#c6b69f' : link.fare === 'paid' ? '#8e9c92' : '#b9b9ae'
      return <Connection key={index} a={a} b={b} color={color} mode={link.mode} forward={link.travel === 'forward'} onClick={() => onInspect({ kind: 'link', index })}/>
    })}
    {scene.nodes.filter(node => showStreet || !publicNodes.has(node.source.id)).map(node => <NodeModel key={node.source.id}
      node={node} active={nodes.has(node.source.id)} selected={inspection?.kind === 'node' && inspection.id === node.source.id}
      evidence={evidence} onClick={() => onInspect({ kind: 'node', id: node.source.id })} />)}
    <CameraRig scene={scene} reset={reset}/>
  </>
}

export default function StationScene(props: Parameters<typeof Geometry>[0]) {
  return <div className={styles.canvas} aria-label="Interactive schematic 3D station">
    <Canvas orthographic camera={{ position: [20, 20, 20], near: .01, far: 10000, zoom: 20 }} dpr={[1, 1.75]}
      fallback={<div className={styles.unavailable}>3D rendering is unavailable on this device. You can still explore transfers and evidence.</div>}>
      <Geometry {...props} />
    </Canvas>
  </div>
}
