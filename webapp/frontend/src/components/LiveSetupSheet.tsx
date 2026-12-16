import { ChevronLeft } from 'lucide-react'
import RingAuthForm from '@/components/RingAuthForm'
import { Button } from '@/components/ui/button'
import { Sheet, SheetClose, SheetContent, SheetTitle } from '@/components/ui/sheet'

/**
 * "Set up live view" from a camera card: the Ring sign-in for go2rtc that the
 * live view (and talk) needs. Installs set up before it existed, and setups
 * where it failed or was skipped, get here. Loaded only when asked for.
 */
export default function LiveSetupSheet({
  open,
  onOpenChange,
  onDone,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  onDone: () => void
}) {
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent aria-describedby={undefined}>
        <div className="box-content flex h-14 shrink-0 items-center border-b px-5 pr-14 pt-[var(--safe-top)]">
          <SheetTitle className="text-base">Set up live view</SheetTitle>
        </div>
        <div className="flex-1 overflow-y-auto overscroll-contain">
          <div className="mx-auto max-w-md space-y-4 p-5">
            <p className="text-sm text-muted-foreground">
              The live view and talk go through go2rtc’s own connection to Ring, which needs a sign-in of its
              own. Use the same Ring account; ring-mqtt keeps its sign-in. Ring lists this one under Control
              Center → Authorized Client Devices.
            </p>
            {/* Remounted on every opening: no half-finished sign-in from before. */}
            {open && (
              <RingAuthForm
                target="talk"
                onSuccess={() => {
                  onOpenChange(false)
                  onDone()
                }}
              />
            )}
          </div>
        </div>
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
