import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { Loader2, Video } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import RingAuthForm from '@/components/RingAuthForm'
import { micAvailability, PROBLEM_TEXT } from '@/hooks/useTalk'
import { api, ApiError, errorMessage } from '@/lib/api'
import type { TalkStatus } from '@/types'

/**
 * Settings → Live view & talk. The live view (and talking, on the same
 * connection) uses go2rtc's own Ring connection, which needs a Ring sign-in of
 * its own, separate from ring-mqtt's. Setup does it; this shows its state and
 * signs in again when Ring stops accepting it.
 *
 * `children`: further rows for the same card (the auto-start switch, which is
 * saved with the rest of the settings sheet).
 */
export default function LiveSettings({
  onChanged,
  children,
}: {
  onChanged?: () => void
  children?: ReactNode
}) {
  const [status, setStatus] = useState<TalkStatus | null>(null)
  const [signingIn, setSigningIn] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [loadFailed, setLoadFailed] = useState(false)

  const load = useCallback(() => {
    const run = async () => {
      try {
        const s = await api.get<TalkStatus>('/api/talk/status')
        setStatus(s)
        setLoadFailed(false)
        setError('')
      } catch (e) {
        setLoadFailed(true)
        setError(
          e instanceof ApiError && e.status === 404
            ? 'This server does not support the live view through go2rtc.'
            : `Could not load the live view status: ${errorMessage(e, 'unknown error')}`,
        )
      }
    }
    void run()
  }, [])
  useEffect(load, [load])

  async function signOut() {
    if (
      !window.confirm(
        'Remove the live view’s Ring sign-in? The live view and talk stop working until you sign in again.',
      )
    )
      return
    setBusy(true)
    setError('')
    try {
      await api.delete('/api/talk')
      load()
      onChanged?.()
    } catch (e) {
      setError(errorMessage(e, 'Could not remove the sign-in'))
    } finally {
      setBusy(false)
    }
  }

  const insecure = micAvailability()
  const needsSignIn = !status?.enabled || status.status === 'reauth'

  return (
    <section aria-label="Live view & talk">
      <div className="mb-2 flex items-center gap-2 px-1">
        <Video className="h-4 w-4 text-primary" aria-hidden />
        <h3 className="text-[13px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
          Live view &amp; talk
        </h3>
        <Badge variant="outline" className="px-2 py-0 text-[10px] uppercase tracking-wide">
          Beta
        </Badge>
      </div>
      <p className="-mt-1 mb-2 px-1 text-[13px] text-muted-foreground">
        Watch, listen and speak through the doorbell, all on one Ring connection. Talk is new and has only
        been tried on a few devices. If it does not work with yours, please open an issue with the camera
        model.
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
                    ? `Ready for ${status.cameras.length} camera${status.cameras.length === 1 ? '' : 's'}`
                    : 'Not set up'}
            </p>
            <p className="text-[13px] text-muted-foreground">
              {status?.status === 'reauth'
                ? (status.error ?? 'Ring no longer accepts the live view’s sign-in.')
                : status?.enabled
                  ? status.cameras.map(c => c.name).join(', ') || 'No camera on this dashboard matched yet'
                  : 'The live view needs its own Ring sign-in for go2rtc'}
            </p>
          </div>
          {status && (
            <Badge variant={status.status === 'reauth' || !status.enabled ? 'warning' : 'success'}>
              {status.status === 'reauth' || !status.enabled ? 'Action needed' : 'Active'}
            </Badge>
          )}
        </div>

        {status?.enabled && status.unmatched.length > 0 && (
          <p className="px-4 py-3 text-[13px] text-muted-foreground">
            Not on this dashboard: {status.unmatched.join(', ')}
          </p>
        )}

        {children}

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
                  {status?.status === 'reauth' ? 'Sign in again' : 'Set up live view'}
                </Button>
              )}
              {status?.enabled && (
                <Button
                  variant="outline"
                  className="h-11 flex-1 rounded-xl"
                  onClick={() => {
                    void signOut()
                  }}
                  disabled={busy}
                >
                  {busy && <Loader2 className="h-4 w-4 animate-spin" />}
                  Remove sign-in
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
