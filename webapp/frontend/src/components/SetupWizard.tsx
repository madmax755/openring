import { useCallback, useEffect, useState } from 'react'
import { Check, X, Loader2, AlertTriangle, RefreshCw, Video, Bell } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Switch } from '@/components/ui/switch'
import RingAuthForm from '@/components/RingAuthForm'
import CameraEditor from '@/components/CameraEditor'
import { api } from '@/lib/api'
import { LogoMark } from '@/components/Brand'
import type { Discovered, Preflight, PreflightCheck, Settings } from '@/types'

type Step = 'preflight' | 'ring' | 'discovery' | 'cameras' | 'alerts' | 'done'

const STEPS: { key: Step; label: string }[] = [
  { key: 'preflight', label: 'Checks' },
  { key: 'ring', label: 'Ring' },
  { key: 'discovery', label: 'Devices' },
  { key: 'cameras', label: 'Cameras' },
  { key: 'alerts', label: 'Alerts' },
  { key: 'done', label: 'Finish' },
]

interface Props {
  onFinished: () => void
  ringAlreadyAuthenticated: boolean
}

export default function SetupWizard({ onFinished, ringAlreadyAuthenticated }: Props) {
  const [step, setStep] = useState<Step>(ringAlreadyAuthenticated ? 'discovery' : 'preflight')

  const finish = async (password: string) => {
    if (password) {
      await api.post('/api/app/set-password', { password })
      // Log straight in, otherwise the very next request is blocked by the
      // password we just set and setup can never be marked complete.
      await api.post('/api/app/login', { password })
    }
    await api.post('/api/setup/complete', {})
    onFinished()
  }

  const stepIndex = STEPS.findIndex(s => s.key === step)

  return (
    <div className="min-h-[100dvh] flex items-center justify-center px-4 py-8 sm:p-6 pt-[max(2rem,var(--safe-top))] pb-[max(2rem,var(--safe-bottom))] bg-[radial-gradient(ellipse_at_50%_-20%,hsl(var(--primary)/0.14),transparent_60%)]">
      <div className="w-full max-w-lg space-y-6">
        <div className="flex flex-col items-center gap-3">
          <LogoMark className="h-14 w-14 rounded-2xl" />
          <div className="text-center">
            <h1 className="text-2xl font-semibold tracking-tight">Set up openring</h1>
            <p className="text-sm text-muted-foreground mt-1">
              A few steps and your cameras are live. Nothing leaves your network.
            </p>
          </div>
        </div>

        {/* Step indicator */}
        <ol className="flex flex-wrap items-center justify-center gap-1.5 sm:gap-2">
          {STEPS.map((s, i) => (
            <li key={s.key} className="flex items-center gap-2">
              <span
                className={`flex h-6 w-6 items-center justify-center rounded-full text-[11px] font-medium transition-colors ${
                  i < stepIndex
                    ? 'bg-primary/20 text-primary'
                    : i === stepIndex
                      ? 'bg-primary text-primary-foreground'
                      : 'bg-muted text-muted-foreground'
                }`}
              >
                {i < stepIndex ? <Check className="h-3 w-3" /> : i + 1}
              </span>
              {/* Only the current step is named on a phone: six labels do not fit in 360 px. */}
              <span
                className={`text-xs ${i === stepIndex ? 'text-foreground' : 'hidden text-muted-foreground sm:inline'}`}
              >
                {s.label}
              </span>
              {i < STEPS.length - 1 && <span className="h-px w-3 bg-border sm:w-4" />}
            </li>
          ))}
        </ol>

        <div className="rounded-2xl border bg-card p-5 shadow-pop sm:p-6">
          {step === 'preflight' && <PreflightStep onNext={() => setStep('ring')} />}
          {step === 'ring' && <RingStep onNext={() => setStep('discovery')} />}
          {step === 'discovery' && <DiscoveryStep onNext={() => setStep('cameras')} />}
          {step === 'cameras' && <CameraStep onNext={() => setStep('alerts')} />}
          {step === 'alerts' && <AlertsStep onNext={() => setStep('done')} />}
          {step === 'done' && <DoneStep onFinish={finish} />}
        </div>
      </div>
    </div>
  )
}

// ── Step 1: preflight ─────────────────────────────────────────────────────────

function CheckRow({ check }: { check: PreflightCheck }) {
  const failedButOptional = !check.ok && !check.required
  return (
    <div className="rounded-lg border border-border px-4 py-3">
      <div className="flex items-center gap-3">
        <span
          className={`flex h-5 w-5 shrink-0 items-center justify-center rounded-full ${
            check.ok
              ? 'bg-success/10 text-success'
              : failedButOptional
                ? 'bg-warning/10 text-warning'
                : 'bg-destructive/10 text-destructive'
          }`}
        >
          {check.ok ? (
            <Check className="h-3 w-3" />
          ) : failedButOptional ? (
            <AlertTriangle className="h-3 w-3" />
          ) : (
            <X className="h-3 w-3" />
          )}
        </span>
        <span className="text-sm font-medium flex-1">{check.label}</span>
        {failedButOptional && (
          <span className="text-[10px] uppercase tracking-wide text-warning">optional</span>
        )}
      </div>
      {check.hint && <p className="text-xs text-muted-foreground mt-2 pl-8 leading-relaxed">{check.hint}</p>}
    </div>
  )
}

function PreflightStep({ onNext }: { onNext: () => void }) {
  const [result, setResult] = useState<Preflight | null>(null)
  const [checking, setChecking] = useState(false)
  const [error, setError] = useState('')

  const run = useCallback(async () => {
    setChecking(true)
    setError('')
    try {
      setResult(await api.get<Preflight>('/api/setup/preflight'))
    } catch (e) {
      // Uncaught, this left the spinner below turning forever.
      setError(e instanceof Error ? e.message : 'The checks could not be run')
    } finally {
      setChecking(false)
    }
  }, [])

  useEffect(() => {
    run()
  }, [run])

  if (!result && error) {
    return (
      <div className="space-y-4">
        <p role="alert" className="text-sm text-destructive bg-destructive/10 rounded-md px-3 py-2">
          {error}
        </p>
        <Button variant="outline" onClick={run} disabled={checking} className="h-11 rounded-xl w-full">
          {checking ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}
          Try again
        </Button>
      </div>
    )
  }

  if (!result) {
    return (
      <div className="flex items-center justify-center gap-2 py-10 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin" /> Checking your stack…
      </div>
    )
  }

  return (
    <div className="space-y-4">
      <div>
        <h2 className="font-medium">Service checks</h2>
        <p className="text-xs text-muted-foreground mt-1">
          Everything the setup needs. Optional failures will not block you.
        </p>
      </div>
      <div className="space-y-2">
        {result.checks.map(c => (
          <CheckRow key={c.key} check={c} />
        ))}
      </div>
      {error && (
        <p role="alert" className="text-sm text-destructive bg-destructive/10 rounded-md px-3 py-2">
          {error}
        </p>
      )}
      <div className="flex gap-2">
        <Button variant="outline" onClick={run} disabled={checking} className="h-11 rounded-xl flex-1">
          {checking ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}
          Re-check
        </Button>
        <Button onClick={onNext} disabled={!result.ok} className="h-11 rounded-xl flex-1">
          Continue
        </Button>
      </div>
      {!result.ok && (
        <p className="text-xs text-muted-foreground text-center">
          Fix the failures above, then re-check. Setup cannot continue without them.
        </p>
      )}
    </div>
  )
}

// ── Step 2: Ring account ──────────────────────────────────────────────────────

function RingStep({ onNext }: { onNext: () => void }) {
  return (
    <div className="space-y-4">
      <div>
        <h2 className="font-medium">Sign in to Ring</h2>
        <p className="text-xs text-muted-foreground mt-1">
          This stores a token so ring-mqtt can talk to your devices. No subscription needed.
        </p>
      </div>
      <RingAuthForm onSuccess={onNext} />
    </div>
  )
}

// ── Step 3: discovery ─────────────────────────────────────────────────────────

function DiscoveryStep({ onNext }: { onNext: () => void }) {
  const [found, setFound] = useState<Discovered | null>(null)
  const [waited, setWaited] = useState(0)

  useEffect(() => {
    let cancelled = false
    const poll = async () => {
      try {
        const data = await api.get<Discovered>('/api/setup/discovered')
        if (!cancelled) setFound(data)
      } catch {
        /* keep polling — ring-mqtt is probably still restarting */
      }
    }
    poll()
    const timer = setInterval(() => {
      setWaited(w => w + 2)
      poll()
    }, 2000)
    return () => {
      cancelled = true
      clearInterval(timer)
    }
  }, [])

  const cameras = found?.cameras ?? []
  const chimes = found?.chimes ?? []
  const nothingYet = cameras.length === 0 && chimes.length === 0

  return (
    <div className="space-y-4">
      <div>
        <h2 className="font-medium">Finding your devices</h2>
        <p className="text-xs text-muted-foreground mt-1">
          ring-mqtt is connecting to Ring and announcing devices over MQTT.
        </p>
      </div>

      {nothingYet ? (
        <div className="flex flex-col items-center justify-center gap-3 py-8 text-center">
          <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
          <p className="text-sm text-muted-foreground">Waiting for the first device…</p>
          <p className="text-xs text-muted-foreground/70 max-w-xs leading-relaxed">
            ring-mqtt restarts with the new token, then announces your devices. This usually takes under a
            minute.
          </p>
          {waited >= 90 && (
            <p className="text-xs text-warning max-w-xs leading-relaxed">
              Still nothing after a minute. Check <code>docker compose logs ring-mqtt</code> — an expired or
              rejected token is the usual cause.
            </p>
          )}
        </div>
      ) : (
        <div className="space-y-2">
          {cameras.map(d => (
            <div
              key={d.device_id}
              className="flex items-center gap-3 rounded-lg border border-border px-4 py-3"
            >
              <Video className="h-4 w-4 text-primary shrink-0" />
              <span className="text-sm font-medium flex-1">{d.name}</span>
              {d.battery_level != null && (
                <span className="text-xs text-muted-foreground">{d.battery_level}%</span>
              )}
            </div>
          ))}
          {chimes.map(d => (
            <div
              key={d.device_id}
              className="flex items-center gap-3 rounded-lg border border-border px-4 py-3"
            >
              <Bell className="h-4 w-4 text-muted-foreground shrink-0" />
              <span className="text-sm font-medium flex-1">{d.name}</span>
            </div>
          ))}
          <p className="text-xs text-muted-foreground pt-1">
            {cameras.length} camera{cameras.length !== 1 ? 's' : ''}
            {chimes.length > 0 && `, ${chimes.length} chime${chimes.length !== 1 ? 's' : ''}`} found. Cameras
            are added to go2rtc automatically.
          </p>
        </div>
      )}

      <Button onClick={onNext} className="h-11 rounded-xl w-full" disabled={nothingYet}>
        Continue
      </Button>
    </div>
  )
}

// ── Step 4: name the cameras ──────────────────────────────────────────────────

function CameraStep({ onNext }: { onNext: () => void }) {
  return (
    <div className="space-y-4">
      <div>
        <h2 className="font-medium">Name your cameras</h2>
        <p className="text-xs text-muted-foreground mt-1">
          Give each one a name you will recognise. Switch off any you do not want on the dashboard. You can
          change all of this later in Settings.
        </p>
      </div>
      <CameraEditor onSaved={onNext} />
    </div>
  )
}

// ── Step 5: recording and alerts ──────────────────────────────────────────────

function AlertsStep({ onNext }: { onNext: () => void }) {
  const [settings, setSettings] = useState<Settings | null>(null)
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState(false)
  const [testResult, setTestResult] = useState<{ ok: boolean; detail: string } | null>(null)
  const [error, setError] = useState('')
  const [loadAttempt, setLoadAttempt] = useState(0)

  useEffect(() => {
    let cancelled = false
    setError('')
    api
      .get<Settings>('/api/settings')
      .then(s => {
        if (!cancelled) setSettings(s)
      })
      .catch(e => {
        if (!cancelled) setError(e instanceof Error ? e.message : 'Could not load the settings')
      })
    return () => {
      cancelled = true
    }
  }, [loadAttempt])

  const patch = (change: Partial<Settings>) => setSettings(s => (s ? { ...s, ...change } : s))

  async function test() {
    setTesting(true)
    setTestResult(null)
    try {
      setTestResult(
        await api.post<{ ok: boolean; detail: string }>('/api/setup/test-notification', {
          notify_url: settings?.notify_url ?? '',
        }),
      )
    } catch (e) {
      setTestResult({ ok: false, detail: e instanceof Error ? e.message : 'Failed' })
    } finally {
      setTesting(false)
    }
  }

  async function save() {
    if (!settings) return
    setSaving(true)
    setError('')
    try {
      await api.post('/api/settings', {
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
      })
      onNext()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save')
    } finally {
      setSaving(false)
    }
  }

  if (!settings && error) {
    return (
      <div className="space-y-4">
        <p role="alert" className="text-sm text-destructive bg-destructive/10 rounded-md px-3 py-2">
          {error}
        </p>
        <Button
          variant="outline"
          className="h-11 rounded-xl w-full"
          onClick={() => setLoadAttempt(n => n + 1)}
        >
          Try again
        </Button>
      </div>
    )
  }

  if (!settings) {
    return (
      <div className="flex items-center justify-center gap-2 py-10 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin" /> Loading…
      </div>
    )
  }

  return (
    <div className="space-y-4">
      <div>
        <h2 className="font-medium">Recording and alerts</h2>
        <p className="text-xs text-muted-foreground mt-1">
          All optional, and all changeable later in Settings.
        </p>
      </div>

      <div className="space-y-2">
        <div className="flex items-center justify-between rounded-lg border border-border px-4 py-3">
          <div>
            <p className="text-sm font-medium">Record on motion</p>
            <p className="text-xs text-muted-foreground mt-0.5">Save a clip when motion is detected</p>
          </div>
          <Switch
            aria-label="Record on motion"
            checked={settings.record_motion}
            onCheckedChange={v => patch({ record_motion: v })}
          />
        </div>
        <div className="flex items-center justify-between rounded-lg border border-border px-4 py-3">
          <div>
            <p className="text-sm font-medium">Record on doorbell</p>
            <p className="text-xs text-muted-foreground mt-0.5">Save a clip when the doorbell is pressed</p>
          </div>
          <Switch
            aria-label="Record on doorbell"
            checked={settings.record_ding}
            onCheckedChange={v => patch({ record_ding: v })}
          />
        </div>
      </div>

      <div className="grid grid-cols-2 gap-3">
        <div className="space-y-1.5">
          <Label htmlFor="w-duration" className="text-xs">
            Clip length (s)
          </Label>
          <Input
            id="w-duration"
            type="number"
            min={10}
            max={300}
            className="h-11"
            value={settings.record_duration}
            onChange={e => patch({ record_duration: parseInt(e.target.value) || 60 })}
          />
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="w-retention" className="text-xs">
            Keep for (days)
          </Label>
          <Input
            id="w-retention"
            type="number"
            min={0}
            className="h-11"
            value={settings.retention_days}
            onChange={e => patch({ retention_days: parseInt(e.target.value) || 0 })}
          />
        </div>
      </div>

      <div className="space-y-1.5">
        <Label htmlFor="w-notify" className="text-xs">
          Notification URL (optional)
        </Label>
        <Input
          id="w-notify"
          type="url"
          placeholder="https://ntfy.sh/your-topic"
          className="h-11"
          value={settings.notify_url}
          onChange={e => {
            patch({ notify_url: e.target.value })
            setTestResult(null)
          }}
        />
        <p className="text-[10px] text-muted-foreground">
          ntfy.sh or Gotify. Push alerts for motion, doorbell, low battery and devices going offline.
        </p>
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="h-11 w-full rounded-xl"
          disabled={testing || !settings.notify_url}
          onClick={test}
        >
          {testing && <Loader2 className="h-4 w-4 animate-spin" />}
          Send a test notification
        </Button>
        {testResult && (
          <p
            className={`text-xs rounded-md px-3 py-2 ${
              testResult.ok ? 'text-success bg-success/10' : 'text-destructive bg-destructive/10'
            }`}
          >
            {testResult.ok ? 'Sent — check your device.' : testResult.detail}
          </p>
        )}
      </div>

      {error && (
        <p role="alert" className="text-sm text-destructive bg-destructive/10 rounded-md px-3 py-2">
          {error}
        </p>
      )}

      <Button onClick={save} disabled={saving} className="h-11 rounded-xl w-full">
        {saving && <Loader2 className="h-4 w-4 animate-spin" />}
        Continue
      </Button>
    </div>
  )
}

// ── Step 6: password and finish ───────────────────────────────────────────────

const MIN_PASSWORD_LENGTH = 8

function DoneStep({ onFinish }: { onFinish: (password: string) => Promise<void> }) {
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  // Leaving the dashboard open is a deliberate choice, never the default: anyone
  // who can reach port 8080 would see the cameras and could set a password first.
  const [skipping, setSkipping] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  const tooShort = password.length > 0 && password.length < MIN_PASSWORD_LENGTH
  const mismatch = confirm.length > 0 && confirm !== password
  const canSet = password.length >= MIN_PASSWORD_LENGTH && confirm === password

  async function done(pw: string) {
    setSaving(true)
    setError('')
    try {
      await onFinish(pw)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not finish setup')
      setSaving(false)
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex justify-center">
        <span className="flex h-12 w-12 items-center justify-center rounded-full bg-success/10 text-success">
          <Check className="h-6 w-6" />
        </span>
      </div>
      <div className="text-center">
        <h2 className="font-medium">Almost there</h2>
        <p className="text-xs text-muted-foreground mt-1 leading-relaxed">
          Set a dashboard password. Without one, anyone who can reach this server can watch your cameras and
          recordings.
        </p>
      </div>

      {!skipping ? (
        <form
          className="space-y-3"
          onSubmit={e => {
            e.preventDefault()
            if (canSet) done(password)
          }}
        >
          <div className="space-y-1.5">
            <Label htmlFor="w-password" className="text-xs">
              Dashboard password
            </Label>
            <Input
              id="w-password"
              type="password"
              className="h-11"
              placeholder={`At least ${MIN_PASSWORD_LENGTH} characters`}
              autoComplete="new-password"
              autoFocus
              value={password}
              onChange={e => setPassword(e.target.value)}
            />
            {tooShort && (
              <p className="text-xs text-muted-foreground">
                {MIN_PASSWORD_LENGTH - password.length} more character
                {MIN_PASSWORD_LENGTH - password.length === 1 ? '' : 's'}
              </p>
            )}
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="w-password-confirm" className="text-xs">
              Repeat password
            </Label>
            <Input
              id="w-password-confirm"
              type="password"
              className="h-11"
              autoComplete="new-password"
              value={confirm}
              onChange={e => setConfirm(e.target.value)}
            />
            {mismatch && <p className="text-xs text-destructive">The passwords do not match</p>}
          </div>

          {error && (
            <p className="text-sm text-destructive bg-destructive/10 rounded-md px-3 py-2">{error}</p>
          )}

          <Button type="submit" className="h-11 w-full rounded-xl" disabled={saving || !canSet}>
            {saving && <Loader2 className="h-4 w-4 animate-spin" />}
            Set password and open the dashboard
          </Button>
          <button
            type="button"
            disabled={saving}
            className="block w-full min-h-[44px] text-xs text-muted-foreground underline-offset-2 hover:underline"
            onClick={() => {
              setSkipping(true)
              setError('')
            }}
          >
            Continue without a password…
          </button>
        </form>
      ) : (
        <div className="space-y-3">
          <div className="rounded-md border border-destructive/40 bg-destructive/5 px-3 py-2.5 text-xs leading-relaxed">
            <p className="font-medium text-destructive">
              The dashboard will be open to anyone who can reach it.
            </p>
            <p className="mt-1 text-muted-foreground">
              Only do this on a network where you trust every device, and never expose port 8080 to the
              internet without a password. You can set one later under Settings.
            </p>
          </div>

          {error && (
            <p className="text-sm text-destructive bg-destructive/10 rounded-md px-3 py-2">{error}</p>
          )}

          <Button
            variant="destructive"
            className="h-11 w-full rounded-xl"
            disabled={saving}
            onClick={() => done('')}
          >
            {saving && <Loader2 className="h-4 w-4 animate-spin" />}I understand, open without a password
          </Button>
          <Button
            variant="outline"
            className="h-11 w-full rounded-xl"
            disabled={saving}
            onClick={() => setSkipping(false)}
          >
            Back to setting a password
          </Button>
        </div>
      )}
    </div>
  )
}
