/**
 * An edition side-panel tab (`registerPanelTabs`): a tab a downstream edition
 * adds with its own React component, no installed app behind it.
 *
 * The seam has two halves a resolver test alone cannot reach: the body host has
 * to render the component although no app record exists (an app tab with no
 * record renders nothing), and a pinned tab has to be in a fresh chat's strip
 * with no step from the person, after the core's pinned block and without a
 * close control.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, renderHook, screen, fireEvent, act, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'

vi.mock('../pages/chat/ActivityViewer', () => ({ default: () => <div data-testid="activity-viewer" /> }))
vi.mock('../components/AppHost', () => ({ default: () => <div data-testid="app-host" /> }))
vi.mock('../components/DiffPanel', () => ({ default: () => null }))
vi.mock('../components/DetailPanel', () => ({ default: () => null }))
vi.mock('../components/MarkdownPanel', () => ({ default: () => null }))
vi.mock('../components/ArtifactPanel', () => ({ default: () => null }))
vi.mock('../pages/chat/FolderPanel', () => ({ default: () => null }))
vi.mock('../components/WebPreviewPanel', () => ({ default: () => null }))
vi.mock('../components/McpAppFrame', () => ({ default: () => null }))
vi.mock('../components/LazyCliPanel', () => ({ default: () => null }))
vi.mock('../components/terminalSessions', () => ({
  disposeTerminalSession: vi.fn(),
  useDeleteTerminalSession: () => ({ mutate: vi.fn() }),
}))
vi.mock('../utils/terminalRegistry', () => ({
  useTerminalEnabled: () => false,
  useTerminalTitle: () => 'Terminal',
}))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => false }))
const prefetch = vi.hoisted(() => vi.fn())
vi.mock('../components/appRegistryPrefetch', () => ({
  appRegistryPrefetchHandlers: { onPointerEnter: prefetch, onFocus: prefetch, onPointerDown: prefetch },
}))
// No installed app at all: an edition tab must not need one.
vi.mock('../api/client', async (orig) => {
  const actual = await orig<typeof import('../api/client')>()
  return { ...actual, api: { ...actual.api, listApps: vi.fn(async () => []) } }
})

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as never

import SidePanel from '../pages/chat/SidePanel'
import { PINNED_VIEWS, usePanelTabs, useAllAppTabs, useAnyLiveAppTab, __resetPanelTabs } from '../hooks/usePanelTabs'
import {
  EDITION_TAB_APP,
  editionPanelTabDescriptors,
  isEditionPanelTabKind,
  isPanelTabKind,
  registerPanelTabs,
  usePanelTabDescriptors,
  type EditionPanelTabProps,
} from '../hooks/panelTabRegistry'
import { api } from '../api/client'

function Probe({ active, slot }: EditionPanelTabProps) {
  return <div data-testid="edition-body" data-active={String(active)} data-slot={slot} />
}

const PINNED = { id: 'notes', title: () => 'Notes', menuLabel: () => 'Notes', icon: 'Cloud', component: Probe, pinned: true }
const PLAIN = { id: 'extra', title: () => 'Extra', menuLabel: () => 'Open Extra', icon: 'Cloud', component: Probe }

function Harness({ withDescriptors = false }: { withDescriptors?: boolean }) {
  // `withDescriptors` passes the resolved list as the chat page does, so the
  // strip's prune runs against it.
  const descriptors = usePanelTabDescriptors()
  const tabsCtl = usePanelTabs('slot-a', withDescriptors ? descriptors : undefined)
  return <SidePanel tabsCtl={tabsCtl} slot="slot-a" pins={[]} onFileSave={async () => {}} onClose={() => {}} />
}

function renderPanel(opts: { withDescriptors?: boolean } = {}) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(
    <QueryClientProvider client={queryClient}>
      <Provider store={createTestStore()}>
        <Harness withDescriptors={opts.withDescriptors} />
      </Provider>
    </QueryClientProvider>,
  )
}

// A test that makes the app list fail sets a one-shot answer; reset it so no
// answer reaches the next test.
beforeEach(() => {
  vi.mocked(api.listApps).mockReset()
  vi.mocked(api.listApps).mockImplementation(async () => [])
})

const chips = () => screen.getAllByRole('tab')
const nameOf = (el: HTMLElement) => el.getAttribute('aria-label') ?? el.textContent

describe('registerPanelTabs', () => {
  it('records a tab under the reserved app name, with its component', () => {
    registerPanelTabs([PLAIN])
    const [d] = editionPanelTabDescriptors()
    expect(d.kind).toBe(`app:${EDITION_TAB_APP}:extra`)
    expect(isPanelTabKind(d.kind)).toBe(true)
    expect(isEditionPanelTabKind(d.kind)).toBe(true)
    expect(isEditionPanelTabKind('app:pippin:browser')).toBe(false)
    expect(d).toMatchObject({ appName: EDITION_TAB_APP, tabId: 'extra', title: 'Extra', component: Probe, pinned: false })
  })

  it('reads its labels when asked, so they follow a later language switch', () => {
    let label = 'Notes'
    registerPanelTabs([{ ...PLAIN, title: () => label, menuLabel: () => `Open ${label}` }])
    label = 'Notizen'
    const [d] = editionPanelTabDescriptors()
    expect(d.title).toBe('Notizen')
    expect(d.menuLabel).toBe('Open Notizen')
  })

  it('treats a duplicate or empty id as a seam collision', () => {
    registerPanelTabs([PLAIN])
    expect(() => registerPanelTabs([PLAIN])).toThrow(/extra/)
    expect(() => registerPanelTabs([{ ...PLAIN, id: '' }])).toThrow(/no id/)
    expect(editionPanelTabDescriptors()).toHaveLength(1)
  })
})

describe('a pinned edition tab in the side panel', () => {
  beforeEach(() => { localStorage.clear(); __resetPanelTabs(); registerPanelTabs([PINNED]) })

  it('is in a fresh chat after the core block, with no close control', () => {
    renderPanel()
    const rendered = chips()
    expect(rendered).toHaveLength(PINNED_VIEWS.length + 1)
    expect(nameOf(rendered[PINNED_VIEWS.length])).toMatch(/Notes/)
    expect(rendered[PINNED_VIEWS.length].querySelectorAll('button')).toHaveLength(0)
  })

  it('renders its component with the owning slot when selected, never AppHost', async () => {
    renderPanel()
    act(() => { fireEvent.click(chips()[PINNED_VIEWS.length]) })
    const body = await screen.findByTestId('edition-body')
    expect(body.getAttribute('data-slot')).toBe('slot-a')
    expect(body.getAttribute('data-active')).toBe('true')
    expect(screen.queryByTestId('app-host')).toBeNull()
  })

  it('mounts its body only while it is the shown tab', async () => {
    renderPanel()
    act(() => { fireEvent.click(chips()[PINNED_VIEWS.length]) })
    expect(await screen.findAllByTestId('edition-body')).toHaveLength(1)
    act(() => { fireEvent.click(chips()[0]) })
    expect(screen.queryByTestId('edition-body')).toBeNull()
  })

  it('stays in the strip when the app list fails to load', async () => {
    vi.mocked(api.listApps).mockRejectedValueOnce(new Error('down'))
    renderPanel({ withDescriptors: true })
    await waitFor(() => expect(vi.mocked(api.listApps)).toHaveBeenCalled())
    expect(chips().map(nameOf).some(n => /Notes/.test(n ?? ''))).toBe(true)
  })

  it('is not hosted across chats and is not a live app tab', () => {
    const { result } = renderHook(() => usePanelTabs('slot-b'))
    act(() => { result.current.syncPinned(PINNED_VIEWS) })
    expect(result.current.tabs.some(t => t.kind === `app:${EDITION_TAB_APP}:notes`)).toBe(true)
    expect(renderHook(() => useAllAppTabs()).result.current).toEqual([])
    expect(renderHook(() => useAnyLiveAppTab()).result.current).toBe(false)
  })

  it('does not prefetch the app registry on hover or focus', () => {
    prefetch.mockClear()
    renderPanel()
    const chip = chips()[PINNED_VIEWS.length]
    fireEvent.pointerEnter(chip)
    fireEvent.focus(chip)
    expect(prefetch).not.toHaveBeenCalled()
  })

  it('is not offered in the + menu', () => {
    renderPanel()
    act(() => {
      fireEvent.pointerDown(
        screen.getByRole('button', { name: 'Open side panel tab' }),
        { button: 0, ctrlKey: false, pointerType: 'mouse' },
      )
    })
    expect(screen.queryByRole('menuitem', { name: 'Notes' })).toBeNull()
  })
})

describe('an unpinned edition tab', () => {
  beforeEach(() => { localStorage.clear(); __resetPanelTabs(); registerPanelTabs([PLAIN]) })

  it('opens from the + menu with no installed app and renders its component', async () => {
    renderPanel()
    expect(screen.queryByTestId('edition-body')).toBeNull()
    act(() => {
      fireEvent.pointerDown(
        screen.getByRole('button', { name: 'Open side panel tab' }),
        { button: 0, ctrlKey: false, pointerType: 'mouse' },
      )
    })
    act(() => { fireEvent.click(screen.getByRole('menuitem', { name: 'Open Extra' })) })
    expect((await screen.findByTestId('edition-body')).getAttribute('data-slot')).toBe('slot-a')
  })
})
