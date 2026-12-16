import { cn } from '@/lib/utils'
import { APP_NAME } from '@/version'

/** The mark: the app icon, a blue video doorbell. */
export function LogoMark({ className }: { className?: string }) {
  return (
    <img
      src="/icons/icon-192.png"
      alt=""
      width={32}
      height={32}
      draggable={false}
      className={cn('h-8 w-8 shrink-0 select-none', className)}
      aria-hidden
    />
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
