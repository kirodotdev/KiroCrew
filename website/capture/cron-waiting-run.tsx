/**
 * Isolated capture entry for the Schedule page's "waiting to start" state.
 *
 * WHY ISOLATED: a job is in this state only between its scheduled minute and the
 * end of its random start delay, on a live gateway, so it cannot be reached on
 * demand. The page reads the state from `GET /api/crons` alone (`is_running`
 * with `waiting_until`), so stubbing that response renders the real page: real
 * classes, real Tailwind output, real theme tokens.
 *
 * Four scenes: `rows` is the job list with one job waiting to start, one
 * executing, one waiting for an approval and one idle; `panel` is the banner
 * of the first three; `backoff` is the job list with two failing jobs, one
 * whose failure delay ends while the page is open and one still delayed;
 * `missed` is a paused one-shot whose time passes while the page is open.
 * A fifth, `executions`, is the Executions view filtered to one job.
 * A sixth, `failed`, is the Logs of a script job whose last run failed and printed nothing, opened.
 *
 * Theme via query string: ?theme=dark|light
 */
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { configureStore } from '@reduxjs/toolkit'
import dashboardReducer, { sseConnected } from '../src/store/dashboardSlice'
import chatReducer from '../src/store/chatSlice'
import notificationsReducer from '../src/store/notificationsSlice'
import instancesReducer from '../src/store/instancesSlice'
import { initI18n } from '../src/i18n/all'
import { ThemeProvider } from '../src/hooks/useTheme'
import SchedulePage from '../src/pages/SchedulePage'
import JobLogsView from '../src/components/JobLogsView'
import ExecutionsView from '../src/components/ExecutionsView'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') === 'light' ? 'light' : 'dark'
const scene = params.get('scene') ?? 'rows'
localStorage.setItem('mc-theme', theme)
localStorage.setItem('mc-color-theme', 'kiro')
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

// The jobs' scheduled minute, four minutes before the shot, and the end of the
// waiting job's start delay. The shooter pins the zone.
const DUE = Math.floor(Date.now() / 60000) * 60 - 4 * 60
const STARTS_AT = DUE + 27 * 60
const DUE_EXPR = `${new Date(DUE * 1000).getUTCMinutes()} ${new Date(DUE * 1000).getUTCHours()} * * *`
const NEXT_RUN = DUE + 86400

const job = (id: string, name: string, extra: Record<string, unknown>) => ({
  id,
  name,
  message: '',
  command: 'sleep 180',
  enabled: true,
  schedule: `cron ${DUE_EXPR}`,
  cron_expr: DUE_EXPR,
  created_ts: DUE - 3600,
  last_status: null,
  last_run_ts: null,
  next_run_ts: NEXT_RUN,
  has_slot: false,
  is_running: false,
  running_since: null,
  waiting_until: null,
  ...extra,
})

// `backoff`: one delay ends a second after the page opens, one is still ahead.
const NOW = Math.floor(Date.now() / 1000)
const failing = { last_status: 'error', last_run_ts: NOW - 540, consecutive_failures: 6 }
const JOBS = scene === 'backoff' ? [
  job('back0001', 'delay-just-ended', { ...failing, failure_backoff_until: NOW + 1, next_run_ts: NOW + 240 }),
  job('back0002', 'delay-still-ahead', { ...failing, failure_backoff_until: NOW + 1800, next_run_ts: NOW + 1860 }),
] : scene === 'missed' ? [
  job('miss0001', 'book-the-room', { enabled: false, user_paused: true, cron_expr: null, schedule: 'at 09:00 AM UTC', at: NOW + 1, next_run_ts: null }),
] : [
  job('wait0001', 'nightly-export', { is_running: true, running_since: DUE, waiting_until: STARTS_AT }),
  job('run00001', 'nightly-backup', { is_running: true, running_since: DUE }),
  job('appr0001', 'nightly-deploy', { is_running: true, running_since: DUE, command: '', message: 'Deploy the docs' }),
  job('idle0001', 'nightly-digest', { last_status: 'ok', last_run_ts: DUE - 86400 + 600 }),
]

// The list, the folders and the history are stubbed. Every other gateway read
// the page makes answers an empty object, since no gateway is behind this page.
const json = (body: unknown) =>
  Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { 'content-type': 'application/json' } }))
const realFetch = globalThis.fetch.bind(globalThis)
globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
  const href = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  const path = new URL(href, location.origin).pathname
  if (path === '/api/crons/fail0001/history/run-1') return json({ trace: '', error: 'RuntimeError: nightly check failed: 3 of 40 pages did not load' })
  if (path === '/api/crons/fail0001/history') return json({ runs: [{ run_id: 'run-1', status: 'failure', started_at: DUE, duration_ms: 40, trigger: 'manual', summary: 'RuntimeError: nightly check failed' }], total: 1 })
  if (path === '/api/crons') return json({ jobs: JOBS, server_tz: 'UTC', default_tz: 'UTC', host_tz: 'UTC' })
  if (path === '/api/cron-folders') return json([])
  if (scene === 'executions' && path === '/api/crons/history') return json({ runs: [1, 2].map(day => ({ job_id: 'idle0001', job_name: 'nightly-digest', run_id: `run-${day}`, started_at: DUE - day * 86400, duration_ms: 42000, status: 'success', trigger: 'scheduled', summary: 'Digest sent' })) })
  if (path.startsWith('/api/crons/') && path.includes('/history')) return json({ runs: [], total: 0 })
  if (path === '/api/approvals') return json([{ id: 'req-1', source: 'cron', job_id: 'appr0001', ts: DUE + 60 }])
  if (path.startsWith('/api/') || path.startsWith('/v1/')) return json({})
  return realFetch(input as RequestInfo, init)
}) as typeof globalThis.fetch

const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
const store = configureStore({
  reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer, instances: instancesReducer },
})
store.dispatch(sseConnected())

/** Presses the row of the failed run once it is there. */
const openRun = () => { const row = document.querySelector<HTMLButtonElement>('button[aria-expanded="false"]'); if (row) row.click(); else setTimeout(openRun, 50) }
if (scene === 'failed') openRun()

function Scene() {
  if (scene === 'failed') return <div className="bg-bg p-6 text-text" style={{ width: 760 }}><JobLogsView jobId="fail0001" /></div>
  if (scene === 'panel') {
    return (
      <div data-testid="scene-panel" className="flex flex-col gap-4 bg-bg p-6 text-text" style={{ width: 640 }}>
        <JobLogsView jobId="wait0001" isRunning runningSince={DUE} waitingUntil={STARTS_AT} onCancel={() => {}} />
        <JobLogsView jobId="run00001" isRunning runningSince={DUE} waitingUntil={null} onCancel={() => {}} />
        <JobLogsView jobId="appr0001" isRunning runningSince={DUE} waitingUntil={null} onCancel={() => {}} />
      </div>
    )
  }
  if (scene === 'executions') {
    return <div className="h-screen bg-bg p-6 text-text"><ExecutionsView job={{ id: 'idle0001', name: 'nightly-digest' }} /></div>
  }
  return <div data-testid="scene-rows" className="h-screen bg-bg text-text"><SchedulePage /></div>
}

initI18n('en')
createRoot(document.getElementById('root')!).render(
  <Provider store={store}><MemoryRouter><QueryClientProvider client={client}>
    <ThemeProvider><Scene /></ThemeProvider>
  </QueryClientProvider></MemoryRouter></Provider>,
)
