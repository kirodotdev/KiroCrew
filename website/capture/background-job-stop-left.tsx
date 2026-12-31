/**
 * Evidence: what a person reads when a Stop ends a background job that left a
 * process running in a session of its own (`setsid`), or whose check could not run.
 *
 * Every surface is the REAL component; only the gateway's answers are stubbed, with
 * the shapes the gateway sends (`dashboard/background_job_leftovers.mark_row`,
 * `gateway_notice_meta`, the close answer's `background_jobs_left_*`).
 *
 * Scenes (the shoot script presses each Stop):
 *   run-panel   a run's job list: a left process, an overflow (+N), a check that could not run
 *   chat-rows   the two chat warn rows a stop posts
 *   close       the close notice with both new sentences together
 *   dock        the chat's Background list after a Stop that left a process
 *
 *   ?theme=dark|light&lang=en|de
 */
import { createRoot } from 'react-dom/client'
import type { ReactNode } from 'react'
import { Provider } from 'react-redux'
import { QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { initI18n } from '../src/i18n/all'
import { i18nT } from '../src/i18n/t'
import { api } from '../src/api/client'
import type { BackgroundTask } from '../src/api/client/backgroundTasks'
import { store } from '../src/store'
import { mergeRenderers, resolveRenderer, type MessageRenderContext } from '../src/app-sdk/messageRenderers'
import { createTranscriptRenderers } from '../src/pages/chat/transcriptRenderers'
import RunBackgroundJobs from '../src/components/RunBackgroundJobs'
import AgentSwitchNoticeBanner from '../src/components/AgentSwitchNoticeBanner'
import ActivityDock from '../src/pages/chat/backgroundTasks/ActivityDock'
import { refetchAllBackgroundTasks, useBgQueryClient } from '../src/pages/chat/backgroundTasks/backgroundTasksData'
import type { ChatMessage } from '../src/types'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
const lang = params.get('lang') || 'en'
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const job = (id: string, description: string): BackgroundTask => ({
  id,
  slot: 'main',
  backend: 'kas',
  kind: 'shell',
  description,
  status: 'running',
  stop_reason: null,
  started_at: new Date(Date.now() - 60_000).toISOString(),
  ended_at: null,
  duration_ms: null,
  exit_code: null,
  tool_call_id: id,
  can_cancel: true,
  can_read_output: true,
  updated_at: '2026-12-31T02:00:00.000Z',
})

const RUN_JOBS = [job('job_left', 'setsid python3 -m http.server 8080 &'), job('job_many', './start-workers.sh'), job('job_unchecked', 'npm run dev')]
const MANY = Array.from({ length: 10 }, (_, i) => ({ pid: 4301 + i, cmd: 'worker' }))
const STOP_ANSWERS: Record<string, unknown> = {
  job_left: { task_id: 'job_left', confirmed: false, left_running: [{ pid: 4242, cmd: 'python3' }], left_running_total: 1 },
  job_many: { task_id: 'job_many', confirmed: false, left_running: MANY, left_running_total: 13 },
  job_unchecked: { task_id: 'job_unchecked', confirmed: false, left_unchecked: true },
}
const stub = api as unknown as Record<string, unknown>
// A stopped job reads as stopped on the next list read, as the gateway's list does.
const stopped = new Set<string>()
const ended = (t: BackgroundTask): BackgroundTask =>
  stopped.has(t.id) ? { ...t, status: 'cancelled', ended_at: new Date().toISOString(), duration_ms: 60000, can_cancel: false } : t
stub.runBackgroundJobs = async () => ({ enabled: true, jobs: RUN_JOBS.map(ended) })
stub.runBackgroundJobStop = async (_source: string, _id: string, taskId: string) => {
  stopped.add(taskId)
  return STOP_ANSWERS[taskId]
}
const DOCK_JOB = job('toolu_dock', 'setsid ./serve-docs.sh')
stub.backgroundTasks = async () => ({
  slot: 'main',
  enabled: true,
  backend: 'kas',
  actions: { cancel: true, move: true, output: true },
  tasks: [ended(DOCK_JOB)],
  wake_paused_until: null,
})
stub.backgroundTaskCancel = async () => (stopped.add('toolu_dock'), setTimeout(() => refetchAllBackgroundTasks(dockClient), 50), {
  results: [{ task_id: 'toolu_dock', was_running: true, confirmed: false, left_running: [{ pid: 5150, cmd: 'serve-docs' }], left_running_total: 1 }],
})

const row = (content: string, meta: Record<string, unknown>): ChatMessage =>
  ({ role: 'notice', content, cls: 'msg msg-warn', meta: { kind: 'background_tasks', ...meta } }) as unknown as ChatMessage
const CHAT_ROWS: ChatMessage[] = [
  row(
    '⚠ The background job "setsid python3 -m http.server 8080 &" was stopped, but 1 process(es) it may have started in a session of its own still run: pid 4242 (python3). Kiro Crew did not stop them. If one is not meant to keep running, end it with kill <pid>.',
    { notice: 'background_job_left_running', notice_args: { description: 'setsid python3 -m http.server 8080 &', processes: 'pid 4242 (python3)', count: 1 } },
  ),
  row(
    '⚠ The background job "npm run dev" was stopped. Kiro Crew could not check whether a process it started in a session of its own still runs.',
    { notice: 'background_job_left_unchecked', notice_args: { description: 'npm run dev' } },
  ),
]
const registry = mergeRenderers(createTranscriptRenderers({ slot: 'main', continuable: false, interrupted: false }))
function draw(m: ChatMessage, index: number): ReactNode {
  const entry = resolveRenderer(m, registry)
  const ctx = {
    index,
    messages: [m],
    running: false,
    key: `k${index}`,
    onFileOpen: () => {},
    hideCardOwnedOAuth: false,
    autoDeniedIds: new Set<string>(),
    wrapper: (children: ReactNode) => children,
    row: (children: ReactNode) => children,
  } as unknown as MessageRenderContext
  return entry ? entry.render(m, ctx) : null
}

initI18n(lang)
// The close notice as `closedSessionUndo.nameStoppedTasks` words it for an answer that
// names processes and an unchecked session together.
const CLOSE_MESSAGE = [
  i18nT('utils.agentSwitchFeedback.session_closed_tasks_left', { processes: '4242 (python3), 4243 (node), +3' }),
  i18nT('utils.agentSwitchFeedback.session_closed_tasks_left_also_unchecked'),
].join(' ')

let dockClient: Parameters<typeof refetchAllBackgroundTasks>[0]
function Scenes() {
  const client = useBgQueryClient()
  dockClient = client
  return (
    <QueryClientProvider client={client}>
      <div style={{ background: 'var(--bg)', color: 'var(--text)', padding: 16, width: 640, display: 'grid', gap: 24 }}>
        <section data-scene="run-panel">
          <div className="font-mono text-[11px] text-muted mb-1">Run panel: after each Stop ({lang})</div>
          <RunBackgroundJobs source="spawn" id="run-1" askAgent />
        </section>
        <section data-scene="chat-rows" style={{ display: 'grid', gap: 8 }}>
          <div className="font-mono text-[11px] text-muted">Chat rows a stop posts ({lang})</div>
          {CHAT_ROWS.map((m, i) => <div key={i}>{draw(m, i)}</div>)}
        </section>
        <section data-scene="dock">
          <div className="font-mono text-[11px] text-muted mb-1">Background list: after Stop ({lang})</div>
          <ActivityDock slot="main" showSubagents={false} showTasks />
        </section>
        {/* The banner is fixed to the window; a transform keeps it inside this box. */}
        <section data-scene="close" style={{ transform: 'translateZ(0)', minHeight: 220 }}>
          <div className="font-mono text-[11px] text-muted mb-1">Close notice ({lang})</div>
          <AgentSwitchNoticeBanner notice={{ message: CLOSE_MESSAGE }} />
        </section>
      </div>
    </QueryClientProvider>
  )
}

createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <MemoryRouter>
      <Scenes />
    </MemoryRouter>
  </Provider>,
)
