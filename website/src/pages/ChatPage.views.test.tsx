/**
 * The page's view components (pages/chat/page/*.tsx), rendered directly. Each
 * is a pure function of the props ChatPage hands it, so the branches the page
 * suites rarely reach (a crew window over an embedded pane, the recents flyout,
 * the header's reveal and rename actions, a popped-out or split-anchored
 * session, the pinned prompt) are driven here with the children stubbed and
 * their props captured.
 */
import { describe, it, expect, vi, beforeEach, onTestFinished } from 'vitest'
import { render, screen, act, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { forwardRef, type ReactNode } from 'react'

const seen = vi.hoisted(() => ({
  crewWindow: null as null | { onClose?: () => void; target: unknown },
  crewGuard: null as null | { onClose?: () => void },
  flyout: null as null | { onExpand: () => void; onDismiss: () => void; slots: { key: string }[] },
  headerMenu: null as null | { activeSlot?: string | null; onReveal?: () => void; onRename?: () => void },
  pinnedPrompt: null as null | { onToggleExpanded: () => void; onJump: () => void },
  toolGroups: [] as Array<{ onApprove: (a: string) => Promise<void>; pendingPermCount: number; count: number }>,
  welcome: null as null | { agentWelcome?: string; onSend?: (text: string) => unknown; moreOpenIn?: readonly string[]; setMoreOpenIn?: (next: () => readonly string[]) => void },
  thinkingTurnId: undefined as string | null | undefined,
  thinkingOnChange: null as null | ((next: unknown) => void),
  footerThinkingRow: undefined as undefined | null | ((statusRow: ReactNode) => ReactNode),
}))

vi.mock('../components/lazyRetry', async importOriginal => {
  const real = await importOriginal<typeof import('../components/lazyRetry')>()
  const lazyRetry = ((loader: never, options?: { scope?: string }) => {
    if (options?.scope === 'thinking-tip-controller') {
      return (p: { turnId: string | null; onChange: (next: unknown) => void }) => {
        seen.thinkingTurnId = p.turnId
        seen.thinkingOnChange = p.onChange
        return null
      }
    }
    return real.lazyRetry(loader, options)
  }) as typeof real.lazyRetry
  return { ...real, lazyRetry }
})

vi.mock('./chat/crew-window/CrewChatWindow', () => ({
  default: (p: { onClose?: () => void; target: unknown }) => { seen.crewWindow = p; return <div data-testid="crew-window" /> },
}))
vi.mock('./chat/crew-window/CrewWindowGuard', () => ({ default: (p: { onClose?: () => void }) => { seen.crewGuard = p; return null } }))
vi.mock('../components/SnipOverlay', () => ({ default: () => null }))
vi.mock('./chat/page/ChatPaneNotices', () => ({ default: () => null }))
vi.mock('../components/SessionTabStrip', () => ({ default: () => null }))
vi.mock('./chat/SessionFlyout', () => ({
  default: forwardRef((p: { onExpand: () => void; onDismiss: () => void; slots: { key: string }[] }, _ref) => { seen.flyout = p; return <div data-testid="flyout" /> }),
  TOGGLE_RECT: { x: 8, y: 9, size: 28 },
}))
vi.mock('./ChatSidebar', () => ({ default: () => null }))
vi.mock('../components/OverlayDrawer', () => ({ default: () => null }))
vi.mock('../components/SlotTagPopover', () => ({ default: () => null }))
vi.mock('./chat/page/MobileTopBar', () => ({ default: () => null }))
vi.mock('../guide/GuideRevealScope', () => ({ GuideRevealScope: ({ children }: { children: ReactNode }) => <>{children}</> }))
vi.mock('./chat/ChatHeaderMenu', () => ({
  ChatHeaderMenu: (p: { activeSlot?: string | null; onReveal?: () => void; onRename?: () => void }) => { seen.headerMenu = p; return null },
}))
vi.mock('./chat/SessionTitleControl', () => ({ default: () => null }))
vi.mock('../components/InboundLinkChip', () => ({ default: () => null }))
vi.mock('../components/ChatHeaderChips', () => ({ default: () => null }))
vi.mock('../components/crew/CrewWorkerBreadcrumb', () => ({ CrewWorkerBreadcrumb: ({ menu }: { menu?: ReactNode }) => <>{menu}</> }))
vi.mock('./chat', async (orig) => ({
  ...(await orig<typeof import('./chat')>()),
  PinnedPrompt: (p: { onToggleExpanded: () => void; onJump: () => void }) => { seen.pinnedPrompt = p; return null },
  ChatFooter: (p: { thinkingTipRow?: null | ((statusRow: ReactNode) => ReactNode) }) => {
    seen.footerThinkingRow = p.thinkingTipRow
    return <>{p.thinkingTipRow?.(<span data-testid="mock-thinking-status">Thinking…</span>)}</>
  },
}))
vi.mock('./chat/TranscriptScrollShell', () => ({ default: ({ children, belowRows, headerSpacer }: { children: ReactNode; belowRows?: ReactNode; headerSpacer?: boolean }) => <div data-testid="shell" data-header-spacer={String(headerSpacer)}>{children}{belowRows}</div> }))
vi.mock('./chat/CollapsibleToolGroup', () => ({
  default: (p: { onApprove: (a: string) => Promise<void>; pendingPermCount: number; count: number; children: ReactNode }) => {
    seen.toolGroups.push(p); return <div data-testid="tool-group">{p.children}</div>
  },
}))
vi.mock('./chat/TurnBlock', () => ({ default: () => null }))
vi.mock('./chat/TurnNavigationMinimap', () => ({ default: () => null }))
vi.mock('./chat/EarlierMessagesBar', () => ({ default: () => null }))
vi.mock('../components/WelcomeView', () => ({ default: (p: { agentWelcome?: string; onSend?: (text: string) => unknown }) => { seen.welcome = p; return null } }))
vi.mock('../components/SessionPulseSurveyCard', () => ({ default: () => null }))
// The row reads the chat's rows from the store, which this file renders no
// Provider for. The stand-in shows the props the view hands it.
vi.mock('./chat/WhereYouLeftOffRow', () => ({
  default: (p: { slot: string; busy: boolean }) => <div data-testid="where-you-left-off-host" data-slot={p.slot} data-busy={String(p.busy)} />,
}))
vi.mock('../components/ChatTranscriptSkeleton', () => ({ ChatTranscriptSkeleton: () => null }))
vi.mock('../hooks/virtualizer/MeasureFarm', () => ({ MeasureFarm: () => null }))
vi.mock('../api/client', () => ({ api: {} }))

import ChatPaneChrome from './chat/page/ChatPaneChrome'
import SessionsSidebarChrome from './chat/page/SessionsSidebarChrome'
import ChatTitleOverlay from './chat/page/ChatTitleOverlay'
import { registeredCopies } from '../uiLocations/targetRegistry'
import ChatTranscriptView from './chat/page/ChatTranscriptView'
import { cardMaySend } from './chat/page/composerSend'
import { requestSlotReveal } from '../store/chatSlice'
import { transcriptShownFor } from '../hooks/useAckCronNotesInView'
import { createTestStore, renderWithProviders } from '../test/helpers'

// Placeholder Slack thread timestamps (the link builder needs ``\d{10}.\d{6}``);
// expected permalinks are built from them, never written out.
const TS1 = '1700000000.000001'
const threadUrl = (channel: string, ts: string) =>
  `https://slack.com/archives/${channel}/p${ts.replace('.', '')}`

/** A view's props: the fields a case sets, the rest left undefined (each view reads only what its branch needs). */
const props = <T,>(over: Partial<T>) => over as T
/** How long a test waits for ChatPaneChrome's lazy CrewChatWindow chunk to resolve and render. */
const CREW_WINDOW_CHUNK_TIMEOUT_MS = 5000
// ChatTranscriptView -> PreparingReplyBubble -> React.lazy(PreparingReplyBubbleView):
// the first wait on the bubble includes that chunk's import.
const LAZY_BUBBLE_TIMEOUT_MS = 5000
type PaneProps = Parameters<typeof ChatPaneChrome>[0]
type SidebarProps = Parameters<typeof SessionsSidebarChrome>[0]
type TitleProps = Parameters<typeof ChatTitleOverlay>[0]
type TranscriptProps = Parameters<typeof ChatTranscriptView>[0]

beforeEach(() => {
  seen.crewWindow = null
  seen.crewGuard = null
  seen.flyout = null
  seen.headerMenu = null
  seen.pinnedPrompt = null
  seen.toolGroups = []
  seen.welcome = null
  seen.thinkingTurnId = undefined
  seen.thinkingOnChange = null
  seen.footerThinkingRow = undefined
})

describe('ChatPaneChrome', () => {
  const base = (over: Partial<PaneProps>): PaneProps => props<PaneProps>({
    messages: [], sessionTabs: { tabs: [], cue: null } as never, isMobile: false, ...over,
  })

  it('covers the pane with the crew window, closing back to the sessions list when embedded', async () => {
    // A fresh module, so its lazy CrewChatWindow chunk starts unloaded whichever test ran first, and
    // the Suspense fallback (the guard) is what renders before the chunk resolves.
    vi.resetModules()
    const { default: FreshPaneChrome } = await import('./chat/page/ChatPaneChrome')
    const navigate = vi.fn()
    render(<FreshPaneChrome {...base({ crewWindow: { instanceId: 'i1', key: 'k1' }, embedded: true, navigate })} />)
    // While the window's chunk loads, its guard already offers the same way out.
    seen.crewGuard!.onClose!()
    expect(navigate).toHaveBeenCalledWith('/embed/sessions')
    navigate.mockClear()
    expect(await screen.findByTestId('crew-window', {}, { timeout: CREW_WINDOW_CHUNK_TIMEOUT_MS })).toBeInTheDocument()
    expect(seen.crewWindow!.target).toEqual({ instanceId: 'i1', key: 'k1' })
    seen.crewWindow!.onClose!()
    expect(navigate).toHaveBeenCalledWith('/embed/sessions')
  })

  it('gives the crew window no close action on the full page', async () => {
    render(<ChatPaneChrome {...base({ crewWindow: { instanceId: 'i1', key: 'k1' }, embedded: false, navigate: vi.fn() })} />)
    await screen.findByTestId('crew-window', {}, { timeout: CREW_WINDOW_CHUNK_TIMEOUT_MS })
    expect(seen.crewWindow!.onClose).toBeUndefined()
  })
})

describe('SessionsSidebarChrome', () => {
  it('expands the sidebar from the recents flyout, and returns focus to the toggle when it is dismissed', () => {
    const expandSidebar = vi.fn()
    const close = vi.fn()
    const focus = vi.fn()
    renderWithProviders(<SessionsSidebarChrome {...props<SidebarProps>({
      embedMode: 'chat', isMobile: false, filteredSlots: [], effectiveSidebarWidth: 280, containerH: 600,
      flyoutEligible: true, expandSidebar, flyoutTriggerRef: { current: { focus } as unknown as HTMLButtonElement },
      flyoutSurfaceRef: { current: null },
      flyout: { open: true, openedBy: 'pointer', close, surfaceProps: {} } as never,
    })} />)
    expect(screen.getByTestId('flyout')).toBeInTheDocument()
    act(() => { seen.flyout!.onExpand() })
    expect(expandSidebar).toHaveBeenCalledWith(true)
    act(() => { seen.flyout!.onDismiss() })
    expect(close).toHaveBeenCalled()
    expect(focus).toHaveBeenCalled()
  })

  it('hands the flyout the person\'s rows, not the page\'s list that keeps a crew member', () => {
    const root = { key: 'root', title: 'Crew chat', messages: 1, running: false, crew_mode_root: true }
    const member = { key: 'member', title: 'A crew member', messages: 1, running: false, crew_root: 'root' }
    // The flyout reads the store's rows and leaves the crew member out, which the page's own list keeps.
    const store = createTestStore({ dashboard: { ...createTestStore().getState().dashboard, slots: [root, member] as never } })
    renderWithProviders(<SessionsSidebarChrome {...props<SidebarProps>({
      embedMode: 'chat', isMobile: false, filteredSlots: [root, member] as never, effectiveSidebarWidth: 280, containerH: 600,
      flyoutEligible: true, expandSidebar: vi.fn(), flyoutTriggerRef: { current: null },
      flyoutSurfaceRef: { current: null },
      flyout: { open: true, openedBy: 'pointer', close: vi.fn(), surfaceProps: {} } as never,
    })} />, { store })
    expect(seen.flyout!.slots.map(s => s.key)).toEqual(['root'])
  })
})

describe('ChatTitleOverlay', () => {
  const base = (over: Partial<TitleProps>): TitleProps => props<TitleProps>({
    isMobile: false, titleInTopbar: false, filteredSlots: [], activeSlot: 'slot-a', pinned: null,
    sidebarAutoHidden: { current: 'focus' as never }, dispatch: vi.fn() as never,
    ...over,
  })

  it('reveals the session in the sidebar: pins the desktop sidebar, or opens the phone drawer', () => {
    const setSidebarPinned = vi.fn()
    const desktop = base({ sidebarPinned: false, setSidebarPinned, openSidebar: vi.fn() })
    render(<ChatTitleOverlay {...desktop} />)
    act(() => { seen.headerMenu!.onReveal!() })
    expect(desktop.sidebarAutoHidden.current).toBeNull()
    expect(setSidebarPinned).toHaveBeenCalledWith(true)
    expect(desktop.dispatch).toHaveBeenCalledWith(requestSlotReveal('slot-a'))

    const openSidebar = vi.fn()
    const phone = base({ isMobile: true, openSidebar, setSidebarPinned: vi.fn() })
    render(<ChatTitleOverlay {...phone} />)
    act(() => { seen.headerMenu!.onReveal!() })
    expect(openSidebar).toHaveBeenCalled()
    expect(phone.setSidebarPinned).not.toHaveBeenCalled()
  })

  it('puts a waiting jump\'s spinner in its own spot after the title, apart from the trailing controls, and nothing when none is handed in', () => {
    const { unmount } = render(<ChatTitleOverlay {...base({})} />)
    expect(screen.queryByTestId('header-jump-spinner')).toBeNull()
    unmount()
    render(<ChatTitleOverlay {...base({ headerSpinner: <span data-testid="the-spinner" /> })} />)
    const slot = screen.getByTestId('header-jump-spinner')
    expect(slot.contains(screen.getByTestId('the-spinner'))).toBe(true)
    // Set apart from the trailing group by the row's free space (the grow
    // area pushes it left with mr-auto), so the row's action groups stay two wide.
    expect(slot.className).toContain('mr-auto')
    expect(slot.parentElement!.className).toContain('grow')
    expect(slot.closest('.ml-auto')).toBeNull()
  })

  it("offers no pop out in an app's desktop window", () => {
    const POP_OUT = 'Pop out session to its own window'
    const main = render(<ChatTitleOverlay {...base({})} />)
    expect(screen.getByRole('button', { name: POP_OUT })).toBeInTheDocument()
    main.unmount()
    onTestFinished(() => window.history.replaceState(null, '', '/'))
    window.history.replaceState(null, '', '/popout/desktop/pets/panel')
    render(<ChatTitleOverlay {...base({})} />)
    expect(screen.queryByRole('button', { name: POP_OUT })).toBeNull()
  })

  it('names the split chord the keyboard has in the enter-split hover text', () => {
    render(<ChatTitleOverlay {...base({ splitFeatureEnabled: true, enterSplit: vi.fn() })} />)
    expect(screen.getByRole('button', { name: 'Enter split view' }).getAttribute('title')).toBe('Split view (Ctrl+D)')
  })

  it('names ⌘D in the enter-split hover text on a Mac', async () => {
    const prev = navigator.platform
    onTestFinished(() => Object.defineProperty(navigator, 'platform', { value: prev, configurable: true }))
    Object.defineProperty(navigator, 'platform', { value: 'MacIntel', configurable: true })
    // A fresh module graph, so utils/platform reads the Mac platform at import.
    vi.resetModules()
    const { default: MacTitleOverlay } = await import('./chat/page/ChatTitleOverlay')
    render(<MacTitleOverlay {...base({ splitFeatureEnabled: true, enterSplit: vi.fn() })} />)
    expect(screen.getByRole('button', { name: 'Enter split view' }).getAttribute('title')).toBe('Split view (⌘D)')
  })

  it('marks a Slack code channel session in the header, and nothing else', () => {
    const codeChannel = {
      channel_name: 'fix-login', status: 'active' as const,
      web_url: 'https://slack.com/app_redirect?channel=C0CODE1&team=T0TEAM1',
    }
    const { unmount } = render(<ChatTitleOverlay {...base({ currentSlot: { key: 'slot-a', messages: 0, running: false } as never })} />)
    expect(screen.queryByTestId('code-channel-badge-header')).toBeNull()
    unmount()
    render(<ChatTitleOverlay {...base({ currentSlot: {
      key: 'slot-a', messages: 0, running: false, code_channel: codeChannel,
      // A bound session is also Slack-linked (its anchor thread): the code
      // channel's own link must win over the thread link.
      slack_linked: true, slack_channel: 'C0CODE1', slack_thread_ts: '1700000000.000001',
    } as never })} />)
    expect(screen.getByTestId('code-channel-badge-header')).toHaveAttribute('href', codeChannel.web_url)
    expect(screen.queryByTestId('slack-thread-link-header')).toBeNull()
  })

  it('tints the title row for a coloured session unless the header band is off, and keeps the dot either way', () => {
    const colored = { '--session-color': '#e11d48' }
    const { container, unmount } = render(<ChatTitleOverlay {...base({ headerColorStyle: colored })} />)
    expect(container.querySelector('.chat-header-colored')).not.toBeNull()
    expect(container.querySelector('.chat-header-dot')).not.toBeNull()
    unmount()
    const off = render(<ChatTitleOverlay {...base({ headerColorStyle: colored, headerBand: false })} />)
    expect(off.container.querySelector('.chat-header-colored')).toBeNull()
    expect(off.container.querySelector('.chat-header-dot')).not.toBeNull()
  })

  it('links a session mirrored to a Slack thread to that thread in the header', () => {
    const { unmount } = render(<ChatTitleOverlay {...base({ currentSlot: { key: 'slot-a', messages: 0, running: false, slack_linked: false } as never })} />)
    expect(screen.queryByTestId('slack-thread-link-header')).toBeNull()
    unmount()
    render(<ChatTitleOverlay {...base({ currentSlot: {
      key: 'slot-a', messages: 0, running: false, slack_linked: true, slack_channel: 'C0THREAD1', slack_thread_ts: '1700000000.000001',
    } as never })} />)
    expect(screen.getByTestId('slack-thread-link-header')).toHaveAttribute('href', threadUrl('C0THREAD1', TS1))
    expect(screen.queryByTestId('code-channel-badge-header')).toBeNull()
  })

  it('puts the session\'s Slack link at the trailing edge, right before Pop out or, in a pop-out window, Return', () => {
    // The box that grows into the row's free space holds the link, and the
    // controls' group follows it directly, led by Pop out / Return.
    const leadsControls = (chip: HTMLElement, control: HTMLElement) => {
      expect(chip.parentElement).toHaveClass('grow', 'justify-end')
      expect(chip.parentElement!.nextElementSibling).toBe(control.parentElement)
      expect(control.parentElement!.firstElementChild).toBe(control)
    }
    const { unmount } = render(<ChatTitleOverlay {...base({ currentSlot: {
      key: 'slot-a', title: 'Alpha', messages: 0, running: false, slack_linked: true, slack_channel: 'C0THREAD1', slack_thread_ts: TS1,
    } as never })} />)
    leadsControls(screen.getByTestId('slack-thread-link-header'), screen.getByRole('button', { name: /pop out/i }))
    unmount()
    render(<ChatTitleOverlay {...base({ popout: true, embedMode: 'chat', currentSlot: {
      key: 'slot-a', title: 'Alpha', messages: 0, running: false,
      code_channel: { channel_name: 'fix-login', status: 'active', web_url: 'https://slack.com/app_redirect?channel=C0CODE1&team=T0TEAM1' },
    } as never })} />)
    leadsControls(screen.getByTestId('code-channel-badge-header'), screen.getByRole('button', { name: 'Return to main window' }))
  })

  it('offers no reveal on an embedded chat, and renames the active session', () => {
    const setEditingTitleSlot = vi.fn()
    render(<ChatTitleOverlay {...base({ embedMode: 'chat', setEditingTitleSlot })} />)
    expect(seen.headerMenu!.onReveal).toBeUndefined()
    act(() => { seen.headerMenu!.onRename!() })
    expect(setEditingTitleSlot).toHaveBeenCalledWith('slot-a')
  })

  it('marks a popped-out session and a session another pane anchors in split view, and acts on both', () => {
    const focusActivePopout = vi.fn()
    const enterSplit = vi.fn()
    render(<ChatTitleOverlay {...base({
      activePoppedOut: true, splitFeatureEnabled: true, splitAnchorForActive: 'slot-b', activeIsSplitAnchor: false,
      focusActivePopout, enterSplit,
    })} />)
    fireEvent.click(screen.getByText(/popped out/i))
    expect(focusActivePopout).toHaveBeenCalledWith('slot-a')
    fireEvent.click(screen.getByText(/in split/i))
    expect(enterSplit).toHaveBeenCalledWith('slot-b')
  })

  it('pops the session out to its own window', () => {
    const openActivePopout = vi.fn()
    render(<ChatTitleOverlay {...base({ activePoppedOut: false, openActivePopout, currentSlot: { key: 'slot-a', title: 'Alpha' } as never })} />)
    fireEvent.click(screen.getByRole('button', { name: /pop out/i }))
    expect(openActivePopout).toHaveBeenCalledWith('slot-a', 'Alpha')
  })

  it('the pop-out control\'s tip does not come back stale after the session pops out and returns', async () => {
    const over = { activePoppedOut: false, currentSlot: { key: 'slot-a', title: 'Alpha' } as never }
    const { rerender } = render(<ChatTitleOverlay {...base(over)} />)
    const btn = screen.getByRole('button', { name: /pop out/i })
    fireEvent.mouseEnter(btn)
    expect(await screen.findByRole('tooltip')).toHaveTextContent(btn.getAttribute('aria-label')!)
    // Popping out swaps the control for the "Popped out" chip under the
    // pointer; returning brings it back with no tip up.
    rerender(<ChatTitleOverlay {...base({ ...over, activePoppedOut: true })} />)
    rerender(<ChatTitleOverlay {...base(over)} />)
    expect(screen.getByRole('button', { name: /pop out/i })).toBeInTheDocument()
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('the side-panel toggle registers itself as the chat.side-panel-open location', () => {
    render(<ChatTitleOverlay {...base({ activityOpen: false, embedMode: undefined, popout: false })} />)
    const btn = screen.getByRole('button', { name: 'Open activity panel' })
    expect(registeredCopies('location', 'chat.side-panel-open')).toEqual([btn])
  })

  it('offers the side-panel toggle in a pop-out window, on the title row and the Crew-worker breadcrumb, and not in an embedded chat', () => {
    const toggleAct = vi.fn()
    const worker = { key: 'slot-a', crew_root: 'root-1' } as never
    const { unmount } = render(<ChatTitleOverlay {...base({ embedMode: 'chat', popout: true, activityOpen: false, toggleAct })} />)
    fireEvent.click(screen.getByRole('button', { name: 'Open activity panel' }))
    expect(toggleAct).toHaveBeenCalledTimes(1)
    unmount()
    const popoutWorker = render(<ChatTitleOverlay {...base({ embedMode: 'chat', popout: true, activityOpen: false, toggleAct, currentSlot: worker })} />)
    fireEvent.click(screen.getByTestId('crew-worker-open-panel'))
    expect(toggleAct).toHaveBeenCalledTimes(2)
    popoutWorker.unmount()
    const embedded = render(<ChatTitleOverlay {...base({ embedMode: 'chat', popout: false, activityOpen: false, toggleAct })} />)
    expect(screen.queryByRole('button', { name: 'Open activity panel' })).toBeNull()
    embedded.unmount()
    render(<ChatTitleOverlay {...base({ embedMode: 'chat', popout: false, activityOpen: false, toggleAct, currentSlot: worker })} />)
    expect(screen.getByTestId('crew-worker-header')).toBeInTheDocument()
    expect(screen.queryByTestId('crew-worker-open-panel')).toBeNull()
  })

  it('opens the session menu (Reload session) from a Crew worker header, which no sidebar row lists, beside the worker name', () => {
    const worker = { key: 'slot-a', crew_root: 'root-1' } as never
    const { unmount } = render(<ChatTitleOverlay {...base({ currentSlot: worker })} />)
    expect(screen.getByTestId('crew-worker-menu')).toBeInTheDocument()
    expect(seen.headerMenu!.activeSlot).toBe('slot-a')
    // The worker's row has no sidebar copy to reveal, and the breadcrumb has no title to rename.
    expect(seen.headerMenu!.onReveal).toBeUndefined()
    expect(seen.headerMenu!.onRename).toBeUndefined()
    unmount()
    // A phone carries the same menu in its top bar, so the header does not draw a second.
    render(<ChatTitleOverlay {...base({ currentSlot: worker, titleInTopbar: true })} />)
    expect(screen.queryByTestId('crew-worker-menu')).toBeNull()
  })

  it('toggles and jumps to the pinned prompt', () => {
    const setPinExpanded = vi.fn()
    const scrollToPinnedPrompt = vi.fn()
    render(<ChatTitleOverlay {...base({
      pinned: { idx: 7, bannerH: 32 } as never, pinExpanded: false, setPinExpanded, scrollToPinnedPrompt,
      pinCardRef: { current: null }, pinFoldRef: { current: null }, onPinCollapsedHeight: vi.fn(),
    })} />)
    act(() => { seen.pinnedPrompt!.onToggleExpanded() })
    const toggle = setPinExpanded.mock.calls[0][0] as (p: boolean) => boolean
    expect(toggle(false)).toBe(true)
    act(() => { seen.pinnedPrompt!.onJump() })
    expect(scrollToPinnedPrompt).toHaveBeenCalledWith(7)
  })
})

describe('ChatTranscriptView', () => {
  // The footer's exploratory tip reads the tips queries (ThinkingTip.tsx).
  const renderView = (ui: React.ReactElement) => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, enabled: false } } })
    return render(ui, { wrapper: ({ children }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider> })
  }
  const msg = (role: string, ts: string, meta?: Record<string, unknown>) => ({ role, content: role, ts, cls: '', ...(meta ? { meta } : {}) }) as never
  const row = (data: unknown, index: number) => ({ mounted: true, data, index, key: `k${index}` })
  const base = (items: unknown[], over: Partial<TranscriptProps> = {}): TranscriptProps => props<TranscriptProps>({
    isWelcomeState: false, visibleDisplayItems: items.map(row) as never, renderedDisplayItems: items as never, turnLive: () => undefined,
    virt: { measureRef: () => undefined, restoreGate: false } as never, chatConfig: {} as never, pinned: null, chatNav: { sections: [] } as never,
    renderMessage: (_i: number, m: { ts: string }) => <span>{m.ts}</span>, stableMsgKey: (m: { ts: string }) => m.ts,
    decideRow: vi.fn(async () => undefined), toggleAct: vi.fn(), activityOpen: false, slotRunning: false,
    ...over,
  } as never)

  it('leaves out the header spacer while a notice above the transcript clears the title row', () => {
    // Given: the title row lies over the column
    // When: the transcript renders with and without a notice above it that clears the row
    const { rerender } = renderView(<ChatTranscriptView {...base([], { titleInTopbar: false })} />)
    const withoutNotice = screen.getByTestId('shell').getAttribute('data-header-spacer')
    rerender(<ChatTranscriptView {...base([], { titleInTopbar: false, headerClearedAbove: true })} />)
    // Then: the scroller keeps its spacer without the notice and leaves it out with it
    expect(withoutNotice).toBe('true')
    expect(screen.getByTestId('shell')).toHaveAttribute('data-header-spacer', 'false')
  })

  it('draws nothing for a permissions-only tool group', () => {
    renderView(<ChatTranscriptView {...base([{ kind: 'group', startIdx: 0, msgs: [msg('permission', 'p1')] }])} />)
    expect(seen.toolGroups).toHaveLength(0)
  })

  it('hands the shared raw-turn scope to the thinking placement', async () => {
    renderView(<ChatTranscriptView {...base([], { tipTurnId: 'generation-a:7' })} />)
    await waitFor(() => expect(seen.thinkingTurnId).toBe('generation-a:7'))
  })

  it('rejects the prior scoped row in the same commit when slot or turn identity changes', () => {
    const rawTurnId = ':1'
    const { rerender } = renderView(<ChatTranscriptView {...base([], {
      activeSlot: 'slot-a', tipTurnId: rawTurnId, slotRunning: true,
    })} />)
    act(() => {
      seen.thinkingOnChange!({
        slotKey: 'slot-a',
        scope: rawTurnId,
        row: () => <span data-testid="stale-thinking-tip">old A tip</span>,
      })
    })
    expect(screen.getByTestId('stale-thinking-tip')).toBeInTheDocument()

    rerender(<ChatTranscriptView {...base([], {
      activeSlot: 'slot-b', tipTurnId: rawTurnId, slotRunning: true,
    })} />)
    expect(screen.queryByTestId('stale-thinking-tip')).toBeNull()
    expect(seen.footerThinkingRow).toBeNull()

    rerender(<ChatTranscriptView {...base([], {
      activeSlot: 'slot-b', tipTurnId: null, slotRunning: true,
    })} />)
    expect(screen.queryByTestId('stale-thinking-tip')).toBeNull()
    expect(seen.footerThinkingRow).toBeNull()
  })

  it('rejects a prior load-error row when two slots both lack turn identity', () => {
    const { rerender } = renderView(<ChatTranscriptView {...base([], {
      activeSlot: 'slot-a', tipTurnId: null, slotRunning: true,
    })} />)
    act(() => {
      seen.thinkingOnChange!({
        slotKey: 'slot-a',
        scope: null,
        row: () => <span data-testid="stale-thinking-error">old A error</span>,
      })
    })
    expect(screen.getByTestId('stale-thinking-error')).toBeInTheDocument()

    rerender(<ChatTranscriptView {...base([], {
      activeSlot: 'slot-b', tipTurnId: null, slotRunning: true,
    })} />)
    expect(screen.queryByTestId('stale-thinking-error')).toBeNull()
    expect(seen.footerThinkingRow).toBeNull()
  })

  it("names what the warm catch-up checks inside a reply bubble while the gateway prepares it, and nothing once it is done", async () => {
    const caption = 'Checking 2 PRs on GitHub for “Ship the fix”.'
    const slot = (preparing: boolean) => ({ key: 'crew-a', messages: 1, running: false, preparing, preparing_text: preparing ? caption : '', preparing_lang: preparing ? 'en' : '' }) as never
    const { rerender } = renderView(<ChatTranscriptView {...base([], { currentSlot: slot(true) })} />)
    expect((await screen.findByTestId('chat-preparing-catch-up', undefined, { timeout: LAZY_BUBBLE_TIMEOUT_MS })).querySelector('.message-bubble')).toHaveTextContent(caption)
    rerender(<ChatTranscriptView {...base([], { currentSlot: slot(false) })} />)
    await waitFor(() => expect(screen.queryByTestId('chat-preparing-catch-up')).toBeNull())
  })

  it("hands the welcome page the chat's agent greeting from the slot", () => {
    // An unstarted chat writes no row, so the greeting rides the slot summary.
    const slot = { key: 'slot-a', messages: 0, running: false, welcome_message: 'Drop a URL and I will draft slides.' } as never
    renderView(<ChatTranscriptView {...base([], { isWelcomeState: true, crewModeOn: false, currentSlot: slot })} />)
    expect(seen.welcome?.agentWelcome).toBe('Drop a URL and I will draft slides.')
  })

  it("sends a start-screen card as its own text, isolated from the message box and marked as software's; offline it hands no send", () => {
    const sendCard = vi.fn()
    const { rerender } = renderView(<ChatTranscriptView {...base([], { isWelcomeState: true, crewModeOn: false, sendCard })} />)
    seen.welcome!.onSend!('zzq card')
    expect(sendCard.mock.calls).toEqual([['zzq card', undefined, undefined, true, false, undefined, undefined, [], 'software', true]])
    // "Show more ideas" pressed in a chat is still open after the transcript took the start screen's place.
    act(() => { seen.welcome!.setMoreOpenIn!(() => ['slot-a']) })
    rerender(<ChatTranscriptView {...base([], { isWelcomeState: false })} />)
    rerender(<ChatTranscriptView {...base([], { isWelcomeState: true, crewModeOn: false })} />)
    expect(seen.welcome!.moreOpenIn).toEqual(['slot-a'])
    expect(seen.welcome!.onSend).toBeUndefined()
  })

  it('lets a card send only when the message box may: connected, and in a chat, and none of its locks on', () => {
    const idle = { memorySwitching: false, crewModeSwitching: null, crewRootClosed: false, typingLock: null, composerOptimizing: false, sendHeld: false, noChat: false }
    expect(cardMaySend(true, idle)).toBe(true)
    expect(cardMaySend(false, idle)).toBe(false)
    for (const on of [{ memorySwitching: true }, { crewModeSwitching: 'on' }, { crewRootClosed: true }, { typingLock: { holder: 'zzq' } }, { composerOptimizing: true }, { sendHeld: true }, { noChat: true }]) {
      expect(cardMaySend(true, { ...idle, ...on })).toBe(false)
    }
  })

  it('decides a group approval through the newest unresolved permission row, and a group with none names no row', async () => {
    const pending = { approval_id: 'ap-1', mid: 'm-1' }
    const p = base([
      { kind: 'group', startIdx: 0, msgs: [msg('tool', 't1'), msg('permission', 'p1', pending)] },
      { kind: 'group', startIdx: 2, msgs: [msg('tool', 't2')] },
    ])
    renderView(<ChatTranscriptView {...p} />)
    const [withId, noId] = seen.toolGroups
    expect(withId.pendingPermCount).toBe(1)
    expect(withId.count).toBe(1)
    await act(async () => { await withId.onApprove('approve') })
    // Bound to the row the group shows, never a bare id or a bare slot.
    expect(p.decideRow).toHaveBeenCalledWith(pending, 'approve')
    await act(async () => { await noId.onApprove('approve') })
    expect(p.decideRow).toHaveBeenLastCalledWith(undefined, 'approve')
  })

  describe('the "Where you left off" row', () => {
    const leftOff = () => screen.queryByTestId('where-you-left-off-host')
    const opened = (over: Partial<TranscriptProps> = {}) => base([], { activeSlot: 'chat-a', slotLoading: false, slotSwitchTarget: null, ...over })

    it('mounts for the open chat once its history has loaded, not busy while nothing runs', () => {
      renderView(<ChatTranscriptView {...opened()} />)
      expect(leftOff()?.dataset).toMatchObject({ slot: 'chat-a', busy: 'false' })
    })

    it.each([
      ['embedded', { embedded: true }],
      ['popped out', { popout: true }],
      ['still loading its history', { slotLoading: true }],
      ['reloading in place', { slotSwitchTarget: 'chat-a' }],
      ['not open', { activeSlot: null }],
    ])('does not mount while the chat is %s', (_case, over) => {
      renderView(<ChatTranscriptView {...opened(over as Partial<TranscriptProps>)} />)
      expect(leftOff()).toBeNull()
    })

    it.each([
      ['a turn runs', { slotRunning: true }],
      ['a catch-up is being prepared', { currentSlot: { key: 'chat-a', messages: 1, running: false, preparing: true } as never }],
    ])('is busy while %s', (_case, over) => {
      renderView(<ChatTranscriptView {...opened(over)} />)
      expect(leftOff()?.dataset.busy).toBe('true')
    })
  })

  // #23564: a cron note is read against a transcript the user can see. While the
  // restore gate hides the loaded rows behind the skeleton, the pane is not
  // showing the chat yet.
  it('counts its chat shown only once the restore gate lifts', () => {
    const items = [{ kind: 'msg', idx: 0, msg: msg('assistant', 'a1') }]
    const gated = base(items, { activeSlot: 'cron-a', slotLoading: false, virt: { measureRef: () => undefined, restoreGate: true } as never })
    const { rerender, unmount } = renderView(<ChatTranscriptView {...gated} />)
    expect(transcriptShownFor('cron-a')).toBe(false)
    rerender(<ChatTranscriptView {...base(items, { activeSlot: 'cron-a', slotLoading: false })} />)
    expect(transcriptShownFor('cron-a')).toBe(true)
    unmount()
    expect(transcriptShownFor('cron-a')).toBe(false)
  })
})
