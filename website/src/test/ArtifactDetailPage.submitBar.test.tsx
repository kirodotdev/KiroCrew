/**
 * Batch comment submit on the standalone artifact page.
 *
 * The comments sidebar's footer now takes the chat side panel's own `SubmitBar`,
 * so the full-page route can hand a whole review to the artifact's companion
 * session in one press instead of only staging a prompt.
 *
 * Scope: the new prop path. What each guard is for —
 * - the count is what the press promises to send, so an agent comment and an
 *   already-sent one must not inflate it (an inflated count is also a re-send of
 *   the whole history);
 * - a refused send must leave the batch PENDING: sent ids are append-only, so
 *   marking an undelivered batch would drop a review with no way to re-offer it;
 * - with no companion session bound there is NO bar: a control that says "send to
 *   this chat" must not appear when there is no chat to send to, and deciding
 *   whether one exists from here is how a second companion chat gets opened;
 * - offline is gated like the file viewer's Submit All, because the send path
 *   refuses silently in that state.
 *
 * ChatPage is stubbed (its own suites cover it) and `api.sendChat` is faked with
 * Response-shaped bodies, so the real receipt classifier runs.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, waitFor, fireEvent, act, within } from '@testing-library/react'
import { Routes, Route } from 'react-router-dom'
import ArtifactDetailPage from '../pages/ArtifactDetailPage'
import { renderWithProviders, createTestStore } from './helpers'
import { api } from '../api/client'
import { sseSlots, sseConnected, sseDisconnected } from '../store/dashboardSlice'
import type { Artifact, ArtifactComment, ChatSlot } from '../types'
import { MORE_ACTIONS } from './artifactMoreMenu'
import { IS_MAC } from '../hooks/useKeyboardShortcuts'
import { elementOnScreen } from '../hooks/paneVisibility'

// happy-dom has no layout, so the submit chord's hit test of its list is
// stubbed: on screen, unless a test draws something over the list.
vi.mock('../hooks/paneVisibility', async importOriginal => ({ ...(await importOriginal<typeof import('../hooks/paneVisibility')>()), elementOnScreen: vi.fn(() => true) }))
beforeEach(() => { vi.mocked(elementOnScreen).mockReturnValue(true) })

vi.mock('../api/client')
vi.mock('../pages/ChatPage', () => ({
  default: () => <div data-testid="chat-page" />,
  PREFILL_STORAGE_KEY: 'kirocrew_prefill',
}))
/** Jev's consent for `Auto` mode, set per test rather than fetched. */
const jev = vi.hoisted(() => ({ consented: false }))
vi.mock('../pages/chat/useJevAutoSend', () => ({ useJevAutoSend: () => jev.consented }))

const ARTIFACT: Artifact = {
  slug: 'cr-queue',
  name: 'CR Queue',
  kind: 'markdown',
  source: 'chat',
  description: '',
  tags: [],
  version: 2,
  created_at: '2026-05-21T22:00:00.000000+00:00',
  updated_at: '2026-05-21T22:30:00.000000+00:00',
  content: '# CR Queue',
}

const mkComment = (id: string, overrides: Partial<ArtifactComment> = {}): ArtifactComment => ({
  id,
  body: `note ${id}`,
  author: 'zoe',
  created_at: '2026-05-21T22:10:00.000000+00:00',
  status: 'open',
  ...overrides,
} as ArtifactComment)

const BOUND = { key: 'chat-bound', title: 'Artifact: CR Queue', messages: 3, running: false, artifact: 'cr-queue' } as ChatSlot

const accepted = () => ({ ok: true, json: () => Promise.resolve({ ok: true }) })
const refused = () => ({ ok: false, json: () => Promise.resolve({ ok: false, error: 'slot agent mismatch' }) })

const SENT_KEY = 'mc-cmt-sent:cr-queue'

function renderPage(
  comments: ArtifactComment[],
  opts: { bound?: boolean; connected?: boolean | 'first-socket'; sentIds?: string[] } = {},
) {
  vi.mocked(api).artifactComments = vi.fn().mockResolvedValue({ comments })
  // Seeded BEFORE the render: the sent-id set is read on first render.
  if (opts.sentIds) localStorage.setItem(SENT_KEY, JSON.stringify(opts.sentIds))
  const store = createTestStore()
  act(() => {
    // 'first-socket' dispatches neither: the store's own start, the page's first socket still opening.
    if (opts.connected !== 'first-socket') store.dispatch(opts.connected === false ? sseDisconnected() : sseConnected())
    store.dispatch(sseSlots(opts.bound === false ? [] : [BOUND]))
  })
  return renderWithProviders(
    <Routes>
      <Route path="/artifacts/:slug" element={<ArtifactDetailPage />} />
      <Route path="/artifacts" element={<div>library page target</div>} />
    </Routes>,
    { route: '/artifacts/cr-queue', store },
  )
}

/** The bar lives in the comments sidebar, which auto-reveals once the artifact
 *  has comments. The sidebar stays mounted while closed, so the bar's text is in
 *  the DOM before the reveal; this waits for the revealed bar, whose buttons a
 *  role query can reach. */
const bar = () => waitFor(() => expect(screen.getByText(/to send to this chat/)).toBeVisible())
const submit = () => screen.getByRole('button', { name: /^Submit$/ })

describe('ArtifactDetailPage comment submit bar', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    sessionStorage.clear()
    if (!URL.createObjectURL) {
      // @ts-expect-error stub
      URL.createObjectURL = vi.fn().mockReturnValue('blob:http://localhost:6776/test')
      // @ts-expect-error stub
      URL.revokeObjectURL = vi.fn()
    }
    vi.mocked(api).artifact = vi.fn().mockResolvedValue(ARTIFACT)
    vi.mocked(api).artifactVersions = vi.fn().mockResolvedValue({ slug: 'cr-queue', versions: [1, 2] })
    vi.mocked(api).artifactEvents = vi.fn().mockResolvedValue({ slug: 'cr-queue', events: [] })
    vi.mocked(api).createChatSlot = vi.fn().mockResolvedValue({ key: 'slot-new', title: 'Artifact: CR Queue' })
    vi.mocked(api).chatSlotContext = vi.fn().mockResolvedValue({ ok: true })
    vi.mocked(api).chatSlots = vi.fn().mockResolvedValue([BOUND])
    // The companion panel shows the chat once the bound session has opened.
    vi.mocked(api).chatSlotDetail = vi.fn().mockResolvedValue({ messages: [], has_more: false, total: 0 })
    vi.mocked(api).sendChat = vi.fn().mockResolvedValue(accepted())
  })

  it('counts only the human comments nobody has submitted yet', async () => {
    renderPage([
      mkComment('h1'),
      mkComment('h2'),
      mkComment('a1', { is_agent: true }),
      mkComment('s1'),
    ], { sentIds: ['s1'] })
    expect(await screen.findByText('2 comments to send to this chat')).toBeInTheDocument()
  })

  it('marks each row the count is made of, and no other', async () => {
    renderPage([
      mkComment('h1'),
      mkComment('h2'),
      mkComment('a1', { is_agent: true }),
      mkComment('s1'),
    ], { sentIds: ['s1'] })
    await screen.findByText('2 comments to send to this chat')
    const marked = (id: string) => !!screen.getByText(`note ${id}`).closest('.group')!
      .querySelector('[data-testid="comment-pending-submit"]')
    expect(screen.getAllByTestId('comment-pending-submit')).toHaveLength(2)
    expect([marked('h1'), marked('h2'), marked('a1'), marked('s1')]).toEqual([true, true, false, false])
  })

  it.each(['Hide comments', 'Collapse comments', 'Toggle agent chat'])('keeps a typed instruction when %s closes the panel', async (name) => {
    vi.mocked(api).artifact = vi.fn().mockResolvedValue({ ...ARTIFACT, kind: 'text' })
    renderPage([mkComment('h1')])
    await bar()
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    fireEvent.change(screen.getByRole('textbox', { name: 'Overall instruction' }), { target: { value: 'keep it short' } })
    fireEvent.click(screen.getByRole('button', { name }))
    fireEvent.click(await screen.findByRole('button', { name: 'Show comments' }))
    expect(screen.getByRole('textbox', { name: 'Overall instruction' })).toHaveValue('keep it short')
  })

  it('asks before Back drops a retained collapsed instruction', async () => {
    renderPage([mkComment('h1')])
    await bar()
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    fireEvent.change(screen.getByRole('textbox', { name: 'Overall instruction' }), { target: { value: 'keep it short' } })
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    fireEvent.click(submit())
    await screen.findByTestId('chat-page')

    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    const prompt = await screen.findByRole('dialog')
    expect(within(prompt).getByText('Discard unsaved changes?')).toBeInTheDocument()
    fireEvent.click(within(prompt).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(screen.queryByText('library page target')).toBeNull()
  })

  it('keeps a typed instruction while the last pending thread is resolved elsewhere and reopened', async () => {
    vi.mocked(api).artifact = vi.fn().mockResolvedValue({ ...ARTIFACT, kind: 'text' })
    const { queryClient } = renderPage([mkComment('h1')])
    await bar()
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    fireEvent.change(screen.getByRole('textbox', { name: 'Overall instruction' }), { target: { value: 'keep it short' } })
    fireEvent.click(screen.getByRole('button', { name: 'Hide comments' }))
    const refetchAs = async (status: 'open' | 'resolved') => {
      vi.mocked(api).artifactComments = vi.fn().mockResolvedValue({ comments: [mkComment('h1', { status })] })
      await act(async () => { await queryClient.invalidateQueries({ queryKey: ['artifact-comments', 'cr-queue'] }) })
    }
    await refetchAs('resolved')
    await waitFor(() => expect(screen.queryByText(/to send to this chat/)).toBeNull())
    await refetchAs('open')
    // The panel is closed here, so the bar is back but not shown.
    await screen.findByText(/to send to this chat/)
    fireEvent.click(screen.getByRole('button', { name: 'Show comments' }))
    expect(screen.getByRole('textbox', { name: 'Overall instruction' })).toHaveValue('keep it short')
  })

  it('unmarks the rows once the batch is sent', async () => {
    renderPage([mkComment('h1')])
    await bar()
    expect(screen.getAllByTestId('comment-pending-submit')).toHaveLength(1)
    fireEvent.click(submit())
    await waitFor(() => expect(screen.queryByTestId('comment-pending-submit')).toBeNull())
  })

  it('leaves a resolved thread out of the batch, reply included', async () => {
    // This page has its OWN pending-batch derivation, separate from
    // ArtifactPanel's. Filtering only the panel's would show the page's filtered
    // "N open comments" count beside a bar that still ships the resolved ones.
    renderPage([
      mkComment('r1', { status: 'resolved', thread_id: 'r1' }),
      mkComment('r1a', { parent_id: 'r1', thread_id: 'r1' }),
      mkComment('h1', { thread_id: 'h1' }),
    ])
    expect(await screen.findByText('1 comment to send to this chat')).toBeInTheDocument()
  })

  it('does not send a resolved comment body even when open ones go with it', async () => {
    renderPage([
      mkComment('r1', { status: 'resolved', thread_id: 'r1' }),
      mkComment('h1', { thread_id: 'h1' }),
    ])
    await bar()
    fireEvent.click(submit())
    await waitFor(() => expect(vi.mocked(api).sendChat).toHaveBeenCalledTimes(1))
    const [message] = vi.mocked(api).sendChat.mock.calls[0]
    expect(message).toContain('note h1')
    expect(message).not.toContain('note r1')
  })

  it('offers no bar when every thread is resolved', async () => {
    renderPage([mkComment('r1', { status: 'resolved', thread_id: 'r1' })])
    await waitFor(() => expect(screen.getByRole('button', { name: MORE_ACTIONS })).toBeInTheDocument())
    expect(screen.queryByText(/to send to this chat/)).not.toBeInTheDocument()
  })

  it('offers no bar when every comment is agent-authored', async () => {
    renderPage([mkComment('a1', { is_agent: true })])
    await waitFor(() => expect(screen.getByRole('button', { name: MORE_ACTIONS })).toBeInTheDocument())
    expect(screen.queryByText(/to send to this chat/)).not.toBeInTheDocument()
  })

  it('sends ONE formatted message to the bound companion session', async () => {
    renderPage([mkComment('h1'), mkComment('h2')])
    await bar()
    fireEvent.click(submit())
    await waitFor(() => expect(vi.mocked(api).sendChat).toHaveBeenCalledTimes(1))
    const [message, slot] = vi.mocked(api).sendChat.mock.calls[0]
    expect(slot).toBe('chat-bound')
    expect(message).toContain('[Artifact feedback on CR Queue (cr-queue) — 2 comments]')
    expect(message).toContain('note h1')
    expect(message).toContain('note h2')
    expect(vi.mocked(api).createChatSlot).not.toHaveBeenCalled()
  })

  it('sends the batch on the submit chord, from outside the sidebar', async () => {
    renderPage([mkComment('h1'), mkComment('h2')])
    await bar()
    fireEvent.keyDown(document.body, { key: 'Enter', code: 'Enter', ...(IS_MAC ? { metaKey: true } : { ctrlKey: true }) })
    await waitFor(() => expect(vi.mocked(api).sendChat).toHaveBeenCalledTimes(1))
    expect(vi.mocked(api).sendChat.mock.calls[0][0]).toContain('note h1')
  })

  it('sends nothing on the submit chord while something is drawn over the bar', async () => {
    renderPage([mkComment('h1'), mkComment('h2')])
    await bar()
    const chord = { key: 'Enter', code: 'Enter', ...(IS_MAC ? { metaKey: true } : { ctrlKey: true }) }
    vi.mocked(elementOnScreen).mockReturnValue(false)
    try {
      fireEvent.keyDown(document.body, chord)
      await act(async () => { await Promise.resolve() })
      expect(vi.mocked(api).sendChat).not.toHaveBeenCalled()
    } finally {
      vi.mocked(elementOnScreen).mockReturnValue(true)
    }
    fireEvent.keyDown(document.body, chord)
    await waitFor(() => expect(vi.mocked(api).sendChat).toHaveBeenCalledTimes(1))
  })

  it('marks the batch sent, so a second press cannot re-send it', async () => {
    renderPage([mkComment('h1')])
    await bar()
    fireEvent.click(submit())
    await waitFor(() => expect(JSON.parse(localStorage.getItem(SENT_KEY) || '[]')).toEqual(['h1']))
    await waitFor(() => expect(screen.queryByText(/to send to this chat/)).not.toBeInTheDocument())
  })

  it('reveals the companion chat the batch landed in', async () => {
    renderPage([mkComment('h1')])
    await bar()
    fireEvent.click(submit())
    expect(await screen.findByTestId('chat-page')).toBeInTheDocument()
  })

  it('keeps the comments pending when the send is refused', async () => {
    vi.mocked(api).sendChat = vi.fn().mockResolvedValue(refused())
    renderPage([mkComment('h1')])
    await bar()
    fireEvent.click(submit())
    await waitFor(() => expect(vi.mocked(api).sendChat).toHaveBeenCalledTimes(1))
    expect(await screen.findByText(/Couldn't send/)).toBeInTheDocument()
    expect(localStorage.getItem(SENT_KEY)).toBeNull()
    expect(screen.getByText('1 comment to send to this chat')).toBeInTheDocument()
  })

  it('says the comments are still pending when a refusal carries no reason', async () => {
    vi.mocked(api).sendChat = vi.fn().mockResolvedValue({ ok: false, json: () => Promise.reject(new Error('no body')) })
    renderPage([mkComment('h1')])
    await bar()
    fireEvent.click(submit())
    expect(await screen.findByText(/Couldn't send/)).toBeInTheDocument()
    expect(localStorage.getItem(SENT_KEY)).toBeNull()
  })

  it('keeps the comments pending when the transport rejects', async () => {
    vi.mocked(api).sendChat = vi.fn().mockRejectedValue(new TypeError('Failed to fetch'))
    renderPage([mkComment('h1')])
    await bar()
    fireEvent.click(submit())
    await waitFor(() => expect(vi.mocked(api).sendChat).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.getByText('1 comment to send to this chat')).toBeInTheDocument())
    expect(localStorage.getItem(SENT_KEY)).toBeNull()
  })

  it('says a refusal beside the button, not in the page notice, and hands back the instruction', async () => {
    // The page notice sits at the top; on a scrolled artifact it is off screen
    // while the button is in the sidebar footer (#12320).
    vi.mocked(api).sendChat = vi.fn().mockResolvedValue(refused())
    renderPage([mkComment('h1')])
    await bar()
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    fireEvent.change(await screen.findByLabelText('Overall instruction'), { target: { value: 'ship it today' } })
    fireEvent.click(submit())
    // The server reason is framed by what happened and what is safe, never bare.
    const notice = await screen.findByText("Couldn't send — your comments are still pending. (slot agent mismatch)")
    const alert = notice.closest('[role="alert"]')!
    expect(alert.parentElement?.contains(submit())).toBe(true)
    expect(screen.queryByText(/Comment action failed/)).toBeNull()
    expect(screen.getByLabelText('Overall instruction')).toHaveValue('ship it today')
  })

  it('names the draft action for its outcome and keeps it quieter than Submit', async () => {
    renderPage([mkComment('h1')])
    await bar()
    const draft = screen.getByRole('button', { name: /Draft a prompt in chat/ })
    expect(draft).toHaveAttribute('title', expect.stringMatching(/^Opens the chat with a prompt about these comments in its box\.$/))
    // Styled as a quiet link: no border or accent fill a reader could take for a second Submit.
    expect(draft.className).toMatch(/\bborder-none\b/)
    expect(draft.className).not.toMatch(/\b(text-accent|bg-accent|border-accent)/)
  })

  it('offers no bar when the artifact has no companion session', async () => {
    // "Draft a prompt in chat" is the affordance there, and it states what it does.
    renderPage([mkComment('h1')], { bound: false })
    await waitFor(() => expect(screen.getByRole('button', { name: /Draft a prompt in chat/ })).toBeInTheDocument())
    expect(screen.queryByText(/to send to this chat/)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Submit$/ })).not.toBeInTheDocument()
    expect(screen.queryByTestId('comment-pending-submit')).not.toBeInTheDocument()
  })

  it('keeps the comments pending when the send times out', async () => {
    // The 10s abort deadline means no receipt arrived, not that the turn ran.
    // Marking the batch sent there would drop a review for good: the sent set is
    // append-only and no UI clears it. A duplicate turn the user chooses is the
    // cheaper mistake.
    const abort = Object.assign(new Error('aborted'), { name: 'AbortError' })
    vi.mocked(api).sendChat = vi.fn().mockImplementation(() => Promise.reject(
      // A DOMException-shaped AbortError, which is what a real abort raises.
      typeof DOMException === 'function' ? new DOMException('aborted', 'AbortError') : abort,
    ))
    renderPage([mkComment('h1')])
    await bar()
    fireEvent.click(submit())
    await waitFor(() => expect(vi.mocked(api).sendChat).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.getByText('1 comment to send to this chat')).toBeInTheDocument())
    expect(localStorage.getItem(SENT_KEY)).toBeNull()
  })

  it('marks the batch sent when the server queued it', async () => {
    // A queue entry is custody taken, so the batch must not be re-offered.
    vi.mocked(api).sendChat = vi.fn().mockResolvedValue({
      ok: true, json: () => Promise.resolve({ ok: true, queued: true, queue_id: 'q1' }),
    })
    renderPage([mkComment('h1')])
    await bar()
    fireEvent.click(submit())
    await waitFor(() => expect(JSON.parse(localStorage.getItem(SENT_KEY) || '[]')).toEqual(['h1']))
  })

  it('disables Submit while the gateway is offline', async () => {
    renderPage([mkComment('h1')], { connected: false })
    await bar()
    const btn = screen.getByLabelText('Submit disabled — gateway offline')
    expect(btn).toBeDisabled()
    fireEvent.click(btn)
    expect(vi.mocked(api).sendChat).not.toHaveBeenCalled()
  })

  it('while the first socket opens, Submit says what the top bar says and stays refused (#53269)', async () => {
    renderPage([mkComment('h1')], { connected: 'first-socket' })
    await bar()
    const btn = submit()
    expect(btn).toBeDisabled()
    expect(btn).toHaveAttribute('title', 'Connecting to the gateway…')
    fireEvent.click(btn)
    expect(vi.mocked(api).sendChat).not.toHaveBeenCalled()
  })
})

/** The batch is a Send press on the bound session, so it carries the steer flag
 *  that session's busy-send mode gives (sendChat's 6th argument), instead of
 *  always queueing behind a running turn or parking behind sub-agents. */
describe('ArtifactDetailPage comment submit follows the busy-send mode', () => {
  const steerArg = () => vi.mocked(api).sendChat.mock.calls[0][5]
  const setMode = (mode: string) => localStorage.setItem(`mc-busy-send-mode:${BOUND.key}`, mode)

  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    sessionStorage.clear()
    vi.mocked(api).artifact = vi.fn().mockResolvedValue(ARTIFACT)
    vi.mocked(api).artifactVersions = vi.fn().mockResolvedValue({ slug: 'cr-queue', versions: [1, 2] })
    vi.mocked(api).artifactEvents = vi.fn().mockResolvedValue({ slug: 'cr-queue', events: [] })
    vi.mocked(api).chatSlotContext = vi.fn().mockResolvedValue({ ok: true })
    vi.mocked(api).sendChat = vi.fn().mockResolvedValue(accepted())
    jev.consented = false
  })

  /** Bind a session in the given state, then press Submit once. */
  async function submitWith(slot: Partial<ChatSlot>, { consent = false } = {}) {
    const bound = { ...BOUND, ...slot } as ChatSlot
    vi.mocked(api).chatSlots = vi.fn().mockResolvedValue([bound])
    jev.consented = consent
    vi.mocked(api).artifactComments = vi.fn().mockResolvedValue({ comments: [mkComment('h1')] })
    const store = createTestStore()
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseSlots([bound])) })
    renderWithProviders(
      <Routes><Route path="/artifacts/:slug" element={<ArtifactDetailPage />} /></Routes>,
      { route: '/artifacts/cr-queue', store },
    )
    await bar()
    fireEvent.click(submit())
    await waitFor(() => expect(vi.mocked(api).sendChat).toHaveBeenCalledTimes(1))
  }

  it('sends plainly while the session is idle', async () => {
    await submitWith({ running: false })
    expect(steerArg()).toBeUndefined()
  })

  it('steers past the sub-agent hold in Steer mode', async () => {
    await submitWith({ running: false, subagents_running: true })
    expect(steerArg()).toBe(true)
  })

  it('steers a running turn in Steer mode, and a steered receipt marks the batch sent', async () => {
    vi.mocked(api).sendChat = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ ok: true, steered: true }) })
    await submitWith({ running: true })
    expect(steerArg()).toBe(true)
    await waitFor(() => expect(JSON.parse(localStorage.getItem(SENT_KEY) || '[]')).toEqual(['h1']))
  })

  it('queues in Queue mode', async () => {
    setMode('queue')
    await submitWith({ running: true })
    expect(steerArg()).toBeUndefined()
  })

  it('carries steer=auto in Auto mode while a turn runs and Jev is consented', async () => {
    setMode('auto')
    await submitWith({ running: true }, { consent: true })
    expect(steerArg()).toBe('auto')
  })

  it('keeps the batch pending when the steer is refused', async () => {
    vi.mocked(api).sendChat = vi.fn().mockResolvedValue(refused())
    await submitWith({ running: true })
    expect(steerArg()).toBe(true)
    expect(await screen.findByText(/Couldn't send/)).toBeInTheDocument()
    expect(localStorage.getItem(SENT_KEY)).toBeNull()
  })
})
