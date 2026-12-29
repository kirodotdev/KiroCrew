import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { waitFor } from '@testing-library/react'
import { act } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { renderHookWithProviders, createTestStore } from './helpers'
import { useInstanceShortcuts } from '../hooks/useInstanceShortcuts'
import { IS_MAC, SHORTCUTS_ENABLED_KEY, INSTANCE_SHORTCUTS } from '../hooks/useKeyboardShortcuts'
import type { InstanceView, SsoStatus } from '../api/client'
import type { HostModel } from '../store/instancesSlice'

vi.mock('../api/client', () => {
  class ApiError extends Error {
    status: number
    constructor(status: number, message: string) {
      super(message)
      this.status = status
    }
  }
  return {
    ApiError,
    api: { listInstances: vi.fn(), connectInstance: vi.fn() },
  }
})
import { api, ApiError } from '../api/client'
vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => false) }))
import { isEmbeddedPane } from '../lib/embedded'
import { noteHostOrigin } from '../lib/hostRelay'
// The chord is Electron-only (browsers reserve ⌘/Ctrl+digit for tab switching).
// Top-level tests run with the shell mocked as Electron; the non-Electron
// embedded path is covered via host.electron=false (relayed flag).
vi.mock('../lib/electron', () => ({ isElectron: true, isMacElectron: false }))

const conn = (over: Partial<InstanceView> = {}): InstanceView => ({
  id: 'cd-1',
  name: 'Cloud One',
  ssh_host: 'cd-1-alias',
  remote_port: 7777,
  local_port: 7778,
  ttl: '20h',
  remote_bin: '',
  was_connected: false,
  status: { instance_id: 'cd-1', state: 'connected', local_port: 7778, remote_port: 7777 },
  ...over,
})

const okSso: SsoStatus = { state: 'ok', seconds_remaining: 72000, expires_at: null, reason: 'valid' }
const listResp = (instances: InstanceView[]) => ({ active: true, instances, warm_set_cap: 5, sso: okSso })

const hostModel = (over: Partial<HostModel> = {}): HostModel => ({
  tabs: [{ id: 'cd-1', name: 'Cloud One', sshHost: 'cd-1-alias', state: 'connected', unread: 0 }],
  activeId: 'cd-1',
  self: null,
  macInset: false,
  winInset: false,
  linuxInset: false,
  electron: true,
  expanded: false,
  ...over,
})

/** Dispatch the platform-correct instance-switch chord (⌘ mac / Ctrl else). */
function pressDigit(n: number, over: KeyboardEventInit = {}) {
  const init: KeyboardEventInit = {
    code: `Digit${n}`,
    key: String(n),
    metaKey: IS_MAC,
    ctrlKey: !IS_MAC,
    bubbles: true,
    cancelable: true,
    ...over,
  }
  const ev = new KeyboardEvent('keydown', init)
  act(() => { document.dispatchEvent(ev) })
  return ev
}

/** Wait for the ['instances'] query to resolve AND re-render the hook so its
 *  keydown closure captures the loaded tab list before we dispatch a chord. */
async function loaded() {
  await waitFor(() => expect(api.listInstances).toHaveBeenCalled())
  await act(async () => { await new Promise(r => setTimeout(r, 10)) })
}

/** Render the hook beside a read of the same ['instances'] query, so a test
 *  can wait for the query's settled error before it dispatches a chord. */
function renderWithQueryStatus(store: ReturnType<typeof createTestStore>) {
  return renderHookWithProviders(() => {
    useInstanceShortcuts()
    return useQueryClient().getQueryState(['instances'])?.status
  }, { store })
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(isEmbeddedPane).mockReturnValue(false)
  localStorage.clear()
})

describe('useInstanceShortcuts — top-level (Electron)', () => {
  const denial = (body: Record<string, string>) =>
    Object.assign(new ApiError(403, body.error), { body: JSON.stringify(body) })

  it('leaves the chord alone when the instances feature is off (instances_disabled 403)', async () => {
    vi.mocked(api.listInstances).mockRejectedValue(
      denial({ error: 'instances feature is disabled', code: 'instances_disabled' }),
    )
    const store = createTestStore({
      instances: { warm: {}, activeId: 'cd-1', mru: ['cd-1'], unread: {}, host: null },
    })
    const { result } = renderWithQueryStatus(store)
    await waitFor(() => expect(result.current).toBe('error'))

    const ev = pressDigit(1)
    expect(ev.defaultPrevented).toBe(false)
    expect(store.getState().instances.activeId).toBe('cd-1')
  })

  it('still switches to Local on an owner-only 403, which is not the feature being off', async () => {
    vi.mocked(api.listInstances).mockRejectedValue(
      denial({ error: 'non-owner identity rejected', code: 'owner_only' }),
    )
    const store = createTestStore({
      instances: { warm: {}, activeId: 'cd-1', mru: ['cd-1'], unread: {}, host: null },
    })
    const { result } = renderWithQueryStatus(store)
    await waitFor(() => expect(result.current).toBe('error'))

    const ev = pressDigit(1)
    expect(ev.defaultPrevented).toBe(true)
    expect(store.getState().instances.activeId).toBeNull()
  })

  it('digit 1 switches to Local (null pane)', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    const store = createTestStore({
      instances: { warm: { 'cd-1': { port: 7778, token: 't' } }, activeId: 'cd-1', mru: ['cd-1'], unread: {}, host: null },
    })
    renderHookWithProviders(() => useInstanceShortcuts(), { store })
    await loaded()

    pressDigit(1)
    expect(store.getState().instances.activeId).toBeNull()
  })

  it('switches nothing in a window that binds no chord (the desktop agent panel)', () => {
    const store = createTestStore({
      instances: { warm: { 'cd-1': { port: 7778, token: 't' } }, activeId: 'cd-1', mru: ['cd-1'], unread: {}, host: null },
    })
    renderHookWithProviders(() => useInstanceShortcuts(false), { store })

    const ev = pressDigit(1)
    expect(ev.defaultPrevented).toBe(false)
    expect(store.getState().instances.activeId).toBe('cd-1')
    expect(api.listInstances).not.toHaveBeenCalled()
  })

  it('digit 2 switches to the first remote instance (no reconnect when warm+live)', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    const store = createTestStore({
      instances: { warm: { 'cd-1': { port: 7778, token: 't' } }, activeId: null, mru: ['cd-1'], unread: {}, host: null },
    })
    renderHookWithProviders(() => useInstanceShortcuts(), { store })
    await loaded()

    pressDigit(2)
    expect(store.getState().instances.activeId).toBe('cd-1')
    await new Promise(r => setTimeout(r, 0))
    expect(api.connectInstance).not.toHaveBeenCalled()
  })

  it('digit 2 reconnects a not-yet-warm instance', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn({ was_connected: true, status: { instance_id: 'cd-1', state: 'error', remote_port: 7777 } })]))
    vi.mocked(api.connectInstance).mockResolvedValue({ instance_id: 'cd-1', state: 'connected', local_port: 7778, token: 'fresh' })
    const store = createTestStore({
      instances: { warm: {}, activeId: null, mru: [], unread: {}, host: null },
    })
    renderHookWithProviders(() => useInstanceShortcuts(), { store })
    await loaded()

    pressDigit(2)
    expect(store.getState().instances.activeId).toBe('cd-1')
    await waitFor(() => expect(api.connectInstance).toHaveBeenCalledWith('cd-1'))
    await waitFor(() => expect(store.getState().instances.warm['cd-1']).toEqual({ port: 7778, token: 'fresh' }))
  })

  it('ignores a digit with no matching pane (default NOT prevented)', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    const store = createTestStore({
      instances: { warm: { 'cd-1': { port: 7778, token: 't' } }, activeId: null, mru: ['cd-1'], unread: {}, host: null },
    })
    renderHookWithProviders(() => useInstanceShortcuts(), { store })
    await loaded()

    // Only Local + 1 remote exist (indices 1 and 2). Digit 5 has no pane.
    const ev = pressDigit(5)
    expect(store.getState().instances.activeId).toBeNull()
    expect(ev.defaultPrevented).toBe(false)
  })

  it('never claims a digit beyond the advertised registry range (no drift)', async () => {
    // 8 remotes would make every digit a valid pane index — but the shortcuts
    // modal only advertises INSTANCE_SHORTCUTS.length chords, and the handler
    // derives its range from the same registry, so the next digit must be ignored.
    const many = Array.from({ length: 8 }, (_, i) => conn({ id: `cd-${i + 1}`, name: `Cloud ${i + 1}`, status: { instance_id: `cd-${i + 1}`, state: 'connected', remote_port: 7777 }, was_connected: true }))
    vi.mocked(api.listInstances).mockResolvedValue(listResp(many))
    const store = createTestStore({
      instances: { warm: {}, activeId: null, mru: [], unread: {}, host: null },
    })
    renderHookWithProviders(() => useInstanceShortcuts(), { store })
    await loaded()

    // Digit 1 is the local pane, so digit d is remote d - 1; the 8 remotes above
    // make every digit up to 9 a valid pane index, and the registry must stop short.
    const last = INSTANCE_SHORTCUTS.length
    expect(last).toBeGreaterThan(1)
    expect(last).toBeLessThan(9)
    const ev = pressDigit(last + 1)
    expect(store.getState().instances.activeId).toBeNull()
    expect(ev.defaultPrevented).toBe(false)
    // ...while the last advertised digit still works.
    const lastId = `cd-${last - 1}`
    vi.mocked(api.connectInstance).mockResolvedValue({ instance_id: lastId, state: 'connected', local_port: 7778, token: 't5' })
    pressDigit(last)
    expect(store.getState().instances.activeId).toBe(lastId)
    // The cold tab reconnects; wait for the warm entry it writes before the test ends.
    await waitFor(() => expect(store.getState().instances.warm[lastId]).toEqual({ port: 7778, token: 't5' }))
  })

  it('does nothing when shortcuts are globally disabled', async () => {
    localStorage.setItem(SHORTCUTS_ENABLED_KEY, '0')
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    const store = createTestStore({
      instances: { warm: { 'cd-1': { port: 7778, token: 't' } }, activeId: null, mru: ['cd-1'], unread: {}, host: null },
    })
    renderHookWithProviders(() => useInstanceShortcuts(), { store })
    await loaded()

    pressDigit(2)
    expect(store.getState().instances.activeId).toBeNull()
  })

  it('ignores the chord when the wrong modifier is held', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    const store = createTestStore({
      instances: { warm: { 'cd-1': { port: 7778, token: 't' } }, activeId: null, mru: ['cd-1'], unread: {}, host: null },
    })
    renderHookWithProviders(() => useInstanceShortcuts(), { store })
    await loaded()

    // Alt+2 (chat-nav territory) must not switch instances.
    pressDigit(2, { metaKey: false, ctrlKey: false, altKey: true })
    expect(store.getState().instances.activeId).toBeNull()
  })
})

describe('useInstanceShortcuts — embedded pane (relay)', () => {
  const HUB = 'http://127.0.0.1:7777'
  beforeEach(() => {
    vi.mocked(isEmbeddedPane).mockReturnValue(true)
    noteHostOrigin(HUB)
  })
  afterEach(() => {
    noteHostOrigin(null)
  })

  it('relays the chord to the parent via mc-switch-instance (same channel as the click path)', () => {
    const post = vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    const store = createTestStore({
      instances: { warm: {}, activeId: null, mru: [], unread: {}, host: hostModel() },
    })
    renderHookWithProviders(() => useInstanceShortcuts(), { store })
    // Embedded panes never run the instances poll.
    expect(api.listInstances).not.toHaveBeenCalled()

    const ev1 = pressDigit(1)
    expect(post).toHaveBeenCalledWith(expect.objectContaining({ type: 'mc-switch-instance', id: null }), HUB)
    expect(ev1.defaultPrevented).toBe(true)

    const ev2 = pressDigit(2)
    expect(post).toHaveBeenCalledWith(expect.objectContaining({ type: 'mc-switch-instance', id: 'cd-1' }), HUB)
    expect(ev2.defaultPrevented).toBe(true)
    post.mockRestore()
  })

  it('sends nothing when the hub origin is unknown (fail closed, never \'*\')', () => {
    noteHostOrigin(null)
    const post = vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    const store = createTestStore({
      instances: { warm: {}, activeId: null, mru: [], unread: {}, host: hostModel() },
    })
    renderHookWithProviders(() => useInstanceShortcuts(), { store })

    pressDigit(2)
    expect(post).not.toHaveBeenCalled()
    post.mockRestore()
  })

  it('ignores a digit with no matching relayed tab', () => {
    const post = vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    const store = createTestStore({
      instances: { warm: {}, activeId: null, mru: [], unread: {}, host: hostModel() },
    })
    renderHookWithProviders(() => useInstanceShortcuts(), { store })

    const ev = pressDigit(4) // host has only 1 tab (indices 1-2 valid)
    expect(post).not.toHaveBeenCalled()
    expect(ev.defaultPrevented).toBe(false)
    post.mockRestore()
  })

  it('does not bind when the parent shell is not Electron (host.electron=false)', () => {
    const post = vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    const store = createTestStore({
      instances: { warm: {}, activeId: null, mru: [], unread: {}, host: hostModel({ electron: false }) },
    })
    renderHookWithProviders(() => useInstanceShortcuts(), { store })

    const ev = pressDigit(1)
    expect(post).not.toHaveBeenCalled()
    expect(ev.defaultPrevented).toBe(false)
    post.mockRestore()
  })

  it('does nothing before the parent relays a host model', () => {
    const post = vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    const store = createTestStore({
      instances: { warm: {}, activeId: null, mru: [], unread: {}, host: null },
    })
    renderHookWithProviders(() => useInstanceShortcuts(), { store })

    const ev = pressDigit(1)
    expect(post).not.toHaveBeenCalled()
    expect(ev.defaultPrevented).toBe(false)
    post.mockRestore()
  })
})

describe('useInstanceShortcuts — relay Crew tabs', () => {
  let chord: ((e: { type: string; endpointId: string; index: number }) => void) | null = null
  beforeEach(() => {
    chord = null
    ;(window as unknown as { relayCrewAPI?: unknown }).relayCrewAPI = {
      openPane: vi.fn(async () => ({ ok: true })),
      onPaneEvent: vi.fn((cb: typeof chord) => { chord = cb; return () => { chord = null } }),
    }
  })
  afterEach(() => {
    delete (window as unknown as { relayCrewAPI?: unknown }).relayCrewAPI
  })
  const relayStore = () => createTestStore({
    instances: {
      warm: { 'cd-1': { port: 7778, token: 't' } }, activeId: null, mru: ['cd-1'], unread: {}, host: null,
      relayTabs: [{ id: 'r1', name: 'Team One' }], relayLive: ['r1'], relayActive: null,
    },
  })

  it('the digit after the last SSH tab picks the relay tab, and leaves no instance active', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    const store = relayStore()
    renderHookWithProviders(() => useInstanceShortcuts(), { store })
    await loaded()
    expect(pressDigit(3).defaultPrevented).toBe(true)
    expect(store.getState().instances.relayActive).toBe('r1')
    expect(store.getState().instances.activeId).toBeNull()
    expect(pressDigit(4).defaultPrevented).toBe(false)
    pressDigit(2)
    expect(store.getState().instances.activeId).toBe('cd-1')
    expect(store.getState().instances.relayActive).toBeNull()
  })

  it("a chord main read inside the pane switches the same way, unless shortcuts are off", async () => {
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    const store = relayStore()
    renderHookWithProviders(() => useInstanceShortcuts(), { store })
    await loaded()
    act(() => chord?.({ type: 'chord', endpointId: 'r1', index: 2 }))
    expect(store.getState().instances.relayActive).toBe('r1')
    localStorage.setItem(SHORTCUTS_ENABLED_KEY, '0')
    act(() => chord?.({ type: 'chord', endpointId: 'r1', index: 0 }))
    expect(store.getState().instances.relayActive).toBe('r1')
    localStorage.removeItem(SHORTCUTS_ENABLED_KEY)
    act(() => chord?.({ type: 'chord', endpointId: 'r1', index: 0 }))
    expect(store.getState().instances.relayActive).toBeNull()
  })
})
