import { useCallback, useEffect, useState } from 'react'
import {
  Bell,
  BellOff,
  CheckCircle2,
  Link2,
  Loader2,
  Moon,
  Send,
  Share,
  Smartphone,
  SquarePlus,
  Timer,
  Trash2,
  Video,
} from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { Switch } from '@/components/ui/switch'
import { Field, NumberField, Row, Section, ToggleRow } from '@/components/SettingsParts'
import { SnoozeOptions, snoozeLabel } from '@/components/SnoozeControl'
import { api, ApiError, errorMessage } from '@/lib/api'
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
import { isSnoozed, useSnooze } from '@/lib/snooze'
import { formatRelativeTime, useNow } from '@/lib/time'
import type { Camera, PushDevice, PushTestResult, Settings } from '@/types'

interface Props {
  settings: Settings
  patch: (change: Partial<Settings>) => void
  cameras: Camera[]
}

/**
 * Settings → Notifications: this device's push subscription, the devices that
 * receive alerts, the rules (what, when, which cameras) and the other channels.
 * The rules are part of the sheet's shared Save; device actions apply at once.
 */
export default function NotificationSettings({ settings, patch, cameras }: Props) {
  const [devices, setDevices] = useState<PushDevice[] | null>(null)
  const [devicesSupported, setDevicesSupported] = useState(true)
  const [devicesError, setDevicesError] = useState<string | null>(null)

  const loadDevices = useCallback(async () => {
    try {
      setDevices(await api.get<PushDevice[]>('/api/push/devices'))
      setDevicesError(null)
    } catch (err) {
      // An older backend has no push at all: no list, no error.
      if (err instanceof ApiError && err.status === 404) setDevicesSupported(false)
      else setDevicesError(errorMessage(err, 'Could not load the devices'))
    }
  }, [])

  useEffect(() => {
    loadDevices()
  }, [loadDevices])

  const hasRules = settings.notify_on_person !== undefined
  // Quiet hours are wall-clock times: set here, they mean this device's zone.
  // Sent only to a server that knows the key (it returns it).
  const browserZone = Intl.DateTimeFormat().resolvedOptions().timeZone
  const tzSupported = settings.quiet_hours_tz !== undefined
  const patchQuiet = (change: Partial<Settings>) =>
    patch(tzSupported ? { ...change, quiet_hours_tz: browserZone } : change)
  const muted = settings.notify_muted_cameras ?? []
  const cameraIds = cameras.filter(c => c.device_id)

  return (
    <>
      {devicesSupported && (
        <Section
          icon={Smartphone}
          title="Notifications on this device"
          description="Alerts on this phone or computer, even with openring closed."
        >
          <ThisDevice dashboardUrl={settings.dashboard_url ?? ''} onChanged={loadDevices} />
          <DeviceList devices={devices} error={devicesError} onChanged={loadDevices} />
        </Section>
      )}

      <Section icon={Bell} title="Alert me about">
        <ToggleRow
          title="Doorbell"
          description="Someone rang"
          checked={settings.notify_on_ding}
          onChange={v => patch({ notify_on_ding: v })}
        />
        {settings.notify_on_person !== undefined && (
          <ToggleRow
            title="People"
            description="Motion where a person was detected"
            checked={settings.notify_on_person}
            onChange={v => patch({ notify_on_person: v })}
          />
        )}
        <ToggleRow
          title={hasRules ? 'Other motion' : 'Motion'}
          description={hasRules ? 'Cars, animals, trees — anything that moved' : undefined}
          checked={settings.notify_on_motion}
          onChange={v => patch({ notify_on_motion: v })}
        />
        {settings.notify_motion_cooldown !== undefined && (
          <Row
            title="Motion cooldown"
            description="Per camera, between motion alerts. 0 = none."
            htmlFor="n-cooldown"
          >
            <NumberField
              id="n-cooldown"
              min={0}
              max={240}
              suffix="min"
              value={settings.notify_motion_cooldown}
              onChange={e => patch({ notify_motion_cooldown: Math.max(0, parseInt(e.target.value) || 0) })}
            />
          </Row>
        )}
        <ToggleRow
          title="Low battery"
          description="When a battery drops below the threshold"
          checked={settings.notify_on_low_battery}
          onChange={v => patch({ notify_on_low_battery: v })}
        />
        {settings.notify_on_low_battery && (
          <Row title="Threshold" htmlFor="n-threshold" inset>
            <NumberField
              id="n-threshold"
              min={1}
              max={100}
              suffix="%"
              value={settings.low_battery_threshold}
              onChange={e => patch({ low_battery_threshold: parseInt(e.target.value) || 20 })}
            />
          </Row>
        )}
        <ToggleRow
          title="Camera offline"
          description="When a device loses its connection"
          checked={settings.notify_on_connection_lost}
          onChange={v => patch({ notify_on_connection_lost: v })}
        />
      </Section>

      {settings.quiet_hours_enabled !== undefined && (
        <Section
          icon={Moon}
          title="Quiet hours"
          description="No alerts overnight — except, if you like, the doorbell."
        >
          <ToggleRow
            title="Quiet hours"
            checked={!!settings.quiet_hours_enabled}
            onChange={v => patchQuiet({ quiet_hours_enabled: v })}
          />
          {settings.quiet_hours_enabled && (
            <>
              {/* One row: the zone line belongs to the times above it. */}
              <div>
                <div className="flex items-center gap-3 px-4 py-3">
                  <TimeField
                    id="n-quiet-from"
                    label="From"
                    value={settings.quiet_hours_start ?? '22:00'}
                    onChange={v => patchQuiet({ quiet_hours_start: v })}
                  />
                  <TimeField
                    id="n-quiet-to"
                    label="To"
                    value={settings.quiet_hours_end ?? '07:00'}
                    onChange={v => patchQuiet({ quiet_hours_end: v })}
                  />
                </div>
                {tzSupported && (
                  <QuietHoursZone
                    stored={settings.quiet_hours_tz ?? ''}
                    browserZone={browserZone}
                    onUseBrowser={() => patch({ quiet_hours_tz: browserZone })}
                  />
                )}
              </div>
              <ToggleRow
                title="Doorbell still rings through"
                description="A ring is never silenced by quiet hours"
                checked={settings.quiet_hours_allow_ding ?? true}
                onChange={v => patchQuiet({ quiet_hours_allow_ding: v })}
              />
            </>
          )}
        </Section>
      )}

      {settings.notify_snooze_until !== undefined && <SnoozeSection />}

      {settings.notify_muted_cameras !== undefined && cameraIds.length > 0 && (
        <Section icon={Video} title="Cameras" description="Switch a camera off to never get alerts from it.">
          {cameraIds.map(camera => {
            const id = camera.device_id!
            const on = !muted.includes(id)
            return (
              <div key={id} className="flex min-h-[56px] items-center justify-between gap-4 px-4 py-2.5">
                <div className="min-w-0">
                  <p className="truncate text-[15px]">{camera.name}</p>
                  <p className="text-[13px] text-muted-foreground">{on ? 'Alerts on' : 'Muted'}</p>
                </div>
                <Switch
                  aria-label={`Alerts from ${camera.name}`}
                  checked={on}
                  onCheckedChange={v =>
                    patch({
                      notify_muted_cameras: v
                        ? muted.filter(m => m !== id)
                        : [...muted.filter(m => m !== id), id],
                    })
                  }
                />
              </div>
            )
          })}
        </Section>
      )}

      <OtherChannels settings={settings} patch={patch} />
    </>
  )
}

// ── This device ──────────────────────────────────────────────────────────────

function ThisDevice({ dashboardUrl, onChanged }: { dashboardUrl: string; onChanged: () => void }) {
  const support = pushSupport()
  // undefined = still checking
  const [subscription, setSubscription] = useState<PushSubscription | null | undefined>(undefined)
  const [workerReady, setWorkerReady] = useState(true)
  const [deviceName, setDeviceName] = useState(guessDeviceName)
  const [busy, setBusy] = useState<'enable' | 'disable' | 'test' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [message, setMessage] = useState<string | null>(null)

  useEffect(() => {
    if (support !== 'ok') {
      setSubscription(null)
      return
    }
    let cancelled = false
    getRegistration().then(reg => {
      if (!cancelled) setWorkerReady(!!reg)
    })
    currentSubscription()
      .then(sub => {
        if (!cancelled) setSubscription(sub)
      })
      .catch(() => {
        if (!cancelled) setSubscription(null)
      })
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
      if (result.failed && result.errors.length) throw new Error(result.errors.join('; '))
      return result.sent
        ? `Test sent${result.sent > 1 ? ` to ${result.sent} devices` : ''} — it should arrive in a moment.`
        : 'No device to send to.'
    })

  if (support === 'insecure') {
    const secure = dashboardUrl.startsWith('https://') ? dashboardUrl : null
    return (
      <Notice>
        Push notifications need openring's secure{' '}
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
          The app's background worker is not running yet. Reload the page, then try again.
        </p>
      )}
      {denied && !on && (
        <p className="rounded-lg bg-warning/10 px-3 py-2 text-[13px] text-warning">
          Notifications are blocked for this site. Allow them in the browser's site settings (or the phone's
          app settings), then come back.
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
            onClick={test}
          >
            {busy === 'test' ? <Loader2 className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}
            Send test
          </Button>
          <Button
            variant="outline"
            className="h-11 flex-1 rounded-xl"
            disabled={busy !== null}
            onClick={disable}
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
          onClick={enable}
        >
          {busy === 'enable' ? <Loader2 className="h-4 w-4 animate-spin" /> : <Bell className="h-4 w-4" />}
          Enable on this device
        </Button>
      )}

      {message && (
        <p
          role="status"
          className="flex items-center gap-2 rounded-lg bg-success/10 px-3 py-2 text-[13px] text-success"
        >
          <CheckCircle2 className="h-4 w-4 shrink-0" /> {message}
        </p>
      )}
      {error && (
        <p role="alert" className="rounded-lg bg-destructive/10 px-3 py-2 text-[13px] text-destructive">
          {error}
        </p>
      )}
    </div>
  )
}

function DeviceList({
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
  if (!devices.length) {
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
            onClick={() => remove(device)}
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

// ── Snooze, other channels ───────────────────────────────────────────────────

function SnoozeSection() {
  const { until } = useSnooze()
  const now = useNow()
  const active = isSnoozed(until, now)
  return (
    <Section icon={Timer} title="Snooze" description="Pause every alert for a while, the doorbell included.">
      <div className="flex items-center justify-between gap-3 px-4 py-3.5">
        <span className="text-[15px]">{active ? `Snoozed ${snoozeLabel(until)}` : 'Alerts are on'}</span>
        <Badge variant={active ? 'warning' : 'success'}>{active ? 'Snoozed' : 'On'}</Badge>
      </div>
      <SnoozeOptions className="p-1.5" />
    </Section>
  )
}

function OtherChannels({ settings, patch }: Pick<Props, 'settings' | 'patch'>) {
  const [testing, setTesting] = useState(false)
  const [testResult, setTestResult] = useState<{ ok: boolean; detail: string } | null>(null)

  async function testNotification() {
    setTesting(true)
    setTestResult(null)
    try {
      setTestResult(
        await api.post<{ ok: boolean; detail: string }>('/api/setup/test-notification', {
          notify_url: settings.notify_url ?? '',
        }),
      )
    } catch (e) {
      setTestResult({ ok: false, detail: errorMessage(e, 'Failed') })
    } finally {
      setTesting(false)
    }
  }

  return (
    <Section icon={Link2} title="Links and other services">
      {settings.dashboard_url !== undefined && (
        <div className="space-y-2 p-4">
          <Field
            id="n-dashboard-url"
            label="Dashboard address"
            hint="Where a tap on an ntfy or Gotify alert opens — your Tailscale https:// address."
          >
            <Input
              id="n-dashboard-url"
              type="url"
              inputMode="url"
              className="h-11"
              placeholder="https://ringoff.tail1234.ts.net"
              value={settings.dashboard_url}
              onChange={e => patch({ dashboard_url: e.target.value })}
            />
          </Field>
          {settings.dashboard_url !== location.origin && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="h-11 w-full rounded-xl"
              onClick={() => patch({ dashboard_url: location.origin })}
            >
              Use this address ({location.host})
            </Button>
          )}
        </div>
      )}
      <div className="space-y-2 p-4">
        <Field
          id="n-notify-url"
          label="ntfy or Gotify URL"
          hint="Optional, alongside or instead of the notifications above."
        >
          <Input
            id="n-notify-url"
            type="url"
            inputMode="url"
            placeholder="https://ntfy.sh/your-topic"
            className="h-11"
            value={settings.notify_url}
            onChange={e => {
              patch({ notify_url: e.target.value })
              setTestResult(null)
            }}
          />
        </Field>
        <p className="text-xs leading-relaxed text-muted-foreground">
          ntfy: <code className="text-foreground">https://ntfy.sh/topic</code> · Gotify:{' '}
          <code className="break-all text-foreground">https://host/message?token=…</code>
        </p>
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="h-11 w-full rounded-xl"
          disabled={testing || !settings.notify_url}
          onClick={testNotification}
        >
          {testing ? <Loader2 className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}
          Send a test to this URL
        </Button>
        {testResult && (
          <p
            role="status"
            className={`rounded-lg px-3 py-2 text-xs ${
              testResult.ok ? 'bg-success/10 text-success' : 'bg-destructive/10 text-destructive'
            }`}
          >
            {testResult.ok ? 'Sent — check your device.' : testResult.detail}
          </p>
        )}
      </div>
    </Section>
  )
}

// ── Small parts ──────────────────────────────────────────────────────────────

/**
 * Which clock the quiet hours follow. Saved from another device (or before
 * zones were stored) it can differ from this one's — say so, and offer to switch.
 */
function QuietHoursZone({
  stored,
  browserZone,
  onUseBrowser,
}: {
  stored: string
  browserZone: string
  onUseBrowser: () => void
}) {
  if (stored === browserZone) {
    return <p className="-mt-1 px-4 pb-3 text-xs text-muted-foreground">Times in {browserZone}</p>
  }
  return (
    <div className="-mt-1 flex flex-wrap items-center justify-between gap-x-3 gap-y-1 px-4 pb-3">
      <p className="text-xs text-muted-foreground">
        {stored ? (
          <>
            Saved for <span className="font-medium text-foreground">{stored}</span>
          </>
        ) : (
          "Times in the server's local time"
        )}
      </p>
      <button
        type="button"
        onClick={onUseBrowser}
        className="-my-2 min-h-[44px] rounded-full px-2 text-xs font-medium text-primary hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        Use {browserZone}
      </button>
    </div>
  )
}

function TimeField({
  id,
  label,
  value,
  onChange,
}: {
  id: string
  label: string
  value: string
  onChange: (value: string) => void
}) {
  return (
    <label htmlFor={id} className="flex flex-1 flex-col gap-1.5">
      <span className="text-[13px] text-muted-foreground">{label}</span>
      <Input
        id={id}
        type="time"
        className="h-11 tabular-nums"
        value={value}
        onChange={e => onChange(e.target.value)}
      />
    </label>
  )
}

function Notice({ children }: { children: React.ReactNode }) {
  return <div className="p-4 text-[13px] leading-relaxed text-muted-foreground">{children}</div>
}

/** iOS has no install prompt: it has to be done by hand from the Share menu. */
export function IosInstallGuide({ reason }: { reason: 'push' | 'install' }) {
  return (
    <div className="space-y-3 p-4 text-[13px] leading-relaxed text-muted-foreground">
      <p>
        {reason === 'push'
          ? 'On iPhone and iPad, notifications only reach openring once it is on your Home Screen (iOS 16.4 or later).'
          : 'Add openring to your Home Screen to open it like an app, full screen.'}
      </p>
      <ol className="space-y-2">
        <li className="flex items-center gap-3">
          <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-muted">
            <Share className="h-4 w-4 text-primary" />
          </span>
          <span>
            Tap <span className="font-medium text-foreground">Share</span> in Safari's toolbar
          </span>
        </li>
        <li className="flex items-center gap-3">
          <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-muted">
            <SquarePlus className="h-4 w-4 text-primary" />
          </span>
          <span>
            Choose <span className="font-medium text-foreground">Add to Home Screen</span>
          </span>
        </li>
        <li className="flex items-center gap-3">
          <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-muted">
            <Smartphone className="h-4 w-4 text-primary" />
          </span>
          <span>Open openring from the Home Screen{reason === 'push' ? ' and come back here' : ''}</span>
        </li>
      </ol>
    </div>
  )
}
