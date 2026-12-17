import { useSyncExternalStore } from 'react'
import { APP_VERSION } from '@/version'

// A page-local buffer. Never collect console output, SDP, request URLs or raw errors.
const limit = 500
const entries: object[] = []
let dropped = 0
let enabled = typeof location !== 'undefined' && new URLSearchParams(location.search).get('debug') === '1'
const listeners = new Set<() => void>()
function subscribe(listener: () => void) {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}
function notify() {
  listeners.forEach(listener => listener())
}

export function useDebugMode() {
  return useSyncExternalStore(subscribe, () => enabled)
}

export function useDebugCount() {
  return useSyncExternalStore(subscribe, () => entries.length)
}

export function setDebugMode(value: boolean) {
  enabled = value
  notify()
}

export function clearReport() {
  entries.length = 0
  dropped = 0
  notify()
}

export function recordDebug(trace: string, event: string, details: object = {}) {
  if (!enabled) return
  if (entries.length >= limit) {
    entries.shift()
    dropped++
  }
  entries.push({ at: new Date().toISOString(), trace, event, ...details })
  notify()
}

export function recordServer(trace: string, value: unknown, elapsedMs: unknown) {
  if (typeof elapsedMs !== 'number' || !Number.isFinite(elapsedMs) || typeof value !== 'string') return
  if (
    !/^(?:request received|stream reset|viewer joined|registered|go2rtc connected|answer sent|extra candidates sent=\d+|camera unavailable|registration failed|go2rtc error|proxy error)$/u.test(
      value,
    )
  )
    return
  recordDebug(trace, 'server', { milestone: value, elapsedMs })
}

export function reportFile() {
  const now = new Date().toISOString()
  const report = {
    format: 'openring-live-v1',
    exportedAt: now,
    version: APP_VERSION,
    browser: navigator.userAgent,
    secureContext: window.isSecureContext,
    standalone: window.matchMedia('(display-mode: standalone)').matches,
    dropped,
    entries,
  }
  // Plain text is accepted by more share targets than application/json.
  return new File([JSON.stringify(report, null, 2)], `openring-debug-${Date.now()}.txt`, {
    type: 'text/plain',
  })
}
