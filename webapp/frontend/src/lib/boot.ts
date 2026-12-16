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
type BootKey = 'status' | 'setup' | 'cameras' | 'settings'

declare global {
  interface Window {
    __boot?: Partial<Record<BootKey, Promise<unknown>>>
  }
}

export function takeBoot<T>(key: BootKey, fallback: () => Promise<T>): Promise<T> {
  const early = window.__boot?.[key] as Promise<T> | undefined
  if (!early) return fallback()
  delete window.__boot![key]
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
