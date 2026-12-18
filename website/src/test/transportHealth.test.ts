/**
 * api/transportHealth: which failures count as "the gateway cannot be reached",
 * the one shared retry time, and the hold-then-probe rule for reads.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  getTransportOutage,
  hidesHandoff,
  holdRead,
  isGatewayRequest,
  isOutageMessage,
  noteTransportRejection,
  noteTransportResponse,
  retryAfterMs,
  retryTransportNow,
  sharedRetryDelayMs,
  sharedWaitMs,
  transportFailureCause,
} from '../api/transportHealth'
import { friendlyErrText, toApiError } from '../api/apiError'

const RELAY_429 = '{"reason":"rate_limited","message":"Too many requests. Slow down."}'
const EDGE_429 = '{"message":"Rate exceeded","throttlingReasons":null}'

const answer = (status: number, body: string, headers: Record<string, string> = {}): Response =>
  new Response(body, { status, headers })

describe('transportFailureCause', () => {
  it.each([
    [429, RELAY_429, 'relay_rate_limited'],
    [429, EDGE_429, 'edge_rate_limited'],
    [429, '', 'rate_limited'],
    [429, '<html>slow down</html>', 'rate_limited'],
    [503, '{"reason":"crew_not_connected"}', 'relay_offline'],
    [502, '<!DOCTYPE html><title>Bad Gateway</title>', 'proxy_unavailable'],
    [503, '', 'proxy_unavailable'],
  ])('%i %s is %s', (status, body, cause) => {
    expect(transportFailureCause(status, body)).toBe(cause)
  })

  it.each([
    [429, '{"error":"Channel limit reached.","code":"channel_limit_reached"}'],
    [429, '{"error":"slot cap","code":"slot_cap_reached"}'],
    [503, '{"error":"instances unavailable","code":"instances_unavailable"}'],
    [503, 'could not persist UI preferences'],
    [504, '<html>Gateway Timeout</html>'],
    [500, '<html>boom</html>'],
    [404, ''],
  ])('the gateway answered %i %s itself, so it is that panel\'s failure', (status, body) => {
    expect(transportFailureCause(status, body)).toBeNull()
  })
})

describe('retry timing', () => {
  it('reads Retry-After as seconds or a date and clamps it to a minute', () => {
    expect(retryAfterMs('30')).toBe(30_000)
    expect(retryAfterMs('600')).toBe(60_000)
    const now = Date.parse('2026-12-10T12:00:00.000Z')
    expect(retryAfterMs('Thu, 10 Dec 2026 12:00:10 GMT', now)).toBe(10_000)
    expect(retryAfterMs('soon')).toBeNull()
    expect(retryAfterMs(null)).toBeNull()
  })

  it('doubles from 2 s, never waits less than Retry-After, caps at 60 s', () => {
    expect([0, 1, 2, 3, 4, 5, 6].map(r => sharedWaitMs(r, null))).toEqual([2_000, 4_000, 8_000, 16_000, 32_000, 60_000, 60_000])
    expect([0, 3, 4].map(r => sharedWaitMs(r, 30_000))).toEqual([30_000, 30_000, 32_000])
  })
})

describe('the outage state', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-12-10T12:00:00Z'))
  })
  afterEach(() => vi.useRealTimers())

  it('starts on a relay 429, waits for its Retry-After, and keeps the message', async () => {
    await noteTransportResponse('/api/chat/folders', answer(429, RELAY_429, { 'Retry-After': '30' }), Date.now())
    const outage = getTransportOutage()
    expect(outage?.cause).toBe('relay_rate_limited')
    expect(outage!.retryAt - Date.now()).toBe(30_000)
    expect(isOutageMessage(outage, `Could not load: ${outage!.messages[0]}`)).toBe(true)
    expect(isOutageMessage(outage, 'Something else broke')).toBe(false)
  })

  it('an empty or whitespace-only proxy page records no message, so no notice that names the status matches', async () => {
    await noteTransportResponse('/api/a', answer(503, ' \n'), Date.now())
    await noteTransportResponse('/api/b', answer(502, ''), Date.now())
    const outage = getTransportOutage()
    expect(outage?.cause).toBe('proxy_unavailable')
    expect(outage?.messages).toEqual([])
    expect(isOutageMessage(outage, 'A server in front of your Crew answered HTTP 503.')).toBe(false)
    expect(isOutageMessage(outage, 'Could not load: HTTP 503')).toBe(false)
  })

  it('an HTML proxy page records its sentence, and matches only a notice that ends with it', async () => {
    await noteTransportResponse('/api/a', answer(502, '<!DOCTYPE html><title>Bad Gateway</title>'), Date.now())
    const outage = getTransportOutage()
    expect(outage?.messages).toHaveLength(1)
    const [sentence] = outage!.messages
    expect(sentence).toBe('The server is temporarily unavailable (HTTP 502) Waiting for your Crew to answer.')
    expect(isOutageMessage(outage, `Could not load: ${sentence}`)).toBe(true)
    // The same cause without the waiting sentence (a write's message) is not the outage.
    expect(isOutageMessage(outage, 'The server is temporarily unavailable (HTTP 502)')).toBe(false)
  })

  it('marks a refused read, so its error carries the recorded message; a refused write carries neither', async () => {
    const read = answer(429, RELAY_429)
    await noteTransportResponse('/api/chat/folders', read, Date.now())
    const write = answer(429, RELAY_429)
    await noteTransportResponse('/api/chat/mode', write, Date.now(), undefined, false)
    const outage = getTransportOutage()
    const readError = await toApiError(read)
    expect(outage?.messages).toEqual([readError.message])
    expect(readError.message).toBe(`${friendlyErrText(429, RELAY_429)} Waiting for your Crew to answer.`)
    const writeError = await toApiError(write)
    expect(writeError.message).toBe(friendlyErrText(429, RELAY_429))
    expect(isOutageMessage(outage, writeError.message)).toBe(false)
  })

  it('a held read carries the same message as the read it repeats', async () => {
    await noteTransportResponse('/api/a', answer(429, RELAY_429, { 'Retry-After': '5' }), Date.now())
    const held = holdRead('/api/b') as { held: Promise<Response> }
    const error = await toApiError(await held.held)
    expect(getTransportOutage()?.messages).toEqual([error.message])
    expect(isOutageMessage(getTransportOutage(), error.message)).toBe(true)
  })

  it('marks a held read of a refused write without marking the write', async () => {
    const write = answer(429, RELAY_429)
    await noteTransportResponse('/api/chat/mode', write, Date.now(), undefined, false)
    expect(getTransportOutage()?.messages).toEqual([])

    const held = holdRead('/api/chat/folders') as { held: Promise<Response> }
    const error = await toApiError(await held.held)
    expect(error.message).toBe(`${friendlyErrText(429, RELAY_429)} Waiting for your Crew to answer.`)
    const outage = getTransportOutage()
    expect(outage?.messages).toEqual([error.message])
    expect(isOutageMessage(outage, error.message)).toBe(true)

    const again = holdRead('/api/chat/folders') as { held: Promise<Response> }
    expect((await toApiError(await again.held)).message).toBe(error.message)
    expect(getTransportOutage()).toBe(outage)
    const writeError = await toApiError(write)
    expect(writeError.message).toBe(friendlyErrText(429, RELAY_429))
    expect(isOutageMessage(outage, writeError.message)).toBe(false)
  })

  it('a held read of a bodiless refusal stays unmarked, like the read it repeats', async () => {
    await noteTransportResponse('/api/a', answer(503, ''), Date.now())
    await noteTransportResponse('/api/b', answer(429, ''), Date.now())
    // The latest refusal is kept: a 429 with no body has a sentence, so it is marked.
    const held = holdRead('/api/c') as { held: Promise<Response> }
    expect((await toApiError(await held.held)).message).toMatch(/Waiting for your Crew to answer\.$/)
    // A bodiless 503 has only its bare status: no message, no mark.
    await noteTransportResponse('/api/d', answer(503, ''), Date.now())
    const bare = holdRead('/api/e') as { held: Promise<Response> }
    expect((await toApiError(await bare.held)).message).toBe('HTTP 503')
  })

  it('hides the hand-off for a refusal in front of the gateway, not for a network failure', async () => {
    expect(hidesHandoff(null)).toBe(false)
    noteTransportRejection('/api/a', new TypeError('Failed to fetch'), Date.now())
    expect(hidesHandoff(getTransportOutage())).toBe(false)
    await noteTransportResponse('/api/a', answer(429, RELAY_429), Date.now())
    expect(hidesHandoff(getTransportOutage())).toBe(true)
  })

  it('ignores a gateway-answered 429 or 503 and the routes the gateway forwards', async () => {
    await noteTransportResponse('/api/channels', answer(429, '{"error":"Channel limit reached."}'), Date.now())
    await noteTransportResponse('/api/ui-prefs', answer(503, 'could not persist UI preferences'), Date.now())
    await noteTransportResponse('/api/instances/abc/proxy/api/chat', answer(429, RELAY_429), Date.now())
    await noteTransportResponse('/apps/notes/api/list', answer(502, '<html>bad gateway</html>'), Date.now())
    expect(getTransportOutage()).toBeNull()
    expect(isGatewayRequest('/api/instances/abc/proxy/api/x')).toBe(false)
    expect(isGatewayRequest('/apps/notes/api/x')).toBe(false)
    expect(isGatewayRequest('https://example.com/api/x')).toBe(false)
  })

  it('a write starts the outage but records no message, so its notice keeps saying it failed', async () => {
    await noteTransportResponse('/api/chat/mode', answer(429, RELAY_429), Date.now(), undefined, false)
    expect(getTransportOutage()?.messages).toEqual([])
  })

  it('many failures in one window are one wait; a failed retry round backs off', async () => {
    const sent = Date.now()
    for (let i = 0; i < 15; i++) await noteTransportResponse(`/api/panel/${i}`, answer(429, EDGE_429), sent)
    expect(getTransportOutage()!.retryAt - Date.now()).toBe(2_000)
    vi.advanceTimersByTime(2_000)
    await noteTransportResponse('/api/panel/0', answer(429, EDGE_429), Date.now())
    expect(getTransportOutage()!.retryAt - Date.now()).toBe(4_000)
  })

  it('ends only on an answer to a request sent after the last failure', async () => {
    const before = Date.now()
    vi.advanceTimersByTime(10)
    await noteTransportResponse('/api/a', answer(429, RELAY_429), Date.now())
    await noteTransportResponse('/api/b', answer(200, '{}'), before)
    expect(getTransportOutage()).not.toBeNull()
    vi.advanceTimersByTime(10)
    await noteTransportResponse('/api/b', answer(200, '{}'), Date.now())
    expect(getTransportOutage()).toBeNull()
  })

  it('a network rejection starts one too; an abort does not', () => {
    noteTransportRejection('/api/a', new DOMException('aborted', 'AbortError'), Date.now())
    expect(getTransportOutage()).toBeNull()
    noteTransportRejection('/api/a', new TypeError('Failed to fetch'), Date.now())
    expect(getTransportOutage()?.cause).toBe('network')
    // A write rejected the same way carries the same "Failed to fetch", so no
    // card turns into a wait line for it.
    expect(getTransportOutage()?.messages).toEqual([])
    // Nothing asked for less traffic, so reads still go out.
    expect(holdRead('/api/b')).toBeNull()
  })

  it('holds reads until the retry time, then lets one probe out and holds the rest', async () => {
    expect(holdRead('/api/a')).toBeNull()
    await noteTransportResponse('/api/a', answer(429, RELAY_429, { 'Retry-After': '5' }), Date.now())
    const held = holdRead('/api/b')
    expect(held && 'held' in held).toBe(true)
    const replay = await (held as { held: Promise<Response> }).held
    expect(replay.status).toBe(429)
    expect(await replay.text()).toBe(RELAY_429)

    vi.advanceTimersByTime(5_000)
    const probe = holdRead('/api/b')
    expect(probe && 'done' in probe).toBe(true)
    const whileProbing = holdRead('/api/c')
    expect(whileProbing !== null && 'held' in whileProbing).toBe(true)
    await noteTransportResponse('/api/b', answer(429, RELAY_429), Date.now())
    const afterFailure = getTransportOutage()
    ;(probe as { done: () => void }).done()
    expect(getTransportOutage()).toBe(afterFailure)
    vi.setSystemTime(afterFailure!.retryAt)
    const next = holdRead('/api/c')
    expect(next !== null && 'done' in next).toBe(true)
  })

  it('backs off when a probe settles without changing the outage and permits the next probe', async () => {
    await noteTransportResponse('/api/a', answer(429, RELAY_429), Date.now())
    const retryAt = getTransportOutage()!.retryAt
    vi.setSystemTime(retryAt)
    const probe = holdRead('/api/health')
    expect(probe !== null && 'done' in probe).toBe(true)

    ;(probe as { done: () => void }).done()
    const nextRetryAt = getTransportOutage()!.retryAt
    expect(nextRetryAt).toBe(Date.now() + sharedWaitMs(1, null))
    expect(nextRetryAt).toBeGreaterThan(retryAt)
    const held = holdRead('/api/b')
    expect(held !== null && 'held' in held).toBe(true)

    vi.setSystemTime(nextRetryAt)
    const next = holdRead('/api/health')
    expect(next !== null && 'done' in next).toBe(true)
  })

  it('Retry ends the wait now and frees a probe that never got an answer', async () => {
    await noteTransportResponse('/api/a', answer(429, RELAY_429, { 'Retry-After': '30' }), Date.now())
    vi.advanceTimersByTime(30_000)
    const stuck = holdRead('/api/a')
    expect(stuck !== null && 'done' in stuck).toBe(true)
    retryTransportNow()
    expect(getTransportOutage()!.retryAt).toBe(Date.now())
    const next = holdRead('/api/b')
    expect(next !== null && 'done' in next).toBe(true)
    ;(stuck as { done: () => void }).done()
    expect(getTransportOutage()!.retryAt).toBe(Date.now())
    const held = holdRead('/api/c')
    expect(held !== null && 'held' in held).toBe(true)
  })

  it('a query retry of an outage failure waits for the shared time; another error keeps its own curve', async () => {
    expect(sharedRetryDelayMs({ status: 429, body: RELAY_429 })).toBeNull()
    await noteTransportResponse('/api/a', answer(429, RELAY_429, { 'Retry-After': '30' }), Date.now())
    const delay = sharedRetryDelayMs({ status: 429, body: RELAY_429 })!
    expect(delay).toBeGreaterThanOrEqual(30_000)
    expect(delay).toBeLessThan(30_500)
    expect(sharedRetryDelayMs({ status: 500, body: '{"error":"boom"}' })).toBeNull()
  })

  it('a query retry waits for the probe\'s answer rather than spending its retries during it', async () => {
    await noteTransportResponse('/api/a', answer(429, RELAY_429, { 'Retry-After': '5' }), Date.now())
    vi.advanceTimersByTime(5_000)
    holdRead('/api/probe')
    expect(sharedRetryDelayMs({ status: 429, body: RELAY_429 })).toBeGreaterThanOrEqual(1_000)
  })
})
