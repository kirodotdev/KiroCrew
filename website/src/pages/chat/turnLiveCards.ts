import { useCallback, useEffect, useLayoutEffect, useMemo, useRef } from 'react'

import { useAppDispatch, useAppSelector, type RootState } from '../../store'
import { forgetDrivenRuns, isActiveSubagent } from '../../store/chatSlice'
import { hasTurnPicture, runTurnKey } from '../../hooks/useComputerUseFrame'
import { sanitizeLlmOutput } from '../../utils/sanitize'
import type { ChatMessage, SubagentActivity } from '../../types'
import type { DrivingRun } from '../../types/drivingRun'
import { browserLiveAnchor } from './BrowserLiveCard'
import { isComputerUseToolMessage } from './ComputerUseLiveCard'
import { extractSpawnRunLaunch } from './SubagentRunCard'
import { endsRunTurn, isRecoveryInjection, opensRunTurn } from './groupDisplayItems'
import type { DisplayItem, TurnItem } from './types'

/**
 * Which live desktop cards a transcript turn draws beyond what its own rows say. The browser
 * cards are not placed here.
 *
 * Two facts come from outside a turn's rows. A message sent into a running turn (a
 * steer) ends the display turn above it while the agent goes on, so the last display turn
 * of the running work that holds a call keeps its card running (`heldBy`). And a
 * sub-agent drives its window under a session of its own, with no row in this chat, so
 * its card is drawn in the turn that started it (`turnOfRun`), for as long as the run goes
 * on, also past that turn's end.
 */

type CardAnchor = ReturnType<typeof browserLiveAnchor>

export interface PlacedCard {
  /** The run turn's first Computer Use call here: the card's identity, which its picture is
   *  kept under. */
  anchor: CardAnchor
  /** Its last one here, which the card stands under. */
  after: string
}

/** What a desktop card anchors on: its row's own durable id. Not its call id alone, which an
 *  engine that starts over can give out again in the same chat. */
export function desktopLiveAnchor(msg: ChatMessage): CardAnchor {
  const { mid, tool_call_id: id } = msg.meta ?? {}
  const { key, ts } = browserLiveAnchor(msg)
  return { key: typeof mid === 'string' && mid ? `row:${mid}` : id ? `${key}@${msg.ts ?? ''}` : key, ts }
}

/** What a turn draws beyond its rows. A turn with nothing of it gets none. */
export interface TurnLive {
  /** The turn is over on screen, but the work its Computer Use calls belong to goes on. */
  desktopHeld: boolean
  /** One card for each run turn that shares this display turn, as a message parked behind
   *  the first one does; absent when it is simply one for the turn's own calls. */
  desktopCards?: readonly PlacedCard[]
  runs: readonly DrivingRun[]
}

const NO_RUNS: readonly DrivingRun[] = []
const NO_SUBAGENTS: Record<string, SubagentActivity> = {}

/** What a sub-agent's row and its live card call it: the caller's label, else the start of
 *  its task, else its agent. '' when it names none of them yet. */
export function subagentName(a: Pick<SubagentActivity, 'label' | 'task' | 'agent'>): string {
  const task = a.task || ''
  return sanitizeLlmOutput(a.label || '')
    || sanitizeLlmOutput(task.slice(0, 80)) + (task.length > 80 ? '…' : '')
    || sanitizeLlmOutput(a.agent)
}

const sameRun = (a: DrivingRun, b: DrivingRun) =>
  a.id === b.id && a.session === b.session && a.name === b.name && a.since === b.since && a.started === b.started && a.top === b.top && a.row?.mid === b.row?.mid && a.row?.ts === b.row?.ts && a.running === b.running

const sameRuns = (a: readonly DrivingRun[], b: readonly DrivingRun[]) =>
  a.length === b.length && a.every((run, i) => sameRun(run, b[i]))

/** The runs of chat `slot` that left its list. An own key alone: a chat may have the name of
 *  an Object method. */
const dismissedRuns = (s: RootState, slot: string) => {
  const all = s.chat.drivenRuns
  return all && Object.hasOwn(all, slot) ? all[slot] : undefined
}

/** `useDrivingRuns` over a state in hand. */
export function drivingRuns(s: RootState, slot: string | null | undefined): readonly DrivingRun[] {
  if (!slot) return NO_RUNS
  const held = slot === s.chat.activeSlot ? s.chat.subagents : s.chat.slotActivity[slot]?.subagents ?? NO_SUBAGENTS
  const drove = (a: Pick<SubagentActivity, 'id' | 'label' | 'task' | 'agent' | 'childSession' | 'computerUse'>, running: boolean): DrivingRun[] => a.computerUse
    ? [{ id: a.id, session: a.childSession || `subagent:${a.id}`, name: subagentName(a), ...a.computerUse, running }]
    : []
  const runs = [
    ...Object.values(held).flatMap(a => drove(a, isActiveSubagent(a))),
    // Dismissed from the list, or no longer known to the gateway: ended, and still shown.
    ...Object.values(dismissedRuns(s, slot) ?? {}).flatMap(a => (held[a.id]?.computerUse ? [] : drove(a, false))),
  ]
  return runs.length ? runs.sort((a, b) => a.started - b.started || a.since - b.since || (a.id < b.id ? -1 : 1)) : NO_RUNS
}

/** The sub-agents the gateway placed in chat `slot` that drove a window, oldest first. */
export function useDrivingRuns(slot: string | null | undefined): readonly DrivingRun[] {
  // One selector per chat: a render that finds the same store does not read the runs again.
  return useAppSelector(useCallback((s: RootState) => drivingRuns(s, slot), [slot]), sameRuns)
}

/**
 * Lets go of the dismissed runs of chat `slot` that have nothing left to show: no row of
 * `rows` places them, and no picture of theirs is kept. An ended card draws nothing without
 * a picture, so one whose row comes back later has lost nothing.
 */
export function useForgetGoneRuns(slot: string | null | undefined, runs: readonly DrivingRun[], rows: readonly ChatMessage[]): void {
  const dispatch = useAppDispatch()
  const dismissed = useAppSelector(useCallback((s: RootState) => (slot ? dismissedRuns(s, slot) : undefined), [slot]))
  const newest = rows.at(-1)
  useEffect(() => {
    if (!slot || !dismissed) return
    const ids = runs.filter(run => dismissed[run.id] && rowOfRun(rows, run) < 0 && !hasTurnPicture(run.session, runAnchor(run))).map(run => run.id)
    if (ids.length) dispatch(forgetDrivenRuns({ slot, ids }))
    // The rows are read as they come and go, not as one grows.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [slot, dismissed, runs, rows.length, newest?.ts])
}

/** What a sub-agent's card keeps its picture under. */
export const runAnchor = (run: Pick<DrivingRun, 'id'>): string => runTurnKey(run.id)

const singles = (item: DisplayItem): ChatMessage[] =>
  item.kind === 'turn' ? item.items.flatMap(it => (it.kind === 'single' ? [it.msg] : [])) : item.kind === 'single' ? [item.msg] : []

/**
 * Whether the running work holds an `isCall` row, read from its newest row back: `true` at
 * the call, `false` at the row that opened the work or that ended the work before it, null
 * when `rows` run out first. That end is all that parts a message parked behind a turn from
 * it: its row was written while that turn went on (`queuedEntryId`), so it opens no work of
 * its own. `at` carries the walk over several parts of the work.
 */
function holdsCall(rows: readonly ChatMessage[], isCall: (msg: ChatMessage) => boolean, at = { resumed: false }): boolean | null {
  for (let k = rows.length - 1; k >= 0; k--) {
    const row = rows[k]
    const end = endsRunTurn(row)
    // A `recovery` below a reply that was not the turn's last took that turn up again.
    if (end === 'final' || (end && !at.resumed)) return false
    if (isCall(row)) return true
    if (opensRunTurn(row)) return false
    at.resumed = isRecoveryInjection(row) || (at.resumed && !end)
  }
  return null
}

/** Whether a turn that still runs on screen is the running work that made its newest
 *  `isCall` row. The slot may run again while the last turn here is over: a turn the agent
 *  or a schedule started shows no row before its first. */
export const turnHoldsCall = (items: readonly TurnItem[], isCall: (msg: ChatMessage) => boolean): boolean =>
  holdsCall(items.flatMap(it => (it.kind === 'single' ? [it.msg] : [])), isCall) === true

/** The display turn above the last one that still belongs to the running work and holds its
 *  newest `isCall` row, or null. */
function heldBy(items: readonly DisplayItem[], isCall: (msg: ChatMessage) => boolean): DisplayItem | null {
  const at = { resumed: false }
  for (let i = items.length - 1; i >= 0; i--) {
    const item = items[i]
    const holds = holdsCall(singles(item), isCall, at)
    if (holds !== null) return holds && i < items.length - 1 ? item : null
    if (item.kind === 'turn' && item.wake) return null
  }
  return null
}

/** The run ids each turn's launch rows name. A settled turn keeps its object across a
 *  flush, so its outputs (up to a megabyte each) are read once. */
const launchedBy = new WeakMap<DisplayItem, ReadonlySet<string>>()
function launched(turn: DisplayItem): ReadonlySet<string> {
  let ids = launchedBy.get(turn)
  if (!ids) {
    ids = new Set(singles(turn).flatMap(m => (m.role === 'tool' ? extractSpawnRunLaunch(m)?.ids ?? [] : [])))
    launchedBy.set(turn, ids)
  }
  return ids
}

/** Whether a row is the launch that names this run, or the one above a nested run. */
const launches = (msg: ChatMessage, run: DrivingRun): boolean => {
  const ids = msg.role === 'tool' ? extractSpawnRunLaunch(msg)?.ids : undefined
  return !!ids && (ids.includes(run.id) || (!!run.top && ids.includes(run.top)))
}

/** Whether a row is the one the gateway stamped as the run's place. */
const isPlace = (msg: ChatMessage, run: DrivingRun): boolean =>
  !!run.row && (msg.meta?.mid ? msg.meta.mid === run.row.mid : !!msg.ts && msg.ts === run.row.ts)

/** The row of `rows` a run's card stands under: the launch row that names it, which also
 *  holds for a run that waited for a free place, else the row the gateway stamped as it
 *  started. -1 when neither is here: the turn is not loaded, or an edit removed it. */
export function rowOfRun(rows: readonly ChatMessage[], run: DrivingRun): number {
  const launch = rows.findIndex(m => launches(m, run))
  return launch >= 0 ? launch : rows.findIndex(m => isPlace(m, run))
}

const rowsOf = (item: TurnItem): readonly ChatMessage[] => (item.kind === 'single' ? [item.msg] : item.msgs)

/** `rowOfRun` for the rows of one turn on screen: the position of the item that has it. */
export function itemOfRun(items: readonly TurnItem[], run: DrivingRun): number {
  const launch = items.findIndex(it => it.kind === 'single' && launches(it.msg, run))
  return launch >= 0 ? launch : items.findIndex(it => rowsOf(it).some(m => isPlace(m, run)))
}

/** The turn that started a run, or the row outside any turn it was started from (a prompt, a
 *  lone reply). A turn that begins below that row does not move the card, so its full screen
 *  stays open. */
function turnOfRun(items: readonly DisplayItem[], run: DrivingRun): DisplayItem | undefined {
  const launch = items.find(t => t.kind === 'turn' && (launched(t).has(run.id) || (!!run.top && launched(t).has(run.top))))
  if (launch) return launch
  return items.findLast(item => (item.kind === 'turn' ? item.items : [item]).some(it => rowsOf(it).some(m => isPlace(m, run))))
}

/** The desktop cards of the display turns that more than one run turn shares: each has its
 *  own, at its own calls. */
function placeCards(items: readonly DisplayItem[]): Map<DisplayItem, readonly PlacedCard[]> {
  const placed = new Map<DisplayItem, readonly PlacedCard[]>()
  let resumed = false
  for (let i = items.length - 1; i >= 0; i--) {
    const here: PlacedCard[] = []
    let card: PlacedCard | null = null
    for (const row of singles(items[i]).reverse()) {
      const end = endsRunTurn(row)
      if (end === 'final' || (end && !resumed)) card = null
      if (isComputerUseToolMessage(row)) {
        const anchor = desktopLiveAnchor(row)
        if (card) card.anchor = anchor
        else here.unshift(card = { anchor, after: anchor.key })
      }
      if (opensRunTurn(row)) card = null
      resumed = isRecoveryInjection(row) || (resumed && !end)
    }
    if (here.length > 1) placed.set(items[i], here)
  }
  return placed
}

/** What each turn of `items` draws beyond its rows. */
export function placeLiveCards(items: readonly DisplayItem[], running: boolean, runs: readonly DrivingRun[]): Map<DisplayItem, TurnLive> {
  const out = new Map<DisplayItem, TurnLive>()
  const add = (item: DisplayItem | null | undefined, more: Partial<TurnLive>) => {
    if (item) out.set(item, { ...(out.get(item) ?? { desktopHeld: false, runs: NO_RUNS }), ...more })
  }
  if (running) {
    add(heldBy(items, isComputerUseToolMessage), { desktopHeld: true })
  }
  for (const [item, desktopCards] of placeCards(items)) add(item, { desktopCards })
  for (const run of runs) {
    const turn = turnOfRun(items, run)
    add(turn, { runs: [...(turn && out.get(turn)?.runs || NO_RUNS), run] })
  }
  return out
}

const sameCards = (a?: readonly PlacedCard[], b?: readonly PlacedCard[]) =>
  a === b || (!!a && !!b && a.length === b.length && a.every((card, i) => card.anchor.key === b[i].anchor.key && card.after === b[i].after))

const sameLive = (a: TurnLive, b: TurnLive) =>
  sameCards(a.desktopCards, b.desktopCards) && a.desktopHeld === b.desktopHeld && sameRuns(a.runs, b.runs)

/** One render's cards, and the lookup over that render's own rows. */
interface Placed {
  map: ReadonlyMap<DisplayItem, TurnLive>
  lookup: (item: DisplayItem) => TurnLive | undefined
}
const NOTHING_PLACED: Placed = { map: new Map(), lookup: () => undefined }

/**
 * `placeLiveCards` for a list host. The returned lookup and each turn's record keep their
 * identity while what they say holds, so a streaming flush redraws no settled turn.
 *
 * The rows can come from a deferred render, which React may throw away and start again. So
 * a lookup answers for the rows of the render that returned it, and what the next render
 * compares with is written on commit only (as in `useSlotDeferredValue`).
 */
export function useTurnLive(items: readonly DisplayItem[], running: boolean, runs: readonly DrivingRun[]): (item: DisplayItem) => TurnLive | undefined {
  const committed = useRef(NOTHING_PLACED)
  const placed = useMemo((): Placed => {
    const before = committed.current
    const known = Array.from(before.map.values())
    const map = placeLiveCards(items, running, runs)
    for (const [item, live] of map) map.set(item, known.find(r => sameLive(r, live)) ?? live)
    const same = map.size === before.map.size && Array.from(map).every(([item, live]) => before.map.get(item) === live)
    return same ? before : { map, lookup: item => map.get(item) }
  }, [items, running, runs])
  useLayoutEffect(() => { committed.current = placed }, [placed])
  return placed.lookup
}
