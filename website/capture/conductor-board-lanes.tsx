/**
 * Capture page for the board lane of a conductor whose worker's sub-agent batch
 * runs between the worker's turns: the REAL `ChatSidebar` on a Working / Idle board.
 *
 * Query string: ?theme=dark|light
 */
import { MIN, at, localRow, mountLocalSidebar, prepareLocalSidebar } from './localSidebarFixture'

prepareLocalSidebar(new URLSearchParams(location.search))
localStorage.setItem('mc-sidebar-width', '640')
localStorage.setItem('mc-chat-config', JSON.stringify({ tagColumnsEnabled: true }))

const COLUMNS = (['working', 'idle'] as const).map((state_key, order) => (
  { id: `col-${state_key}`, name: '', tag_ids: [], mode: 'any', order, source: 'state', state_key }))
const realFetch = window.fetch.bind(window)
window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = new URL(input instanceof Request ? input.url : String(input), location.origin)
  return url.pathname === '/api/chat/tag-columns' ? Response.json(COLUMNS) : realFetch(input, init)
}

mountLocalSidebar([
  { ...localRow({ key: 'c-conductor', title: 'Batch Conductor', last_ts: at(2 * MIN), last_message: 'Review round started.' }),
    crew_work: { open: 1, person: 0, items: [{ worker: 'c-worker', stale_at_ms: Date.now() + 60 * MIN }] } },
  { ...localRow({ key: 'c-worker', title: 'Review Worker', created_by: 'c-conductor', last_ts: at(1 * MIN), last_message: 'Four reviewers are running.' }),
    subagents_running: true },
  localRow({ key: 'c-quiet', title: 'Quiet Session', last_ts: at(9 * MIN), last_message: 'Nothing left to do.' }),
], ['kirocrew'])
