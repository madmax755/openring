import { useSyncExternalStore } from 'react'

// ── A shared clock ────────────────────────────────────────────────────────────
// "5m ago" used to be computed once and then stay "5m ago" for hours. One
// interval for the whole page (not one per row) re-renders whoever shows a
// relative time, and it stops while the tab is hidden.

const TICK_MS = 30_000
const clockListeners = new Set<() => void>()
let clockTimer: ReturnType<typeof setInterval> | undefined

const notifyClock = () => clockListeners.forEach(notify => notify())

function syncClock() {
  const wanted = clockListeners.size > 0 && !document.hidden
  if (wanted && clockTimer === undefined) {
    clockTimer = setInterval(notifyClock, TICK_MS)
  } else if (!wanted && clockTimer !== undefined) {
    clearInterval(clockTimer)
    clockTimer = undefined
  }
}

if (typeof document !== 'undefined') {
  document.addEventListener('visibilitychange', () => {
    syncClock()
    if (!document.hidden) notifyClock() // catch up on the time spent hidden
  })
}

function subscribeClock(notify: () => void) {
  clockListeners.add(notify)
  syncClock()
  return () => {
    clockListeners.delete(notify)
    syncClock()
  }
}

// Rounded down to the tick so the value is stable between ticks (a requirement
// of useSyncExternalStore) yet never stale for a component that mounts later.
const clockSnapshot = () => Math.floor(Date.now() / TICK_MS) * TICK_MS

/** Current time in ms, refreshed every 30 s while the tab is visible. */
export function useNow(): number {
  return useSyncExternalStore(subscribeClock, clockSnapshot)
}

// ── Tab visibility ────────────────────────────────────────────────────────────

function subscribeVisibility(notify: () => void) {
  document.addEventListener('visibilitychange', notify)
  return () => document.removeEventListener('visibilitychange', notify)
}

export function useDocumentVisible(): boolean {
  return useSyncExternalStore(subscribeVisibility, () => !document.hidden)
}

// ── Media queries ─────────────────────────────────────────────────────────────

export function useMediaQuery(query: string): boolean {
  return useSyncExternalStore(
    notify => {
      const mq = window.matchMedia(query)
      mq.addEventListener('change', notify)
      return () => mq.removeEventListener('change', notify)
    },
    () => window.matchMedia(query).matches,
  )
}

// ── Formatting ────────────────────────────────────────────────────────────────

type TimeInput = string | number

export function formatRelativeTime(time: TimeInput, now: number = Date.now()): string {
  const then = new Date(time).getTime()
  if (Number.isNaN(then)) return ''
  // A negative difference is normal: the Pi has no battery-backed clock and the
  // phone's can be off too. Never show "-3m ago".
  const mins = Math.floor((now - then) / 60000)
  if (mins < 1) return 'just now'
  if (mins < 60) return `${mins} min ago`
  if (mins < 1440) return `${Math.floor(mins / 60)} h ago`
  if (mins < 2880) return 'yesterday'
  return new Date(then).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
}

export function formatAbsoluteTime(time: TimeInput): string {
  const date = new Date(time)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleString(undefined, {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
}

export function formatClockTime(time: TimeInput): string {
  const date = new Date(time)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })
}

/** "Today", "Yesterday", or a date — the heading for a group of recordings. */
export function formatDayLabel(time: TimeInput, now: number = Date.now()): string {
  const date = new Date(time)
  if (Number.isNaN(date.getTime())) return 'Unknown date'
  const startOfDay = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime()
  // Rounded: a day is 23 or 25 hours long when the clocks change.
  const days = Math.round((startOfDay(new Date(now)) - startOfDay(date)) / 86_400_000)
  if (days === 0) return 'Today'
  if (days === 1) return 'Yesterday'
  return date.toLocaleDateString(undefined, {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    year: date.getFullYear() === new Date(now).getFullYear() ? undefined : 'numeric',
  })
}
