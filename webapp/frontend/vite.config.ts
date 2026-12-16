import { defineConfig, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import path from 'path'
import { createHash } from 'crypto'
import { existsSync, readFileSync, writeFileSync } from 'fs'

// package.json is the single source of the version. The Docker build copies the
// same value into the backend image, so the UI, the CHANGELOG and the Ring
// User-Agent cannot drift apart.
function packageVersion(): string {
  const pkg: unknown = JSON.parse(readFileSync(path.resolve(__dirname, 'package.json'), 'utf-8'))
  if (typeof pkg === 'object' && pkg !== null && 'version' in pkg && typeof pkg.version === 'string') {
    return pkg.version
  }
  throw new Error('package.json has no version')
}
const version = packageVersion()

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
const ADMIN_ROOTS = /\/components\/(SettingsSheet|SetupWizard)\.tsx$/u

type ModuleInfo = { isEntry: boolean; importers: readonly string[]; dynamicImporters: readonly string[] }

function chunkFor(id: string, getModuleInfo: (id: string) => ModuleInfo | null): string {
  const roots = new Set<string>()
  const seen = new Set<string>()
  const queue = [id]
  for (let current = queue.pop(); current !== undefined; current = queue.pop()) {
    if (seen.has(current)) continue
    seen.add(current)
    const info = getModuleInfo(current)
    if (!info) continue
    if (info.isEntry) return 'index' // part of the first load
    if (info.dynamicImporters.length > 0) roots.add(current) // a lazy() target
    queue.push(...info.importers)
  }
  if (roots.size === 0) return 'index'
  return [...roots].every(root => ADMIN_ROOTS.test(root)) ? 'admin' : 'panels'
}

/**
 * public/sw.js is copied to dist/ as is; this fills in its two placeholders.
 * __BUILD_ID__ comes from the content of this build (hashed asset names,
 * index.html and sw.js itself), so the shell cache name changes whenever anything does and an
 * old cache can never keep serving an old app. __PRECACHE__ lists what the
 * offline shell needs.
 */
function serviceWorkerBuild(): Plugin {
  let assets: string[] = []
  let digest = ''
  let outDir = ''
  return {
    name: 'ring-off-service-worker',
    apply: 'build',
    // Wherever the build is written (--outDir included), not a fixed dist/.
    configResolved(config) {
      outDir = path.resolve(config.root, config.build.outDir)
    },
    generateBundle(_options, bundle) {
      assets = Object.keys(bundle)
        .filter(name => /\.(js|css)$/u.test(name))
        .map(name => `/${name}`)
      assets.sort()
      // Bundle keys are file names; a loop rather than bundle['index.html'] so
      // that a build without one is handled the same in every type checker.
      let htmlSource = ''
      for (const file of Object.values(bundle)) {
        if (file.type === 'asset' && file.fileName === 'index.html') htmlSource = String(file.source)
      }
      digest = createHash('sha256').update(assets.join('\n')).update(htmlSource).digest('hex').slice(0, 12)
    },
    closeBundle() {
      const file = path.join(outDir, 'sw.js')
      if (!existsSync(file) || !digest) {
        // A worker with placeholders would fail at runtime: fail the build instead.
        throw new Error(
          `service worker not finalised: ${file} ${existsSync(file) ? 'had no build digest' : 'is missing'}`,
        )
      }
      const precache = ['/', '/manifest.webmanifest', '/icons/icon-192.png', '/icons/badge-96.png', ...assets]
      const template = readFileSync(file, 'utf-8')
      // The worker's own code counts too: a fix to sw.js alone is a new version.
      const buildId = createHash('sha256').update(digest).update(template).digest('hex').slice(0, 12)
      const source = template
        .replace("'__BUILD_ID__'", JSON.stringify(buildId))
        .replace(/typeof __PRECACHE__ !== 'undefined' \? __PRECACHE__ : \[\]/u, JSON.stringify(precache))
      writeFileSync(file, source)
    },
  }
}

export default defineConfig({
  define: { __APP_VERSION__: JSON.stringify(version) },
  plugins: [react(), serviceWorkerBuild()],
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
      '/api': 'http://localhost:8080',
      '/proxy': 'http://localhost:8080',
      '/stream': 'http://localhost:8080',
      '/recordings': 'http://localhost:8080',
      '/public': 'http://localhost:8080',
      '/ws': { target: 'ws://localhost:8080', ws: true },
    },
  },
})
