import { useEffect, useMemo, useState, type ReactNode } from 'react'
import {
  Bell, CheckCircle2, Film, Home, Info, KeyRound, Loader2, Palette, RotateCcw, Send, Video,
} from 'lucide-react'
import { Sheet, SheetContent, SheetTitle } from '@/components/ui/sheet'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Switch } from '@/components/ui/switch'
import { Badge } from '@/components/ui/badge'
import CameraEditor from '@/components/CameraEditor'
import TalkSettings from '@/components/TalkSettings'
import { ThemeSegmented } from '@/components/ThemeToggle'
import { api, errorMessage } from '@/lib/api'
import { APP_AUTHOR, APP_REPO, APP_VERSION, APP_YEAR } from '@/version'
import type { Settings } from '@/types'

interface Props {
  open: boolean
  onOpenChange: (open: boolean) => void
  onCamerasChanged?: () => void
}

type Toggle = 'record_motion' | 'record_ding' | 'notify_on_motion' | 'notify_on_ding'
  | 'notify_on_low_battery' | 'notify_on_connection_lost'

/** Exactly what POST /api/settings receives; also what "unsaved changes" compares. */
function payload(settings: Settings, haUrl: string, haToken: string) {
  return {
    ha_url:                    haUrl,
    ha_token:                  haToken || undefined,
    record_motion:             settings.record_motion,
    record_ding:               settings.record_ding,
    record_duration:           settings.record_duration,
    retention_days:            settings.retention_days,
    notify_url:                settings.notify_url,
    notify_on_motion:          settings.notify_on_motion,
    notify_on_ding:            settings.notify_on_ding,
    notify_on_low_battery:     settings.notify_on_low_battery,
    low_battery_threshold:     settings.low_battery_threshold,
    notify_on_connection_lost: settings.notify_on_connection_lost,
    ha_entity_filter:          settings.ha_entity_filter,
  }
}

export default function SettingsSheet({ open, onOpenChange, onCamerasChanged }: Props) {
  const [settings, setSettings] = useState<Settings | null>(null)
  const [baseline, setBaseline] = useState('')
  const [haUrl, setHaUrl] = useState('')
  const [haToken, setHaToken] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [currentPassword, setCurrentPassword] = useState('')
  const [pwError, setPwError] = useState('')
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState('')
  const [pwSaving, setPwSaving] = useState(false)
  const [pwSaved, setPwSaved] = useState(false)
  const [testing, setTesting] = useState(false)
  const [testResult, setTestResult] = useState<{ ok: boolean; detail: string } | null>(null)

  useEffect(() => {
    if (!open) return
    let cancelled = false
    setError('')
    api.get<Settings>('/api/settings')
      .then(s => {
        if (cancelled) return
        setSettings(s)
        setHaUrl(s.ha_url)
        setHaToken('')
        setBaseline(JSON.stringify(payload(s, s.ha_url, '')))
      })
      // Without the settings, "Save" silently did nothing; say why.
      .catch(e => {
        if (!cancelled) setError(`Could not load the settings: ${errorMessage(e, 'unknown error')}`)
      })
    return () => { cancelled = true }
  }, [open])

  const dirty = useMemo(
    () => !!settings && JSON.stringify(payload(settings, haUrl, haToken)) !== baseline,
    [settings, haUrl, haToken, baseline])

  async function save() {
    if (!settings) return
    setSaving(true); setError(''); setSaved(false)
    try {
      const body = payload(settings, haUrl, haToken)
      await api.post('/api/settings', body)
      setHaToken('')
      setSettings(s => (s && haToken ? { ...s, ha_token_set: true } : s))
      setBaseline(JSON.stringify({ ...body, ha_token: undefined }))
      setSaved(true)
      setTimeout(() => setSaved(false), 2000)
    } catch (e) {
      setError(errorMessage(e, 'Save failed'))
    } finally {
      setSaving(false)
    }
  }

  async function rerunSetup() {
    if (!window.confirm('Run setup again? The dashboard is replaced by the setup steps until you finish them.')) return
    try {
      await api.post('/api/setup/reset', {})
      location.reload()   // App re-reads /api/setup/state and shows the wizard
    } catch (e) {
      setError(errorMessage(e, 'Could not restart setup'))
    }
  }

  async function savePassword() {
    setPwSaving(true); setPwError('')
    try {
      await api.post('/api/app/set-password', {
        password: newPassword,
        current_password: currentPassword,
      })
      setNewPassword(''); setCurrentPassword('')
      setPwSaved(true)
      setTimeout(() => setPwSaved(false), 2000)
      if (settings) setSettings({ ...settings, app_password_set: Boolean(newPassword) })
    } catch (e) {
      setPwError(errorMessage(e, 'Could not change the password'))
    } finally {
      setPwSaving(false)
    }
  }

  async function testNotification() {
    setTesting(true); setTestResult(null)
    try {
      setTestResult(await api.post<{ ok: boolean; detail: string }>(
        '/api/setup/test-notification', { notify_url: settings?.notify_url ?? '' }))
    } catch (e) {
      setTestResult({ ok: false, detail: errorMessage(e, 'Failed') })
    } finally {
      setTesting(false)
    }
  }

  const toggle = (key: Toggle, val: boolean) => setSettings(s => (s ? { ...s, [key]: val } : s))
  const number = (key: 'record_duration' | 'retention_days' | 'low_battery_threshold', fallback: number) =>
    (e: React.ChangeEvent<HTMLInputElement>) => {
      const value = parseInt(e.target.value)
      setSettings(s => (s ? { ...s, [key]: Number.isNaN(value) ? fallback : value } : s))
    }

  const loading = !settings && !error

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent aria-describedby={undefined}>
        <div className="shrink-0 border-b px-5 pb-3 pr-16 pt-[calc(0.75rem+env(safe-area-inset-top))]">
          <SheetTitle className="text-xl tracking-tight">Settings</SheetTitle>
        </div>

        <div className="flex-1 overflow-y-auto px-4 pb-6 pt-5 sm:px-5">
          <div className="space-y-7">

            <Section icon={Palette} title="Appearance">
              <div className="p-3"><ThemeSegmented /></div>
            </Section>

            <Section icon={Video} title="Cameras"
              description="Rename a camera or hide it from the dashboard. Applies immediately.">
              <div className="p-3">{open && <CameraEditor confirmInline onSaved={onCamerasChanged} />}</div>
            </Section>

            {loading && (
              <div className="flex items-center justify-center gap-2 py-6 text-sm text-muted-foreground" role="status">
                <Loader2 className="h-4 w-4 animate-spin" /> Loading settings…
              </div>
            )}

            {settings && (
              <>
                <Section icon={Film} title="Recording" description="Save a clip when something happens.">
                  <ToggleRow title="Motion" description="Record when motion is detected"
                    checked={settings.record_motion} onChange={v => toggle('record_motion', v)} />
                  <ToggleRow title="Doorbell" description="Record when someone rings"
                    checked={settings.record_ding} onChange={v => toggle('record_ding', v)} />
                  <Row title="Clip length" description="Seconds recorded after the event (10–300)" htmlFor="s-duration">
                    <NumberField id="s-duration" min={10} max={300} suffix="s"
                      value={settings.record_duration} onChange={number('record_duration', 60)} />
                  </Row>
                  <Row title="Keep clips for" description="Older clips are deleted. 0 keeps them forever." htmlFor="s-retention">
                    <NumberField id="s-retention" min={0} suffix="days"
                      value={settings.retention_days} onChange={number('retention_days', 0)} />
                  </Row>
                </Section>

                <Section icon={Bell} title="Notifications" description="Push alerts through ntfy.sh or Gotify.">
                  <div className="space-y-2 p-4">
                    <Label htmlFor="s-notify-url" className="text-foreground">Notification URL</Label>
                    <Input id="s-notify-url" type="url" inputMode="url" placeholder="https://ntfy.sh/your-topic"
                      className="h-11"
                      value={settings.notify_url}
                      onChange={e => { setSettings(s => (s ? { ...s, notify_url: e.target.value } : s)); setTestResult(null) }} />
                    <p className="text-xs leading-relaxed text-muted-foreground">
                      ntfy: <code className="text-foreground">https://ntfy.sh/topic</code> · Gotify: <code className="break-all text-foreground">https://host/message?token=…</code>
                    </p>
                    <Button type="button" variant="outline" size="sm" className="h-10 w-full rounded-xl"
                      disabled={testing || !settings.notify_url} onClick={testNotification}>
                      {testing ? <Loader2 className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}
                      Send a test
                    </Button>
                    {testResult && (
                      <p role="status" className={`rounded-lg px-3 py-2 text-xs ${
                        testResult.ok ? 'bg-success/10 text-success' : 'bg-destructive/10 text-destructive'}`}>
                        {testResult.ok ? 'Sent — check your device.' : testResult.detail}
                      </p>
                    )}
                  </div>
                  <ToggleRow title="Doorbell" checked={settings.notify_on_ding}
                    onChange={v => toggle('notify_on_ding', v)} />
                  <ToggleRow title="Motion" checked={settings.notify_on_motion}
                    onChange={v => toggle('notify_on_motion', v)} />
                  <ToggleRow title="Low battery" description="When a battery drops below the threshold"
                    checked={settings.notify_on_low_battery} onChange={v => toggle('notify_on_low_battery', v)} />
                  {settings.notify_on_low_battery && (
                    <Row title="Threshold" htmlFor="s-threshold" inset>
                      <NumberField id="s-threshold" min={1} max={100} suffix="%"
                        value={settings.low_battery_threshold} onChange={number('low_battery_threshold', 20)} />
                    </Row>
                  )}
                  <ToggleRow title="Connection lost" description="When a device goes offline"
                    checked={settings.notify_on_connection_lost} onChange={v => toggle('notify_on_connection_lost', v)} />
                </Section>

                <Section icon={Home} title="Home Assistant" description="Show your Ring entities next to the activity.">
                  <div className="space-y-4 p-4">
                    <Field id="s-ha-url" label="URL">
                      <Input id="s-ha-url" type="url" inputMode="url" placeholder="http://homeassistant.local:8123"
                        className="h-11" value={haUrl} onChange={e => setHaUrl(e.target.value)} />
                    </Field>
                    <Field id="s-ha-token" label="Long-lived access token"
                      hint="Home Assistant → Profile → Security → Long-lived access tokens">
                      <Input id="s-ha-token" type="password" autoComplete="off" className="h-11"
                        placeholder={settings.ha_token_set ? 'Saved — enter a new one to replace it' : 'Paste token here'}
                        value={haToken} onChange={e => setHaToken(e.target.value)} />
                    </Field>
                    <Field id="s-ha-filter" label="Entity filter"
                      hint="Comma-separated words matched against entity ids and names. Blank means “ring, doorbell”.">
                      <Input id="s-ha-filter" placeholder="ring, doorbell" className="h-11"
                        value={settings.ha_entity_filter}
                        onChange={e => setSettings(s => (s ? { ...s, ha_entity_filter: e.target.value } : s))} />
                    </Field>
                  </div>
                </Section>

                <Section icon={KeyRound} title="Dashboard password"
                  description="Anyone who can reach this server can otherwise watch your cameras.">
                  <div className="flex items-center justify-between gap-3 px-4 py-3.5">
                    <span className="text-[15px]">Protection</span>
                    <Badge variant={settings.app_password_set ? 'success' : 'warning'}>
                      {settings.app_password_set ? 'On' : 'Off'}
                    </Badge>
                  </div>
                  <div className="space-y-4 p-4">
                    {settings.app_password_set && (
                      <Field id="s-current-password" label="Current password">
                        <Input id="s-current-password" type="password" autoComplete="current-password" className="h-11"
                          placeholder="Required to change or remove it"
                          value={currentPassword} onChange={e => setCurrentPassword(e.target.value)} />
                      </Field>
                    )}
                    <Field id="s-new-password" label="New password"
                      hint={settings.app_password_set ? 'Leave blank to remove the password.' : undefined}>
                      <Input id="s-new-password" type="password" autoComplete="new-password" className="h-11"
                        placeholder={settings.app_password_set ? 'Blank removes it' : 'Choose a password'}
                        value={newPassword} onChange={e => setNewPassword(e.target.value)} />
                    </Field>
                    {pwError && (
                      <p role="alert" className="rounded-lg bg-destructive/10 px-3 py-2 text-sm text-destructive">{pwError}</p>
                    )}
                    <Button variant="outline" className="h-11 w-full rounded-xl" onClick={savePassword}
                      disabled={pwSaving || (settings.app_password_set && !currentPassword)
                        || (!settings.app_password_set && !newPassword)}>
                      {pwSaving && <Loader2 className="h-4 w-4 animate-spin" />}
                      {pwSaved && <CheckCircle2 className="h-4 w-4 text-success" />}
                      {pwSaved ? 'Saved' : settings.app_password_set
                        ? newPassword ? 'Change password' : 'Remove password'
                        : 'Set password'}
                    </Button>
                  </div>
                </Section>
              </>
            )}

            <TalkSettings onChanged={onCamerasChanged} />

            <Section icon={RotateCcw} title="Ring account">
              <div className="flex items-center justify-between gap-3 px-4 py-3.5">
                <div className="min-w-0">
                  <p className="text-[15px]">Connected</p>
                  <p className="text-[13px] text-muted-foreground">Token stored for ring-mqtt</p>
                </div>
                <Badge variant="success">Active</Badge>
              </div>
              <div className="p-3">
                <Button variant="outline" className="h-11 w-full rounded-xl" onClick={rerunSetup}>
                  Run setup again
                </Button>
                <p className="mt-2 px-1 text-xs text-muted-foreground">
                  Re-checks your services, lets you sign in to Ring again, and re-scans for devices.
                </p>
              </div>
            </Section>

            <Section icon={Info} title="About">
              <div className="px-4 py-3.5 text-[13px] text-muted-foreground">
                <p><span className="font-medium text-foreground">Ring Off {APP_VERSION}</span> · © {APP_YEAR} {APP_AUTHOR}</p>
                <p className="mt-1">Powered by ring-mqtt, go2rtc, FastAPI and React.</p>
                <a href={APP_REPO} target="_blank" rel="noopener noreferrer"
                  className="mt-2 inline-block font-medium text-primary underline-offset-4 hover:underline">
                  Source on GitHub
                </a>
              </div>
            </Section>
          </div>
        </div>

        {/* Save bar: the settings above share one save. Always in reach of a
            thumb, and it says when there is something to save. */}
        {settings && (
          <div className="shrink-0 border-t bg-background/95 px-4 pb-[calc(0.75rem+env(safe-area-inset-bottom))] pt-3 sm:px-5">
            {error && (
              <p role="alert" className="mb-2 rounded-lg bg-destructive/10 px-3 py-2 text-sm text-destructive">{error}</p>
            )}
            <div className="flex items-center gap-3">
              <p className="flex-1 text-[13px] text-muted-foreground" role="status">
                {saved ? 'All changes saved.' : dirty ? 'You have unsaved changes.' : 'Cameras and password save on their own.'}
              </p>
              <Button className="h-11 rounded-xl px-6" variant={dirty || saving ? 'default' : 'secondary'}
                onClick={save} disabled={saving || !dirty}>
                {saving && <Loader2 className="h-4 w-4 animate-spin" />}
                {saved && <CheckCircle2 className="h-4 w-4" />}
                {saved ? 'Saved' : saving ? 'Saving…' : 'Save'}
              </Button>
            </div>
          </div>
        )}
        {!settings && error && (
          <p role="alert" className="m-4 rounded-lg bg-destructive/10 px-3 py-2 text-sm text-destructive">{error}</p>
        )}
      </SheetContent>
    </Sheet>
  )
}

function Section({ icon: Icon, title, description, children }: {
  icon: typeof Bell
  title: string
  description?: string
  children: ReactNode
}) {
  return (
    <section aria-label={title}>
      <div className="mb-2 flex items-center gap-2 px-1">
        <Icon className="h-4 w-4 text-primary" aria-hidden />
        <h3 className="text-[13px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">{title}</h3>
      </div>
      {description && <p className="-mt-1 mb-2 px-1 text-[13px] text-muted-foreground">{description}</p>}
      <div className="divide-y overflow-hidden rounded-2xl border bg-card shadow-card">{children}</div>
    </section>
  )
}

function Row({ title, description, htmlFor, inset = false, children }: {
  title: string
  description?: string
  htmlFor?: string
  inset?: boolean
  children: ReactNode
}) {
  return (
    <div className={`flex min-h-[56px] items-center justify-between gap-4 py-2.5 pr-4 ${inset ? 'pl-8' : 'pl-4'}`}>
      <label htmlFor={htmlFor} className="min-w-0">
        <span className="block text-[15px]">{title}</span>
        {description && <span className="block text-[13px] text-muted-foreground">{description}</span>}
      </label>
      {children}
    </div>
  )
}

function ToggleRow({ title, description, checked, onChange }: {
  title: string
  description?: string
  checked: boolean
  onChange: (value: boolean) => void
}) {
  return (
    <div className="flex min-h-[56px] items-center justify-between gap-4 px-4 py-2.5">
      <div className="min-w-0">
        <p className="text-[15px]">{title}</p>
        {description && <p className="text-[13px] text-muted-foreground">{description}</p>}
      </div>
      <Switch aria-label={description ? `${title}: ${description}` : title} checked={checked} onCheckedChange={onChange} />
    </div>
  )
}

function NumberField({ id, value, min, max, suffix, onChange }: {
  id: string
  value: number
  min?: number
  max?: number
  suffix: string
  onChange: (e: React.ChangeEvent<HTMLInputElement>) => void
}) {
  return (
    <div className="flex shrink-0 items-center gap-2">
      <Input id={id} type="number" inputMode="numeric" min={min} max={max}
        className="h-10 w-20 text-right tabular-nums" value={value} onChange={onChange} />
      <span className="w-9 text-[13px] text-muted-foreground">{suffix}</span>
    </div>
  )
}

function Field({ id, label, hint, children }: { id: string; label: string; hint?: string; children: ReactNode }) {
  return (
    <div className="space-y-2">
      <Label htmlFor={id} className="text-foreground">{label}</Label>
      {children}
      {hint && <p className="text-xs leading-relaxed text-muted-foreground">{hint}</p>}
    </div>
  )
}
