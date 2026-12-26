/**
 * Isolated capture entry for the Crew Members page.
 *
 * Mounts the REAL MembersPage against the real stylesheet, theme tokens and
 * live i18n catalog. API responses come from the capture script's route
 * interception (gateway-free); this entry only seeds what the page reads
 * from the store — the live `slots` frames that drive the presence dots.
 *
 * Scenes via query string: ?theme=dark|light — the script drives the page
 * itself (clicking a REAL roster row opens the thread), so a frame documents
 * the shipped wiring, not forced component state.
 *   ?route=<path>   the router's initial entry (default /members), so a frame
 *                   can arrive by deep link (`/members?member=ghost`).
 *   ?nav=1          mount a one-line caption bar printing the live
 *                   pathname+search (the address bar is outside the capture),
 *                   with a Back button that pops the router's history, and a
 *                   stand-in `/elsewhere` route so a frame can show where one
 *                   Back lands after switching members on /members.
 *
 * The `capture:frame` kinds a script can fire after mount are listed at the
 * listener below; `recency` is the one a recording of the Recent sort needs.
 */
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from 'react-router-dom'

import MembersPage from '../src/pages/members/MembersPage'
import { ThemeProvider } from '../src/hooks/useTheme'
import { initI18n } from '../src/i18n/all'
import { store } from '../src/store'
import { sseSlots } from '../src/store/dashboardSlice'
import { appendSlotMessage, selectSlotMessages, setQuestionCard, setSlotStatusDetail, sseChatMessage, sseSideResult } from '../src/store/chatSlice'
import { memberProjectionStore } from '../src/state/memberProjectionStore'
import { installScrollReveal } from '../src/lib/scrollReveal'
import { stageDashboardDraft } from '../src/pages/members/crewDashboardStage'
import '../src/index.css'

/** The two store frames the capture script needs to fire AFTER the page is up
 *  (to photograph a transition, or a server echo the gateway-free harness has
 *  no WebSocket to deliver): the tool frame that makes radar's thread busy,
 *  and the `steer_push` echo that confirms a steer. Same reducers the WS drives. */
function busyFrame(slot: string) {
  return sseChatMessage({ slot, role: 'tool', content: '🔧 gh issue list --state open', ts: '2026-08-27T01:00:06Z', meta: { kind: 'shell' } })
}
window.addEventListener('capture:frame', (e) => {
  const d = (e as CustomEvent<{
    kind: string
    slot: string
    text?: string
    sendId?: string
    slug?: string
    ts?: number
    seq?: number
  }>).detail
  if (d.kind === 'busy') store.dispatch(busyFrame(d.slot))
  // A Dashboard prompt clicked for radar (the Dashboard tab's own path): the
  // draft lands in radar's chat and the Bot page shows that chat.
  if (d.kind === 'dashboard-prompt') stageDashboardDraft(d.slot, 'radar', d.text ?? '', false)
  // The live status a running tool call sets (the WebSocket's status frame):
  // its agent-written purpose is what the pill and the status lines read.
  // A blocked ask_question card for the slot (the WebSocket's question frame).
  if (d.kind === 'question') store.dispatch(setQuestionCard({ slot: d.slot, ask_id: 'ask-capture', questions: [{ question: d.text ?? '', header: 'VERSION', options: [{ label: 'Patch', description: '' }, { label: 'Minor', description: '' }], multiSelect: false }] as never }))
  if (d.kind === 'tool-status') store.dispatch(setSlotStatusDetail({ slot: d.slot, kind: 'tool', purpose: d.text ?? '' }))
  // radar's turn has ended (the slots frame a stop delivers): the crewmate
  // reads idle, for a frame whose action follows a stop.
  // radar's turn waits on the reader: an approval and a question (the slots frame).
  if (d.kind === 'waiting') store.dispatch(sseSlots([{ key: d.slot, title: 'Radar', messages: 4, running: true, pending_approval: true, waiting_for_input: true, mode: 'member', agent: 'radar' }] as never))
  // Its chat's last reply came after the owner's newest home post (10:40).
  if (d.kind === 'idle') store.dispatch(sseSlots([{ key: d.slot, title: 'Radar', messages: 4, running: false, mode: 'member', agent: 'radar', last_agent_ts: '2026-12-16T10:41:05Z' }]))
  // A piece of radar's reply as it streams in (the WebSocket's `chunk` frame).
  if (d.kind === 'chunk') store.dispatch(sseChatMessage({ slot: d.slot, role: 'chunk', content: d.text ?? '' }))
  // No turn runs, but the gateway is preparing a message for the thread (the
  // slots frame's `preparing`); `landed` is the frame that clears it, with the
  // prepared reply arriving as an ordinary assistant row.
  if (d.kind === 'preparing') store.dispatch(sseSlots([{ key: d.slot, title: 'Radar', messages: 4, running: false, preparing: true, mode: 'member', agent: 'radar' }] as never))
  if (d.kind === 'landed') {
    store.dispatch(sseChatMessage({ slot: d.slot, role: 'assistant', content: d.text ?? '', ts: new Date().toISOString() }))
    store.dispatch(sseSlots([{ key: d.slot, title: 'Radar', messages: 5, running: false, preparing: false, mode: 'member', agent: 'radar' }] as never))
  }
  // A pushed `member_projection` roster frame, the way the WebSocket delivers
  // one: this is how a crewmate's recency advances on the user's own send
  // without a roster refetch, so a recording of the Recent sort reordering has
  // to arrive through the same door rather than through a re-fetched roster.
  if (d.kind === 'recency' && d.slug) {
    memberProjectionStore.apply(
      d.slug,
      'roster',
      { name: d.slug, slug: d.slug, last_active_ts: d.ts ?? Date.now() / 1000 },
      d.seq ?? 5,
    )
  }
  // The side chat's result frames for a question asked by `/side`: the user
  // row and the answer, the way the WebSocket delivers `side_result`.
  if (d.kind === 'side-echo') {
    store.dispatch(sseSideResult({ slot: d.slot, run_id: 'side-run-1', role: 'user', content: d.text ?? '' }))
    store.dispatch(sseSideResult({ slot: d.slot, run_id: 'side-run-1', role: 'assistant', content: 'Two PRs merged since your last look: #4211 and #4213.', final: true }))
  }
  if (d.kind === 'steer-echo') {
    // The server echoes the sendId it received in the POST's meta; mirror that
    // by reusing the id of the slot's latest optimistic steer bubble, so the
    // echo reconciles the bubble in place exactly as production does.
    const rows = selectSlotMessages(store.getState(), d.slot)
    const optimistic = [...rows].reverse().find(m => m.role === 'user' && m.meta?.steer && m.meta?.optimistic)
    const sendId = d.sendId ?? (typeof optimistic?.meta?.sendId === 'string' ? optimistic.meta.sendId : undefined)
    store.dispatch(appendSlotMessage({
      slot: d.slot,
      message: { role: 'user', content: d.text ?? '', cls: 'msg msg-u', ts: new Date().toISOString(), meta: { steer: true, steerState: 'consumed', ...(sendId ? { sendId } : {}) } },
    }))
  }
})

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
const route = params.get('route') || '/members'
const nav = params.get('nav') === '1'
// ?busy=1 — radar's DM THREAD has a turn running (not just the roster's
// presence dot): the same WS frame a live tool step delivers flips the
// member slot's stream state, which is what the pane's composer reads to
// decide its busy affordance. Documents the steer-only composer.
const busy = params.get('busy') === '1'
// ?subagents=1 — radar's turn runs on the server with sub-agents out, but no
// live frame has reached this tab yet: the stream state still reads idle.
const subagents = params.get('subagents') === '1'
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')
// ThemeProvider reads its cache from storage; without these it would resolve
// its own default and repaint over the ?theme= the frame asked for.
localStorage.setItem('mc-theme', theme)
localStorage.setItem('mc-color-theme', 'kiro')

// Live presence rides the WS `slots` frames; seed the same shape so the
// Radar dot renders "working" from the store, not from the roster snapshot.
// The worker rows carry `created_by: 'member-radar'` — the durable birth
// attribution the drawer's "Driving sessions" block filters on — in each of
// the four states its status dot distinguishes, plus a fifth-and-beyond to
// exercise the fold (DRIVING_VISIBLE = 5). `other` belongs to another
// member and must NOT appear under radar.
const now = Date.now()
const iso = (minutesAgo: number) => new Date(now - minutesAgo * 60_000).toISOString()
store.dispatch(
  sseSlots([
    {
      key: 'member-radar',
      title: 'Radar',
      messages: 4,
      running: true,
      ...(subagents ? { subagents_running: true } : {}),
      mode: 'member',
      agent: 'radar',
    },
    { key: 'chat-1-w1', title: 'Fix #4213 · sidebar drop misses folder', messages: 41, running: true, pending_approval: true, created_by: 'member-radar', created: iso(50), last_turn_ts: iso(1) },
    { key: 'chat-1-w2', title: 'Triage: seven fresh candidates', messages: 18, running: true, created_by: 'member-radar', created: iso(40), last_turn_ts: iso(3) },
    { key: 'chat-1-w3', title: 'Investigate #4187 disposition enforcement', messages: 9, running: false, needs_input: true, created_by: 'member-radar', created: iso(35), last_turn_ts: iso(12) },
    { key: 'chat-1-w4', title: 'Re-triage needs-investigation backlog', messages: 27, running: false, created_by: 'member-radar', created: iso(120), last_turn_ts: iso(45) },
    { key: 'chat-1-w5', title: 'Bundle size gate unblocker', messages: 6, running: false, created_by: 'member-radar', created: iso(180), last_turn_ts: iso(90) },
    { key: 'chat-1-w6', title: 'Weekly fix-loop analysis', messages: 12, running: false, created_by: 'member-radar', created: iso(600), last_turn_ts: iso(400) },
    { key: 'chat-1-w7', title: 'Cleanup: stale worktrees', messages: 3, running: false, created_by: 'member-radar', created: iso(900), last_turn_ts: iso(800) },
    { key: 'chat-1-other', title: 'Draft the release notes', messages: 5, running: true, created_by: 'member-scribe', created: iso(20), last_turn_ts: iso(2) },
  ] as never),
)
if (busy) store.dispatch(busyFrame('member-radar'))

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

/** Prints the router's live URL and offers a history pop — the two things a
 *  still frame of a MemoryRouter cannot otherwise show. Capture chrome only. */
function CaptionBar() {
  const loc = useLocation()
  const go = useNavigate()
  return (
    <div
      data-capture-url
      className="shrink-0 flex items-center gap-3 px-3 h-8 border-t border-border bg-surface font-mono text-[12px] text-muted"
    >
      <button
        type="button"
        data-capture-back
        onClick={() => go(-1)}
        className="px-2 py-0.5 rounded border border-border text-text hover:bg-accent/40"
      >
        ← Back
      </button>
      <span data-capture-url-text>{loc.pathname + loc.search}</span>
    </div>
  )
}

/** Where one Back lands after leaving /members: a stand-in for any other page. */
function Elsewhere() {
  const go = useNavigate()
  return (
    <div className="h-full flex flex-col items-center justify-center gap-3 text-text" data-capture-elsewhere>
      <div className="text-lg">Another page</div>
      <button
        type="button"
        data-capture-go-members
        onClick={() => go('/members')}
        className="px-3 py-1 rounded border border-border hover:bg-accent/40"
      >
        Open Crew Members
      </button>
    </div>
  )
}

async function main() {
  await initI18n()
  // As main.tsx does: the scroll-only scrollbar needs the attribute setter.
  installScrollReveal()
  createRoot(document.getElementById('root')!).render(
    <Provider store={store}>
      <QueryClientProvider client={queryClient}>
        {/* The page reads useTheme(); without the
            provider the whole page throws on mount. */}
        <ThemeProvider>
        <MemoryRouter initialEntries={[route]}>
          <div className="h-screen flex flex-col bg-bg text-text" data-capture-root>
            <div className="flex-1 min-h-0">
              {nav ? (
                <Routes>
                  <Route path="/elsewhere" element={<Elsewhere />} />
                  <Route path="*" element={<MembersPage />} />
                </Routes>
              ) : (
                <MembersPage />
              )}
            </div>
            {nav && <CaptionBar />}
          </div>
        </MemoryRouter>
        </ThemeProvider>
      </QueryClientProvider>
    </Provider>,
  )
}

main()
