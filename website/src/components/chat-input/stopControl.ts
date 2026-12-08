import type { ComposerBusyMode } from './props'

/** Which stop control the composer's send slot draws, if any:
 *  - `stop` the armed Stop, `declined-force` the armed Stop after a declined
 *    press (the next press force-stops), `stopping` the spinner while the stop
 *    is queued, `force-stop` the pulsing force stop while a soft cancel hangs,
 *    `killing` the disabled spinner of the force kill, `force-reset` the escape
 *    hatch once that kill stalls (`useStopEscapeHatch`);
 *  - `none` when the slot draws something else (Send, steer/queue, the
 *    compaction indicator). */
export type StopControlKind = 'none' | 'stop' | 'declined-force' | 'stopping' | 'force-stop' | 'killing' | 'force-reset'

/** The send slot's branch in `ChatInput` and the stop control drawn there.
 *  One value for the Stop control and the user's stop key
 *  (`useStopTurnShortcut`), so the key is answered exactly while a stop
 *  control is on screen and presses it exactly where a click would. */
export function composerSendSlot({ busyMode, isRunning, stopState, compacting, composerHasDraft, uploadsRunning, isQueued, stopDeclinedArmed, killingEscaped, hasStop, canSteer, terminalActive }: {
  busyMode: ComposerBusyMode
  isRunning: boolean
  stopState?: 'idle' | 'soft_pending' | 'killing'
  compacting: boolean
  composerHasDraft: boolean
  uploadsRunning: boolean
  isQueued: boolean
  stopDeclinedArmed: boolean
  killingEscaped: boolean
  /** The host passed `onStop`. */
  hasStop: boolean
  /** The host passed `canSteer` and `onSteer`. */
  canSteer: boolean
  terminalActive: boolean
}): { slot: 'compacting' | 'busy' | 'responsive' | 'idle'; stop: StopControlKind } {
  const phase: StopControlKind | null = stopState === 'killing' ? (killingEscaped ? 'force-reset' : 'killing')
    : stopState === 'soft_pending' ? 'force-stop' : null
  const armed: StopControlKind = !hasStop ? 'none' : stopDeclinedArmed ? 'declined-force' : 'stop'
  if (busyMode !== 'responsive') {
    if (compacting && !isRunning && !composerHasDraft && !phase) return { slot: 'compacting', stop: 'none' }
    if (!(isRunning || phase) || !(hasStop || (!terminalActive && canSteer))) return { slot: 'idle', stop: 'none' }
    const stop = phase ?? (isQueued && !terminalActive ? 'stopping' : (composerHasDraft || uploadsRunning) && !terminalActive ? 'none' : armed)
    return { slot: 'busy', stop }
  }
  if (hasStop && ((isRunning && !composerHasDraft && !uploadsRunning) || phase)) return { slot: 'responsive', stop: phase ?? armed }
  return { slot: 'idle', stop: 'none' }
}

/** A click on this control calls the Stop handler: every stop control but the
 *  disabled spinner of a running force kill. */
export const stopControlPresses = (kind: StopControlKind) => kind !== 'none' && kind !== 'killing'
