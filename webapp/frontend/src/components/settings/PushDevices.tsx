import { useEffect, useState, type ReactNode } from 'react'
import { Bell, BellOff, CheckCircle2, Loader2, Send, Trash2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { Field } from '@/components/SettingsParts'
import { IosInstallGuide } from '@/components/settings/IosInstallGuide'
import { api, errorMessage } from '@/lib/api'
import {
  currentSubscription,
  disablePush,
  enablePush,
  forgetThisDevice,
  guessDeviceName,
  pushSupport,
  thisDeviceId,
} from '@/lib/push'
import { getRegistration } from '@/lib/pwa'
import { formatRelativeTime, useNow } from '@/lib/time'
import type { EffectCleanup } from '@/lib/utils'
import type { PushDevice, PushTestResult } from '@/types'

/**
 * Settings → Notifications, the push part: this device's subscription and the
 * list of devices that receive alerts. Device actions apply at once, outside
 * the sheet's shared Save.
 */

// ── This device ──────────────────────────────────────────────────────────────

export function ThisDevice({ dashboardUrl, onChanged }: { dashboardUrl: string; onChanged: () => void }) {
  const support = pushSupport()
  // undefined = still checking. Nothing to check without push support (and
  // then this component shows a notice instead of anything that uses it).
  const [subscription, setSubscription] = useState<PushSubscription | null | undefined>(() =>
    support === 'ok' ? undefined : null,
  )
  const [workerReady, setWorkerReady] = useState(true)
  const [deviceName, setDeviceName] = useState(guessDeviceName)
  const [busy, setBusy] = useState<'enable' | 'disable' | 'test' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [message, setMessage] = useState<string | null>(null)

  useEffect((): EffectCleanup => {
    if (support !== 'ok') return undefined
    let cancelled = false
    // Both at once, as before: neither waits for the other.
    const checkWorker = async () => {
      const reg = await getRegistration()
      if (!cancelled) setWorkerReady(!!reg)
    }
    const checkSubscription = async () => {
      try {
        const sub = await currentSubscription()
        if (!cancelled) setSubscription(sub)
      } catch {
        if (!cancelled) setSubscription(null)
      }
    }
    void checkWorker()
    void checkSubscription()
    return () => {
      cancelled = true
    }
  }, [support])

  async function run(kind: 'enable' | 'disable' | 'test', action: () => Promise<string | void>) {
    setBusy(kind)
    setError(null)
    setMessage(null)
    try {
      const note = await action()
      if (note) setMessage(note)
    } catch (err) {
      setError(errorMessage(err, 'Something went wrong'))
    } finally {
      setBusy(null)
    }
  }

  const enable = () =>
    run('enable', async () => {
      // enablePush asks for permission first thing — still inside this tap.
      setSubscription(await enablePush(deviceName))
      onChanged()
      return 'Notifications are on for this device.'
    })
  const disable = () =>
    run('disable', async () => {
      await disablePush()
      setSubscription(null)
      onChanged()
    })
  const test = () =>
    run('test', async () => {
      const result = await api.post<PushTestResult>('/api/push/test', {
        endpoint: subscription?.endpoint ?? null,
      })
      onChanged()
      if (result.failed && result.errors.length > 0) throw new Error(result.errors.join('; '))
      return result.sent
        ? `Test sent${result.sent > 1 ? ` to ${result.sent} devices` : ''} — it should arrive in a moment.`
        : 'No device to send to.'
    })

  if (support === 'insecure') {
    const secure = dashboardUrl.startsWith('https://') ? dashboardUrl : null
    return (
      <Notice>
        Push notifications need openring&apos;s secure{' '}
        <span className="font-medium text-foreground">https://</span> address (your Tailscale name). This page
        was opened over plain http ({location.host}), where browsers do not allow them.
        {secure && (
          <a
            href={secure}
            className="mt-3 flex h-11 items-center justify-center rounded-xl bg-primary px-4 font-medium text-primary-foreground"
          >
            Open the secure address
          </a>
        )}
      </Notice>
    )
  }
  if (support === 'ios-install') return <IosInstallGuide reason="push" />
  if (support === 'unsupported') {
    return (
      <Notice>
        This browser cannot receive push notifications. ntfy or Gotify (below) work on any phone.
      </Notice>
    )
  }

  const denied = typeof Notification !== 'undefined' && Notification.permission === 'denied'
  const on = !!subscription

  return (
    <div className="space-y-3 p-4">
      <div className="flex items-center justify-between gap-3">
        <p className="text-[15px]">This device</p>
        {subscription === undefined ? (
          <Loader2 className="h-4 w-4 animate-spin text-muted-foreground" />
        ) : (
          <Badge variant={on ? 'success' : 'muted'}>{on ? 'On' : 'Off'}</Badge>
        )}
      </div>

      {!workerReady && (
        <p className="text-[13px] text-muted-foreground">
          The app&apos;s background worker is not running yet. Reload the page, then try again.
        </p>
      )}
      {denied && !on && (
        <p className="rounded-lg bg-warning/10 px-3 py-2 text-[13px] text-warning">
          Notifications are blocked for this site. Allow them in the browser&apos;s site settings (or the
          phone&apos;s app settings), then come back.
        </p>
      )}

      {!on && subscription !== undefined && (
        <Field id="n-device-name" label="Device name" hint="How this device appears in the list below.">
          <Input
            id="n-device-name"
            className="h-11"
            value={deviceName}
            maxLength={60}
            onChange={e => setDeviceName(e.target.value)}
          />
        </Field>
      )}

      {on ? (
        <div className="flex gap-2">
          <Button
            variant="outline"
            className="h-11 flex-1 rounded-xl"
            disabled={busy !== null}
            onClick={() => {
              void test()
            }}
          >
            {busy === 'test' ? <Loader2 className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}
            Send test
          </Button>
          <Button
            variant="outline"
            className="h-11 flex-1 rounded-xl"
            disabled={busy !== null}
            onClick={() => {
              void disable()
            }}
          >
            {busy === 'disable' ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <BellOff className="h-4 w-4" />
            )}
            Disable on this device
          </Button>
        </div>
      ) : (
        <Button
          className="h-11 w-full rounded-xl"
          disabled={busy !== null || subscription === undefined || denied}
          onClick={() => {
            void enable()
          }}
        >
          {busy === 'enable' ? <Loader2 className="h-4 w-4 animate-spin" /> : <Bell className="h-4 w-4" />}
          Enable on this device
        </Button>
      )}

      {message && (
        <output className="flex items-center gap-2 rounded-lg bg-success/10 px-3 py-2 text-[13px] text-success">
          <CheckCircle2 className="h-4 w-4 shrink-0" /> {message}
        </output>
      )}
      {error && (
        <p role="alert" className="rounded-lg bg-destructive/10 px-3 py-2 text-[13px] text-destructive">
          {error}
        </p>
      )}
    </div>
  )
}

export function DeviceList({
  devices,
  error,
  onChanged,
}: {
  devices: PushDevice[] | null
  error: string | null
  onChanged: () => void
}) {
  const now = useNow()
  const mine = thisDeviceId()
  const [removing, setRemoving] = useState<string | null>(null)
  const [removeError, setRemoveError] = useState<string | null>(null)

  async function remove(device: PushDevice) {
    setRemoving(device.id)
    setRemoveError(null)
    try {
      await api.delete(`/api/push/devices/${encodeURIComponent(device.id)}`)
      if (device.id === mine) await forgetThisDevice()
      onChanged()
    } catch (err) {
      setRemoveError(errorMessage(err, 'Could not remove the device'))
    } finally {
      setRemoving(null)
    }
  }

  if (error)
    return (
      <p className="px-4 py-3 text-[13px] text-destructive" role="alert">
        {error}
      </p>
    )
  if (!devices) {
    return (
      <p className="flex items-center gap-2 px-4 py-3 text-[13px] text-muted-foreground">
        <Loader2 className="h-3.5 w-3.5 animate-spin" /> Loading devices…
      </p>
    )
  }
  if (devices.length === 0) {
    return (
      <p className="px-4 py-3.5 text-[13px] text-muted-foreground">
        No device receives push notifications yet.
      </p>
    )
  }
  return (
    <>
      <p className="bg-muted/50 px-4 pb-1.5 pt-2.5 text-xs font-medium uppercase tracking-[0.06em] text-muted-foreground">
        Receiving alerts
      </p>
      {devices.map(device => (
        <div key={device.id} className="flex items-center gap-3 px-4 py-2.5">
          <div className="min-w-0 flex-1">
            <p className="flex items-center gap-2 text-[15px]">
              <span className="truncate">{device.device_name || 'Unnamed device'}</span>
              {device.id === mine && (
                <Badge variant="default" className="shrink-0">
                  This device
                </Badge>
              )}
            </p>
            <p className="truncate text-[13px] text-muted-foreground">
              {device.last_success
                ? `Last alert ${formatRelativeTime(device.last_success, now)}`
                : 'No alert delivered yet'}
              {device.endpoint_host && <> · {device.endpoint_host}</>}
            </p>
            {device.last_error && (
              <p className="truncate text-[13px] text-destructive" title={device.last_error}>
                {device.last_error}
              </p>
            )}
          </div>
          <Button
            size="icon"
            variant="ghost"
            className="h-11 w-11 shrink-0 rounded-full text-muted-foreground hover:text-destructive"
            aria-label={`Remove ${device.device_name || 'device'}`}
            title="Remove"
            disabled={removing === device.id}
            onClick={() => {
              void remove(device)
            }}
          >
            {removing === device.id ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <Trash2 className="h-4 w-4" />
            )}
          </Button>
        </div>
      ))}
      {removeError && (
        <p className="px-4 pb-3 text-[13px] text-destructive" role="alert">
          {removeError}
        </p>
      )}
    </>
  )
}

function Notice({ children }: { children: ReactNode }) {
  return <div className="p-4 text-[13px] leading-relaxed text-muted-foreground">{children}</div>
}
