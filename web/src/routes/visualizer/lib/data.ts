import type { StationData, StationSummary } from './schema.ts'

const base = import.meta.env.BASE_URL + 'data/'
async function read<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch(base + path, { signal })
  if (!response.ok) throw new Error(`Could not load station data (${response.status}). Run npm run data from web/.`)
  return response.json() as Promise<T>
}
export const loadIndex = (signal?: AbortSignal) => read<StationSummary[]>('index.json', signal)
export const loadStation = (id: string, signal?: AbortSignal) => {
  if (!/^\d+$/.test(id)) return Promise.reject(new Error('Invalid station complex ID.'))
  return read<StationData>(`stations/${id}.json`, signal)
}
