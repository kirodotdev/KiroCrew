/**
 * The Stop press for one slot's running turn, shared by every surface that
 * stops a slot it shows: ChatPane (`useChatPaneStop`) and a Bot's home channel
 * (`BotHomeStream`). The press protocol itself is `useStopPress`.
 */
import { useCallback, useMemo } from 'react'
import { registerModuleStateReset } from '../../lib/moduleStateReset'
import type { AppDispatch, RootState } from '../../store'
import { requestStop } from '../../store/chatSlice'
import { useStopPress, type PressMemo, type SettledPress, type StopOutcome } from './useStopPress'

type PaneSlot = RootState['dashboard']['slots'][number] | undefined

// Each slot's soft press on its current turn, shared by every surface that
// stops it: a Bot page swaps its home channel for its transcript (another
// component) over the same turn, and the press must still read as pending
// there. One entry per slot, dropped when nothing is pending.
const softPresses = new Map<string, { turn: string | undefined; at: number }>()
// The surfaces showing each slot's press, told when it is refused or declined;
// each hears only answers for the turn it shows.
type PressListener = { turn: string | undefined; fn: (at: number, settled: SettledPress) => void }
const pressListeners = new Map<string, Set<PressListener>>()

/** Test seam: forget every kept press and listener. */
export function __resetSlotStopPressesForTests() { softPresses.clear(); pressListeners.clear() }
registerModuleStateReset(__resetSlotStopPressesForTests)

export function useSlotStop({ slotKey, busy, paneSlot, dispatch }: {
  slotKey: string
  busy: boolean
  paneSlot: PaneSlot
  dispatch: AppDispatch
}) {
  // The press protocol itself is shared with ChatEmbed
  // (chat-core/stop/useStopPress, #9547 and GPT rounds 8-9): soft first, an
  // optimistic `soft_pending` over the WS lag, a lost press keeps the pending
  // state so the retry is a deliberate force, a reply for a slot the pane no
  // longer shows is dropped. The pane sends through the Redux `requestStop`
  // thunk. Like the embed it scopes the press to the turn, so a slow reply to
  // a press in turn N is dropped once turn N is over (#34416); it does not
  // read the embed's compaction decline.
  const sendStop = useCallback(async (force: boolean): Promise<StopOutcome> => {
    const res = await dispatch(requestStop({ slotId: slotKey, force }))
    const failure = requestStop.fulfilled.match(res) ? res.payload : null
    if (!failure) return { kind: 'ok' }
    // A transport failure carries only the browser's own phrase ("Failed to
    // fetch", "NetworkError…", "Load failed"): it is ambiguous, so it is `lost`.
    return /fetch|network|load failed/i.test(failure.error)
      ? { kind: 'lost' }
      : { kind: 'refused', ...failure }
  }, [dispatch, slotKey])
  const turnKey = typeof paneSlot?.turn === 'number' ? `${paneSlot.turn_gen ?? ''}:${paneSlot.turn}` : undefined
  const pressMemo = useMemo((): PressMemo => ({
    get: () => {
      const p = softPresses.get(slotKey)
      if (!p) return undefined
      if (p.turn === turnKey) return p.at
      // A press made before the running turn was numbered is that turn's: the
      // first numbered read takes it over, so a later turn cannot match it.
      if (p.turn === undefined && turnKey !== undefined) { p.turn = turnKey; return p.at }
      return undefined
    },
    set: (at: number | undefined) => { if (at) softPresses.set(slotKey, { turn: turnKey, at }); else softPresses.delete(slotKey) },
    subscribe: (fn) => {
      const set = pressListeners.get(slotKey) ?? new Set()
      pressListeners.set(slotKey, set)
      const entry = { turn: turnKey, fn }
      set.add(entry)
      return () => { set.delete(entry); if (!set.size && pressListeners.get(slotKey) === set) pressListeners.delete(slotKey) }
    },
    settle: (at, settled) => {
      // A side without a number yet is the same turn as the numbered one (the
      // press itself, `at`, still has to match on the listener's side).
      for (const l of [...(pressListeners.get(slotKey) ?? [])]) if (l.turn === turnKey || l.turn === undefined || turnKey === undefined) l.fn(at, settled)
    },
  }), [slotKey, turnKey])
  const { stopState: paneStopState, onStop, stopError, stopErrorDetail, dismissStopError } =
    useStopPress({ slotKey, busy, serverStopState: paneSlot?.stop_state, sendStop, turnScoped: true, turnKey, pressMemo })
  return { stopError, stopErrorDetail, dismissStopError, paneStopState, onStop }
}
