/**
 * useHeldActivity — calms the crewmate's one-line status (builds on #18256).
 *
 * The live reading (`useSlotActivity`) flips to "Thinking" the moment a tool
 * call returns, and a fast call returns in tens of milliseconds, so a burst of
 * tool steps read as titles flashing past a line that mostly said Thinking.
 * This hook only delays what the line SHOWS, never what the slot is doing:
 *
 *   - a tool step (its agent-written purpose, the preamble of the call) stays
 *     on screen for at least `HOLD_PREAMBLE_MS` from when it appeared, running
 *     or done, before another step replaces it, so no preamble is gone before
 *     it can be read;
 *   - the thinking after a tool step replaces nothing (the caption keeps the
 *     step above the thinking line, marked done), so it shows at once and the
 *     reasoning it names is never held back;
 *   - every other step stays for at least `HOLD_STEP_MS`;
 *   - the latest reading wins when a hold ends, except that a tool which
 *     started and finished inside a hold still gets its turn, as the step the
 *     thinking line sits under (the line names the newest step, not an older
 *     one);
 *   - `stopping` / `compacting` (the user's own actions) swap at once;
 *   - a pending swap is dropped when a newer reading arrives or the line
 *     unmounts (the effect's cleanup), so a stale step never lands later.
 *
 * It also keeps what the thinking line needs: the tool step it sits under
 * (`preamble`) and when the slot started the thinking the line shows
 * (`thinkingSince`).
 *
 * shortcut: while a newer call waits out the older step's hold, the thinking
 * line under the older step can already show reasoning about the newer call's
 * result, for under `HOLD_PREAMBLE_MS`; pair a reasoning burst with its call
 * if that is ever reported as confusing.
 *
 * shortcut: a reading carries no call id, so a call with the same label as
 * the step on screen counts as that step, and its thinking counts from the
 * earlier call's return; compare by `toolCallId` if that is reported.
 *
 * shortcut: a call that starts and returns inside one render never reaches
 * this hook (a background slot's frames notify once per animation frame,
 * `lib/streamBatch.ts`), so its preamble is not shown at all; read the
 * newest call from the slot's tool log when that is reported.
 *
 * The held step belongs to ONE slot: the state lives in the mount, so the host
 * keys the line by slot (`ChatPane`) and a rebind to another crewmate starts
 * from that crewmate's own reading, never from the previous one's held step.
 * The header pill reads `useSlotActivity` directly and is unchanged.
 */
import { useEffect, useRef, useState } from 'react'
import type { PillActivity } from '../../pages/members/pillActivity'

export const HOLD_STEP_MS = 600
/** A preamble is a 5-10 word line; read at about 4 words a second, plus the
 *  moment it takes to notice the line changed, that is about two seconds. A
 *  longer hold makes a burst of calls lag further behind the slot. */
export const HOLD_PREAMBLE_MS = 2000

export interface HeldActivity {
  /** The step the line shows. */
  shown: PillActivity
  /** The tool step the thinking line sits under while the line shows
   *  Thinking: the call the crewmate is thinking about. Otherwise null. */
  preamble: PillActivity | null
  /** When the slot entered the thinking phase the line shows (epoch ms), or
   *  null while the line shows another step. Kept until the line swaps away,
   *  so the step about to replace it does not blank the count first. Counted
   *  from this tab's view of the phase: a pane opened mid-thought counts from
   *  its mount. */
  thinkingSince: number | null
}

/** What the line shows: the step, and the tool step on screen (the running
 *  call, or the returned one above the thinking line). */
interface View {
  shown: PillActivity
  step: PillActivity | null
  thinkingSince: number | null
}

const sameActivity = (a: PillActivity | null, b: PillActivity | null) =>
  a === b || (!!a && !!b && a.kind === b.kind && a.text === b.text && a.fullText === b.fullText)

export function useHeldActivity(activity: PillActivity): HeldActivity {
  const [view, setView] = useState<View>(() => ({
    shown: activity,
    step: activity.kind === 'tool' ? activity : null,
    thinkingSince: activity.kind === 'thinking' ? Date.now() : null,
  }))
  const shownAt = useRef(Date.now())
  // When the tool step on screen appeared.
  const stepAt = useRef(Date.now())
  // The newest tool reading the line has not shown yet, until a step that is
  // neither a tool nor Thinking reaches the screen and makes it an older one.
  const unshownTool = useRef<PillActivity | null>(null)
  // When the live reading entered its current thinking phase.
  const liveSince = useRef<number | null>(null)
  useEffect(() => {
    if (activity.kind === 'thinking') liveSince.current ??= Date.now()
    else liveSince.current = null
    if (activity.kind === 'tool') unshownTool.current = activity
    else if (activity.kind !== 'thinking' && sameActivity(activity, view.shown)) unshownTool.current = null
    if (sameActivity(unshownTool.current, view.step)) unshownTool.current = null
    // The tool step to show: the running call; while the crewmate thinks, a
    // call that has not had its turn yet, else the step already on screen.
    const nextStep = activity.kind === 'tool' ? activity
      : activity.kind === 'thinking' ? unshownTool.current ?? view.step
        : null
    const stepChanges = !sameActivity(nextStep, view.step)
    if (sameActivity(activity, view.shown) && !stepChanges) return
    const urgent = activity.kind === 'stopping' || activity.kind === 'compacting'
    const until = view.step !== null && stepChanges
      // Something replaces the step: it has had its full hold first.
      ? Math.max(shownAt.current + HOLD_STEP_MS, stepAt.current + HOLD_PREAMBLE_MS)
      // The thinking line joins the step on screen: nothing is replaced.
      : activity.kind === 'thinking' && view.step !== null ? 0
        : shownAt.current + HOLD_STEP_MS
    const wait = urgent ? 0 : Math.max(0, until - Date.now())
    const id = setTimeout(() => {
      const now = Date.now()
      shownAt.current = now
      if (stepChanges && nextStep) stepAt.current = now
      setView(v => ({
        shown: activity,
        step: nextStep,
        // Kept through a thinking-to-thinking swap under the same step,
        // otherwise the live phase's own start.
        thinkingSince: activity.kind !== 'thinking' ? null
          : v.shown.kind === 'thinking' && !stepChanges ? v.thinkingSince ?? liveSince.current ?? now
            : liveSince.current ?? now,
      }))
    }, wait)
    return () => clearTimeout(id)
  }, [activity, view])
  return {
    shown: view.shown,
    preamble: view.shown.kind === 'thinking' ? view.step : null,
    thinkingSince: view.thinkingSince,
  }
}
