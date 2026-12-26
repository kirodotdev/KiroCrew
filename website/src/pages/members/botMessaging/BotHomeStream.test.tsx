/**
 * A Bot's home channel on its page: its messages under their authors, the status
 * line (the transcript link always, the Bot's status while it works or waits on
 * the reader), no read mark while covered, a 404 open keeps today's chat and any
 * other failure is said, and with the Feature Preview off nothing asks the home route.
 */
import { describe, it, expect, beforeEach, afterEach, onTestFinished, vi } from 'vitest'
import { render, screen, act, cleanup, fireEvent, within, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider, useQueryClient } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'

import { store } from '../../../store'
import { sseSlots } from '../../../store/dashboardSlice'
import { hydrateSlotMessages } from '../../../store/chatSlice'
import { api } from '../../../api/client'
import type { ReactNode } from 'react'

import { ApiError } from '../../../api/apiError'
import { PREVIEW_BOT_MESSAGING } from '../../../utils/previewFlags'
import { KILLING_ESCAPE_MS } from '../../../hooks/useStopEscapeHatch'
import { SOFT_STOP_DEBOUNCE_MS } from '../../chat/types'
import { botMessagingApi, type Conversation, type Msg } from './botMessagingApi'
import { BotHomeOpenFailed, BotHomeStream, TranscriptReadOnlyBar, WorkingTranscriptMenuRow, WorkingTranscriptOpener, transcriptSwitchShown, useBotHomeStream } from './BotHomeStream'
import { DropdownMenu, DropdownMenuContent } from '../../../components/ui/dropdown-menu'
import { botMessagingView, setBotMessagingDraft, useBotMessagingView, useOwnChatEndsOnBotSwitch } from './useBotMessaging'
import { __resetPaneDraftsForTests, mergePaneDraft, readPaneDraft, writePaneDraft } from '../../../utils/chatPaneDrafts'
import { isDraftKey } from '../../../lib/paneDraftMirror'

const HOME: Conversation = {
  id: 'home-momo', kind: 'channel', name: 'home-momo', homeOf: 'momo', members: ['owner', 'p-joe', 'momo'], unread: 0, listen: { momo: 'all' },
}
const ROOT: Msg = { id: 3, by: 'momo', ts: 1500, text: 'Fixed in PR 1.', reacts: {} }
const LATER: Msg = { id: 5, by: 'p-joe', ts: 1700, text: 'Bump the version?', reacts: {} }

const wrap = ({ children }: { children: ReactNode }) => (
  <Provider store={store}>
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  </Provider>
)
const IDLE = { kind: 'idle', label: 'Idle' }

beforeEach(() => {
  localStorage.setItem(PREVIEW_BOT_MESSAGING, '1')
  vi.spyOn(botMessagingApi, 'listUsers').mockResolvedValue({
    me: 'owner',
    users: { owner: { name: 'Owner', kind: 'person' }, 'p-joe': { name: 'Joe', kind: 'person' }, momo: { name: 'Momo', kind: 'bot' } },
  })
  vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([HOME])
  vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([ROOT, LATER])
  vi.spyOn(botMessagingApi, 'openHome').mockResolvedValue(HOME)
  vi.spyOn(botMessagingApi, 'markRead').mockResolvedValue()
  vi.spyOn(botMessagingApi, 'subscribe').mockReturnValue(() => {})
})

afterEach(() => {
  // Unmounted first: a view change reaching a mounted pane is an update outside act.
  cleanup()
  botMessagingView.setTranscript(null)
  setBotMessagingDraft('home-momo', '')
  botMessagingView.endVisit()
  __resetPaneDraftsForTests()
  localStorage.clear()
  vi.restoreAllMocks()
})

describe('Bot home stream', () => {
  it('shows the home channel\'s messages under their authors, and no status line while idle', async () => {
    render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={0} activity={IDLE} />, { wrapper: wrap })
    const stream = await screen.findByTestId('bot-messaging-messages')
    await within(stream).findByText('Bump the version?')
    // The name comes from the users read: wait for it, not only the messages.
    await within(stream).findByText('Joe')
    // No channel header of its own: the Bot page's header stays.
    expect(screen.queryByTestId('bot-messaging-conversation-header')).toBeNull()
    // Idle, the header's Working transcript switch is the one way in: no line here.
    expect(screen.queryByTestId('bot-home-status-line')).toBeNull()
    const post = vi.spyOn(botMessagingApi, 'postMessage').mockResolvedValue({ ...LATER, id: 9, by: 'owner', text: 'Yes' })
    const box = screen.getByTestId('bot-messaging-input')
    fireEvent.change(box, { target: { value: 'Yes', selectionStart: 3 } })
    await act(async () => { fireEvent.keyDown(box, { key: 'Enter' }) })
    expect(post).toHaveBeenCalledWith('home-momo', 'Yes')
    // The reads the send starts again settle before the test ends.
    await act(async () => { await new Promise(r => setTimeout(r, 0)) })
  })

  it('the reader\'s message font size reaches the home stream\'s rows and its draft', async () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ messageFontSize: 18 }))
    try {
      render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={0} activity={IDLE} />, { wrapper: wrap })
      const stream = await screen.findByTestId('bot-messaging-messages')
      await within(stream).findByText('Bump the version?')
      expect(screen.getByTestId('bot-home-stream').style.getPropertyValue('--mc-message-font-size')).toBe('18px')
      // The draft reads the same variable (message-font-size.css).
      expect(screen.getByTestId('bot-messaging-input').classList.contains('mc-message-font-text')).toBe(true)
    } finally {
      localStorage.removeItem('mc-chat-config')
    }
  })

  it.each(['send', 'create', 'broadcast'])('the reader\'s own pasted session_%s header stays their text, not a session byline', async (verb) => {
    const header = `[sent by session worker-1 via session_${verb}]`
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([ROOT, { id: 8, by: 'owner', ts: 1800, text: `${header}\n\nthe pasted body`, reacts: {} }])
    render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={0} activity={IDLE} />, { wrapper: wrap })
    const stream = await screen.findByTestId('bot-messaging-messages')
    await within(stream).findByText(/the pasted body/)
    expect(within(stream).getByText(header, { exact: false })).toBeInTheDocument()
    expect(within(stream).queryByText(/worker-1$/)).toBeNull()
  })

  it.each([['owner', 'the reader'], ['p-joe', 'a teammate']])('a pasted attachment marker from %s stays text, not an attachment card (%s)', async (by) => {
    const text = 'see below\n[attached_file 1] /work/report.txt\n[attached_dir 2] /work/out'
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([ROOT, { id: 8, by, ts: 1800, text, reacts: {} }])
    render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={0} activity={IDLE} />, { wrapper: wrap })
    const stream = await screen.findByTestId('bot-messaging-messages')
    await within(stream).findByText(/see below/)
    expect(stream.textContent).toContain('[attached_file 1] /work/report.txt')
    expect(stream.textContent).toContain('[attached_dir 2] /work/out')
  })

  it.each([['owner'], ['p-joe']])('a typed <mcwidget> or <tool_use> from %s stays the text it was, never a widget', async (by) => {
    const text = 'Can you build an <mcwidget title="x"> for the dashboard? It should list open PRs\nand why does <tool_use> show up?'
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([ROOT, { id: 8, by, ts: 1800, text, reacts: {} }])
    render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={0} activity={IDLE} />, { wrapper: wrap })
    const stream = await screen.findByTestId('bot-messaging-messages')
    await within(stream).findByText(/Can you build an/)
    expect(stream.textContent).toContain('<mcwidget title="x"> for the dashboard? It should list open PRs')
    expect(stream.textContent).toContain('why does <tool_use> show up?')
    expect(stream.querySelector('iframe')).toBeNull()
  })

  it('a Bot post\'s [OPTIONS:] line stays readable: its choices show, since no composer here answers them', async () => {
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([{ id: 3, by: 'momo', ts: 1500, text: 'Which release?\n[OPTIONS: Stable | Beta]', reacts: {} }, LATER])
    render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={0} activity={IDLE} />, { wrapper: wrap })
    const stream = await screen.findByTestId('bot-messaging-messages')
    await within(stream).findByText(/Which release\?/)
    expect(stream.textContent).toContain('Stable')
    expect(stream.textContent).toContain('Beta')
  })

  it('draws no system row, so no "created #home-momo"', async () => {
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([
      { id: 1, by: 'system', ts: 1000, text: 'created', reacts: {}, system: true, event: { type: 'channel.created', by: 'momo' } },
      ROOT, LATER,
    ])
    render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={0} activity={IDLE} />, { wrapper: wrap })
    const stream = await screen.findByTestId('bot-messaging-messages')
    await within(stream).findByText('Bump the version?')
    expect(screen.queryByTestId('bot-messaging-system')).toBeNull()
    expect(stream.textContent).not.toContain('home-momo')
  })

  it('shows the live status line while the Bot works, and it opens the transcript', async () => {
    // The Bot's own chat runs the turn, so its Stop is offered.
    act(() => { store.dispatch(sseSlots([{ key: 'member-momo', title: 'momo', messages: 1, running: true, mode: 'member' }] as never)) })
    render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={0} activity={{ kind: 'tool', label: 'Running tests' }} />, { wrapper: wrap })
    await screen.findByText('Bump the version?')
    const line = await screen.findByTestId('bot-home-status-line')
    expect(line.dataset.working).toBe('true')
    expect(line.textContent).toContain('Running tests')
    // The armed square carries a visible word, not an icon alone.
    expect(within(line).getByTestId('bot-home-stop-label')).toHaveTextContent('Stop')
    // The Bot's own turn can be stopped from here with the chat composer's own
    // Stop control and press (soft first).
    const stopCall = vi.spyOn(api, 'stopChatSlot').mockResolvedValue({ ok: true } as never)
    await act(async () => { fireEvent.click(within(within(line).getByTestId('bot-home-stop')).getByTestId('stop-button-armed')) })
    await waitFor(() => expect(stopCall).toHaveBeenCalledWith('member-momo'))
    expect(within(line).queryByTestId('bot-home-status-transcript')).toBeNull()
    act(() => { store.dispatch(sseSlots([] as never)) })
  })

  it('Stop, leave, come back, Stop again: the second press is another soft stop, never a surprise force', async () => {
    act(() => { store.dispatch(sseSlots([{ key: 'member-momo', title: 'momo', messages: 1, running: true, mode: 'member' }] as never)) })
    const soft = vi.spyOn(api, 'stopChatSlot').mockResolvedValue({ ok: true } as never)
    const force = vi.spyOn(api, 'stopChatSlotForce').mockResolvedValue({ ok: true } as never)
    const press = async () => {
      const line = await screen.findByTestId('bot-home-status-line')
      await act(async () => { fireEvent.click(within(within(line).getByTestId('bot-home-stop')).getByTestId('stop-button-armed')) })
    }
    // requestStop's soft-stop debounce reads the clock: pin it, then move it.
    vi.useFakeTimers({ toFake: ['Date'] })
    onTestFinished(() => { vi.useRealTimers() })
    vi.setSystemTime(Date.UTC(2026, 11, 23, 12, 0, 0))
    const first = render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={0} activity={{ kind: 'tool', label: 'Running tests' }} />, { wrapper: wrap })
    await press()
    await waitFor(() => expect(soft).toHaveBeenCalledTimes(1))
    first.unmount()
    // Past the debounce (SOFT_STOP_DEBOUNCE_MS), which would swallow the press.
    vi.setSystemTime(Date.UTC(2026, 11, 23, 12, 0, 0) + SOFT_STOP_DEBOUNCE_MS + 50)
    render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={0} activity={{ kind: 'tool', label: 'Running tests' }} />, { wrapper: wrap })
    await press()
    await waitFor(() => expect(soft).toHaveBeenCalledTimes(2))
    expect(force).not.toHaveBeenCalled()
    act(() => { store.dispatch(sseSlots([] as never)) })
  })

  it('a failed read\'s notice starts below the floating header, and the rows stop paying for it', async () => {
    vi.spyOn(botMessagingApi, 'listMessages').mockRejectedValue(new Error('gateway down'))
    render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={40} activity={IDLE} />, { wrapper: wrap })
    await screen.findByTestId('bot-messaging-read-error')
    expect(screen.getByTestId('bot-messaging-notices').style.paddingTop).toBe('40px')
    expect(screen.getByTestId('bot-messaging-messages').style.paddingTop).toBe('12px')
  })

  it('with no notice the rows clear the floating header', async () => {
    render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={40} activity={IDLE} />, { wrapper: wrap })
    await screen.findByText('Bump the version?')
    expect(screen.getByTestId('bot-messaging-notices').style.paddingTop).toBe('')
    expect(screen.getByTestId('bot-messaging-messages').style.paddingTop).toBe('52px')
  })

  it('a force stop that stalls gives the button back as Force reset, as the composer does', async () => {
    act(() => { store.dispatch(sseSlots([{ key: 'member-momo', title: 'momo', messages: 1, running: true, mode: 'member' }] as never)) })
    render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={0} activity={{ kind: 'tool', label: 'Running tests' }} />, { wrapper: wrap })
    const line = await screen.findByTestId('bot-home-status-line')
    vi.useFakeTimers()
    try {
      act(() => { store.dispatch(sseSlots([{ key: 'member-momo', title: 'momo', messages: 1, running: true, mode: 'member', stop_state: 'killing' }] as never)) })
      expect(within(line).getByTestId('stop-button-killing')).toBeTruthy()
      act(() => { vi.advanceTimersByTime(KILLING_ESCAPE_MS) })
      expect(within(line).getByTestId('stop-button-escape-hatch')).toBeTruthy()
    } finally {
      vi.useRealTimers()
    }
    act(() => { store.dispatch(sseSlots([] as never)) })
  })

  it('says when the Bot waits on the reader, and leads to the transcript where the card is', async () => {
    render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={0} activity={{ kind: 'tool', label: 'Running tests' }} needsYou />, { wrapper: wrap })
    await screen.findByText('Bump the version?')
    const line = screen.getByTestId('bot-home-status-line')
    expect(within(line).getByTestId('bot-home-needs-you')).toBeTruthy()
    expect(line.textContent).not.toContain('Running tests')
    // Working, but not in the Bot's own chat (a wake in another session): no Stop here.
    expect(within(line).queryByTestId('bot-home-stop')).toBeNull()
  })

  it('its Waiting for your answer opens the transcript at the cards', async () => {
    render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={0} activity={IDLE} needsYou />, { wrapper: wrap })
    await screen.findByText('Bump the version?')
    const { result } = renderHook(() => useBotHomeStream('momo'), { wrapper: wrap })
    await waitFor(() => expect(result.current.channel).toBe('home-momo'))
    await act(async () => { fireEvent.click(screen.getByTestId('bot-home-needs-you')) })
    expect(result.current.transcript).toBe(true)
  })

  it('the transcript footer carries the home composer: it says where a reply goes and posts it to the home channel', async () => {
    const post = vi.spyOn(botMessagingApi, 'postMessage').mockResolvedValue({ ...LATER, id: 9, by: 'owner', text: 'Thanks' })
    render(<TranscriptReadOnlyBar bot="momo" channelId="home-momo" />, { wrapper: wrap })
    const bar = screen.getByTestId('bot-home-transcript-bar')
    // The name comes from the users read: wait for it.
    await waitFor(() => expect(within(bar).getByTestId('bot-home-transcript-reply-to')).toHaveTextContent("Replies go to Momo's messages."))
    const box = await within(bar).findByTestId('bot-messaging-input')
    fireEvent.change(box, { target: { value: 'Thanks', selectionStart: 6 } })
    await act(async () => { fireEvent.keyDown(box, { key: 'Enter' }) })
    expect(post).toHaveBeenCalledWith('home-momo', 'Thanks')
    await act(async () => { await new Promise(r => setTimeout(r, 0)) })
  })

  it('the transcript footer\'s composer shares the home channel\'s draft', async () => {
    setBotMessagingDraft('home-momo', 'half a reply')
    render(<TranscriptReadOnlyBar bot="momo" channelId="home-momo" />, { wrapper: wrap })
    expect(await screen.findByTestId('bot-messaging-input')).toHaveValue('half a reply')
  })

  it('the switch as a linked-channel menu row carries the same tooltip', async () => {
    render(
      <DropdownMenu defaultOpen>
        <DropdownMenuContent><WorkingTranscriptMenuRow bot="momo" /></DropdownMenuContent>
      </DropdownMenu>,
      { wrapper: wrap },
    )
    const row = await screen.findByTestId('bot-home-transcript-menu-row')
    await waitFor(() => expect(row).toHaveAttribute('title', "Working transcript: Momo's own chat, with every step it takes"))
    act(() => { botMessagingView.setTranscript('momo') })
    expect(screen.getByTestId('bot-home-transcript-menu-row')).toHaveAttribute('title', 'Back to messages: the conversation everyone here posts in')
  })

  it('the header switch says what each view shows in its tooltip', async () => {
    render(<WorkingTranscriptOpener bot="momo" inBar={false} />, { wrapper: wrap })
    const toggle = screen.getByTestId('bot-home-transcript-toggle')
    await waitFor(() => expect(toggle).toHaveAttribute('title', "Working transcript: Momo's own chat, with every step it takes"))
    act(() => { botMessagingView.setTranscript('momo') })
    expect(toggle).toHaveAttribute('title', 'Back to messages: the conversation everyone here posts in')
  })

  it('the transcript footer, opened to answer, focuses the first answer card control', async () => {
    render(
      <>
        <div data-answer-cards="approval"><button type="button">Allow once</button></div>
        <TranscriptReadOnlyBar bot="momo" channelId="home-momo" />
      </>,
      { wrapper: wrap },
    )
    await act(async () => { botMessagingView.answerInTranscript('momo') })
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Allow once' })))
  })

  it('the answer jump leaves the reader typing in the reply box where they are', async () => {
    render(
      <>
        <div data-answer-cards="approval"><button type="button">Allow once</button></div>
        <TranscriptReadOnlyBar bot="momo" channelId="home-momo" />
      </>,
      { wrapper: wrap },
    )
    const box = await screen.findByTestId('bot-messaging-input')
    act(() => { box.focus() })
    await act(async () => { botMessagingView.answerInTranscript('momo') })
    // A few frames: the jump would have landed on the card by now.
    for (let i = 0; i < 3; i++) await act(async () => { await new Promise(r => requestAnimationFrame(() => r(null))) })
    expect(document.activeElement).toBe(box)
  })

  it('the answer jump stays in its own pane: another session\'s question card is never focused', async () => {
    render(
      <>
        <div data-pane-slot="dashboard_worker-1"><div data-answer-cards="question"><button type="button">Other session</button></div></div>
        <div data-pane-slot="member-momo">
          <div data-answer-cards="approval"><button type="button">Allow once</button></div>
          <TranscriptReadOnlyBar bot="momo" channelId="home-momo" />
        </div>
      </>,
      { wrapper: wrap },
    )
    await act(async () => { botMessagingView.answerInTranscript('momo') })
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Allow once' })))
  })

  it('skips a notice\'s Dismiss and a card still fading in, and lands on the card once it settles', async () => {
    const view = render(
      <>
        <div data-answer-cards="question"><div role="status"><button type="button">Dismiss</button></div></div>
        <div data-answer-cards="approval"><div data-testid="motion" data-settling=""><button type="button">Allow once</button></div></div>
        <TranscriptReadOnlyBar bot="momo" channelId="home-momo" />
      </>,
      { wrapper: wrap },
    )
    await act(async () => { botMessagingView.answerInTranscript('momo') })
    // Held by its fade: not focused, and the jump keeps trying.
    await act(async () => { await new Promise(r => requestAnimationFrame(() => r(null))) })
    expect(document.activeElement).not.toBe(screen.getByRole('button', { name: 'Dismiss' }))
    expect(document.activeElement).not.toBe(screen.getByRole('button', { name: 'Allow once' }))
    // Settled: the next frame lands on it.
    act(() => { view.getByTestId('motion').removeAttribute('data-settling') })
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Allow once' })))
  })

  it('marks nothing read while something covers the page', async () => {
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([{ ...ROOT, unread: false }, { ...LATER, unread: true }])
    const { rerender } = render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={0} activity={IDLE} covered />, { wrapper: wrap })
    await screen.findByText('Bump the version?')
    await act(async () => { await new Promise(r => setTimeout(r, 0)) })
    expect(botMessagingApi.markRead).not.toHaveBeenCalled()
    rerender(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={0} activity={IDLE} />)
    await waitFor(() => expect(botMessagingApi.markRead).toHaveBeenCalledWith('home-momo', 5))
  })

  it('keeps today\'s chat on a gateway with no home channels', async () => {
    vi.spyOn(botMessagingApi, 'openHome').mockRejectedValue(new ApiError(404, 'not found', ''))
    const { result } = renderHook(() => useBotHomeStream('momo'), { wrapper: wrap })
    await waitFor(() => expect(result.current.pending).toBe(false))
    expect(result.current).toMatchObject({ channel: null, pending: false, transcript: false, error: null })
  })

  /** One client for the whole test, so a remount reads the same cache (a reopen). */
  const sharedWrap = () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return ({ children }: { children: ReactNode }) => (
      <Provider store={store}><QueryClientProvider client={qc}><MemoryRouter>{children}</MemoryRouter></QueryClientProvider></Provider>
    )
  }

  it('once its chat stood in, a Retry that opens the channel only says it is ready: Open swaps', async () => {
    const open = vi.spyOn(botMessagingApi, 'openHome').mockRejectedValueOnce(new ApiError(503, 'starting', ''))
    const { result } = renderHook(() => useBotHomeStream('momo'), { wrapper: wrap })
    await waitFor(() => expect(result.current.error).not.toBeNull())
    expect(result.current.channel).toBeNull()
    await act(async () => { result.current.retry() })
    await waitFor(() => expect(result.current.ready).toBe(true))
    expect(result.current).toMatchObject({ channel: null, error: null })
    expect(open).toHaveBeenCalledTimes(2)
    act(() => { botMessagingView.openHome('momo') })
    expect(result.current).toMatchObject({ channel: 'home-momo', ready: false })
  })

  it('an automatic refetch that opens the channel does not swap the chat either', async () => {
    vi.spyOn(botMessagingApi, 'openHome').mockRejectedValueOnce(new ApiError(503, 'starting', ''))
    const w = sharedWrap()
    const { result } = renderHook(() => ({ home: useBotHomeStream('momo'), qc: useQueryClient() }), { wrapper: w })
    await waitFor(() => expect(result.current.home.error).not.toBeNull())
    await act(async () => { await result.current.qc.refetchQueries() })
    await waitFor(() => expect(result.current.home.ready).toBe(true))
    expect(result.current.home.channel).toBeNull()
  })

  it('reopening the Bot in the same visit keeps its chat until Open, and the next visit opens the channel', async () => {
    vi.spyOn(botMessagingApi, 'openHome').mockRejectedValueOnce(new ApiError(503, 'starting', ''))
    const w = sharedWrap()
    const first = renderHook(() => useBotHomeStream('momo'), { wrapper: w })
    await waitFor(() => expect(first.result.current.error).not.toBeNull())
    first.unmount()
    // Back on the Bot: the errored open is read again, and succeeds.
    const again = renderHook(() => useBotHomeStream('momo'), { wrapper: w })
    await waitFor(() => expect(again.result.current.ready).toBe(true))
    expect(again.result.current.channel).toBeNull()
    again.unmount()
    act(() => { botMessagingView.endVisit() })
    const next = renderHook(() => useBotHomeStream('momo'), { wrapper: w })
    await waitFor(() => expect(next.result.current.channel).toBe('home-momo'))
  })

  it('Open shows the channel even when the Bot\'s transcript was left selected', async () => {
    vi.spyOn(botMessagingApi, 'openHome').mockRejectedValueOnce(new ApiError(503, 'starting', ''))
    act(() => { botMessagingView.setTranscript('momo') })
    const { result } = renderHook(() => useBotHomeStream('momo'), { wrapper: wrap })
    await waitFor(() => expect(result.current.error).not.toBeNull())
    await act(async () => { result.current.retry() })
    await waitFor(() => expect(result.current.ready).toBe(true))
    act(() => { botMessagingView.openHome('momo') })
    expect(result.current).toMatchObject({ channel: 'home-momo', transcript: false })
  })

  it('Open after a failed open shows the channel even when a click had shown the Bot\'s own chat', async () => {
    vi.spyOn(botMessagingApi, 'openHome').mockRejectedValueOnce(new ApiError(503, 'starting', ''))
    renderHook(() => useOwnChatEndsOnBotSwitch('momo'))
    const { result } = renderHook(() => useBotHomeStream('momo'), { wrapper: wrap })
    await waitFor(() => expect(result.current.error).not.toBeNull())
    act(() => { botMessagingView.showOwnChat('momo') })
    await act(async () => { result.current.retry() })
    await waitFor(() => expect(result.current.ready).toBe(true))
    act(() => { botMessagingView.openHome('momo') })
    expect(result.current).toMatchObject({ channel: 'home-momo', ownChat: false })
  })

  it('Answer from the own chat opens the transcript at the cards and ends the own chat', async () => {
    const { result } = renderHook(() => useBotHomeStream('momo'), { wrapper: wrap })
    await waitFor(() => expect(result.current.channel).toBe('home-momo'))
    act(() => { botMessagingView.showOwnChat('momo', true) })
    act(() => { botMessagingView.answerInTranscript('momo') })
    expect(result.current).toMatchObject({ channel: 'home-momo', ownChat: false, transcript: true })
  })

  it('own chat, then the Working transcript, then off again: back to the channel, not the own chat', async () => {
    const { result } = renderHook(() => useBotHomeStream('momo'), { wrapper: wrap })
    await waitFor(() => expect(result.current.channel).toBe('home-momo'))
    act(() => { botMessagingView.showOwnChat('momo', true) })
    act(() => { botMessagingView.setTranscript('momo') })
    act(() => { botMessagingView.setTranscript(null) })
    expect(result.current).toMatchObject({ channel: 'home-momo', ownChat: false, transcript: false })
  })

  it('a refetch of the home channel keeps the own chat; leaving the page (or a reload) ends it', async () => {
    const w = sharedWrap()
    const { result } = renderHook(() => ({ home: useBotHomeStream('momo'), qc: useQueryClient() }), { wrapper: w })
    await waitFor(() => expect(result.current.home.channel).toBe('home-momo'))
    act(() => { botMessagingView.showOwnChat('momo', true) })
    await act(async () => { await result.current.qc.refetchQueries() })
    expect(result.current.home).toMatchObject({ channel: null, ownChat: true })
    act(() => { botMessagingView.endVisit() })
    expect(result.current.home).toMatchObject({ channel: 'home-momo', ownChat: false })
  })

  it('a click while the fallback chat stands in leaves the fallback as it is; Open then shows the channel', async () => {
    vi.spyOn(botMessagingApi, 'openHome').mockRejectedValueOnce(new ApiError(503, 'starting', ''))
    const { result } = renderHook(() => useBotHomeStream('momo'), { wrapper: wrap })
    await waitFor(() => expect(result.current.error).not.toBeNull())
    act(() => { botMessagingView.showOwnChat('momo', true) })
    expect(result.current).toMatchObject({ channel: null, ownChat: false })
    expect(result.current.error).not.toBeNull()
  })

  it('a team inbox answer shows the Bot\'s own chat at once, while the channel still opens', async () => {
    let open: (c: Conversation) => void = () => {}
    vi.spyOn(botMessagingApi, 'openHome').mockImplementation(() => new Promise(r => { open = r }))
    act(() => { botMessagingView.showOwnChat('momo', true) })
    const { result } = renderHook(() => useBotHomeStream('momo'), { wrapper: wrap })
    expect(result.current).toMatchObject({ channel: null, pending: false, ownChat: true })
    await act(async () => { open(HOME) })
    expect(result.current).toMatchObject({ channel: null, ownChat: true })
    act(() => { botMessagingView.backToMessages() })
    expect(result.current).toMatchObject({ channel: 'home-momo', ownChat: false })
  })

  it('leaving the page ends a Working transcript, so the next visit opens the channel', async () => {
    const { result } = renderHook(() => useBotHomeStream('momo'), { wrapper: wrap })
    await waitFor(() => expect(result.current.channel).toBe('home-momo'))
    act(() => { botMessagingView.answerInTranscript('momo') })
    expect(result.current.transcript).toBe(true)
    act(() => { botMessagingView.endVisit() })
    expect(result.current.transcript).toBe(false)
    expect(renderHook(() => useBotMessagingView()).result.current).toMatchObject({ transcript: null, answer: false })
  })

  it('the header\'s chip menu holds the Working transcript row over the Bot\'s own chat too', () => {
    expect(transcriptSwitchShown({ channel: null, ownChat: true })).toBe(true)
    expect(transcriptSwitchShown({ channel: 'home-momo', ownChat: false })).toBe(true)
    expect(transcriptSwitchShown({ channel: null, ownChat: false })).toBe(false)
  })

  it('puts New messages below in its own row above the composer, never over the rows', async () => {
    render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={0} activity={IDLE} />, { wrapper: wrap })
    const pane = await screen.findByTestId('bot-messaging-messages')
    await within(pane).findByText('Bump the version?')
    // jsdom lays nothing out: make the pane read as scrolled up.
    Object.defineProperty(pane, 'scrollHeight', { configurable: true, value: 1000 })
    Object.defineProperty(pane, 'clientHeight', { configurable: true, value: 200 })
    act(() => { fireEvent.scroll(pane) })
    const pill = await screen.findByTestId('bot-messaging-new-below')
    expect(screen.getByTestId('bot-home-composer-column')).toContainElement(pill)
    expect(pane).not.toContainElement(pill)
  })

  it('the reader\'s draft click shows the Bot\'s own chat; Back returns to the channel with both drafts kept', async () => {
    const { result } = renderHook(() => useBotHomeStream('momo'), { wrapper: wrap })
    await waitFor(() => expect(result.current.channel).toBe('home-momo'))
    setBotMessagingDraft('home-momo', 'channel draft')
    writePaneDraft('member-momo', { text: 'private draft', files: [], pastes: [] })
    act(() => { botMessagingView.showOwnChat('momo', true) })
    expect(result.current).toMatchObject({ channel: null, ownChat: true, transcript: false })
    act(() => { botMessagingView.backToMessages() })
    expect(result.current).toMatchObject({ channel: 'home-momo', ownChat: false })
    expect(readPaneDraft('member-momo').text).toBe('private draft')
  })

  it('a draft that was already there, or one a background recovery adds, never switches the view', async () => {
    writePaneDraft('member-momo', { text: 'old draft', files: [], pastes: [] })
    const { result } = renderHook(() => useBotHomeStream('momo'), { wrapper: wrap })
    await waitFor(() => expect(result.current.channel).toBe('home-momo'))
    act(() => { mergePaneDraft('member-momo', 'a refused send, put back', []) })
    expect(result.current).toMatchObject({ channel: 'home-momo', ownChat: false })
  })

  it('moving to another Bot ends the own-chat view; arriving at one keeps it', () => {
    act(() => { botMessagingView.showOwnChat('momo', true) })
    const page = renderHook(({ slug }) => { useOwnChatEndsOnBotSwitch(slug); return useBotMessagingView().ownChat }, { initialProps: { slug: undefined as string | undefined } })
    // Arriving at momo (a team inbox answer opens it): the view stays.
    page.rerender({ slug: 'momo' })
    expect(page.result.current).toBe('momo')
    page.rerender({ slug: 'other' })
    expect(page.result.current).toBeNull()
  })

  it('the Working transcript switch takes the own chat\'s place', async () => {
    const { result } = renderHook(() => useBotHomeStream('momo'), { wrapper: wrap })
    await waitFor(() => expect(result.current.channel).toBe('home-momo'))
    act(() => { botMessagingView.showOwnChat('momo', true) })
    act(() => { botMessagingView.setTranscript('momo') })
    expect(result.current).toMatchObject({ channel: 'home-momo', ownChat: false, transcript: true })
  })

  it('says the channel is ready with Open, which leaves the Bot chat\'s parked draft where it is', async () => {
    writePaneDraft('member-momo', { text: 'half typed', files: [], pastes: [] })
    render(<BotHomeOpenFailed bot="momo" error={null} ready onRetry={vi.fn()} />, { wrapper: wrap })
    const line = screen.getByTestId('bot-home-ready')
    await waitFor(() => expect(line).toHaveTextContent("Momo's messages are ready."))
    const open = vi.spyOn(botMessagingView, 'openHome')
    fireEvent.click(within(line).getByTestId('bot-home-ready-open'))
    expect(open).toHaveBeenCalledWith('momo')
    expect(readPaneDraft('member-momo').text).toBe('half typed')
  })

  it('bot messaging not running (a preview turned on since the start) keeps the Bot\'s chat, with no Retry, as on a gateway without home channels', async () => {
    vi.spyOn(botMessagingApi, 'openHome').mockRejectedValue(new ApiError(503, 'bot messaging is not running; restart applies it', ''))
    const { result } = renderHook(() => useBotHomeStream('momo'), { wrapper: wrap })
    await waitFor(() => expect(result.current.pending).toBe(false))
    expect(result.current).toMatchObject({ channel: null, error: null, ready: false, transcript: false })
  })

  it('a failure that can pass (still starting) keeps Retry', async () => {
    vi.spyOn(botMessagingApi, 'openHome').mockRejectedValue(new ApiError(503, 'bot messaging is starting', ''))
    const { result } = renderHook(() => useBotHomeStream('momo'), { wrapper: wrap })
    await waitFor(() => expect(result.current.error).not.toBeNull())
  })

  it('a failed open says so in one sentence, with Retry, and no reason on screen', async () => {
    const onRetry = vi.fn()
    render(<BotHomeOpenFailed bot="momo" error={new ApiError(503, 'bot messaging host is not running', '')} ready={false} onRetry={onRetry} />, { wrapper: wrap })
    const notice = screen.getByTestId('bot-home-open-failed')
    await waitFor(() => expect(notice.textContent).toContain("Couldn't open Momo's messages. Showing its working transcript instead."))
    expect(notice.textContent).not.toContain('not running')
    // Retry alone: no Ask the agent, which would leave the page.
    expect(notice.textContent).not.toContain('Ask the agent')
    fireEvent.click(within(notice).getByTestId('bot-home-open-retry'))
    expect(onRetry).toHaveBeenCalledTimes(1)
  })

  /** The Bot's chat as the slot list reads it: idle, last spoke at *spoke* (ms). */
  const botChat = (slot: string, spoke: number | null, running = false) => act(() => {
    store.dispatch(sseSlots([{ key: slot, title: 'momo', messages: 2, running, mode: 'member', ...(spoke === null ? {} : { last_agent_ts: new Date(spoke).toISOString() }) }] as never))
  })
  const UNANSWERED = "Momo hasn't replied here. See the working transcript."

  it('an unanswered post, a Bot turn finished since, the Bot idle: one line, and its link opens the transcript', async () => {
    botChat('member-momo', LATER.ts + 100)
    render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={0} activity={IDLE} />, { wrapper: wrap })
    const cue = await screen.findByTestId('bot-home-unanswered')
    expect(cue).toHaveTextContent(UNANSWERED)
    expect(screen.getAllByTestId('bot-home-unanswered')).toHaveLength(1)
    const open = vi.spyOn(botMessagingView, 'setTranscript')
    fireEvent.click(within(cue).getByTestId('bot-home-unanswered-open'))
    expect(open).toHaveBeenCalledWith('momo')
    act(() => { store.dispatch(sseSlots([] as never)) })
  })

  it('says nothing when no Bot turn ran after the post', async () => {
    botChat('member-momo', LATER.ts - 100)
    render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={0} activity={IDLE} />, { wrapper: wrap })
    await within(await screen.findByTestId('bot-messaging-messages')).findByText('Bump the version?')
    expect(screen.queryByTestId('bot-home-unanswered')).toBeNull()
    act(() => { store.dispatch(sseSlots([] as never)) })
  })

  it('says nothing while the Bot works', async () => {
    botChat('member-momo', LATER.ts + 100, true)
    render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={0} activity={{ kind: 'working', label: 'Working' }} />, { wrapper: wrap })
    await within(await screen.findByTestId('bot-messaging-messages')).findByText('Bump the version?')
    expect(screen.queryByTestId('bot-home-unanswered')).toBeNull()
    act(() => { store.dispatch(sseSlots([] as never)) })
  })

  it('a turn of the Bot\'s own chat: the status line links to its live steps in the transcript', async () => {
    botChat('member-momo', null, true)
    render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={0} activity={{ kind: 'working', label: 'Working' }} />, { wrapper: wrap })
    const line = await screen.findByTestId('bot-home-status-line')
    const link = within(line).getByTestId('bot-home-working-open')
    expect(link).toHaveTextContent('See the live steps')
    const open = vi.spyOn(botMessagingView, 'setTranscript')
    fireEvent.click(link)
    expect(open).toHaveBeenCalledWith('momo')
    act(() => { store.dispatch(sseSlots([] as never)) })
  })

  it('a wake or a worker in another session is no turn in the working transcript: no live-steps link', async () => {
    botChat('member-momo', null, false)
    render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={0} activity={{ kind: 'working', label: 'Working' }} />, { wrapper: wrap })
    const line = await screen.findByTestId('bot-home-status-line')
    expect(line.textContent).toContain('Working')
    expect(within(line).queryByTestId('bot-home-working-open')).toBeNull()
    act(() => { store.dispatch(sseSlots([] as never)) })
  })

  it('no live-steps link while the Bot\'s turn is stopping', async () => {
    botChat('member-momo', null, true)
    render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={0} activity={{ kind: 'stopping', label: 'Stopping' }} />, { wrapper: wrap })
    const line = await screen.findByTestId('bot-home-status-line')
    expect(within(line).queryByTestId('bot-home-working-open')).toBeNull()
    act(() => { store.dispatch(sseSlots([] as never)) })
  })

  it('says nothing once the Bot posted after the person', async () => {
    botChat('member-momo', LATER.ts + 100)
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([LATER, { ...ROOT, id: 7, ts: 1800, text: 'Bumped.' }])
    render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={0} activity={IDLE} />, { wrapper: wrap })
    await within(await screen.findByTestId('bot-messaging-messages')).findByText('Bumped.')
    expect(screen.queryByTestId('bot-home-unanswered')).toBeNull()
    act(() => { store.dispatch(sseSlots([] as never)) })
  })

  const WORKING = { kind: 'working', label: 'Working' }
  const slots = (rows: { key: string; running: boolean }[]) => act(() => {
    store.dispatch(sseSlots(rows.map(r => ({ key: r.key, title: 'momo', messages: 2, running: r.running, mode: 'member' })) as never))
  })
  const stream = (slotKey: string, activity: { kind: string; label: string }) => <BotHomeStream bot="momo" slotKey={slotKey} channelId="home-momo" topInset={0} activity={activity} />

  it('another session of the Bot ending is no turn in its chat: no line', async () => {
    slots([{ key: 'member-momo', running: false }])
    const view = render(stream('member-momo', WORKING), { wrapper: wrap })
    await within(await screen.findByTestId('bot-messaging-messages')).findByText('Bump the version?')
    view.rerender(stream('member-momo', IDLE))
    await act(async () => {})
    expect(screen.queryByTestId('bot-home-unanswered')).toBeNull()
    act(() => { store.dispatch(sseSlots([] as never)) })
  })

  it('its own chat ending while another session still runs: the line waits until all is idle', async () => {
    slots([{ key: 'member-momo', running: true }])
    const view = render(stream('member-momo', WORKING), { wrapper: wrap })
    await within(await screen.findByTestId('bot-messaging-messages')).findByText('Bump the version?')
    slots([{ key: 'member-momo', running: false }])
    view.rerender(stream('member-momo', WORKING))
    expect(screen.queryByTestId('bot-home-unanswered')).toBeNull()
    view.rerender(stream('member-momo', IDLE))
    expect(await screen.findByTestId('bot-home-unanswered')).toHaveTextContent(UNANSWERED)
    act(() => { store.dispatch(sseSlots([] as never)) })
  })

  it('a post made mid-turn: the line shows once that turn ends', async () => {
    slots([{ key: 'member-momo', running: true }])
    const view = render(stream('member-momo', IDLE), { wrapper: wrap })
    await within(await screen.findByTestId('bot-messaging-messages')).findByText('Bump the version?')
    expect(screen.queryByTestId('bot-home-unanswered')).toBeNull()
    slots([{ key: 'member-momo', running: false }])
    view.rerender(stream('member-momo', IDLE))
    expect(await screen.findByTestId('bot-home-unanswered')).toHaveTextContent(UNANSWERED)
    act(() => { store.dispatch(sseSlots([] as never)) })
  })

  it('switching to another Bot\'s page while one runs carries no ended turn over', async () => {
    slots([{ key: 'member-momo', running: true }, { key: 'member-other', running: false }])
    const view = render(stream('member-momo', IDLE), { wrapper: wrap })
    await within(await screen.findByTestId('bot-messaging-messages')).findByText('Bump the version?')
    // The same stream now shows another Bot's chat, which never ran.
    view.rerender(stream('member-other', IDLE))
    await act(async () => {})
    expect(screen.queryByTestId('bot-home-unanswered')).toBeNull()
    act(() => { store.dispatch(sseSlots([] as never)) })
  })

  it('an answer to a different question in the Bot\'s own chat never changes the line\'s words or where it leads', async () => {
    // Joe asked in the home channel; separately the owner asked the Bot
    // something else in its own chat, and it answered there.
    act(() => { store.dispatch(hydrateSlotMessages({ slot: 'member-momo-direct', messages: [
      { role: 'user', content: 'What is on my calendar?', ts: new Date(1750).toISOString() },
      { role: 'assistant', content: 'Two meetings.', ts: new Date(1800).toISOString(), meta: { mid: 'm-2' } },
    ] as never, hasMore: false })) })
    botChat('member-momo-direct', 1800)
    render(<BotHomeStream bot="momo" slotKey="member-momo-direct" channelId="home-momo" topInset={0} activity={IDLE} />, { wrapper: wrap })
    const cue = await screen.findByTestId('bot-home-unanswered')
    expect(cue).toHaveTextContent(UNANSWERED)
    expect(cue.textContent).not.toContain('Two meetings')
    const open = vi.spyOn(botMessagingView, 'setTranscript')
    const answer = vi.spyOn(botMessagingView, 'answerInTranscript')
    fireEvent.click(within(cue).getByTestId('bot-home-unanswered-open'))
    // The transcript opens at its end: no message is named as the reply.
    expect(open).toHaveBeenCalledWith('momo')
    expect(answer).not.toHaveBeenCalled()
    act(() => { store.dispatch(sseSlots([] as never)) })
  })

  const homeBox = async () => {
    render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={0} activity={IDLE} />, { wrapper: wrap })
    const box = await screen.findByTestId('bot-messaging-input') as HTMLTextAreaElement
    await within(await screen.findByTestId('bot-messaging-messages')).findByText('Bump the version?')
    return box
  }

  it('posts a home message as typed: an indented first line keeps its indentation', async () => {
    const post = vi.spyOn(botMessagingApi, 'postMessage').mockResolvedValue({ ...LATER, id: 9, by: 'owner', text: 'x' })
    const box = await homeBox()
    const code = '    const x = 1\n    const y = 2'
    fireEvent.change(box, { target: { value: code, selectionStart: code.length } })
    await act(async () => { fireEvent.keyDown(box, { key: 'Enter' }) })
    expect(post).toHaveBeenCalledWith('home-momo', code)
    await act(async () => { await new Promise(r => setTimeout(r, 0)) })
  })

  it('posts nothing for a blank message', async () => {
    const post = vi.spyOn(botMessagingApi, 'postMessage').mockResolvedValue({ ...LATER, id: 9, by: 'owner', text: 'x' })
    const box = await homeBox()
    fireEvent.change(box, { target: { value: '   \n ', selectionStart: 5 } })
    await act(async () => { fireEvent.keyDown(box, { key: 'Enter' }) })
    expect(post).not.toHaveBeenCalled()
  })

  it('the home stream takes nothing from the Bot chat\'s parked draft', async () => {
    writePaneDraft('member-momo', { text: 'for the Bot alone', files: [], pastes: [] })
    const box = await homeBox()
    expect(box.value).toBe('')
    expect(readPaneDraft('member-momo').text).toBe('for the Bot alone')
  })

  it('registers the home drafts with the relay mirror, so a relayed pane\'s reconnect keeps them', () => {
    expect(isDraftKey('session', 'mc-bot-messaging-drafts')).toBe(true)
  })

  it('keeps the home composer\'s draft in the tab\'s storage, so a reload hands it back', () => {
    setBotMessagingDraft('home-momo', 'still typing')
    expect(JSON.parse(sessionStorage.getItem('mc-bot-messaging-drafts') ?? '{}')).toMatchObject({ 'home-momo': 'still typing' })
    setBotMessagingDraft('home-momo', '')
    expect(JSON.parse(sessionStorage.getItem('mc-bot-messaging-drafts') ?? '{}')).not.toHaveProperty('home-momo')
  })

  it('asks nothing with the Feature Preview off', async () => {
    localStorage.removeItem(PREVIEW_BOT_MESSAGING)
    const { result } = renderHook(() => useBotHomeStream('momo'), { wrapper: wrap })
    expect(result.current).toMatchObject({ channel: null, pending: false, transcript: false, error: null })
    expect(botMessagingApi.openHome).not.toHaveBeenCalled()
  })
})
