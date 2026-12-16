import { Button } from '@/components/ui/button'
import { LogoMark } from '@/components/Brand'

interface Props {
  /** Set when the first requests failed; shown in place of the skeleton. */
  error?: string | null
  onRetry?: () => void
}

/**
 * What is on screen until the app knows what to show. It used to be nothing —
 * `return null`, twice in a row — which on a Pi Zero meant seconds of blank
 * page. index.html carries the same markup statically, so this is already
 * painted before the bundle has loaded and React merely takes it over.
 * Keep the two in step.
 */
export default function BootShell({ error, onRetry }: Props) {
  return (
    <div className="min-h-[100dvh]">
      <header className="sticky top-0 z-30 border-b bg-background/80 pt-[var(--safe-top)]">
        <div className="mx-auto flex h-14 max-w-[1600px] items-center px-safe">
          <span className="flex items-center gap-2.5">
            <LogoMark />
            <span className="text-[17px] font-semibold tracking-tight">openring</span>
          </span>
        </div>
      </header>
      {error ? (
        <div className="flex flex-col items-center justify-center gap-3 px-6 py-24 text-center" role="alert">
          <span className="flex h-12 w-12 items-center justify-center rounded-2xl bg-warning/10">
            <span className="h-2.5 w-2.5 rounded-full bg-warning animate-breathe" />
          </span>
          <p className="text-base font-semibold">openring is not reachable</p>
          <p className="max-w-xs text-sm text-muted-foreground">{error} Trying again automatically.</p>
          {onRetry && (
            <Button variant="outline" className="mt-1 h-11 rounded-full px-5" onClick={onRetry}>
              Retry now
            </Button>
          )}
        </div>
      ) : (
        <div className="mx-auto max-w-[1600px] px-safe pt-4 lg:pt-6" role="status" aria-label="Loading">
          <div className="overflow-hidden rounded-2xl border bg-card shadow-card lg:max-w-[calc(100%-452px)]">
            <div className="aspect-video animate-pulse bg-muted" />
            <div className="space-y-2 px-4 py-4">
              <div className="h-4 w-32 animate-pulse rounded bg-muted" />
              <div className="h-3 w-48 animate-pulse rounded bg-muted" />
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
