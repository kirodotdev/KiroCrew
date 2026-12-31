/**
 * A file tab's chip × and middle-click close through that tab's own panel
 * guard, not around it.
 *
 * `MarkdownPanel`'s close guard (`guardedClose`, reached from outside through
 * `MarkdownPanelHandle.requestClose`) is what asks before an unsaved buffer, a
 * buffer whose file is gone or unreadable, or an open comment draft is
 * discarded. `SidePanel` keeps each mounted file tab's handle and routes the
 * chip's × and middle-click through it (`closeTabFromChip`), so:
 *
 * 1. The chip's × and its middle-click both ask the tab's guard, and the tab
 *    stays when the guard does not close it (the user answered Cancel).
 * 2. A close the guard allows without asking removes the tab and leaves the
 *    strip's focus on the tab the user was looking at.
 * 3. When the guard is about to ask, a background tab is brought to the front
 *    first, so the question is shown over the buffer it is about.
 * 4. A tab with no guard (a terminal) still closes on its ×.
 * 5. A file tab holding a buffer while its editor is withheld (the chat's
 *    machine still being resolved) takes the batch close's confirmation, so an
 *    unsaved edit is not dropped just because no editor is mounted.
 * 6. An artifact tab's × and middle-click ask its panel's comment-draft guard
 *    the same way.
 * 7. The tab menu's Close asks the same guard as the ×.
 *
 * `MarkdownPanel` and `ArtifactPanel` are stubs exposing the real handle shape;
 * each case sets what the stubs' guard does (`guard.mode`) and reads which tabs
 * it was asked for.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, act, within, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import { i18nT } from '../i18n/t'

const guard = vi.hoisted(() => ({
  /** allow: closes without asking. prompt-allow / prompt-decline: asks, then
   *  closes or keeps the tab. */
  mode: 'allow' as 'allow' | 'prompt-allow' | 'prompt-decline',
  asked: [] as string[],
  /** `undefined` while the chat's machine is still being resolved: file tab
   *  bodies, and so their guards, are withheld until it is known. */
  remote: null as null | undefined,
}))

vi.mock('../components/MarkdownPanel', async () => {
  const React = await import('react')
  type Handle = import('../components/MarkdownPanel').MarkdownPanelHandle
  const Stub = React.forwardRef<Handle, { filePath: string; onClose: () => void }>(function Stub({ filePath, onClose }, ref) {
    React.useImperativeHandle(ref, () => ({
      requestClose: (opts) => {
        guard.asked.push(filePath)
        if (guard.mode !== 'allow') opts?.beforePrompt?.()
        if (guard.mode !== 'prompt-decline') onClose()
      },
      requestNavigate: (nav) => nav(() => true),
    }), [filePath, onClose])
    return null
  })
  return { default: Stub }
})
vi.mock('../pages/chat/ActivityViewer', () => ({ default: () => null }))
vi.mock('../components/DiffPanel', () => ({ default: () => null }))
vi.mock('../components/DetailPanel', () => ({ default: () => null }))
// An artifact tab's panel guards an open comment draft the same way; it shares
// the file stub's `guard` and records the slug it was asked for.
vi.mock('../components/ArtifactPanel', async () => {
  const React = await import('react')
  type Handle = import('../components/ArtifactPanel').ArtifactPanelHandle
  const Stub = React.forwardRef<Handle, { slug: string; onClose: () => void }>(function Stub({ slug, onClose }, ref) {
    React.useImperativeHandle(ref, () => ({
      requestClose: (opts) => {
        guard.asked.push(`artifact:${slug}`)
        if (guard.mode !== 'allow') opts?.beforePrompt?.()
        if (guard.mode !== 'prompt-decline') onClose()
      },
    }), [slug, onClose])
    return null
  })
  return { default: Stub }
})
vi.mock('../pages/chat/FolderPanel', () => ({ default: () => null }))
vi.mock('../components/WebPreviewPanel', () => ({ default: () => null }))
vi.mock('../components/McpAppFrame', () => ({ default: () => null }))
vi.mock('../components/LazyCliPanel', () => ({
  default: () => null,
}))
vi.mock('../components/terminalSessions', () => ({
  disposeTerminalSession: vi.fn(),
  useDeleteTerminalSession: () => ({ mutate: vi.fn() }),
}))
vi.mock('../utils/terminalRegistry', () => ({
  useTerminalEnabled: () => true,
  useTerminalTitle: () => 'Terminal',
}))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => false }))
// The chat runs on this machine, so its file tab bodies (and their guards) mount.
vi.mock('../components/sessionEnvironmentHooks', () => ({
  useSlotEnvironmentPlacement: () => ({ remote: guard.remote, error: null }),
}))

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as never

import SidePanel from '../pages/chat/SidePanel'
import { CommentThreadPopover } from '../components/CommentThreadPopover'
import type { ArtifactComment } from '../types'
import { pressMouse } from './mousePress'
import { usePanelTabs, __resetPanelTabs } from '../hooks/usePanelTabs'

const SLOT = 'chat-1'
let ctl: ReturnType<typeof usePanelTabs> | null = null

function Harness() {
  const tabsCtl = usePanelTabs(SLOT)
  ctl = tabsCtl
  return <SidePanel tabsCtl={tabsCtl} slot={SLOT} onFileSave={async () => {}} onClose={() => {}} canDockBottom={false} />
}

function renderPanel() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(
    <QueryClientProvider client={queryClient}>
      <Provider store={createTestStore()}>
        <Harness />
      </Provider>
    </QueryClientProvider>,
  )
}

const fileTab = (name: string) => screen.getByRole('tab', { name: new RegExp(name) })
const closeButton = (name: string) => within(fileTab(name)).getByRole('button', { name: 'Close tab' })
const middleClick = (el: HTMLElement) => { fireEvent(el, new MouseEvent('auxclick', { bubbles: true, cancelable: true, button: 1 })) }
const hasTab = (id: string) => ctl!.tabs.some(t => t.id === id)

function openTwo() {
  act(() => {
    ctl!.openFile('/srv/one.md', 'one', SLOT)
    ctl!.openFile('/srv/two.md', 'two', SLOT)
    ctl!.setActive('file:/srv/two.md')
  })
}

describe('SidePanel chip close runs the file tab guard', () => {
  beforeEach(() => {
    localStorage.clear(); __resetPanelTabs(); ctl = null
    guard.mode = 'allow'; guard.asked = []; guard.remote = null
  })

  it('keeps the tab when the guard declines, for the × and for a middle-click', () => {
    renderPanel()
    openTwo()
    guard.mode = 'prompt-decline'

    act(() => { fireEvent.click(closeButton('two\\.md')) })
    expect(guard.asked).toEqual(['/srv/two.md'])
    expect(hasTab('file:/srv/two.md')).toBe(true)

    act(() => { middleClick(fileTab('two\\.md')) })
    expect(guard.asked).toEqual(['/srv/two.md', '/srv/two.md'])
    expect(hasTab('file:/srv/two.md')).toBe(true)
  })

  it('closes a background tab the guard allows without asking, and keeps focus where it was', () => {
    renderPanel()
    openTwo()

    act(() => { fireEvent.click(closeButton('one\\.md')) })
    expect(guard.asked).toEqual(['/srv/one.md'])
    expect(hasTab('file:/srv/one.md')).toBe(false)
    expect(ctl!.activeId).toBe('file:/srv/two.md')
  })

  it('brings a background tab to the front before the guard asks about it', () => {
    renderPanel()
    openTwo()
    guard.mode = 'prompt-decline'

    act(() => { middleClick(fileTab('one\\.md')) })
    expect(guard.asked).toEqual(['/srv/one.md'])
    expect(hasTab('file:/srv/one.md')).toBe(true)
    expect(ctl!.activeId).toBe('file:/srv/one.md')
  })

  it('closes the tab once the guard has asked and the user confirmed', () => {
    renderPanel()
    openTwo()
    guard.mode = 'prompt-allow'

    act(() => { fireEvent.click(closeButton('one\\.md')) })
    expect(hasTab('file:/srv/one.md')).toBe(false)
    expect(hasTab('file:/srv/two.md')).toBe(true)
  })

  it('asks the guard from the tab menu\'s Close, and keeps the tab when it declines', async () => {
    renderPanel()
    openTwo()
    guard.mode = 'prompt-decline'

    fireEvent.contextMenu(fileTab('two\\.md'))
    fireEvent.click(await screen.findByRole('menuitem', { name: i18nT('components.bottomTerminalPanel.close_tab') }))
    expect(guard.asked).toEqual(['/srv/two.md'])
    expect(hasTab('file:/srv/two.md')).toBe(true)
    await waitFor(() => expect(screen.queryByRole('menu')).toBeNull())
    await act(async () => { await new Promise(r => requestAnimationFrame(() => r(null))) })
  })

  it('leaves an open thread popover to the tab guard on a press on the ×, a middle press or a right press, and closes it on a tab switch', () => {
    // The popover closes on an outside press; for a press that starts a tab
    // close it must stay, so the tab's guard still sees an unsent reply.
    renderPanel()
    openTwo()
    const onClose = vi.fn()
    const root: ArtifactComment = {
      id: 'r', origin: 'local', scope: 'private', author: 'alex', is_agent: false,
      body: 'a thread', thread_id: 'r', status: 'open', sync_state: 'local_only',
      created_at: '2026-06-10T00:00:00Z', updated_at: '2026-06-10T00:00:00Z',
    }
    const popover = render(
      <CommentThreadPopover
        comments={[root]} rootId="r" rect={{ x: 10, y: 10, w: 10, h: 10 }}
        onClose={onClose} onReply={vi.fn()} onResolve={vi.fn()} onMarkReview={vi.fn()}
        onReopen={vi.fn()} onDelete={vi.fn()}
      />,
    )
    try {
      pressMouse(closeButton('two\\.md'))
      pressMouse(fileTab('two\\.md'), { button: 1 })
      pressMouse(fileTab('one\\.md'), { button: 2 })
      // The tab's menu trigger wraps the chip and its separator; a secondary
      // press on the trigger outside the chip opens the same close menu.
      pressMouse(fileTab('two\\.md').closest('[data-tab-menu-trigger]')!, { button: 2 })
      expect(onClose).not.toHaveBeenCalled()
      pressMouse(fileTab('one\\.md'))
      expect(onClose).toHaveBeenCalledTimes(1)
    } finally {
      popover.unmount()
    }
  })

  it('closes a tab with no guard (a terminal) directly', () => {
    renderPanel()
    act(() => { ctl!.openTerminal() })
    const term = ctl!.tabs.find(t => t.kind === 'terminal')
    expect(term).toBeDefined()

    act(() => { fireEvent.click(within(screen.getByRole('tab', { name: /Terminal/ })).getByRole('button', { name: 'Close tab' })) })
    expect(guard.asked).toEqual([])
    expect(hasTab(term!.id)).toBe(false)
  })

  it('keeps an artifact tab when its draft guard declines, for the × and for a middle-click', () => {
    renderPanel()
    act(() => { ctl!.openArtifact({ slug: 'notes', kind: 'markdown', title: 'Notes' }, 'body', SLOT) })
    guard.mode = 'prompt-decline'

    act(() => { fireEvent.click(closeButton('Notes')) })
    expect(guard.asked).toEqual(['artifact:notes'])
    expect(hasTab('artifact:notes')).toBe(true)

    act(() => { middleClick(fileTab('Notes')) })
    expect(guard.asked).toEqual(['artifact:notes', 'artifact:notes'])
    expect(hasTab('artifact:notes')).toBe(true)
  })

  it('asks before dropping an unsaved buffer whose editor is not mounted', async () => {
    guard.remote = undefined
    renderPanel()
    openTwo()
    act(() => { ctl!.patchTab('file:/srv/one.md', { content: 'one, edited' }) })

    act(() => { fireEvent.click(closeButton('one\\.md')) })
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('one.md')).toBeInTheDocument()
    expect(guard.asked).toEqual([])
    expect(hasTab('file:/srv/one.md')).toBe(true)

    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' })) })
    expect(hasTab('file:/srv/one.md')).toBe(true)
  })
})
