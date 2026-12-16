import { useSyncExternalStore } from 'react'
import { api } from '@/lib/api'
import { formatClockTime } from '@/lib/time'
import type { Settings } from '@/types'

/**
 * "Snooze alerts": no notifications at all (doorbell included) until a time.
 * The server owns it (notify_snooze_until, set via POST /api/notify/snooze);
 * this mirrors it for the dashboard control, the banner and Settings.
 */
interface SnoozeState {
  /** null until known; false when the server has no snooze (older backend). */
  supported: boolean | null
  /** Unix seconds; 0 or past = not snoozed. */
  until: number
}

let state: SnoozeState = { supported: null, until: 0 }
const listeners = new Set<() => void>()
const set = (patch: Partial<SnoozeState>) => {
  state = { ...state, ...patch }
  listeners.forEach(notify => notify())
}

export function useSnooze(): SnoozeState {
  return useSyncExternalStore(
    notify => {
      listeners.add(notify)
      return () => {
        listeners.delete(notify)
      }
    },
    () => state,
  )
}

/** Takes the value from a settings response that was fetched anyway. */
export function seedSnooze(settings: Partial<Settings>) {
  if (typeof settings.notify_snooze_until === 'number') {
    set({ supported: true, until: settings.notify_snooze_until })
  } else if (state.supported === null) {
    set({ supported: false })
  }
}

let loading: Promise<void> | null = null
export function loadSnooze(): Promise<void> {
  loading ??= api
    .get<Settings>('/api/settings')
    .then(seedSnooze)
    .catch(() => {
      /* unknown: the control stays hidden */
    })
    .finally(() => {
      loading = null
    })
  return loading
}

export async function snoozeFor(minutes: number): Promise<void> {
  const { snooze_until } = await api.post<{ snooze_until: unknown }>('/api/notify/snooze', { minutes })
  set({ supported: true, until: Number(snooze_until) || 0 })
}

/** "Tomorrow morning" is 07:00. */
export const MORNING_HOUR = 7

/** Minutes from now until the next 07:00 — "until tomorrow morning". */
export function minutesUntilMorning(now = new Date(), hour = MORNING_HOUR): number {
  const target = new Date(now)
  target.setHours(hour, 0, 0, 0)
  if (target.getTime() <= now.getTime()) target.setDate(target.getDate() + 1)
  return Math.ceil((target.getTime() - now.getTime()) / 60000)
}

export const isSnoozed = (until: number, nowMs: number) => until * 1000 > nowMs

/** "Until 07:00", or a weekday when it is further away than tomorrow. */
export function snoozeLabel(until: number): string {
  const date = new Date(until * 1000)
  const now = new Date()
  const days = Math.round(
    (new Date(date).setHours(0, 0, 0, 0) - new Date(now).setHours(0, 0, 0, 0)) / 86_400_000,
  )
  const time = formatClockTime(until * 1000)
  if (days <= 0) return `until ${time}`
  if (days === 1) return `until tomorrow ${time}`
  return `until ${date.toLocaleDateString(undefined, { weekday: 'short' })} ${time}`
}
