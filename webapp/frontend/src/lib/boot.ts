import type { AppStatus, Camera, Settings, SetupState } from '@/types'

/**
 * The first requests of a page load are started by an inline script in
 * index.html, before this bundle has even been downloaded — on a Pi Zero the
 * bundle is the slow part, and waiting for it before asking "am I logged in?",
 * "is setup done?" and "which cameras?" stacked three more round trips on top.
 *
 * Each early response can be claimed once. If it is missing or failed (old
 * cached index.html, 401, network error) the normal request runs instead, with
 * the normal error handling.
 */
/** What index.html requests, by key: the same endpoints the app would call. */
interface BootResponses {
  status: AppStatus
  setup: SetupState
  cameras: Camera[]
  settings: Settings
}

type BootKey = keyof BootResponses

declare global {
  interface Window {
    __boot?: { [K in BootKey]?: Promise<BootResponses[K]> }
  }
}

export function takeBoot<K extends BootKey>(
  key: K,
  fallback: () => Promise<BootResponses[K]>,
): Promise<BootResponses[K]> {
  const boot = window.__boot
  const early = boot?.[key]
  if (!boot || !early) return fallback()
  delete boot[key]
  return early.catch(fallback)
}

/**
 * Discards an early response that is about to go stale — the camera list, when
 * the setup wizard is shown: the wizard renames and hides cameras, and the
 * dashboard that follows it must not show the list from before.
 */
export function dropBoot(key: BootKey) {
  if (window.__boot) delete window.__boot[key]
}
