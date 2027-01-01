import { useEffect, useState } from 'react'
import type { Meta, StoryObj } from '@storybook/react-vite'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import dashboardReducer, { sseSlots } from '../store/dashboardSlice'
import { markGatewayConnected } from '../hooks/useWebSocket'
import chatReducer from '../store/chatSlice'
import notificationsReducer, { addNotification, approvalDecisionBegan, approvalDecisionSettled } from '../store/notificationsSlice'
import instancesReducer from '../store/instancesSlice'
import { MEMBERS_ROSTER_QUERY_KEY } from '../api/membersQuery'
import { NotificationsBellButton } from '../shell/topbar/shellHeader'
import { LocalOverlayRoot } from '../components/overlayRoot'
import { SMART_NOTIFICATION_CACHE_KEY } from '../utils/smartNotification'
import { noteFeaturePreviewLockKnown } from '../utils/editionLocks'
import type { ChatSlot, Notification } from '../types'

/**
 * The bell's inbox (Smart notification), the REAL component fed by the
 * real hook: the Command Center's two decision reads are seeded into the query
 * cache and the slot list and one waiting note into the store, so every row is
 * built by the product's own model. Mounted in the REAL bell and sheet over a
 * dashboard-like page: the list of what waits and the detail card beside it (or
 * over the whole sheet on a phone).
 */
const minutesAgo = (m: number) => Date.now() - m * 60_000
const secondsAgo = (m: number) => minutesAgo(m) / 1000
const OPTIONS_TS = new Date(minutesAgo(14)).toISOString()
const NOTE_TS = String(secondsAgo(22))

const SLOTS: ChatSlot[] = [
  { key: 's1', title: 'Runtime Fabric integration', messages: 12, running: false },
  { key: 's2', title: 'Notification design', messages: 8, running: false, needs_input: true },
  { key: 's3', title: 'PR #55140 fix', messages: 20, running: false, has_options: true,
    last_message: 'test_probe_work_ledger timed out on Windows. Rerun it once, or change the assertion?',
    options: ['Rerun once', 'Change the assertion', 'Leave it'], options_ts: OPTIONS_TS },
  { key: 's4', title: 'Nightly docs check', messages: 6, running: false },
  { key: 'member-scout', title: 'Scout', messages: 3, running: false, mode: 'member', agent: 'Scout' },
  { key: 'w1', title: 'EC2 load test', messages: 5, running: false, created_by: 'member-scout', mate_root: 'member-scout',
    pending_approval: true, last_activity_ts: new Date(minutesAgo(31)).toISOString(),
    pending_approval_info: { origin: 'native', request_id: 'r1', request_mid: 'm1', tool: 'shell', tool_kind: 'execute',
      tool_input: 'aws ec2 describe-instances --filters Name=tag:Purpose,Values=load-test', tool_purpose: 'List the load-test hosts and their state, read only.' } },
]

/** What `GET /api/notifications/inbox` adds to the live list: each item's chat context. */
const tx = (text: string) => ({ text, truncated: false })
const SERVER_ITEMS = [
  { id: 'approval:a1:i1', slot: 's1', context: { request: tx('Merge round 31 and run the guard files, then push.'), last_reply: tx('Round 31 is merged and all six guard files pass. Pushing to feat/runtime-fabric next.') } },
  { id: 'native:w1:r1:m1', slot: 'w1', context: { request: tx('Check the load-test hosts before tonight’s run.'), last_reply: tx('I need the instance list to see which hosts are still up.') } },
  { id: 'note:' + NOTE_TS, slot: 's4', answer: [{ action: 'ack', method: 'POST', path: '/api/notifications/ack', body: { ts: NOTE_TS } }],
    // With session summaries on, the chat's summary leads the background.
    context: { intent: { initial_intent: tx('Keep every link in the docs working.'), progress: tx('40 of 212 pages checked, two broken links found.') },
      request: tx('Check every docs link and fix the broken ones.'), last_reply: tx('40 of 212 pages are checked. Two links are broken so far.') } },
  { id: 'options:s3:' + OPTIONS_TS, slot: 's3', context: { request: tx('Get CI green on PR #55140.') }, brief: {
    reply: tx([
      'CI is red on one test: `test_probe_work_ledger` timed out on **Windows**. Linux and macOS pass.',
      'The test waits on the wall clock for a ledger write, and the Windows runner was slow. **I recommend changing the assertion**: it then checks the write itself, so it cannot time out again.',
      '- **Rerun once**: likely green now, but the same timeout can come back on a slow runner.',
      '- **Change the assertion**: one small commit; CI runs again and the test stops depending on speed.',
      '- **Leave it**: the PR stays red and cannot merge.',
      '[OPTIONS: Rerun once | Change the assertion | Leave it]',
    ].join('\n\n')) } },
]

/** The kinds `Waiting` has none of: a change only the chat can take, a one-time reminder, a
 *  note with several actions of its own, and an approval row this tab raised. */
const OTHER_SLOTS: ChatSlot[] = [
  { key: 's1', title: 'Runtime Fabric integration', messages: 12, running: false },
  { key: 's5', title: 'Raise the cache size', messages: 9, running: false, needs_full_chat: true, last_activity_ts: new Date(minutesAgo(40)).toISOString() },
]
const REMINDER_TS = String(secondsAgo(18))
const APP_NOTE_TS = String(secondsAgo(12))
const ack = (ts: string) => [{ action: 'ack', method: 'POST', path: '/api/notifications/ack', body: { ts } }]
const OTHER_ITEMS = [
  { id: 'chat:s5', slot: 's5', context: { request: tx('Raise the cache size so the first page loads faster.'),
    last_reply: { text: 'I measured three sizes on the staging data. 512 MB removes almost every miss, 1 GB removes a few more, and 2 GB is no better than 1 GB. The change below sets 1 GB and restarts the cache', truncated: true } } },
  { id: 'note:' + REMINDER_TS, slot: null, answer: [{ action: 'dismiss', method: 'DELETE', path: '/api/notifications', body: { ts: REMINDER_TS } }] },
  { id: 'note:' + APP_NOTE_TS, slot: null, answer: ack(APP_NOTE_TS) },
  // The task runner gave no reason with its request.
  { id: 'approval:a7:i7', slot: 's1', brief: {}, context: { request: tx('Merge round 31, then push.'), last_reply: tx('Round 31 is merged. Pushing next.') } },
]
const LOCAL_ROW: Omit<Notification, 'ts' | 'title' | 'body'> = { kind: 'approval', _local: true, slot: 's1' }
const OTHER_NOTES: Notification[] = [
  { kind: 'cron', channel: 'system.cron', one_shot: true, inbox: 'waiting', title: 'Call the bank', body: 'Ask about the card that arrives this week.', ts: REMINDER_TS },
  { kind: 'agent', source: 'app:release-watch', channel: 'release-watch.alerts', priority: 'critical', inbox: 'waiting', title: 'Release 4.2 cannot be signed',
    body: 'The signing certificate expired this morning, so the release build stops at **Sign**.', ts: APP_NOTE_TS,
    actions: [{ id: 'renew', label: 'Renew the certificate', url: '/apps/release-watch/certificates' }, { id: 'build', label: 'See the build', url: '/apps/release-watch/builds/42' }] },
  { ...LOCAL_ROW, title: 'Tool approval: shell', body: '**Source:** taskrunner\n\n```approval-command\ngit push origin HEAD\n```', ts: String(secondsAgo(4)), approval_id: 'a7', approval_instance: 'i7' },
  { ...LOCAL_ROW, title: 'Tool approval: deploy', body: 'make deploy', ts: String(secondsAgo(50)), approval_id: 'a8', approval_instance: 'i8' },
]

/** The kinds neither has: a choice with an option only its chat can take, a conductor's
 *  two waiting workers and a third that asks in its own chat, an approval that covers
 *  the session, and a question whose answer goes back to its chat (`Returned`). */
const MORE_SLOTS: ChatSlot[] = [
  { key: 's6', title: 'Release notes 4.2', messages: 11, running: false, has_options: true,
    last_message: 'The notes are ready. Review them first, or publish now?', options: ['/review the notes', 'Publish now', 'Wait for Friday'], options_ts: OPTIONS_TS },
  { key: 's7', title: 'Load test cleanup', messages: 7, running: false },
  { key: 's8', title: 'Search page copy', messages: 4, running: false, needs_input: true },
  { key: 'crew1', title: 'Ship the search page', messages: 14, running: false, crew_mode_root: true },
  { key: 'cw1', title: 'Write the search tests', messages: 5, running: false, crew_root: 'crew1', created_by: 'crew1', pending_approval: true,
    last_activity_ts: new Date(minutesAgo(9)).toISOString(),
    pending_approval_info: { origin: 'native', request_id: 'r9', request_mid: 'm9', tool: 'shell', tool_kind: 'execute', tool_input: 'npm run test', tool_purpose: 'Run the new tests.' } },
  { key: 'cw2', title: 'Build the search page', messages: 6, running: false, crew_root: 'crew1', created_by: 'crew1', pending_approval: true,
    last_activity_ts: new Date(minutesAgo(7)).toISOString(),
    pending_approval_info: { origin: 'native', request_id: 'r10', request_mid: 'm10', tool: 'shell', tool_kind: 'execute', tool_input: 'npm run build', tool_purpose: 'Build the page.' } },
  // Its question is a card only its own chat draws, so it is no approval of its conductor's.
  { key: 'cw3', title: 'Pick the search index', messages: 4, running: false, crew_root: 'crew1', created_by: 'crew1', pending_approval: true, needs_full_chat: true,
    last_activity_ts: new Date(minutesAgo(6)).toISOString() },
]
const MORE_APPROVALS = [{ id: 'a2', instance: 'i2', slot: 's7', source: 'chat', tool: 'shell', ts: secondsAgo(3), session_allow: 'aws ec2',
  tool_input: 'aws ec2 create-tags --resources i-0123456789abcdef0 --tags Key=cleanup,Value=tonight', tool_purpose: 'The load test is over. This tag lets the nightly cleanup remove its host.' }]
const MORE_QUESTIONS = [{ slot: 's8', ask_id: 'q8', ts: secondsAgo(5), questions: [{ question: 'Which tone should the page use?', header: 'Tone',
  options: [{ label: 'Plain', description: 'Short sentences' }, { label: 'Playful', description: 'A few jokes' }] }] }]
/** What another connected crew lists: a conductor whose two workers wait on a tool decision. */
const CREW = { id: 'box', name: 'Build box', was_connected: true, status: { state: 'connected' } }
const CREW_ITEMS = [{ id: 'crew-approval:lead', dismiss_id: 'crew-approval:lead', dismiss_ids: ['native:w1:r1:m1', 'native:w2:r2:m2'], crew_count: 2, safety_flagged: '1',
  kind: 'approval', slot: 'lead', open: 'lead', ts: secondsAgo(7), title: 'Ship the search page', chat_title: 'Ship the search page', summary: '', brief: {}, payload: {}, answer: null,
  context: { request: tx('Ship the search page this week.'), last_reply: tx('Two workers are on it: one writes the tests, one builds the page.') } }]
/** Dispatched on the window to end the question elsewhere, after a pick in its card. */
const RETIRE_EVENT = 'story:retire-questions'

/** Which items a story's inbox read lists, or `fail` for a gateway that does not answer it. */
type InboxRead = 'waiting' | 'others' | 'long' | 'fail'
/** The choice's reply, repeated until it no longer fits its part of the card. */
const LONG_ITEMS = SERVER_ITEMS.map(item => (item.brief ? { ...item, brief: { reply: tx([1, 2, 3].map(() => item.brief.reply.text).join('\n\n')) } } : item))
const READS: Record<Exclude<InboxRead, 'fail'>, unknown[]> = { waiting: SERVER_ITEMS, others: OTHER_ITEMS, long: LONG_ITEMS }

/** The story's only server: the inbox read the hook takes the briefs from, and a Mark
 *  read that lands, or is refused with *ackFails*. */
function stubInboxRead(read: InboxRead | undefined, ackFails: boolean, original: typeof window.fetch) {
  const json = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }))
  window.fetch = (input, init) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
    if (url.includes(`/api/instances/${CREW.id}/`)) return json({ enabled: true, items: CREW_ITEMS })
    if (url.includes('/api/notifications/inbox')) return read === 'fail' ? json({}, 503) : json({ enabled: true, items: read ? READS[read] : [] })
    if (url.includes('/api/notifications/ack')) return ackFails ? json({}, 500) : json({ ok: true })
    return original.call(window, input, init)
  }
}

/**
 * Before each story: its server and Smart notification on (the value the bell
 * keeps). Both are put back after it, so no later story in the same browser
 * inherits a wrapped `fetch` or the setting (`inboxRead` is the story's own
 * parameter: what the inbox read answers).
 */
function storyEnvironment({ parameters }: { parameters: { inboxRead?: InboxRead; ackFails?: boolean } }): () => void {
  const original = window.fetch
  const kept = localStorage.getItem(SMART_NOTIFICATION_CACHE_KEY)
  stubInboxRead(parameters.inboxRead, !!parameters.ackFails, original)
  localStorage.setItem(SMART_NOTIFICATION_CACHE_KEY, '1')
  return () => {
    window.fetch = original
    if (kept === null) localStorage.removeItem(SMART_NOTIFICATION_CACHE_KEY)
    else localStorage.setItem(SMART_NOTIFICATION_CACHE_KEY, kept)
  }
}

function makeEnv(seeded: boolean, one = false, others = false, more = false, muted = false, crew = false) {
  const store = configureStore({ reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer, instances: instancesReducer } })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  markGatewayConnected(store.dispatch)
  store.dispatch(sseSlots(more ? MORE_SLOTS : others ? OTHER_SLOTS : seeded ? SLOTS : []))
  qc.setQueryData(['global-approvals'], seeded ? [{
    id: 'a1', instance: 'i1', slot: 's1', source: 'chat', tool: 'shell', ts: secondsAgo(2),
    tool_input: [
      'git fetch origin main && git rebase origin/main',
      'python3 scripts/check_black_formatting.py && python3 scripts/check_file_line_cap.py',
      'cd website && npx tsc -p tsconfig.app.json && npm run lint',
      'git push --force-with-lease origin HEAD:refs/heads/feat/runtime-fabric-round-31-guard-files-and-the-very-long-branch-name',
    ].join(' \\\n  && '),
    tool_purpose: 'Round 31 is merged and all six guard files pass. CI reruns after the push.',
  }] : more ? MORE_APPROVALS : [])
  // Crew Mode is on once the gateway's Feature Previews lock is known.
  if (more) noteFeaturePreviewLockKnown()
  qc.setQueryData(['command-center', 'questions'], Object.assign(seeded ? [{
    slot: 's2', ask_id: 'q1', ts: secondsAgo(6),
    brief: {
      background: 'The release branch is cut, and two fixes landed after the cut.',
      why_you: 'Only you can decide whether a late fix ships in this release.',
    },
    questions: [{ question: 'Ship the two late fixes in this release?', header: 'Late fixes',
      recommended: 'Ship both', recommended_reason: 'Both fixes are small and already tested.',
      options: [
        { label: 'Ship both', description: 'Cherry-pick both fixes', consequence: 'The release moves one day later.' },
        { label: 'Hold them', description: 'They go in the next release', consequence: 'Users keep the bug for two more weeks.' },
      ] }],
  }] : more ? MORE_QUESTIONS : [], { resolved: {} }))
  // Smart notification is on: the setting the bell reads (the value it keeps is
  // set by `storyEnvironment`).
  qc.setQueryData(['kirocrewConfig'], { dashboard: { smart_notification: true } })
  qc.setQueryData([...MEMBERS_ROSTER_QUERY_KEY], [{ name: 'Scout', slug: 'scout', slot_key: 'member-scout', running: false }])
  if (crew) qc.setQueryData(['instances'], { instances: [CREW] })
  if (seeded || one) {
    store.dispatch(addNotification({
      kind: 'agent', channel: 'system.turn', title: 'A chat stopped', inbox: 'waiting', slot: 's4',
      body: 'The chat stalled and could not recover. Open the chat to start a new one.', ts: NOTE_TS,
    }))
  }
  if (muted) {
    store.dispatch(addNotification({
      kind: 'cron', channel: 'system.cron', title: 'Water the plants', inbox: 'waiting', silenced: true, priority: 'passive',
      body: 'Every Thursday evening.', ts: String(secondsAgo(20)),
    }))
  }
  if (others) {
    for (const note of OTHER_NOTES) store.dispatch(addNotification(note))
    // The deploy request was decided on another device while this tab was sending its answer.
    const gone = OTHER_NOTES[OTHER_NOTES.length - 1].ts
    store.dispatch(approvalDecisionBegan(gone))
    store.dispatch(approvalDecisionSettled({ ts: gone, outcome: 'refused' }))
  }
  return { store, qc }
}

/** The dashboard's top bar with the REAL bell, opened on mount, over a page: the
 *  sheet draws its list of what waits and the detail card in the detail panel's
 *  slot, as the shell does. */
/** A page as busy as Settings > Notifications: headings, high-contrast text and a
 *  column of toggles over the whole viewport, so anything that reads through the
 *  sheet shows. Not part of the product: a backdrop for judging the sheet. */
function BusyPage() {
  const rows = Array.from({ length: 22 }, (_, i) => i)
  return <div className="flex-1 overflow-hidden p-6 grid grid-cols-[repeat(4,minmax(0,1fr))] gap-6" aria-hidden="true">
    {[0, 1, 2, 3].map(col => <div key={col} className="space-y-3">
      <h2 className="m-0 text-[22px] font-bold text-text-strong">Customize section {col + 1}</h2>
      {rows.map(i => <div key={i} className="flex items-center justify-between gap-3 border-b border-border pb-2">
        <span className="text-[14px] font-semibold text-text-strong">Readable setting {col + 1}.{i + 1}</span>
        <span className={`w-9 h-5 rounded-full shrink-0 ${i % 2 ? 'bg-accent' : 'bg-border'}`} />
      </div>)}
    </div>)}
  </div>
}

function DashboardFrame({ seeded = false, one = false, others = false, more = false, busy = false, muted = false, crew = false }: { seeded?: boolean; one?: boolean; others?: boolean; more?: boolean; busy?: boolean; muted?: boolean; crew?: boolean }) {
  const [env] = useState(() => makeEnv(seeded, one, others, more, muted, crew))
  useEffect(() => {
    const open = () => document.querySelector<HTMLButtonElement>('[data-testid="notifications-bell-host"] button')?.click()
    const t = window.setTimeout(open, 300)
    const retire = () => { env.qc.setQueryData(['command-center', 'questions'], Object.assign([], { resolved: {} })) }
    window.addEventListener(RETIRE_EVENT, retire)
    return () => { window.clearTimeout(t); window.removeEventListener(RETIRE_EVENT, retire) }
  }, [env])
  return (
    <QueryClientProvider client={env.qc}>
      <Provider store={env.store}>
        <MemoryRouter initialEntries={['/settings/general']}>
          <LocalOverlayRoot hidden={false}>
            <div data-shot style={{ height: '100vh', display: 'flex', flexDirection: 'column' }} className="bg-bg">
              <div className="h-12 shrink-0 flex items-center justify-end gap-2 px-3 border-b border-border">
                <NotificationsBellButton dndBadge={false} />
              </div>
              {busy ? <BusyPage /> : <div className="flex-1 p-8 text-muted text-[13px]">
                <div className="max-w-xl space-y-3" aria-hidden="true">
                  <div className="h-6 w-48 rounded bg-bg-hover" />
                  <div className="h-24 rounded-lg bg-bg-hover" />
                  <div className="h-24 rounded-lg bg-bg-hover" />
                </div>
              </div>}
            </div>
          </LocalOverlayRoot>
        </MemoryRouter>
      </Provider>
    </QueryClientProvider>
  )
}

const meta = {
  title: 'Notifications/NotificationInbox',
  parameters: { layout: 'fullscreen' },
  beforeEach: storyEnvironment,
} satisfies Meta

export default meta
type Story = StoryObj<typeof meta>

/** A coordinator approval, a question card, an `[OPTIONS:]` follow-up, a Bot session's approval and a waiting note. */
export const Waiting: Story = { parameters: { inboxRead: 'waiting' }, render: () => <DashboardFrame seeded /> }

/** A reply too long for the card: it scrolls inside its part, with a cue that there is more. */
export const LongReply: Story = { parameters: { inboxRead: 'long' }, render: () => <DashboardFrame seeded /> }

/** What `Waiting` has none of: a change only its chat can take, a reminder, a note with
 *  several actions, a tab's own approval row, and the notice of one decided elsewhere. */
export const Others: Story = { parameters: { inboxRead: 'others' }, render: () => <DashboardFrame others /> }

/** A choice only partly answerable here, a conductor's waiting workers as one item and a
 *  worker's question as another, an approval that covers the session, and a question that
 *  `story:retire-questions` ends elsewhere. */
export const More: Story = { render: () => <DashboardFrame more /> }

/** Another crew's conductor, whose waiting workers are one item that counts them. */
export const AnotherCrew: Story = { render: () => <DashboardFrame crew /> }

/** The gateway does not answer the inbox read: each card says so and its answer still works. */
export const ReadFailed: Story = { parameters: { inboxRead: 'fail' }, render: () => <DashboardFrame seeded /> }

/** The gateway refuses Mark read: the list names the note, which stays on it. */
export const MarkReadRefused: Story = { parameters: { inboxRead: 'others', ackFails: true }, render: () => <DashboardFrame others /> }

/** Do Not Disturb silenced a reminder: it waits under Show muted. */
export const Muted: Story = { parameters: { inboxRead: 'waiting' }, render: () => <DashboardFrame one muted /> }

/** Nothing waits on the person. */
export const Empty: Story = { render: () => <DashboardFrame /> }

/** Over a busy page: one waiting item. */
export const BusyOne: Story = { parameters: { inboxRead: 'waiting' }, render: () => <DashboardFrame one busy /> }

/** Over a busy page: five waiting items. */
export const BusyFive: Story = { parameters: { inboxRead: 'waiting' }, render: () => <DashboardFrame seeded busy /> }

/** Over a busy page: nothing waits. */
export const BusyEmpty: Story = { render: () => <DashboardFrame busy /> }
