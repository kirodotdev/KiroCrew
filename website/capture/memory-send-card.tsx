/**
 * Isolated capture entry for the `memory.send` change card and the notice the
 * receiving bot gets.
 *
 * WHY ISOLATED: a pending card exists only while an agent's turn has just
 * proposed it, which needs a model sign-in no capture run has. This mounts the
 * REAL ChangeCard and the real notice row with the real stylesheet, theme tokens
 * and i18n catalog. The card records in `memory-send-card.json` were built by the
 * gateway's own catalog and card store from a synthetic bot's memory.
 *
 * Scene from the query string: ?scene=all|unticked|applied|refused|notice&theme=dark|light&width=720|360&lang=en|zh-CN
 */
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import ChangeCard from '../src/cards/ChangeCard'
import type { Card } from '../src/api/cards'
import { SystemNoticeRow } from '../src/pages/chat/CompactionCard'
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

document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

// The record's times come from the test clock that built it; a fresh card was
// proposed a minute ago and has most of its day left.
const now = Date.now()
const all = records.all as unknown as Card
// The unticked record keeps its own title, params and plan; its rows are the full
// card's rows with each skipped index unticked, as the gateway's preview builds them.
const unticked = records.unticked as unknown as Card
const skip = new Set<number>(((unticked.params as { skip?: number[] }).skip) ?? [])
// After Send: the status fields and the Undo plan a real Send through the start
// route left on its card (`records.applied`), and the summary the catalog writes,
// "Done: <title>".
const { undo_plan: undoPlan, ...appliedFields } = records.applied as Partial<Card> & { undo_plan: Card['plan']['undo'] }
const applied: Card = {
  ...all, ...appliedFields, plan: { ...all.plan, undo: undoPlan }, result: { summary: `Done: ${all.title}` },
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
const notices = [records.notice, records.notice_global] as unknown as ChatMessage[]

initI18n(lang)
const queryClient = new QueryClient()
createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <div data-capture-root style={{ width, margin: '16px auto', background: 'var(--bg)', padding: 16 }}>
          {scene === 'notice'
            ? <div className="space-y-3">{notices.map((m, i) => <SystemNoticeRow key={i} message={m} />)}</div>
            : <ChangeCard card={card} store={() => {}} refresh={() => {}} remove={() => {}} />}
        </div>
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
