import { clsx, type ClassValue } from 'clsx'
import { twMerge } from 'tailwind-merge'

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

/**
 * An effect's return value, spelled out so that an effect which sets nothing
 * up on some paths can say `return undefined` there and still be consistent.
 */
export type EffectCleanup = (() => void) | undefined

/**
 * parseInt(value, 10): the integer at the start of the string, or NaN. Spelled
 * out because the linter would turn parseInt into Math.trunc(Number(…)), which
 * reads "1e3" as 1000 and "12abc" as NaN.
 */
export function parseLeadingInt(value: string): number {
  const match = /^\s*[+-]?\d+/u.exec(value)
  return match ? Number(match[0]) : Number.NaN
}
