import { useCallback, useEffect, useState } from 'react'
import { Loader2, Mic } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import RingAuthForm from '@/components/RingAuthForm'
import { micAvailability, PROBLEM_TEXT } from '@/hooks/useTalk'
import { api, ApiError, errorMessage } from '@/lib/api'
import type { TalkStatus } from '@/types'

type LiveSourceSetting = NonNullable<TalkStatus['live_source']>

const isLiveSourceSetting = (value: string): value is LiveSourceSetting =>
  value === 'auto' || value === 'ring-mqtt'

/**
 * Settings → Two-way talk. Opt-in: talking uses go2rtc's own Ring connection,
 * which needs a second Ring sign-in (with 2FA) separate from ring-mqtt's.
 */
export default function TalkSettings({ onChanged }: { onChanged?: () => void }) {
  const [status, setStatus] = useState<TalkStatus | null>(null)
  const [signingIn, setSigningIn] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  // A backend without two-way talk answers 404: no section, rather than a
  // bare "Not found" under a "Checking…" that never finished.
  const [unsupported, setUnsupported] = useState(false)
  const [loadFailed, setLoadFailed] = useState(false)

  const load = useCallback(() => {
    const run = async () => {
      try {
        const s = await api.get<TalkStatus>('/api/talk/status')
        setStatus(s)
        setLoadFailed(false)
        setError('')
      } catch (e) {
        if (e instanceof ApiError && e.status === 404) {
          setUnsupported(true)
          return
        }
        setLoadFailed(true)
        setError(`Could not load the talk status: ${errorMessage(e, 'unknown error')}`)
      }
    }
    void run()
  }, [])
  useEffect(load, [load])

  async function disable() {
    if (!window.confirm('Turn off two-way talk? You can enable it again with another Ring sign-in.')) return
    setBusy(true)
    setError('')
    try {
      await api.delete('/api/talk')
      load()
      onChanged?.()
    } catch (e) {
      setError(errorMessage(e, 'Could not turn talk off'))
    } finally {
      setBusy(false)
    }
  }

  async function setLiveSource(value: LiveSourceSetting) {
    setBusy(true)
    setError('')
    try {
      await api.post('/api/talk/live-source', { value })
      load()
      onChanged?.() // the camera list carries each live_source
    } catch (e) {
      setError(errorMessage(e, 'Could not change the live view source'))
    } finally {
      setBusy(false)
    }
  }

  const insecure = micAvailability()
  if (unsupported) return null
  const needsSignIn = !status?.enabled || status.status === 'reauth'

  return (
    <section aria-label="Two-way talk">
      <div className="mb-2 flex items-center gap-2 px-1">
        <Mic className="h-4 w-4 text-primary" aria-hidden />
        <h3 className="text-[13px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
          Two-way talk
        </h3>
        <Badge variant="outline" className="px-2 py-0 text-[10px] uppercase tracking-wide">
          Beta
        </Badge>
      </div>
      <p className="-mt-1 mb-2 px-1 text-[13px] text-muted-foreground">
        Answer the door: speak through the doorbell from the large live view. Talk is new and has only been
        tried on a few devices. If it does not work with yours, please open an issue with the camera model.
      </p>
      <div className="divide-y overflow-hidden rounded-2xl border bg-card shadow-card">
        <div className="flex items-center justify-between gap-3 px-4 py-3.5">
          <div className="min-w-0">
            <p className="text-[15px]">
              {!status
                ? loadFailed
                  ? 'Unavailable'
                  : 'Checking…'
                : status.status === 'reauth'
                  ? 'Sign in again'
                  : status.enabled
                    ? `On for ${status.cameras.length} camera${status.cameras.length === 1 ? '' : 's'}`
                    : 'Off'}
            </p>
            <p className="text-[13px] text-muted-foreground">
              {status?.status === 'reauth'
                ? (status.error ?? 'Ring no longer accepts the talk sign-in.')
                : status?.enabled
                  ? status.cameras.map(c => c.name).join(', ') || 'No camera on this dashboard matched'
                  : 'Uses a separate Ring sign-in for go2rtc'}
            </p>
          </div>
          {status && (
            <Badge variant={status.status === 'reauth' ? 'warning' : status.enabled ? 'success' : 'muted'}>
              {status.status === 'reauth' ? 'Action needed' : status.enabled ? 'Active' : 'Off'}
            </Badge>
          )}
        </div>

        {status?.enabled && status.unmatched.length > 0 && (
          <p className="px-4 py-3 text-[13px] text-muted-foreground">
            Not on this dashboard: {status.unmatched.join(', ')}
          </p>
        )}

        {status?.enabled && status.status === 'ok' && (
          <div className="flex min-h-[56px] items-center justify-between gap-4 px-4 py-2.5">
            <label htmlFor="live-source" className="min-w-0">
              <span className="block text-[15px]">Live view source</span>
              <span className="block text-[13px] text-muted-foreground">
                {(status.live_source ?? 'auto') === 'auto'
                  ? 'Video, sound and talk on one Ring connection; ring-mqtt if that fails'
                  : 'Live view from ring-mqtt; talk opens its own connection'}
              </span>
            </label>
            <select
              id="live-source"
              value={status.live_source ?? 'auto'}
              disabled={busy}
              onChange={e => {
                const value = e.target.value
                if (isLiveSourceSetting(value)) void setLiveSource(value)
              }}
              className="h-11 shrink-0 rounded-xl border border-input bg-card px-3 text-base text-foreground sm:text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              <option value="auto">Automatic</option>
              <option value="ring-mqtt">ring-mqtt only</option>
            </select>
          </div>
        )}

        {insecure && <p className="px-4 py-3 text-[13px] text-warning">{PROBLEM_TEXT[insecure]}</p>}

        <div className="p-3">
          {signingIn ? (
            <div className="space-y-3">
              <p className="px-1 text-[13px] text-muted-foreground">
                Sign in with your Ring account. This creates a second, independent login for go2rtc; ring-mqtt
                keeps its own. Ring lists it under Control Center → Authorized Client Devices.
              </p>
              <RingAuthForm
                target="talk"
                onSuccess={() => {
                  setSigningIn(false)
                  load()
                  onChanged?.()
                }}
              />
              <Button
                variant="ghost"
                className="h-11 w-full rounded-xl text-muted-foreground"
                onClick={() => setSigningIn(false)}
              >
                Cancel
              </Button>
            </div>
          ) : (
            <div className="flex gap-2">
              {needsSignIn && !loadFailed && (
                <Button variant="soft" className="h-11 flex-1 rounded-xl" onClick={() => setSigningIn(true)}>
                  {status?.status === 'reauth' ? 'Sign in again' : 'Enable talk'}
                </Button>
              )}
              {status?.enabled && (
                <Button
                  variant="outline"
                  className="h-11 flex-1 rounded-xl"
                  onClick={() => {
                    void disable()
                  }}
                  disabled={busy}
                >
                  {busy && <Loader2 className="h-4 w-4 animate-spin" />}
                  Turn off
                </Button>
              )}
            </div>
          )}
          {error && (
            <p role="alert" className="mt-2 rounded-lg bg-destructive/10 px-3 py-2 text-sm text-destructive">
              {error}
            </p>
          )}
        </div>
      </div>
    </section>
  )
}
