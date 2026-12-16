import { api } from '@/lib/api'
import { getRegistration, isIos, isStandalone, swSupported } from '@/lib/pwa'

/**
 * Web Push on this device. Only ever started from a button press: browsers
 * (iOS above all) refuse a permission prompt that no tap asked for, and an
 * unasked prompt on load is how sites get notifications blocked for good.
 */

export type PushSupport =
  | 'ok'
  | 'insecure' // plain http: no service worker, no push
  | 'ios-install' // iOS Safari: push only for an app added to the Home Screen
  | 'unsupported' // this browser has no Push API
  | 'no-worker' // development server, or the worker failed to register

export function pushSupport(): PushSupport {
  if (!window.isSecureContext) return 'insecure'
  if (isIos() && !isStandalone()) return 'ios-install'
  if (!('PushManager' in window) || !('Notification' in window) || !swSupported()) return 'unsupported'
  return 'ok'
}

const ID_KEY = 'ring-off-push-id'
const META_CACHE = 'ring-off-meta'
const META_DEVICE = '/__ring-off/push-device'

/** The server's id for this device's subscription, if this device subscribed. */
export function thisDeviceId(): string | null {
  try {
    return localStorage.getItem(ID_KEY)
  } catch {
    return null
  }
}

function remember(id: string | null) {
  try {
    if (id) localStorage.setItem(ID_KEY, id)
    else localStorage.removeItem(ID_KEY)
  } catch {
    /* only the "This device" badge depends on it */
  }
}

export function base64UrlToBytes(value: string): Uint8Array<ArrayBuffer> {
  // split/join rather than replaceAll, which is newer than the ES2020 this targets.
  const base64 = (value + '='.repeat((4 - (value.length % 4)) % 4)).split('-').join('+').split('_').join('/')
  // atob yields one character per byte, so the code point is the byte.
  return Uint8Array.from(atob(base64), c => c.codePointAt(0) ?? 0)
}

function sameKey(a: ArrayBuffer | null | undefined, b: Uint8Array<ArrayBuffer>): boolean {
  if (!a) return false
  const x = new Uint8Array(a)
  return x.length === b.length && x.every((v, i) => v === b[i])
}

/** "Pixel 8", "iPhone", "Chrome on Linux" — editable before enabling. */
export function guessDeviceName(): string {
  const ua = navigator.userAgent
  if (ua.includes('iPhone')) return 'iPhone'
  if (ua.includes('iPad') || (ua.includes('Macintosh') && navigator.maxTouchPoints > 1)) return 'iPad'
  if (ua.includes('Android')) {
    // Chrome now reports the model as "K"; older browsers give the real one.
    const model = /Android [\d.]+; ([^;)]+)\)/u.exec(ua)?.[1]?.trim()
    return model && model !== 'K' ? model : 'Android phone'
  }
  const browser = ua.includes('Edg/')
    ? 'Edge'
    : ua.includes('Firefox/')
      ? 'Firefox'
      : ua.includes('Chrome/')
        ? 'Chrome'
        : ua.includes('Safari/')
          ? 'Safari'
          : 'Browser'
  const os = ua.includes('Windows')
    ? 'Windows'
    : ua.includes('Mac OS X')
      ? 'Mac'
      : ua.includes('CrOS')
        ? 'ChromeOS'
        : ua.includes('Linux')
          ? 'Linux'
          : ''
  return os ? `${browser} on ${os}` : browser
}

async function registration(): Promise<ServiceWorkerRegistration> {
  const reg = await getRegistration()
  if (!reg)
    throw new Error('The app is not fully installed in this browser yet. Reload the page and try again.')
  return reg
}

export async function currentSubscription(): Promise<PushSubscription | null> {
  if (pushSupport() !== 'ok') return null
  const reg = await getRegistration()
  return reg ? reg.pushManager.getSubscription() : null
}

/**
 * Must be called straight from a click handler: the permission request is
 * the first thing it does, before any network round trip.
 */
export async function enablePush(deviceName: string): Promise<PushSubscription> {
  const permission = await Notification.requestPermission()
  if (permission !== 'granted') {
    throw new Error(
      permission === 'denied'
        ? 'Notifications are blocked for this site. Allow them in the browser or system settings, then try again.'
        : 'Notifications were not allowed.',
    )
  }
  const reg = await registration()
  const { public_key } = await api.get<{ public_key: string }>('/api/push/key')
  const key = base64UrlToBytes(public_key)

  let subscription = await reg.pushManager.getSubscription()
  // Subscribed against a different server key (the server was reset): renew.
  if (subscription && !sameKey(subscription.options.applicationServerKey, key)) {
    await subscription.unsubscribe().catch(() => {})
    subscription = null
  }
  subscription ??= await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key })

  const name = deviceName.trim() || guessDeviceName()
  const { id } = await api.post<{ id: string }>('/api/push/subscribe', {
    subscription: subscription.toJSON(),
    device_name: name,
  })
  remember(id)
  // For the service worker, should the push service rotate the subscription.
  try {
    const cache = await caches.open(META_CACHE)
    await cache.put(
      META_DEVICE,
      new Response(JSON.stringify({ device_name: name }), {
        headers: { 'Content-Type': 'application/json' },
      }),
    )
  } catch {
    /* it falls back to a generic name */
  }
  return subscription
}

export async function disablePush(): Promise<void> {
  const subscription = await currentSubscription()
  if (subscription) {
    // Server first: if that fails the subscription still works, and the
    // switch should not claim otherwise.
    await api.post('/api/push/unsubscribe', { endpoint: subscription.endpoint })
    await subscription.unsubscribe().catch(() => {})
  }
  remember(null)
}

/** The device was removed from the list on this very device. */
export async function forgetThisDevice(): Promise<void> {
  const subscription = await currentSubscription()
  await subscription?.unsubscribe().catch(() => {})
  remember(null)
}
