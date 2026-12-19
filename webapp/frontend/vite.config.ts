import { defineConfig, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import path from 'path'
import { createHash } from 'crypto'
import { existsSync, readFileSync, writeFileSync } from 'fs'

// package.json is the single source of the version. The Docker build copies the
// same value into the backend image, so the UI, the CHANGELOG and the Ring
// User-Agent cannot drift apart.
function packageVersion(): string {
  const pkg: unknown = JSON.parse(readFileSync(path.resolve(import.meta.dirname, 'package.json'), 'utf-8'))
  if (typeof pkg === 'object' && pkg !== null && 'version' in pkg && typeof pkg.version === 'string') {
    return pkg.version
  }
  throw new Error('package.json has no version')
}
const version = packageVersion()

// Lazy roots named for the on-demand sheets. Under Rolldown, groups must not
// capture dependencies recursively: that pulled shared first-paint modules into
// admin and made the entry preload it. Exclusive deps still form their own
// automatic chunks; shared first-paint deps stay with the entry.
const ADMIN_ROOTS = /\/components\/(SettingsSheet|SetupWizard)\.tsx$/u
const PANEL_ROOTS = /\/components\/LiveSetupSheet\.tsx$/u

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
  plugins: [tailwindcss(), react(), serviceWorkerBuild()],
  build: {
    // Vite 8 / Rolldown: Rollup's function-form manualChunks is gone. Groups with
    // recursive deps would pull shared first-paint modules into admin (and the
    // entry would preload it). Keep recursion off so only the lazy roots are
    // named admin/panels; exclusive deps follow via automatic splitting and
    // shared first-paint deps stay in the entry graph.
    rolldownOptions: {
      output: {
        codeSplitting: {
          includeDependenciesRecursively: false,
          groups: [
            { name: 'admin', test: ADMIN_ROOTS, priority: 20 },
            { name: 'panels', test: PANEL_ROOTS, priority: 10 },
          ],
        },
      },
    },
  },
  resolve: {
    alias: { '@': path.resolve(import.meta.dirname, './src') },
  },
  server: {
    proxy: {
      '/api': 'http://localhost:8080',
      '/recordings': 'http://localhost:8080',
      '/public': 'http://localhost:8080',
      '/ws': { target: 'ws://localhost:8080', ws: true },
    },
  },
})
