/**
 * Narrowing for data whose shape the type system cannot vouch for: JSON from
 * the server or the events socket, postMessage payloads, DOM event targets.
 */

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

/** An event target that is a DOM node — what .contains() accepts. */
export function isNode(target: EventTarget | null): target is Node {
  return target instanceof Node
}
