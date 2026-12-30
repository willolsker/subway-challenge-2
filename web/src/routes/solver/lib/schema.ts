export type Scope = 'L' | 'city'
export type Algorithm = 'lns' | 'adaptive' | 'fixed'
export type Status = 'queued' | 'loading' | 'running' | 'completed' | 'partial' | 'cancelled' | 'failed'
export interface Options {
  scope: Scope; ready: number; start: string; width: number; maxSeconds: number | null;
  adaptive: boolean; algorithm?: Algorithm; exploreTimes: boolean; exploreDates?: boolean;
  inferred: boolean; seedIncumbent: boolean;
  useGtfsFloors?: boolean; maxStreetWalkM?: number; walkSpeedMps?: number;
  optimizeMargin?: boolean; useSa?: boolean;
}
export interface Scenario { id: string; date: string; offset: number; end: number; services: string[][]; equivalentDates: string[] }
export interface ScenarioStats { date: string; services: string[][]; rounds: number; explorations: number; visited: number; bestElapsedS: number | null; bestDeparture: number | null }
export interface Run {
  id: string; status: Status; options: Options; createdAt: string; finishedAt?: string
  attempt?: number; sessionMaxSeconds?: number | null; resumedAt?: string;
  phase?: string; dates?: string[]; scenarios?: Scenario[]; timelineBase?: string; required?: number; error?: string; reason?: string
  transferCounts?: Record<string, number>; streetLinks?: number
}
export interface Direction { parent: string; target: string | null; complexId: string | null; canBoard: boolean; name: string; routes: string[] }
export interface Station { id: string; target: string | null; name: string; lonLat: [number, number] | null; complexId: string | null }
export interface Network {
  stations: Station[]; directions: Record<string, Direction>; edges: [string, string][]; required: number
  streetLinks?: number; useGtfsFloors?: boolean; maxStreetWalkM?: number; walkSpeedMps?: number
}
export interface Movement {
  low: number; high: number; floor: number; source: string; path: string[]; gates: string[]; evidence: string[]
  complexId?: string; predictionHash?: string; batch?: string; fromPlatform?: string; toPlatform?: string
}
export interface Transfer { from: string; to: string; marginS: number; waitS: number; timeS: number; movement: Movement }
export interface Leg {
  trip: string; board: number; alight: number; route: string; from: string; to: string;
  depart: number; arrive: number; new: string[]; calls: string[]; callTimes: [number, number][]; transfer: Transfer | null
}
export interface Visit { target: string; stop: string; trip: string; time: number }
export interface Itinerary {
  start: string; scenario?: string; serviceDate?: string; dateOffset?: number;
  strategy?: 'beam' | 'greedy' | 'beam_rollout' | 'smart_greedy' | 'macro_tour' | 'deadhead_bridge' | 'tail_repair' | 'relocate' | 'two_opt' | 'retime' | string;
  required: number; visited: number; missing: string[]; ready: number;
  depart: number; arrive: number; elapsedS: number; legs: Leg[]; visits: Visit[]; transferCounts: Record<string, number>
}
export interface Summary {
  sequence: number; depth: number; expanded: number; generated: number; beamSize: number; runtimeS: number
  round?: number; roundScenario?: string; roundDate?: string; roundLocalReady?: number; scenarioStats?: Record<string, ScenarioStats>;
  strategy?: string; roundReady?: number; roundStarts?: string[]; roundWidth?: number; stagnation?: number
  score: number | null; frontierCoverage: number; partialVisited: number; completeElapsedS: number | null
}
export interface Checkpoint extends Omit<Summary, 'partialVisited' | 'completeElapsedS'> { partial: Itinerary | null; complete: Itinerary | null; current?: Itinerary | null }
export type LiveMetrics = Omit<Summary, "sequence">
export const active = (run: Run | null | undefined) => !!run && ['queued', 'loading', 'running'].includes(run.status)
export const clock = (seconds: number) => {
  const day = Math.floor(seconds / 86400)
  const minutes = Math.floor((seconds % 86400) / 60)
  return `${String(Math.floor(minutes / 60)).padStart(2, '0')}:${String(minutes % 60).padStart(2, '0')}${day ? ' +' + day + 'd' : ''}`
}
export const duration = (seconds: number) => {
  const n = Math.round(seconds)
  return n >= 3600 ? `${Math.floor(n / 3600)}h ${Math.floor(n % 3600 / 60)}m` : n >= 60 ? `${Math.floor(n / 60)}m ${n % 60}s` : `${n}s`
}
