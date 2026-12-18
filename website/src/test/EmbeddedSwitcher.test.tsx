import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { screen, waitFor, act } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { renderWithProviders, createTestStore } from './helpers'
import { readIndexCss } from './indexCssSource'
import InstanceTabBar from '../components/InstanceTabBar'
import EmbeddedHostBridge, { parseHostModel } from '../components/EmbeddedHostBridge'
import type { HostModel } from '../store/instancesSlice'
import { getCrewPopoutHub, isDesktopAppPane, noteHostOrigin } from '../lib/hostRelay'

// Embedded panes never hit the instances API; mock it to a no-op so the import
// is inert and any accidental call is observable.
vi.mock('../api/client', () => ({
  ApiError: class extends Error {},
  api: { listInstances: vi.fn(), connectInstance: vi.fn() },
}))
vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))
import { isEmbeddedPane } from '../lib/embedded'

const model = (over: Partial<HostModel> = {}): HostModel => ({
  tabs: [{ id: 'cd-1', name: 'Cloud One', sshHost: 'cd-1-alias', state: 'connected', unread: 0 }],
  activeId: 'cd-1',
  self: null,
  macInset: false,
  winInset: false,
  linuxInset: false,
  electron: true,
  pinnedCrews: [],
  stableOrder: false,
  ...over,
})

// The hub that embeds this pane. The origin its model came from is the only
// postMessage target a pane relay may use (see lib/hostRelay.ts).
const HUB = 'http://127.0.0.1:7777'

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(isEmbeddedPane).mockReturnValue(true)
  noteHostOrigin(HUB)
})
afterEach(() => {
  noteHostOrigin(null)
  document.documentElement.classList.remove('embedded-mac-inset')
  document.documentElement.classList.remove('embedded-win-inset')
})

describe('EmbeddedInstanceTabBar (option B)', () => {
  it('renders the relayed switcher and posts a switch request to the parent', async () => {
    const post = vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    const store = createTestStore({
      instances: { warm: {}, activeId: null, mru: [], unread: {}, host: model() },
    })
    renderWithProviders(<InstanceTabBar variant="inline" />, { store })

    // Local + the relayed instance tab both render.
    await userEvent.click(await screen.findByRole('button', { name: /Switch crew/i }))
    expect(screen.getByRole('menuitemradio', { name: /Local/ })).toBeTruthy()
    const cloud = screen.getByRole('menuitemradio', { name: /Cloud One/ })
    expect(cloud).toBeTruthy()

    await userEvent.click(cloud)
    expect(post).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'mc-switch-instance', id: 'cd-1' }),
      HUB,
    )

    await userEvent.click(await screen.findByRole('button', { name: /Switch crew/i }))
    await userEvent.click(screen.getByRole('menuitemradio', { name: /Local/ }))
    expect(post).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'mc-switch-instance', id: null }),
      HUB,
    )
  })

  it('lists the Remote Crews the window relays and sends a pick up as a relay: id (row 72)', async () => {
    const post = vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    const relay = { crewType: 'TEAM', presence: 'CONNECTED', relayConnectionStatus: 'CONNECTED', lastSeenAt: null, current: false }
    const store = createTestStore({
      instances: {
        warm: {}, activeId: null, mru: [], unread: {},
        host: model({ relayCrews: [{ ...relay, endpointId: 'ep-1', name: 'Team Lab', open: false }, { ...relay, endpointId: 'ep-2', name: 'Build', open: true }] }),
      },
    })
    renderWithProviders(<InstanceTabBar variant="inline" />, { store })
    await userEvent.click(await screen.findByRole('button', { name: /Switch crew/i }))
    // The group is a React.lazy chunk (embeddedTeamCrewsGroups.tsx -> TeamCrewsGroup.tsx):
    // its first import in a cold worker can take longer than findBy's 1 s default.
    // Wait on one of its rows: the heading above it is the menu's own and draws at once.
    expect(await screen.findByRole('menuitem', { name: 'Connect Team Lab' }, { timeout: 5000 })).toBeTruthy()
    // One list: the pane's own crew and the relayed rows share one heading.
    expect(screen.getAllByText('Remote Crews')).toHaveLength(1)
    expect(screen.queryByText('My Crews')).toBeNull()
    expect(screen.getByRole('menuitem', { name: 'Build', description: 'Connected' })).toBeTruthy()
    await userEvent.click(screen.getByRole('menuitem', { name: 'Connect Team Lab' }))
    expect(post).toHaveBeenCalledWith(expect.objectContaining({ type: 'mc-switch-instance', id: 'relay:ep-1' }), HUB)
  })

  it("says when the window's Remote Crews read failed, with or without rows (#40306)", async () => {
    const relay = { crewType: 'TEAM', presence: 'CONNECTED', relayConnectionStatus: 'CONNECTED', lastSeenAt: null, current: false, open: false }
    const store = createTestStore({
      instances: { warm: {}, activeId: null, mru: [], unread: {}, host: model({ relayCrews: [], relayCrewsFailed: true }) },
    })
    const { unmount } = renderWithProviders(<InstanceTabBar variant="inline" />, { store })
    await userEvent.click(await screen.findByRole('button', { name: /Switch crew/i }))
    expect(await screen.findByText("Couldn't load your Shared Crews.", {}, { timeout: 5000 })).toBeTruthy()
    unmount()
    const kept = createTestStore({
      instances: {
        warm: {}, activeId: null, mru: [], unread: {},
        host: model({ relayCrews: [{ ...relay, endpointId: 'ep-1', name: 'Team Lab' }], relayCrewsFailed: true }),
      },
    })
    renderWithProviders(<InstanceTabBar variant="inline" />, { store: kept })
    await userEvent.click(await screen.findByRole('button', { name: /Switch crew/i }))
    expect(await screen.findByText(/Couldn't refresh your Shared Crews/, {}, { timeout: 5000 })).toBeTruthy()
    expect(screen.getByRole('menuitem', { name: 'Connect Team Lab' })).toBeTruthy()
  })

  it('shows no Remote Crews group when the window relays none (an older host)', async () => {
    const store = createTestStore({ instances: { warm: {}, activeId: null, mru: [], unread: {}, host: model() } })
    renderWithProviders(<InstanceTabBar variant="inline" />, { store })
    await userEvent.click(await screen.findByRole('button', { name: /Switch crew/i }))
    expect(screen.getByRole('menuitemradio', { name: /Cloud One/ })).toBeTruthy()
    expect(screen.queryByText('Remote Crews')).toBeNull()
  })

  it('renders nothing when the parent has not relayed a model yet', () => {
    const store = createTestStore({
      instances: { warm: {}, activeId: null, mru: [], unread: {}, host: null },
    })
    const { container } = renderWithProviders(<InstanceTabBar variant="inline" />, { store })
    expect(container.querySelector('[aria-label="Remote crews"]')).toBeNull()
  })

  it('honors the relayed pin set: a pinned crew renders as a chip beside the dropdown', async () => {
    const store = createTestStore({
      instances: {
        warm: {}, activeId: null, mru: [], unread: {},
        // Local is active, so the pinned crew is the one that gets a chip.
        host: model({ activeId: null, pinnedCrews: ['cd-1'] }),
      },
    })
    renderWithProviders(<InstanceTabBar variant="inline" />, { store })
    // The chip row exists and holds the pinned crew. The dropdown stays — it is
    // the trailing chevron that reaches every OTHER crew.
    const row = screen.getByTestId('crew-chip-row')
    expect(row.textContent).toMatch(/Cloud One/)
    expect(screen.getByRole('button', { name: /Switch crew/i })).toBeTruthy()
  })

  it('renders no chip row when the parent relays an empty pin set', () => {
    const store = createTestStore({
      instances: { warm: {}, activeId: null, mru: [], unread: {}, host: model({ activeId: null }) },
    })
    renderWithProviders(<InstanceTabBar variant="inline" />, { store })
    expect(screen.queryByTestId('crew-chip-row')).toBeNull()
  })

  it('offers the stable-order toggle and reflects the relayed value', async () => {
    // The preference is relayed through the host model (`stableOrder`), so the
    // embedded switcher shows the same control the local bar does, pre-checked to
    // the parent's value rather than reading its own cross-origin localStorage.
    const store = createTestStore({
      instances: {
        warm: {}, activeId: null, mru: [], unread: {},
        host: model({ activeId: null, stableOrder: true }),
      },
    })
    renderWithProviders(<InstanceTabBar variant="inline" />, { store })
    await userEvent.click(screen.getByRole('button', { name: /Switch crew/i }))
    const toggle = await screen.findByTestId('crew-stable-order-toggle')
    expect(toggle).toBeTruthy()
    expect(toggle.getAttribute('aria-checked')).toBe('true')
  })

  it('withholds the stable-order toggle from a host that predates the relay', async () => {
    // Version skew, host side: an older parent omits `stableOrder` from its model
    // AND has no `mc-set-stable-order` handler. Offering the toggle there would
    // let the user click a checkbox that can never change state, so absence
    // (parsed to `null`) both orders by the pre-relay default and hides it.
    const store = createTestStore({
      instances: {
        warm: {}, activeId: null, mru: [], unread: {},
        host: model({ activeId: null, stableOrder: null }),
      },
    })
    const { container } = renderWithProviders(<InstanceTabBar variant="inline" />, { store })
    await userEvent.click(screen.getByRole('button', { name: /Switch crew/i }))
    await screen.findByRole('menuitemradio', { name: /Cloud One/ })
    expect(screen.queryByTestId('crew-stable-order-toggle')).toBeNull()
    // Ordering falls back to the pre-relay default: the active crew still leads.
    expect(container.querySelector('.tb-crew-active-chip')).not.toBeNull()
  })

  it('relays a stable-order toggle up to the parent instead of writing its own store', async () => {
    const post = vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    const store = createTestStore({
      instances: {
        warm: {}, activeId: null, mru: [], unread: {},
        // Relayed value is off, so flipping it must post `on: true` up. Like the
        // pin, the pane cannot persist the parent-owned preference locally.
        host: model({ activeId: null, stableOrder: false }),
      },
    })
    renderWithProviders(<InstanceTabBar variant="inline" />, { store })

    await userEvent.click(screen.getByRole('button', { name: /Switch crew/i }))
    await userEvent.click(await screen.findByTestId('crew-stable-order-toggle'))
    expect(post).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'mc-set-stable-order', on: true }),
      HUB,
    )
  })

  it('does NOT pull the active pinned crew to a leading chip when stable-order is relayed on', () => {
    // The exact runtime scenario the relay must fix: a CONNECTED remote crew is
    // the active pane, it is pinned, and the parent relays stableOrder=true. The
    // active crew must be highlighted in place inside the chip row, never hoisted
    // to a leading `tb-crew-active-chip` — that hoist is the reorder-on-switch.
    const store = createTestStore({
      instances: {
        warm: {}, activeId: null, mru: [], unread: {},
        host: model({ activeId: 'cd-1', pinnedCrews: ['cd-1'], stableOrder: true }),
      },
    })
    const { container } = renderWithProviders(<InstanceTabBar variant="inline" />, { store })
    expect(container.querySelector('.tb-crew-active-chip')).toBeNull()
  })

  it('DOES lead with the active crew when stable-order is relayed off (proves the mechanism)', () => {
    const store = createTestStore({
      instances: {
        warm: {}, activeId: null, mru: [], unread: {},
        host: model({ activeId: 'cd-1', pinnedCrews: ['cd-1'], stableOrder: false }),
      },
    })
    const { container } = renderWithProviders(<InstanceTabBar variant="inline" />, { store })
    expect(container.querySelector('.tb-crew-active-chip')).not.toBeNull()
  })

  it('reads a relayed SSM crew as Private · SSM, and a crew from an older host as its host alone', async () => {
    const store = createTestStore({
      instances: {
        warm: {}, activeId: null, mru: [], unread: {},
        host: model({ tabs: [
          { id: 'cd-1', name: 'Cloud One', sshHost: 'i-0abc', state: 'connected', unread: 0, transport: 'ssm' },
          { id: 'cd-2', name: 'Old Host', sshHost: 'old-alias', state: 'connected', unread: 0 },
        ] }),
      },
    })
    renderWithProviders(<InstanceTabBar variant="inline" />, { store })
    await userEvent.click(await screen.findByRole('button', { name: /Switch crew/i }))
    const ssm = screen.getByRole('menuitemradio', { name: /Cloud One/ })
    expect(ssm.querySelector('[data-testid="crew-row-private"]')?.textContent).toBe('Private · SSM · i-0abc')
    const old = screen.getByRole('menuitemradio', { name: /Old Host/ })
    expect(old.querySelector('[data-testid="crew-row-private"]')).toBeNull()
    expect(old.textContent).toContain('old-alias')
  })

  it('keeps only a known transport from a relayed model', () => {
    const parsed = parseHostModel({ type: 'mc-host-model', tabs: [
      { id: 'a', name: 'A', sshHost: 'h', transport: 'ssm' },
      { id: 'b', name: 'B', sshHost: 'h', transport: 'telnet' },
    ] })
    expect(parsed?.tabs.map(t => t.transport)).toEqual(['ssm', undefined])
  })

  it('titles a relayed crew with no machine without an empty "()" (#34698)', async () => {
    // What a host from before #34698 relays for an SSM crew.
    const store = createTestStore({
      instances: {
        warm: {}, activeId: null, mru: [], unread: {},
        host: model({ activeId: null, tabs: [{ id: 'cd-1', name: 'ec2-ssm', sshHost: '', state: 'connected', unread: 0 }] }),
      },
    })
    renderWithProviders(<InstanceTabBar variant="inline" />, { store })
    await userEvent.click(screen.getByRole('button', { name: /Switch crew/i }))
    expect(screen.getByRole('menuitemradio', { name: /ec2-ssm/ }).getAttribute('title')).toBe('ec2-ssm — connected')
  })

  it('relays a pin toggle up to the parent instead of writing its own store', async () => {
    const post = vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    const store = createTestStore({
      instances: { warm: {}, activeId: null, mru: [], unread: {}, host: model({ activeId: null }) },
    })
    renderWithProviders(<InstanceTabBar variant="inline" />, { store })

    // A pane cannot write the parent's preference store from its own iframe
    // realm, so pinning here must travel up as a message rather than persist
    // locally — otherwise the pane would drift from every other bar.
    await userEvent.click(screen.getByRole('button', { name: /Switch crew/i }))
    await userEvent.click(await screen.findByTestId('crew-pin-cd-1'))
    expect(post).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'mc-set-crew-pin', id: 'cd-1' }),
      HUB,
    )
  })
})

// #21822: every relay the embedded tab bar sends up goes ONLY to
// the hub's exact origin. With no known hub origin nothing is sent at all.
describe('EmbeddedInstanceTabBar relay targetOrigin', () => {
  // Fire all three relays: switch, pin toggle, stable-order toggle.
  const fireAll = async () => {
    const store = createTestStore({
      instances: { warm: {}, activeId: null, mru: [], unread: {}, host: model({ activeId: null }) },
    })
    renderWithProviders(<InstanceTabBar variant="inline" />, { store })
    await userEvent.click(screen.getByRole('button', { name: /Switch crew/i }))
    await userEvent.click(await screen.findByTestId('crew-pin-cd-1'))
    await userEvent.click(await screen.findByTestId('crew-stable-order-toggle'))
    await userEvent.click(screen.getByRole('menuitemradio', { name: /Cloud One/ }))
  }

  it('posts each of the three message types to the exact hub origin, never "*"', async () => {
    const post = vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    await fireAll()
    const types = post.mock.calls.map(c => (c[0] as { type: string }).type)
    expect(types).toEqual(expect.arrayContaining(['mc-set-crew-pin', 'mc-set-stable-order', 'mc-switch-instance', 'mc-relay-crews-watched']))
    for (const call of post.mock.calls) expect(call[1]).toBe(HUB)
  })

  it('tells the hub its Remote Crews rows are being looked at each time the menu opens, and only then', async () => {
    const post = vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    const store = createTestStore({
      instances: { warm: {}, activeId: null, mru: [], unread: {}, host: model({ activeId: null }) },
    })
    renderWithProviders(<InstanceTabBar variant="inline" />, { store })
    const watched = () => post.mock.calls.filter(c => (c[0] as { type: string }).type === 'mc-relay-crews-watched').length
    expect(watched()).toBe(0)
    await userEvent.click(screen.getByRole('button', { name: /Switch crew/i }))
    await screen.findByRole('menuitemradio', { name: /Cloud One/ })
    expect(watched()).toBe(1)
    await userEvent.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('menuitemradio', { name: /Cloud One/ })).toBeNull())
    expect(watched()).toBe(1)
    await userEvent.click(screen.getByRole('button', { name: /Switch crew/i }))
    await screen.findByRole('menuitemradio', { name: /Cloud One/ })
    expect(watched()).toBe(2)
  })

  it.each([
    ['no hub origin known', null],
    ['a model from a non-loopback framer', 'https://evil.example'],
    ['a model from an opaque origin', 'null'],
  ])('sends nothing with %s', async (_label, origin) => {
    noteHostOrigin(origin)
    const post = vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    await fireAll()
    expect(post).not.toHaveBeenCalled()
  })

  it('sends nothing when not embedded (no parent frame)', async () => {
    vi.mocked(isEmbeddedPane).mockReturnValue(false)
    const post = vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    const store = createTestStore({
      instances: { warm: {}, activeId: null, mru: [], unread: {}, host: model({ activeId: null }) },
    })
    renderWithProviders(<InstanceTabBar variant="inline" />, { store })
    // The top-level bar renders the local switcher; any interaction stays local.
    const btn = screen.queryByRole('button', { name: /Switch crew/i })
    if (btn) await userEvent.click(btn)
    expect(post).not.toHaveBeenCalled()
  })

  it.each([
    ['the hub', HUB, HUB],
    ['a non-loopback framer', 'https://evil.example', null],
  ])('through the bridge: relays go to the model sender only when it is %s', async (_label, origin, want) => {
    noteHostOrigin(null)
    const post = vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    const store = createTestStore()
    renderWithProviders(<><EmbeddedHostBridge /><InstanceTabBar variant="inline" /></>, { store })
    act(() => {
      window.dispatchEvent(
        new MessageEvent('message', { source: window.parent, origin, data: { type: 'mc-host-model', ...model({ activeId: null }) } }),
      )
    })
    await userEvent.click(await screen.findByRole('button', { name: /Switch crew/i }))
    post.mockClear()
    await userEvent.click(screen.getByRole('menuitemradio', { name: /Cloud One/ }))
    if (want === null) expect(post).not.toHaveBeenCalled()
    else expect(post).toHaveBeenCalledWith(expect.objectContaining({ type: 'mc-switch-instance', id: 'cd-1' }), want)
  })

  it('InstanceTabBar.tsx and useInstanceShortcuts.ts hold no wildcard postMessage', () => {
    const here = dirname(fileURLToPath(import.meta.url))
    for (const rel of ['../components/InstanceTabBar.tsx', '../hooks/useInstanceShortcuts.ts']) {
      const src = readFileSync(join(here, rel), 'utf8')
      expect(src).not.toMatch(/postMessage\([^)]*,\s*['"]\*['"]\s*\)/)
      expect(src).not.toMatch(/wildcard-postmessage/)
    }
  })
})

describe('EmbeddedHostBridge (option B relay)', () => {
  it('pings the parent on mount and ingests a relayed model + toggles the mac inset', async () => {
    const post = vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    const store = createTestStore()
    renderWithProviders(<EmbeddedHostBridge />, { store })

    // Announces readiness so the parent (re)sends the model.
    expect(post).toHaveBeenCalledWith(expect.objectContaining({ type: 'mc-embedded-ready' }), '*')

    // A message from the parent updates the store + applies the traffic-light inset.
    act(() => {
      window.dispatchEvent(
        new MessageEvent('message', {
          source: window.parent,
          data: { type: 'mc-host-model', ...model({ macInset: true, self: { state: 'connected' }, stableOrder: true }) },
        }),
      )
    })
    await waitFor(() => expect(store.getState().instances.host?.tabs).toHaveLength(1))
    expect(store.getState().instances.host?.macInset).toBe(true)
    expect(store.getState().instances.host?.stableOrder).toBe(true)
    expect(document.documentElement.classList.contains('embedded-mac-inset')).toBe(true)
  })

  it('opens a plain click on a link to another origin like a target=_blank link while mounted', () => {
    vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    const { unmount } = renderWithProviders(<EmbeddedHostBridge />, { store: createTestStore() })
    const link = document.createElement('a')
    link.setAttribute('href', 'https://example.com/x')
    document.body.append(link)
    // Once unmounted, this keeps the test document from following the link.
    const stay = (e: Event) => e.preventDefault()
    try {
      link.click()
      expect(open).toHaveBeenCalledWith('https://example.com/x', '_blank', 'noopener,noreferrer')
      unmount()
      document.addEventListener('click', stay)
      link.click()
      expect(open).toHaveBeenCalledTimes(1)
    } finally {
      document.removeEventListener('click', stay)
      link.remove()
    }
  })

  it('leaves a link to another origin alone in the top-level dashboard', () => {
    vi.mocked(isEmbeddedPane).mockReturnValue(false)
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    renderWithProviders(<EmbeddedHostBridge />, { store: createTestStore() })
    const link = document.createElement('a')
    link.setAttribute('href', 'https://example.com/x')
    document.body.append(link)
    // Keeps the test document from following the link.
    const stay = (e: Event) => e.preventDefault()
    document.addEventListener('click', stay)
    try {
      link.click()
      expect(open).not.toHaveBeenCalled()
    } finally {
      document.removeEventListener('click', stay)
      link.remove()
    }
  })

  it('reads the desktop-app flag from the stored host model while mounted', async () => {
    vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    const store = createTestStore()
    const { unmount } = renderWithProviders(<EmbeddedHostBridge />, { store })
    const send = (electron: boolean) => act(() => {
      window.dispatchEvent(new MessageEvent('message', {
        source: window.parent,
        origin: HUB,
        data: { type: 'mc-host-model', ...model({ electron }) },
      }))
    })
    expect(isDesktopAppPane()).toBe(false)
    send(true)
    await waitFor(() => expect(store.getState().instances.host?.electron).toBe(true))
    expect(isDesktopAppPane()).toBe(true)
    send(false)
    await waitFor(() => expect(store.getState().instances.host?.electron).toBe(false))
    expect(isDesktopAppPane()).toBe(false)
    send(true)
    await waitFor(() => expect(isDesktopAppPane()).toBe(true))
    unmount()
    expect(isDesktopAppPane()).toBe(false)
  })

  it('applies the Windows caption inset when the host relays winInset', async () => {
    vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    const store = createTestStore()
    renderWithProviders(<EmbeddedHostBridge />, { store })

    act(() => {
      window.dispatchEvent(
        new MessageEvent('message', {
          source: window.parent,
          data: { type: 'mc-host-model', ...model({ winInset: true }) },
        }),
      )
    })
    await waitFor(() => expect(store.getState().instances.host?.tabs).toHaveLength(1))
    expect(store.getState().instances.host?.winInset).toBe(true)
    expect(document.documentElement.classList.contains('embedded-win-inset')).toBe(true)
  })

  it('applies the Linux caption inset when the host relays linuxInset, and drops it when not', async () => {
    vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    const store = createTestStore()
    const { unmount } = renderWithProviders(<EmbeddedHostBridge />, { store })
    const send = (over: Partial<HostModel>) => act(() => {
      window.dispatchEvent(
        new MessageEvent('message', { source: window.parent, data: { type: 'mc-host-model', ...model(over) } }),
      )
    })

    send({ linuxInset: true })
    await waitFor(() => expect(store.getState().instances.host?.linuxInset).toBe(true))
    expect(document.documentElement.classList.contains('embedded-linux-inset')).toBe(true)
    expect(document.documentElement.classList.contains('embedded-win-inset')).toBe(false)

    send({ linuxInset: false })
    await waitFor(() => expect(store.getState().instances.host?.linuxInset).toBe(false))
    expect(document.documentElement.classList.contains('embedded-linux-inset')).toBe(false)

    send({ linuxInset: true })
    await waitFor(() => expect(document.documentElement.classList.contains('embedded-linux-inset')).toBe(true))
    unmount()
    expect(document.documentElement.classList.contains('embedded-linux-inset')).toBe(false)
  })

  it('treats a host model without linuxInset as no Linux inset (older host)', async () => {
    vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    const store = createTestStore()
    renderWithProviders(<EmbeddedHostBridge />, { store })
    const { linuxInset: _omit, ...older } = model()
    act(() => {
      window.dispatchEvent(new MessageEvent('message', { source: window.parent, data: { type: 'mc-host-model', ...older } }))
    })
    await waitFor(() => expect(store.getState().instances.host?.tabs).toHaveLength(1))
    expect(store.getState().instances.host?.linuxInset).toBe(false)
    expect(document.documentElement.classList.contains('embedded-linux-inset')).toBe(false)
  })

  it('keeps the embedded Linux reserves in lock-step with the local .linux-electron rule (CSS pin)', () => {
    const css = readIndexCss()
    expect(css).toMatch(/\.linux-electron header\.topbar-glass\{padding-right:112px\}/)
    expect(css).toMatch(/\.embedded-linux-inset header\.topbar-glass\{padding-right:112px\}/)
    expect(css).toMatch(/\.embedded-linux-inset \.mc-focus-mode \.focus-caption-reserve\{padding-right:112px\}/)
  })

  it('keeps the embedded Windows reserves in lock-step with the local .win-electron rule (CSS pin)', () => {
    // jsdom applies no stylesheet, so the reserve is pinned against the
    // index.css source, the same way App.focusMode.test.tsx pins the local
    // pair. The caption reserve is now zoom-aware: all four
    // .win-electron/.embedded-win-inset rules reference the single
    // --mc-win-caption-reserve custom property, so they cannot drift by
    // construction. The main process sets that property inline on <html>
    // (= :root) from its own zoom factor (142/zoom px); the static 142px
    // default on :root covers the first paint and non-Electron contexts; the
    // cross-origin embedded pane does not inherit the host var, so the bridge
    // sets the relayed winCaptionReserve on the pane's own <html> and the
    // :root default covers a host that relays none. This asserts both halves: the shared variable is used
    // everywhere, and the 142px default lives on :root (NOT on .win-electron,
    // which sits on the inner shell div and would shadow the inline <html>
    // value for the header subtree). */
    const css = readIndexCss()
    const reserveRule = /padding-right:var\(--mc-win-caption-reserve\)/g
    const rootDefault = css.match(/:root\{--mc-win-caption-reserve:142px\}/)
    const localHeader = css.match(/\.win-electron header\.topbar-glass\{\s*padding-right:var\(--mc-win-caption-reserve\)/)
    const embeddedHeader = css.match(/\.embedded-win-inset header\.topbar-glass\{padding-right:var\(--mc-win-caption-reserve\)\}/)
    const embeddedReserve = css.match(/\.embedded-win-inset \.mc-focus-mode \.focus-caption-reserve\{padding-right:var\(--mc-win-caption-reserve\)\}/)
    expect(rootDefault, 'the 142px default is on :root, not .win-electron (so the inline <html> value is not shadowed)').not.toBeNull()
    // The property must be DECLARED exactly once, and on :root — not
    // re-declared on .win-electron / .embedded-win-inset, which would shadow
    // the inherited <html> value for the header subtree.
    const declarations = css.match(/\{--mc-win-caption-reserve:/g) || []
    expect(declarations.length, 'the reserve property is declared exactly once').toBe(1)
    expect(css).toMatch(/:root\{--mc-win-caption-reserve:142px\}/)
    expect(localHeader, 'local .win-electron header uses the shared reserve var').not.toBeNull()
    expect(embeddedHeader, 'embedded header uses the shared reserve var').not.toBeNull()
    expect(embeddedReserve, 'embedded focus reserve uses the shared reserve var').not.toBeNull()
    // Every reserve rule reads the bare shared variable; the single :root
    // default (asserted above) means a context without the main-process var
    // lays out exactly as the previous static rule did.
    expect((css.match(reserveRule) || []).length, 'all reserve rules read the shared var').toBeGreaterThanOrEqual(3)
  })

  it('adopts the host window\'s zoom-aware caption reserve on its own <html>', async () => {
    // The pane is a separate document: the --mc-win-caption-reserve the main
    // process sets on the HOST <html> is not inherited, but the pane is painted
    // at the host's page zoom. Without the relayed value the pane header keeps
    // the static 142px default, which paints narrower than the caption buttons
    // below 100% zoom and puts the bell under Minimize.
    vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    const store = createTestStore()
    const { unmount } = renderWithProviders(<EmbeddedHostBridge />, { store })
    const send = (over: Partial<HostModel>) => act(() => {
      window.dispatchEvent(
        new MessageEvent('message', {
          source: window.parent,
          data: { type: 'mc-host-model', ...model(over) },
        }),
      )
    })
    const reserve = () => document.documentElement.style.getPropertyValue('--mc-win-caption-reserve')

    send({ winInset: true, winCaptionReserve: '178px' })
    await waitFor(() => expect(reserve()).toBe('178px'))

    // A malformed value from across the postMessage boundary is never applied.
    send({ winInset: true, winCaptionReserve: '1px; color: red' as string })
    expect(reserve()).toBe('')

    send({ winInset: true, winCaptionReserve: '142px' })
    expect(reserve()).toBe('142px')
    // No Windows inset: the pane falls back to its own :root default.
    send({ winInset: false, winCaptionReserve: '178px' })
    expect(reserve()).toBe('')

    send({ winInset: true, winCaptionReserve: '178px' })
    expect(reserve()).toBe('178px')
    unmount()
    expect(reserve()).toBe('')
  })

  it('reads a model without winInset as false — an older host has no Windows inset to relay', async () => {
    vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    const store = createTestStore()
    renderWithProviders(<EmbeddedHostBridge />, { store })

    const { winInset: _omitted, ...withoutWinInset } = model()
    act(() => {
      window.dispatchEvent(
        new MessageEvent('message', {
          source: window.parent,
          data: { type: 'mc-host-model', ...withoutWinInset },
        }),
      )
    })
    await waitFor(() => expect(store.getState().instances.host?.tabs).toHaveLength(1))
    expect(store.getState().instances.host?.winInset).toBe(false)
    expect(document.documentElement.classList.contains('embedded-win-inset')).toBe(false)
  })

  it('ignores messages that are not from the direct parent', async () => {
    vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    const store = createTestStore()
    renderWithProviders(<EmbeddedHostBridge />, { store })
    act(() => {
      // source omitted (null) — not window.parent, so it must be rejected.
      window.dispatchEvent(
        new MessageEvent('message', { data: { type: 'mc-host-model', ...model() } }),
      )
    })
    expect(store.getState().instances.host).toBeNull()
  })

  it('records the image-copy relay only for a host that advertises it, at the origin it spoke from', async () => {
    // #14854: the pane relays image copies to its host. It must relay only to a
    // host that answers (an older host never sends `clipboardRelay`), at the
    // exact origin that host's own model came from, and forget it on unmount.
    const { clipboardRelayAvailable } = await import('../lib/paneClipboardRelay')
    vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    const store = createTestStore()
    const view = renderWithProviders(<EmbeddedHostBridge />, { store })
    const sendModel = (extra: Record<string, unknown>, origin = 'http://localhost:8080') =>
      act(() => {
        window.dispatchEvent(new MessageEvent('message', {
          source: window.parent, origin, data: { type: 'mc-host-model', ...model(), ...extra },
        }))
      })

    sendModel({})
    expect(clipboardRelayAvailable()).toBe(false)
    expect(getCrewPopoutHub()).toBeNull()
    sendModel({ clipboardRelay: 1 })
    expect(clipboardRelayAvailable()).toBe(true)
    sendModel({ crewPopout: 1 })
    expect(getCrewPopoutHub()).toBe('http://localhost:8080')
    // A model from a non-loopback origin never becomes a relay target.
    sendModel({ clipboardRelay: 1 }, 'https://example.com')
    expect(clipboardRelayAvailable()).toBe(false)
    sendModel({ clipboardRelay: 1, crewPopout: 1 })
    view.unmount()
    expect(clipboardRelayAvailable()).toBe(false)
    expect(getCrewPopoutHub()).toBeNull()
  })

  it('keeps the pane\'s own focus mode when an older host sends a model without the field', async () => {
    // Version skew, host side: an older host omits `focusMode` from its model
    // AND ignores the pane's echoed `mc-set-focus-mode`. Coercing that absence
    // to `false` would snap a user-toggled pane back off on every host
    // re-broadcast. Absence must read as "no opinion"; a host that DOES send
    // the field is still adopted.
    const { focusModeEnabled, setFocusModeEnabled, __resetFocusMode } = await import('../hooks/useFocusMode')
    __resetFocusMode()
    vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    const store = createTestStore()
    renderWithProviders(<EmbeddedHostBridge />, { store })
    try {
      setFocusModeEnabled(true, { echo: false })

      // Old host: model carries no focusMode — the pane's toggle survives.
      act(() => {
        window.dispatchEvent(new MessageEvent('message', {
          source: window.parent,
          data: { type: 'mc-host-model', ...model() },
        }))
      })
      await waitFor(() => expect(store.getState().instances.host?.tabs).toHaveLength(1))
      expect(focusModeEnabled()).toBe(true)

      // New host: an explicit false IS an opinion and is adopted.
      act(() => {
        window.dispatchEvent(new MessageEvent('message', {
          source: window.parent,
          data: { type: 'mc-host-model', ...model({ focusMode: false }) },
        }))
      })
      await waitFor(() => expect(focusModeEnabled()).toBe(false))
    } finally {
      __resetFocusMode()
    }
  })

  it('records a missing stableOrder as null rather than false', async () => {
    // The pane must be able to tell "host says off" from "host never sent it":
    // only the latter means the host has no mc-set-stable-order handler, and the
    // bar keys the toggle's visibility off exactly that distinction.
    vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    const store = createTestStore()
    renderWithProviders(<EmbeddedHostBridge />, { store })

    const { stableOrder: _omitted, ...withoutStableOrder } = model()
    act(() => {
      window.dispatchEvent(new MessageEvent('message', {
        source: window.parent,
        data: { type: 'mc-host-model', ...withoutStableOrder },
      }))
    })
    await waitFor(() => expect(store.getState().instances.host?.tabs).toHaveLength(1))
    expect(store.getState().instances.host?.stableOrder).toBeNull()

    // An explicit false IS an opinion and is preserved as false.
    act(() => {
      window.dispatchEvent(new MessageEvent('message', {
        source: window.parent,
        data: { type: 'mc-host-model', ...model({ stableOrder: false }) },
      }))
    })
    await waitFor(() => expect(store.getState().instances.host?.stableOrder).toBe(false))
  })

  it('stops re-announcing on the distinct ack, but NOT on a plain host model', () => {
    // The root fix: a single announce loses the mount/reload race where the
    // parent's listener isn't wired yet, stranding the parent's loading overlay.
    // A received host model is NOT the ack: the parent broadcasts its model to
    // every warm pane on any input change, independent of the readiness
    // handshake, so a spontaneous broadcast can race past a dropped announce, and
    // a late announce re-marking readiness after the parent gave the pane up would
    // suppress its Retry panel. Only the distinct `mc-embedded-ack` stops the
    // retries. Fake timers exercise the schedule instantly — no real wait.
    vi.useFakeTimers()
    try {
      const post = vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
      const readyCount = () =>
        post.mock.calls.filter(c => (c[0] as { type?: string })?.type === 'mc-embedded-ready').length
      const store = createTestStore()
      renderWithProviders(<EmbeddedHostBridge />, { store })

      // Announced once synchronously on mount.
      expect(readyCount()).toBe(1)
      // First backoff step (250ms) re-announces because no ack has arrived.
      act(() => { vi.advanceTimersByTime(300) })
      expect(readyCount()).toBe(2)

      // A host model arrives — ingested, but it does NOT cancel the retries.
      act(() => {
        window.dispatchEvent(new MessageEvent('message', {
          source: window.parent,
          data: { type: 'mc-host-model', ...model() },
        }))
      })
      expect(store.getState().instances.host?.tabs).toHaveLength(1)
      act(() => { vi.advanceTimersByTime(600) })
      expect(readyCount()).toBe(3) // still climbing — the model was not an ack

      // The distinct ack lands: every outstanding retry is cancelled.
      act(() => {
        window.dispatchEvent(new MessageEvent('message', {
          source: window.parent,
          data: { type: 'mc-embedded-ack', v: 1 },
        }))
      })
      // Advance well past the whole schedule — no further announcements fire.
      act(() => { vi.advanceTimersByTime(60_000) })
      expect(readyCount()).toBe(3)
    } finally {
      vi.useRealTimers()
    }
  })

  it('answers the parent lease ping synchronously with the same nonce, long after the ack', () => {
    // The parent keeps `ready` only while the pane answers (usePaneLease). The
    // answer must not wait for a frame: a hidden warm pane may get none.
    vi.useFakeTimers()
    try {
      const post = vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
      renderWithProviders(<EmbeddedHostBridge />, { store: createTestStore() })
      const fromParent = (data: unknown, source: unknown = window.parent) => window.dispatchEvent(
        new MessageEvent('message', { source: source as MessageEventSource, origin: HUB, data }))
      fromParent({ type: 'mc-embedded-ack', v: 1 })
      act(() => { vi.advanceTimersByTime(60_000) })
      post.mockClear()

      fromParent({ type: 'mc-embedded-ping', v: 1, nonce: 'n-7' })
      expect(post).toHaveBeenCalledTimes(1)
      expect(post).toHaveBeenCalledWith({ type: 'mc-embedded-alive', v: 1, nonce: 'n-7' }, HUB)

      // Only the direct parent is answered, and only a well-formed nonce.
      post.mockClear()
      fromParent({ type: 'mc-embedded-ping', v: 1, nonce: 'n-8' }, null)
      fromParent({ type: 'mc-embedded-ping', v: 1, nonce: 7 })
      expect(post).not.toHaveBeenCalled()
    } finally {
      vi.useRealTimers()
    }
  })

  it('caps re-announcements when the parent never acks (finite, no infinite loop)', () => {
    // The other half of the directive: bounded, not endless. With no ack ever,
    // the schedule (initial + HANDSHAKE_RETRY_DELAYS_MS) tops out and goes quiet,
    // so the pane falls through to the parent's error panel instead of re-posting
    // forever. 6 = 1 immediate + 5 backoff steps. A host model in the meantime
    // must not be mistaken for an ack, so it does not shorten the schedule.
    vi.useFakeTimers()
    try {
      const post = vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
      const readyCount = () =>
        post.mock.calls.filter(c => (c[0] as { type?: string })?.type === 'mc-embedded-ready').length
      const store = createTestStore()
      renderWithProviders(<EmbeddedHostBridge />, { store })

      // A broadcast model arrives but never an ack — retries run to the cap.
      act(() => {
        window.dispatchEvent(new MessageEvent('message', {
          source: window.parent,
          data: { type: 'mc-host-model', ...model() },
        }))
      })
      // Drain the whole backoff (cumulative ~7.75s) and then some.
      act(() => { vi.advanceTimersByTime(10_000) })
      expect(readyCount()).toBe(6)
      // Far past the schedule: it stays capped rather than climbing.
      act(() => { vi.advanceTimersByTime(120_000) })
      expect(readyCount()).toBe(6)
    } finally {
      vi.useRealTimers()
    }
  })
})
