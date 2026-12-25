/* MembersPage: `dashboard.mcp_app_panel` in the open Bot's side panel. The api
 * mock, module stubs and per-case reset come from
 * src/test/MembersPageSidePanelSetup.tsx. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { resetSidePanelCase } from '../../test/MembersPageSidePanelSetup'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import { __resetAppAutoOpen, isAppPlacedInline, panelStripOf } from '../../hooks/usePanelTabs'
import { sseMcpAppRender } from '../../store/chatSlice'
import { PANE_READY, PANEL_OPEN_KEY, realCreateClock, renderPage, row, rosterRow } from '../../test/MembersPageTestUtils'
import { renderHookWithProviders } from '../../test/helpers'
import { useMembersPageAppPanel } from './useMembersPageAppPanel'
import { botMessagingView } from './botMessaging/useBotMessaging'

/* A Bot's home channel, off unless a case turns it on. The view switch between
 * the home stream (a stub) and the Working transcript is the real one. */
const home = vi.hoisted(() => ({ on: false }))
vi.mock('./botMessaging/useBotMessaging', async (orig) => {
  const actual = await orig<typeof import('./botMessaging/useBotMessaging')>()
  return {
    ...actual,
    useBotHomeOn: () => home.on,
    useBotHome: (bot: string) => ({ id: home.on && bot ? `home-${bot}` : null, pending: false, unsupported: false, error: null, retry: () => {} }),
  }
})
vi.mock('./botMessaging/BotHomeStream', async (orig) => ({
  ...await orig<typeof import('./botMessaging/BotHomeStream')>(),
  BotHomeStream: () => <div data-testid="bot-home-stream-stub" />,
}))

const SLOT = 'member-oncall'
const render = (session_key: string, tool_call_id: string, spool_id = `spool-${tool_call_id}`) => sseMcpAppRender({
  session_key, tool_call_id, server: 'boards', tool: 'board', html: '<title>Plan board</title>', spool_id,
} as unknown as Parameters<typeof sseMcpAppRender>[0])
const config = vi.fn()

beforeEach(() => {
  resetSidePanelCase()
  vi.mocked(api.memberThread).mockReset()
  home.on = false
  botMessagingView.setTranscript(null)
  __resetAppAutoOpen()
  config.mockResolvedValue({ mcp_app_panel: true })
  ;(api as unknown as Record<string, unknown>).dashboardConfig = config
})
afterEach(realCreateClock)

describe("MCP Apps in the Bots page's side panel", () => {
  it("opens the panel on the app of the open Bot's chat", async () => {
    localStorage.setItem(PANEL_OPEN_KEY, '0')
    const { store } = await renderPage([row({ bound: true, slot_key: SLOT })])
    fireEvent.click(await rosterRow('oncall'))
    await screen.findByTestId('chat-pane-stub', undefined, PANE_READY)
    act(() => { store.dispatch(render(SLOT, 'tc_app')) })
    const tab = await screen.findByRole('tab', { name: /boards\/board/ }, PANE_READY)
    await waitFor(() => expect(tab).toHaveAttribute('aria-selected', 'true'))
  })

  it('starts no app while the page shows the read-only Working transcript, and opens it after', async () => {
    home.on = true
    const { store } = await renderPage([row({ bound: true, slot_key: SLOT })])
    fireEvent.click(await rosterRow('oncall'))
    await screen.findByTestId('bot-home-stream-stub', undefined, PANE_READY)
    // The first app's tab proves the setting is read and the panel opens apps.
    act(() => { store.dispatch(render(SLOT, 'tc_before')) })
    await screen.findByRole('tab', { name: /boards\/board/ }, PANE_READY)

    act(() => { botMessagingView.setTranscript('oncall') })
    await screen.findByTestId('chat-pane-stub', undefined, PANE_READY)
    act(() => { store.dispatch(render(SLOT, 'tc_during')) })
    expect(screen.getAllByRole('tab', { name: /boards\/board/ })).toHaveLength(1)

    act(() => { botMessagingView.setTranscript(null) })
    await waitFor(() => expect(screen.getAllByRole('tab', { name: /boards\/board/ })).toHaveLength(2))
  })

  it('tells the chat to start no inline app until the thread is confirmed, and to stop on a refusal', async () => {
    config.mockResolvedValue({ mcp_app_panel: false })
    await renderPage([row({ bound: true, slot_key: SLOT }), row({ name: 'research', slug: 'research', bound: true, slot_key: 'member-research' })])
    const pane = () => screen.getByTestId('chat-pane-stub')
    const shows = (slot: string, appInPanel: string) => waitFor(() => {
      expect(pane()).toHaveTextContent(slot)
      expect(pane()).toHaveAttribute('data-app-in-panel', appInPanel)
    }, PANE_READY)
    const posts = vi.mocked(api.memberThread)
    fireEvent.click(await rosterRow('oncall'))
    await screen.findByTestId('chat-pane-stub', undefined, PANE_READY)
    await shows(SLOT, 'false')

    // Confirmed again without leaving, then refused.
    let refuse = (_: Error) => {}
    posts.mockReturnValueOnce(new Promise((_, reject) => { refuse = reject }))
    const before = posts.mock.calls.length
    fireEvent.click(await rosterRow('oncall'))
    await waitFor(() => expect(posts).toHaveBeenCalledTimes(before + 1))
    await shows(SLOT, 'pending')
    refuse(new Error('refused'))
    await shows(SLOT, 'refused')

    // Reopened from another Bot: the cached thread waits for its own answer.
    fireEvent.click(await rosterRow('research'))
    await shows('member-research', 'false')
    let confirm = (_: Awaited<ReturnType<typeof api.memberThread>>) => {}
    posts.mockReturnValueOnce(new Promise(resolve => { confirm = resolve }))
    fireEvent.click(await rosterRow('oncall'))
    await shows(SLOT, 'pending')
    confirm({ slot_key: SLOT, slug: 'oncall', member: 'oncall', created: false })
    await shows(SLOT, 'false')
  })

  // A hidden tab's frame runs on, so the tab itself must go.
  it.each(['refused', 'taken by another crew', 'refused after the person left'])('closes the app tab of a thread that is %s', async (how) => {
    const { store } = await renderPage([row({ bound: true, slot_key: SLOT }), row({ name: 'research', slug: 'research', bound: true, slot_key: 'member-research' })])
    fireEvent.click(await rosterRow('oncall'))
    await screen.findByTestId('chat-pane-stub', undefined, PANE_READY)
    act(() => { store.dispatch(render(SLOT, 'tc_app')) })
    await screen.findByRole('tab', { name: /boards\/board/ }, PANE_READY)
    let settle = () => {}
    const posts = vi.mocked(api.memberThread)
    posts.mockReturnValueOnce(new Promise((resolve, reject) => {
      settle = () => how.startsWith('refused') ? reject(new Error('refused')) : resolve({ slot_key: SLOT, slug: 'oncall', member: 'other', created: false })
    }))
    const before = posts.mock.calls.length
    fireEvent.click(await rosterRow('oncall'))
    await waitFor(() => expect(posts).toHaveBeenCalledTimes(before + 1))
    expect(panelStripOf(SLOT).ids).toContain('app:tc_app')
    if (how.endsWith('left')) {
      fireEvent.click(await rosterRow('research'))
      await waitFor(() => expect(screen.getByTestId('chat-pane-stub')).toHaveTextContent('member-research'), PANE_READY)
    }
    settle()
    await waitFor(() => expect(panelStripOf(SLOT).ids).not.toContain('app:tc_app'))
  })

  it('starts a kept tab again after another page only once its thread is confirmed and the chat is not read only', async () => {
    home.on = true
    const first = await renderPage([row({ bound: true, slot_key: SLOT })])
    fireEvent.click(await rosterRow('oncall'))
    await screen.findByTestId('bot-home-stream-stub', undefined, PANE_READY)
    act(() => { first.store.dispatch(render(SLOT, 'tc_app')) })
    await screen.findByTestId('mcp-app-frame', undefined, PANE_READY)
    // Confirmed again without leaving: the frame goes on.
    const posts = vi.mocked(api.memberThread)
    let confirm = () => {}
    const holdPost = () => posts.mockReturnValueOnce(new Promise(resolve => {
      confirm = () => resolve({ slot_key: SLOT, slug: 'oncall', member: 'oncall', created: false })
    }))
    const posted = async (n: number) => waitFor(() => expect(posts).toHaveBeenCalledTimes(n), PANE_READY)
    let calls = posts.mock.calls.length
    const frame = screen.getByTestId('mcp-app-frame')
    holdPost()
    fireEvent.click(await rosterRow('oncall'))
    await posted(calls + 1)
    expect(screen.getByTestId('mcp-app-frame')).toBe(frame)
    first.unmount()

    calls = posts.mock.calls.length
    holdPost()
    const back = await renderPage([row({ bound: true, slot_key: SLOT })])
    act(() => { back.store.dispatch(render(SLOT, 'tc_app')) })
    await posted(calls + 1)
    const gone = await screen.findByText(/no longer available/i, undefined, PANE_READY)
    expect(screen.queryByTestId('mcp-app-frame')).toBeNull()
    act(() => { botMessagingView.setTranscript('oncall') })
    confirm()
    await waitFor(() => expect(screen.getByTestId('chat-pane-stub')).toHaveAttribute('data-app-in-panel', 'true'), PANE_READY)
    expect(gone).toBeInTheDocument()
    act(() => { botMessagingView.setTranscript(null) })
    expect(await screen.findByTestId('mcp-app-frame', undefined, PANE_READY)).toBeInTheDocument()
  })

  it('says the setting could not be read once there is an app to place', async () => {
    config.mockRejectedValue(new Error('down'))
    const { store } = await renderPage([row({ bound: true, slot_key: SLOT })])
    fireEvent.click(await rosterRow('oncall'))
    await screen.findByTestId('chat-pane-stub', undefined, PANE_READY)
    expect(screen.queryByTestId('member-app-panel-error')).toBeNull()
    act(() => { store.dispatch(render(SLOT, 'tc_app')) })
    expect(await screen.findByTestId('member-app-panel-error')).toBeInTheDocument()
  })

  it('opens each app of this slot once, and again only when asked', async () => {
    const openApp = vi.fn()
    const reveal = vi.fn()
    const { result, store } = renderHookWithProviders(() => useMembersPageAppPanel({ slot: SLOT, hold: false, openApp, reveal }))
    await waitFor(() => expect(result.current.appInPanel).toBe(true))
    act(() => { store.dispatch(render('member-other', 'tc_other')); store.dispatch(render(SLOT, 'tc_1')) })
    act(() => { store.dispatch(render(SLOT, 'tc_2')) })
    expect(openApp.mock.calls.map(c => [c[0], c[2], c[3]])).toEqual([
      ['tc_1', SLOT, { automatic: true, spoolId: 'spool-tc_1' }], ['tc_2', SLOT, { automatic: true, spoolId: 'spool-tc_2' }],
    ])
    expect(reveal).toHaveBeenCalledTimes(2)
    act(() => result.current.revealAppInPanel?.('tc_1'))
    expect(openApp).toHaveBeenLastCalledWith('tc_1', 'boards/board', SLOT, { automatic: false, spoolId: 'spool-tc_1' })
    expect(reveal).toHaveBeenCalledTimes(3)
    // The same render again opens nothing; a later app under its call ID does.
    act(() => { store.dispatch(render(SLOT, 'tc_1')) })
    expect(openApp).toHaveBeenCalledTimes(3)
    act(() => { store.dispatch(render(SLOT, 'tc_1', 'spool-later')) })
    expect(openApp).toHaveBeenCalledTimes(4)
    expect(openApp).toHaveBeenLastCalledWith('tc_1', 'boards/board', SLOT, { automatic: true, spoolId: 'spool-later' })
  })

  it('keeps the app out of the chat, and opens none, while the thread is confirmed again', async () => {
    let slot = SLOT
    const openApp = vi.fn()
    const { result, rerender, store } = renderHookWithProviders(() => useMembersPageAppPanel({ slot, hold: false, openApp, reveal: vi.fn() }))
    await waitFor(() => expect(result.current.appInPanel).toBe(true))
    slot = ''
    rerender()
    act(() => { store.dispatch(render(SLOT, 'tc_1')) })
    expect(result.current.appInPanel).toBe(true)
    expect(result.current.revealAppInPanel).toBeUndefined()
    expect(openApp).not.toHaveBeenCalled()
  })

  it('holds an app that arrives before the setting is read, then opens it once', async () => {
    let answer = (_: { mcp_app_panel: boolean }) => {}
    config.mockReturnValue(new Promise(resolve => { answer = resolve }))
    const openApp = vi.fn()
    const { result, store } = renderHookWithProviders(() => useMembersPageAppPanel({ slot: SLOT, hold: false, openApp, reveal: vi.fn() }))
    act(() => { store.dispatch(render(SLOT, 'tc_1')) })
    expect(result.current.appInPanel).toBe('pending')
    expect(openApp).not.toHaveBeenCalled()
    answer({ mcp_app_panel: true })
    await waitFor(() => expect(result.current.appInPanel).toBe(true))
    expect(openApp).toHaveBeenCalledTimes(1)
  })

  it('draws apps in the chat when the setting cannot be read', async () => {
    config.mockRejectedValue(new Error('down'))
    const { result } = renderHookWithProviders(() => useMembersPageAppPanel({ slot: SLOT, hold: false, openApp: vi.fn(), reveal: vi.fn() }))
    await waitFor(() => expect(result.current.appInPanel).toBe(false))
  })

  it('opens nothing while the setting is off, and only later apps once it goes on', async () => {
    config.mockResolvedValue({ mcp_app_panel: false })
    const openApp = vi.fn()
    const { result, store } = renderHookWithProviders(() => ({
      ...useMembersPageAppPanel({ slot: SLOT, hold: false, openApp, reveal: vi.fn() }), client: useQueryClient(),
    }))
    await waitFor(() => expect(result.current.client.getQueryData(['dashboardConfig'])).toEqual({ mcp_app_panel: false }))
    act(() => { store.dispatch(render(SLOT, 'tc_1')) })
    expect(result.current.appInPanel).toBe(false)
    expect(openApp).not.toHaveBeenCalled()
    act(() => { result.current.client.setQueryData(['dashboardConfig'], { mcp_app_panel: true }) })
    await waitFor(() => expect(result.current.appInPanel).toBe(true))
    act(() => { store.dispatch(render(SLOT, 'tc_2')) })
    expect(openApp.mock.calls.map(c => c[0])).toEqual(['tc_2'])
    // The chat reads the placement here, even for a row it never mounted.
    expect(['spool-tc_1', 'spool-tc_2'].map(isAppPlacedInline)).toEqual([true, false])
  })
})
