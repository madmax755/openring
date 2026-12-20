import { isRecord } from '@/lib/guards'

/** An HTTP or transport failure. `status` is 0 when no response arrived at all. */
export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

// The backend is a Pi Zero: listing a month of recordings or a Ring login can
// take many seconds, so this is generous. It exists to end requests that will
// never finish (Pi rebooting, Wi-Fi gone) — those used to hang a spinner forever.
const DEFAULT_TIMEOUT_MS = 30_000

// A 401 from these means "wrong password", not "your session is gone".
const PASSWORD_ENDPOINTS = new Set(['/api/app/login', '/api/app/set-password'])

let unauthorizedHandler: (() => void) | null = null

/**
 * Called when a request is rejected with 401 mid-session (the session expired,
 * or a password was set from another device). Without it every panel just
 * failed quietly and the dashboard sat there half-dead until a manual reload.
 */
export function setUnauthorizedHandler(handler: (() => void) | null) {
  unauthorizedHandler = handler
}

function requestBody(body: unknown): { headers?: Record<string, string>; body?: BodyInit } {
  if (body === undefined) return {}
  if (body instanceof Blob) {
    return body.type ? { headers: { 'Content-Type': body.type }, body } : { body }
  }
  return { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }
}

function failureMessage(status: number, data: unknown): string {
  const detail = isRecord(data) ? data.detail : undefined
  if (typeof detail === 'string' && detail) return detail
  // FastAPI validation errors: [{ loc, msg, type }, …]
  if (Array.isArray(detail)) {
    const msgs = detail
      .map((d: unknown) => (isRecord(d) ? d.msg : undefined))
      .filter(m => typeof m === 'string')
    if (msgs.length > 0) return msgs.join('; ')
  }
  // No usable body — typically a reverse proxy answering for a backend that is down.
  if (status === 502 || status === 503 || status === 504) {
    return `openring is not responding (HTTP ${status}). It may still be starting.`
  }
  return `Request failed (HTTP ${status})`
}

async function request<T>(
  path: string,
  method = 'GET',
  body?: unknown,
  timeoutMs = DEFAULT_TIMEOUT_MS,
  headers?: Record<string, string>,
): Promise<T> {
  const controller = new AbortController()
  // Covers the body too: a stalled download is as stuck as a stalled connect.
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  try {
    let res: Response
    let text: string
    try {
      const payload = requestBody(body)
      res = await fetch(path, {
        method,
        ...payload,
        headers: { ...payload.headers, ...headers },
        signal: controller.signal,
      })
      text = await res.text()
    } catch {
      throw new ApiError(
        controller.signal.aborted
          ? 'openring took too long to respond.'
          : 'Cannot reach openring. Check your connection.',
        0,
      )
    }

    // Error bodies are not always JSON (an HTML 502 page, an empty 504), and
    // res.json() on those threw "Unexpected token <" instead of anything useful.
    let data: unknown = null
    let parsed = text === ''
    if (text) {
      try {
        data = JSON.parse(text)
        parsed = true
      } catch {
        /* handled below */
      }
    }

    if (!res.ok) {
      if (res.status === 401 && !PASSWORD_ENDPOINTS.has(path)) unauthorizedHandler?.()
      throw new ApiError(failureMessage(res.status, data), res.status)
    }
    if (!parsed) throw new ApiError('openring sent an unexpected response.', res.status)
    // The response shapes are declared by the callers (api.get<Camera[]>…):
    // the backend ships in the same image as this UI, so they cannot drift.
    // oxlint-disable-next-line typescript/no-unsafe-type-assertion -- the one place JSON becomes a typed response; see above
    return data as T
  } finally {
    clearTimeout(timer)
  }
}

export const api = {
  get: <T>(path: string) => request<T>(path),
  post: <T>(path: string, body: unknown) => request<T>(path, 'POST', body),
  postBlob: <T>(path: string, body: Blob, headers?: Record<string, string>) =>
    request<T>(path, 'POST', body, DEFAULT_TIMEOUT_MS, headers),
  patch: <T>(path: string, body: unknown) => request<T>(path, 'PATCH', body),
  delete: <T>(path: string) => request<T>(path, 'DELETE'),
}

export function errorMessage(err: unknown, fallback: string): string {
  return err instanceof Error && err.message ? err.message : fallback
}
