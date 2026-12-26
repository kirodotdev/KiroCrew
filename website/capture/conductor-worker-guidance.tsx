/**
 * Capture page: the conductor mode Board's Status view with the worker guidance
 * chip, and its popover once opened.
 *
 * Three guidance files (a workspace one hiding a global one of the same name, a
 * usable global one, and one missing its description) and one conductor.md.
 * `?theme=light` for the light palette. The panel and the chip are the real components; only
 * the crew list, the board, the summary and the guidance reads are fixtures.
 *
 * `?scene=steering`: every file usable, and the popover's "See steering in this chat" link does what SidePanel's handler does:
 * it asks for the steering list to be brought into view (when this build has that
 * request) and switches the frame to the real Context breakdown tab, whose
 * steering list sits below a several-turn breakdown.
 */
import { useState } from 'react'
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { api } from '../src/api/client'
import { store } from '../src/store'
import { initI18n } from '../src/i18n/all'
import { sseSlots } from '../src/store/dashboardSlice'
import ConductorModeCrewPanel from '../src/pages/chat/command-center/ConductorModeCrewPanel'
import { ContextBreakdownTab } from '../src/pages/ContextBreakdownPanel'
import { noteFeaturePreviewLockKnown } from '../src/utils/editionLocks'
import '../src/index.css'

// The reveal request exists only on builds that have it; a glob over a missing
// file is empty, so this page also runs on a base without it.
const revealModules = import.meta.glob<{ requestSteeringReveal: (slot: string) => void }>('../src/lib/chatSteeringReveal.ts', { eager: true })
const requestSteeringReveal = Object.values(revealModules)[0]?.requestSteeringReveal

const params = new URLSearchParams(location.search)
const steeringScene = params.get('scene') === 'steering'
document.documentElement.setAttribute('data-theme', params.get('theme') === 'light' ? 'light' : 'dark')
// The guidance chips draw where conductor mode is offered, known once the edition lock is.
noteFeaturePreviewLockKnown()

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
const guidance = {
  files: [
    { name: 'docs-writer', description: 'Updates the user docs when behaviour changes.', path: '/home/me/.kiro/crew/workers/docs-writer.md', layer: 'global', ignored_keys: [], error: '', hides: '' },
    { name: 'test-writer', description: 'Writes and runs the tests for a change.', path: '/home/me/project/.kiro/crew/workers/test-writer.md', layer: 'project', ignored_keys: [], error: '', hides: '/home/me/.kiro/crew/workers/test-writer.md' },
    steeringScene
      ? { name: 'reviewer', description: 'Reviews a diff before it ships.', path: '/home/me/.kiro/crew/workers/reviewer.md', layer: 'global', ignored_keys: [], error: '', hides: '' }
      : { name: 'reviewer', description: '', path: '/home/me/.kiro/crew/workers/reviewer.md', layer: 'global', ignored_keys: [], error: 'no_description', hides: '' },
  ],
  omitted: 0,
  rules: ['/home/me/.kiro/crew/conductor.md'],
  rule_layers: [
    { layer: 'global', path: '/home/me/.kiro/crew/conductor.md', state: 'found' },
    { layer: 'project', path: '/home/me/project/.kiro/crew/conductor.md', state: 'missing' },
  ],
  workspace: '/home/me/project',
}
const BLOCKS = [
  { your_message: 900, critical_rules: 4200, lessons: 3100, memory: 1800, skill_index: 2400, surface: 300 },
  { your_message: 1400, critical_rules: 4200, lessons: 3100, semantic_memory: 2600, surface: 300 },
  { your_message: 600, critical_rules: 4200, lessons: 3100, loaded_skill: 7200, surface: 300 },
  { your_message: 2100, critical_rules: 4200, lessons: 3100, episodic_memory: 1900, surface: 300 },
]
const turns = BLOCKS.map((blocks, i) => ({
  ts: `2026-12-13T05:${String(10 + i).padStart(2, '0')}:00Z`,
  phase: i === 0 ? 'session_start' : 'turn',
  blocks,
  total_chars: Object.values(blocks).reduce((a, b) => a + b, 0),
  context_used: 18_000 + i * 2_500,
  context_window: 200_000,
  model: 'claude-opus',
  ordinal: i + 1,
}))
const totals: Record<string, number> = {}
for (const row of turns) for (const [k, v] of Object.entries(row.blocks)) totals[k] = (totals[k] ?? 0) + v
const TRACE = {
  slot: 'root', turns, totals,
  injected_chars: Object.values(totals).reduce((a, b) => a + b, 0) - (totals.your_message ?? 0),
  user_chars: totals.your_message ?? 0,
  peak_context_used: 25_500, context_window: 200_000, window_days: 14,
  latest: {
    turn: 4, phase: 'per_turn',
    ours: { message: 2100, memory: 1900, rules: 4200, skills: 2400, other: 3400 },
    loop_chars: 9000, loop_estimated: true, engine: null, ttft_ms: 1800,
    context_used: 25_500, context_window: 200_000,
  },
  trend: [1, 2, 3, 4].map(turn => ({ turn, ours: { message: 900 * turn, memory: 1800, rules: 4200, skills: 2400, other: 3100 }, loop: 6000 + turn * 1000, used: 18_000 + turn * 2_500 })),
}
const STEERING = {
  provider: 'kiro',
  files: [
    { name: 'style.md', path: '~/.kiro/steering/style.md', source: 'global', applies: 'always', reaches: 'yes', reason: '' },
    { name: 'release.md', path: '/home/me/project/.kiro/steering/release.md', source: 'project', applies: 'manual', reaches: 'harness', reason: 'harness_native' },
  ],
}
Object.assign(api, {
  crewWorkers: async () => ({ root: 'root', workers: WORKERS }),
  crewBoard: async () => BOARD,
  sessionSummary: async () => ({ enabled: false, stale: false, intents: [], constraints: [], generated_at: null, user_turns: null, last_activity: null }),
  workerGuidance: async () => guidance,
  telemetryContextTrace: async () => TRACE,
  chatSlotSelectionCapabilities: async () => ({ known: true, backend: '' }),
  chatSlotSteering: async () => STEERING,
})
// The tab reads its trace straight through fetch, not through `api`.
const realFetch = globalThis.fetch.bind(globalThis)
globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  if (url.startsWith('/api/telemetry/context-trace')) {
    return Promise.resolve(new Response(JSON.stringify(TRACE), { status: 200, headers: { 'content-type': 'application/json' } }))
  }
  return realFetch(input, init)
}) as typeof globalThis.fetch
store.dispatch(sseSlots([
  { key: 'root', title: 'Tea shop launch', messages: 3, crew_mode_root: true, agent: 'kirocrew-conductor', agent_kind: 'template', project: '/home/me/project' },
] as never))

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
initI18n(params.get('lang') === 'zh-CN' ? 'zh-CN' : 'en')
const width = Number(params.get('w')) || 380

function Frame() {
  const [tab, setTab] = useState<'crew' | 'context'>('crew')
  const openSteering = () => {
    document.title = 'steering opened'
    if (!steeringScene) return
    requestSteeringReveal?.('root')
    setTab('context')
  }
  return (
    <div style={{ width, height: 720 }} className="bg-bg text-text border border-border" data-testid="capture-frame" data-tab={tab}>
      {tab === 'crew'
        ? <ConductorModeCrewPanel root="root" viewing="root" active onOpenSteering={openSteering} />
        : <ContextBreakdownTab slot="root" />}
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
