import DebugSettings from '@/components/settings/DebugSettings'
import { useEffect, useMemo, useState } from 'react'
import {
  CheckCircle2,
  ChevronLeft,
  Download,
  Film,
  Info,
  KeyRound,
  Loader2,
  Palette,
  RotateCcw,
  Smartphone,
  Video,
} from 'lucide-react'
import { Sheet, SheetClose, SheetContent, SheetTitle } from '@/components/ui/sheet'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import CameraEditor from '@/components/CameraEditor'
import NotificationSettings, { IosInstallGuide } from '@/components/NotificationSettings'
import { Field, NumberField, Row, Section, ToggleRow } from '@/components/SettingsParts'
import LiveSettings from '@/components/LiveSettings'
import FaceSettings from '@/components/settings/FaceSettings'
import { useCannedReplies } from '@/hooks/useCannedReplies'
import CannedRepliesSettings from '@/components/settings/CannedRepliesSettings'
import { ThemeSegmented } from '@/components/ThemeToggle'
import { useLatest } from '@/hooks/useLatest'
import { api, errorMessage } from '@/lib/api'
import { isIos, isStandalone, promptInstall, usePwa } from '@/lib/pwa'
import { seedSnooze } from '@/lib/snooze'
import { parseLeadingInt, type EffectCleanup } from '@/lib/utils'
import { APP_AUTHOR, APP_NAME, APP_REPO, APP_VERSION, APP_YEAR } from '@/version'
import type { Camera, Settings } from '@/types'

interface Props {
  open: boolean
  onOpenChange: (open: boolean) => void
  onCamerasChanged?: () => void
  /** After a save: what was saved (the dashboard follows live_autostart). */
  onSaved?: (saved: Partial<Settings>) => void
  /** For the per-camera mute switches. */
  cameras?: Camera[]
}

// Notification rules from the push contract. Posted back only when the server
// sent them, so an older backend is not handed keys it does not know.
const OPTIONAL_KEYS = [
  'notify_on_person',
  'notify_motion_cooldown',
  'quiet_hours_enabled',
  'quiet_hours_start',
  'quiet_hours_end',
  'quiet_hours_allow_ding',
  'quiet_hours_tz',
  'notify_muted_cameras',
  'dashboard_url',
] as const

type Toggle =
  | 'record_motion'
  | 'record_ding'
  | 'notify_on_motion'
  | 'notify_on_ding'
  | 'notify_on_low_battery'
  | 'notify_on_connection_lost'

/** Exactly what POST /api/settings receives; also what "unsaved changes" compares. */
function payload(settings: Settings) {
  return {
    record_motion: settings.record_motion,
    record_ding: settings.record_ding,
    record_duration: settings.record_duration,
    retention_days: settings.retention_days,
    notify_url: settings.notify_url,
    notify_on_motion: settings.notify_on_motion,
    notify_on_ding: settings.notify_on_ding,
    notify_on_low_battery: settings.notify_on_low_battery,
    low_battery_threshold: settings.low_battery_threshold,
    notify_on_connection_lost: settings.notify_on_connection_lost,
    ...Object.fromEntries(
      OPTIONAL_KEYS.filter(key => settings[key] !== undefined).map(key => [key, settings[key]]),
    ),
  }
}

// A stable default: a fresh [] per render would be a new prop value every time.
const NO_CAMERAS: Camera[] = []

export default function SettingsSheet({
  open,
  onOpenChange,
  onCamerasChanged,
  onSaved,
  cameras = NO_CAMERAS,
}: Props) {
  const [settings, setSettings] = useState<Settings | null>(null)
  const [baseline, setBaseline] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [currentPassword, setCurrentPassword] = useState('')
  const [pwError, setPwError] = useState('')
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState('')
  const [pwSaving, setPwSaving] = useState(false)
  const [pwSaved, setPwSaved] = useState(false)

  const dirty = useMemo(
    () => !!settings && JSON.stringify(payload(settings)) !== baseline,
    [settings, baseline],
  )
  // Closing (Back, X, Escape) keeps unsaved edits for the next opening
  // instead of throwing them away unasked; the bar still says they are unsaved.
  const dirtyRef = useLatest(dirty)

  useEffect((): EffectCleanup => {
    if (!open || dirtyRef.current) return undefined
    let cancelled = false
    setError('')
    const load = async () => {
      try {
        const s = await api.get<Settings>('/api/settings')
        if (cancelled) return
        setSettings(s)
        setBaseline(JSON.stringify(payload(s)))
        seedSnooze(s)
      } catch (e) {
        // Without the settings, "Save" silently did nothing; say why.
        if (!cancelled) setError(`Could not load the settings: ${errorMessage(e, 'unknown error')}`)
      }
    }
    void load()
    return () => {
      cancelled = true
    }
  }, [open, dirtyRef])

  async function save() {
    if (!settings) return
    setSaving(true)
    setError('')
    setSaved(false)
    try {
      const body = payload(settings)
      await api.post('/api/settings', body)
      onSaved?.(body)
      setBaseline(JSON.stringify(body))
      setSaved(true)
      setTimeout(() => setSaved(false), 2000)
    } catch (e) {
      setError(errorMessage(e, 'Save failed'))
    } finally {
      setSaving(false)
    }
  }

  async function rerunSetup() {
    if (
      !window.confirm(
        'Run setup again? This is harmless: your dashboard password and Ring sign-in are kept. The dashboard is replaced by the setup steps until you finish them.',
      )
    )
      return
    try {
      await api.post('/api/setup/reset', {})
      location.reload() // App re-reads /api/setup/state and shows the wizard
    } catch (e) {
      setError(errorMessage(e, 'Could not restart setup'))
    }
  }

  async function savePassword() {
    setPwSaving(true)
    setPwError('')
    try {
      await api.post('/api/app/set-password', {
        password: newPassword,
        current_password: currentPassword,
      })
      setNewPassword('')
      setCurrentPassword('')
      setPwSaved(true)
      setTimeout(() => setPwSaved(false), 2000)
      if (settings) setSettings({ ...settings, app_password_set: Boolean(newPassword) })
    } catch (e) {
      setPwError(errorMessage(e, 'Could not change the password'))
    } finally {
      setPwSaving(false)
    }
  }

  const toggle = (key: Toggle, val: boolean) => setSettings(s => (s ? { ...s, [key]: val } : s))
  const number =
    (key: 'record_duration' | 'retention_days' | 'low_battery_threshold', fallback: number) =>
    (e: React.ChangeEvent<HTMLInputElement>) => {
      const value = parseLeadingInt(e.target.value)
      setSettings(s => (s ? { ...s, [key]: Number.isNaN(value) ? fallback : value } : s))
    }

  const loading = !settings && !error

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent aria-describedby={undefined}>
        <div className="shrink-0 border-b px-5 pb-3 pr-16 pt-[calc(0.75rem+var(--safe-top))]">
          <SheetTitle className="text-xl tracking-tight">Settings</SheetTitle>
        </div>

        <div className="flex-1 overflow-y-auto overscroll-contain px-4 pb-6 pt-5 sm:px-5">
          <div className="space-y-7">
            <InstallSection />

            <Section icon={Palette} title="Appearance">
              <div className="p-3">
                <ThemeSegmented />
              </div>
            </Section>

            <Section
              icon={Video}
              title="Cameras"
              description="Rename a camera or hide it from the dashboard. Applies immediately."
            >
              <div className="p-3">{open && <CameraEditor confirmInline onSaved={onCamerasChanged} />}</div>
            </Section>

            <LiveSettings onChanged={onCamerasChanged}>
              {settings?.live_autostart !== undefined && (
                <ToggleRow
                  title="Start live view automatically"
                  description="When the dashboard opens, or comes back into view, the first camera (or the one a link names) starts by itself"
                  checked={settings.live_autostart}
                  onChange={v => setSettings(s => (s ? { ...s, live_autostart: v } : s))}
                />
              )}
            </LiveSettings>
            {open && <VisitorSettings cameras={cameras} />}
            <DebugSettings />

            {loading && (
              <output className="flex items-center justify-center gap-2 py-6 text-sm text-muted-foreground">
                <Loader2 className="h-4 w-4 animate-spin" /> Loading settings…
              </output>
            )}

            {settings && (
              <>
                <Section icon={Film} title="Recording" description="Save a clip when something happens.">
                  <ToggleRow
                    title="Motion"
                    description="Record when motion is detected"
                    checked={settings.record_motion}
                    onChange={v => toggle('record_motion', v)}
                  />
                  <ToggleRow
                    title="Doorbell"
                    description="Record when someone rings"
                    checked={settings.record_ding}
                    onChange={v => toggle('record_ding', v)}
                  />
                  <Row
                    title="Clip length"
                    description="Seconds recorded after the event (10–300)"
                    htmlFor="s-duration"
                  >
                    <NumberField
                      id="s-duration"
                      min={10}
                      max={300}
                      suffix="s"
                      value={settings.record_duration}
                      onChange={number('record_duration', 60)}
                    />
                  </Row>
                  <Row
                    title="Keep clips for"
                    description="Older clips are deleted. 0 keeps them forever."
                    htmlFor="s-retention"
                  >
                    <NumberField
                      id="s-retention"
                      min={0}
                      suffix="days"
                      value={settings.retention_days}
                      onChange={number('retention_days', 0)}
                    />
                  </Row>
                </Section>

                <NotificationSettings
                  settings={settings}
                  cameras={cameras}
                  patch={change => setSettings(prev => (prev ? { ...prev, ...change } : prev))}
                />

                <Section
                  icon={KeyRound}
                  title="Dashboard password"
                  description="Anyone who can reach this server can otherwise watch your cameras."
                >
                  <div className="flex items-center justify-between gap-3 px-4 py-3.5">
                    <span className="text-[15px]">Protection</span>
                    <Badge variant={settings.app_password_set ? 'success' : 'warning'}>
                      {settings.app_password_set ? 'On' : 'Off'}
                    </Badge>
                  </div>
                  <div className="space-y-4 p-4">
                    {settings.app_password_set && (
                      <Field id="s-current-password" label="Current password">
                        <Input
                          id="s-current-password"
                          type="password"
                          autoComplete="current-password"
                          className="h-11"
                          placeholder="Required to change or remove it"
                          value={currentPassword}
                          onChange={e => setCurrentPassword(e.target.value)}
                        />
                      </Field>
                    )}
                    <Field
                      id="s-new-password"
                      label="New password"
                      hint={settings.app_password_set ? 'Leave blank to remove the password.' : undefined}
                    >
                      <Input
                        id="s-new-password"
                        type="password"
                        autoComplete="new-password"
                        className="h-11"
                        placeholder={settings.app_password_set ? 'Blank removes it' : 'Choose a password'}
                        value={newPassword}
                        onChange={e => setNewPassword(e.target.value)}
                      />
                    </Field>
                    {pwError && (
                      <p
                        role="alert"
                        className="rounded-lg bg-destructive/10 px-3 py-2 text-sm text-destructive"
                      >
                        {pwError}
                      </p>
                    )}
                    <Button
                      variant="outline"
                      className="h-11 w-full rounded-xl"
                      onClick={() => {
                        void savePassword()
                      }}
                      disabled={
                        pwSaving ||
                        (settings.app_password_set && !currentPassword) ||
                        (!settings.app_password_set && !newPassword)
                      }
                    >
                      {pwSaving && <Loader2 className="h-4 w-4 animate-spin" />}
                      {pwSaved && <CheckCircle2 className="h-4 w-4 text-success" />}
                      {pwSaved
                        ? 'Saved'
                        : settings.app_password_set
                          ? newPassword
                            ? 'Change password'
                            : 'Remove password'
                          : 'Set password'}
                    </Button>
                  </div>
                </Section>
              </>
            )}

            <Section icon={RotateCcw} title="Ring account">
              <div className="flex items-center justify-between gap-3 px-4 py-3.5">
                <div className="min-w-0">
                  <p className="text-[15px]">Connected</p>
                  <p className="text-[13px] text-muted-foreground">Token stored for ring-mqtt</p>
                </div>
                <Badge variant="success">Active</Badge>
              </div>
              <div className="p-3">
                <Button
                  variant="outline"
                  className="h-11 w-full rounded-xl"
                  onClick={() => {
                    void rerunSetup()
                  }}
                >
                  Run setup again
                </Button>
                <p className="mt-2 px-1 text-xs text-muted-foreground">
                  Re-checks your services, lets you sign in to Ring again, and re-scans for devices.
                </p>
              </div>
            </Section>

            <Section icon={Info} title="About">
              <div className="px-4 py-3.5 text-[13px] text-muted-foreground">
                <p>
                  <span className="font-medium text-foreground">
                    {APP_NAME} {APP_VERSION}
                  </span>{' '}
                  · © {APP_YEAR} {APP_AUTHOR}
                </p>
                <p className="mt-1">Powered by ring-mqtt, go2rtc, FastAPI and React.</p>
                <a
                  href={APP_REPO}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="-mb-2 mt-1 inline-flex min-h-[44px] items-center font-medium text-primary underline-offset-4 hover:underline"
                >
                  Source on GitHub
                </a>
              </div>
            </Section>
          </div>
        </div>

        {/* Bottom bar: the way out and the shared Save, both where a thumb
            is. On a phone the sheet covers the whole screen, bottom bar
            included, and the X in the top corner was the only way back — out
            of reach one-handed, and easy to miss. */}
        <div className="shrink-0 border-t bg-background/95 px-4 pb-[calc(0.75rem+var(--safe-bottom))] pt-3 sm:px-5">
          {error && (
            <p role="alert" className="mb-2 rounded-lg bg-destructive/10 px-3 py-2 text-sm text-destructive">
              {error}
            </p>
          )}
          <div className="flex items-center gap-3">
            <SheetClose asChild>
              <Button variant="outline" className="h-11 shrink-0 rounded-xl px-4">
                <ChevronLeft className="-ml-1 h-4 w-4" /> Back
              </Button>
            </SheetClose>
            <output className="block min-w-0 flex-1 text-[13px] leading-snug text-muted-foreground">
              {!settings
                ? ''
                : saved
                  ? 'All changes saved.'
                  : dirty
                    ? 'Unsaved changes.'
                    : 'Cameras and password save on their own.'}
            </output>
            {settings && (
              <Button
                className="h-11 shrink-0 rounded-xl px-6"
                variant={dirty || saving ? 'default' : 'secondary'}
                onClick={() => {
                  void save()
                }}
                disabled={saving || !dirty}
              >
                {saving && <Loader2 className="h-4 w-4 animate-spin" />}
                {saved && <CheckCircle2 className="h-4 w-4" />}
                {saved ? 'Saved' : saving ? 'Saving…' : 'Save'}
              </Button>
            )}
          </div>
        </div>
      </SheetContent>
    </Sheet>
  )
}

/** "Install app": Chrome's prompt where offered, the Share-menu steps on iOS. */
function InstallSection() {
  const { installPrompt, installed } = usePwa()
  if (installed || isStandalone()) return null
  const ios = isIos()
  if (!installPrompt && !ios) return null
  return (
    <Section
      icon={Smartphone}
      title="App"
      description={`Open ${APP_NAME} from your home screen, full screen, like any app.`}
    >
      {installPrompt ? (
        <div className="p-3">
          <Button
            className="h-11 w-full rounded-xl"
            onClick={() => {
              void promptInstall()
            }}
          >
            <Download className="h-4 w-4" /> Install {APP_NAME}
          </Button>
        </div>
      ) : (
        <IosInstallGuide reason="install" />
      )}
    </Section>
  )
}

function VisitorSettings({ cameras }: { cameras: Camera[] }) {
  const saved = useCannedReplies()
  return (
    <>
      <CannedRepliesSettings saved={saved} />
      <FaceSettings cameras={cameras} replies={saved.replies} />
    </>
  )
}
