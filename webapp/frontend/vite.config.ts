import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import path from 'path'
import { readFileSync } from 'fs'

// package.json is the single source of the version. The Docker build copies the
// same value into the backend image, so the UI, the CHANGELOG and the Ring
// User-Agent cannot drift apart.
const { version } = JSON.parse(readFileSync(path.resolve(__dirname, 'package.json'), 'utf-8'))

// Code that the first paint does not need is split off — but into two files,
// not one per component. Left to itself Rollup produced nine chunks, four of
// them needed just to open the phone's bottom sheet, and on a Pi Zero every
// extra request costs more than the few kilobytes it saves.
//   admin  – settings sheet and setup wizard (rarely opened)
//   panels – everything else that is loaded on demand: the mobile sheet, the
//            recordings list and the Radix dialog machinery behind them
// Anything the entry point imports statically stays in the main bundle; that
// is decided from the module graph, so it cannot silently drag a lazy chunk
// into the first load. (It has to be named explicitly: Rollup otherwise moves
// a manual chunk's dependencies — React included — into that chunk with it.)
const ADMIN_ROOTS = /\/components\/(SettingsSheet|SetupWizard)\.tsx$/

type ModuleInfo = { isEntry: boolean; importers: readonly string[]; dynamicImporters: readonly string[] }

function chunkFor(id: string, getModuleInfo: (id: string) => ModuleInfo | null): string {
  const roots = new Set<string>()
  const seen = new Set<string>()
  const queue = [id]
  while (queue.length) {
    const current = queue.pop()!
    if (seen.has(current)) continue
    seen.add(current)
    const info = getModuleInfo(current)
    if (!info) continue
    if (info.isEntry) return 'index'                      // part of the first load
    if (info.dynamicImporters.length) roots.add(current)  // a lazy() target
    queue.push(...info.importers)
  }
  if (roots.size === 0) return 'index'
  return [...roots].every(root => ADMIN_ROOTS.test(root)) ? 'admin' : 'panels'
}

export default defineConfig({
  define: { __APP_VERSION__: JSON.stringify(version) },
  plugins: [react()],
  build: {
    rollupOptions: {
      output: {
        manualChunks: (id, { getModuleInfo }) => chunkFor(id, getModuleInfo),
      },
    },
  },
  resolve: {
    alias: { '@': path.resolve(__dirname, './src') },
  },
  server: {
    proxy: {
      '/api':        'http://localhost:8080',
      '/proxy':      'http://localhost:8080',
      '/stream':     'http://localhost:8080',
      '/recordings': 'http://localhost:8080',
      '/ws': { target: 'ws://localhost:8080', ws: true },
    },
  },
})
