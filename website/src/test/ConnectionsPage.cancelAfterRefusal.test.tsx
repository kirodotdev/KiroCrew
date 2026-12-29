// Cancel after the mint feed was refused. The owner starts a Connect, the tab's
// caller changes to one the owner gate refuses, a status read hands the wait to
// the status feed, the caller changes back, and the owner presses Cancel in the
// same tab. Cancel must still take away only the entry that Connect added, and
// must still send the sign-in's token. The api mock records every call, as in
// ConnectionsPage.mintFeedRefused.test.tsx.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, within } from '@testing-library/react'
import { ApiError } from '../api/apiError'

const { calls, impl } = vi.hoisted(() => ({
  calls: [] as { name: string, args: unknown[] }[],
  impl: {} as Record<string, (...a: unknown[]) => unknown>,
}))

vi.mock('../api/client', async () => ({
  ApiError: (await import('../api/apiError')).ApiError,
  api: new Proxy({}, {
    get: (_t, name: string) => (...a: unknown[]) => {
      calls.push({ name, args: a })
      const fn = impl[name]
      return fn ? fn(...a) : Promise.resolve({})
    },
  }),
}))

vi.mock('../pages/overview/McpTab', () => ({
  default: () => null,
}))

import { mount, card, server, SIGN_IN } from './ConnectionsPage.coverageTestUtils'

const CALLER_CHANGED = 'mc-caller-changed'
const OWNER_ONLY = '{"error": "owner authorization required", "code": "owner_only"}'
// One act per second: React renders only when an act ends, so a refusal the
// feed records must reach the page before the next read is asked.
const step = async (ms: number) => {
  for (let left = ms; left > 0; left -= 1_000) {
    await act(async () => { await vi.advanceTimersByTimeAsync(Math.min(left, 1_000)) })
  }
}
const called = (name: string) => calls.filter(call => call.name === name)

/** The gateway: POST and the state read are owner-gated (the state read only
 *  when `gatedRead`, as this PR's GET is); the status feed answers anyone. */
function gateway({ installedAtStart, gatedRead }: { installedAtStart: boolean, gatedRead: boolean }) {
  const world = { owner: true, installed: installedAtStart, signIn: false }
  for (const key of Object.keys(impl)) delete impl[key]
  const refused = () => new ApiError(403, 'owner authorization required', OWNER_ONLY)
  Object.assign(impl, {
    mcpServers: async () => (world.installed ? [server({ status: 'needs_auth' })] : []),
    mcpProbe: async () => (world.installed ? [server({ status: 'needs_auth' })] : []),
    mcpCustomAdd: async () => {
      world.installed = true
      return { ok: true, added: ['notion'], enabled: true }
    },
    mcpApply: async (changes: unknown) => {
      if (JSON.stringify(changes).includes('"uninstall":true')) world.installed = false
      return { ok: true }
    },
    connectionsPremint: async () => ({ ok: true, preminting: [] }),
    connectionsStatus: async () => ({
      schema_version: 1,
      connections: [{ slug: 'notion', status: world.signIn ? 'awaiting_consent' : 'not_connected', grantPresent: false }],
    }),
    connectionsAppManifests: async () => ({ schema_version: 1, apps: {} }),
    connectionsOAuthClients: async () => ({ clients: [] }),
    connectionsMint: async () => {
      if (!world.owner) throw refused()
      world.signIn = true
      return { ok: true, slug: 'notion', state: 'minting', token: 'tokA' }
    },
    connectionsMintState: async () => {
      if (gatedRead && !world.owner) throw refused()
      return world.signIn
        ? { slug: 'notion', state: 'waiting', oauth_url: 'https://example.com/approve', token: 'tokA' }
        : { slug: 'notion', state: 'idle' }
    },
    connectionsCancel: async () => {
      world.signIn = false
      return { ok: true, slug: 'notion', dropped: true }
    },
  })
  return world
}

/** Connect as the owner, turn refused for 35 s (past a refused read and the
 *  status read after it), come back as the owner, then press Cancel. */
async function connectRefuseReturnCancel(world: { owner: boolean }) {
  mount()
  await step(100)
  fireEvent.click(within(card('notion')).getByRole('button', { name: SIGN_IN }))
  for (let i = 0; i < 5; i++) await step(100)
  expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval')
  world.owner = false
  act(() => { window.dispatchEvent(new Event(CALLER_CHANGED)) })
  await step(35_000)
  world.owner = true
  act(() => { window.dispatchEvent(new Event(CALLER_CHANGED)) })
  await step(500)
  expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval')
  fireEvent.click(within(card('notion')).getByRole('button', { name: /Cancel/ }))
  await step(500)
}

beforeEach(() => {
  calls.length = 0
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' })
  vi.useFakeTimers()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('Cancel after the mint feed was refused and the owner came back', () => {
  it.each([[true], [false]])('takes away the entry a first-time Connect added (gated read: %s)', async gatedRead => {
    const world = gateway({ installedAtStart: false, gatedRead })
    await connectRefuseReturnCancel(world)
    expect(called('mcpApply').map(call => call.args[0])).toEqual([[{ name: 'notion', uninstall: true }]])
    expect(world.installed).toBe(false)
    expect(called('connectionsCancel').map(call => call.args)).toEqual([['notion', 'tokA']])
    expect(called('connectionsDisconnect')).toEqual([])
  })

  it.each([[true], [false]])('takes away nothing for a server that was there before (gated read: %s)', async gatedRead => {
    const world = gateway({ installedAtStart: true, gatedRead })
    await connectRefuseReturnCancel(world)
    expect(called('mcpApply')).toEqual([])
    expect(world.installed).toBe(true)
    expect(called('connectionsCancel').map(call => call.args)).toEqual([['notion', 'tokA']])
    expect(called('connectionsDisconnect')).toEqual([])
  })
})
