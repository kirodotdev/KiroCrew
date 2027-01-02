import { createElement } from 'react'
import type { RootState } from '../store'
import type { ConfirmOptions } from '../components/ConfirmDialog'
import { fmtList, joinSentences } from '../i18n/format'
import { i18nT } from '../i18n/t'
import { api } from '../api/client'
import { askedOnce } from '../api/sessionLoading'
import { queryClient } from '../api/queryClient'
import { cronJobsQuery } from '../api/cronJobsQuery'
import type { CronJob } from '../types'
import type { BackgroundTaskList } from '../api/client/backgroundTasks'
import { backgroundTasksKey } from '../pages/chat/backgroundTasks/backgroundTasksData'
import { dashboardAutomationSlotKey } from '../monitoring/automation'
import { closeBusyReasons, openWorkerCount, type CloseBusyReason } from './closeBusyGate'
import { displayName } from '../api/sharedCrewMode'
import { isUnknownPrincipal } from '../api/sharedCrewUi'
import { slotRowByKey } from '../store/slotIndex'

// One literal `i18nT` call per reason, so the key checks can see every key.
export function reasonLine(reason: CloseBusyReason): string {
  switch (reason) {
    case 'approval': return i18nT('hooks.useSessionActions.close_confirm.reason_approval')
    case 'turn': return i18nT('hooks.useSessionActions.close_confirm.reason_turn')
    case 'subagents': return i18nT('hooks.useSessionActions.close_confirm.reason_subagents')
    case 'queue': return i18nT('hooks.useSessionActions.close_confirm.reason_queue')
    case 'workflow': return i18nT('hooks.useSessionActions.close_confirm.reason_workflow')
    case 'goal_loop': return i18nT('hooks.useSessionActions.close_confirm.reason_goal_loop')
    case 'monitor': return i18nT('hooks.useSessionActions.close_confirm.reason_monitor')
    case 'work': return i18nT('hooks.useSessionActions.close_confirm.reason_work')
  }
}

/**
 * The confirmation a session close raises, or `null` when the close should go
 * through without asking. Every close path (sidebar ✕, session menus,
 * ⌘W / Ctrl+W, ⌥⇧W) shows it through the in-app dialog (`askAppConfirm`).
 *
 * The body names the trigger (each kind of live work, or the "Confirm Before
 * Closing Session" setting when nothing is running, with the path to that
 * setting) and its consequence, then one closing line: the conversation and
 * any unsent message are kept. The title stays a yes/no question, and the
 * confirm button restates the action.
 *
 * The "unsent message is kept" part is unconditional. Drafts are stored per
 * session and a close does not clear them, so it holds whether or not one
 * exists; reading the stored draft to decide would lag the composer by its
 * save debounce.
 *
 * `checkBusy` is false for the ⌥⇧W alias, which keeps its shipped behaviour of
 * asking only when the setting is on, unless the close takes a conductor's open
 * workers or another person started the chat (below). It decides only WHETHER
 * to ask; when the alias does ask, the text still names any live work.
 *
 * A chat that scheduled jobs report to (`reportingJobNames`) always asks too, on
 * every path, and names them: while it is closed their results arrive as
 * notifications instead of in the chat.
 *
 * In a shared Crew a close removes the chat for every person in it, so a chat
 * another person started always asks, on every path, and names them. That
 * person is known from the chat's attribution against `viewerIds`, every id
 * that names the verified viewer (the owner writes under several); with no
 * viewer known, nothing is assumed about who started it.
 *
 * `workerKeys` are the keys of the sessions the close takes (the preview's
 * `worker_keys`), `workersBusy` the server's answer whether any of them still owns
 * work (`workers_busy`): the conductor prompt says they stop what they are doing
 * unless they are known to be idle (`workersLive`); `null` keeps that wording.
 */
export function closeConfirmPrompt(
  state: RootState,
  slotKey: string,
  { settingOn, checkBusy = true, viewerIds = [] }: CloseConfirmOptions,
  workers: number | null = 0,
  workerKeys: readonly string[] | null = null,
  workersBusy: boolean | null = null,
): ConfirmOptions | null {
  // Always read the live work for the TEXT: the alias that skips the busy
  // check still must not tell the user "nothing is running" over a live turn.
  const reasons = closeBusyReasons(state, slotKey)
  const tasks = runningTasksLine(state, slotKey)
  const starter = otherStarter(state, slotKey, viewerIds)
  const jobs = jobsLine(reportingJobNames(slotKey), 'close')
  // Taking workers always asks; `null` is a count that could not be read.
  if (workers === null || workers > 0) {
    return conductorClosePrompt(reasons, workers, starter, [tasks, jobs], workersLive(state, workers, workerKeys, workersBusy))
  }
  if (starter === null && !jobs && !settingOn && (!checkBusy || reasons.length === 0)) return null
  // The reasons share one paragraph however many there are.
  const busy = joinSentences([...reasons.map(reasonLine), tasks, jobs])
  const why = starter !== null
    ? joinSentences([i18nT('hooks.useSessionActions.close_confirm.reason_other_starter', { name: starter }), ...(busy ? [busy] : [])])
    : busy || i18nT('hooks.useSessionActions.close_confirm.reason_setting', {
      // The path to the toggle, so the user can find it and turn it off.
      setting: `${i18nT('settings.tabs.chat.label')} › ${i18nT('pages.settings.chatPanel.confirm_before_closing_session')}`,
    })
  return {
    title: i18nT('hooks.useSessionActions.close_confirm.title'),
    // Two paragraphs, not one joined string: a sentence separator differs by
    // language, and a paragraph break needs none.
    body: createElement('div', { className: 'flex flex-col gap-2' },
      createElement('p', { className: 'm-0' }, why),
      createElement('p', { className: 'm-0' }, i18nT('hooks.useSessionActions.close_confirm.actions')),
    ),
    confirmLabel: i18nT('hooks.useSessionActions.close_confirm.confirm'),
  }
}

export interface CloseConfirmOptions { settingOn: boolean; checkBusy?: boolean; viewerIds?: readonly string[] }

/**
 * Whether any of the `workers` sessions a conductor close takes has live work:
 * the server's own answer (`busy`, from each session's activity snapshot), or
 * live work this dashboard already sees by the close gate's rule
 * (`closeBusyReasons`), which can be newer than that answer. True when that
 * cannot be told: no answer, no keys, keys that do not match the count, or a
 * session this dashboard does not list.
 */
function workersLive(state: RootState, workers: number | null, keys: readonly string[] | null, busy: boolean | null): boolean {
  if (busy !== false || keys === null || keys.length !== workers) return true
  return keys.some(key => !slotRowByKey(state.dashboard.slots, key) || closeBusyReasons(state, key).length > 0)
}

/** What `closePreview` answers. */
export interface ClosePreview { workers: number | null; keys: string[] | null; busy: boolean | null }

/**
 * How many open sessions closing `slotKey` would close with it, their keys and
 * whether any of them still owns work, as the server's own close selection
 * answers (`GET .../close-preview`): only the server knows which stamped sessions
 * it still manages. `workers` is `null` when that read fails, `keys` and `busy`
 * also when the gateway sends none.
 */
export async function closePreview(slotKey: string): Promise<ClosePreview> {
  const unknown = { workers: null, keys: null, busy: null }
  try {
    // Asked once: the prompt can do without the count, and the press waits for it.
    const { workers, worker_keys: keys, workers_busy: busy } = await askedOnce(() => api.chatSlotClosePreview(slotKey))
    if (typeof workers !== 'number' || workers < 0) return unknown
    return {
      workers,
      keys: Array.isArray(keys) && keys.every(k => typeof k === 'string') ? keys : null,
      busy: typeof busy === 'boolean' ? busy : null,
    }
  } catch {
    return unknown
  }
}

/** The count alone of `closePreview`, `null` when the read fails. */
export async function closeWorkerCount(slotKey: string): Promise<number | null> {
  return (await closePreview(slotKey)).workers
}

/**
 * Work out the close prompt and hand it to `decide` (`null`: close without
 * asking). Synchronous when no session in the list is stamped with `slotKey`,
 * since such a close cannot take workers (`openWorkerCount`); otherwise it asks
 * the server first (`closePreview`) and builds the prompt from the state as
 * it is when that answer arrives.
 */
export function decideClosePrompt(
  getState: () => RootState,
  slotKey: string,
  opts: CloseConfirmOptions,
  decide: (ask: ConfirmOptions | null) => void,
): void {
  if (openWorkerCount(getState(), slotKey) === 0) {
    decide(closeConfirmPrompt(getState(), slotKey, opts))
    return
  }
  void closePreview(slotKey).then(({ workers, keys, busy }) => decide(closeConfirmPrompt(getState(), slotKey, opts, workers, keys, busy)))
}

/**
 * The names of the scheduled jobs whose results land in the chat `key` names.
 * Only a script job's result goes into the chat that owns it (`session_key`,
 * folded as the server folds it: `dashboard:` off and the persisted filename
 * fold, so a channel-born chat's `slack:<ts>` names its `slack_<ts>` tab), so
 * the rule is: enabled, not silent, `script` set and no `command` (a command
 * wins when both are set). An agent job's result goes to its own tab and the
 * bell, a command job's to the bell. Read from the cached ['cron-jobs'] list so
 * a close never waits on the network; no cached list, no names.
 */
export function reportingJobNames(
  key: string,
  jobs: readonly CronJob[] | undefined = queryClient.getQueryData<CronJob[]>(cronJobsQuery.queryKey),
): string[] {
  const slot = dashboardAutomationSlotKey(key)
  return (jobs ?? []).filter(j => j.enabled && !j.silent && !!j.script && !j.command
    && !!j.session_key && dashboardAutomationSlotKey(j.session_key) === slot).map(j => j.name)
}

/** The line naming `names` (the first three, then a count of the rest) and what
 *  a close or a history delete does to them; `''` for no jobs. */
export function jobsLine(names: readonly string[], action: 'close' | 'delete'): string {
  if (names.length === 0) return ''
  const shown = names.slice(0, 3).map(name => i18nT('hooks.useSessionActions.close_confirm.job_name', { name }))
  const rest = names.length - shown.length
  const jobs = fmtList(rest > 0 ? [...shown, i18nT('hooks.useSessionActions.close_confirm.jobs_more', { count: rest })] : shown)
  return action === 'close'
    ? i18nT('hooks.useSessionActions.close_confirm.reason_jobs', { jobs, count: names.length })
    : i18nT('pages.chatSidebar.delete_history_session_jobs', { jobs, count: names.length })
}

/** The line saying how many running background tasks closing `slotKey` stops, `''`
 *  for none. It adds to a prompt that asks anyway and never raises one: a close that
 *  does not ask names them in its notice (`closeSessionForUndo`). Read from the
 *  chat's cached task list, so a close never waits on the network. `''` too for a tab
 *  of a channel's session (a Slack thread), which outlives its tab with its tasks. */
export function runningTasksLine(state: RootState, slotKey: string): string {
  if (state.dashboard.slots.find(s => s.key === slotKey)?.linked_session_key) return ''
  const list = queryClient.getQueryData<BackgroundTaskList>(backgroundTasksKey(slotKey))
  const count = (list?.tasks ?? []).filter(t => t.status === 'running' && t.backend === 'kas').length
  return count ? i18nT('hooks.useSessionActions.close_confirm.reason_background_tasks', { count }) : ''
}

/** The folder-cleanup row line for a conductor that would take `count` open
 *  workers with it (`null`: the count could not be read); that panel's Close
 *  button is its confirm. */
export function workersLine(count: number | null): string {
  return count === null
    ? i18nT('hooks.useSessionActions.close_confirm.reason_workers_unknown')
    : i18nT('hooks.useSessionActions.close_confirm.reason_workers', { count })
}

/**
 * The one question a conductor close with open workers asks: the title counts
 * the workers (or says "its open workers" when the count could not be read), the
 * body names another person who started it and any live work in the conductor
 * itself, then what happens to the workers (that they stop what they are doing
 * only when `workersLive`), then what is kept. Confirming runs
 * the ordinary close, which takes the workers with it; Cancel closes nothing.
 */
function conductorClosePrompt(reasons: CloseBusyReason[], workers: number | null, starter: string | null, lines: string[], live: boolean): ConfirmOptions {
  const why = [
    ...(starter !== null ? [i18nT('hooks.useSessionActions.close_confirm.reason_other_starter', { name: starter })] : []),
    ...reasons.map(reasonLine),
    ...lines.filter(Boolean),
  ]
  const paragraphs = [
    ...(why.length > 0 ? [joinSentences(why)] : []),
    live
      ? i18nT('hooks.useSessionActions.close_confirm.conductor_workers')
      : i18nT('hooks.useSessionActions.close_confirm.conductor_workers_idle'),
    i18nT('hooks.useSessionActions.close_confirm.actions'),
  ]
  return {
    title: workers === null
      ? i18nT('hooks.useSessionActions.close_confirm.conductor_title_unknown')
      : i18nT('hooks.useSessionActions.close_confirm.conductor_title', { count: workers }),
    body: createElement('div', { className: 'flex flex-col gap-2' },
      ...paragraphs.map((text, i) => createElement('p', { key: i, className: 'm-0' }, text)),
    ),
    confirmLabel: i18nT('hooks.useSessionActions.close_confirm.conductor_confirm'),
  }
}

/** The name of the person who started `slotKey` when that is not the viewer,
 *  or `null`: no verified viewer, no human creator, or the viewer's own chat. */
export function otherStarter(state: RootState, slotKey: string, viewerIds: readonly string[]): string | null {
  if (viewerIds.length === 0) return null
  const creator = state.dashboard.slots.find(s => s.key === slotKey)?.attribution?.creator
  if (!creator || isUnknownPrincipal(creator) || creator.kind !== 'human' || viewerIds.includes(creator.id)) return null
  return displayName(creator) || i18nT('sharedCrew.unattributed')
}
