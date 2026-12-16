import { useSyncExternalStore } from 'react'

/**
 * Light, dark, or whatever the system says. The choice lives in localStorage
 * and is applied as html[data-theme]; index.html applies it before the first
 * paint, so a light-mode user never sees a dark flash on load.
 */
export type ThemePreference = 'system' | 'light' | 'dark'

const STORAGE_KEY = 'ring-off-theme'
// Browser chrome (address bar, status bar) to match --background.
const THEME_COLOR = { dark: '#0e0f11', light: '#f9f8f5' }

const listeners = new Set<() => void>()

function read(): ThemePreference {
  try {
    const stored = localStorage.getItem(STORAGE_KEY)
    if (stored === 'light' || stored === 'dark') return stored
  } catch {
    /* storage blocked: fall back to the system */
  }
  return 'system'
}

let preference: ThemePreference = typeof window === 'undefined' ? 'system' : read()

const systemQuery = typeof window === 'undefined' ? null : window.matchMedia('(prefers-color-scheme: light)')

export function resolvedTheme(pref: ThemePreference = preference): 'light' | 'dark' {
  if (pref !== 'system') return pref
  return systemQuery?.matches ? 'light' : 'dark'
}

function apply() {
  const root = document.documentElement
  if (preference === 'system') delete root.dataset.theme
  else root.dataset.theme = preference
  document.querySelector('meta[name="theme-color"]')?.setAttribute('content', THEME_COLOR[resolvedTheme()])
}

systemQuery?.addEventListener('change', () => {
  apply()
  listeners.forEach(notify => notify())
})

export function setThemePreference(next: ThemePreference) {
  preference = next
  try {
    if (next === 'system') localStorage.removeItem(STORAGE_KEY)
    else localStorage.setItem(STORAGE_KEY, next)
  } catch {
    /* the choice still holds for this visit */
  }
  apply()
  listeners.forEach(notify => notify())
}

function subscribe(notify: () => void) {
  listeners.add(notify)
  return () => {
    listeners.delete(notify)
  }
}

export function useThemePreference(): ThemePreference {
  return useSyncExternalStore(subscribe, () => preference)
}

/** The theme actually on screen. */
export function useResolvedTheme(): 'light' | 'dark' {
  return useSyncExternalStore(subscribe, () => resolvedTheme())
}
