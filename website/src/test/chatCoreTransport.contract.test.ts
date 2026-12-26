/**
 * Receipt-contract tests for the chat-core transport layer.
 *
 * These pin the semantics of `POST /api/chat?ws=1` that every hand-rolled send
 * path had to re-learn -- and that were mis-learned at least once per surface:
 *
 * - The fetch promise RESOLVES on HTTP failure. Only transport-level errors
 *   and the abort deadline reject. A caller that treats a resolved response as
 *   success ships the "refused send silently reaches running state" defect.
 * - An abort at the deadline means the request WAS received -- the response is
 *   late, not lost -- so it must not be reported as a failure.
 *
 * The stubs sit at the real `fetch` seam (not at `api.sendChat`) so the tests
 * exercise the same resolve/reject boundary production hits.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { cleanup, renderHook } from '@testing-library/react'
import { sendTurn, SEND_ABORT_MS, STEER_SEND_ABORT_MS } from '../chat-core/transport/sendTurn'
import { api } from '../api/client'
import { clearCrewSteerNotice, noteCrewSteerReceipt, useCrewSteerNotice } from '../lib/crewSteerNotice'

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

let fetchMock: ReturnType<typeof vi.fn>

beforeEach(() => {
  fetchMock = vi.fn()
  vi.stubGlobal('fetch', fetchMock)
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('sendTurn receipt contract', () => {
  it.each([undefined, false, true])('only an opted-in mate send carries responsive=%s on the wire', async (responsive) => {
    fetchMock.mockResolvedValue(jsonResponse(200, { ok: true }))
    await sendTurn({ message: 'hello', slot: 'member-radar', meta: { sendId: 's-fixed' }, responsive })
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe('/api/chat?ws=1')
    expect(JSON.parse(init.body)).toEqual({
      message: 'hello', slot: 'member-radar', meta: { sendId: 's-fixed' },
      ...(responsive ? { responsive: true } : {}),
    })
  })

  it.each([undefined, 'software' as const])('only a send of text the person did not type carries launch_origin=%s on the wire', async (launchOrigin) => {
    fetchMock.mockResolvedValue(jsonResponse(200, { ok: true }))
    await sendTurn({ message: 'hello', slot: 'chat-1', meta: { sendId: 's-fixed' }, launchOrigin })
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe('/api/chat?ws=1')
    expect(JSON.parse(init.body)).toEqual({
      message: 'hello', slot: 'chat-1', meta: { sendId: 's-fixed' },
      ...(launchOrigin ? { launch_origin: 'software' } : {}),
    })
  })

  it('a launch keeps its race fields, steer and responsive flag beside launch_origin', async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, { ok: true }))
    await sendTurn({
      message: 'hello', slot: 'member-radar', steer: true, responsive: true, launchOrigin: 'software',
      race: { baseRevision: 4, idempotencyKey: 'k-1' },
    })
    const [, init] = fetchMock.mock.calls[0]
    expect(JSON.parse(init.body)).toEqual({
      message: 'hello', slot: 'member-radar', steer: true, responsive: true, base_revision: 4, launch_origin: 'software',
    })
    expect(init.headers['Idempotency-Key']).toBe('k-1')
  })

  it('normalizes an immediate dispatch: the HTTP response IS the delivery receipt', async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, { ok: true }))
    const receipt = await sendTurn({ message: 'hi', slot: 'chat-1' })
    expect(receipt.status).toBe('dispatched')
    expect(receipt.body.ok).toBe(true)
  })

  it('normalizes a queued acceptance as NOT a delivery receipt', async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, { ok: true, queued: true }))
    const receipt = await sendTurn({ message: 'hi', slot: 'chat-1' })
    expect(receipt.status).toBe('queued')
  })

  it('pins the resolves-not-rejects trap: an HTTP refusal RESOLVES and must be read from the body', async () => {
    // The defect class this exists for: a 4xx/5xx does NOT reject the fetch
    // promise. A caller that only catches rejections reports nothing while the
    // message quietly went nowhere.
    fetchMock.mockResolvedValue(jsonResponse(409, { ok: false, error: 'slot agent mismatch' }))
    const receipt = await sendTurn({ message: 'hi', slot: 'chat-1' })
    expect(receipt.status).toBe('refused')
    expect(receipt.reason).toBe('slot agent mismatch')
  })

  it('treats a bodyless / unreadable NON-2XX as refused (the status line survives a mangled response)', async () => {
    fetchMock.mockResolvedValue(new Response('gateway timeout', { status: 504 }))
    const receipt = await sendTurn({ message: 'hi', slot: 'chat-1' })
    expect(receipt.status).toBe('refused')
    expect(receipt.reason).toBeUndefined()
    expect(receipt.body).toEqual({})
  })

  it('classifies an unreadable 2XX as unknown, never as a refusal', async () => {
    // The request WAS accepted and only the answer is mangled (truncated body,
    // proxy cut-off). Reporting this as a failure hands the payload back and
    // invites a retry that duplicates a delivered turn -- the exact defect
    // readSendReceipt exists to prevent. Callers must act on nothing.
    fetchMock.mockResolvedValue(new Response('{"ok": true, "run_', { status: 200, headers: { 'Content-Type': 'application/json' } }))
    const receipt = await sendTurn({ message: 'hi', slot: 'chat-1' })
    expect(receipt.status).toBe('unknown')
    expect(receipt.body).toEqual({})
  })

  it('still queues a whitespace-free non-empty message', async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, { ok: true, queued: true }))
    const receipt = await sendTurn({ message: '  spaced  ', slot: 'chat-1' })
    expect(receipt.status).toBe('queued')
  })

  it('maps a transport rejection (no response -- delivery indeterminate) to transport-error', async () => {
    fetchMock.mockRejectedValue(new TypeError('Failed to fetch'))
    const receipt = await sendTurn({ message: 'hi', slot: 'chat-1' })
    expect(receipt.status).toBe('transport-error')
    expect(receipt.body).toEqual({})
  })

  it('maps the abort deadline to response-late, NOT to a failure', async () => {
    vi.useFakeTimers()
    // A hung POST: resolve never comes; reject only when the signal aborts.
    fetchMock.mockImplementation((_url: string, init: RequestInit) =>
      new Promise((_resolve, reject) => {
        init.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))
      }))
    const pending = sendTurn({ message: 'hi', slot: 'chat-1' })
    await vi.advanceTimersByTimeAsync(SEND_ABORT_MS)
    const receipt = await pending
    expect(receipt.status).toBe('response-late')
  })

  it('maps a deadline while reading an accepted response body to response-late', async () => {
    vi.useFakeTimers()
    // Headers arrived with a 2xx, but the body never completes. Real fetch
    // rejects response.json() when the request signal aborts; model that exact
    // second phase so readSendReceipt's unreadable-body catch cannot erase the
    // deadline signal and strand a caller's already-cleared input.
    fetchMock.mockImplementation((_url: string, init: RequestInit) =>
      Promise.resolve({
        ok: true,
        json: () => new Promise((_resolve, reject) => {
          init.signal?.addEventListener(
            'abort',
            () => reject(new DOMException('aborted', 'AbortError')),
            { once: true },
          )
        }),
      }))

    const pending = sendTurn({ message: 'hi', slot: 'chat-1' })
    await vi.advanceTimersByTimeAsync(SEND_ABORT_MS)
    await expect(pending).resolves.toEqual({ status: 'response-late', body: {} })
  })

  it('does not fire the deadline before SEND_ABORT_MS', async () => {
    vi.useFakeTimers()
    let settled = false
    fetchMock.mockImplementation((_url: string, init: RequestInit) =>
      new Promise((_resolve, reject) => {
        init.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))
      }))
    const pending = sendTurn({ message: 'hi', slot: 'chat-1' }).then((r) => { settled = true; return r })
    await vi.advanceTimersByTimeAsync(SEND_ABORT_MS - 1)
    expect(settled).toBe(false)
    await vi.advanceTimersByTimeAsync(1)
    await pending
    expect(settled).toBe(true)
  })

  // The gateway answers a person's steer only once its turn's prompt is in flight
  // (`hold_until_prompt_in_flight`), which can be later than an ordinary send's
  // deadline. Giving up first would hand the text back while the steer still lands.
  it.each([true, 'auto' as const])('waits past the plain deadline for the answer to a steer=%s', async (steer) => {
    vi.useFakeTimers()
    fetchMock.mockImplementation((_url: string, init: RequestInit) =>
      new Promise((resolve, reject) => {
        const answer = setTimeout(() => resolve(jsonResponse(200, { ok: true, steered: true })), SEND_ABORT_MS + 5_000)
        init.signal?.addEventListener('abort', () => { clearTimeout(answer); reject(new DOMException('aborted', 'AbortError')) })
      }))
    const pending = sendTurn({ message: 'also Bern', slot: 'chat-1', steer })
    await vi.advanceTimersByTimeAsync(SEND_ABORT_MS + 5_000)
    await expect(pending).resolves.toEqual({ status: 'dispatched', body: { ok: true, steered: true } })
  })

  it('gives up on a steer at STEER_SEND_ABORT_MS, not before', async () => {
    vi.useFakeTimers()
    let settled = false
    fetchMock.mockImplementation((_url: string, init: RequestInit) =>
      new Promise((_resolve, reject) => {
        init.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))
      }))
    const pending = sendTurn({ message: 'also Bern', slot: 'chat-1', steer: true }).then((r) => { settled = true; return r })
    await vi.advanceTimersByTimeAsync(STEER_SEND_ABORT_MS - 1)
    expect(settled).toBe(false)
    await vi.advanceTimersByTimeAsync(1)
    await expect(pending).resolves.toEqual({ status: 'response-late', body: {} })
  })

  it('carries slot and meta onto the wire and targets the streaming endpoint', async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, { ok: true }))
    await sendTurn({ message: 'hi', slot: 'chat-9', meta: { sendId: 's-1' } })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [url, init] = fetchMock.mock.calls[0]
    expect(String(url)).toContain('/api/chat?ws=1')
    const wire = JSON.parse((init as RequestInit).body as string)
    expect(wire.slot).toBe('chat-9')
    expect(wire.meta).toEqual({ sendId: 's-1' })
    // Flags a surface did not set do not appear on the wire at all.
    expect(wire).not.toHaveProperty('steer')
    expect(wire).not.toHaveProperty('color_theme')
  })

  it('carries the steer flag and the colour theme onto the same endpoint (ChatPage\'s send and steer paths)', async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, { ok: true, steered: true }))
    const receipt = await sendTurn({ message: 'now', slot: 'chat-9', steer: true, colorTheme: 'dusk' })
    const [url, init] = fetchMock.mock.calls[0]
    expect(String(url)).toContain('/api/chat?ws=1')
    const wire = JSON.parse((init as RequestInit).body as string)
    expect(wire.steer).toBe(true)
    expect(wire.color_theme).toBe('dusk')
    // A steer is classified like any send; `steered` rides the body.
    expect(receipt.status).toBe('dispatched')
    expect(receipt.body.steered).toBe(true)
  })

  describe('wire seam', () => {
    it('routes the POST through an injected wire instead of the dashboard client, with the deadline signal attached', async () => {
      const wire = vi.fn().mockResolvedValue(jsonResponse(200, { ok: true, mid: 'm-1' }))
      const receipt = await sendTurn({ message: 'hi', slot: 'chat-2', meta: { k: 1 }, wire })
      expect(fetchMock).not.toHaveBeenCalled()
      expect(wire).toHaveBeenCalledTimes(1)
      const [payload, signal] = wire.mock.calls[0]
      expect(payload).toEqual({ message: 'hi', slot: 'chat-2', meta: { k: 1 } })
      expect(signal).toBeInstanceOf(AbortSignal)
      expect(receipt).toEqual({ status: 'dispatched', body: { ok: true, mid: 'm-1' } })
    })

    it("classifies an injected wire's resolved non-2xx as refused and its rejection as transport-error", async () => {
      const refusing = vi.fn().mockResolvedValue(jsonResponse(403, { error: 'not permitted' }))
      expect(await sendTurn({ message: 'hi', wire: refusing })).toMatchObject({ status: 'refused', reason: 'not permitted' })
      const failing = vi.fn().mockRejectedValue(new TypeError('Failed to fetch'))
      expect(await sendTurn({ message: 'hi', wire: failing })).toEqual({ status: 'transport-error', body: {} })
    })

    it('fires the deadline through the injected wire and reads an AbortError as response-late', async () => {
      vi.useFakeTimers()
      const wire = vi.fn().mockImplementation((_p: unknown, signal: AbortSignal) =>
        new Promise((_resolve, reject) => {
          signal.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))
        }))
      const pending = sendTurn({ message: 'hi', wire })
      await vi.advanceTimersByTimeAsync(SEND_ABORT_MS)
      await expect(pending).resolves.toEqual({ status: 'response-late', body: {} })
    })
  })
})

// A steer's ledger record can fail in the background, and its WS failure frame
// can land before the send's own `ledger_pending` receipt. Both steer callers
// clear the old note on submit, so the pending receipt never erases a new one.
describe('crew steer notice across a send', () => {
  const PENDING = { ok: true, ledger_event: null, ledger_error: null, ledger_pending: true }

  // Unmount the read hooks first, so the clear is not a state update they see.
  afterEach(() => { cleanup(); clearCrewSteerNotice('w1') })

  it.each([
    ['sendTurn', () => sendTurn({ message: 'hi', slot: 'w1' })],
    ['crewWorkerSteer', () => api.crewWorkerSteer('root', 'w1', 'hi')],
  ])('%s: a failure frame that beats its pending receipt keeps the note', async (_name, send) => {
    fetchMock.mockImplementation(async () => {
      // The frame from useWebSocket arrives while the POST is still out.
      noteCrewSteerReceipt('w1', { ledger_error: 'crew_log_off' })
      return jsonResponse(200, PENDING)
    })
    await send()
    expect(crewSteerNoticeFor('w1')).toBe('crew_log_off')
  })

  it.each([
    ['sendTurn', () => sendTurn({ message: 'hi', slot: 'w1' })],
    ['crewWorkerSteer', () => api.crewWorkerSteer('root', 'w1', 'hi')],
  ])('%s: a new submit clears an old note', async (_name, send) => {
    noteCrewSteerReceipt('w1', { ledger_error: 'crew_log_off' })
    fetchMock.mockResolvedValue(jsonResponse(200, PENDING))
    await send()
    expect(crewSteerNoticeFor('w1')).toBe('')
  })
})

function crewSteerNoticeFor(slot: string): string {
  return renderHook(() => useCrewSteerNotice(slot)).result.current
}
