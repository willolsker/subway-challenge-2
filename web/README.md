# Subway Challenge web

A Vite, React and TypeScript frontend for exploring reconstructed station complexes.

## Local development

Requires Node 22.18+ and the Python environment used by the station benchmark (see the repository root README).

```sh
cd web
npm install
npm run dev
```

Open the URL printed by Vite. The routes are:

- `/` — temporary landing page for the future essay.
- `/visualizer` — opens Broadway Junction by default if available.
- `/visualizer/:complexId` — a specific complex; for example 120 (Bedford Av), 122 (Graham Av), 629 (Metropolitan Av / Lorimer St), or 621 (Broadway Junction).

```sh
npm run data    # Refresh the static station index and station JSON files
npm test        # Export data and test routing plus layout across every export
npm run build   # Export data, type-check and build to dist/
npm run preview # Preview the production build
```

A deployed static host must rewrite unknown application routes to `index.html` for direct station URLs.

## Data

The exporter reads the preserved predictions in `data/inference/benchmark/` and matching evidence in `outputs/benchmark/`. It validates each proposal with the existing Python benchmark model, checking its evidence digest and fare connectivity. Invalid or missing proposals are reported and excluded. If there are duplicate valid predictions, later Codex batches take precedence over the pilot. Original predictions and evidence are never modified.

The generated `public/data/` directory is ignored by Git. It is rebuilt before starting, building or testing the app. For a fresh checkout with missing evidence bundles, reproduce the pinned coverage and evidence export using the benchmark instructions. For example, from the root of the repository:

```sh
python3 -B station_harness/coverage_pipeline.py --citywide --date 2025-10-15 \
  --gtfs data/raw/gtfs/gtfs_subway-2025.zip --out outputs/benchmark/web-city
python3 -B station_benchmark/run.py export outputs/benchmark/web-city \
  --out outputs/benchmark/web-bundles
```

Regenerated evidence must match the saved prediction's bundle digest; the exporter will not silently accept a changed bundle. No model calls are needed.

## Frontend structure

- `src/routes/visualizer/lib/schema.ts` mirrors the benchmark proposal and evidence schema.
- `lib/layout.ts` compiles a deterministic illustrative scene. Explicit prediction coordinates and levels are preserved. Portal positions may come from the underlying inventory, platform alignment from track clips, and unlocated nodes from topology-driven placement. Dimensions and unspecified relative elevations are schematic.
- `lib/routing.ts` finds a minimum-segment paid path between selected physical platforms. It honors directed links and excludes unknown, street and fare-gate arcs. A missing path is not evidence of separation unless explicitly claimed in the reconstruction.
- `components/StationScene.tsx` renders the scene with React Three Fiber, Drei and maath.
- `components/EvidenceInspector.tsx` exposes evidence references, provenance and reconstruction notes.
- `src/styles/` contains shared CSS tokens and global styles. Components have colocated CSS Modules. Motion handles interface transitions.

The first pass uses native accessible controls, including a modal station picker. Base UI is a planned addition when richer primitives are needed and the package is available.

## Scope and limitations

This is an exploratory schematic visualizer, not a surveyed floor plan or a passenger navigation tool. All station claims remain hypotheses for review, including claims with direct-record provenance. No traversal time, route optimization, accessibility guarantee, geographic map, finished essay or live train simulation is included.

The initial build and deterministic tests were verified from locally available packages. Registry access was unavailable during implementation, so a standard registry install and lockfile generation remain to be verified. The session also could not bind a local HTTP port, so the interactive browser/WebGL experience has not yet been visually tested.

## Solver workbench

Run the Python API from the repository root in a separate terminal:

```sh
python3 -B subway_solver/server.py
```

Then start Vite normally and open `/solver`. It can start/cancel historical
timetable searches, follow streamed checkpoint updates, inspect unfinished
beam candidates and complete incumbents, and replay a saved itinerary along
the geographic schematic. Search checkpoint time and journey time have separate
scrubbers. A transfer links to the exact inferred path in the station explorer
when the prediction digest matches the currently exported version.

Runs persist locally and can be revisited via `/solver/:runId`. The static
station explorer still works without a backend; the solver requires the
local API and compiled dated timetable inputs. Vite's dev and preview servers
proxy `/api` to port 8765. Public backend hosting and live train feeds are
not part of this MVP. See `subway_solver/README.md` for CLI runs and limitations.
