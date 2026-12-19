import { useEffect, useRef, useState } from 'react'
import { Check, Loader2, RefreshCw, TriangleAlert, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { api, errorMessage } from '@/lib/api'
import { isNode } from '@/lib/guards'
import { cn, type EffectCleanup } from '@/lib/utils'
import type { Preflight } from '@/types'

interface Props {
  connected: boolean
  /** Has the events socket ever been open in this page? */
  everConnected: boolean
  cameraCount: number
}

/**
 * A calm "is everything working?" in the header. The dot follows the live
 * events connection, which the page has anyway. The full service check is
 * the setup wizard's preflight: slow on a Pi, so it only runs when asked for.
 */
export default function HealthIndicator({ connected, everConnected, cameraCount }: Props) {
  const [open, setOpen] = useState(false)
  const [check, setCheck] = useState<Preflight | null>(null)
  const [checking, setChecking] = useState(false)
  const [checkError, setCheckError] = useState<string | null>(null)
  const rootRef = useRef<HTMLDivElement | null>(null)
  const buttonRef = useRef<HTMLButtonElement | null>(null)

  const state = connected ? 'ok' : everConnected ? 'reconnecting' : 'connecting'
  const label = state === 'ok' ? 'Live' : state === 'reconnecting' ? 'Reconnecting' : 'Connecting'

  useEffect((): EffectCleanup => {
    if (!open) return undefined
    const onPointer = (e: PointerEvent) => {
      if (!isNode(e.target) || !rootRef.current?.contains(e.target)) setOpen(false)
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setOpen(false)
        buttonRef.current?.focus()
      }
    }
    document.addEventListener('pointerdown', onPointer)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('pointerdown', onPointer)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])

  async function runCheck() {
    setChecking(true)
    setCheckError(null)
    try {
      setCheck(await api.get<Preflight>('/api/setup/preflight'))
    } catch (err) {
      setCheckError(errorMessage(err, 'The check could not be run.'))
    } finally {
      setChecking(false)
    }
  }

  return (
    <div ref={rootRef} className="sm:relative">
      <button
        ref={buttonRef}
        type="button"
        aria-expanded={open}
        aria-haspopup="dialog"
        aria-label={`System status: ${label}`}
        onClick={() => setOpen(o => !o)}
        className={cn(
          'flex h-11 items-center gap-2 rounded-full px-3 text-[13px] font-medium transition-colors hover:bg-accent focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring lg:h-9',
          state === 'ok' ? 'text-foreground' : 'text-warning',
        )}
      >
        <span className="relative flex h-2.5 w-2.5">
          {state === 'ok' && <span className="absolute inset-0 rounded-full bg-success/60 animate-breathe" />}
          <span
            className={cn('relative h-2.5 w-2.5 rounded-full', state === 'ok' ? 'bg-success' : 'bg-warning')}
          />
        </span>
        <span>{label}</span>
      </button>

      {open && (
        <div
          // oxlint-disable-next-line jsx-a11y/prefer-tag-over-role -- a non-modal popover; <dialog> brings its own positioning, colours and display:none that this layout does not want
          role="dialog"
          aria-label="System status"
          // On a phone, anchored to the header row (see Dashboard) and spanning
          // it: hung off the button it ran off the left edge of a 360 px screen.
          className="absolute inset-x-[max(1rem,var(--safe-left))] top-full z-40 mt-2 origin-top-right sm:inset-x-auto sm:right-0 sm:w-80 rounded-2xl border bg-elevated p-4 shadow-pop animate-pop-in"
        >
          <p className="text-sm font-semibold">System status</p>
          <dl className="mt-3 space-y-2 text-sm">
            <div className="flex items-center justify-between gap-3">
              <dt className="text-muted-foreground">Live updates</dt>
              <dd className={cn('font-medium', state === 'ok' ? 'text-success' : 'text-warning')}>
                {state === 'ok' ? 'Connected' : state === 'reconnecting' ? 'Reconnecting…' : 'Connecting…'}
              </dd>
            </div>
            <div className="flex items-center justify-between gap-3">
              <dt className="text-muted-foreground">Cameras</dt>
              <dd className="font-medium tabular-nums">{cameraCount}</dd>
            </div>
          </dl>
          {state !== 'ok' && (
            <p className="mt-3 text-xs leading-relaxed text-muted-foreground">
              Events and snapshots pause until the connection is back. It retries on its own.
            </p>
          )}

          <div className="mt-4 border-t pt-3">
            {check && (
              <ul className="mb-3 space-y-2">
                {check.checks.map(c => (
                  <li key={c.key} className="flex items-start gap-2 text-sm">
                    <span
                      className={cn(
                        'mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-full',
                        c.ok
                          ? 'bg-success/15 text-success'
                          : c.required
                            ? 'bg-destructive/15 text-destructive'
                            : 'bg-warning/15 text-warning',
                      )}
                    >
                      {c.ok ? (
                        <Check className="h-3 w-3" />
                      ) : c.required ? (
                        <X className="h-3 w-3" />
                      ) : (
                        <TriangleAlert className="h-2.5 w-2.5" />
                      )}
                    </span>
                    <span className="min-w-0">
                      <span className="block">{c.label}</span>
                      {!c.ok && c.hint && (
                        <span className="block text-xs text-muted-foreground">{c.hint}</span>
                      )}
                    </span>
                  </li>
                ))}
              </ul>
            )}
            {checkError && (
              <p className="mb-3 text-xs text-destructive" role="alert">
                {checkError}
              </p>
            )}
            <Button
              variant="outline"
              size="sm"
              className="h-11 w-full rounded-xl"
              disabled={checking}
              onClick={() => {
                void runCheck()
              }}
            >
              {checking ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}
              {check ? 'Check again' : 'Check all services'}
            </Button>
          </div>
        </div>
      )}
    </div>
  )
}
