/**
 * The sidebar Apps list's right-click menu (#7883), pinned at the App level:
 * real shell, real rail, real drag sensors, mocked pages. The menu is composed
 * from the rail's app rows, the registry's update map and the rail's dnd-kit
 * sensors, so only the assembled shell shows how the pieces interact. The
 * contract this file pins:
 *
 * - a right-click on an installed app's row opens a menu at the pointer with
 *   Details, Open in Library, Disable, Unpin and Uninstall…, and focus
 *   moves into it. When the registry reports a newer version, whatever the
 *   app's lifecycle, the menu adds Update to that version and the row carries
 *   an update mark named for it. A locked app offers no Uninstall…. When the
 *   registry read fails, the menu shows the failure through `ErrorNotice`,
 *   with an Ask the agent item the notice describes. A backend that keeps
 *   failing to start gets the same notice and item, so its failure is not
 *   left to the row mark's tooltip.
 * - Details leaves for the detail page through the navigation leave guard, so
 *   a page holding a draft is asked first and a refusal keeps the user where
 *   they are. It carries no router state, so the detail page starts no update.
 *   Update carries `autoAction: 'update'`. Open in Library, Disable and
 *   Uninstall… go to the Library with a `railIntent` naming the app.
 * - Mark notifications as read shows only while the app has unread bell notes,
 *   and acknowledges each of them. The menu closes once they land, and a
 *   failed acknowledgement keeps it open with an `ErrorNotice`.
 * - offline, the items that change the app are dimmed and refuse to run, as
 *   the Library tile's are, and the menu shows the offline reason row.
 * - an orphaned app's row carries the attention mark, and the "N more" toggle
 *   carries a mark while a hidden row has one.
 * - Unpin writes the row's id into `mc-app-nav-hidden`, the row leaves the
 *   rail through its live filter, and focus lands on the next app row rather
 *   than on the detached one.
 * - a left click still navigates, and the active row pulled in from the "N
 *   more" overflow has the menu. A touch hold on a draggable row lifts it for
 *   reorder, and lifting the finger without moving opens the menu with the
 *   order unchanged. Escape closes the menu without closing the phone nav
 *   drawer, and a hand-off to the page already on screen closes the drawer.
 *
 * Navigation checks read a location probe rendered beside `App`, so none of
 * them waits on a lazily loaded page. Same isolation shape as
 * App.appNavHiddenFilter.test.tsx: routed pages are mocked so App mounts
 * without real page trees.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, waitFor, act, fireEvent, within } from '@testing-library/react'
import { useLocation } from 'react-router-dom'
import { renderWithProviders } from './helpers'
import App from '../App'
import { NavigationLeaveGuardProvider } from '../components/NavigationLeaveGuard'
import { api } from '../api/client'
import { APP_NAV_HIDDEN_KEY, APP_NAV_ORDER_KEY } from '../lib/appNavHidden'
import { addNotification } from '../store/notificationsSlice'
import { sseDisconnected } from '../store/dashboardSlice'
import { consumeChatHandoff } from '../utils/errorReport'
import { waitForMenuFocusRestore } from './focusRestore'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'

/** The page on screen at /chat. It registers the leave guard the tests flip. */
const leaveGuard = vi.hoisted(() => ({ allow: true }))

vi.mock('../pages/ChatPage', async () => {
  const { useRegisterNavigationLeaveGuard } = await import('../components/NavigationLeaveGuard')
  function ChatPageStub() {
    useRegisterNavigationLeaveGuard(() => leaveGuard.allow)
    return null
  }
  return { default: ChatPageStub }
})
vi.mock('../pages/AppDetailPage', () => ({ default: () => null }))
vi.mock('../pages/apps/DiscoverPage', () => ({ default: () => null }))
vi.mock('../pages/apps/LibraryPage', () => ({ default: () => null }))
vi.mock('../pages/AppPage', () => ({ default: () => null }))
vi.mock('../pages/MigrationPage', () => ({ default: () => null }))
vi.mock('../pages/NotificationsPage', () => ({ default: () => null }))
vi.mock('../pages/KiroCrewAgentsPage', () => ({ default: () => null }))
vi.mock('../pages/ProjectsPage', () => ({ default: () => null }))
vi.mock('../pages/LogsPage', () => ({ default: () => null }))
vi.mock('../pages/SettingsPage', () => ({ default: () => null }))
vi.mock('../pages/SchedulePage', () => ({ default: () => null }))
vi.mock('../pages/HooksPage', () => ({ default: () => null }))
vi.mock('../pages/CapabilitiesPage', () => ({ default: () => null }))
vi.mock('../pages/KnowledgePage', () => ({ default: () => null }))
vi.mock('../pages/DeveloperPage', () => ({ default: () => null }))
vi.mock('../pages/ArtifactsPage', () => ({ default: () => null }))
vi.mock('../pages/ArtifactDetailPage', () => ({ default: () => null }))
vi.mock('../pages/ArtifactDeployPage', () => ({ default: () => null }))
vi.mock('../pages/EmbedSettingsPage', () => ({ default: () => null }))
vi.mock('../pages/PopoutFrame', () => ({ default: () => null }))
vi.mock('../pages/ArtifactPopoutFrame', () => ({ default: () => null }))
// The real hook marks the gateway connected when its socket opens; this stub's
// socket opens on mount, since a status reply alone never reads as online.
vi.mock('../hooks/useWebSocket', async () => {
  const { useEffect } = await import('react')
  const { useDispatch } = await import('react-redux')
  const { sseConnected } = await import('../store/dashboardSlice')
  return {
    useWebSocket: () => {
      const dispatch = useDispatch()
      useEffect(() => { dispatch(sseConnected()) }, [dispatch])
      return { subscribeLogs: () => {}, subscribeSubagents: () => {}, forceReconnect: () => {} }
    },
  }
})
vi.mock('../hooks/useAgents', () => ({ useAgents: vi.fn(() => ({ agents: [{ name: 'kirocrew' }], defaultAgent: 'kirocrew' })) }))
vi.mock('../hooks/useDashboardHealthProbe', () => ({ useDashboardHealthProbe: () => {} }))
vi.mock('../providers/context', () => ({ useProvider: () => ({ id: 'acp' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span>, Lightbox: () => null }))
vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [] }),
    ackNotification: vi.fn().mockResolvedValue({ ok: true }),
    status: vi.fn().mockResolvedValue({ uptime: '1h', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0 }),
    sessionsUsage: vi.fn().mockResolvedValue({ usage: { available: false } }),
    listApps: vi.fn().mockResolvedValue([]),
    listRegistry: vi.fn().mockResolvedValue({ apps: [], categoryOrder: [], editorialSections: [] }),
    system: vi.fn().mockResolvedValue({ mem_used_gb: 4.0, mem_total_gb: 16.0, cpu_pct: 25.0, disk_total_gb: 100.0, disk_free_gb: 60.0 }),
    chatSlotAgent: vi.fn().mockResolvedValue({}),
    chatSlotReasoningEffort: vi.fn().mockResolvedValue({}),
    chatSlotModel: vi.fn().mockResolvedValue({}),
    chatMode: vi.fn().mockResolvedValue({}),
    listInstances: vi.fn().mockResolvedValue({ instances: [], warm_set_cap: 5 }),
    approvals: vi.fn().mockResolvedValue([]),
  },
  isAuthBannerShown: vi.fn(() => false),
  ApiError: class extends Error { status: number; constructor(s: number, m: string) { super(m); this.status = s } },
}))

/**
 * Set the viewport `useIsMobile` reads. The hook caches on `window.matchMedia`'s
 * function identity, so a fresh function per test makes it re-read the
 * breakpoint.
 */
function setViewport(phone: boolean) {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    configurable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches: phone && query === '(max-width: 767px)', media: query, onchange: null,
      addListener: vi.fn(), removeListener: vi.fn(),
      addEventListener: vi.fn(), removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  })
}
setViewport(false)
globalThis.ResizeObserver = class {
  observe() {}
  unobserve() {}
  disconnect() {}
} as unknown as typeof ResizeObserver

/**
 * An installed app with a UI page, so `appNavTarget` gives it a sidebar row
 * (`app-<name>`). Path-installed and gateway-managed by default.
 */
function mkApp(name: string, displayName: string, extra: Record<string, unknown> = {}) {
  return {
    name,
    displayName,
    enabled: true,
    origin: 'local',
    lifecycle: 'gateway',
    source: `/home/dev/apps/${name}`,
    manifest: { ui: { entry: 'index.mjs', pages: [{ route: '/', label: displayName }] } },
    ...extra,
  }
}
const pathApp = mkApp('path-demo', 'Path Demo')
const keeperApp = mkApp('keeper-demo', 'Keeper Demo')
const registryApp = mkApp('reg-demo', 'Reg Demo', { origin: 'registry', source: 'registry:official' })
/** Manages its own updates (`app` lifecycle). The registry still reports its updates, but the store cannot run them. */
const selfManagedApp = mkApp('self-demo', 'Self Demo', { origin: 'registry', source: 'registry:official', lifecycle: 'app' })
/** A registry row reporting a newer version of the installed app. */
const registryUpdate = (name: string) => ({ name, displayName: name, version: '9.9.9', updateAvailable: true })
const registryNoUpdate = (name: string) => ({ name, displayName: name, version: '1.0.0', updateAvailable: false })

/** The router's location, rendered beside `App` instead of inside its routes. */
function LocationProbe() {
  const location = useLocation()
  const state = location.state as { autoAction?: string; railIntent?: { app: string; action: string } } | null
  return (
    <div
      data-testid="location-probe"
      data-path={location.pathname}
      data-auto-action={state?.autoAction ?? ''}
      data-rail-intent={state?.railIntent ? `${state.railIntent.action}:${state.railIntent.app}` : ''}
    />
  )
}

function renderApp({
  route = '/chat',
  apps = [pathApp, keeperApp],
  registry = [] as object[],
  registryFailure = null as Error | null,
} = {}) {
  vi.mocked(api.listApps).mockResolvedValue(apps)
  if (registryFailure) vi.mocked(api.listRegistry).mockRejectedValue(registryFailure)
  else vi.mocked(api.listRegistry).mockResolvedValue({ apps: registry, categoryOrder: [], editorialSections: [] })
  return renderWithProviders(
    <NavigationLeaveGuardProvider><App /><LocationProbe /></NavigationLeaveGuardProvider>,
    { route },
  )
}

const appRow = (name: string) => screen.getByRole('button', { name })
/** The rail shows the app rows once the apps fetch has landed. */
const railReady = (name: string) => waitFor(() => expect(screen.getByRole('button', { name })).toBeInTheDocument())
const openMenuOn = (row: HTMLElement) => {
  fireEvent.contextMenu(row, { clientX: 40, clientY: 20 })
  return screen.getByRole('menu')
}
/** Each item's label, without the outcome hint some items show under it. */
const itemLabels = (menu: HTMLElement) => within(menu).getAllByRole('menuitem').map(item => {
  const copy = item.cloneNode(true) as HTMLElement
  copy.querySelectorAll('[data-rail-hint]').forEach(hint => hint.remove())
  return copy.textContent?.trim()
})
/**
 * Opens the menu on the named row, reads its labels, and closes it. A modal menu
 * hides the rail from the accessibility tree, so a retried read must close it
 * before the next attempt looks the row up.
 */
const menuLabelsOn = (name: string) => {
  const menu = openMenuOn(appRow(name))
  const labels = itemLabels(menu)
  fireEvent.keyDown(menu, { key: 'Escape' })
  return labels
}
/**
 * Opens the named row's menu, waits for the element with `testId` in it, and
 * closes the menu. It waits with the menu open because a `waitFor` check that
 * opens and closes the menu mutates the DOM, each mutation re-runs the check
 * as a microtask, and a check that keeps failing then starves the timeout.
 */
const waitInMenuFor = async (name: string, testId: string) => {
  const menu = openMenuOn(appRow(name))
  await within(menu).findByTestId(testId)
  fireEvent.keyDown(menu, { key: 'Escape' })
}
const locationProbe = () => screen.getByTestId('location-probe')

describe('sidebar Apps rows: right-click menu', () => {
  beforeEach(() => {
    localStorage.clear()
    leaveGuard.allow = true
    setViewport(false)
    vi.mocked(api.notifications).mockResolvedValue({ notifications: [] } as never)
    vi.mocked(api.ackNotification).mockReset().mockResolvedValue({ ok: true })
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('opens the app actions, in menu order, on a right-click of an app row, with focus inside the menu', async () => {
    renderApp()
    await railReady('Path Demo')
    expect(screen.queryByRole('menu')).toBeNull()

    const menu = openMenuOn(appRow('Path Demo'))

    expect(itemLabels(menu)).toEqual(['Details', 'Open in Library', 'Disable', 'Unpin', 'Uninstall…'])
    expect(menu).toContainElement(document.activeElement as HTMLElement)
  })

  it('says under Disable and Unpin what each does to the app, as their accessible descriptions', async () => {
    renderApp()
    await railReady('Path Demo')

    const menu = openMenuOn(appRow('Path Demo'))

    expect(within(menu).getByRole('menuitem', { name: 'Disable' }))
      .toHaveAccessibleDescription('Stops the app. Turn it back on from the Library.')
    expect(within(menu).getByRole('menuitem', { name: 'Unpin' }))
      .toHaveAccessibleDescription('Hides the row only. The app keeps running.')
  })

  it('offers no Uninstall… for a locked app', async () => {
    renderApp({ apps: [mkApp('locked-demo', 'Locked Demo', { lifecycle: 'locked' })] })
    await railReady('Locked Demo')

    expect(menuLabelsOn('Locked Demo')).toEqual(['Details', 'Open in Library', 'Disable', 'Unpin'])
    await waitForMenuFocusRestore()
  })

  it('adds Update and marks the row only where the Library tile offers an update, so never for an app or locked lifecycle', async () => {
    const lockedRegistryApp = mkApp('locked-reg', 'Locked Reg', { origin: 'registry', source: 'registry:official', lifecycle: 'locked' })
    renderApp({
      apps: [registryApp, selfManagedApp, lockedRegistryApp, pathApp],
      registry: [registryUpdate('reg-demo'), registryUpdate('self-demo'), registryUpdate('locked-reg'), registryNoUpdate('path-demo')],
    })
    await railReady('Reg Demo')
    // The marks depend on the registry query, a separate read from the apps
    // query. Wait for one mark. Every row reads that same response.
    const marks = await screen.findAllByRole('status', { name: 'Update available: v9.9.9' })
    expect(marks).toHaveLength(1)
    expect(marks[0]).toHaveAttribute('title', 'Update available: v9.9.9')
    expect(within(appRow('Reg Demo')).getByRole('status', { name: 'Update available: v9.9.9' })).toBe(marks[0])

    expect(menuLabelsOn('Reg Demo')).toEqual(['Update to v9.9.9', 'Details', 'Open in Library', 'Disable', 'Unpin', 'Uninstall…'])
    expect(menuLabelsOn('Self Demo')).toEqual(['Details', 'Open in Library', 'Disable', 'Unpin', 'Uninstall…'])
    expect(menuLabelsOn('Locked Reg')).toEqual(['Details', 'Open in Library', 'Disable', 'Unpin'])
    expect(menuLabelsOn('Path Demo')).toEqual(['Details', 'Open in Library', 'Disable', 'Unpin', 'Uninstall…'])
    await waitForMenuFocusRestore()
  })

  it('Update to a newer version opens the detail page with the update request', async () => {
    renderApp({ apps: [registryApp], registry: [registryUpdate('reg-demo')] })
    await railReady('Reg Demo')
    await waitInMenuFor('Reg Demo', 'app-rail-menu-update')

    openMenuOn(appRow('Reg Demo'))
    fireEvent.click(screen.getByTestId('app-rail-menu-update'))

    await waitFor(() => expect(locationProbe()).toHaveAttribute('data-path', '/apps/detail/reg-demo'))
    expect(locationProbe()).toHaveAttribute('data-auto-action', 'update')
  })

  it.each([
    ['app-rail-menu-library', 'focus'],
    ['app-rail-menu-disable', 'disable'],
    ['app-rail-menu-uninstall', 'uninstall'],
  ])('%s goes to the Library with a %s request for the app', async (testId, action) => {
    renderApp()
    await railReady('Path Demo')

    openMenuOn(appRow('Path Demo'))
    fireEvent.click(screen.getByTestId(testId))

    await waitFor(() => expect(locationProbe()).toHaveAttribute('data-path', '/apps/library'))
    expect(locationProbe()).toHaveAttribute('data-rail-intent', `${action}:path-demo`)
  })

  it('offline, Disable and Uninstall… stay in the menu dimmed, refuse to run, and the menu says why', async () => {
    const { store } = renderApp()
    await railReady('Path Demo')
    act(() => { store.dispatch(sseDisconnected()) })

    const menu = openMenuOn(appRow('Path Demo'))
    expect(within(menu).getByTestId('app-rail-menu-offline-reason')).toBeInTheDocument()
    fireEvent.click(within(menu).getByTestId('app-rail-menu-disable'))

    expect(screen.getByRole('menu')).toBe(menu)
    expect(locationProbe()).toHaveAttribute('data-path', '/chat')
    fireEvent.click(within(menu).getByTestId('app-rail-menu-uninstall'))
    expect(locationProbe()).toHaveAttribute('data-path', '/chat')
  })

  it('Mark notifications as read shows only while the app has unread notes, and acknowledges each one', async () => {
    const { store } = renderApp()
    await railReady('Path Demo')
    act(() => {
      store.dispatch(addNotification({ kind: 'info', title: 'a', body: '', ts: '100', source: 'app:path-demo' } as never))
      store.dispatch(addNotification({ kind: 'info', title: 'b', body: '', ts: '101', source: 'app:path-demo' } as never))
      store.dispatch(addNotification({ kind: 'info', title: 'c', body: '', ts: '102', source: 'app:keeper-demo', acked: true } as never))
    })
    await waitInMenuFor('Path Demo', 'app-rail-menu-mark-read')
    expect(menuLabelsOn('Keeper Demo')).not.toContain('Mark notifications as read')

    openMenuOn(appRow('Path Demo'))
    fireEvent.click(screen.getByTestId('app-rail-menu-mark-read'))

    await waitFor(() => expect(api.ackNotification).toHaveBeenCalledTimes(2))
    expect(vi.mocked(api.ackNotification).mock.calls.map(call => call[0]).sort()).toEqual(['100', '101'])
    expect(menuLabelsOn('Path Demo')).not.toContain('Mark notifications as read')
    await waitForMenuFocusRestore()
  })

  it('keeps the menu open and shows a failed Mark notifications as read, with the item still there to retry', async () => {
    vi.mocked(api.ackNotification).mockRejectedValue(new Error('offline'))
    const { store } = renderApp()
    await railReady('Path Demo')
    act(() => {
      store.dispatch(addNotification({ kind: 'info', title: 'a', body: '', ts: '200', source: 'app:path-demo' } as never))
    })
    await waitInMenuFor('Path Demo', 'app-rail-menu-mark-read')

    const menu = openMenuOn(appRow('Path Demo'))
    fireEvent.click(within(menu).getByTestId('app-rail-menu-mark-read'))

    const notice = await within(menu).findByTestId('app-rail-menu-mark-read-error')
    expect(notice).toHaveTextContent('The notifications could not be marked as read.')
    expect(screen.getByRole('menu')).toBe(menu)
    expect(within(menu).getByRole('menuitem', { name: 'Ask the agent' }))
      .toHaveAccessibleDescription('The notifications could not be marked as read.')
    expect(itemLabels(menu)).toContain('Mark notifications as read')
  })

  it('closes the menu once every acknowledgement lands', async () => {
    const { store } = renderApp()
    await railReady('Path Demo')
    act(() => {
      store.dispatch(addNotification({ kind: 'info', title: 'a', body: '', ts: '300', source: 'app:path-demo' } as never))
    })
    await waitInMenuFor('Path Demo', 'app-rail-menu-mark-read')

    openMenuOn(appRow('Path Demo'))
    fireEvent.click(screen.getByTestId('app-rail-menu-mark-read'))

    await waitFor(() => expect(screen.queryByRole('menu')).toBeNull())
    expect(api.ackNotification).toHaveBeenCalledWith('300')
  })

  it('leaves a reopened menu open when an earlier Mark notifications as read lands', async () => {
    let finish: (value: unknown) => void = () => {}
    vi.mocked(api.ackNotification).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }) as never)
    const { store } = renderApp()
    await railReady('Path Demo')
    act(() => {
      store.dispatch(addNotification({ kind: 'info', title: 'a', body: '', ts: '400', source: 'app:path-demo' } as never))
    })
    await waitInMenuFor('Path Demo', 'app-rail-menu-mark-read')

    fireEvent.click(within(openMenuOn(appRow('Path Demo'))).getByTestId('app-rail-menu-mark-read'))
    await waitFor(() => expect(api.ackNotification).toHaveBeenCalledWith('400'))
    // The person closes the menu while the acknowledgement is in flight, then opens it again.
    fireEvent.keyDown(screen.getByRole('menu'), { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('menu')).toBeNull())
    openMenuOn(appRow('Path Demo'))

    await act(async () => { finish({ ok: true }) })

    expect(screen.getByRole('menu')).toBeInTheDocument()
  })

  it('marks an orphaned app\'s row as needing migration', async () => {
    renderApp({ apps: [mkApp('old-demo', 'Old Demo', { orphaned: true }), pathApp] })
    await railReady('Path Demo')

    const mark = await screen.findByRole('status', { name: 'Needs migration' })
    expect(mark).toHaveAttribute('data-testid', 'app-rail-attention-mark')
    expect(screen.getAllByTestId('app-rail-attention-mark')).toHaveLength(1)
  })

  it('states a backend that keeps failing to start in the open menu, with an Ask the agent item the notice describes', async () => {
    renderApp({ apps: [mkApp('flaky-demo', 'Flaky Demo', { backend_status: { restart_exhausted: { attempts: 5 } } }), pathApp] })
    await railReady('Flaky Demo')

    expect(await screen.findByRole('status', { name: 'Its backend keeps failing to start' }))
      .toHaveAttribute('data-testid', 'app-rail-attention-mark')
    const menu = openMenuOn(appRow('Flaky Demo'))
    // The backend-unavailable banner's copy for the same status (`restartExhaustedNotice`).
    const notice = 'Flaky Demo has failed to restart 5 times in a row and will keep retrying every few minutes. To retry now, disable and re-enable Flaky Demo.'
    expect(within(menu).getByRole('alert')).toHaveTextContent(notice)
    expect(within(menu).getByRole('menuitem', { name: 'Ask the agent' })).toHaveAccessibleDescription(notice)
    expect(itemLabels(menu)).toEqual(['Details', 'Open in Library', 'Disable', 'Unpin', 'Uninstall…', 'Ask the agent'])
    fireEvent.keyDown(menu, { key: 'Escape' })

    // A row whose backend runs has no such notice.
    expect(menuLabelsOn('Path Demo')).toEqual(['Details', 'Open in Library', 'Disable', 'Unpin', 'Uninstall…'])
    await waitForMenuFocusRestore()
  })

  it('marks the "N more" toggle while a hidden row has an update, and not otherwise', async () => {
    const names = ['alpha', 'bravo', 'charlie', 'delta', 'echo', 'foxtrot', 'golf', 'hotel']
    const apps = names.map(n => mkApp(n, n[0].toUpperCase() + n.slice(1)))
    renderApp({ apps, registry: [registryUpdate('golf')] })
    await railReady('Alpha')

    expect(await screen.findByTestId('app-rail-hidden-marks'))
      .toHaveAccessibleName('A hidden app has an update or needs attention')
    expect(screen.queryByTestId('app-rail-update-mark')).toBeNull()

    // The count is not the point here, and core rows in the Apps group, such as
    // Task Runner, change it.
    fireEvent.click(screen.getByRole('button', { name: /^Show \d+ more apps$/ }))
    await screen.findByTestId('app-rail-update-mark')
    expect(screen.queryByTestId('app-rail-hidden-marks')).toBeNull()
  })

  it('shows a failed registry read in the open menu, with an Ask the agent item the notice describes', async () => {
    renderApp({ registryFailure: new Error('registry unavailable') })
    await railReady('Path Demo')
    // The failure comes from the registry query, a separate read from the apps
    // query. Wait for its notice to reach the menu.
    await waitInMenuFor('Path Demo', 'app-rail-menu-registry-error')

    const menu = openMenuOn(appRow('Path Demo'))

    expect(within(menu).getByRole('alert')).toHaveTextContent('Failed to load registry')
    expect(within(menu).getByRole('menuitem', { name: 'Ask the agent' }))
      .toHaveAccessibleDescription('Failed to load registry')
    expect(itemLabels(menu)).toEqual(['Details', 'Open in Library', 'Disable', 'Unpin', 'Uninstall…', 'Ask the agent'])
    expect(within(menu).queryByTestId('app-rail-menu-update')).toBeNull()
    await waitForMenuFocusRestore()
  })

  it('Details opens the detail page without starting an update, and stays put when the page on screen refuses to be left', async () => {
    renderApp({ apps: [registryApp], registry: [registryUpdate('reg-demo')] })
    await railReady('Reg Demo')
    await waitInMenuFor('Reg Demo', 'app-rail-menu-update')

    leaveGuard.allow = false
    openMenuOn(appRow('Reg Demo'))
    fireEvent.click(screen.getByTestId('app-rail-menu-details'))
    await waitFor(() => expect(screen.queryByRole('menu')).toBeNull())
    expect(locationProbe()).toHaveAttribute('data-path', '/chat')

    leaveGuard.allow = true
    openMenuOn(appRow('Reg Demo'))
    fireEvent.click(screen.getByTestId('app-rail-menu-details'))
    await waitFor(() => expect(locationProbe()).toHaveAttribute('data-path', '/apps/detail/reg-demo'))
    // Details carries no router state even while an update is offered, so
    // nothing starts the update until the detail page's Update button is pressed.
    expect(locationProbe()).toHaveAttribute('data-auto-action', '')
  })

  it('Unpin hides the row through the stored hidden set and moves focus to the next app row', async () => {
    renderApp()
    await railReady('Path Demo')
    const row = appRow('Path Demo')
    act(() => { row.focus() })

    openMenuOn(row)
    fireEvent.click(screen.getByTestId('app-rail-menu-unpin'))

    await waitFor(() => expect(screen.queryByRole('button', { name: 'Path Demo' })).toBeNull())
    expect(JSON.parse(localStorage.getItem(APP_NAV_HIDDEN_KEY) || '[]')).toEqual(['app-path-demo'])
    expect(appRow('Keeper Demo')).toBeInTheDocument()
    // Radix would return focus to the row the menu opened on, and that row no
    // longer exists. The next row takes it instead.
    await waitFor(() => expect(document.activeElement).toBe(appRow('Keeper Demo')))
  })

  it('Unpin of the last app row hands focus to the Library row', async () => {
    renderApp({ apps: [pathApp] })
    await railReady('Path Demo')
    const row = appRow('Path Demo')
    act(() => { row.focus() })

    openMenuOn(row)
    fireEvent.click(screen.getByTestId('app-rail-menu-unpin'))

    await waitFor(() => expect(screen.queryByRole('button', { name: 'Path Demo' })).toBeNull())
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('button', { name: /Library/ })))
  })

  it('a left click on an app row still navigates to the app', async () => {
    renderApp()
    await railReady('Path Demo')

    fireEvent.click(appRow('Path Demo'))

    await waitFor(() => expect(locationProbe()).toHaveAttribute('data-path', '/apps/path-demo'))
    expect(screen.queryByRole('menu')).toBeNull()
  })

  it('the active row pulled in from the "N more" overflow has the menu too', async () => {
    const names = ['alpha', 'bravo', 'charlie', 'delta', 'echo', 'foxtrot', 'golf', 'hotel']
    const apps = names.map(n => mkApp(n, n[0].toUpperCase() + n.slice(1)))
    // Seven apps with the route on the seventh. Six fit the limit, and the
    // active seventh is pulled in as a static, non-draggable row, so its
    // wrapper carries the menu trigger but no sortable touch-action.
    renderApp({ route: '/apps/golf', apps })
    await railReady('Golf')
    const wrapper = appRow('Golf').parentElement as HTMLElement
    expect(wrapper).toHaveAttribute('data-app-rail-row')
    expect(wrapper.style.touchAction).toBe('')

    const menu = openMenuOn(appRow('Golf'))

    expect(itemLabels(menu)).toEqual(['Details', 'Open in Library', 'Disable', 'Unpin', 'Uninstall…'])
  })

  it('a touch hold lifts a draggable row, and lifting the finger without moving opens the menu with the order unchanged', async () => {
    renderApp()
    await railReady('Path Demo')
    const row = appRow('Path Demo')
    vi.useFakeTimers()

    // One still finger fires both sequences. Radix arms its 700 ms hold on the
    // pointer events, and dnd-kit arms its 250 ms hold on the touch events.
    fireEvent.pointerDown(row, { pointerType: 'touch', clientX: 10, clientY: 10 })
    fireEvent.touchStart(row, { touches: [{ identifier: 1, clientX: 10, clientY: 10 }] })
    await act(async () => { await vi.advanceTimersByTimeAsync(250) })
    // The drag started. The overlay ghost is a second rendering of the row.
    expect(screen.getAllByRole('button', { name: 'Path Demo' })).toHaveLength(2)

    // While the finger is down the drag owns the hold, so no menu opens.
    await act(async () => { await vi.advanceTimersByTimeAsync(450) })
    expect(screen.queryByRole('menu')).toBeNull()

    fireEvent.touchEnd(row, { touches: [], changedTouches: [{ identifier: 1, clientX: 10, clientY: 10 }] })
    fireEvent.pointerUp(row, { pointerType: 'touch', clientX: 10, clientY: 10 })
    // dnd-kit blocks clicks on the document for 50 ms after a drag ends. The
    // fake clock must pass that span, or the listener outlives this test and
    // swallows the next test's clicks.
    await act(async () => { await vi.advanceTimersByTimeAsync(100) })
    const menu = screen.getByRole('menu')
    // The modal menu hides the rail from the accessibility tree, hence `hidden`.
    expect(screen.getAllByRole('button', { name: 'Path Demo', hidden: true })).toHaveLength(1)
    expect(itemLabels(menu)).toEqual(['Details', 'Open in Library', 'Disable', 'Unpin', 'Uninstall…'])
    expect(localStorage.getItem(APP_NAV_ORDER_KEY)).toBeNull()
  })
})

describe('sidebar Apps rows: right-click menu on a phone', () => {
  beforeEach(() => {
    localStorage.clear()
    localStorage.setItem('mc-onboarded', '1')
    setViewport(true)
    // The desktop block's failed acknowledgement must not reach these tests.
    vi.mocked(api.ackNotification).mockReset().mockResolvedValue({ ok: true })
  })
  afterEach(() => {
    vi.useRealTimers()
    setViewport(false)
  })

  it('Open in Library closes the nav drawer even when the Library is already the page on screen', async () => {
    renderApp({ route: '/apps/library' })
    await screen.findByRole('button', { name: 'Open menu' })
    // Same faked clock as the Escape test below, for the drawer's slide.
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date', 'requestAnimationFrame', 'cancelAnimationFrame', 'performance'] })
    fireEvent.click(screen.getByRole('button', { name: 'Open menu' }))
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    const drawer = () => screen.queryByRole('navigation', { name: 'Main navigation' })
    const row = within(drawer() as HTMLElement).getByRole('button', { name: 'Path Demo' })

    openMenuOn(row)
    fireEvent.click(screen.getByTestId('app-rail-menu-library'))
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })

    // The pathname did not change, so only the menu's own hand-off closes it.
    expect(locationProbe()).toHaveAttribute('data-path', '/apps/library')
    expect(locationProbe()).toHaveAttribute('data-rail-intent', 'focus:path-demo')
    expect(drawer()).toBeNull()
  })

  it('Escape closes the menu and leaves the nav drawer open', async () => {
    renderApp({ route: '/schedule' })
    // The header's Open menu button renders with the shell, not with the
    // lazily loaded page.
    await screen.findByRole('button', { name: 'Open menu' })
    // The drawer's slide and settle run on timers and animation frames. The
    // clock is faked before the drawer opens, so all of them run on it and
    // "still open" is read after the settle and not from a race with it.
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date', 'requestAnimationFrame', 'cancelAnimationFrame', 'performance'] })
    fireEvent.click(screen.getByRole('button', { name: 'Open menu' }))
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    const drawer = () => screen.queryByRole('navigation', { name: 'Main navigation' })
    expect(drawer()).toBeInTheDocument()
    const row = within(drawer() as HTMLElement).getByRole('button', { name: 'Path Demo' })

    const menu = openMenuOn(row)
    fireEvent.keyDown(menu, { key: 'Escape' })
    expect(screen.queryByRole('menu')).toBeNull()
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    expect(drawer()).toBeInTheDocument()

    // Control. The same key with no menu open closes the drawer over the same span.
    fireEvent.keyDown(document.body, { key: 'Escape' })
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    expect(drawer()).toBeNull()
  })

  it('one Escape closes only the nav drawer, and the next reaches the layer under it (#25202)', async () => {
    const below: string[] = []
    // A lower layer on the Escape stack, as the composer registers one for an
    // optimize in flight. It used to take the press ahead of the drawer.
    function Below() {
      useEscapeLayer(true, () => { below.push('composer'); return 'take' }, ESCAPE_PRIORITY.composer)
      return null
    }
    vi.mocked(api.listApps).mockResolvedValue([pathApp, keeperApp])
    renderWithProviders(<NavigationLeaveGuardProvider><Below /><App /></NavigationLeaveGuardProvider>, { route: '/schedule' })
    await screen.findByRole('button', { name: 'Open menu' })
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date', 'requestAnimationFrame', 'cancelAnimationFrame', 'performance'] })
    fireEvent.click(screen.getByRole('button', { name: 'Open menu' }))
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    const drawer = () => screen.queryByRole('navigation', { name: 'Main navigation' })
    expect(drawer()).toBeInTheDocument()

    fireEvent.keyDown(document.body, { key: 'Escape' })
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    expect(drawer()).toBeNull()
    expect(below).toEqual([])

    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(below).toEqual(['composer'])
  })

  it('closes the nav drawer after Ask the agent hands off on /chat, where the path does not change', async () => {
    // The chat route has no shell Open menu button on a phone. The drawer
    // opens through a configured left-sidebar shortcut, as on a narrow desktop window.
    localStorage.setItem('mc-panel-toggle-shortcuts', JSON.stringify({ 'left-sidebar': { key: 's', mod: true, shift: true } }))
    renderApp({ apps: [mkApp('flaky-demo', 'Flaky Demo', { backend_status: { restart_exhausted: { attempts: 5 } } }), pathApp] })
    // A closed drawer renders no rail rows, so wait for the apps fetch instead.
    await waitFor(() => expect(api.listApps).toHaveBeenCalled())
    // Same faked clock as the Escape test above, for the drawer's slide.
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date', 'requestAnimationFrame', 'cancelAnimationFrame', 'performance'] })
    fireEvent.keyDown(document.body, { key: 'S', code: 'KeyS', ctrlKey: true, shiftKey: true })
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    const drawer = () => screen.queryByRole('navigation', { name: 'Main navigation' })
    const row = within(drawer() as HTMLElement).getByRole('button', { name: /^Flaky Demo/ })

    const menu = openMenuOn(row)
    fireEvent.click(within(menu).getByRole('menuitem', { name: 'Ask the agent' }))
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })

    expect(screen.queryByRole('menu')).toBeNull()
    expect(consumeChatHandoff()).toContain('Flaky Demo has failed to restart 5 times in a row')
    expect(locationProbe()).toHaveAttribute('data-path', '/chat')
    // The hand-off stays on the page already on screen, so the shell's
    // pathname-change dismissal never runs. The menu's `onNavigate` closes it.
    expect(drawer()).toBeNull()
  })
})
