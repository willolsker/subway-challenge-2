export type Point = [number, number]
export type Vec3 = [number, number, number]
export type Status = 'documented' | 'inferred'
export type NodeKind = 'platform' | 'mezzanine' | 'passage' | 'landing' | 'portal' | 'public'
export type LinkMode = 'walk' | 'stairs' | 'ramp' | 'escalator' | 'elevator' | 'gate' | 'public_walk' | 'passage'
export type Fare = 'paid' | 'public' | 'enter' | 'exit' | 'unknown'
export interface Claim { status: Status; evidence: string[] }
export interface StationNode extends Claim { id: string; kind: NodeKind; xy?: Point; level?: number }
export interface BoardingFace extends Claim { direction: string; platform: string; route?: string; track?: string }
export type Cost = { kind: 'bounded'; min: number; max: number } | { kind: 'measured'; value: number }
export interface StationLink extends Claim {
  from: string; to: string; mode: LinkMode; travel: 'forward' | 'both'; fare: Fare
  asset?: string; riseM?: number; distanceM?: Cost; timeS?: Cost
}
export interface LayoutClaim extends Claim { parent: string; kind: 'island' | 'side' | 'stacked' | 'mixed' | 'other' }
export interface Separation extends Claim { a: string; b: string }
export interface Prediction {
  v: 1; complex: string; bundle: string
  layouts: LayoutClaim[]; nodes: StationNode[]; faces: BoardingFace[]
  links: StationLink[]; separate: Separation[]; notes: string[]
}
export interface Track { id: string; segmentsM: Point[][] }
export interface ServiceDirection { services: [string, string, string][]; canBoard: boolean; canAlight: boolean }
export interface Parent {
  id: string; name: string; structure: string; positionM: Point
  daytimeRoutes: string[]; directionLabels: Record<string, string>
  tracks: Track[]; directions: Record<string, ServiceDirection>; envelope?: string
}
export interface Portal { id: string; kind: string; positionM: Point; parent: string; entry: boolean; exit: boolean }
export interface Evidence {
  v: 1; complex: string; bundle: string; date: string
  parents: Parent[]; portals: Portal[]; sources: Record<string, string>
  envelopes: Record<string, Point[][]>; equipment: Record<string, string>[]
}
export interface StationSummary { id: string; name: string; routes: string[]; batch: string; platforms: number }
export interface StationData { station: StationSummary; prediction: Prediction; evidence: Evidence; predictionHash?: string }
