import { cn } from '@/lib/utils'
import { APP_NAME } from '@/version'

/** The mark: a doorbell button seen head-on. Drawn inline — no image request. */
export function LogoMark({ className }: { className?: string }) {
  return (
    <span
      className={cn(
        'flex h-8 w-8 shrink-0 items-center justify-center rounded-[10px] bg-primary text-primary-foreground shadow-[inset_0_1px_0_rgb(255_255_255/0.25)]',
        className,
      )}
      aria-hidden
    >
      <svg viewBox="0 0 24 24" className="h-[60%] w-[60%]" fill="none">
        <circle cx="12" cy="12" r="7.5" stroke="currentColor" strokeWidth="2.25" />
        <circle cx="12" cy="12" r="2.75" fill="currentColor" />
      </svg>
    </span>
  )
}

export function Wordmark() {
  return (
    <span className="flex items-center gap-2.5">
      <LogoMark />
      <span className="text-[17px] font-semibold tracking-tight">{APP_NAME}</span>
    </span>
  )
}
