import { useEffect } from 'react'
import { isRecord } from '@/lib/guards'
import type { EffectCleanup } from '@/lib/utils'
import { useLatest } from '@/hooks/useLatest'

/**
 * The phone's Back button or gesture closes the topmost overlay (a sheet, the
 * large live view) instead of leaving the app.
 *
 * Opening an overlay pushes one history entry for the same URL, tagged with
 * its depth. Back pops it: the popstate closes every overlay above the depth
 * it lands on. Closing an overlay any other way (its X, Escape, a tap outside)
 * takes its entry back off with history.back(), so the history does not fill
 * up with entries that do nothing.
 *
 * Without this, an installed app on Android had nothing to go back to: Back
 * closed the whole app from inside Settings, and in a browser tab it left the
 * site.
 */

const KEY = '__ringOffOverlay'

interface Entry {
  close: () => void
  /** History depth this overlay's entry sits at; 0 until pushed. */
  depth: number
}

const stack: Entry[] = []
/** history.back() calls of ours whose popstate has not arrived yet. */
let ownBacks = 0
/** Overlays opened while one of those was pending: pushing now would race it. */
let waiting: Entry[] = []
let installed = false

const depthOf = (state: unknown) => {
  const value = isRecord(state) ? state[KEY] : undefined
  return typeof value === 'number' ? value : 0
}

function push(entry: Entry) {
  const depth = depthOf(history.state) + 1
  entry.depth = depth
  // Keep whatever else is in the state (another library's, a future router's).
  history.pushState({ ...history.state, [KEY]: depth }, '')
}

function flush() {
  const ready = waiting
  waiting = []
  for (const entry of ready) push(entry)
}

function install() {
  if (installed || typeof window === 'undefined') return
  installed = true
  // Reloaded with an overlay open: nothing is open now, so this entry is
  // plain page again rather than one that a Back press would spend on nothing.
  if (depthOf(history.state) > 0) history.replaceState({ ...history.state, [KEY]: 0 }, '')
  window.addEventListener('popstate', event => {
    if (ownBacks > 0) {
      ownBacks--
      if (ownBacks === 0) flush()
      return
    }
    // Back (or a deep link's hash navigation, which lands on depth 0 and so
    // makes way for what the link opens): close what sits above.
    const depth = depthOf(event.state)
    for (let i = stack.length - 1; i >= 0; i--) {
      const entry = stack[i]
      if (entry && entry.depth > depth) {
        stack.splice(i, 1)
        entry.close()
      }
    }
    // Landed on the entry of an overlay that is gone already (one that was
    // under another and closed first, or replaced by a deep link): step over
    // it, so no press of Back is spent on nothing.
    if (depth > 0 && !stack.some(entry => entry.depth === depth)) history.back()
  })
}

function open(close: () => void): Entry {
  install()
  const entry: Entry = { close, depth: 0 }
  stack.push(entry)
  if (ownBacks > 0) waiting.push(entry)
  else push(entry)
  return entry
}

/** Closed from the page itself (not by Back): take its history entry off again. */
function release(entry: Entry) {
  const index = stack.indexOf(entry)
  if (index < 0) return // already closed by Back
  stack.splice(index, 1)
  const queued = waiting.indexOf(entry)
  if (queued >= 0) {
    waiting.splice(queued, 1)
    return
  } // never pushed
  // Only the entry on top can be stepped back over. One further down (the
  // overlay under another closed first) stays; Back skips it later.
  if (depthOf(history.state) === entry.depth) {
    ownBacks++
    history.back()
  }
}

/** While `open`, Back calls `onClose` instead of leaving the page. */
export function useBackToClose(open_: boolean, onClose: () => void) {
  const closeRef = useLatest(onClose)
  useEffect((): EffectCleanup => {
    if (!open_) return undefined
    const entry = open(() => closeRef.current())
    return () => release(entry)
  }, [open_, closeRef])
}
