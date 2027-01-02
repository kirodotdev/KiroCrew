/**
 * Isolated capture entry for the composer's `$` skill picker over nested skills
 * (#42694): group folders carry a short leaf, the SKILL.md `name:` carries the
 * full name, so the row shows the name as its main label and the path on the
 * second line next to the description.
 *
 * The component is the real one, imported unmodified; only `api.skills` is a
 * fixture, stubbed on the api client the same way the suite stubs it. What a
 * screenshot falsifies here and a test cannot: that the path reads as a smaller
 * second line rather than competing with the name, that a long path plus a
 * description still fit one row without wrapping, and that both lines carry a
 * theme token so neither disappears in dark mode.
 *
 * WHY ISOLATED: the picker is a portalled menu anchored to a measured rect inside
 * the chat composer, which needs the app shell, a live websocket and a seeded
 * session to reach; a half-stubbed shell renders its error boundary instead.
 *
 * `theme` and `q` come from the query string: ?theme=light&q=ops. An empty `q`
 * lists the whole catalog. `app=off` switches off the app that brings `grill`
 * after the list was read once.
 */
import { createRoot } from 'react-dom/client'
import { useRef } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import SkillPickerMenu from '../src/components/SkillPickerMenu'
import { useWebSocket } from '../src/hooks/useWebSocket'
import { store } from '../src/store'
import { api } from '../src/api/client'
import { initI18n } from '../src/i18n/all'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') === 'light' ? 'light' : 'dark'
document.documentElement.setAttribute('data-theme', theme)
const query = params.get('q') ?? ''

// The five skills from the issue, plus one flat skill whose name, folder and key
// coincide, so the frame shows the unchanged single-line case beside the new one.
const SKILLS = [
  { key: 'finance/reports/quarterly-close', name: 'finance-reports-quarterly-close', description: 'Close the quarter: reconcile, accrue, report', source: 'kirocrew' },
  { key: 'ops/oncall/handoff-summary', name: 'ops-oncall-handoff-summary', description: 'Summarize the on-call week for the next engineer', source: 'kirocrew' },
  { key: 'data/warehouse/query-lineage', name: 'data-warehouse-query-lineage', description: 'Trace a query back to its source tables', source: 'kirocrew' },
  { key: 'data/warehouse/freshness-check', name: 'data-warehouse-freshness-check', description: 'Check table freshness against SLAs', source: 'kirocrew' },
  { key: 'support/triage/escalation', name: 'support-triage-escalation', description: 'Escalate a case with the right context', source: 'kirocrew' },
  // A second group ending in the same leaf: both rows list, told apart by the path.
  { key: 'ops/oncall/escalation', name: 'ops-oncall-escalation', description: 'Page the on-call and hand over context', source: 'kirocrew' },
  { key: 'grill', name: 'grill', description: 'Structured questioning before action', source: 'kirocrew' },
]
let off = false
const ws = { readyState: 1, send() {}, close() {}, onmessage(_: { data: string }) {} }
/** The gateway's word that the app is off, right after the list was read once. */
const switchOff = () => { off = true; ws.onmessage({ data: JSON.stringify({ type: 'app_state', data: { app: 'grill-app', enabled: false, seq: 1, boot: 'b' } }) }) }
api.skills = async () => {
  if (params.get('app') === 'off' && !off) setTimeout(switchOff, 100)
  return SKILLS.filter(s => !off || s.key !== 'grill')
}
// The two reads the socket hook makes as it mounts, answered here.
api.notificationDnd = async () => ({ until: null, manual: false })
api.monitorContract = async () => ({})
function AppOff() {
  useWebSocket()
  return null
}
if (params.get('app') === 'off') Object.defineProperty(window, 'WebSocket', { value: function () { return ws } })

/** The anchor the chat composer would be: bottom of the viewport, so the menu
 *  opens upward exactly as it does in the dashboard. */
function Scene() {
  const anchor = useRef<HTMLDivElement>(null)
  return (
    <div style={{ height: '100vh', position: 'relative' }}>
      <div
        ref={anchor}
        style={{ position: 'absolute', bottom: 16, left: 16, right: 16 }}
        className="px-3 py-2 text-[13px] font-mono text-text border border-border rounded-lg bg-card"
      >
        ${query}
      </div>
      <SkillPickerMenu query={query} project="/workspace/demo" anchorRef={anchor} open onSelect={() => {}} onClose={() => {}} />
    </div>
  )
}

initI18n('en')
const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={qc}>
    <Provider store={store}>{params.get('app') === 'off' && <AppOff />}<Scene /></Provider>
  </QueryClientProvider>,
)
