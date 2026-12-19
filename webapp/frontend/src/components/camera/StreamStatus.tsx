import { useEffect, useState } from 'react'
import { Loader2, VideoOff } from 'lucide-react'
import { Button } from '@/components/ui/button'

export type StreamPhase = 'connecting' | 'waking' | 'failed'

// What is known about the wait, in order: the backend is asking Ring; Ring is
// waking the camera (go2rtc has not answered yet); the picture is on its way.
const STAGES = ['Contacting Ring…', 'Camera waking up…', 'Connecting video…']

/**
 * Seconds since `since`, ticking. Its own component: one text node per second.
 * Rendered with `key={since}`, so a new start begins from a fresh clock.
 */
function Elapsed({ since }: { since: number }) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [])
  // Hidden from screen readers — a live region that changes every second is noise.
  return (
    <span aria-hidden className="tabular-nums">
      {Math.max(0, Math.round((now - since) / 1000))} s
    </span>
  )
}

export default function StreamStatus({
  debug,
  phase,
  stage,
  reason,
  startedAt,
  snapshotUrl,
  onRetry,
}: {
  debug?: string
  phase: StreamPhase
  /** 0: request sent; 1: the backend is asking Ring; 2: Ring answered. */
  stage: 0 | 1 | 2
  reason: string | null
  startedAt: number
  snapshotUrl?: string | null
  onRetry: () => void
}) {
  return (
    <output
      // Opaque, with the last snapshot on it: the wait passes more easily
      // looking at the front door than at a black box.
      className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center bg-black px-4 text-center text-white"
    >
      {snapshotUrl && (
        <img
          src={snapshotUrl}
          alt=""
          decoding="async"
          className="absolute inset-0 h-full w-full object-cover opacity-45"
        />
      )}
      <div aria-hidden className="absolute inset-0 bg-gradient-to-t from-black/70 via-black/10 to-black/40" />
      {/* Compact: on a phone the card's picture is only ~200 px tall, and the
          Stop and expand buttons share it. */}
      <div className="relative flex w-full max-w-[16rem] flex-col items-center gap-2 rounded-2xl bg-black/55 px-4 py-3 ring-1 ring-white/10 animate-fade-in">
        {debug && <pre className="text-[10px] leading-tight">{debug}</pre>}
        {phase === 'failed' ? (
          <>
            {!debug && (
              <span className="flex h-10 w-10 items-center justify-center rounded-full bg-white/10">
                <VideoOff className="h-5 w-5 text-white/80" />
              </span>
            )}
            <p className="text-sm font-medium leading-snug" title={reason ?? undefined}>
              {debug && reason && reason !== 'The camera did not respond.'
                ? reason
                : stage === 2
                  ? 'The picture did not arrive.'
                  : 'The camera did not respond.'}
            </p>
            <Button size="sm" className="pointer-events-auto h-11 rounded-full px-4" onClick={onRetry}>
              Try again
            </Button>
          </>
        ) : (
          <>
            <p className="flex items-center gap-2 text-sm font-medium">
              <Loader2 className="h-4 w-4 shrink-0 animate-spin text-white/80" />
              {STAGES[stage]}{' '}
              <span className="text-white/60">
                <Elapsed key={startedAt} since={startedAt} />
              </span>
            </p>
            <div className="flex w-full gap-1.5" aria-hidden>
              {STAGES.map((name, i) => (
                <span
                  key={name}
                  className={`h-1 flex-1 rounded-full ${
                    i < stage ? 'bg-primary' : i === stage ? 'bg-primary animate-breathe' : 'bg-white/20'
                  }`}
                />
              ))}
            </div>
            {!debug && phase === 'waking' && stage < 2 && (
              <p className="text-[11px] leading-snug text-white/65">Battery cameras can take up to 30 s.</p>
            )}
          </>
        )}
      </div>
    </output>
  )
}
