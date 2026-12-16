import MobilePanel from '@/components/MobilePanel'
import RingAuthForm from '@/components/RingAuthForm'

/**
 * "Set up live view" from a camera card: the Ring sign-in for go2rtc that the
 * live view (and talk) needs. Installs set up before it existed, and setups
 * where it failed or was skipped, get here. Loaded only when asked for.
 */
export default function LiveSetupSheet({ open, onOpenChange, onDone }: {
  open: boolean
  onOpenChange: (open: boolean) => void
  onDone: () => void
}) {
  return (
    <MobilePanel title="Set up live view" open={open} onOpenChange={onOpenChange}>
      <div className="mx-auto max-w-md space-y-4 p-5">
        <p className="text-sm text-muted-foreground">
          The live view and talk go through go2rtc’s own connection to Ring, which needs a
          sign-in of its own. Use the same Ring account; ring-mqtt keeps its sign-in. Ring
          lists this one under Control Center → Authorized Client Devices.
        </p>
        {/* Remounted on every opening: no half-finished sign-in from before. */}
        {open && (
          <RingAuthForm target="talk" onSuccess={() => { onOpenChange(false); onDone() }} />
        )}
      </div>
    </MobilePanel>
  )
}
