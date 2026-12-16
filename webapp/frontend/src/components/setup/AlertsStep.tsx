import { useEffect, useState } from 'react'
import { Loader2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Switch } from '@/components/ui/switch'
import { api } from '@/lib/api'
import type { Settings } from '@/types'
import { parseLeadingInt } from '@/lib/utils'

// ── Step 5: recording and alerts ──────────────────────────────────────────────

export function AlertsStep({ onNext }: { onNext: () => void }) {
  const [settings, setSettings] = useState<Settings | null>(null)
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState(false)
  const [testResult, setTestResult] = useState<{ ok: boolean; detail: string } | null>(null)
  const [error, setError] = useState('')
  const [loadAttempt, setLoadAttempt] = useState(0)

  // The error from the previous attempt is cleared by the Try again button
  // that starts the next one (and is empty on the first).
  useEffect(() => {
    let cancelled = false
    const load = async () => {
      try {
        const s = await api.get<Settings>('/api/settings')
        if (!cancelled) setSettings(s)
      } catch (e) {
        if (!cancelled) setError(e instanceof Error ? e.message : 'Could not load the settings')
      }
    }
    void load()
    return () => {
      cancelled = true
    }
    // oxlint-disable-next-line react/exhaustive-effect-dependencies -- loadAttempt is the retry trigger: each Try again loads anew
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
          onClick={() => {
            setError('')
            setLoadAttempt(n => n + 1)
          }}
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
            onChange={e => patch({ record_duration: parseLeadingInt(e.target.value) || 60 })}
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
            onChange={e => patch({ retention_days: parseLeadingInt(e.target.value) || 0 })}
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
          onClick={() => {
            void test()
          }}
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

      <Button
        onClick={() => {
          void save()
        }}
        disabled={saving}
        className="h-11 rounded-xl w-full"
      >
        {saving && <Loader2 className="h-4 w-4 animate-spin" />}
        Continue
      </Button>
    </div>
  )
}
