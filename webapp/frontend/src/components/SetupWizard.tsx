import { useCallback, useEffect, useState } from 'react'
import { Check, X, Loader2, AlertTriangle, RefreshCw, Video, Bell } from 'lucide-react'
import { Button } from '@/components/ui/button'
import RingAuthForm from '@/components/RingAuthForm'
import CameraEditor from '@/components/CameraEditor'
import { AlertsStep } from '@/components/setup/AlertsStep'
import { DoneStep } from '@/components/setup/DoneStep'
import { setPasswordBody, type FinishChoice } from '@/lib/setupFinish'
import { api } from '@/lib/api'
import { LogoMark } from '@/components/Brand'
import type { Discovered, Preflight, PreflightCheck } from '@/types'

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
  /** A dashboard password exists already (setup re-run): the last step keeps it unless changed. */
  passwordAlreadySet: boolean
}

export default function SetupWizard({ onFinished, ringAlreadyAuthenticated, passwordAlreadySet }: Props) {
  const [step, setStep] = useState<Step>(ringAlreadyAuthenticated ? 'discovery' : 'preflight')

  const finish = async ({ password, currentPassword = '' }: FinishChoice) => {
    const body = setPasswordBody({ password, currentPassword })
    if (body) {
      // Changing an existing password needs the current one; on a fresh install it is empty.
      await api.post('/api/app/set-password', body)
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
          {step === 'done' && <DoneStep onFinish={finish} passwordAlreadySet={passwordAlreadySet} />}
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
  // The first check starts as soon as the step is shown.
  const [checking, setChecking] = useState(true)
  const [error, setError] = useState('')

  // Sets state only once the answer is in; run() below marks the start.
  const check = useCallback(async () => {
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
    const first = async () => {
      await check()
    }
    void first()
  }, [check])

  const run = () => {
    setChecking(true)
    setError('')
    void check()
  }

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
  // Signed in for ring-mqtt, but the live view's sign-in did not work: say
  // so before moving on. Nothing else depends on it.
  const [liveError, setLiveError] = useState<string | null>(null)

  if (liveError !== null) {
    return (
      <div className="space-y-4">
        <div>
          <h2 className="font-medium">Signed in to Ring</h2>
          <p className="text-xs text-muted-foreground mt-1">
            Events, snapshots and recordings are set up. The live view is not yet:
          </p>
        </div>
        <p role="alert" className="text-sm text-warning bg-warning/10 rounded-md px-3 py-2">
          {liveError}
        </p>
        <p className="text-xs text-muted-foreground">
          Each camera card offers “Set up live view” to try again later.
        </p>
        <Button className="h-11 rounded-xl w-full" onClick={onNext}>
          Continue
        </Button>
      </div>
    )
  }

  return (
    <div className="space-y-4">
      <div>
        <h2 className="font-medium">Sign in to Ring</h2>
        <p className="text-xs text-muted-foreground mt-1">
          This signs in twice with the same account: ring-mqtt for events, snapshots and recordings, and
          go2rtc for the live view and talk. Ring may send a code for each. No subscription needed.
        </p>
      </div>
      <RingAuthForm
        target="both"
        onSuccess={result => (result.liveError ? setLiveError(result.liveError) : onNext())}
      />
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
    void poll()
    const timer = setInterval(() => {
      setWaited(w => w + 2)
      void poll()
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
              {d.battery_level !== null && d.battery_level !== undefined && (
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
