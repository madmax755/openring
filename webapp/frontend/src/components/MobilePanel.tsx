import type { ReactNode } from 'react'
import { ChevronLeft } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Sheet, SheetClose, SheetContent, SheetTitle } from '@/components/ui/sheet'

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
        <div className="flex-1 overflow-y-auto overscroll-contain">{children}</div>
        {/* The way back, where the thumb is: the sheet covers the bottom bar. */}
        <div className="shrink-0 border-t px-4 pb-[calc(0.75rem+var(--safe-bottom))] pt-3">
          <SheetClose asChild>
            <Button variant="outline" className="h-11 w-full rounded-xl">
              <ChevronLeft className="-ml-1 h-4 w-4" /> Back
            </Button>
          </SheetClose>
        </div>
      </SheetContent>
    </Sheet>
  )
}
