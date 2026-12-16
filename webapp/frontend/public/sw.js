/* openring service worker: push notifications and a small offline shell.
 *
 * Hand-written on purpose — no Workbox. It caches only the app shell (the
 * page and its hashed assets); everything live (/api, /ws, /stream,
 * /recordings, /proxy, /public) goes straight to the network untouched, so
 * the worker can never serve a stale camera list or hold a stream open.
 *
 * __BUILD_ID__ and __PRECACHE__ are filled in by vite.config.ts at build
 * time, so every build gets a new cache name: an update can never be stuck
 * behind the previous version's cached assets.
 */
const BUILD_ID = '__BUILD_ID__'
// eslint-disable-next-line no-undef
const PRECACHE = typeof __PRECACHE__ !== 'undefined' ? __PRECACHE__ : []
const SHELL_CACHE = `ring-off-shell-${BUILD_ID}`
// Not versioned: the device name the page subscribed with, for re-subscribing.
const META_CACHE = 'ring-off-meta'
const META_DEVICE = '/__ring-off/push-device'

const NEVER_CACHE = ['/api/', '/ws/', '/stream/', '/recordings/', '/proxy/', '/public/']

// ── Lifecycle ────────────────────────────────────────────────────────────────

self.addEventListener('install', event => {
  event.waitUntil(
    (async () => {
      const cache = await caches.open(SHELL_CACHE)
      // One by one: a single missing file must not cost the whole offline shell.
      await Promise.all(PRECACHE.map(url => cache.add(new Request(url, { cache: 'reload' })).catch(() => {})))
    })(),
  )
  // No skipWaiting() here: a new version waits until the page agrees (the
  // "Update available" toast), so a page never runs against assets of a
  // different build. The very first install has nothing to wait for.
})

self.addEventListener('activate', event => {
  event.waitUntil(
    (async () => {
      for (const name of await caches.keys()) {
        if (name.startsWith('ring-off-shell-') && name !== SHELL_CACHE) await caches.delete(name)
      }
      await self.clients.claim()
    })(),
  )
})

self.addEventListener('message', event => {
  if (event.data && event.data.type === 'SKIP_WAITING') self.skipWaiting()
})

// ── Offline shell ────────────────────────────────────────────────────────────

self.addEventListener('fetch', event => {
  const request = event.request
  if (request.method !== 'GET') return
  const url = new URL(request.url)
  if (url.origin !== self.location.origin) return
  if (NEVER_CACHE.some(prefix => url.pathname.startsWith(prefix))) return

  if (request.mode === 'navigate') {
    event.respondWith(navigation(request))
  } else if (url.pathname.startsWith('/assets/') || url.pathname.startsWith('/icons/')) {
    event.respondWith(cacheFirst(request))
  }
  // Anything else (manifest, sw.js itself): the browser's normal handling.
})

/**
 * Network first, so an online visit always gets the current index.html. Only
 * when the server cannot be reached is the cached copy used — the app then
 * boots from cache and shows its own "not reachable, retrying" screen.
 */
async function navigation(request) {
  const cache = await caches.open(SHELL_CACHE)
  try {
    const response = await fetch(request)
    // Only the app page itself is the shell. Opening the manifest or an icon
    // directly is a navigation too, and used to overwrite it.
    const { pathname } = new URL(request.url)
    const isHtml = (response.headers.get('Content-Type') || '').includes('text/html')
    if (response.ok && isHtml && (pathname === '/' || pathname === '/index.html')) {
      cache.put('/', response.clone()).catch(() => {})
    }
    return response
  } catch {
    return (await cache.match('/')) || offlinePage()
  }
}

/** Hashed file names never change content, so a cached copy is always right. */
async function cacheFirst(request) {
  const cache = await caches.open(SHELL_CACHE)
  const cached = await cache.match(request)
  if (cached) return cached
  const response = await fetch(request)
  if (response.ok) cache.put(request, response.clone()).catch(() => {})
  return response
}

function offlinePage() {
  const html = `<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0e0f11"><title>openring — offline</title>
<style>
  :root { color-scheme: dark light; }
  body { margin: 0; min-height: 100vh; display: grid; place-items: center; padding: 24px;
    box-sizing: border-box; background: #0e0f11; color: #f6f4f0;
    font: 15px/1.5 ui-sans-serif, system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif; text-align: center; }
  @media (prefers-color-scheme: light) { body { background: #f9f8f5; color: #15171c; } p { color: #555a64 !important; } }
  .mark { width: 56px; height: 56px; border-radius: 16px; background: #f47a48; display: grid; place-items: center; margin: 0 auto 20px; }
  h1 { font-size: 20px; margin: 0 0 8px; }
  p { margin: 0 auto 20px; max-width: 320px; color: #9a9da6; }
  button { font: inherit; font-weight: 600; border: 0; border-radius: 999px; padding: 12px 22px; background: #f47a48; color: #1a0d06; }
</style></head><body><main>
  <div class="mark"><svg viewBox="0 0 24 24" width="32" height="32" fill="none"><circle cx="12" cy="12" r="7.5" stroke="#1a0d06" stroke-width="2.25"/><circle cx="12" cy="12" r="2.75" fill="#1a0d06"/></svg></div>
  <h1>openring can't be reached</h1>
  <p>Your phone is offline, or the server is down or restarting. Notifications still arrive once it is back.</p>
  <button onclick="location.reload()">Try again</button>
</main></body></html>`
  return new Response(html, { status: 503, headers: { 'Content-Type': 'text/html; charset=utf-8' } })
}

// ── Push ─────────────────────────────────────────────────────────────────────

const absolute = url => {
  if (!url) return undefined
  try {
    return new URL(url, self.location.origin).href
  } catch {
    return undefined
  }
}

/**
 * Where a tap may go: only this app. A payload is the server's, but it still
 * must not be able to send the phone to another site.
 */
const sameOrigin = url => {
  const href = absolute(url)
  return href && new URL(href).origin === self.location.origin ? href : absolute('/')
}

self.addEventListener('push', event => {
  let payload = {}
  try {
    payload = event.data ? event.data.json() : {}
  } catch {
    payload = { title: 'openring', body: event.data ? event.data.text() : '' }
  }
  event.waitUntil(showFromPayload(payload))
})

async function showFromPayload(p) {
  const tag = typeof p.tag === 'string' && p.tag ? p.tag : undefined
  const actions = Array.isArray(p.actions) ? p.actions.filter(a => a && a.action && a.title) : []
  const timestamp = Date.parse(p.timestamp)
  const options = {
    body: p.body || '',
    tag,
    // renotify without a tag is a TypeError; an update in place (thumbnail
    // arriving) must not buzz a second time.
    renotify: tag ? p.renotify !== false : false,
    requireInteraction: !!p.require_interaction,
    icon: '/icons/icon-192.png',
    badge: '/icons/badge-96.png',
    image: absolute(p.image),
    timestamp: Number.isFinite(timestamp) ? timestamp : Date.now(),
    actions: actions.slice(0, 2).map(a => ({ action: a.action, title: a.title })),
    data: {
      url: sameOrigin(p.url),
      actions: Object.fromEntries(actions.map(a => [a.action, sameOrigin(a.url)])),
      kind: p.kind || null,
      camera_id: p.camera_id || null,
    },
  }
  // An in-place update (the picture arriving for a ding already shown) whose
  // notification the user has meanwhile tapped or dismissed: it must not come
  // back buzzing and, for a ding, stick on screen. Still shown — quietly —
  // because iOS revokes the subscription after pushes that show nothing.
  if (tag && p.renotify === false) {
    const open = await self.registration.getNotifications({ tag })
    if (!open.length) {
      options.silent = true
      options.requireInteraction = false
    }
  }
  return self.registration.showNotification(p.title || 'openring', options)
}

self.addEventListener('notificationclick', event => {
  event.notification.close()
  event.waitUntil(openFromNotification(event.notification, event.action))
})

/**
 * Brings an open openring window to the front and sends it to the deep link,
 * or opens a new one. A top-level function so it can be exercised in tests.
 */
async function openFromNotification(notification, action) {
  const data = notification.data || {}
  // Checked again here: notification data can outlive a worker version.
  const target = sameOrigin((action && data.actions && data.actions[action]) || data.url)
  const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true })
  const existing = windows.find(c => new URL(c.url).origin === self.location.origin)
  if (existing) {
    // focus() needs the user's tap; outside a click it throws — navigate anyway.
    try {
      await existing.focus()
    } catch {
      /* not allowed here */
    }
    try {
      // Same page, new hash: the app's hashchange handler takes it from here.
      return await existing.navigate(target)
    } catch {
      // Not controlled by this worker (first visit): let the page do it.
      existing.postMessage({ type: 'navigate', url: target })
      return existing
    }
  }
  return self.clients.openWindow(target)
}

// The push service rotated the subscription: subscribe again and tell the server.
self.addEventListener('pushsubscriptionchange', event => {
  event.waitUntil(
    (async () => {
      let key =
        event.oldSubscription &&
        event.oldSubscription.options &&
        event.oldSubscription.options.applicationServerKey
      if (!key) {
        const res = await fetch('/api/push/key', { credentials: 'same-origin' })
        if (!res.ok) return
        key = base64UrlToBytes((await res.json()).public_key)
      }
      const subscription =
        event.newSubscription ||
        (await self.registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key }))
      let deviceName = 'openring device'
      try {
        const saved = await (await caches.open(META_CACHE)).match(META_DEVICE)
        if (saved) deviceName = (await saved.json()).device_name || deviceName
      } catch {
        /* keep the default */
      }
      await fetch('/api/push/subscribe', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ subscription: subscription.toJSON(), device_name: deviceName }),
      })
      if (event.oldSubscription) {
        await fetch('/api/push/unsubscribe', {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ endpoint: event.oldSubscription.endpoint }),
        }).catch(() => {})
      }
    })(),
  )
})

function base64UrlToBytes(value) {
  const base64 = (value + '='.repeat((4 - (value.length % 4)) % 4)).replace(/-/g, '+').replace(/_/g, '/')
  return Uint8Array.from(atob(base64), c => c.charCodeAt(0))
}
