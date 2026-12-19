import * as React from 'react'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { X } from 'lucide-react'
import { useBackToClose } from '@/hooks/useBackToClose'
import { useReturnFocus } from '@/hooks/useModal'
import { cn } from '@/lib/utils'

/** A Radix dialog whose open state is also one step of the browser history,
 *  so the phone's Back button closes it (see useBackToClose). */
function Sheet({ open = false, onOpenChange, ...props }: React.ComponentProps<typeof DialogPrimitive.Root>) {
  useBackToClose(open, () => onOpenChange?.(false))
  return <DialogPrimitive.Root open={open} onOpenChange={onOpenChange} {...props} />
}
const SheetTrigger = DialogPrimitive.Trigger
const SheetClose = DialogPrimitive.Close

const SheetOverlay = React.forwardRef<
  React.ComponentRef<typeof DialogPrimitive.Overlay>,
  React.ComponentPropsWithoutRef<typeof DialogPrimitive.Overlay>
>(({ className, ...props }, ref) => (
  <DialogPrimitive.Overlay
    ref={ref}
    className={cn('fixed inset-0 z-50 bg-black/50 data-[state=open]:animate-fade-in', className)}
    {...props}
  />
))
SheetOverlay.displayName = DialogPrimitive.Overlay.displayName

const SheetContent = React.forwardRef<
  React.ComponentRef<typeof DialogPrimitive.Content>,
  React.ComponentPropsWithoutRef<typeof DialogPrimitive.Content>
>(({ className, children, ...props }, ref) => {
  const returnFocus = useReturnFocus()
  return (
    <DialogPrimitive.Portal>
      <SheetOverlay />
      <DialogPrimitive.Content
        ref={ref}
        {...returnFocus}
        className={cn(
          // Clear of a landscape notch on either side (only the right one once the
          // sheet no longer spans the screen).
          'fixed inset-y-0 right-0 z-50 flex w-full flex-col bg-background pl-[var(--safe-left)] pr-[var(--safe-right)] shadow-pop sm:max-w-lg sm:rounded-l-2xl sm:border-l sm:pl-0',
          'data-[state=open]:animate-slide-in-right data-[state=closed]:animate-slide-out-right focus:outline-none',
          className,
        )}
        {...props}
      >
        {children}
        {/* 40px target (the icon alone was 16px, hard to hit on a phone) and a
          name for screen readers, which otherwise announced just "button". */}
        <DialogPrimitive.Close
          aria-label="Close"
          className="absolute right-[calc(0.5rem+var(--safe-right))] top-[calc(0.375rem+var(--safe-top))] flex h-11 w-11 items-center justify-center rounded-full text-muted-foreground transition-colors hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <X className="h-5 w-5" />
        </DialogPrimitive.Close>
      </DialogPrimitive.Content>
    </DialogPrimitive.Portal>
  )
})
SheetContent.displayName = DialogPrimitive.Content.displayName

const SheetHeader = ({ className, ...props }: React.HTMLAttributes<HTMLDivElement>) => (
  <div className={cn('flex flex-col space-y-1.5 p-6 pb-4', className)} {...props} />
)

const SheetTitle = React.forwardRef<
  React.ComponentRef<typeof DialogPrimitive.Title>,
  React.ComponentPropsWithoutRef<typeof DialogPrimitive.Title>
>(({ className, ...props }, ref) => (
  <DialogPrimitive.Title
    ref={ref}
    className={cn('text-lg font-semibold text-foreground', className)}
    {...props}
  />
))
SheetTitle.displayName = DialogPrimitive.Title.displayName

export { Sheet, SheetTrigger, SheetContent, SheetHeader, SheetTitle, SheetClose }
