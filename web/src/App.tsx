import { lazy, Suspense } from 'react'
import { Navigate, Route, Routes } from 'react-router-dom'
import Home from './routes/Home'

const Visualizer = lazy(() => import('./routes/visualizer/Visualizer'))
const Solver = lazy(() => import('./routes/solver/Solver'))

export default function App() {
  return (
    <Suspense fallback={<main style={{ padding: 32 }}>Opening station explorer…</main>}>
      <Routes>
        <Route path="/" element={<Home />} />
        <Route path="/visualizer" element={<Visualizer />} />
        <Route path="/visualizer/:complexId" element={<Visualizer />} />
        <Route path="/solver" element={<Solver />} />
        <Route path="/solver/:runId" element={<Solver />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </Suspense>
  )
}
