/**
 * Capture page: a Bot's Sessions list with its search box, and the sessions whose
 * messages hold the query under the filtered rows ("Matches in titles and messages").
 * `?q=` types a query, `?cut=1` answers as for a tree past the scan window, `?hold=1`
 * never answers and `?fail=1` answers an error. The components are the real ones; the API
 * reads are fixtures (no gateway). `?phone=1` fills the viewport instead of a 380px card,
 * `?theme=light` for the light palette, `?lang=zh-CN` for Chinese.
 */
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { api, type MemberRosterRow } from '../src/api/client'
import { store } from '../src/store'
import { initI18n } from '../src/i18n/all'
import MateSessionsList, { mateSessionsQueryKey } from '../src/pages/members/MateSessionsList'
import BotSessionListSwitches from '../src/pages/members/BotSessionListSwitches'
import { MEMBERS_ROSTER_QUERY_KEY } from '../src/api/membersQuery'
import type { CrewWorker, CrewWorkerSearchHit } from '../src/types'
import '../src/index.css'

const params = new URLSearchParams(location.search)
// As useTheme's applyTheme paints the default palette: the Glass tint and other
// light-mode rules key on `data-mode`, not `data-theme`.
const mode = params.get('theme') === 'light' ? 'light' : 'dark'
document.documentElement.setAttribute('data-theme', `kiro-${mode}`)
document.documentElement.setAttribute('data-mode', mode)
const phone = params.get('phone') === '1'

const ROOT = 'member-review-bot'
sessionStorage.setItem(mateSessionsQueryKey(ROOT), params.get('q') || '')
const member = {
  name: 'review-bot', slug: 'review-bot', display_name: 'Review Bot', slot_key: ROOT, running: false,
  model: 'auto', worker_model: 'auto', max_workers: 3, show_sessions_in_list: false,
} as MemberRosterRow

const ago = (min: number) => new Date(Date.now() - min * 60_000).toISOString()
const row = (key: string, title: string, min: number, over: Partial<CrewWorker> = {}): CrewWorker => ({
  key, title, agent: 'kirocrew', status: 'closed', group: 'done', last_activity: ago(min), ledger_item: '', created_by: ROOT, ...over,
})
const workers: CrewWorker[] = [
  row('w1', 'Review PR #4711: retry the upload', 3, { status: 'working', group: 'working', summary: 'Reading the diff' }),
  row('w2', 'Triage the on-call inbox', 40, { status: 'idle', group: 'waiting', summary: 'Filed OPS-88 for the queue backlog' }),
  row('d1', 'Review PR #4690', 60 * 5),
  row('d2', 'Flaky test in the CLI suite', 60 * 26),
  row('d3', 'Release notes for 0.15', 60 * 50),
  row('d4', 'Review PR #4652', 60 * 75),
]
// Closed sessions past the list's page: only the conversation search reaches them.
const hits: CrewWorkerSearchHit[] = [
  { worker: 'w1', key: 'dashboard_w1', title: workers[0].title, snippet: 'Reviewing PR #4711 now', marks: [[14, 18]] },
  { worker: 'old-17', key: 'dashboard_old-17', title: 'Hotfix: upload retries', snippet: '…the fix for 4711 was reverted, so I re-landed it…', marks: [[13, 17]] },
  { worker: 'old-9', key: 'dashboard_old-9', title: 'Weekly dependency bump', snippet: '…blocked until PR 4711 merges; parked the bump…', marks: [[18, 22]] },
]
const reviewHits: CrewWorkerSearchHit[] = [
  { worker: 'old-21', key: 'dashboard_old-21', title: 'Review PR #4501', snippet: '…review notes for the cache change…', marks: [[1, 7]] },
]

Object.assign(api, {
  kirocrewConfig: async () => ({ dashboard: { show_bot_sessions_in_list: false } }),
  updateKirocrewAgent: async () => ({ ok: true }),
  updateDashboardConfig: async () => ({ ok: true }),
  crewWorkers: async () => ({ root: ROOT, root_kind: 'mate', workers, closed_omitted: 214 }),
  crewWorkerSearch: async (_root: string, q: string) => {
    // `?hold=1`: the reply never arrives; `?fail=1`: the route answers an error.
    if (params.get('hold') === '1') return new Promise(() => {})
    if (params.get('fail') === '1') throw new Error('capture: search failed')
    return {
      sessions: q.includes('4711') ? hits : q.includes('review') ? reviewHits : [],
      // `?cut=1`: a Bot whose tree holds more sessions than the search reads.
      ...(params.get('cut') === '1' ? { scan: { start: 0, searched: 2000, total: 2318 } } : {}),
    }
  },
})

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
qc.setQueryData(MEMBERS_ROSTER_QUERY_KEY, [member])
initI18n(params.get('lang') === 'zh-CN' ? 'zh-CN' : 'en')

function Frame() {
  return (
    <div className={phone ? 'p-2 bg-bg text-text' : 'p-4 bg-bg text-text'} data-capture-root>
      <div style={phone ? undefined : { width: 380 }} className="border border-border rounded-xl p-3">
        <MateSessionsList root={ROOT} mateName="Review Bot" liveSlots={[]} slotsLoaded
          empty={null} onOpen={() => {}} onOpenKey={() => {}}
          header={<BotSessionListSwitches member={member} displayName="Review Bot" />} />
      </div>
    </div>
  )
}

createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={qc}>
      <Frame />
    </QueryClientProvider>
  </Provider>,
)
