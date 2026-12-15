/**
 * Capture page: a conductor mode chat whose patrol has written several replies
 * since it asked two questions, with the open asks pinned above the message box.
 *
 * The deck is the real component (`ConductorAskDeck`); the replies above it are
 * plain stand-ins for the transcript, and the box under it stands in for the
 * message box, which an answer button fills. Only the board and crew list reads
 * are fixtures. `?theme=light` for the light palette, `?folded=1` to start folded.
 */
import { useState } from 'react'
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { api } from '../src/api/client'
import { store } from '../src/store'
import { initI18n } from '../src/i18n/all'
import { sseSlots } from '../src/store/dashboardSlice'
import ConductorAskDeck, { CONDUCTOR_ASKS_FOLDED_KEY } from '../src/pages/chat/command-center/ConductorAskDeck'
import '../src/index.css'

const params = new URLSearchParams(location.search)
document.documentElement.setAttribute('data-theme', params.get('theme') === 'light' ? 'light' : 'dark')
if (params.get('folded') === '1') localStorage.setItem(CONDUCTOR_ASKS_FOLDED_KEY, JSON.stringify({ root: new Date(Date.now() + 60_000).toISOString() }))
else localStorage.removeItem(CONDUCTOR_ASKS_FOLDED_KEY)

const ago = (min: number) => new Date(Date.now() - min * 60_000).toISOString()
const ITEM = (over: Record<string, unknown>) => ({
  schema: 1, item_id: 'it_1', title: '', acceptance: { kind: 'human_approval' }, state: 'open', verdict: null,
  decision: '', round: 1, fails: 0, status: 'question', summary: '', artifacts: {}, pr: null, last_report_at: ago(95),
  created_at: ago(120), closed_at: null, decided_at: null, orphaned: false, stale: false, acceptance_concrete: true,
  outstanding: true, terminal: false, alive: 'idle', reason: 'needs_human', awaits_person: true, ...over,
})
const BOARD = {
  conductor: { schema: 1, slot_key: 'root', goal: 'Open a small tea shop by the end of the month.', round: 2, depth: 0, parent_item: null, created_at: ago(300) },
  conductor_alive: 'idle',
  take_over_available: false,
  items: [
    ITEM({
      item_id: 'it_menu', title: 'Drinks menu',
      events: [{ id: 'ev-1', ts: ago(95), item_id: 'it_menu', kind: 'report', status: 'question', text: '' }],
      ask: {
        what: 'Pick the tea that leads the menu.',
        why: 'Only you know what the regulars from the market will order.',
        options: [
          { label: 'Oolong first', outcome: 'The menu prints today. Oolong is already in stock.' },
          { label: 'Green tea first', outcome: 'The menu waits two days for the green tea order to arrive.' },
          { label: 'Both, side by side', outcome: 'The menu needs a second column and a new layout, about one more day.' },
        ],
        pick: 'Oolong first', pick_why: 'It ships today and keeps the one-column layout.', written_at: ago(94),
      },
    }),
    ITEM({
      item_id: 'it_date', title: 'Opening date', created_at: ago(80),
      events: [{ id: 'ev-2', ts: ago(60), item_id: 'it_date', kind: 'report', status: 'blocked', text: '' }],
      ask: {
        what: 'Choose the opening day.',
        why: 'The landlord will only confirm the date with you.',
        options: [
          { label: 'Saturday the 19th', outcome: 'Matches the market day. The sign arrives Friday, so no slack.' },
          { label: 'Saturday the 26th', outcome: 'One week of slack for the sign and the menu.' },
        ],
        pick: 'Saturday the 26th', pick_why: 'The sign maker has missed dates before.', written_at: ago(58),
      },
    }),
    ITEM({ item_id: 'it_poster', title: 'Opening poster', status: 'progress', reason: null, awaits_person: false, outstanding: false, alive: 'running', summary: 'Drafting the poster text' }),
  ],
}
Object.assign(api, {
  crewWorkers: async () => ({ root: 'root', workers: [] }),
  crewBoard: async () => BOARD,
})
store.dispatch(sseSlots([
  { key: 'root', title: 'Tea shop launch', messages: 24, crew_mode_root: true, agent: 'kirocrew-conductor', agent_kind: 'template', crew_work: { open: 3, person: 2, items: [] } },
] as never))

const REPLIES = [
  'Two questions need you: the tea that leads the menu, and the opening day. Both are pinned above your message box with the options.',
  'The poster draft is half done. Still waiting on you for the menu and the opening day.',
  'The price list is saved and checked. The menu and the opening day still wait on you.',
  'Checked the poster again: on track for 16:00. Nothing else changed.',
]

function Frame() {
  const [draft, setDraft] = useState('')
  return (
    <div style={{ width: 880 }} className="bg-bg text-text border border-border flex flex-col" data-testid="capture-frame">
      <div className="px-4 py-2 border-b border-border text-[13px] font-semibold">Tea shop launch</div>
      <div className="px-4 py-3 space-y-2" style={{ minHeight: 220 }}>
        {REPLIES.map((text, i) => (
          <div key={i} className="max-w-[640px] rounded-lg bg-bg-elevated px-3 py-2 text-[13px] text-text/90">{text}</div>
        ))}
      </div>
      <ConductorAskDeck root="root" onAct={text => setDraft(cur => (cur ? `${cur}\n\n${text}` : text))} />
      <div className="px-4 pb-3">
        <textarea data-testid="capture-composer" readOnly value={draft} placeholder="Message the conductor" rows={2}
          className="w-full rounded-lg border border-border bg-bg-elevated p-2 text-[13px]" />
      </div>
    </div>
  )
}

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
initI18n(params.get('lang') === 'zh-CN' ? 'zh-CN' : 'en')
createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={qc}><Frame /></QueryClientProvider>
  </Provider>,
)
