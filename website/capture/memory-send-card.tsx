/**
 * Isolated capture entry for the `memory.send` change card and the line the
 * receiving bot's chat gets.
 *
 * WHY ISOLATED: a pending card exists only while an agent's turn has just
 * proposed it, which needs a model sign-in no capture run has. This mounts the
 * REAL ChangeCard and the real conversation row with the real stylesheet, theme tokens
 * and i18n catalog. The card records in `memory-send-card.json` were built by the
 * gateway's own catalog and card store from a synthetic bot's memory.
 *
 * Scene from the query string: ?scene=all|unticked|applied|refused|notice&theme=dark|light&width=720|360&lang=en|zh-CN
 * (`&outcome=failed|stopped|unread` with `scene=applied`: a failure under Details)
 * `&rows=37` repeats the card's rows to that many (a long card, paged five at a
 * time). `&chat=1` puts the card inside a scroller as tall as the window, between other
 * rows, the way the chat holds it, to show its rows scroll with the chat.
 */
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import ChangeCard from '../src/cards/ChangeCard'
import type { Card } from '../src/api/cards'
import ConversationCard from '../src/cards/ConversationCard'
import type { ChatMessage } from '../src/types'
import { initI18n } from '../src/i18n/all'
import { store } from '../src/store'
import '../src/index.css'
import records from './memory-send-card.json'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
const scene = params.get('scene') || 'all'
const width = Number(params.get('width') || 720)
const lang = params.get('lang') || 'en'
const inChat = params.get('chat') === '1'
const rowCount = Number(params.get('rows') || 0)

document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

// The record's times come from the test clock that built it; a fresh card was
// proposed a minute ago and has most of its day left.
const now = Date.now()
const built = records.all as unknown as Card
// A long card: the built rows repeated, each with its own index, as the gateway
// numbers a card's rows; the title counts them.
const all: Card = rowCount > built.changes.length
  ? {
      ...built,
      title: built.title.replace(/\d+/, String(rowCount)),
      changes: Array.from({ length: rowCount }, (_, i) => ({ ...built.changes[i % built.changes.length], index: i })),
    }
  : built
// The unticked record keeps its own title, params and plan; its rows are the full
// card's rows with each skipped index unticked, as the gateway's preview builds them.
const unticked = records.unticked as unknown as Card
const skip = new Set<number>(((unticked.params as { skip?: number[] }).skip) ?? [])
// After Send: the status fields and the Undo plan a real Send through the start
// route left on its card (`records.applied`), and the summary the catalog writes,
// "Done: <title>".
const { undo_plan: undoPlan, ...appliedFields } = records.applied as Partial<Card> & { undo_plan: Card['plan']['undo'] }
// `&outcome=failed|stopped|deleted|undo|unread`: the copy failed two rows, was
// stopped by a restore of the receiver's memory, was stopped because the
// receiving bot was deleted (the card withdraws its Undo), its Undo stopped
// before it reached two copies, or the job could not be read at all. A job that
// ended short settles the card `partial` with no summary (`settle_send_end`).
const outcome = params.get('outcome') || ''
const SHORT: Record<string, Record<string, unknown>> = {
  failed: { failed: 2, reason: null },
  stopped: { failed: 0, reason: 'restored' },
  deleted: { failed: 0, reason: 'bot_deleted' },
  undo: { undo_left: 2, reason: 'repeated_error' },
}
const applied: Card = {
  ...all, ...appliedFields, plan: { ...all.plan, undo: outcome === 'deleted' ? null : undoPlan },
  ...(outcome === 'deleted' ? { undo_unavailable_reason: 'copy_target_deleted' } : {}),
  ...(SHORT[outcome]
    ? { status: 'partial', result: { copy_outcome: SHORT[outcome] } }
    : { result: { summary: `Done: ${all.title}` } }),
}
const card: Card = {
  ...(scene === 'unticked'
    ? { ...unticked, changes: all.changes.map(row => ({ ...row, included: !skip.has(row.index ?? -1) })) }
    : scene === 'applied' ? applied : all),
  created_at: now - 60_000,
  expires_at: now + 22 * 3600_000 + 30 * 60_000,
}
// A row edited after the card was shown: Start answers with the refusal a real
// stale Send got from the route (`records.refusal`).
if (scene === 'refused') {
  window.fetch = async () => new Response(JSON.stringify(records.refusal.body), {
    status: records.refusal.status, headers: { 'Content-Type': 'application/json' },
  })
}
// After Send, Details reads the copy job the Send started: it finished, all copied.
if (scene === 'applied') {
  const step = (undoPlan ?? [])[0]?.body as { store: string; job_id: string }
  const sent = all.changes.length
  const failed = outcome === 'failed' ? 2 : 0
  const stopped = outcome === 'stopped'
  const undone = outcome === 'undo'
  window.fetch = async () => outcome === 'unread'
    ? new Response(JSON.stringify({ error: 'store_unavailable' }), { status: 503, headers: { 'Content-Type': 'application/json' } })
    : new Response(JSON.stringify({ epoch: 'e', jobs: [{
      job_id: step.job_id, run: 1, target_store: step.store, source_store: 'member-bob',
      phase: undone ? 'undo_ended' : stopped ? 'ended' : 'done', state: undone || stopped ? 'ended' : 'done',
      reason: undone ? 'repeated_error' : stopped ? 'restored' : null,
      copied: stopped ? 2 : sent - failed, existing: 0, kept_own: 0, deleted: 0, failed,
      undo: { forgot: undone ? sent - 2 : 0, kept: 0, absent: 0, unchecked: 0, left: undone ? 2 : stopped ? 2 : sent - failed },
    }] }), { headers: { 'Content-Type': 'application/json' } })
}
const notices = [records.notice, records.notice_global] as unknown as ChatMessage[]

initI18n(lang)
const queryClient = new QueryClient()
createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <div data-capture-root data-capture-chat={inChat ? 'scroller' : undefined}
          className={inChat ? 'overflow-y-auto overscroll-contain' : undefined}
          style={{ width, margin: inChat ? '0 auto' : '16px auto', background: 'var(--bg)', padding: 16, ...(inChat ? { height: '100vh', boxSizing: 'border-box' } : {}) }}>
          {inChat && <p className="m-0 mb-3 text-[13px] text-muted">{all.title}</p>}
          {scene === 'notice'
            ? <div className="space-y-3">{notices.map((m, i) => <ConversationCard key={i} message={m} slot="member-alice-thread" />)}</div>
            : <ChangeCard card={card} store={() => {}} refresh={() => {}} remove={() => {}} />}
          {inChat && <div style={{ height: '60vh' }} aria-hidden="true" />}
        </div>
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
