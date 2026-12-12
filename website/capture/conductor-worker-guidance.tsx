/**
 * Capture page: the conductor mode Board's Status view with the worker guidance
 * chip, and its popover once opened.
 *
 * Two guidance files (one usable, one missing its description) and one
 * conductor.md. `?ticked=1` starts with the usable file allowed; `?theme=light`
 * for the light palette. The panel and the chip are the real components; only
 * the crew list, the board, the summary and the guidance reads are fixtures.
 */
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { api } from '../src/api/client'
import { store } from '../src/store'
import { initI18n } from '../src/i18n/all'
import { sseSlots } from '../src/store/dashboardSlice'
import ConductorModeCrewPanel from '../src/pages/chat/command-center/ConductorModeCrewPanel'
import { PREVIEW_CONDUCTOR_WORKER_GUIDANCE } from '../src/utils/previewFlags'
import '../src/index.css'

const params = new URLSearchParams(location.search)
document.documentElement.setAttribute('data-theme', params.get('theme') === 'light' ? 'light' : 'dark')
localStorage.setItem(PREVIEW_CONDUCTOR_WORKER_GUIDANCE, '1')

const ago = (min: number) => new Date(Date.now() - min * 60_000).toISOString()
const BOARD = {
  conductor: { schema: 1, slot_key: 'root', goal: 'Plan a small tea shop launch.', round: 1, depth: 0, parent_item: null, created_at: ago(40) },
  conductor_alive: 'idle',
  take_over_available: false,
  items: [{
    schema: 1, item_id: 'it_poster', title: 'Opening poster', acceptance: { kind: 'human_approval' }, state: 'open', verdict: null,
    decision: '', round: 1, fails: 0, status: 'progress', summary: 'Drafting the poster text', artifacts: {}, pr: null, last_report_at: ago(2),
    created_at: ago(20), closed_at: null, decided_at: null, orphaned: false, stale: false, acceptance_concrete: true,
    outstanding: false, terminal: false, alive: 'running', events: [],
  }],
  asks: {},
}
const WORKERS = [
  { key: 'w-poster', title: 'Opening poster', agent: 'kirocrew-worker', status: 'working', group: 'working', last_activity: ago(1), ledger_item: 'it_poster', created_by: 'root' },
]
let guidance = {
  files: [
    { name: 'test-writer', description: 'Writes and runs the tests for a change.', path: '/home/me/project/.kiro/crew/workers/test-writer.md', layer: 'project', ignored_keys: [], error: '' },
    { name: 'reviewer', description: '', path: '/home/me/.kiro/crew/workers/reviewer.md', layer: 'global', ignored_keys: [], error: 'no_description' },
  ],
  omitted: 0,
  rules: ['/home/me/.kiro/crew/conductor.md'],
  allowed: params.get('ticked') === '1' ? ['test-writer'] : [],
  default: '',
  workspace: '/home/me/project',
}
Object.assign(api, {
  crewWorkers: async () => ({ root: 'root', workers: WORKERS }),
  crewBoard: async () => BOARD,
  sessionSummary: async () => ({ enabled: false, stale: false, intents: [], constraints: [], generated_at: null, user_turns: null, last_activity: null }),
  workerGuidance: async () => guidance,
  setWorkerGuidance: async (_c: string, allowed: string[], fallback: string) => { guidance = { ...guidance, allowed, default: fallback }; return guidance },
})
store.dispatch(sseSlots([
  { key: 'root', title: 'Tea shop launch', messages: 3, crew_mode_root: true, agent: 'kirocrew-conductor', agent_kind: 'template' },
] as never))

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
initI18n(params.get('lang') === 'zh-CN' ? 'zh-CN' : 'en')
const width = Number(params.get('w')) || 380
createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={qc}>
      <div style={{ width, height: 720 }} className="bg-bg text-text border border-border" data-testid="capture-frame">
        <ConductorModeCrewPanel root="root" viewing="root" active onOpenSteering={() => { document.title = "steering opened" }} />
      </div>
    </QueryClientProvider>
  </Provider>,
)
