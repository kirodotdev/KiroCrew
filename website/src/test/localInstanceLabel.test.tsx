/**
 * `dashboard.instance_label` names this computer wherever the dashboard calls it
 * "Local": the crew switcher's Local chip and row (the hub's and a remote pane's),
 * the row the `+` menu draws before any remote crew exists, and the sidebar's
 * Local machine group. Unset, every one of them reads the translated "Local".
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { renderWithProviders, createTestStore } from './helpers'
import InstanceTabBar, { localSwitcherEntry, setCrewPins, setStableOrder } from '../components/InstanceTabBar'
import { parseHostModel } from '../components/EmbeddedHostBridge'
import { LocalGroupHeader } from '../pages/chat-sidebar/CrewGroups'
import type { HostModel } from '../store/instancesSlice'
import type { InstanceView, SsoStatus } from '../api/client'
import en from '../i18n/locales/en.json'

const T = en.components.instanceTabBar
const S = en.pages.chatSidebar

const branding = vi.hoisted(() => ({ instanceLabel: '' }))
vi.mock('../hooks/useBranding', () => ({
  useBranding: () => ({
    botName: 'Kiro Crew',
    avatar: '/logo.png',
    directLocal: false,
    desktopLauncher: false,
    remoteEditor: '',
    remoteEditorHost: '',
    instanceLabel: branding.instanceLabel,
    // The answered label: what the switcher, the sidebar and the pane relay read.
    localName: branding.instanceLabel,
  }),
}))
vi.mock('../api/client', () => ({
  ApiError: class extends Error {},
  api: { listInstances: vi.fn(), connectInstance: vi.fn() },
}))
import { api } from '../api/client'
vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => false) }))
import { isEmbeddedPane } from '../lib/embedded'
vi.mock('../components/remoteCrewsWindowStore', () => ({ openRemoteCrewsWindow: vi.fn() }))

const okSso: SsoStatus = { state: 'ok', seconds_remaining: 72000, expires_at: null, reason: 'valid' }
const studio: InstanceView = {
  id: 'studio',
  name: 'Studio',
  ssh_host: 'studio-alias',
  remote_port: 7777,
  local_port: 7778,
  ttl: '20h',
  remote_bin: '',
  was_connected: false,
  status: { instance_id: 'studio', state: 'connected', local_port: 7778, remote_port: 7777 },
}
const listResp = (instances: InstanceView[]) => ({ active: true, instances, warm_set_cap: 5, sso: okSso })

const hostModel = (over: Partial<HostModel> = {}): HostModel => ({
  tabs: [{ id: 'studio', name: 'Studio', sshHost: 'studio-alias', state: 'connected', unread: 0 }],
  activeId: 'studio',
  self: null,
  macInset: false,
  winInset: false,
  linuxInset: false,
  focusMode: null,
  electron: true,
  pinnedCrews: [],
  stableOrder: false,
  chatCompleteNotify: false,
  ...over,
})

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(api.listInstances).mockReset()
  localStorage.clear()
  setCrewPins([])
  setStableOrder(false)
  branding.instanceLabel = ''
  vi.mocked(isEmbeddedPane).mockReturnValue(false)
})

describe('localSwitcherEntry', () => {
  it('reads the translated Local with no label, exactly as before', () => {
    expect(localSwitcherEntry('')).toEqual({
      id: null, name: T.local, detail: T.local_dashboard, title: T.local_dashboard, unread: 0, labeled: false,
    })
    expect(localSwitcherEntry('   ').name).toBe(T.local)
  })

  it('names the entry with the label and keeps saying it is the local dashboard', () => {
    expect(localSwitcherEntry('Mac')).toEqual({
      id: null, name: 'Mac', detail: T.local_dashboard, title: `Mac — ${T.local_dashboard}`, unread: 0, labeled: true,
    })
  })
})

describe('the hub switcher', () => {
  it('names the Local chip and its menu row with the label', async () => {
    branding.instanceLabel = 'Mac'
    vi.mocked(api.listInstances).mockResolvedValue(listResp([studio]))
    const u = userEvent.setup()
    renderWithProviders(<InstanceTabBar />)
    const chip = await screen.findByRole('button', { name: `Mac — ${T.local_dashboard}` })
    expect(chip).toHaveTextContent('Mac')
    // The phone header's hook for a chip that reads the user's label (shell-chrome.css).
    expect(chip).toHaveClass('tb-chip-labeled')
    await u.click(screen.getByRole('button', { name: /Switch crew/i }))
    const row = await screen.findByRole('menuitemradio', { name: /^Mac/ })
    expect(row).toHaveAttribute('title', `Mac — ${T.local_dashboard}`)
    expect(screen.queryByRole('menuitemradio', { name: new RegExp(`^${T.local}\\b`) })).toBeNull()
  })

  it('reads Local with no label', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(listResp([studio]))
    renderWithProviders(<InstanceTabBar />)
    const chip = await screen.findByRole('button', { name: T.local_dashboard })
    expect(chip).toHaveTextContent(T.local)
    // Unlabeled, the chip takes none of the label's phone-header rules.
    expect(chip).not.toHaveClass('tb-chip-labeled')
  })

  it('wraps the labeled Local row only: a crew\'s row still ellipsises', async () => {
    branding.instanceLabel = 'Mac'
    vi.mocked(api.listInstances).mockResolvedValue(listResp([studio]))
    const u = userEvent.setup()
    renderWithProviders(<InstanceTabBar />)
    await u.click(await screen.findByRole('button', { name: /Switch crew/i }))
    const name = async (row: RegExp) => within(await screen.findByRole('menuitemradio', { name: row })).getByTestId('switcher-row-name')
    expect(await name(/^Mac/)).toHaveAttribute('class', '[overflow-wrap:anywhere]')
    expect(await name(/^Studio/)).toHaveAttribute('class', 'truncate')
    expect(screen.getByRole('menu').className).toContain('max-w-[min(340px,calc(100vw-16px))]')
  })

  it('with no label, ellipsises every row and leaves both menus their usual width', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(listResp([studio]))
    const u = userEvent.setup()
    const { unmount } = renderWithProviders(<InstanceTabBar />)
    await u.click(await screen.findByRole('button', { name: /Switch crew/i }))
    const names = await screen.findAllByTestId('switcher-row-name')
    expect(names.map(n => [n.textContent, n.className])).toEqual([[T.local, 'truncate'], ['Studio', 'truncate']])
    expect(screen.getByRole('menu')).toHaveClass('min-w-[240px]', 'max-w-[340px]')
    expect(screen.getByRole('menu').className).not.toContain('100vw-16px')
    unmount()
    vi.mocked(api.listInstances).mockResolvedValue(listResp([]))
    renderWithProviders(<InstanceTabBar />)
    await u.click(await screen.findByTestId('crew-switcher-add'))
    const current = (await screen.findAllByRole('menuitem')).find(el => el.getAttribute('aria-current') === 'page')
    expect(current).toHaveTextContent(T.local)
    expect(current).not.toHaveAttribute('title')
    expect(screen.getByRole('menu').className).not.toContain('100vw-16px')
  })

  it('names the current row of the + menu with the label before any remote crew exists', async () => {
    branding.instanceLabel = 'Mac'
    vi.mocked(api.listInstances).mockResolvedValue(listResp([]))
    const u = userEvent.setup()
    renderWithProviders(<InstanceTabBar />)
    await u.click(await screen.findByTestId('crew-switcher-add'))
    const current = (await screen.findAllByRole('menuitem')).find(el => el.getAttribute('aria-current') === 'page')
    expect(current).toHaveTextContent('Mac')
    expect(current).toHaveAttribute('title', 'Mac')
  })
})

describe('a remote pane switcher', () => {
  it("names its Local entry with the hub's relayed label, not the pane's own", async () => {
    vi.mocked(isEmbeddedPane).mockReturnValue(true)
    // The pane's own branding is the remote gateway's: it must not name the hub.
    branding.instanceLabel = 'Studio box'
    const store = createTestStore({
      instances: { warm: {}, activeId: null, mru: [], unread: {}, host: hostModel({ localLabel: 'Mac' }) },
    })
    const u = userEvent.setup()
    renderWithProviders(<InstanceTabBar variant="inline" />, { store })
    await u.click(await screen.findByRole('button', { name: /Switch crew/i }))
    expect(screen.getByRole('menuitemradio', { name: /^Mac/ })).toBeTruthy()
    expect(screen.queryByRole('menuitemradio', { name: /Studio box/ })).toBeNull()
  })

  it('reads Local when the hub relays no label (an older hub)', async () => {
    vi.mocked(isEmbeddedPane).mockReturnValue(true)
    branding.instanceLabel = 'Studio box'
    const store = createTestStore({
      instances: { warm: {}, activeId: null, mru: [], unread: {}, host: hostModel() },
    })
    const u = userEvent.setup()
    renderWithProviders(<InstanceTabBar variant="inline" />, { store })
    await u.click(await screen.findByRole('button', { name: /Switch crew/i }))
    expect(screen.getByRole('menuitemradio', { name: new RegExp(`^${T.local}`) })).toBeTruthy()
  })
})

describe("the host model's localLabel", () => {
  const parse = (localLabel: unknown) =>
    parseHostModel({ type: 'mc-host-model', v: 1, tabs: [], localLabel })?.localLabel

  it('keeps a string, trimmed and capped at 50 code points', () => {
    expect(parse(' Mac ')).toBe('Mac')
    expect(parse('é'.repeat(60))).toBe('é'.repeat(50))
  })

  it('drops anything that is not a string', () => {
    expect(parse(undefined)).toBe('')
    expect(parse({ html: '<b>x</b>' })).toBe('')
    expect(parse(42)).toBe('')
  })
})

describe("the host model's localLabelStaleSince", () => {
  it('keeps a positive time and reads anything else as no failure', () => {
    const parse = (localLabelStaleSince: unknown) =>
      parseHostModel({ type: 'mc-host-model', v: 1, tabs: [], localLabelStaleSince })?.localLabelStaleSince
    expect(parse(1_700)).toBe(1_700)
    for (const bad of [undefined, 0, -1, NaN, '1700', true]) expect(parse(bad)).toBe(0)
  })
})

describe('the sidebar Local group header', () => {
  it('reads the label, wrapped rather than cut, as a touch screen has no hover hint', () => {
    branding.instanceLabel = 'Mac'
    render(<LocalGroupHeader />)
    const header = screen.getByTestId('machine-group-local')
    expect(header).toHaveTextContent(/^Mac$/)
    const name = header.querySelector('span')!
    expect(name).not.toHaveClass('truncate')
    expect(name.className).toContain('[overflow-wrap:anywhere]')
  })

  it('reads the translated Local with no label', () => {
    render(<LocalGroupHeader />)
    const header = screen.getByTestId('machine-group-local')
    expect(header).toHaveTextContent(S.machine_group_local)
    expect(header.querySelector('span')).toHaveAttribute('class', 'min-w-0 truncate')
  })
})
