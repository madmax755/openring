import { useLayoutEffect, useRef, type MutableRefObject } from 'react'

/**
 * A ref that always holds the latest `value`, for callbacks registered once
 * (history, keyboard, socket listeners) that must still call the current
 * props. Written after each commit rather than during render: a render that
 * React throws away must not leave its props behind.
 */
export function useLatest<T>(value: T): MutableRefObject<T> {
  const ref = useRef(value)
  useLayoutEffect(() => {
    ref.current = value
  })
  return ref
}
