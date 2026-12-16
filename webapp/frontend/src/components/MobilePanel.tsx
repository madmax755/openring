import type { ReactNode } from 'react'
import { Sheet, SheetContent, SheetTitle } from '@/components/ui/sheet'

interface Props {
  title: string
  open: boolean
  onOpenChange: (open: boolean) => void
  children: ReactNode
}

/**
 * A full-height sheet for the phone's secondary panels (Home Assistant). A
 * file of its own so the dialog machinery behind it is loaded when a phone
 * needs it, not as part of every first paint.
 */
export default function MobilePanel({ title, open, onOpenChange, children }: Props) {
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent aria-describedby={undefined}>
        <div className="flex h-14 shrink-0 items-center border-b px-5 pr-14 pt-[var(--safe-top)] box-content">
          <SheetTitle className="text-base">{title}</SheetTitle>
        </div>
        <div className="flex-1 overflow-y-auto overscroll-contain pb-[var(--safe-bottom)]">{children}</div>
      </SheetContent>
    </Sheet>
  )
}
