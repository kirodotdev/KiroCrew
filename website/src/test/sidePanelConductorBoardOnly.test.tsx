/**
 * A conductor mode chat (a root or one of its workers) shows the Board and no
 * Dashboard tab: no chip, no + menu row, no body, and focus on it falls back to
 * a shown tab. A stored Dashboard tab stays stored and shows again once the chat
 * is no longer in conductor mode. A normal chat, a Bot chat, a session under a
 * Bot and an LTS build keep the Dashboard tab. Rendered through the real SidePanel.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, cleanup, fireEvent, screen, act } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import { turnOffCrewModeAsLts } from './crewModeOff'
import { updateSlot } from '../store/dashboardSlice'

vi.mock('../pages/chat/ActivityViewer', () => ({ default: () => null }))
vi.mock('../components/DiffPanel', () => ({ default: () => null }))
vi.mock('../components/DetailPanel', () => ({ default: () => null }))
vi.mock('../components/MarkdownPanel', () => ({ default: () => null }))
vi.mock('../components/ArtifactPanel', () => ({ default: () => null }))
vi.mock('../pages/chat/FolderPanel', () => ({ default: () => null }))
vi.mock('../components/WebPreviewPanel', () => ({ default: () => null }))
vi.mock('../components/McpAppFrame', () => ({ default: () => null }))
const dashboard = vi.hoisted(() => ({ onDraftStateChange: undefined as ((hasDraft: boolean) => void) | undefined }))
vi.mock('../pages/chat/command-center/CommandCenterPanel', () => ({
  default: ({ onDraftStateChange }: { onDraftStateChange?: (hasDraft: boolean) => void }) => {
    dashboard.onDraftStateChange = onDraftStateChange
    return <div data-testid="dashboard-body" />
  },
}))
vi.mock('../pages/chat/command-center/CrewWorkerList', () => ({ default: () => null, CrewWorkersTab: () => null }))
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

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as never

import SidePanel from '../pages/chat/SidePanel'
import { usePanelTabs, openPanelView, panelStripOf, __resetPanelTabs } from '../hooks/usePanelTabs'
import type { RootState } from '../store'

type Row = Record<string, unknown> & { key: string }
const SLOTS: Row[] = [
  { key: 'crew-root', crew_mode_root: true, messages: 2 },
  { key: 'crew-worker', crew_root: 'crew-root', messages: 1 },
  { key: 'plain', crew_mode_root: false, messages: 2 },
  { key: 'bot', mode: 'member', agent_kind: 'member', agent: 'kirocrew-conductor', crew_mode_root: false, messages: 2 },
  { key: 'bot-session', mate_root: 'bot', messages: 1 },
]

function Harness({ slot }: { slot: string }) {
  const tabsCtl = usePanelTabs(slot)
  return <SidePanel tabsCtl={tabsCtl} slot={slot} onFileSave={async () => {}} onClose={() => {}} />
}

const storeOf = (slots: Row[]) => {
  const s = createTestStore()
  return createTestStore({ dashboard: { ...s.getState().dashboard, slots } } as unknown as Partial<RootState>)
}

/** Render `slot`'s panel. The strip is read from storage, as a reload reads it. */
function show(slot: string, slots: Row[] = SLOTS) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={queryClient}>
      <Provider store={storeOf(slots)}><Harness slot={slot} /></Provider>
    </QueryClientProvider>,
  )
}

const chip = (name: string) => screen.queryAllByRole('tab').find(t => t.textContent?.includes(name) || t.getAttribute('aria-label') === name)
const selected = () => screen.getAllByRole('tab').find(t => t.getAttribute('aria-selected') === 'true')
// The Dashboard body is a lazy chunk: its first load can outlast the default wait.
const LAZY_BODY = { timeout: 5000 }
const openMenu = () => act(() => {
  fireEvent.pointerDown(screen.getByRole('button', { name: 'Open side panel tab' }), { button: 0, ctrlKey: false, pointerType: 'mouse' })
})

describe('a conductor mode chat shows the Board and no Dashboard tab', () => {
  beforeEach(() => { cleanup(); localStorage.clear(); __resetPanelTabs(); dashboard.onDraftStateChange = undefined })

  it('a root with a stored Dashboard tab in front shows the Board, no Dashboard chip and no Dashboard body', async () => {
    // The Dashboard body is a lazy chunk. A normal chat loads it first, so "no
    // body" below is a body the panel did not mount, not a chunk still on its way.
    openPanelView('plain', 'command-center')
    const plain = show('plain')
    await screen.findByTestId('dashboard-body', {}, LAZY_BODY)
    plain.unmount()
    openPanelView('crew-root', 'command-center')
    show('crew-root')
    expect(chip('Board')).toBeTruthy()
    expect(chip('Dashboard')).toBeUndefined()
    expect(screen.queryByTestId('dashboard-body')).toBeNull()
    // Focus was stored on the withheld tab: a shown tab is in front, and the
    // stored tab and focus are left as they were.
    expect(selected()).toBeTruthy()
    expect(panelStripOf('crew-root')).toMatchObject({ activeId: 'command-center' })
    expect(panelStripOf('crew-root').ids).toContain('command-center')
  })

  it('a root keeps its Dashboard chip and body while an unsent answer survives turning conductor mode on', async () => {
    const store = storeOf(SLOTS.map(r => r.key === 'crew-root' ? { ...r, crew_mode_root: false } : r))
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    openPanelView('crew-root', 'command-center')
    render(
      <QueryClientProvider client={queryClient}>
        <Provider store={store}><Harness slot="crew-root" /></Provider>
      </QueryClientProvider>,
    )
    const body = await screen.findByTestId('dashboard-body', {}, LAZY_BODY)
    expect(dashboard.onDraftStateChange).toBeTypeOf('function')
    act(() => { dashboard.onDraftStateChange!(true) })
    act(() => { store.dispatch(updateSlot({ key: 'crew-root', crew_mode_root: true })) })
    expect(chip('Dashboard')).toBeTruthy()
    expect(screen.getByTestId('dashboard-body')).toBe(body)
    act(() => { dashboard.onDraftStateChange!(false) })
    expect(chip('Dashboard')).toBeUndefined()
    expect(screen.queryByTestId('dashboard-body')).toBeNull()
  })

  it("a worker's chat shows no Dashboard chip either", () => {
    openPanelView('crew-worker', 'command-center')
    show('crew-worker')
    expect(chip('Board')).toBeTruthy()
    expect(chip('Dashboard')).toBeUndefined()
  })

  it('offers no Dashboard in the + menu', () => {
    show('crew-root')
    openMenu()
    expect(screen.queryByRole('menuitem', { name: 'Dashboard' })).toBeNull()
    expect(screen.getByRole('menuitem', { name: 'Logs' })).toBeTruthy()
  })

  it('a Dashboard opened by any other caller while the chat conducts is stored, not shown', () => {
    show('crew-root')
    act(() => { openPanelView('crew-root', 'command-center') })
    expect(chip('Dashboard')).toBeUndefined()
    expect(selected()).toBeTruthy()
    expect(panelStripOf('crew-root').ids).toContain('command-center')
  })

  it('a Dashboard tab stored before conductor mode shows again once the chat leaves it', async () => {
    openPanelView('crew-root', 'command-center')
    const on = show('crew-root')
    expect(chip('Dashboard')).toBeUndefined()
    on.unmount()
    show('crew-root', SLOTS.map(r => (r.key === 'crew-root' ? { ...r, crew_mode_root: false } : r)))
    expect(chip('Dashboard')?.getAttribute('aria-selected')).toBe('true')
    expect(await screen.findByTestId('dashboard-body', {}, LAZY_BODY)).toBeTruthy()
  })

  it('a normal chat keeps its Dashboard chip, body and + menu row', async () => {
    show('plain')
    openMenu()
    act(() => { fireEvent.click(screen.getByRole('menuitem', { name: 'Dashboard' })) })
    expect(chip('Dashboard')?.getAttribute('aria-selected')).toBe('true')
    expect(await screen.findByTestId('dashboard-body', {}, LAZY_BODY)).toBeTruthy()
  })

  it.each(['bot', 'bot-session'])('%s keeps its Dashboard chip, body and + menu row', async slot => {
    show(slot)
    openMenu()
    act(() => { fireEvent.click(screen.getByRole('menuitem', { name: 'Dashboard' })) })
    expect(chip('Dashboard')?.getAttribute('aria-selected')).toBe('true')
    expect(await screen.findByTestId('dashboard-body', {}, LAZY_BODY)).toBeTruthy()
    expect(chip('Board')).toBeUndefined()
  })

  it('an LTS build (conductor mode off) keeps the Dashboard chip, body and + menu row on a stamped root', async () => {
    turnOffCrewModeAsLts()
    openPanelView('crew-root', 'command-center')
    show('crew-root')
    expect(chip('Dashboard')?.getAttribute('aria-selected')).toBe('true')
    expect(await screen.findByTestId('dashboard-body', {}, LAZY_BODY)).toBeTruthy()
    openMenu()
    expect(screen.getByRole('menuitem', { name: 'Dashboard' })).toBeTruthy()
  })
})
