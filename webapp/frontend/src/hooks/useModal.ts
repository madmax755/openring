import { useMemo, useEffect, useRef, type RefObject } from 'react'
import { useLatest } from '@/hooks/useLatest'
import type { EffectCleanup } from '@/lib/utils'

const FOCUSABLE =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), ' +
  'textarea:not([disabled]), video[controls], [tabindex]:not([tabindex="-1"])'

/** The focused element, if it is one that can be focused again later. */
function focusedElement(): HTMLElement | SVGElement | null {
  const active = document.activeElement
  return active instanceof HTMLElement || active instanceof SVGElement ? active : null
}

/**
 * Keyboard behaviour for a hand-rolled modal: Escape closes it, Tab stays
 * inside it, focus moves in on open and back to where it was on close.
 *
 * The side sheets get all of this from Radix. The expanded camera view cannot
 * use Radix's portal — moving the player to another DOM parent would tear the
 * stream down and reconnect it — so it stays in place and uses this instead.
 */
export function useModal(ref: RefObject<HTMLElement | null>, open: boolean, onClose: () => void) {
  const closeRef = useLatest(onClose)

  useEffect((): EffectCleanup => {
    if (!open) return undefined
    const container = ref.current
    if (!container) return undefined
    const previous = focusedElement()

    const focusables = () =>
      Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(
        el => el.getClientRects().length > 0,
      )

    const initial = container.querySelector<HTMLElement>('[data-autofocus]') ?? focusables()[0]
    ;(initial ?? container).focus({ preventScroll: true })

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation()
        closeRef.current()
        return
      }
      if (e.key !== 'Tab') return
      const items = focusables()
      const [first] = items
      const [last] = items.slice(-1)
      if (!first || !last) {
        e.preventDefault()
        return
      }
      const active = document.activeElement
      if (!container.contains(active)) {
        e.preventDefault()
        first.focus()
      } else if (e.shiftKey && active === first) {
        e.preventDefault()
        last.focus()
      } else if (!e.shiftKey && active === last) {
        e.preventDefault()
        first.focus()
      }
    }

    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('keydown', onKeyDown)
      // Only if it is still on the page — it may have been unmounted meanwhile.
      if (previous?.isConnected) previous.focus({ preventScroll: true })
    }
  }, [open, ref, closeRef])
}

/**
 * Props for a Radix Dialog.Content that hand the focus back to whatever
 * opened it. Radix only does that for its own <Dialog.Trigger>; the dialogs
 * here are opened from ordinary buttons, and without this the focus dropped
 * to <body> on close — a keyboard user started again from the top of the page.
 */
export function useReturnFocus() {
  const opener = useRef<HTMLElement | SVGElement | null>(null)
  return useMemo(
    () => ({
      // Fires before Radix moves the focus in, so this is still the opener.
      onOpenAutoFocus: () => {
        opener.current = focusedElement()
      },
      onCloseAutoFocus: (event: Event) => {
        event.preventDefault()
        if (opener.current?.isConnected) opener.current.focus({ preventScroll: true })
      },
    }),
    [],
  )
}
