/**
 * Isolated capture entry for a conductor's Sessions row line while its worker
 * holds an unanswered person ask (#47488).
 *
 * Mounts the REAL `CrewRootSummaryLine` twice, each over a recorded ask
 * (`crew_work.person_workers`) and a worker list that puts the worker in the
 * `working` group. In the first row only the worker's sub-agents run; in the
 * second its model turn runs. The worker list read is answered by the capture
 * script's route stub, so no gateway or token is involved.
 *
 * Theme comes from the query string: ?theme=dark|light
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'

import { initI18n } from '../src/i18n/all'
import { store } from '../src/store'
import { sseSlots } from '../src/store/dashboardSlice'
import { CrewRootSummaryLine } from '../src/pages/chat-sidebar/CrewRootSummaryLine'
import type { ChatSlot, CrewWorkFacts } from '../src/types'
import { noteFeaturePreviewLockKnown } from '../src/utils/editionLocks'
import '../src/index.css'

noteFeaturePreviewLockKnown()

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
initI18n('en')

const work = (worker: string) => ({ open: 1, person: 1, person_workers: [worker], conductor_looping: false, items: [] }) as unknown as CrewWorkFacts

store.dispatch(sseSlots([
  { key: 'root-bg', title: 'Release conductor', crew_mode_root: true },
  { key: 'w-bg', title: 'Deploy worker', crew_root: 'root-bg', created_by: 'root-bg', running: false, subagents_running: true },
  { key: 'root-turn', title: 'Docs conductor', crew_mode_root: true },
  { key: 'w-turn', title: 'Docs worker', crew_root: 'root-turn', created_by: 'root-turn', running: true, turn: 4 },
] as unknown as ChatSlot[]))

const rows: [string, string, string][] = [
  ['root-bg', 'w-bg', 'Ask recorded, only sub-agents run'],
  ['root-turn', 'w-turn', 'Ask recorded, the model turn runs'],
]

createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <div
          data-capture-root
          style={{ width: 420, margin: '16px auto', background: 'var(--bg)', color: 'var(--text)', padding: 16, display: 'flex', flexDirection: 'column', gap: 14, font: '13px system-ui, sans-serif' }}
        >
          {rows.map(([root, worker, label]) => (
            <div key={root} data-capture-row={root} style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
              <span style={{ color: 'var(--text-muted)' }}>{label}</span>
              <CrewRootSummaryLine root={root} work={work(worker)} lineCls="" fallback={<span>usual line</span>} />
            </div>
          ))}
        </div>
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
