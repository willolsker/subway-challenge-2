import { useEffect, useState } from 'react'
import { api } from './api'
import { active, type Checkpoint, type Network, type Run, type Summary, type LiveMetrics } from './schema'

const merge = (before: Summary[], after: Summary[]) => [...new Map([...before, ...after].map(item => [item.sequence, item])).values()].sort((a, b) => a.sequence - b.sequence)

export function useRun(id?: string) {
  const [run, setRun] = useState<Run | null>(null)
  const [network, setNetwork] = useState<Network | null>(null)
  const [history, setHistory] = useState<Summary[]>([])
  const [liveMetrics, setLiveMetrics] = useState<LiveMetrics | null>(null)
  const [selection, setSelection] = useState<number | null>(null)
  const [checkpoint, setCheckpoint] = useState<Checkpoint | null>(null)
  const [error, setError] = useState('')
  const [subscription, setSubscription] = useState(0)
  const reconnect = (value: Run) => { setRun(value); setSelection(null); setError(''); setSubscription(n => n + 1) }
  useEffect(() => {
    setRun(null); setNetwork(null); setHistory([]); setLiveMetrics(null); setSelection(null); setCheckpoint(null); setError('')
  }, [id])
  useEffect(() => {
    if (!id) return
    let alive = true
    const refresh = () => api.run(id).then(value => { if (alive) setRun(value); return value })
    const refreshHistory = () => api.history(id).then(value => { if (alive) setHistory(previous => merge(previous, value)) })
    const refreshNetwork = () => api.network(id).then(value => { if (alive) setNetwork(value) }).catch(() => {})
    const events = api.events(id)
    refresh().then(value => { if (!active(value)) events.close() }).catch(e => { if (alive) setError(e.message); events.close() })
    refreshHistory().catch(e => { if (alive) setError(e.message) })
    refreshNetwork()
    events.onmessage = event => {
      if (!alive) return
      const message = JSON.parse(event.data)
      if (message.type === 'checkpoint') setHistory(previous => merge(previous, [message as Summary]))
      if (message.type === 'progress') setLiveMetrics(previous => !previous || message.runtimeS >= previous.runtimeS ? message as LiveMetrics : previous)
      if (message.type === 'network') refreshNetwork()
      if (message.type === 'status') {
        // A resumed run replays earlier terminal events as history.
        // Only the current manifest can close this subscription.
        refresh().then(value => {
          if (!active(value)) { events.close(); refreshHistory().catch(() => {}); refreshNetwork() }
        }).catch(() => {})
      }
    }
    events.onerror = () => {
      refresh().then(value => {
        if (!active(value)) { events.close(); refreshHistory().catch(() => {}); refreshNetwork() }
      }).catch(() => { if (alive) setError('Lost connection to the solver API. Reconnecting…') })
    }
    events.onopen = () => { if (alive) setError('') }
    return () => { alive = false; events.close() }
  }, [id, subscription])

  const latest = history.at(-1)?.sequence
  const sequence = selection ?? latest
  useEffect(() => {
    if (!id || sequence == null) return
    const abort = new AbortController()
    api.checkpoint(id, sequence, abort.signal).then(setCheckpoint).catch(e => {
      if (!abort.signal.aborted) setError(e.message)
    })
    return () => abort.abort()
  }, [id, sequence])

  return { run, network, history, checkpoint, selection, setSelection, liveMetrics, error, reconnect }
}
