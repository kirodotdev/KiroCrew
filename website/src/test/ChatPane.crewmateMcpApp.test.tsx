/* An MCP App in a Bot's own chat (ChatPane with `crewmate`). The chat draws no
 * tool rows, so the app is drawn on its own, or behind the side-panel control. */
import { createRef } from 'react'
import { describe, it, expect, vi, beforeEach, onTestFinished } from 'vitest'
import { act, fireEvent, renderHook, screen } from '@testing-library/react'
import { __resetPanelTabs, usePanelTabs } from '../hooks/usePanelTabs'
import { createTestStore, renderWithProviders } from './helpers'
import ChatPane from '../components/ChatPane'
import ChatMessageList, { type VirtualTranscriptHandle } from '../app-sdk/ChatMessageList'
import { CREWMATE_BROWSER_ROLE, crewmateLiveCardRenderers, filterCrewmateChatWithLiveCards } from '../components/chat/crewmateLiveCards'
import { CREWMATE_MCP_APP_ROLE } from '../pages/chat/groupDisplayItems'
import { sseMcpAppRender } from '../store/chatSlice'
import type { ChatMessage } from '../types'

vi.mock('../hooks/useSandboxDoc', () => ({
  useSandboxDoc: (srcdoc: string | null) => ({
    url: srcdoc ? '/sandbox-doc/d1/t1' : null, failed: false, pending: false, stalled: false, retry: () => {},
  }),
}))
const { slotDetail } = vi.hoisted(() => ({ slotDetail: vi.fn() }))
vi.mock('../api/client', () => ({
  api: {
    chatSlotDetail: slotDetail,
    chatSlots: vi.fn().mockResolvedValue([]),
    pendingQuestions: vi.fn().mockResolvedValue([]),
    models: vi.fn().mockResolvedValue([]),
  },
  SEARCH_MIN_CHARS: 2,
}))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [], defaultAgent: 'default' }) }))
vi.mock('../components/ChatInput', () => ({ default: () => null }))

const SLOT = 'member-radar'
const at = (s: number) => `2026-09-19T04:00:0${s}.000Z`
const user: ChatMessage = { role: 'user', content: 'Draw it', cls: '', ts: at(0) }
const say = (content: string, s: number): ChatMessage => ({ role: 'assistant', content, cls: '', ts: at(s) })
const tool = (id: string, s: number, meta: Record<string, unknown> = {}): ChatMessage =>
  ({ role: 'tool', content: `🔧 ${id}`, cls: '', ts: at(s), meta: { tool_call_id: id, mcp_server: 'boards', ...meta } })
const app = tool('tc_app', 2, { mcp_app: true, mcp_app_lead: true })

const appRender = (tool_call_id: string, spool: string) => sseMcpAppRender({
  session_key: SLOT, tool_call_id, server: 'boards', tool: 'board', html: '<p>board</p>',
  csp: {}, permissions: {}, spool_id: spool.repeat(32), callback_secret: '',
} as unknown as Parameters<typeof sseMcpAppRender>[0])
const storeWithApp = () => {
  const store = createTestStore()
  store.dispatch(appRender('tc_app', '0'))
  return store
}
const list = (rows: ChatMessage[], running: boolean, appInPanel?: boolean | 'pending' | 'refused') => (
  <ChatMessageList messages={filterCrewmateChatWithLiveCards(rows)} running={running} renderers={crewmateLiveCardRenderers(SLOT, false, { appInPanel })} />
)

beforeEach(() => {
  localStorage.clear()
  __resetPanelTabs()
  slotDetail.mockResolvedValue({ messages: [user, tool('tc_read', 1), app], running: false, has_more: false, total: 3 })
})

describe("an MCP App in a Bot's chat", () => {
  it('keeps one row per call that made an app and drops every other tool row', () => {
    const rows = filterCrewmateChatWithLiveCards([
      user, tool('tc_read', 1), app, tool('tc_app', 3, { mcp_app: true }), tool('tc_two', 4, { mcp_app: true, mcp_app_lead: true }),
    ])
    expect(rows.map(r => r.role)).toEqual(['user', CREWMATE_MCP_APP_ROLE, CREWMATE_MCP_APP_ROLE])
    expect(rows.slice(1).map(r => r.meta?.tool_call_id)).toEqual(['tc_app', 'tc_two'])
  })

  it('keeps the app of a tool named like a live card, beside the real card', () => {
    const named = { tool_name: 'browser', mcp_app: true }
    const rows = filterCrewmateChatWithLiveCards([
      user, tool('tc_real', 1, { tool_name: 'browser' }), tool('tc_app', 2, { ...named, mcp_app_lead: true }), tool('tc_app', 3, named),
    ])
    expect(rows.map(r => r.role)).toEqual(['user', CREWMATE_BROWSER_ROLE, CREWMATE_MCP_APP_ROLE])
  })

  it('draws the app through the pane, without its tool row', async () => {
    const { container } = renderWithProviders(<ChatPane slotKey={SLOT} crewmate={{ name: 'Radar' }} />, { store: storeWithApp() })
    await screen.findByText('Draw it')
    expect(container.querySelectorAll('iframe')).toHaveLength(1)
    expect(screen.queryByTestId('tool-pill-label')).toBeNull()
  })

  it('fits the app into the visible chat and keeps its header under the Bot card', async () => {
    const view = vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600)
    onTestFinished(() => view.mockRestore())
    const { container } = renderWithProviders(<ChatPane slotKey={SLOT} crewmate={{ name: 'Radar' }} topInset={109} />, { store: storeWithApp() })
    await screen.findByText('Draw it')
    const frame = container.querySelector('iframe')!
    // 600 less the card's padding (109 + 12), a 16 px margin and the dock's room under the rows.
    expect(parseInt(frame.style.height)).toBeLessThanOrEqual(600 - 121 - 16)
    const head = frame.parentElement!.firstElementChild as HTMLElement
    expect(head).toHaveClass('sticky')
    expect(head.style.top).toBe('0px')
    expect(frame.parentElement).toHaveClass('overflow-clip')
    // The full-screen sheet has no chat over it.
    fireEvent.click(screen.getByRole('button', { name: /full screen/i }))
    expect(head).not.toHaveClass('sticky')
  })

  // The app runs only in its iframe, so with none mounted and no way to open
  // one, it can neither call its server nor send to the chat.
  it.each([false, true])('starts no app from a read-only pane, whose payload is held (side panel: %s)', async (appInPanel) => {
    const onOpenApp = vi.fn()
    const { container } = renderWithProviders(
      <ChatPane slotKey={SLOT} crewmate={{ name: 'Radar' }} readOnly appInPanel={appInPanel} onOpenApp={onOpenApp} />, { store: storeWithApp() },
    )
    expect(await screen.findByText(/boards.*not viewable here/i)).toBeInTheDocument()
    expect(container.querySelector('iframe')).toBeNull()
    expect(screen.queryByRole('button', { name: /opened in the side panel/i })).toBeNull()
    expect(onOpenApp).not.toHaveBeenCalled()
  })

  it('draws the side-panel control when the host shows apps in its panel', async () => {
    const onOpenApp = vi.fn()
    const { container, rerender } = renderWithProviders(
      <ChatPane slotKey={SLOT} crewmate={{ name: 'Radar' }} appInPanel onOpenApp={onOpenApp} />, { store: storeWithApp() },
    )
    fireEvent.click(await screen.findByRole('button', { name: /opened in the side panel/i }))
    expect(onOpenApp).toHaveBeenCalledWith('tc_app')
    expect(container.querySelector('iframe')).toBeNull()
    // The host cannot open its panel now: still no app in the chat, and no dead press.
    rerender(<ChatPane slotKey={SLOT} crewmate={{ name: 'Radar' }} appInPanel />)
    expect(screen.getByRole('button', { name: /opened in the side panel/i })).toBeDisabled()
    expect(container.querySelector('iframe')).toBeNull()
  })

  it('starts no app until the host knows where it goes', async () => {
    const pane = (appInPanel: boolean | 'pending') => <ChatPane slotKey={SLOT} crewmate={{ name: 'Radar' }} appInPanel={appInPanel} onOpenApp={vi.fn()} />
    const store = storeWithApp()
    const { container, rerender, unmount } = renderWithProviders(pane('pending'), { store })
    await screen.findByText('Draw it')
    expect(container.querySelector('iframe')).toBeNull()
    expect(screen.queryByRole('button', { name: /opened in the side panel/i })).toBeNull()
    rerender(pane(false))
    const frame = container.querySelector('iframe')
    expect(frame).not.toBeNull()
    // The setting goes on: the running app is not moved.
    rerender(pane(true))
    expect(container.querySelector('iframe')).toBe(frame)
    // Back from another page: still placed in the chat, once the thread is confirmed (`onOpenApp`).
    unmount()
    const back = renderWithProviders(<ChatPane slotKey={SLOT} crewmate={{ name: 'Radar' }} appInPanel />, { store })
    await screen.findByText('Draw it')
    expect(back.container.querySelector('iframe')).toBeNull()
    back.rerender(pane(true))
    expect(back.container.querySelectorAll('iframe')).toHaveLength(1)
    expect(screen.queryByRole('button', { name: /opened in the side panel/i })).toBeNull()
  })

  it('keeps the running app, and starts no other, while the thread is confirmed again; a refusal stops it', () => {
    const store = storeWithApp()
    const { container, rerender } = renderWithProviders(list([user, app], false, false), { store })
    const frame = container.querySelector('iframe')
    expect(frame).not.toBeNull()
    const both = [user, app, tool('tc_two', 3, { mcp_app: true, mcp_app_lead: true })]
    act(() => { store.dispatch(appRender('tc_two', '1')) })
    rerender(list(both, false, 'pending'))
    expect([...container.querySelectorAll('iframe')]).toEqual([frame])
    rerender(list(both, false, false))
    expect(container.querySelectorAll('iframe')).toHaveLength(2)
    // A new render under the running app's call ID is another app: it waits too.
    rerender(list(both, false, 'pending'))
    act(() => { store.dispatch(appRender('tc_two', '2')) })
    expect([...container.querySelectorAll('iframe')]).toEqual([frame])
    rerender(list(both, false, 'refused'))
    expect(container.querySelector('iframe')).toBeNull()
  })

  it('keeps an app out of the chat while its tab is open with the setting off, and draws it once the tab closes', async () => {
    const { result: tabs } = renderHook(() => usePanelTabs(SLOT))
    act(() => tabs.current.openApp('tc_app', 'Board', SLOT))
    const { container } = renderWithProviders(
      <ChatPane slotKey={SLOT} crewmate={{ name: 'Radar' }} appInPanel={false} onOpenApp={vi.fn()} />, { store: storeWithApp() },
    )
    expect(await screen.findByRole('button', { name: /opened in the side panel/i })).toBeEnabled()
    expect(container.querySelector('iframe')).toBeNull()
    act(() => tabs.current.closeTab('app:tc_app'))
    expect(container.querySelectorAll('iframe')).toHaveLength(1)
  })

  it('draws the app of a reused call ID in its newest row alone', () => {
    const { container } = renderWithProviders(list([user, app, { ...user, ts: at(3) }, { ...app, ts: at(4) }], false), { store: storeWithApp() })
    expect(container.querySelectorAll('iframe')).toHaveLength(1)
    const notice = screen.getByText(/boards.*not viewable here/i)
    expect(notice.compareDocumentPosition(container.querySelector('iframe')!)).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
  })

  it('keeps an app the reader scrolled away from in the same frame, and starts none they never reached', () => {
    const store = storeWithApp()
    store.dispatch(appRender('tc_far', '1'))
    const tick = (i: number) => new Date(Date.UTC(2026, 8, 19, 3, 0, i)).toISOString()
    const rows = Array.from({ length: 200 }, (_, i): ChatMessage => (
      i === 100 ? { ...tool('tc_far', 0, { mcp_app: true, mcp_app_lead: true }), ts: tick(i) } : { ...user, content: `m${i}`, ts: tick(i) }))
    const ref = createRef<VirtualTranscriptHandle>()
    const { container } = renderWithProviders(
      <ChatMessageList ref={ref} transcript={{ sessionId: 'pane:t' }} messages={filterCrewmateChatWithLiveCards([...rows, app])} running={false} renderers={crewmateLiveCardRenderers(SLOT)} />, { store },
    )
    const frame = container.querySelector('iframe')!
    const box = () => frame.closest<HTMLElement>('[data-image-turn]')!
    expect(box()).toHaveAttribute('data-display-index', '200')
    act(() => { ref.current!.mountIndex(0) })
    expect(container.querySelector('[data-display-index="0"]')).not.toBeNull()
    expect([...container.querySelectorAll('iframe')]).toEqual([frame])
    // The spacer holds the row's height, so the row itself takes none and is no geometry row.
    expect(box()).toHaveStyle({ height: '0px', visibility: 'hidden' })
    expect(box()).not.toHaveAttribute('data-display-index')
    act(() => { ref.current!.mountIndex(200) })
    expect(container.querySelector('iframe')).toBe(frame)
    expect(box()).toHaveAttribute('data-display-index', '200')
    expect(box().style.height).toBe('')
  })

  it('starts a later app under the same call ID in a frame of its own, beside a tab bound to the earlier one', () => {
    const store = storeWithApp()
    const { container } = renderWithProviders(list([user, app], false, false), { store })
    const frame = container.querySelector('iframe')
    const { result: tabs } = renderHook(() => usePanelTabs(SLOT))
    act(() => { store.dispatch(appRender('tc_app', '5')) })
    act(() => tabs.current.openApp('tc_app', 'Board', SLOT, { spoolId: '0'.repeat(32) }))
    const later = container.querySelector('iframe')
    expect(later).not.toBeNull()
    expect(later).not.toBe(frame)
  })

  it('says which app is not viewable once its payload is gone', async () => {
    renderWithProviders(<ChatPane slotKey={SLOT} crewmate={{ name: 'Radar' }} />)
    expect(await screen.findByText(/boards.*not viewable here/i)).toBeInTheDocument()
  })

  it('keeps the same frame while the Bot goes on and the turn ends', () => {
    const rows = [user, say('On it', 1), app]
    const { container, rerender } = renderWithProviders(list(rows, true), { store: storeWithApp() })
    const frame = container.querySelector('iframe')
    expect(frame).not.toBeNull()
    const more = [...rows, say('One', 3), say('Two', 4), say('Three', 5)]
    act(() => rerender(list(more, true)))
    expect(container.querySelector('iframe')).toBe(frame)
    act(() => rerender(list(more, false)))
    expect(container.querySelector('iframe')).toBe(frame)
  })
})
