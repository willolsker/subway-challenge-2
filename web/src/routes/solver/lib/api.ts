import type { Checkpoint, Network, Options, Run, Summary } from './schema'
const base = '/api/runs'
async function read<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(base + url, init)
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}))
    throw new Error(payload.error ?? `Solver API unavailable (${response.status}). Start the Python server.`)
  }
  if (!response.headers.get('content-type')?.includes('application/json')) throw new Error('Solver API is not available. Start the Python server.')
  return response.json()
}
export const api = {
  list: () => read<Run[]>(''),
  start: (options: Options) => read<Run>('', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(options) }),
  resume: (id: string, maxSeconds: number | null) => read<Run>('/' + id + '/resume', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ maxSeconds }) }),
  cancel: (id: string) => read<{ requested: boolean }>('/' + id + '/cancel', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' }),
  run: (id: string) => read<Run>('/' + id),
  history: (id: string) => read<Summary[]>('/' + id + '/checkpoints'),
  network: (id: string) => read<Network>('/' + id + '/network'),
  checkpoint: (id: string, sequence: number, signal?: AbortSignal) => read<Checkpoint>('/' + id + '/checkpoints/' + sequence, { signal }),
  events: (id: string) => new EventSource(base + '/' + id + '/events'),
}
