// The Connections page's mint feed stops for the owner gate's refusal only: a 403
// whose body code is `owner_only` (not a lapsed session's 403) or a 401 whose body
// code is `stale_session_reauth`. Every other failure keeps polling. A refused feed
// has no timer: it asks again on a caller change, on this tab's own Connect, and,
// after a 403, once when another sign-in starts. The owner's own sign-in makes the
// same calls in the same order as before. The api mock records every call the page
// makes; the McpTab stub follows ConnectionsPage.signInRefusal.test.tsx.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, within } from '@testing-library/react'
import { ApiError } from '../api/apiError'
import { CALLER_CHANGED_EVENT } from '../api/callerChannel'

const { calls, impl } = vi.hoisted(() => ({ calls: [] as string[], impl: {} as Record<string, (...a: unknown[]) => unknown> }))

vi.mock('../api/client', async () => ({
  ApiError: (await import('../api/apiError')).ApiError,
  api: new Proxy({}, {
    get: (_t, name: string) => (...a: unknown[]) => {
      calls.push(name)
      const fn = impl[name]
      return fn ? fn(...a) : Promise.resolve({})
    },
  }),
}))

vi.mock('../pages/overview/McpTab', () => ({
  default: () => null,
}))

import { mount, card, deferred, server, SIGN_IN } from './ConnectionsPage.coverageTestUtils'

const OWNER_ONLY = '{"error": "owner authorization required", "code": "owner_only"}'
const STALE = '{"error": "this session predates the configured owner; sign in again", "code": "stale_session_reauth"}'
const WAITING = { slug: 'notion', state: 'waiting', oauth_url: 'https://example.com/approve', token: 'tokA' }
const REFUSALS = {
  'a 403 owner_only': () => new ApiError(403, 'owner authorization required', OWNER_ONLY),
  'a 401 stale_session_reauth': () => new ApiError(401, 'this session predates the configured owner', STALE),
}
const mintStateCalls = () => calls.filter(name => name === 'connectionsMintState').length
const link = () => within(card('notion')).queryByRole('link', { name: /Open again|Open the page/ })
// Driven on fake time that never advances by itself, so every call count is exact.
const step = async (ms: number) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms) }) }

let visibility: DocumentVisibilityState = 'visible'
const setVisibility = (next: DocumentVisibilityState) => {
  visibility = next
  document.dispatchEvent(new Event('visibilitychange'))
}

function gateway(over: Record<string, (...a: unknown[]) => unknown> = {}) {
  for (const key of Object.keys(impl)) delete impl[key]
  Object.assign(impl, {
    mcpServers: async () => [server({ status: 'needs_auth' })],
    mcpProbe: async () => [],
    connectionsPremint: async () => ({ ok: true, preminting: [] }),
    connectionsStatus: async () => ({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'awaiting_consent', grantPresent: false }],
    }),
    connectionsAppManifests: async () => ({ schema_version: 1, apps: {} }),
    connectionsOAuthClients: async () => ({ clients: [] }),
    ...over,
  })
}

/** A gateway whose gate answers `refusal` until `caller.owner` turns true. */
function refusingGateway(refusal: () => Error, caller: { owner: boolean }, signIn: { open: boolean }) {
  gateway({
    connectionsStatus: async () => ({
      schema_version: 1,
      connections: [{ slug: 'notion', status: signIn.open ? 'awaiting_consent' : 'not_connected', grantPresent: false }],
    }),
    connectionsMint: async () => {
      if (!caller.owner) throw refusal()
      signIn.open = true
      return { ok: true, slug: 'notion', state: 'minting', token: 'tokA' }
    },
    connectionsMintState: async () => {
      if (!caller.owner) throw refusal()
      return signIn.open ? WAITING : { slug: 'notion', state: 'idle' }
    },
  })
}

beforeEach(() => {
  calls.length = 0
  visibility = 'visible'
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => visibility })
  vi.useFakeTimers()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('the mint feed for a session the owner gate refuses', () => {
  it('drops the previous caller’s link even if its outstanding read finishes later', async () => {
    const previous = deferred<typeof WAITING>()
    const current = deferred<typeof WAITING>()
    const read = vi.fn().mockResolvedValueOnce(WAITING).mockReturnValueOnce(previous.promise).mockReturnValue(current.promise)
    gateway({ connectionsMintState: read })
    mount()
    await step(100)
    await step(100)
    expect(link()).not.toBeNull()
    await step(2_000)
    expect(read).toHaveBeenCalledTimes(2)
    act(() => { window.dispatchEvent(new Event(CALLER_CHANGED_EVENT)) })
    expect(link()).toBeNull()
    previous.resolve(WAITING)
    await step(100)
    expect(link()).toBeNull()
  })

  it.each(Object.entries(REFUSALS))('settles a local wait from status after %s without cancelling it', async (_label, refusal) => {
    let status = 'not_connected'
    gateway({
      connectionsStatus: async () => ({ connections: [{ slug: 'github', status, grantPresent: false }] }),
      connectionsMint: async () => {
        status = 'awaiting_consent'
        return { ok: true, slug: 'github', state: 'minting', token: 'tokG' }
      },
      connectionsMintState: async () => { throw refusal() },
    })
    mount()
    await step(100)
    fireEvent.click(within(card('github')).getByRole('button', { name: SIGN_IN }))
    await step(100)
    await step(100)
    expect(mintStateCalls()).toBe(1)
    expect(card('github')).toHaveAttribute('data-state', 'waiting-for-approval')
    await step(30_000)
    expect(card('github')).toHaveAttribute('data-state', 'waiting-for-approval')
    status = 'not_connected'
    await step(30_000)
    expect(card('github')).not.toHaveAttribute('data-state', 'waiting-for-approval')
    expect(calls).not.toContain('connectionsCancel')
  })

  it.each(Object.entries(REFUSALS))('stops after %s and asks nothing more while the tab is hidden, shown or peeked at', async (_label, refusal) => {
    gateway({ connectionsMintState: () => Promise.reject(refusal()) })
    mount()
    await step(100)
    expect(mintStateCalls()).toBe(1)
    for (let t = 0; t < 600_000; t += 2_000) {
      setVisibility(t % 10_000 === 0 ? 'visible' : 'hidden')
      await step(2_000)
    }
    setVisibility('visible')
    await step(60_000)
    expect(mintStateCalls()).toBe(1)
    expect(link()).toBeNull()
    // The card still shows the owner's sign-in as under way, from the status feed.
    expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval')
  })

  it.each(Object.entries(REFUSALS))('after %s, asks once on a caller change and shows the link the gate then gives', async (_label, refusal) => {
    const caller = { owner: false }
    refusingGateway(refusal, caller, { open: true })
    mount()
    await step(100)
    await step(10_000)
    expect(mintStateCalls()).toBe(1)
    caller.owner = true
    act(() => { window.dispatchEvent(new Event(CALLER_CHANGED_EVENT)) })
    await step(100)
    expect(mintStateCalls()).toBe(2)
    expect(link()).not.toBeNull()
    // Back on the two-second poll.
    await step(4_000)
    expect(mintStateCalls()).toBe(4)
  })

  it.each(Object.entries(REFUSALS))('after %s, a caller change to another refused caller asks once and stops again', async (_label, refusal) => {
    gateway({ connectionsMintState: () => Promise.reject(refusal()) })
    mount()
    await step(100)
    act(() => { window.dispatchEvent(new Event(CALLER_CHANGED_EVENT)) })
    await step(100)
    await step(60_000)
    expect(mintStateCalls()).toBe(2)
    expect(link()).toBeNull()
  })

  it.each(Object.entries(REFUSALS))('after %s, keeps a caller change heard with no sign-in waiting, and Connect then shows the link at once', async (_label, refusal) => {
    const caller = { owner: false }
    const window_ = { open: true }
    refusingGateway(refusal, caller, window_)
    mount()
    await step(100)
    expect(mintStateCalls()).toBe(1)
    // The sign-in that was waiting ends; the next status read says so.
    window_.open = false
    await step(30_000)
    caller.owner = true
    act(() => { window.dispatchEvent(new Event(CALLER_CHANGED_EVENT)) })
    await step(100)
    const before = mintStateCalls()
    fireEvent.click(within(card('notion')).getByRole('button', { name: SIGN_IN }))
    await step(100)
    await step(100)
    expect(mintStateCalls()).toBeGreaterThan(before)
    expect(link()).not.toBeNull()
  })

  it.each(Object.entries(REFUSALS))('after %s, a Connect the gate lets through restarts the feed with no caller change heard', async (_label, refusal) => {
    const caller = { owner: false }
    const window_ = { open: true }
    refusingGateway(refusal, caller, window_)
    mount()
    await step(100)
    window_.open = false
    await step(30_000)
    // The caller became the owner on a road that sends no event.
    caller.owner = true
    fireEvent.click(within(card('notion')).getByRole('button', { name: SIGN_IN }))
    await step(100)
    await step(100)
    expect(link()).not.toBeNull()
  })

  it('after a 403 on one provider, Connect on another asks that provider only and keeps its poll', async () => {
    const caller = { owner: false }
    const githubWaits = { open: false }
    gateway({
      connectionsStatus: async () => ({
        schema_version: 1,
        connections: [
          { slug: 'notion', status: 'awaiting_consent', grantPresent: false },
          { slug: 'github', status: githubWaits.open ? 'awaiting_consent' : 'not_connected', grantPresent: false },
        ],
      }),
      connectionsMint: async () => {
        if (!caller.owner) throw REFUSALS['a 403 owner_only']()
        githubWaits.open = true
        return { ok: true, slug: 'github', state: 'minting', token: 'tokG' }
      },
      connectionsMintState: async (slug: unknown) => {
        // The api client answers notion from the refusal it kept for 60 s.
        if (!caller.owner || slug === 'notion') throw REFUSALS['a 403 owner_only']()
        return { slug: 'github', state: 'waiting', oauth_url: 'https://example.com/g', token: 'tokG' }
      },
    })
    mount()
    await step(100)
    expect(mintStateCalls()).toBe(1)
    caller.owner = true
    fireEvent.click(within(card('github')).getByRole('button', { name: SIGN_IN }))
    await step(100)
    await step(100)
    const asked = () => calls.filter(name => name === 'connectionsMintState').length
    const atConnect = asked()
    await step(10_000)
    // github polls every 2 s; notion is not asked again.
    expect(asked() - atConnect).toBe(5)
    expect(within(card('github')).queryByRole('link', { name: /Open again|Open the page/ })).not.toBeNull()
  })

  it('after a 403, asks once when another sign-in starts, and stops again on its refusal', async () => {
    const window_ = { open: true }
    gateway({
      connectionsStatus: async () => ({
        schema_version: 1,
        connections: [{ slug: 'notion', status: window_.open ? 'awaiting_consent' : 'not_connected', grantPresent: false }],
      }),
      connectionsMintState: () => Promise.reject(REFUSALS['a 403 owner_only']()),
    })
    mount()
    await step(100)
    window_.open = false
    await step(30_000)
    expect(mintStateCalls()).toBe(1)
    window_.open = true
    await step(30_000)
    await step(100)
    expect(mintStateCalls()).toBe(2)
    await step(120_000)
    expect(mintStateCalls()).toBe(2)
  })

  it('after a 401 stale_session_reauth, does not ask when another sign-in starts', async () => {
    const window_ = { open: true }
    gateway({
      connectionsStatus: async () => ({
        schema_version: 1,
        connections: [{ slug: 'notion', status: window_.open ? 'awaiting_consent' : 'not_connected', grantPresent: false }],
      }),
      connectionsMintState: () => Promise.reject(REFUSALS['a 401 stale_session_reauth']()),
    })
    mount()
    await step(100)
    window_.open = false
    await step(30_000)
    window_.open = true
    await step(150_000)
    expect(mintStateCalls()).toBe(1)
  })
})

describe('every other failure of the mint feed', () => {
  it.each([
    ['a 403 lts_gate_closed', () => new ApiError(403, 'Forbidden', '{"error": "sign in to Kiro", "code": "lts_gate_closed"}')],
    ['a 403 caller_unattributable', () => new ApiError(403, 'Forbidden', '{"error": "unattributable", "code": "caller_unattributable"}')],
    ['a 403 HTML page with no code', () => new ApiError(403, 'Forbidden', '<html><body>403 Forbidden</body></html>')],
    ['a 403 with no body', () => new ApiError(403, 'Forbidden', '')],
    ['a lapsed session 403', () => new ApiError(403, 'owner authorization required', OWNER_ONLY, true)],
    ['a 403 carrying the stale code', () => new ApiError(403, 'Forbidden', STALE)],
    ['a 401 carrying the owner_only code', () => new ApiError(401, 'Unauthorized', OWNER_ONLY)],
    ['a 401', () => new ApiError(401, 'Unauthorized', '{"error": "Token required", "code": "forbidden"}')],
    ['a 500', () => new ApiError(500, 'Internal Server Error', '500 Internal Server Error')],
    ['a network error', () => new TypeError('Failed to fetch')],
  ])('keeps polling after %s, and the next answer shows its link', async (_label, failure) => {
    let first = true
    gateway({
      connectionsMintState: async () => {
        if (first) { first = false; throw failure() }
        return WAITING
      },
    })
    mount()
    await step(100)
    for (let i = 0; i < 5; i += 1) await step(2_000)
    await step(100)
    // One failed poll at mount, then one every 2 s: the same count as main's page code.
    expect(mintStateCalls()).toBe(6)
    expect(link()).not.toBeNull()
  })
})

describe("the owner's own sign-in", () => {
  it('makes the same calls, in the same order, from Connect to connected', async () => {
    let installed = false
    let mint: Record<string, unknown> = { slug: 'notion', state: 'minting', token: 'tok1' }
    let status = 'not_connected'
    gateway({
      mcpServers: async () => (installed ? [server({ status: status === 'connected' ? 'ok' : 'needs_auth' })] : []),
      mcpProbe: async () => (installed ? [server({ status: status === 'connected' ? 'ok' : 'needs_auth' })] : []),
      mcpCustomAdd: async () => { installed = true; return { ok: true, added: ['notion'], enabled: true } },
      connectionsStatus: async () => ({
        schema_version: 1,
        connections: [{ slug: 'notion', status, grantPresent: status === 'connected' }],
      }),
      connectionsMint: async () => ({ ok: true, slug: 'notion', state: 'minting', token: 'tok1' }),
      connectionsMintState: async () => mint,
      connectionsTest: async () => ({ schema_version: 1, slug: 'notion', verdict: 'usable', code: 'tools_available', toolCount: 2 }),
    })
    mount()
    await step(100)
    fireEvent.click(within(card('notion')).getByRole('button', { name: SIGN_IN }))
    await step(100)
    await step(2_000)
    mint = { slug: 'notion', state: 'waiting', oauth_url: 'https://example.com/approve', token: 'tok1' }
    status = 'awaiting_consent'
    await step(2_000)
    await step(100)
    expect(link()).not.toBeNull()
    mint = { slug: 'notion', state: 'granted', token: 'tok1' }
    status = 'connected'
    await step(2_000)
    await step(100)
    expect(card('notion')).toHaveAttribute('data-state', 'connected')
    expect(calls).toEqual(OWNER_SIGN_IN_CALLS)
  })
})

/** Recorded once on main's page code (origin/main a38042b7c85); the page must make
 *  exactly these calls. */
const OWNER_SIGN_IN_CALLS: string[] = [
  'connectionsOAuthClients',
  'connectionsAppManifests',
  'mcpServers',
  'connectionsStatus',
  'connectionsPremint',
  'themes',
  'themeBoot',
  'mcpCustomAdd',
  'connectionsMint',
  'mcpProbe',
  'mcpServers',
  'mcpServers',
  'connectionsMintState',
  'connectionsMintState',
  'connectionsMintState',
  'mcpServers',
  'connectionsMintState',
  'mcpProbe',
  'connectionsStatus',
  'viewerOwnerOk',
  'mcpServers',
]
