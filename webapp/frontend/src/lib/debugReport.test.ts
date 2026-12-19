import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { clearReport, recordDebug, recordServer, reportFile, setDebugMode } from '@/lib/debugReport'

beforeEach(() => {
  vi.stubGlobal('window', { isSecureContext: true, matchMedia: () => ({ matches: false }) })
  vi.stubGlobal('navigator', { userAgent: 'Test phone' })
  setDebugMode(true)
})

afterEach(() => {
  setDebugMode(false)
  clearReport()
  vi.unstubAllGlobals()
})

it('exports client and server events together, excluding unrecognised server data', async () => {
  recordDebug('1234abcd', 'sample', { decoded: 0 })
  recordServer('1234abcd', 'answer sent', 4200)
  recordServer('1234abcd', 'answer sent secret', 4300)
  setDebugMode(false)
  recordDebug('1234abcd', 'ignored')
  const file = reportFile()
  expect(file.name).toMatch(/^openring-debug-.*\.txt$/u)
  expect(file.type).toBe('text/plain')
  expect(JSON.parse(await file.text())).toMatchObject({
    browser: 'Test phone',
    entries: [
      { trace: '1234abcd', event: 'sample', decoded: 0 },
      { trace: '1234abcd', event: 'server', milestone: 'answer sent', elapsedMs: 4200 },
    ],
  })
})

it('bounds the dump and clears both the history and dropped count', async () => {
  for (let i = 0; i < 504; i++) recordDebug('1234abcd', 'sample', { i })
  expect(JSON.parse(await reportFile().text())).toMatchObject({ dropped: 4 })
  clearReport()
  expect(JSON.parse(await reportFile().text())).toMatchObject({ dropped: 0, entries: [] })
})
