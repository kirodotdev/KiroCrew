/**
 * Capture entry: a cron whose expression matches no calendar date (`0 0 31 2 *`)
 * on the two crew-side listings that read it off `GET /api/crons` rows'
 * `never_runs`. Mounts the REAL CrewScheduleList (the Bot profile's Schedules
 * tab) and the REAL CrewWakeSection (the crew editor's "what wakes this crew"),
 * with the one `/api/crons` response answered here, beside a job that runs and
 * a paused one, so the three pills can be compared in one frame.
 *
 * ?theme=dark|light
 */
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import dashboardReducer from '../src/store/dashboardSlice'
import chatReducer from '../src/store/chatSlice'
import notificationsReducer from '../src/store/notificationsSlice'
import instancesReducer from '../src/store/instancesSlice'
import { initI18n } from '../src/i18n/all'
import CrewScheduleList from '../src/pages/members/CrewScheduleList'
import CrewWakeSection from '../src/components/CrewWakeSection'
import type { CronJob } from '../src/types'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') === 'light' ? 'light' : 'dark'
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const NOW = Math.floor(Date.now() / 1000)
const CREW = 'kirocrew-autofix'
const base = { message: 'go', last_status: 'ok', enabled: true, agent: CREW, member_id: CREW } as const
const job = (o: Partial<CronJob> & { id: string; name: string; schedule: string }): CronJob => ({ ...base, ...o }) as CronJob

const JOBS: CronJob[] = [
  job({ id: 'a', name: 'Weekday thread ledger', schedule: 'every 30m', last_run_ts: NOW - 1200, next_run_ts: NOW + 600 }),
  job({
    id: 'b', name: 'Leap-day audit', schedule: 'At 12:00 AM, on day 31 of the month, only in February',
    cron_expr: '0 0 31 2 *', never_runs: true, next_run_ts: null, last_status: '',
  }),
  job({ id: 'c', name: 'Release board patrol', schedule: 'every 20m', enabled: false, user_paused: true, next_run_ts: null, last_run_ts: NOW - 9 * 86400 }),
]

// Only /api/crons is answered; anything else falls through so a missed
// dependency shows up as a real network error rather than rendering empty.
const realFetch = window.fetch.bind(window)
window.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  if (url.includes('/api/crons')) {
    return Promise.resolve(new Response(JSON.stringify({ jobs: JOBS }), {
      status: 200, headers: { 'Content-Type': 'application/json' },
    }))
  }
  return realFetch(input as RequestInfo, init)
}) as typeof window.fetch

const store = configureStore({
  reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer, instances: instancesReducer },
})
const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })

initI18n('en')
createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <MemoryRouter>
      <QueryClientProvider client={qc}>
        <div className="flex flex-col items-start gap-5 bg-bg p-6 text-text" data-capture-root>
          <div className="rounded-xl border border-border-strong bg-card p-4" style={{ width: 440 }}>
            <div className="mb-3 font-mono text-[11px] text-muted-strong">Bot profile — Schedules tab (CrewScheduleList)</div>
            <CrewScheduleList jobs={JOBS} loading={false} nowTs={NOW} onOpenAll={() => {}} onOpenJob={() => {}} onCreate={() => {}} />
          </div>
          <div className="rounded-xl border border-border-strong bg-card p-4" style={{ width: 560 }}>
            <div className="mb-3 font-mono text-[11px] text-muted-strong">Crew editor — what wakes this crew (CrewWakeSection)</div>
            <CrewWakeSection crew={CREW} memberId={CREW} isDefaultCrew={false} />
          </div>
        </div>
      </QueryClientProvider>
    </MemoryRouter>
  </Provider>,
)
