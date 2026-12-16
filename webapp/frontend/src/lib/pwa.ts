import { useSyncExternalStore } from 'react'
import { isRecord } from '@/lib/guards'

/**
 * Service worker registration, "update available", and the install prompt —
 * small, shared state with no React context needed.
 *
 * Service workers (and with them push and the offline shell) exist only in a
 * secure context: the HTTPS (Tailscale) address, or localhost. Over plain
 * http://host:8080 none of this runs, and the UI says why instead.
 */

interface BeforeInstallPromptEvent extends Event {
  prompt: () => Promise<void>
  userChoice: Promise<{ outcome: 'accepted' | 'dismissed' }>
}

function isInstallPrompt(event: Event): event is BeforeInstallPromptEvent {
  return 'prompt' in event && typeof event.prompt === 'function'
}

interface State {
  /** A newer version has installed and waits for this page to let it take over. */
  updateWaiting: ServiceWorker | null
  /** Android/desktop Chrome's deferred install prompt, once offered. */
  installPrompt: BeforeInstallPromptEvent | null
  installed: boolean
}

let state: State = { updateWaiting: null, installPrompt: null, installed: false }
const listeners = new Set<() => void>()
const set = (patch: Partial<State>) => {
  state = { ...state, ...patch }
  listeners.forEach(notify => notify())
}
const subscribe = (notify: () => void) => {
  listeners.add(notify)
  return () => {
    listeners.delete(notify)
  }
}

export function usePwa(): State {
  return useSyncExternalStore(subscribe, () => state)
}

export const swSupported = () =>
  typeof navigator !== 'undefined' && 'serviceWorker' in navigator && window.isSecureContext

export function isStandalone(): boolean {
  return (
    window.matchMedia('(display-mode: standalone)').matches ||
    (navigator as Navigator & { standalone?: boolean }).standalone === true
  )
}

/** iPhone/iPad — including iPadOS, which reports itself as a Mac. */
export function isIos(): boolean {
  const ua = navigator.userAgent
  return /iPhone|iPad|iPod/u.test(ua) || (ua.includes('Macintosh') && navigator.maxTouchPoints > 1)
}

let registration: Promise<ServiceWorkerRegistration | null> | null = null

/** The registration, or null where there is none (dev server, http, unsupported). */
export function getRegistration(): Promise<ServiceWorkerRegistration | null> {
  return registration ?? Promise.resolve(null)
}

export function initPwa() {
  if (typeof window === 'undefined') return

  window.addEventListener('beforeinstallprompt', event => {
    if (!isInstallPrompt(event)) return
    event.preventDefault() // offered from Settings instead of the browser's own mini-bar
    set({ installPrompt: event })
  })
  window.addEventListener('appinstalled', () => set({ installPrompt: null, installed: true }))

  // Only the production build has a finished sw.js (see vite.config.ts).
  if (!import.meta.env.PROD || !swSupported()) return

  registration = navigator.serviceWorker
    .register('/sw.js', { scope: '/' })
    .then(reg => {
      const track = (worker: ServiceWorker | null) => {
        if (!worker) return
        worker.addEventListener('statechange', () => {
          // "installed" with a controller present = an update, not the first install.
          if (worker.state === 'installed' && navigator.serviceWorker.controller)
            set({ updateWaiting: worker })
        })
      }
      if (reg.waiting && navigator.serviceWorker.controller) set({ updateWaiting: reg.waiting })
      track(reg.installing)
      reg.addEventListener('updatefound', () => track(reg.installing))
      // A tab left open for days still notices new versions.
      setInterval(
        () => {
          if (!document.hidden) reg.update().catch(() => {})
        },
        60 * 60 * 1000,
      )
      return reg
    })
    .catch(err => {
      console.warn('Service worker registration failed:', err)
      return null
    })

  // The new worker has taken over: reload once, onto the new assets.
  let reloading = false
  navigator.serviceWorker.addEventListener('controllerchange', () => {
    if (reloading || !state.updateWaiting) return
    reloading = true
    location.reload()
  })

  // A notification tap on a page the worker does not control yet.
  navigator.serviceWorker.addEventListener('message', event => {
    const data: unknown = event.data
    if (!isRecord(data) || data.type !== 'navigate' || typeof data.url !== 'string' || !data.url) return
    try {
      const target = new URL(data.url, location.origin)
      if (target.origin === location.origin) location.hash = target.hash
    } catch {
      /* ignore a malformed URL */
    }
  })
}

export function applyUpdate() {
  const worker = state.updateWaiting
  // oxlint-disable-next-line unicorn/require-post-message-target-origin -- ServiceWorker.postMessage has no targetOrigin (that is Window.postMessage)
  if (worker) worker.postMessage({ type: 'SKIP_WAITING' })
  else location.reload()
}

export async function promptInstall(): Promise<boolean> {
  const prompt = state.installPrompt
  if (!prompt) return false
  await prompt.prompt()
  const { outcome } = await prompt.userChoice
  set({ installPrompt: null, installed: outcome === 'accepted' })
  return outcome === 'accepted'
}
