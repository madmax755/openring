/**
 * Deep links, as hash routes so they work with any static server and survive
 * a reload of the cached app shell:
 *   #/live/<device_id>   a camera's large live view (from a notification tap)
 *   #/event/<event_id>   that event in the activity timeline
 *   #/activity           the timeline (home-screen shortcut)
 */
export type Route = { type: 'live'; id: string } | { type: 'event'; id: string } | { type: 'activity' }

export function parseRoute(hash: string): Route | null {
  const match = /^#\/(live|event|activity)(?:\/([^/?#]+))?\/?$/u.exec(hash)
  if (!match) return null
  const [, type, raw] = match
  if (type === 'activity') return { type }
  if (!raw) return null
  let id: string
  try {
    id = decodeURIComponent(raw)
  } catch {
    return null
  }
  return type === 'live' ? { type, id } : { type: 'event', id }
}

/**
 * Drops the hash once acted on, so a reload or going back does not open the
 * same camera again — replaceState fires no hashchange.
 */
export function clearRoute() {
  if (location.hash) history.replaceState(history.state, '', location.pathname + location.search)
}
