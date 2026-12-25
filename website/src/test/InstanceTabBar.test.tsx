import { describe, it, expect, vi, beforeEach, onTestFinished } from 'vitest'
import { act, screen, waitFor, within } from '@testing-library/react'
import { useQuery } from '@tanstack/react-query'
import { relayPaneOpened } from '../store/instancesSlice'
import {
  __resetErrorJournalForTests,
  __resetNavSeamForTests,
  attachReport,
  consumeChatHandoff,
  installSoftNavigate,
  recordError,
  setGatewayConnected,
} from '../utils/errorReport'
import userEvent from '@testing-library/user-event'
import { renderWithProviders, createTestStore } from './helpers'
import InstanceTabBar, {
  setCrewPins,
  setStableOrder,
  resolvePinnedPref,
  clippedChipIds,
} from '../components/InstanceTabBar'
import type { InstanceView, SsoStatus } from '../api/client'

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
    api: {
      listInstances: vi.fn(),
      connectInstance: vi.fn(),
    },
  }
})
import { api, ApiError } from '../api/client'
vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => false) }))
import { isEmbeddedPane } from '../lib/embedded'
vi.mock('../components/remoteCrewsWindowStore', () => ({ openRemoteCrewsWindow: vi.fn() }))
import { openRemoteCrewsWindow } from '../components/remoteCrewsWindowStore'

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

/** Typed builder for the `api.listInstances` mock resolved value. */
const listResp = (instances: InstanceView[]) => ({ active: true, instances, warm_set_cap: 5, sso: okSso })

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  setCrewPins([])
  setStableOrder(false)
  vi.mocked(isEmbeddedPane).mockReturnValue(false)
})

/** Open the crew dropdown and return the menu row for `name`. */
async function openSwitcher(u: ReturnType<typeof userEvent.setup>, name: RegExp) {
  await u.click(await screen.findByRole('button', { name: /Switch crew/i }))
  return await screen.findByRole('menuitemradio', { name })
}

describe('InstanceTabBar', () => {
  it('renders nothing when embedded as an instance pane (no recursive nesting)', async () => {
    vi.mocked(isEmbeddedPane).mockReturnValue(true)
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    const store = createTestStore({
      instances: { warm: {}, activeId: 'cd-1', mru: ['cd-1'], unread: {} },
    })
    const { container } = renderWithProviders(<InstanceTabBar />, { store })
    // No switcher, and the instances poll is disabled while embedded.
    expect(container.querySelector('[aria-label^="Switch crew"]')).toBeNull()
    expect(api.listInstances).not.toHaveBeenCalled()
  })

  it('shows only a + with no remote crew, whose menu is Local and the two crew actions', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(listResp([]))
    const u = userEvent.setup()
    const { container } = renderWithProviders(<InstanceTabBar />)
    const plus = await screen.findByTestId('crew-switcher-add')
    expect(container.querySelector('[aria-label^="Switch crew"]')).toBeNull()
    // Drawn in the page: a native title never paints in the desktop drag band.
    expect(plus).not.toHaveAttribute('title')
    act(() => { plus.focus() })
    expect(await screen.findByRole('tooltip')).toHaveTextContent('Add remote crew')
    act(() => { plus.blur() })
    await u.click(plus)
    expect(await screen.findByRole('menuitem', { name: /Local/i })).toBeInTheDocument()
    await u.click(screen.getByTestId('crew-add-remote'))
    expect(openRemoteCrewsWindow).toHaveBeenCalledWith(true)
  })

  it('renders Local + a tab per connected instance and switches to Local', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    const store = createTestStore({
      instances: { warm: {}, activeId: 'cd-1', mru: ['cd-1'], unread: {} },
    })
    const u = userEvent.setup()
    renderWithProviders(<InstanceTabBar />, { store })

    // The trigger names the crew on screen; the destinations live in its menu.
    const local = await openSwitcher(u, /Local/i)
    expect(local).toBeInTheDocument()
    expect(screen.getByRole('menuitemradio', { name: /Cloud One/i })).toBeInTheDocument()

    await u.click(local)
    await waitFor(() => expect(store.getState().instances.activeId).toBeNull())
  })

  it('connects a not-yet-warm instance when its tab is clicked', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    vi.mocked(api.connectInstance).mockResolvedValue({ instance_id: 'cd-1', state: 'connected', local_port: 7778, token: 'tok' })
    const u = userEvent.setup()
    const { store } = renderWithProviders(<InstanceTabBar />)

    await u.click(await openSwitcher(u, /Cloud One/i))
    await waitFor(() => expect(api.connectInstance).toHaveBeenCalledWith('cd-1'))
    await waitFor(() => expect(store.getState().instances.warm['cd-1']).toEqual({ port: 7778, token: 'tok' }))
    expect(store.getState().instances.activeId).toBe('cd-1')
  })

  it('reconnects a warm-but-disconnected tab on click (stale warm after a mid-session drop)', async () => {
    // A tunnel that dropped mid-session: status flips to error but the in-memory
    // `warm` entry lingers. Clicking the (red) tab must still fire a reconnect —
    // gating only on `!warm[id]` would skip it and nothing would happen.
    const down = conn({
      status: { instance_id: 'cd-1', state: 'error', error: 'ssh unreachable', remote_port: 7777 },
      was_connected: true,
    })
    vi.mocked(api.listInstances).mockResolvedValue(listResp([down]))
    vi.mocked(api.connectInstance).mockResolvedValue({ instance_id: 'cd-1', state: 'connected', local_port: 7778, token: 'fresh' })
    const u = userEvent.setup()
    const store = createTestStore({
      instances: { warm: { 'cd-1': { port: 7778, token: 'stale' } }, activeId: null, mru: ['cd-1'], unread: {} },
    })
    renderWithProviders(<InstanceTabBar />, { store })

    await u.click(await openSwitcher(u, /Cloud One/i))
    expect(store.getState().instances.activeId).toBe('cd-1')
    // Reconnect fires despite the lingering warm entry, and re-warms with a fresh token.
    await waitFor(() => expect(api.connectInstance).toHaveBeenCalledWith('cd-1'))
    await waitFor(() => expect(store.getState().instances.warm['cd-1']).toEqual({ port: 7778, token: 'fresh' }))
  })

  it('does NOT reconnect a warm + connected tab on click (no needless re-mint)', async () => {
    // The healthy path: a live, warm tab just switches — clicking it must not
    // re-mint/reload an in-use pane.
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    const u = userEvent.setup()
    const store = createTestStore({
      instances: { warm: { 'cd-1': { port: 7778, token: 'tok' } }, activeId: null, mru: ['cd-1'], unread: {} },
    })
    renderWithProviders(<InstanceTabBar />, { store })

    await u.click(await openSwitcher(u, /Cloud One/i))
    expect(store.getState().instances.activeId).toBe('cd-1')
    // Give any stray async a tick; connect must NOT have been called.
    await new Promise(r => setTimeout(r, 0))
    expect(api.connectInstance).not.toHaveBeenCalled()
  })

  it('shows the active tunnel connection status with a token auto-refresh countdown', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(listResp([
      conn({ status: { instance_id: 'cd-1', state: 'connected', local_port: 7778, remote_port: 7777, token_ttl_remaining: 72000 } }),
    ]))
    const store = createTestStore({
      instances: { warm: { 'cd-1': { port: 7778, token: 't' } }, activeId: 'cd-1', mru: ['cd-1'], unread: {} },
    })
    renderWithProviders(<InstanceTabBar />, { store })
    // ttl 20h (72000s), 72000s remaining -> refresh fires at 80% elapsed (20% left),
    // so untilRefresh = 72000 - 14400 = 57600s ≈ 16h.
    expect(await screen.findByText(/connected · refresh/i)).toBeInTheDocument()
    expect(screen.getByTitle(/Tunnel connected.*auto-refresh in/i)).toBeInTheDocument()
  })

  it('keeps a sticky tab for a was_connected instance whose tunnel is down', async () => {
    // A tab exists for an instance the user intends to be connected
    // (was_connected) even when its live tunnel is down after a restart.
    const down = conn({
      status: { instance_id: 'cd-1', state: 'error', error: 'ssh unreachable', remote_port: 7777 },
      was_connected: true,
    })
    vi.mocked(api.listInstances).mockResolvedValue(listResp([down]))
    const u = userEvent.setup()
    renderWithProviders(<InstanceTabBar />)
    expect(await openSwitcher(u, /Cloud One/i)).toBeInTheDocument()
    // The error state reaches assistive tech through the row's accessible name,
    // not only through a red dot and a hover tooltip.
    expect(screen.getByRole('menuitemradio', { name: /tunnel error/i })).toBeInTheDocument()
    expect(screen.getByTitle(/— tunnel error/i)).toBeInTheDocument()
    // ...and it is on SCREEN, not only in the accessible name: the dot is the
    // other carrier of state and it is colour alone, so a colourblind user
    // scanning for the crew that failed would otherwise have to hover each row.
    const word = screen.getByText(/tunnel error/i, { selector: 'span' })
    expect(word).not.toHaveClass('sr-only')
  })

  it('shows no tab for an instance that was never connected and is down', async () => {
    const never = conn({
      status: { instance_id: 'cd-1', state: 'disconnected', remote_port: 7777 },
      was_connected: false,
    })
    vi.mocked(api.listInstances).mockResolvedValue(listResp([never]))
    const { container } = renderWithProviders(<InstanceTabBar />)
    await waitFor(() => expect(api.listInstances).toHaveBeenCalled())
    expect(container.querySelector('[aria-label^="Switch crew"]')).toBeNull()
  })

  it('keeps the tab and activates it when a reconnect attempt fails', async () => {
    const down = conn({
      status: { instance_id: 'cd-1', state: 'error', error: 'ssh unreachable', remote_port: 7777 },
      was_connected: true,
    })
    vi.mocked(api.listInstances).mockResolvedValue(listResp([down]))
    vi.mocked(api.connectInstance).mockRejectedValue(new Error('still unreachable'))
    const u = userEvent.setup()
    const { store } = renderWithProviders(<InstanceTabBar />)

    await u.click(await openSwitcher(u, /Cloud One/i))
    // Activated immediately (so the in-pane error panel shows) and a reconnect
    // was attempted...
    await waitFor(() => expect(store.getState().instances.activeId).toBe('cd-1'))
    await waitFor(() => expect(api.connectInstance).toHaveBeenCalledWith('cd-1'))
    // ...but the failed connect neither warms it nor removes the tab.
    expect(store.getState().instances.warm['cd-1']).toBeUndefined()
    expect(await openSwitcher(u, /Cloud One/i)).toBeInTheDocument()
  })

  it('carries unread counts for crews the dropdown is hiding', async () => {
    // Collapsing the strip into a menu would otherwise hide every unread badge
    // behind a closed menu: the trigger has to answer "is anything waiting?"
    // without being opened, and each row still owns its own count.
    const other = conn({ id: 'cd-2', name: 'Cloud Two', ssh_host: 'cd-2-alias', remote_port: 7779 })
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn(), other]))
    const store = createTestStore({
      instances: {
        warm: { 'cd-1': { port: 7778, token: 't' } },
        activeId: 'cd-1',
        mru: ['cd-1'],
        unread: { 'cd-1': 4, 'cd-2': 3 },
      },
    })
    const u = userEvent.setup()
    renderWithProviders(<InstanceTabBar />, { store })

    // Only the crews NOT on screen are counted, so the active pane's own stale
    // count never inflates the badge.
    // The trigger's own accessible name carries the count, so it is announced
    // even by screen readers that skip a button's child content.
    expect(await screen.findByRole('button', { name: /3 unread elsewhere/i })).toBeInTheDocument()

    await u.click(screen.getByRole('button', { name: /Switch crew/i }))
    expect(await screen.findByLabelText('3 unread')).toBeInTheDocument()
  })

  it('does not print the crew name twice when its host alias IS its name', async () => {
    // "clouddeskARM / clouddeskARM" reads as a rendering bug rather than detail.
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn({ name: 'clouddeskARM', ssh_host: 'clouddeskARM' })]))
    const u = userEvent.setup()
    renderWithProviders(<InstanceTabBar />)
    const row = await openSwitcher(u, /clouddeskARM/i)
    expect(row.textContent?.match(/clouddeskARM/g) ?? []).toHaveLength(1)
  })

  it('pins one crew out of the dropdown into an always-visible chip, and remembers it', async () => {
    // Nothing pinned by default: the crew lives behind the dropdown.
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    const store = createTestStore({
      instances: { warm: { 'cd-1': { port: 7778, token: 't' } }, activeId: null, mru: ['cd-1'], unread: {} },
    })
    const u = userEvent.setup()
    renderWithProviders(<InstanceTabBar />, { store })

    // No chip row at all until something is pinned, so a single-crew user pays
    // no header width for the feature.
    expect(await screen.findByRole('button', { name: /Switch crew/i })).toBeInTheDocument()
    expect(screen.queryByTestId('crew-chip-row')).toBeNull()

    // Pin it from the crew's own row: one lit/unlit pin per destination, no
    // second list of the same crews.
    await u.click(screen.getByRole('button', { name: /Switch crew/i }))
    const pinItem = await screen.findByTestId('crew-pin-cd-1')
    expect(pinItem).toHaveAttribute('aria-checked', 'false')
    await u.click(pinItem)
    // Persisted as a set of ids, so it survives reloads and pane switches.
    await waitFor(() =>
      expect(JSON.parse(localStorage.getItem('mc-crew-switcher-pinned')!)).toEqual(['cd-1']),
    )
    // ...and the chip is now on screen, outside the menu.
    const row = await screen.findByTestId('crew-chip-row')
    expect(row.textContent).toMatch(/Cloud One/)
  })

  it('marks every wrapper between the inline bar and the pinned row as growable', async () => {
    // The desktop top bar's identity ladder measures the group's content width,
    // with the pinned row contributing none of its own; the row then grows into the
    // group's spare room through these wrappers (index.css, `.topbar.tb-measured`). One wrapper
    // without the hook caps the row at zero width, so every pin reads as cut.
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    const store = createTestStore({
      instances: { warm: { 'cd-1': { port: 7778, token: 't' } }, activeId: null, mru: ['cd-1'], unread: {} },
    })
    const u = userEvent.setup()
    renderWithProviders(<InstanceTabBar variant="inline" />, { store })
    await u.click(await screen.findByRole('button', { name: /Switch crew/i }))
    await u.click(await screen.findByTestId('crew-pin-cd-1'))
    const row = await screen.findByTestId('crew-chip-row')
    const between: string[] = []
    for (let e = row.parentElement; e && !e.classList.contains('instance-tab-bar-inline'); e = e.parentElement) {
      between.push(e.className)
    }
    expect(between.length, 'expected the row inside the inline bar').toBeGreaterThan(0)
    for (const cls of between) expect(cls).toMatch(/\btb-crew-grow\b/)
  })

  it('toggles the pin without switching crews, and keeps the menu open', async () => {
    // The pin shares a row with the destination, so the two must stay separable:
    // pinning a crew the user is not on must not navigate there, and the menu has
    // to survive the click so a second crew can be pinned in the same visit.
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    const store = createTestStore({
      instances: { warm: { 'cd-1': { port: 7778, token: 't' } }, activeId: null, mru: ['cd-1'], unread: {} },
    })
    const u = userEvent.setup()
    renderWithProviders(<InstanceTabBar />, { store })

    await u.click(await screen.findByRole('button', { name: /Switch crew/i }))
    await u.click(await screen.findByTestId('crew-pin-cd-1'))
    expect(store.getState().instances.activeId).toBeNull()

    // Still open, and the same control now reads as checked — the icon is a
    // toggle, not a one-way action.
    const again = await screen.findByTestId('crew-pin-cd-1')
    expect(again).toHaveAttribute('aria-checked', 'true')
    await u.click(again)
    await waitFor(() =>
      expect(JSON.parse(localStorage.getItem('mc-crew-switcher-pinned')!)).toEqual([]),
    )
  })

  it('pins from the keyboard, since Enter is the only way a keyboard user can', async () => {
    // Radix fires `onSelect` for pointer AND Enter/Space; a raw DOM `onClick`
    // fires for neither reliably here, which would leave the icon-only control
    // mouse-only. Arrow keys walk row -> pin, so Enter lands on the pin.
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    const u = userEvent.setup()
    renderWithProviders(<InstanceTabBar />)

    await u.click(await screen.findByRole('button', { name: /Switch crew/i }))
    const pin = await screen.findByTestId('crew-pin-cd-1')
    act(() => { pin.focus() })
    await u.keyboard('{Enter}')
    await waitFor(() =>
      expect(JSON.parse(localStorage.getItem('mc-crew-switcher-pinned')!)).toEqual(['cd-1']),
    )
  })

  it('gives every row its own pin control instead of a separate pin section', async () => {
    // The regression this guards: pinning used to be a second flat list of the
    // same crews below the destinations, so each crew appeared twice.
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    const u = userEvent.setup()
    renderWithProviders(<InstanceTabBar />)

    await u.click(await screen.findByRole('button', { name: /Switch crew/i }))
    // One pin per remote crew, naming its own crew. Local is always a tab, so it has none.
    expect(await screen.findByTestId('crew-pin-cd-1')).toHaveAccessibleName(/Pin Cloud One/i)
    expect(screen.queryByTestId('crew-pin-__local__')).toBeNull()
    // ...and each crew is listed once, as one switch target.
    expect(screen.getAllByRole('menuitemradio', { name: /Cloud One/i })).toHaveLength(1)
  })

  it('keeps the resting pin at full strength, since it is the only affordance', async () => {
    // The labelled "Pin crews" list is gone, so this glyph is the whole feature's
    // discoverability. `--muted` below full strength measures ~2.3:1 on the
    // default themes, under the 3:1 floor a UI control has to clear, and a
    // control a low-vision user cannot see is a feature they cannot reach.
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    const u = userEvent.setup()
    renderWithProviders(<InstanceTabBar />)

    await u.click(await screen.findByRole('button', { name: /Switch crew/i }))
    const glyph = (await screen.findByTestId('crew-pin-cd-1')).querySelector('svg')
    expect(glyph?.getAttribute('class')).toMatch(/text-muted/)
    expect(glyph?.getAttribute('class')).not.toMatch(/opacity-/)
  })

  it('marks a pinned crew by FILL, so no state reads as the unpinned outline', async () => {
    // Fill is the only thing separating pinned from unpinned, and it must not be
    // conditional: a pinned crew rendered as an outline (however tinted) reads as
    // "not pinned" and invites a click that unpins it. Opacity is out for the same
    // reason plus a harder one — `--accent` differs per theme, so no single faded
    // value is measurably above the 3:1 floor everywhere.
    setCrewPins(['cd-1'])
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    const u = userEvent.setup()
    renderWithProviders(<InstanceTabBar />)

    await u.click(await screen.findByRole('button', { name: /Switch crew/i }))
    const glyph = (await screen.findByTestId('crew-pin-cd-1')).querySelector('svg')
    expect(glyph?.getAttribute('class')).toMatch(/fill-current/)
    expect(glyph?.getAttribute('class')).not.toMatch(/opacity-/)
  })

  it('switches by clicking a pinned crew chip, without re-minting a warm pane', async () => {
    setCrewPins(['cd-1'])
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    const store = createTestStore({
      instances: { warm: { 'cd-1': { port: 7778, token: 't' } }, activeId: null, mru: ['cd-1'], unread: {} },
    })
    const u = userEvent.setup()
    renderWithProviders(<InstanceTabBar />, { store })

    // No dropdown to open — the chip is on screen and switches on a single click.
    await u.click(await screen.findByRole('button', { name: /Cloud One/i }))
    expect(store.getState().instances.activeId).toBe('cd-1')
    // A live, warm pane just switches — clicking it must not re-mint.
    await new Promise(r => setTimeout(r, 0))
    expect(api.connectInstance).not.toHaveBeenCalled()
  })

  it('keeps the active chip a plain tab: only the caret opens the menu', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    const store = createTestStore({
      instances: { warm: { 'cd-1': { port: 7778, token: 't' } }, activeId: 'cd-1', mru: ['cd-1'], unread: {} },
    })
    const u = userEvent.setup()
    renderWithProviders(<InstanceTabBar />, { store })

    const chip = await screen.findByRole('button', { name: /Cloud One/i })
    expect(chip).not.toHaveAttribute('aria-haspopup')
    await u.click(chip)
    expect(screen.queryByRole('menu')).toBeNull()
    expect(store.getState().instances.activeId).toBe('cd-1')
  })

  it("draws the chips' and the caret's hints in the page, since the desktop drag band never paints a title", async () => {
    setCrewPins(['cd-1'])
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    const store = createTestStore({
      instances: { warm: {}, activeId: null, mru: ['cd-1'], unread: {} },
    })
    const u = userEvent.setup()
    renderWithProviders(<InstanceTabBar />, { store })

    const chip = await screen.findByRole('button', { name: /Cloud One/i })
    const caret = screen.getByRole('button', { name: /Switch crew/i })
    for (const control of [chip, caret]) {
      expect(control).not.toHaveAttribute('title')
      act(() => { control.focus() })
      expect(await screen.findByRole('tooltip')).toHaveTextContent(control.getAttribute('aria-label')!)
      act(() => { control.blur() })
      await waitFor(() => expect(screen.queryByRole('tooltip')).toBeNull())
    }
    // The menu opens right under the caret, so the caret's hint gives way to it.
    await u.hover(caret)
    expect(await screen.findByRole('tooltip')).toBeInTheDocument()
    await u.click(caret)
    await screen.findByRole('menuitemradio', { name: /Local/i })
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('always shows Local as a tab, even when nothing is pinned', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    const store = createTestStore({
      instances: { warm: { 'cd-1': { port: 7778, token: 't' } }, activeId: 'cd-1', mru: ['cd-1'], unread: {} },
    })
    const u = userEvent.setup()
    renderWithProviders(<InstanceTabBar />, { store })

    await u.click(await screen.findByRole('button', { name: /^Local/i }))
    expect(store.getState().instances.activeId).toBeNull()
  })

  it('ends the crew menu with Add remote crew and Settings, which open the Remote Crews window', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    const u = userEvent.setup()
    renderWithProviders(<InstanceTabBar />)

    await u.click(await screen.findByRole('button', { name: /Switch crew/i }))
    await u.click(await screen.findByTestId('crew-settings'))
    expect(openRemoteCrewsWindow).toHaveBeenCalledWith(false)
    await u.click(await screen.findByRole('button', { name: /Switch crew/i }))
    await u.click(await screen.findByTestId('crew-add-remote'))
    expect(openRemoteCrewsWindow).toHaveBeenLastCalledWith(true)
  })

  it('leads with the active crew and keeps it out of the pinned row', async () => {
    // Both destinations pinned, Local active: the chip row carries only the crew.
    setCrewPins(['__local__', 'cd-1'])
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    const store = createTestStore({
      instances: { warm: { 'cd-1': { port: 7778, token: 't' } }, activeId: null, mru: ['cd-1'], unread: {} },
    })
    renderWithProviders(<InstanceTabBar />, { store })

    const row = await screen.findByTestId('crew-chip-row')
    expect(row.textContent).toMatch(/Cloud One/)
    expect(row.textContent).not.toMatch(/Local/)
  })

  it('stable order keeps a pinned active crew in place instead of leading with it', async () => {
    // Frequent switchers opt in: the crew on screen holds its configured slot and
    // is only highlighted, so switching never reshuffles the row.
    setCrewPins(['__local__', 'cd-1'])
    setStableOrder(true)
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    const store = createTestStore({
      instances: { warm: { 'cd-1': { port: 7778, token: 't' } }, activeId: 'cd-1', mru: ['cd-1'], unread: {} },
    })
    const { container } = renderWithProviders(<InstanceTabBar />, { store })

    // No separate leading active chip — the active crew lives inside the row.
    const row = await screen.findByTestId('crew-chip-row')
    expect(container.querySelector('.tb-crew-active-chip')).toBeNull()
    // Both pinned destinations are in the row, in their configured order.
    expect(row.textContent).toMatch(/Local/)
    expect(row.textContent).toMatch(/Cloud One/)
    // ...and the active crew is highlighted where it sits, not moved.
    expect(within(row).getByRole('button', { name: /Cloud One/i })).toHaveAttribute('aria-current', 'true')
  })

  it('still leads with the active crew under stable order when it is NOT pinned', async () => {
    // Stable order fixes the pinned row; an unpinned active crew has no slot
    // there, so it still leads to stay reachable without opening the dropdown.
    setCrewPins(['__local__'])
    setStableOrder(true)
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    const store = createTestStore({
      instances: { warm: { 'cd-1': { port: 7778, token: 't' } }, activeId: 'cd-1', mru: ['cd-1'], unread: {} },
    })
    const { container } = renderWithProviders(<InstanceTabBar />, { store })

    const lead = await waitFor(() => {
      const el = container.querySelector('.tb-crew-active-chip')
      expect(el).not.toBeNull()
      return el as HTMLElement
    })
    expect(lead.textContent).toMatch(/Cloud One/)
  })

  it('toggles stable order from the dropdown, persists it, and keeps the menu open', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    const store = createTestStore({
      instances: { warm: { 'cd-1': { port: 7778, token: 't' } }, activeId: 'cd-1', mru: ['cd-1'], unread: {} },
    })
    const u = userEvent.setup()
    renderWithProviders(<InstanceTabBar />, { store })

    await u.click(await screen.findByRole('button', { name: /Switch crew/i }))
    const toggle = await screen.findByTestId('crew-stable-order-toggle')
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    await u.click(toggle)
    // Persisted, and the menu stayed open so the checkmark flip is visible and a
    // second adjustment needs no reopen.
    await waitFor(() => expect(localStorage.getItem('mc-crew-switcher-stable-order')).toBe('1'))
    expect(await screen.findByTestId('crew-stable-order-toggle')).toHaveAttribute('aria-checked', 'true')
  })

  it('breaks and clamps an unbreakable list error so it cannot paint over the notice\'s own Ask-the-agent control', async () => {
    const unbreakable = '<!DOCTYPE html><html><head><meta charset="utf-8">'
    vi.mocked(api.listInstances).mockRejectedValue(new Error(unbreakable))
    renderWithProviders(<InstanceTabBar />)

    const notice = await screen.findByTestId('instance-tab-bar-list-error')
    expect(within(notice).getByRole('button', { name: /Ask the agent/i })).toBeInTheDocument()
    // `truncate` on the flex root cannot ellipsise, and its nowrap inherits down
    // and removes the message's last break opportunity.
    expect(notice.className).not.toMatch(/truncate|whitespace-nowrap/)
    const msg = within(notice).getByText(unbreakable)
    expect(msg.className).toMatch(/line-clamp-1/)
    // No `break-all`: the span's own `overflow-wrap: anywhere` breaks the unbreakable
    // token AND prefers word boundaries, so prose does not get cut mid-word.
    expect(msg.className).not.toMatch(/break-all/)
  })

  it("hands the agent the list read's own report, not the newest one with the same text", async () => {
    // A proxy answers every request it gives up on with one body, so a message
    // match would name whichever request timed out last.
    __resetErrorJournalForTests()
    __resetNavSeamForTests()
    sessionStorage.clear()
    installSoftNavigate(() => {})
    onTestFinished(() => { __resetNavSeamForTests(); __resetErrorJournalForTests(); sessionStorage.clear() })
    const text = 'The gateway took too long to answer (HTTP 524)'
    const own = recordError({ source: 'api', message: text, status: 524, endpoint: '/api/instances' })
    recordError({ source: 'api', message: text, status: 524, endpoint: '/api/system' })
    vi.mocked(api.listInstances).mockRejectedValue(attachReport(new Error(text), own))
    const u = userEvent.setup()
    renderWithProviders(<InstanceTabBar />)

    const notice = await screen.findByTestId('instance-tab-bar-list-error')
    await u.click(within(notice).getByRole('button', { name: /Ask the agent/i }))
    const prompt = consumeChatHandoff()
    expect(prompt).toContain('/api/instances')
    expect(prompt).not.toContain('/api/system')
  })

  it("stays quiet when the relay answers that the Crew's host is offline", async () => {
    // The relay window's reconnecting cover says it; the bar must not add the
    // relay's raw sentence in red beside the crew pill.
    const offline = Object.assign(new Error('The Crew is not connected to the relay.'), {
      status: 503, body: '{"reason":"crew_not_connected","message":"The Crew is not connected to the relay."}',
    })
    vi.mocked(api.listInstances).mockRejectedValue(offline)
    renderWithProviders(<InstanceTabBar variant="inline" />)
    await waitFor(() => expect(api.listInstances).toHaveBeenCalled())
    await new Promise(r => setTimeout(r, 0))
    expect(screen.queryByTestId('instance-tab-bar-list-error')).toBeNull()
  })

  it('stays quiet while the gateway is offline, then re-reads once it is back (Bug Bash row 50)', async () => {
    // The header's offline status says it; the bar must not add the browser's
    // raw "Failed to fetch" in red beside it, nor keep it after the gateway returns.
    setGatewayConnected(false)
    onTestFinished(() => setGatewayConnected(true))
    vi.mocked(api.listInstances).mockRejectedValue(new TypeError('Failed to fetch'))
    renderWithProviders(<InstanceTabBar variant="inline" />)
    await waitFor(() => expect(api.listInstances).toHaveBeenCalled())
    await act(async () => { await new Promise(r => setTimeout(r, 0)) })
    expect(screen.queryByTestId('instance-tab-bar-list-error')).toBeNull()
    const reads = vi.mocked(api.listInstances).mock.calls.length
    vi.mocked(api.listInstances).mockResolvedValue({ active: true, instances: [] } as never)
    act(() => setGatewayConnected(true))
    await waitFor(() => expect(vi.mocked(api.listInstances).mock.calls.length).toBeGreaterThan(reads))
    expect(screen.queryByText('Failed to fetch')).toBeNull()
  })

  it('marks the list-failure notice so the desktop top bar gives it only spare room', async () => {
    // The desktop top bar's identity ladder measures the group's content width.
    // The notice (up to 320px) would raise that width and collapse the rest of
    // the group to make room for it; index.css hooks this class to give it the
    // group's spare room only. The message carries its own hook so that it alone gives way:
    // the warning icon and the hand-off stay whole instead of being clipped.
    vi.mocked(api.listInstances).mockRejectedValue(new Error('registry unavailable'))
    renderWithProviders(<InstanceTabBar variant="inline" />)
    const notice = await screen.findByTestId('instance-tab-bar-list-error')
    expect(notice.className).toMatch(/\btb-crew-notice\b/)
    expect(within(notice).getByText('registry unavailable').className).toMatch(/\btb-crew-notice-msg\b/)
  })

  it('carries the full list-failure text as the message tooltip, since the flow bar can squeeze it to a few letters', async () => {
    // The clamp and the spare-room sizing together can leave only an ellipsis
    // (or nothing) of the message visible; the title keeps the whole sentence,
    // including the part naming what to do about it, reachable on hover.
    const failure = 'registry unavailable: the crews service did not answer in time'
    vi.mocked(api.listInstances).mockRejectedValue(new Error(failure))
    renderWithProviders(<InstanceTabBar variant="inline" />)
    const notice = await screen.findByTestId('instance-tab-bar-list-error')
    expect(within(notice).getByText(failure)).toHaveAttribute('title', failure)
  })

  it('stays hidden on the gateway\'s own instances_disabled 403, since the feature is simply off', async () => {
    const off = Object.assign(new ApiError(403, 'instances feature is disabled'), {
      body: JSON.stringify({ error: 'instances feature is disabled', code: 'instances_disabled' }),
    })
    vi.mocked(api.listInstances).mockRejectedValue(off)
    const { container } = renderWithProviders(<InstanceTabBar variant="inline" />)
    await waitFor(() => expect(api.listInstances).toHaveBeenCalled())
    await waitFor(() => expect(container).toBeEmptyDOMElement())
    expect(screen.queryByTestId('instance-tab-bar-list-error')).toBeNull()
  })

  it('stays hidden on an owner-only 403, since the list is not this person\'s to read (a Shared Crew teammate)', async () => {
    const denied = Object.assign(new ApiError(403, 'owner authorization required'), {
      body: JSON.stringify({ error: 'owner authorization required', code: 'owner_only' }),
    })
    vi.mocked(api.listInstances).mockRejectedValue(denied)
    // The bar is empty while the list loads too, so a second reader of the key says
    // when the refusal has landed; both render in the same commit.
    function ListStatus() {
      const { status } = useQuery({ queryKey: ['instances'], queryFn: () => api.listInstances() })
      return <output data-testid="list-status">{status}</output>
    }
    renderWithProviders(<><InstanceTabBar variant="inline" /><ListStatus /></>)
    await waitFor(() => expect(screen.getByTestId('list-status')).toHaveTextContent('error'))
    expect(screen.queryByRole('group')).toBeNull()
    expect(screen.queryByTestId('instance-tab-bar-list-error')).toBeNull()
  })

})

describe('resolvePinnedPref', () => {
  it('reads a stored id list', () => {
    expect(resolvePinnedPref(JSON.stringify(['a', 'b']), null)).toEqual(['a', 'b'])
  })

  it('ignores a corrupted or non-array value instead of throwing', () => {
    expect(resolvePinnedPref('{oops', null)).toEqual([])
    expect(resolvePinnedPref('"a string"', null)).toEqual([])
    expect(resolvePinnedPref(JSON.stringify([1, 'a', null]), null)).toEqual(['a'])
  })

  it('migrates the legacy expand switch to a pinned Local, not to nothing', () => {
    // Someone who had the switcher pinned open wanted chips; migrating them to
    // an empty set would read as the feature having been removed.
    expect(resolvePinnedPref(null, '1')).toEqual(['__local__'])
    expect(resolvePinnedPref(null, '0')).toEqual([])
  })

  it('prefers a stored set over the legacy switch', () => {
    expect(resolvePinnedPref(JSON.stringify(['cd-1']), '1')).toEqual(['cd-1'])
  })

  it('defaults to nothing pinned', () => {
    expect(resolvePinnedPref(null, null)).toEqual([])
  })
})

describe('clippedChipIds', () => {
  // jsdom performs no layout, so this rule is only testable as a pure function —
  // every offset in a rendered test is 0.
  it('reports a chip whose trailing edge passes the visible width', () => {
    expect([
      ...clippedChipIds(
        [
          { id: 'a', left: 0, width: 80 },
          { id: 'b', left: 84, width: 80 },
          { id: 'c', left: 168, width: 80 },
        ],
        200,
      ),
    ]).toEqual(['c'])
  })

  it('counts the partially visible chip at the boundary as clipped', () => {
    // It is exactly the chip a user cannot read, so the dropdown has to account
    // for it — the fade marks that edge rather than pretending it is present.
    expect([...clippedChipIds([{ id: 'a', left: 0, width: 120 }], 100)]).toEqual(['a'])
  })

  it('tolerates a sub-pixel overhang', () => {
    expect(clippedChipIds([{ id: 'a', left: 0, width: 100.4 }], 100).size).toBe(0)
  })

  it('reports nothing when every chip fits', () => {
    expect(
      clippedChipIds([{ id: 'a', left: 0, width: 80 }, { id: 'b', left: 84, width: 80 }], 400).size,
    ).toBe(0)
  })

  it('handles an empty row', () => {
    expect(clippedChipIds([], 300).size).toBe(0)
  })
})

describe('InstanceTabBar — relay Crew tabs', () => {
  const relayStore = () => createTestStore({
    instances: {
      warm: {}, activeId: null, mru: [], unread: {},
      relayTabs: [{ id: 'r1', name: 'Team One' }], relayLive: ['r1'], relayActive: null,
    },
  })
  const installBridge = () => {
    const api = {
      openPane: vi.fn(async () => ({ ok: true })),
      closePane: vi.fn(async () => undefined),
      onPaneEvent: vi.fn(() => () => {}),
    }
    ;(window as unknown as { relayCrewAPI?: unknown }).relayCrewAPI = api
    onTestFinished(() => { delete (window as unknown as { relayCrewAPI?: unknown }).relayCrewAPI })
    return api
  }

  it('gives an open relay Crew no row of its own while the Remote Crews group lists it', async () => {
    installBridge()
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    renderWithProviders(<InstanceTabBar listedRelayCrews={new Set(['r1'])} />, { store: relayStore() })
    const u = userEvent.setup()
    await openSwitcher(u, /Cloud One/)
    const rows = screen.getAllByRole('menuitemradio').map(r => r.textContent ?? '')
    expect(rows.some(t => t.includes('Team One'))).toBe(false)
    expect(screen.queryByTestId('crew-close-relay:r1')).toBeNull()
  })

  it('keeps an open relay Crew its own row and × while no group lists it (a failed list read)', async () => {
    const bridge = installBridge()
    vi.mocked(api.listInstances).mockResolvedValue(listResp([conn()]))
    renderWithProviders(<InstanceTabBar listedRelayCrews={new Set()} />, { store: relayStore() })
    const u = userEvent.setup()
    await openSwitcher(u, /Cloud One/)
    const rows = screen.getAllByRole('menuitemradio').map(r => r.textContent ?? '')
    expect(rows.some(t => t.includes('Team One'))).toBe(true)
    await u.click(screen.getByTestId('crew-close-relay:r1'))
    expect(bridge.closePane).toHaveBeenCalledWith('r1')
  })

  it('names the relay Crew in front in the bar', async () => {
    installBridge()
    vi.mocked(api.listInstances).mockResolvedValue(listResp([]))
    const store = relayStore()
    act(() => { store.dispatch(relayPaneOpened({ id: 'r1', name: 'Team One' })) })
    renderWithProviders(<InstanceTabBar />, { store })
    expect((await screen.findAllByText('Team One')).length).toBeGreaterThan(0)
  })
})

describe('InstanceTabBar — a crew turned Off', () => {
  it('lists no row and no tunnel error for a crew turned Off in Remote Crew', async () => {
    // Off keeps `was_connected`, and the refused connect leaves an error status.
    const main = conn({ id: 'main', name: 'Main Crew', was_connected: true })
    const off = conn({
      id: 'demo',
      name: 'Demo Crew',
      via_instance_id: 'main',
      was_connected: true,
      disabled: true,
      status: { instance_id: 'demo', state: 'error', error: 'instance is disabled' },
    })
    vi.mocked(api.listInstances).mockResolvedValue(listResp([main, off]))
    const u = userEvent.setup()
    renderWithProviders(<InstanceTabBar />)

    await openSwitcher(u, /Main Crew/i)
    expect(screen.queryByRole('menuitemradio', { name: /Demo Crew/i })).toBeNull()
    expect(screen.queryByText(/tunnel error/i)).toBeNull()
  })
})