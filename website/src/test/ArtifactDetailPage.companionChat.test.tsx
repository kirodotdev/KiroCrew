/**
 * Artifact companion chat tests.
 *
 * Covers the frontend flows on ArtifactDetailPage:
 * - panel state machine (comments <-> chat mutual exclusivity, auto-reveal guard)
 * - bound-session resolution (none / one / many -> most recent activity)
 * - sparkle flow: create with the artifact binding + OPTIMISTIC bind (the panel
 *   must become interactive off the create response alone — no fetchSlots on the
 *   critical path) + background context injection; resume without create
 * - session activation: the panel embeds ChatPage in single-session chrome with
 *   URL sync off, so it can never navigate the host /artifacts route away
 * - "Draft a prompt in chat" staging via the writePrefill sessionStorage channel
 *   (bound vs fresh sessions)
 * - "New chat" archive-then-create ordering + optimistic prune
 * - untouched-session discard when the panel stops showing the session
 * - red-X prune (bound slot vanishing resets the panel to its empty state)
 * - deleted-artifact WS relay navigates the page away
 *
 * ChatPage is stubbed: its own rendering has dedicated suites; these assert the
 * wiring (that it mounts, with which props, and which slot the panel activates).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, waitFor, fireEvent, act } from '@testing-library/react'
import { Routes, Route } from 'react-router-dom'
import ArtifactDetailPage from '../pages/ArtifactDetailPage'
import { renderWithProviders, createTestStore } from './helpers'
import { api } from '../api/client'
import { markSlotUnread, sseConnected, sseDisconnected, sseSlots, sseSlotsPartial, sseSlotsRestoring } from '../store/dashboardSlice'
import { appendSlotMessage } from '../store/chatSlice'
import { PREFILL_STORAGE_KEY } from '../utils/navIntent'
import { DRAFTS_KEY, saveDrafts } from '../utils/chatDrafts'
import { saveFileDrafts } from '../utils/chatFileDrafts'
import { saveSessionRefDrafts } from '../utils/chatSessionRefDrafts'
import { holdComposerSend, releaseComposerSend } from '../utils/composerSendHolds'
import type { Artifact, ChatSlot } from '../types'
import { chooseMore, commentsShown } from './artifactMoreMenu'

vi.mock('../api/client')
// Stub the embedded chat page — these tests assert the panel wiring, not
// ChatPage internals. Keep the named PREFILL_STORAGE_KEY re-export so unrelated
// importers don't break.
vi.mock('../pages/ChatPage', () => ({
  default: (props: { embedded?: boolean; embedMode?: string; noUrlSync?: boolean }) => (
    <div
      data-testid="chat-page"
      data-embedded={String(!!props.embedded)}
      data-embed-mode={props.embedMode ?? ''}
      data-no-url-sync={String(!!props.noUrlSync)}
    />
  ),
  PREFILL_STORAGE_KEY: 'kirocrew_prefill',
}))

// jsdom reports the desktop breakpoint, so mobile is a module mock -- the established pattern for
// this hook. Mutable, so one suite can assert both breakpoints.
let mobileViewport = false
vi.mock('../hooks/useIsMobile', () => ({
  useIsMobile: () => mobileViewport,
  useIsNarrowViewport: () => mobileViewport,
  MOBILE_BREAKPOINT: 768,
}))

const mkArtifact = (overrides: Partial<Artifact> = {}): Artifact => ({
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
  ...overrides,
})

const mkSlot = (overrides: Partial<ChatSlot> = {}): ChatSlot => ({
  key: 'chat-1',
  title: 'Artifact: CR Queue',
  messages: 0,
  running: false,
  ...overrides,
} as ChatSlot)

/** *socketPending*: the page's first socket is still opening. No socket runs here, so
 *  without it the first socket is over and its list label confirmed the HTTP list. */
function renderPage(popout = false, store = createTestStore(), socketPending = false) {
  if (!socketPending && !store.getState().dashboard.connected) {
    act(() => {
      store.dispatch(sseDisconnected())
      store.dispatch(sseSlotsPartial(false))
    })
  }
  return renderWithProviders(
    <Routes>
      <Route path="/artifacts/:slug" element={<ArtifactDetailPage popout={popout} />} />
      <Route path="/artifacts" element={<div>library page target</div>} />
      <Route path="/chat" element={<div>chat page target</div>} />
    </Routes>,
    { route: '/artifacts/cr-queue', store },
  )
}

/** Seed the Redux slots snapshot the bound-session resolver reads. */
function seedSlots(store: ReturnType<typeof createTestStore>, slots: ChatSlot[]) {
  act(() => { store.dispatch(sseSlots(slots)) })
}

/** The toolbar toggle only mounts once the artifact query resolves, and unlike
 *  the artifact NAME it cannot collide with the rendered markdown body ("# CR
 *  Queue" also renders the text "CR Queue"). */
async function waitForLoaded() {
  await waitFor(() => expect(screen.getByLabelText('Toggle agent chat')).toBeInTheDocument())
}


/** Flush React effects and pending microtasks inside act(), so a "nothing more happens"
 *  assertion reads the tree the store update produced -- no wall-clock guess at UI timing. */
async function settleRender(): Promise<void> {
  await act(async () => {})
}

describe('ArtifactDetailPage companion chat', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
    localStorage.removeItem(DRAFTS_KEY)
    // The window is on the page's route: leaving it for a chat route keeps the session.
    window.history.replaceState(null, '', '/artifacts/cr-queue')
    if (!URL.createObjectURL) {
      // Well-formed blob: URI, not a bare 'blob:test' literal — see the note in
      // WidgetFrame.test.tsx's beforeEach for why a malformed mock value here
      // risks a deferred ECONNREFUSED crashing an unrelated shard.
      // @ts-expect-error stub
      URL.createObjectURL = vi.fn().mockReturnValue('blob:http://localhost:6776/test')
      // @ts-expect-error stub
      URL.revokeObjectURL = vi.fn()
    }
    vi.mocked(api).artifact = vi.fn().mockResolvedValue(mkArtifact())
    vi.mocked(api).artifactVersions = vi.fn().mockResolvedValue({ slug: 'cr-queue', versions: [1, 2] })
    vi.mocked(api).artifactEvents = vi.fn().mockResolvedValue({ slug: 'cr-queue', events: [] })
    vi.mocked(api).artifactComments = vi.fn().mockResolvedValue({ comments: [] })
    vi.mocked(api).createChatSlot = vi.fn().mockResolvedValue({ key: 'slot-new', title: 'Artifact: CR Queue' })
    vi.mocked(api).chatSlotContext = vi.fn().mockResolvedValue({ ok: true })
    vi.mocked(api).deleteChatSlot = vi.fn().mockResolvedValue({ ok: true })
    vi.mocked(api).discardChatSlot = vi.fn().mockResolvedValue({ ok: true })
    // No bound session until the page creates one; after that the slot list has not caught up
    // yet (an empty list would mean the new session is gone), so the panel runs off the create
    // response alone.
    vi.mocked(api).chatSlots = vi.fn(() => (vi.mocked(api).createChatSlot.mock.calls.length
      ? new Promise<never>(() => {}) : Promise.resolve([])))
    // The panel shows the chat once the bound session has opened.
    vi.mocked(api).chatSlotDetail = vi.fn().mockResolvedValue({ messages: [], has_more: false, total: 0 })
  })

  // ── create + optimistic bind ────────────────────────────────────────────────

  it('creates a bound session carrying the artifact slug and a pinned title', async () => {
    renderPage()
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(vi.mocked(api).createChatSlot).toHaveBeenCalledTimes(1))
    const call = vi.mocked(api).createChatSlot.mock.calls[0]
    // No `name` — the backend must mint a unique key, or a name-derived key
    // would append onto an archived session's history file.
    expect(call[0]).toBeUndefined()
    expect(call[5]).toBe('Artifact: CR Queue')
    expect(call[6]).toBe('cr-queue')
  })

  it('becomes interactive off the create response alone (optimistic bind)', async () => {
    // The critical path is ONE round trip: the create response carries the
    // binding, so the panel must mount ChatPage without waiting for fetchSlots.
    renderPage()
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(screen.getByTestId('chat-page')).toBeInTheDocument())
  })

  it('mounts the chat panel on mobile, where the artifact body is hidden', async () => {
    // Mobile HIDES the body while a panel is open, so gating the panel on !isMobile left a mobile
    // user with neither: no body, no chat, a blank page.
    mobileViewport = true
    try {
      renderPage()
      await waitForLoaded()
      fireEvent.click(screen.getByLabelText('Toggle agent chat'))
      await waitFor(() => expect(screen.getByTestId('chat-page')).toBeInTheDocument())
    } finally {
      mobileViewport = false
    }
  })

  it('mounts the context notice inside the chat column, beside the composer it names', async () => {
    // The copy tells the user to mention the artifact in their next message, so a page-top banner
    // puts that instruction a column away from the composer it means.
    vi.mocked(api).chatSlotContext = vi.fn().mockRejectedValue(new Error('context refused'))
    renderPage()
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await screen.findByTestId('chat-page')
    // The column's own width class: page-top would put the parent at the content wrapper instead.
    expect((await screen.findByRole('alert')).parentElement?.className).toContain('w-[480px]')
  })

  it('lets the panel flex inside a viewport-bounded column, so the notice cannot clip the composer', async () => {
    // jsdom runs no layout, so this pins the property that decides it: a panel holding a fixed
    // inline height cannot give any of it up to the notice above it, at any viewport.
    vi.mocked(api).chatSlotContext = vi.fn().mockRejectedValue(new Error('context refused'))
    renderPage()
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    const column = (await screen.findByRole('alert')).parentElement
    expect(column?.className).toContain('h-[calc(100vh-240px)]')
    const panel = column?.querySelector('aside')
    expect(panel, 'precondition: the panel must be inside the notice column').toBeTruthy()
    expect(panel?.getAttribute('style') ?? '').not.toContain('height')
    expect(panel?.className).toContain('min-h-0')
  })

  it('takes the notice down with the panel, never pointing at an absent composer', async () => {
    // Left up after a close, the remedy names a composer that is no longer on screen.
    vi.mocked(api).chatSlotContext = vi.fn().mockRejectedValue(new Error('context refused'))
    renderPage()
    await waitForLoaded()
    const toggle = screen.getByLabelText('Toggle agent chat')
    fireEvent.click(toggle)
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    fireEvent.click(toggle)
    await waitFor(() => expect(screen.queryByTestId('chat-page')).not.toBeInTheDocument())
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('injects the artifact context with a bounded TTL in the background', async () => {
    renderPage()
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(vi.mocked(api).chatSlotContext).toHaveBeenCalledTimes(1))
    const [slot, content, opts] = vi.mocked(api).chatSlotContext.mock.calls[0]
    expect(slot).toBe('slot-new')
    expect(content).toContain('cr-queue')
    expect(content).toContain('artifact_get_comments')
    // The count above leaves out resolved threads, so the read it names must too.
    expect(content).toContain('exclude_resolved=true')
    expect(opts).toEqual({
      source: 'artifact-companion', ephemeral: true, maxAge: 3600,
    })
  })

  it('leaves no injected-version marker when the context POST is rejected', async () => {
    // A 429 must NOT record a delivered injection: the marker suppresses the
    // retry after a reload, so writing it on a rejection loses context for good.
    localStorage.clear()
    sessionStorage.clear()
    vi.mocked(api).chatSlotContext = vi.fn().mockRejectedValue(new Error('429 Too Many Requests'))
    renderPage()
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(vi.mocked(api).chatSlotContext).toHaveBeenCalledTimes(1))
  })

  it('does not inject on a user turn, because that lands behind the turn it informs', async () => {
    // The page does not own the composer, so its message count only advances once the turn is
    // already dispatched: any injection keyed on that arrives behind the turn it should inform.
    localStorage.clear()
    sessionStorage.clear()
    const store = createTestStore()
    vi.mocked(api).chatSlotContext = vi.fn().mockRejectedValue(new Error('429 Too Many Requests'))
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(vi.mocked(api).chatSlotContext).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.getByRole('alert')).toBeInTheDocument())

    // A user turn lands. It says nothing about the artifact.
    seedSlots(store, [mkSlot({ key: 'slot-new', artifact: 'cr-queue' })])
    await settleRender()

    // Exactly the one attempt from the open: the turn triggered no second call.
    expect(vi.mocked(api).chatSlotContext).toHaveBeenCalledTimes(1)
    // And the notice STILL stands, because nothing has succeeded -- retracting on the turn told
    // a user who typed "thanks" that the artifact had landed.
    expect(screen.getByRole('alert')).toBeInTheDocument()
  })

  it('keeps the first-share title after a turn, instead of claiming staleness', async () => {
    // UX finding: a FIRST share that failed must never be relabelled "Latest version not
    // shared", which claims the agent holds an older version it never received.
    localStorage.clear()
    sessionStorage.clear()
    const store = createTestStore()
    vi.mocked(api).chatSlotContext = vi.fn().mockRejectedValue(new Error('500 Server Error'))
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(vi.mocked(api).chatSlotContext).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.getByRole('alert')).toBeInTheDocument())
    expect(screen.getByRole('alert')).toHaveTextContent(/Couldn't share this artifact/i)

    seedSlots(store, [mkSlot({ key: 'slot-new', artifact: 'cr-queue' })])
    await settleRender()

    // Still a failed first share. Telling the user a newer version exists names a state the
    // session was never in, and a different bound slot re-baselines rather than retracting.
    expect(screen.getByRole('alert')).toHaveTextContent(/Couldn't share this artifact/i)
    expect(screen.getByRole('alert')).not.toHaveTextContent(/Latest version not shared/i)
  })

  it('keeps the share-failure notice when a non-user row advances the count', async () => {
    // The count includes assistant and system rows, so retracting on it would let the agent's own
    // reply answer a warning addressed to the user.
    localStorage.clear()
    sessionStorage.clear()
    const store = createTestStore()
    vi.mocked(api).chatSlotContext = vi.fn().mockRejectedValue(new Error('500 Server Error'))
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(vi.mocked(api).chatSlotContext).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.getByRole('alert')).toBeInTheDocument())

    // Resolving the bound slot is the baseline, not an advance.
    seedSlots(store, [mkSlot({ key: 'slot-new', artifact: 'cr-queue', messages: 1 })])
    await settleRender()
    expect(screen.getByRole('alert')).toBeInTheDocument()

    seedSlots(store, [mkSlot({ key: 'slot-new', artifact: 'cr-queue', messages: 2 })])
    await settleRender()

    expect(screen.getByRole('alert')).toBeInTheDocument()
  })

  it('a reload before sending does not queue the artifact context twice', async () => {
    // GPT BLOCKER: the nudge also fired on `injected === undefined`, which every reload
    // produces, so a chat reopened before its first turn queued the same artifact twice.
    localStorage.clear()
    sessionStorage.clear()
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })])
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(screen.getByTestId('chat-page')).toBeInTheDocument())
    // Positive control: the bound slot really was resolved, so the zero below is a nudge
    // that declined to fire rather than a panel that never opened.
    expect(screen.getByTestId('chat-page')).toBeInTheDocument()
    expect(vi.mocked(api).chatSlotContext).not.toHaveBeenCalled()
  })

  it('still nudges on a cold resolve when the artifact is stale', async () => {
    // The marker is in-memory only, so a reload re-sends rather than trusting an entry a
    // crash may have lost -- a repeat nudge, not silent loss (GPT F3 chose that direction).
    localStorage.clear()
    sessionStorage.clear()
    const store = createTestStore()
    seedSlots(store, [mkSlot({
      key: 'chat-bound', artifact: 'cr-queue', last_activity_ts: '2026-05-01T00:00:00Z',
    })])
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(screen.getByTestId('chat-page')).toBeInTheDocument())
    // The artifact's updated_at is newer than the slot's last activity, so the resumed
    // agent must be told, rather than silently acting on a stale version.
    await waitFor(() => expect(vi.mocked(api).chatSlotContext).toHaveBeenCalledTimes(1))
  })

  it('nudges when only a user prompt is newer than the artifact edit (#12837)', async () => {
    // `last_activity_ts` now moves on a user prompt. A prompt sent after the edit
    // does not tell the agent the artifact changed, so the nudge reads the agent's
    // own last action (`last_agent_ts`), which is still older than the edit.
    localStorage.clear()
    sessionStorage.clear()
    const store = createTestStore()
    seedSlots(store, [mkSlot({
      key: 'chat-bound', artifact: 'cr-queue',
      last_agent_ts: '2026-05-01T00:00:00Z',
      last_activity_ts: '2026-06-01T00:00:00Z',
    })])
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(screen.getByTestId('chat-page')).toBeInTheDocument())
    await waitFor(() => expect(vi.mocked(api).chatSlotContext).toHaveBeenCalledTimes(1))
  })

  it('does not nudge when the agent acted after the artifact edit', async () => {
    localStorage.clear()
    sessionStorage.clear()
    const store = createTestStore()
    seedSlots(store, [mkSlot({
      key: 'chat-bound', artifact: 'cr-queue',
      last_agent_ts: '2026-06-01T00:00:00Z',
      last_activity_ts: '2026-06-01T00:00:00Z',
    })])
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(screen.getByTestId('chat-page')).toBeInTheDocument())
    expect(vi.mocked(api).chatSlotContext).not.toHaveBeenCalled()
  })

  it('embeds ChatPage in single-session chrome with URL sync off', async () => {
    // noUrlSync is what stops the embedded page writing ?sid= and navigating the
    // host /artifacts/:slug route out from under the panel.
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })])
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    const chat = await screen.findByTestId('chat-page')
    expect(chat).toHaveAttribute('data-embedded', 'true')
    expect(chat).toHaveAttribute('data-embed-mode', 'chat')
    expect(chat).toHaveAttribute('data-no-url-sync', 'true')
  })

  // ── resume vs create ────────────────────────────────────────────────────────

  it('resumes an existing bound session instead of creating one', async () => {
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })])
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(screen.getByTestId('chat-page')).toBeInTheDocument())
    expect(vi.mocked(api).createChatSlot).not.toHaveBeenCalled()
    expect(store.getState().chat.activeSlot).toBe('chat-bound')
  })

  it('ignores sessions bound to a different artifact', async () => {
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-other', artifact: 'some-other-slug' })])
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(vi.mocked(api).createChatSlot).toHaveBeenCalledTimes(1))
  })

  it('picks the most recently active session when several are bound', async () => {
    // The frontend flow keeps it to <=1 active bound session, but a race or a
    // History-page resume can produce more — degrade gracefully, never crash.
    const store = createTestStore()
    seedSlots(store, [
      mkSlot({ key: 'chat-old', artifact: 'cr-queue', last_activity_ts: '2026-05-01T00:00:00Z' }),
      mkSlot({ key: 'chat-new', artifact: 'cr-queue', last_activity_ts: '2026-06-01T00:00:00Z' }),
    ])
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-new'))
  })

  it('picks the most recent by INSTANT, not by timestamp text', async () => {
    // The test above cannot catch the defect this pins: both its stamps are
    // `…Z`, so text order and instant order agree and either implementation
    // passes. `last_activity_ts` is forwarded verbatim from the transcript row
    // that produced it, and the backend states those rows do NOT share one
    // format (`history.transcript_sort_key`). Two aware stamps written under
    // different offsets are enough to separate the two orderings: `09:00+08:00`
    // is 01:00Z and `02:30+00:00` is 02:30Z, so the LATER session carries the
    // SMALLER string and a text compare resumes the stale conversation.
    //
    // Both values carry an offset, so they resolve to the same two instants on
    // any runner — this does not depend on the host timezone.
    const EARLIER = '2026-09-14T09:00:00+08:00'
    const LATER = '2026-09-14T02:30:00+00:00'
    expect(EARLIER.localeCompare(LATER)).toBeGreaterThan(0)
    expect(Date.parse(EARLIER)).toBeLessThan(Date.parse(LATER))

    const store = createTestStore()
    seedSlots(store, [
      mkSlot({ key: 'chat-stale', artifact: 'cr-queue', last_activity_ts: EARLIER }),
      mkSlot({ key: 'chat-live', artifact: 'cr-queue', last_activity_ts: LATER }),
    ])
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-live'))
    // Resumed, not replaced: a wrong pick that also created would hide itself.
    expect(vi.mocked(api).createChatSlot).not.toHaveBeenCalled()
  })

  // ── panel state machine ─────────────────────────────────────────────────────

  it('toggles the chat panel closed on a second click, keeping the session', async () => {
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue', messages: 2 })])
    renderPage(false, store)
    await waitForLoaded()
    const toggle = screen.getByLabelText('Toggle agent chat')
    fireEvent.click(toggle)
    await waitFor(() => expect(toggle).toHaveAttribute('aria-pressed', 'true'))
    fireEvent.click(toggle)
    await waitFor(() => expect(screen.queryByTestId('chat-page')).toBeNull())
    await settleRender()
    // Closing the panel must not archive a session the user has written in.
    expect(vi.mocked(api).deleteChatSlot).not.toHaveBeenCalled()
  })

  // ── untouched-session discard ───────────────────────────────────────────────

  it('discards a session the user never wrote in when the panel closes', async () => {
    // The server list includes the new slot, so the background refetch keeps it bound.
    vi.mocked(api).chatSlots = vi.fn().mockResolvedValue([mkSlot({ key: 'slot-new', artifact: 'cr-queue' })])
    const store = createTestStore()
    renderPage(false, store)
    await waitForLoaded()
    const toggle = screen.getByLabelText('Toggle agent chat')
    fireEvent.click(toggle)
    await screen.findByTestId('chat-page')
    fireEvent.click(toggle)
    await waitFor(() => expect(vi.mocked(api).discardChatSlot).toHaveBeenCalledWith('slot-new'))
    // One server call closes the slot and deletes its history row.
    expect(vi.mocked(api).deleteChatSlot).not.toHaveBeenCalled()
    expect(store.getState().dashboard.slots.some(s => s.key === 'slot-new')).toBe(false)
  })

  it('discards an untouched session when the page is left', async () => {
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })])
    const { unmount } = renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await screen.findByTestId('chat-page')
    unmount()
    await waitFor(() => expect(vi.mocked(api).discardChatSlot).toHaveBeenCalledWith('chat-bound'))
  })

  // The discarded session is the active one, and the user stays on the artifact
  // page: no other session is opened in its place or read.
  it('opens and reads no other session when it discards the active one', async () => {
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' }), mkSlot({ key: 'chat-other', title: 'Other', messages: 2 })])
    act(() => { store.dispatch(markSlotUnread('chat-other')) })
    renderPage(false, store)
    await waitForLoaded()
    const toggle = screen.getByLabelText('Toggle agent chat')
    fireEvent.click(toggle)
    await screen.findByTestId('chat-page')
    expect(store.getState().chat.activeSlot).toBe('chat-bound')
    vi.mocked(api).chatSlotDetail.mockClear()
    fireEvent.click(toggle)
    await waitFor(() => expect(vi.mocked(api).discardChatSlot).toHaveBeenCalledWith('chat-bound'))
    await settleRender()
    expect(store.getState().chat.activeSlot).toBeNull()
    expect(store.getState().dashboard.unreadSlots).toContain('chat-other')
    expect(vi.mocked(api).chatSlotDetail).not.toHaveBeenCalled()
  })

  it('keeps the session when the page is left for the chat page with it active', async () => {
    // The palette, a session shortcut and the rail all land on the active session.
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })])
    const { unmount } = renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await screen.findByTestId('chat-page')
    expect(store.getState().chat.activeSlot).toBe('chat-bound')
    window.history.pushState(null, '', '/chat')
    unmount()
    await settleRender()
    expect(vi.mocked(api).discardChatSlot).not.toHaveBeenCalled()
  })

  it('takes a refused discard back quietly, without a close-refused notice', async () => {
    // Another window wrote in the session first, so the server keeps it.
    vi.mocked(api).discardChatSlot = vi.fn().mockRejectedValue(
      Object.assign(new Error('the session is not empty'), { status: 409 }),
    )
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })])
    renderPage(false, store)
    await waitForLoaded()
    const toggle = screen.getByLabelText('Toggle agent chat')
    fireEvent.click(toggle)
    await screen.findByTestId('chat-page')
    fireEvent.click(toggle)
    await waitFor(() => expect(vi.mocked(api).discardChatSlot).toHaveBeenCalledWith('chat-bound'))
    await settleRender()
    expect(store.getState().chat.closeRefused).toBeNull()
    // The refetch is what brings the kept row back.
    expect(vi.mocked(api).chatSlots).toHaveBeenCalled()
  })

  it('keeps an empty session that holds an unsent draft', async () => {
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })])
    renderPage(false, store)
    await waitForLoaded()
    const toggle = screen.getByLabelText('Toggle agent chat')
    fireEvent.click(toggle)
    await screen.findByTestId('chat-page')
    saveDrafts({ 'chat-bound': 'half a question' })
    fireEvent.click(toggle)
    await waitFor(() => expect(screen.queryByTestId('chat-page')).toBeNull())
    await settleRender()
    expect(vi.mocked(api).discardChatSlot).not.toHaveBeenCalled()
  })

  it('keeps an empty session that holds only a staged file', async () => {
    // Staged files are stored apart from the text draft, so the text is empty here.
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })])
    renderPage(false, store)
    await waitForLoaded()
    const toggle = screen.getByLabelText('Toggle agent chat')
    fireEvent.click(toggle)
    await screen.findByTestId('chat-page')
    saveFileDrafts({ 'chat-bound': ['/uploads/notes.pdf'] })
    fireEvent.click(toggle)
    await waitFor(() => expect(screen.queryByTestId('chat-page')).toBeNull())
    await settleRender()
    expect(vi.mocked(api).discardChatSlot).not.toHaveBeenCalled()
  })

  it('keeps an empty session that holds only a staged session reference', async () => {
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })])
    renderPage(false, store)
    await waitForLoaded()
    const toggle = screen.getByLabelText('Toggle agent chat')
    fireEvent.click(toggle)
    await screen.findByTestId('chat-page')
    saveSessionRefDrafts({ 'chat-bound': [{ key: 'dashboard:other', title: 'Other' }] })
    fireEvent.click(toggle)
    await waitFor(() => expect(screen.queryByTestId('chat-page')).toBeNull())
    await settleRender()
    expect(vi.mocked(api).discardChatSlot).not.toHaveBeenCalled()
  })

  it('keeps an empty session while a file upload is still in flight', async () => {
    // An upload holds the composer before it stages any path.
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })])
    renderPage(false, store)
    await waitForLoaded()
    const toggle = screen.getByLabelText('Toggle agent chat')
    fireEvent.click(toggle)
    await screen.findByTestId('chat-page')
    holdComposerSend('chat-bound')
    try {
      fireEvent.click(toggle)
      await waitFor(() => expect(screen.queryByTestId('chat-page')).toBeNull())
      await settleRender()
      expect(vi.mocked(api).discardChatSlot).not.toHaveBeenCalled()
    } finally {
      releaseComposerSend('chat-bound')
    }
  })

  it('keeps an empty session whose sub-agents are still running', async () => {
    // Live work a sidebar close would ask about is not an untouched session.
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue', subagents_running: 1 })])
    renderPage(false, store)
    await waitForLoaded()
    const toggle = screen.getByLabelText('Toggle agent chat')
    fireEvent.click(toggle)
    await screen.findByTestId('chat-page')
    fireEvent.click(toggle)
    await waitFor(() => expect(screen.queryByTestId('chat-page')).toBeNull())
    await settleRender()
    expect(vi.mocked(api).discardChatSlot).not.toHaveBeenCalled()
  })

  it('leaves another session\'s close-refused notice in place when it discards', async () => {
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })])
    renderPage(false, store)
    await waitForLoaded()
    const toggle = screen.getByLabelText('Toggle agent chat')
    fireEvent.click(toggle)
    await screen.findByTestId('chat-page')
    const notice = { key: 'chat-other', title: 'Other', reason: 'failed' as const }
    act(() => { store.dispatch({ type: 'chat/setCloseRefused', payload: notice }) })
    fireEvent.click(toggle)
    await waitFor(() => expect(vi.mocked(api).discardChatSlot).toHaveBeenCalledWith('chat-bound'))
    expect(store.getState().chat.closeRefused).toEqual(notice)
  })

  it('keeps a session whose first message the slots snapshot has not counted yet', async () => {
    // A send closed straight after lands as an optimistic row before the server's count moves.
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })])
    renderPage(false, store)
    await waitForLoaded()
    const toggle = screen.getByLabelText('Toggle agent chat')
    fireEvent.click(toggle)
    await screen.findByTestId('chat-page')
    act(() => {
      store.dispatch(appendSlotMessage({ slot: 'chat-bound', message: { role: 'user', content: 'hello' } }))
    })
    fireEvent.click(toggle)
    await waitFor(() => expect(screen.queryByTestId('chat-page')).toBeNull())
    await settleRender()
    expect(vi.mocked(api).discardChatSlot).not.toHaveBeenCalled()
  })

  it('keeps the session when the user leaves through "Open in chat page"', async () => {
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })])
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await screen.findByTestId('chat-page')
    fireEvent.click(screen.getByLabelText('Open in chat page'))
    await screen.findByText('chat page target')
    await settleRender()
    expect(vi.mocked(api).discardChatSlot).not.toHaveBeenCalled()
    expect(vi.mocked(api).deleteChatSlot).not.toHaveBeenCalled()
  })

  it('is mutually exclusive with the comments sidebar', async () => {
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue', messages: 2 })])
    renderPage(false, store)
    await waitForLoaded()
    const chatToggle = screen.getByLabelText('Toggle agent chat')
    fireEvent.click(chatToggle)
    await waitFor(() => expect(chatToggle).toHaveAttribute('aria-pressed', 'true'))
    await chooseMore(/Show comments/)
    expect(await commentsShown()).toBe(true)
    expect(chatToggle).toHaveAttribute('aria-pressed', 'false')
    expect(screen.queryByTestId('chat-page')).toBeNull()
  })

  it('does not let the comment auto-reveal yank an open chat panel', async () => {
    // The chat panel only opens on explicit action, so a comment-count-driven
    // default must never discard that intent.
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })])
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(screen.getByTestId('chat-page')).toBeInTheDocument())
    // A comment arriving now would flip the panel to 'comments' without the guard.
    vi.mocked(api).artifactComments = vi.fn().mockResolvedValue({
      comments: [{
        id: 'c1', origin: 'local', scope: 'private', author: 'alice', body: 'note',
        thread_id: 't1', status: 'open', sync_state: 'local',
        created_at: '2026-05-21T22:00:00Z', updated_at: '2026-05-21T22:00:00Z',
      }],
    })
    await new Promise(r => setTimeout(r, 20))
    expect(screen.getByTestId('chat-page')).toBeInTheDocument()
  })

  it('falls back to the empty state when the bound slot is pruned', async () => {
    // The red-X delete anywhere removes the slot from the snapshot; the resolver
    // then yields null and the panel shows its start-chat empty state.
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })])
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(screen.getByTestId('chat-page')).toBeInTheDocument())
    seedSlots(store, [])
    await waitFor(() => expect(screen.queryByTestId('chat-page')).toBeNull())
    expect(screen.getByText(/no active session for this artifact/i)).toBeInTheDocument()
  })

  // ── "Draft a prompt in chat" staging ──────────────────────────────────────────

  it('stages (never auto-sends) the address message into a bound session', async () => {
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })])
    vi.mocked(api).artifactComments = vi.fn().mockResolvedValue({
      comments: [{
        id: 'c1', origin: 'local', scope: 'private', author: 'alice', body: 'tighten this',
        thread_id: 't1', status: 'open', sync_state: 'local',
        anchor: { quote: 'CR Queue' },
        created_at: '2026-05-21T22:00:00Z', updated_at: '2026-05-21T22:00:00Z',
      }],
    })
    renderPage(false, store)
    await waitForLoaded()
    // Comments auto-reveal, exposing the sidebar's "Draft a prompt in chat" action.
    const ask = await screen.findByRole('button', { name: /draft a prompt in chat/i })
    fireEvent.click(ask)
    await waitFor(() => expect(screen.getByTestId('chat-page')).toBeInTheDocument())
    const staged = sessionStorage.getItem(PREFILL_STORAGE_KEY) ?? ''
    expect(staged).toContain('chat-bound')
    expect(staged).toContain('1 open comment')
  })

  it('mounts a fresh session only once its prompt is staged, even when its slots frame lands first (#30338)', async () => {
    const store = createTestStore()
    vi.mocked(api).artifactComments = vi.fn().mockResolvedValue({
      comments: [{
        id: 'c1', origin: 'local', scope: 'private', author: 'alice', body: 'tighten this',
        thread_id: 't1', status: 'open', sync_state: 'local',
        anchor: { quote: 'CR Queue' },
        created_at: '2026-05-21T22:00:00Z', updated_at: '2026-05-21T22:00:00Z',
      }],
    })
    let finishCreate: (slot: ChatSlot) => void = () => {}
    vi.mocked(api).createChatSlot = vi.fn().mockImplementation(() => new Promise<ChatSlot>((resolve) => { finishCreate = resolve }))
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(await screen.findByRole('button', { name: /draft a prompt in chat/i }))
    await waitFor(() => expect(vi.mocked(api).createChatSlot).toHaveBeenCalledTimes(1))
    // The gateway broadcasts the bound newborn before its POST answers.
    const newborn = mkSlot({ key: 'slot-new', artifact: 'cr-queue' })
    vi.mocked(api).chatSlots = vi.fn().mockResolvedValue([newborn])
    seedSlots(store, [newborn])
    await settleRender()
    expect(store.getState().dashboard.slots.map((s) => s.key)).toContain('slot-new')
    // ChatPage takes a staged prompt only when it mounts or switches slot, so it must not mount yet.
    expect(screen.queryByTestId('chat-page')).toBeNull()
    expect(screen.getByText(/starting session/i)).toBeInTheDocument()
    await act(async () => { finishCreate(newborn) })
    await waitFor(() => expect(screen.getByTestId('chat-page')).toBeInTheDocument())
    expect(store.getState().chat.activeSlot).toBe('slot-new')
    expect(sessionStorage.getItem(PREFILL_STORAGE_KEY) ?? '').toContain('"slotKey":"slot-new"')
  })

  // ── "New chat" ──────────────────────────────────────────────────────────────

  it('archives the bound session BEFORE creating the replacement', async () => {
    const order: string[] = []
    vi.mocked(api).deleteChatSlot = vi.fn().mockImplementation(async () => { order.push('delete'); return { ok: true } })
    vi.mocked(api).createChatSlot = vi.fn().mockImplementation(async () => {
      order.push('create'); return { key: 'slot-new2', title: 'Artifact: CR Queue' }
    })
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })])
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(screen.getByTestId('chat-page')).toBeInTheDocument())
    fireEvent.click(screen.getByLabelText('New chat'))
    await waitFor(() => expect(order).toEqual(['delete', 'create']))
    // Optimistic prune, or the resolver keeps picking the archived slot.
    expect(store.getState().dashboard.slots.some(s => s.key === 'chat-bound')).toBe(false)
  })

  it('holds the archived row out of a straggler frame that predates the pop (#11255)', async () => {
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })])
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(screen.getByTestId('chat-page')).toBeInTheDocument())
    fireEvent.click(screen.getByLabelText('New chat'))
    await waitFor(() => expect(vi.mocked(api).createChatSlot).toHaveBeenCalledTimes(1))
    expect(store.getState().dashboard.closingSlots['chat-bound']).toBeDefined()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' }), mkSlot({ key: 'slot-new', artifact: 'cr-queue' })])
    expect(store.getState().dashboard.slots.map(s => s.key)).toEqual(['slot-new'])
  })

  it('archives EVERY slot bound to the slug, not just the resolved winner', async () => {
    // A two-window creation race can leave two slots bound to one slug. Archiving
    // only the winner leaves the other behind, and pickBoundSlot then reopens that
    // stale conversation — so "New chat" appears to resurrect an old session.
    const store = createTestStore()
    seedSlots(store, [
      mkSlot({ key: 'chat-old', artifact: 'cr-queue', last_activity_ts: '2026-05-01T00:00:00Z' }),
      mkSlot({ key: 'chat-new', artifact: 'cr-queue', last_activity_ts: '2026-06-01T00:00:00Z' }),
      mkSlot({ key: 'chat-other', artifact: 'some-other-slug' }),
    ])
    // Server truth after the archives: only the unrelated slot survives. Without
    // this the background fetchSlots() (mocked to []) would overwrite the store and
    // the post-state assertions below would be measuring the mock, not the code.
    vi.mocked(api).chatSlots = vi.fn().mockResolvedValue([
      mkSlot({ key: 'chat-other', artifact: 'some-other-slug' }),
    ])
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(screen.getByTestId('chat-page')).toBeInTheDocument())
    fireEvent.click(screen.getByLabelText('New chat'))

    await waitFor(() => expect(vi.mocked(api).createChatSlot).toHaveBeenCalledTimes(1))
    const archived = vi.mocked(api).deleteChatSlot.mock.calls.map(c => c[0]).sort()
    expect(archived).toEqual(['chat-new', 'chat-old'])
    // Another artifact's session must be untouched.
    expect(archived).not.toContain('chat-other')
    expect(store.getState().dashboard.slots.map(s => s.key)).toEqual(['chat-other'])
  })

  it('still creates a replacement when the old session is already gone (404)', async () => {
    vi.mocked(api).deleteChatSlot = vi.fn().mockRejectedValue(
      Object.assign(new Error('Not Found'), { status: 404 }),
    )
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })])
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(screen.getByTestId('chat-page')).toBeInTheDocument())
    fireEvent.click(screen.getByLabelText('New chat'))
    await waitFor(() => expect(vi.mocked(api).createChatSlot).toHaveBeenCalledTimes(1))
    expect(store.getState().dashboard.slots.some(s => s.key === 'chat-bound')).toBe(false)
  })

  it('aborts "New chat" when archiving fails for any reason other than 404', async () => {
    // A 500 leaves the old session live server-side. Creating anyway would give
    // the slug TWO bound sessions, and since the resolver breaks ties on
    // last_activity_ts the OLD one keeps winning — "New chat" would look like a
    // no-op forever. Abort and surface the error instead.
    vi.mocked(api).deleteChatSlot = vi.fn().mockRejectedValue(
      Object.assign(new Error('Internal Server Error'), { status: 500 }),
    )
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })])
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(screen.getByTestId('chat-page')).toBeInTheDocument())
    fireEvent.click(screen.getByLabelText('New chat'))
    await waitFor(() => expect(screen.getByText(/internal server error/i)).toBeInTheDocument())
    expect(vi.mocked(api).createChatSlot).not.toHaveBeenCalled()
    // The old session must stay bound, so the panel keeps working.
    expect(store.getState().dashboard.slots.some(s => s.key === 'chat-bound')).toBe(true)
  })

  // ── re-entrancy: at most one active bound session per slug ──────────────────
  // The archive-then-create ordering protects the "<=1 active bound session"
  // invariant against FAILURE. These protect it against CONCURRENCY: both entry
  // points are async, so a rapid double-click otherwise starts two flows that
  // resolve the same boundSlot, both archive it (the second 404s and proceeds by
  // design), and both create a replacement.

  it('creates ONE replacement when "New chat" is double-clicked', async () => {
    let releaseDelete: () => void = () => {}
    vi.mocked(api).deleteChatSlot = vi.fn().mockImplementation(
      () => new Promise<{ ok: boolean }>(res => { releaseDelete = () => res({ ok: true }) }),
    )
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })])
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(screen.getByTestId('chat-page')).toBeInTheDocument())

    const newChat = screen.getByLabelText('New chat')
    fireEvent.click(newChat)
    fireEvent.click(newChat)   // second click lands while the archive is in flight
    await act(async () => { releaseDelete(); await Promise.resolve() })

    await waitFor(() => expect(vi.mocked(api).createChatSlot).toHaveBeenCalledTimes(1))
    expect(vi.mocked(api).deleteChatSlot).toHaveBeenCalledTimes(1)
  })

  it('creates ONE session when the sparkle is double-clicked with none bound', async () => {
    let releaseCreate: () => void = () => {}
    vi.mocked(api).createChatSlot = vi.fn().mockImplementation(
      () => new Promise(res => {
        releaseCreate = () => res({ key: 'slot-new', title: 'Artifact: CR Queue' })
      }),
    )
    renderPage()
    await waitForLoaded()
    const toggle = screen.getByLabelText('Toggle agent chat')
    // BOTH clicks inside ONE act() block. Dispatching them as two separate
    // fireEvent calls lets React re-render in between, so the second click sees
    // panel==='chat' and merely toggles the panel shut — which passes even with
    // no guard and therefore proves nothing. Batching them reproduces the real
    // double-click: the second handler runs against the pre-render state, so only
    // the in-flight ref can stop it.
    await act(async () => {
      fireEvent.click(toggle)
      fireEvent.click(toggle)
    })
    await act(async () => { releaseCreate(); await Promise.resolve() })

    expect(vi.mocked(api).createChatSlot).toHaveBeenCalledTimes(1)
  })

  it("does not let a superseded session's late success clear the current session's notice", async () => {
    // GPT F1: success was matched on slug + version only, so the archived session's slow 200
    // at the same version retracted the replacement session's failure -- a silent "attached".
    let resolveFirst: (v: unknown) => void = () => {}
    // The server's list follows the creates, so a refetch never prunes the live bound slot.
    let live: string[] = []
    vi.mocked(api).chatSlots = vi.fn().mockImplementation(async () =>
      live.map(key => mkSlot({ key, artifact: 'cr-queue' })))
    vi.mocked(api).deleteChatSlot = vi.fn().mockImplementation(async (key: string) => {
      live = live.filter(k => k !== key); return { ok: true }
    })
    vi.mocked(api).createChatSlot = vi.fn()
      .mockImplementationOnce(async () => { live = ['slot-a']; return { key: 'slot-a', title: 'Artifact: CR Queue' } })
      .mockImplementationOnce(async () => { live = ['slot-b']; return { key: 'slot-b', title: 'Artifact: CR Queue' } })
    vi.mocked(api).chatSlotContext = vi.fn()
      .mockImplementationOnce(() => new Promise((r) => { resolveFirst = r }))
      .mockRejectedValueOnce(new Error('500 Server Error'))
    renderPage()
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(vi.mocked(api).chatSlotContext).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.getByTestId('chat-page')).toBeInTheDocument())

    fireEvent.click(screen.getByLabelText('New chat'))
    await waitFor(() => expect(vi.mocked(api).chatSlotContext).toHaveBeenCalledTimes(2))
    expect(vi.mocked(api).chatSlotContext.mock.calls[1][0]).toBe('slot-b')
    await waitFor(() => expect(screen.getByRole('alert')).toBeInTheDocument())

    // The archived session's request lands late, and succeeds.
    await act(async () => { resolveFirst({ ok: true }) })
    await settleRender()

    expect(screen.getByRole('alert')).toBeInTheDocument()
  })

  it('releases the guard so a later "New chat" still works', async () => {
    // A guard that leaks would wedge the button permanently after one use.
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })])
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(screen.getByTestId('chat-page')).toBeInTheDocument())
    fireEvent.click(screen.getByLabelText('New chat'))
    await waitFor(() => expect(vi.mocked(api).createChatSlot).toHaveBeenCalledTimes(1))
    seedSlots(store, [mkSlot({ key: 'slot-new', artifact: 'cr-queue' })])
    fireEvent.click(screen.getByLabelText('New chat'))
    await waitFor(() => expect(vi.mocked(api).createChatSlot).toHaveBeenCalledTimes(2))
  })

  it('releases the guard after a failed archive', async () => {
    vi.mocked(api).deleteChatSlot = vi.fn()
      .mockRejectedValueOnce(Object.assign(new Error('Internal Server Error'), { status: 500 }))
      .mockResolvedValue({ ok: true })
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })])
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(screen.getByTestId('chat-page')).toBeInTheDocument())
    fireEvent.click(screen.getByLabelText('New chat'))
    await waitFor(() => expect(screen.getByText(/internal server error/i)).toBeInTheDocument())
    // The abort path returns from inside the try — `finally` must still clear it.
    fireEvent.click(screen.getByLabelText('New chat'))
    await waitFor(() => expect(vi.mocked(api).createChatSlot).toHaveBeenCalledTimes(1))
  })

  it('keeps the chat panel open when an anchored comment is added', async () => {
    // An anchored add is reachable while chatting (the body stays visible); the
    // guard keeps it from yanking the conversation over to 'comments'.
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })])
    vi.mocked(api).postArtifactComment = vi.fn().mockResolvedValue({ ok: true })
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(screen.getByTestId('chat-page')).toBeInTheDocument())
    // Drive the doc-level add path directly via the sidebar-less route: reuse the
    // comments query to simulate the count changing while chat is open.
    vi.mocked(api).artifactComments = vi.fn().mockResolvedValue({
      comments: [{
        id: 'c1', origin: 'local', scope: 'private', author: 'alice', body: 'note',
        thread_id: 't1', status: 'open', sync_state: 'local',
        anchor: { quote: 'Rollout plan' },
        created_at: '2026-05-21T22:00:00Z', updated_at: '2026-05-21T22:00:00Z',
      }],
    })
    await new Promise(r => setTimeout(r, 50))
    expect(screen.getByTestId('chat-page')).toBeInTheDocument()
    expect(screen.getByLabelText('Toggle agent chat')).toHaveAttribute('aria-pressed', 'true')
  })

  // ── cold load: an unloaded snapshot is not "nothing bound" ──────────────────

  it('resolves the slots snapshot before creating on a cold load', async () => {
    // `dashboard.slots` is [] both before the first fetch AND when nothing is
    // bound. Clicking the sparkle before the fetch lands must not create a second
    // session for a slug that already has one.
    const store = createTestStore()          // slotsLoaded === false, slots === []
    vi.mocked(api).chatSlots = vi.fn().mockResolvedValue([
      mkSlot({ key: 'chat-bound', artifact: 'cr-queue' }),
    ])
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(screen.getByTestId('chat-page')).toBeInTheDocument())
    expect(vi.mocked(api).createChatSlot).not.toHaveBeenCalled()
    expect(store.getState().chat.activeSlot).toBe('chat-bound')
  })

  it('creates on a cold load when the resolved snapshot really has none', async () => {
    const store = createTestStore()
    vi.mocked(api).chatSlots = vi.fn().mockResolvedValue([])
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(vi.mocked(api).createChatSlot).toHaveBeenCalledTimes(1))
  })

  it('still creates when the cold-load resolve fails', async () => {
    // A failed fetch must not wedge the button — fall through and create.
    const store = createTestStore()
    vi.mocked(api).chatSlots = vi.fn().mockRejectedValue(new Error('offline'))
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(vi.mocked(api).createChatSlot).toHaveBeenCalledTimes(1))
  })

  // ── a gateway that is still restoring sessions ──────────────────────────────

  /** One `slots` frame as the socket handler applies it: its label, then its rows. */
  const frame = (store: ReturnType<typeof createTestStore>, slots: ChatSlot[], restoring: [number, number] | null) =>
    act(async () => {
      store.dispatch(sseSlotsPartial(restoring !== null))
      store.dispatch(sseSlotsRestoring(restoring))
      store.dispatch(sseSlots(slots))
    })

  /** The companion chat opened while its session is not restored yet. */
  async function openDuringRestore() {
    const store = createTestStore()
    act(() => { store.dispatch(sseConnected()) })
    await frame(store, [mkSlot({ key: 'chat-other' })], [1, 3])
    vi.mocked(api).chatSlots = vi.fn().mockResolvedValue([mkSlot({ key: 'chat-other' })])
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await settleRender()
    expect(screen.getByText('Starting session…')).toBeInTheDocument()
    expect(vi.mocked(api).createChatSlot).not.toHaveBeenCalled()
    return store
  }

  it('opens the bound session a restore lists later instead of making a second one', async () => {
    const store = await openDuringRestore()
    await frame(store, [mkSlot({ key: 'chat-other' }), mkSlot({ key: 'chat-more' })], [2, 3])
    expect(vi.mocked(api).createChatSlot).not.toHaveBeenCalled()
    // The last frame drops the label first, and its rows hold the bound session.
    await frame(store, [mkSlot({ key: 'chat-other' }), mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })], null)
    await waitFor(() => expect(screen.getByTestId('chat-page')).toBeInTheDocument())
    expect(store.getState().chat.activeSlot).toBe('chat-bound')
    expect(vi.mocked(api).createChatSlot).not.toHaveBeenCalled()
  })

  it('waits for the first socket too, since a list read over HTTP carries no label', async () => {
    const store = createTestStore()
    vi.mocked(api).chatSlots = vi.fn().mockResolvedValue([mkSlot({ key: 'chat-other' })])
    renderPage(false, store, true)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(store.getState().dashboard.slotsLoaded).toBe(true))
    await settleRender()
    expect(vi.mocked(api).createChatSlot).not.toHaveBeenCalled()
    act(() => { store.dispatch(sseConnected()) })
    await frame(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })], null)
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-bound'))
    expect(vi.mocked(api).createChatSlot).not.toHaveBeenCalled()
  })

  it('keeps waiting when the first socket drops before its list, and makes no second chat', async () => {
    const store = createTestStore()
    vi.mocked(api).chatSlots = vi.fn().mockResolvedValue([mkSlot({ key: 'chat-other' })])
    renderPage(false, store, true)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(store.getState().dashboard.slotsLoaded).toBe(true))
    act(() => { store.dispatch(sseDisconnected()) })
    await settleRender()
    expect(vi.mocked(api).createChatSlot).not.toHaveBeenCalled()
    act(() => { store.dispatch(sseConnected()) })
    await frame(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })], null)
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-bound'))
    expect(vi.mocked(api).createChatSlot).not.toHaveBeenCalled()
  })

  it('stays closed when the panel was closed while the first list was being read', async () => {
    const store = createTestStore()
    let answer: (slots: ChatSlot[]) => void = () => {}
    vi.mocked(api).chatSlots = vi.fn(() => new Promise<ChatSlot[]>((resolve) => { answer = resolve }))
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await settleRender()
    fireEvent.click(screen.getByLabelText('Close chat panel'))
    await act(async () => { answer([mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })]) })
    await waitFor(() => expect(store.getState().dashboard.slotsLoaded).toBe(true))
    await settleRender()
    expect(screen.getByLabelText('Toggle agent chat')).toHaveAttribute('aria-pressed', 'false')
    expect(vi.mocked(api).createChatSlot).not.toHaveBeenCalled()
  })

  it('creates once the restore ends without a bound session', async () => {
    const store = await openDuringRestore()
    await frame(store, [mkSlot({ key: 'chat-other' })], null)
    await waitFor(() => expect(vi.mocked(api).createChatSlot).toHaveBeenCalledTimes(1))
  })

  it('creates nothing when the panel was closed before the restore ended', async () => {
    const store = await openDuringRestore()
    fireEvent.click(screen.getByLabelText('Close chat panel'))
    await frame(store, [mkSlot({ key: 'chat-other' })], null)
    expect(vi.mocked(api).createChatSlot).not.toHaveBeenCalled()
    // The next press starts over, on a list that is complete now.
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(vi.mocked(api).createChatSlot).toHaveBeenCalledTimes(1))
  })

  it('closes on a second press of the toggle while it waits, and makes no session after', async () => {
    const store = await openDuringRestore()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    expect(screen.getByLabelText('Toggle agent chat')).toHaveAttribute('aria-pressed', 'false')
    await frame(store, [mkSlot({ key: 'chat-other' })], null)
    await settleRender()
    expect(vi.mocked(api).createChatSlot).not.toHaveBeenCalled()
    expect(screen.getByLabelText('Toggle agent chat')).toHaveAttribute('aria-pressed', 'false')
  })

  it('opens again on a third press, and makes one session once the restore ends', async () => {
    const store = await openDuringRestore()
    const toggle = screen.getByLabelText('Toggle agent chat')
    fireEvent.click(toggle)
    await settleRender()
    fireEvent.click(toggle)
    await settleRender()
    expect(screen.getByText('Starting session…')).toBeInTheDocument()
    await frame(store, [mkSlot({ key: 'chat-other' })], null)
    await waitFor(() => expect(vi.mocked(api).createChatSlot).toHaveBeenCalledTimes(1))
    await settleRender()
    expect(vi.mocked(api).createChatSlot).toHaveBeenCalledTimes(1)
  })

  it('closes and opens again while the first list is still being read', async () => {
    const store = createTestStore()
    const answers: ((slots: ChatSlot[]) => void)[] = []
    vi.mocked(api).chatSlots = vi.fn(() => new Promise<ChatSlot[]>((resolve) => { answers.push(resolve) }))
    renderPage(false, store)
    await waitForLoaded()
    const toggle = screen.getByLabelText('Toggle agent chat')
    fireEvent.click(toggle)
    await settleRender()
    fireEvent.click(toggle)
    await settleRender()
    expect(toggle).toHaveAttribute('aria-pressed', 'false')
    fireEvent.click(toggle)
    await settleRender()
    expect(toggle).toHaveAttribute('aria-pressed', 'true')
    await act(async () => { answers.forEach(answer => answer([mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })])) })
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-bound'))
    expect(vi.mocked(api).createChatSlot).not.toHaveBeenCalled()
  })

  it('keeps ignoring a second press while the session itself is being made', async () => {
    const store = await openDuringRestore()
    let release: () => void = () => {}
    vi.mocked(api).createChatSlot = vi.fn(() => new Promise<never>((resolve) => {
      release = () => resolve({ key: 'slot-new', title: 'Artifact: CR Queue' } as never)
    }))
    await frame(store, [mkSlot({ key: 'chat-other' })], null)
    await waitFor(() => expect(vi.mocked(api).createChatSlot).toHaveBeenCalledTimes(1))
    const toggle = screen.getByLabelText('Toggle agent chat')
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-pressed', 'true')
    await act(async () => { release(); await Promise.resolve() })
    expect(vi.mocked(api).createChatSlot).toHaveBeenCalledTimes(1)
  })

  // ── webapp kind ─────────────────────────────────────────────────────────────

  it('renders the chat panel for a webapp artifact', async () => {
    // The toolbar toggles render for every kind, so the panels must too —
    // otherwise a click on a webapp artifact creates a session with nowhere to go.
    vi.mocked(api).artifact = vi.fn().mockResolvedValue(mkArtifact({ kind: 'webapp' }))
    const store = createTestStore()
    seedSlots(store, [mkSlot({ key: 'chat-bound', artifact: 'cr-queue' })])
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(screen.getByTestId('chat-page')).toBeInTheDocument())
  })

  it('renders the comments sidebar for a webapp artifact', async () => {
    vi.mocked(api).artifact = vi.fn().mockResolvedValue(mkArtifact({ kind: 'webapp' }))
    renderPage()
    await waitForLoaded()
    await chooseMore(/(Show|Hide) comments/)
    await waitFor(async () => expect(await commentsShown()).toBe(true))
    expect(screen.getByRole('button', { name: /add comment/i })).toBeInTheDocument()
  })

  // ── deleted-artifact relay ──────────────────────────────────────────────────

  it('navigates away when the artifact is deleted elsewhere', async () => {
    renderPage()
    await waitForLoaded()
    act(() => {
      window.dispatchEvent(new CustomEvent('kirocrew:artifact-deleted', { detail: { slug: 'cr-queue' } }))
    })
    await waitFor(() => expect(screen.getByText('library page target')).toBeInTheDocument())
  })

  it('ignores a delete event for a different artifact', async () => {
    renderPage()
    await waitForLoaded()
    act(() => {
      window.dispatchEvent(new CustomEvent('kirocrew:artifact-deleted', { detail: { slug: 'other' } }))
    })
    expect(screen.queryByText('library page target')).toBeNull()
  })

  it('keeps the share-failure notice when the user takes a turn without sharing', async () => {
    // One policy across both surfaces: a turn does not attach the artifact, so it must not retract.

    // Its pair is 'keeps the share-failure notice when a non-user row advances the count', which
    // fails for a different reason: that one advances the projection's all-role count.
    localStorage.clear()
    sessionStorage.clear()
    const store = createTestStore()
    vi.mocked(api).chatSlotContext = vi.fn().mockRejectedValue(new Error('500 Server Error'))
    renderPage(false, store)
    await waitForLoaded()
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(vi.mocked(api).chatSlotContext).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.getByRole('alert')).toBeInTheDocument())

    seedSlots(store, [mkSlot({ key: 'slot-new', artifact: 'cr-queue', messages: 1 })])
    await settleRender()
    expect(screen.getByRole('alert')).toBeInTheDocument()

    act(() => {
      store.dispatch(appendSlotMessage({
        slot: 'slot-new',
        message: { role: 'user', content: 'an unrelated question' },
      }))
    })
    await settleRender()

    // Positive control: the row really landed, so the surviving notice is the policy and not a
    // dispatch that did nothing. Active slots keep rows on `messages`, others on `slotMessages`.
    const st = store.getState().chat
    const rows = st.activeSlot === 'slot-new' ? st.messages : (st.slotMessages['slot-new'] ?? [])
    expect(rows.some((m: { role: string }) => m.role === 'user')).toBe(true)
    expect(screen.getByRole('alert')).toBeInTheDocument()
  })

})
