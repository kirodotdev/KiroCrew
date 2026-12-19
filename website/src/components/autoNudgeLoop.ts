/**
 * The auto-nudge (goal loop / monitor) record as `GET /api/autonudge` and the
 * `autonudge_state` websocket frame deliver it, plus the readouts built on it:
 * the compact cycle counter the composer's goal chip wears, the interval, and
 * the deadline-preserving next-fire reading that both the chip and the Crew
 * Members drawer word from one rule. Kept together so the record's shape and
 * the meaning of its timestamps live beside each other.
 */
import { i18nT } from '../i18n/t'
import { fmtDuration, fmtTimeNumeric } from '../i18n/format'
import { activeMonitorKinds } from '../monitoring/automation'

export interface AutoNudgeLoop {
  id: string
  slot_key: string
  message: string
  idle_secs: number
  max_cycles: number
  cycle_count: number
  active: boolean
  last_fire_ts: number
  /** Absolute wall-clock deadline for the next fire; 0 = not yet scheduled.
   *  Already serialized by the backend's `asdict(loop)` — the field simply
   *  was not surfaced here before (#6482). */
  next_due_ts: number
  /** The loop's runtime budget in whole seconds (0 = none), and `created_ts`, the
   *  persisted epoch-second anchor the budget counts from after restart. Carried
   *  by the REST list and `autonudge_state` frame. Current backends also carry
   *  `person_wait_ends_on_budget`; their sum remains a compatibility fallback
   *  for older backends. `undefined` means the source did not carry it. */
  max_runtime_secs?: number
  created_ts?: number
  /** Why the loop last went inactive: '' while active or never stopped,
   *  otherwise one of the service's terminal codes (`cycle_cap`,
   *  `runtime_budget`, `approval_stalled`, `autonudge_stop`, `agent_stop`,
   *  `manual`, and the two FINISHED codes in `FINISHED_STOP_REASONS`). Carried
   *  by the REST list and by the `autonudge_state` frame alike. `undefined`
   *  means the source did not carry it -- "not known here". */
  stopped_reason?: string
  /** The agent's own words for an `agent_stop`, redacted and clipped by the
   *  server; '' on every other stop. Carried by the REST reads and the
   *  `autonudge_state` frame; `undefined` means the source did not carry it. */
  stopped_detail?: string
  /** The settled outcome of the loop's own watch: `success` when the watched
   *  pull request merged, `blocked` when it was closed without merging, '' while
   *  none has settled. Carried by the `autonudge_state` frame for every loop; it
   *  is the one scalar the Done wording needs, and the frame withholds the
   *  monitor record that holds it. `undefined` means the source did not carry it. */
  monitor_outcome?: string
  /** The kind of subject the loop's own watch observed: `gh-pr` for a pull
   *  request, `work-ledger` for a conductor's work ledger, '' with no watch.
   *  Carried by the frame beside `monitor_outcome`; the Done wording is chosen
   *  by the pair. `undefined` means the source did not carry it. */
  monitor_kind?: string
  /** True while an ACTIVE loop holds because a cycle's approval went unanswered:
   *  it fires nothing until a person answers an approval, sends a message or
   *  fires it, then resumes by itself. Carried by the REST list (`asdict(loop)`)
   *  and the `autonudge_state` frame; `undefined` reads as not held. */
  approval_stalled?: boolean
  /** True while an ACTIVE work-ledger watch holds because every open item waits
   *  on a person and nothing moved since its last turn. It fires nothing until
   *  the ledger changes. Carried by the REST list and the `autonudge_state`
   *  frame; `undefined` reads as not held. */
  waiting_on_person?: boolean
  /** True with `waiting_on_person` when the loop's own agent DECLARED the wait
   *  (`monitor_update`'s `waiting_on_person`): it fires nothing until a person
   *  replies in this chat, answers an approval or fires it. Carried by the REST
   *  list and the `autonudge_state` frame; `undefined` reads as not declared. */
  person_wait_declared?: boolean
  /** How a declared person-wait ended: `expired` when the hold lifted on the
   *  clock with no reply and no press, `person` or `agent` when one of them
   *  acted; absent or '' when none has. Carried by the REST list and the
   *  `autonudge_state` frame. The popover shows a muted "expired with no answer"
   *  line on `expired`, and nothing for the other two -- those WERE the person
   *  acting. `undefined`/'' reads as "no release to report". */
  person_wait_release?: string
  /** While a declared hold is ON, the wall-clock instant it expires (epoch
   *  seconds): the hold lifts after the earlier of 24h and the loop's remaining
   *  runtime budget, then the loop resumes or stops on its budget. Carried by
   *  the REST list and the `autonudge_state` frame; absent or 0 when no declared
   *  hold is on. The declared-hold status line names it so the wait does not
   *  read as open-ended. */
  person_wait_expires_at?: number
  /** True when `person_wait_expires_at` is the runtime-budget bound rather than
   *  the 24h cap. The backend derives it from the same live monotonic reading as
   *  the expiry; absent means an older backend did not carry the distinction. */
  person_wait_ends_on_budget?: boolean
  /** Short stand-in for `message` in the visible transcript row; '' = none. */
  banner?: string
  /** The kill-switch file the server substitutes for `{{STOP_FILE}}` at fire
   *  time; '' when the loop was armed with none. Carried by the REST list and
   *  the arm/update responses (`asdict(loop)`), NOT by the websocket frame,
   *  which is broadcast without an owner gate and withholds filesystem paths.
   *  So `undefined` means "not known here", while '' is a real "no sentinel". */
  stop_sentinel_path?: string
  /** The wake judge's brief, as the owner armed it; absent or `{}` = no judge.
   *  The two sentences are the owner's own words about their own loop, so the
   *  popover shows them back rather than making the owner reopen the tool call to
   *  remember what a loop is screening on. */
  judge?: { wake_when?: string; quiet_when?: string; targets?: string[] }
  /** The last verdict, deliberately text-free: an outcome, how many evidence
   *  items it was based on, and when. It carries NO transcript text and no
   *  per-answer probability; those live in the decisions log, which is where the
   *  thresholds are meant to be tuned from. */
  judge_last_verdict?: { outcome?: string; evidence_items?: number; at?: number }
  /** The opaque identity of the stored goal text, re-minted on every goal write
   *  and on every gateway load. Carried by the REST reads and the arm/update
   *  responses, NOT by the websocket frame, so a record that came through a frame
   *  has none. The goal popover sends the value it read back as
   *  `expect_fingerprint`, which makes a save over a goal saved elsewhere a 409. */
  goal_token?: string
}

/** `GET /api/autonudge`: every loop record the service holds, active or stopped.
 *  A STRUCTURED MONITOR is included as a REDUCED row -- that route has no owner
 *  gate, so it publishes only presence, cadence and state, and withholds
 *  `message`, `banner`, the sentinel path and the cycle accounting, which its
 *  tick path never maintains. The fields below are therefore absent on such a
 *  row even though they are typed as required; marking them optional belongs
 *  with the popover rendering that reads them. Such a row also carries no
 *  positive marker: it is told apart by that absence. The full monitor record
 *  lives on the owner-gated `/api/monitors`. (The module spec reserves an optional `denied` array beside
 *  `loops` for refused arms; no backend emits it yet, so it is deliberately
 *  not typed here — a consumer must not render a verdict nothing produces.) */
export interface AutoNudgeListResponse {
  enabled: boolean
  loops: AutoNudgeLoop[]
}

/** React Query key for the whole loop registry (`GET /api/autonudge`). The
 *  websocket hook invalidates it on every (re)connect and on every
 *  `autonudge_state` frame except one carrying a running loop, which already
 *  put that slot's record into the live store; that frame re-reads only when
 *  the last registry read failed. A reader of this key must therefore prefer
 *  the live store for a slot, as the Bots roster does. */
export const AUTONUDGE_LOOPS_QUERY_KEY = ['autonudge-loops'] as const

/** The service's two FINISHED stop codes (`FINISHED_LOOP_REASONS` on the
 *  backend): the agent created the loop's stop file, or the watched pull
 *  request merged or closed. A finished loop is Done, not paused: the service
 *  refuses to revive it, so no surface may offer to. */
export const FINISHED_STOP_REASONS = new Set(['stop_sentinel', 'monitor_terminal'])

/** Whether this inactive loop is finished (Done) rather than paused. An active
 *  loop is never finished, whatever its reason field still says. */
export function loopFinished(loop: Pick<AutoNudgeLoop, 'active' | 'stopped_reason'> | null | undefined): boolean {
  return !!loop && !loop.active && FINISHED_STOP_REASONS.has(loop.stopped_reason ?? '')
}

/** Whether a watch's kind is a pull or merge request: the gated prompt loop's
 *  own `gh-pr`, plus the structured provider kinds. A finished watch of any
 *  other kind (a conductor's work ledger) is worded as a subject, not a pull
 *  request, because its finish is neither a merge nor a close.
 *
 *  Consults the runtime
 *  monitor contract (`activeMonitorKinds`), so a kind an edition contributed at
 *  boot is recognized once the gateway's runtime list is installed,
 *  and falls back to the bundled vocabulary otherwise. */
export function isPullRequestWatchKind(kind: string | null | undefined): boolean {
  if (!kind) return false
  return kind === 'gh-pr' || activeMonitorKinds().has(kind)
}

/** Cycle readout: "3/24" when a finite cap is armed, and a bare "3" when
 *  max_cycles is 0, which means infinite -- a loop with no backstop has no
 *  denominator to count toward. Safe in aria-label: it changes once per
 *  cycle, not once per second. */
export function cycleText(loop: Pick<AutoNudgeLoop, 'cycle_count' | 'max_cycles'> | null | undefined): string {
  if (loop?.max_cycles && loop.max_cycles > 0) return `${loop.cycle_count}/${loop.max_cycles}`
  return String(loop?.cycle_count ?? 0)
}

/** Split whole seconds into the coarse parts a duration readout wants: hours +
 *  minutes above an hour, minutes + seconds below it. Above an hour the seconds
 *  digit is noise; below it, keeping the tick visible reads as live. */
function durationParts(totalSecs: number): Array<[number, 'hour' | 'minute' | 'second']> {
  const secs = Math.max(0, Math.round(totalSecs))
  const h = Math.floor(secs / 3600)
  const m = Math.floor((secs % 3600) / 60)
  const s = secs % 60
  return h > 0 ? [[h, 'hour'], [m, 'minute']] : [[m, 'minute'], [s, 'second']]
}

/** Human-readable interval between nudges, e.g. "20 min" or "1 hr 30 min".
 *  `short`, not fmtUnit's narrow default: it sits inside a sentence, where ja
 *  reads `15 分ごと`, not `15mごと`. */
export function intervalText(idleSecs: number): string {
  return fmtDuration(durationParts(idleSecs), { dropZero: true, unitDisplay: 'short' })
}

/** The next-fire reading as data, so each surface can word it for its own
 *  layout: the popover says "Next cycle in 13m 57s" on one line, the members
 *  drawer already has a "Next wake" label and wants only "in 13m 57s". */
export type NextCycle =
  | { kind: 'none' }
  | { kind: 'unscheduled' }
  | { kind: 'due' }
  | { kind: 'in'; time: string }

/**
 * Semantics: the loop is deadline-preserving -- a user turn defers a due fire
 * until the turn ends but never pushes the deadline back -- so an elapsed
 * deadline reads "due, fires after the current turn" rather than a negative
 * countdown. next_due_ts of 0 means the next arm has not scheduled yet.
 * next_due_ts is a SERVER wall-clock deadline rendered against the CLIENT
 * clock; skew shifts the countdown by that skew, and the due-fallback bounds
 * the visible damage.
 */
export function nextCycle(loop: AutoNudgeLoop | null | undefined, nowTs: number): NextCycle {
  if (!loop?.active) return { kind: 'none' }
  if (!(loop.next_due_ts > 0)) return { kind: 'unscheduled' }
  const remaining = Math.round(loop.next_due_ts - nowTs)
  if (remaining <= 0) return { kind: 'due' }
  return { kind: 'in', time: fmtDuration(durationParts(remaining), { dropZero: true }) }
}

/** Line for the next trigger, or '' when no active loop. */
export function nextCycleText(loop: AutoNudgeLoop | null | undefined, nowTs: number): string {
  const next = nextCycle(loop, nowTs)
  switch (next.kind) {
    case 'none':
      return ''
    case 'unscheduled':
      return i18nT('components.autoNudgePopover.next_cycle_unscheduled')
    case 'due':
      return i18nT('components.autoNudgePopover.next_cycle_due')
    case 'in':
      return i18nT('components.autoNudgePopover.next_cycle_in', { time: next.time })
  }
}

/** The judge line as DATA, so each surface words it for its own layout -- the
 *  same split `nextCycle` uses, and for the same reason: the popover has room for
 *  the brief, a compact row may want only the last reading.
 *
 *  `kind: 'none'` is a loop with no judge, which is every loop by default. A
 *  `verdict` of undefined is a judge that has not answered yet, which is not the
 *  same thing and must not read as one: the first is "this loop fires on a timer",
 *  the second is "it will be screened, starting next cycle". */
export type JudgeReading =
  | { kind: 'none' }
  | { kind: 'armed'; sense: 'wake' | 'quiet'; criterion: string; verdict?: JudgeVerdict }

export interface JudgeVerdict {
  /** The outcome word as the point spells it, e.g. 'quiet', 'progress_only'. */
  outcome: string
  /** How many evidence items the answer was based on. */
  items: number
  /** When it was answered, epoch seconds; 0 when the record carried no time. */
  at: number
}

/**
 * Read one loop's judge state.
 *
 * A brief with neither sentence reads as `none`, and that is what a loop stores when
 * its owner named no criteria of their own. Such a loop may still be SCREENED, under
 * the default brief the gateway supplies per tick, which is never written back to the
 * record — so this reading is "does the owner have a criterion here", not "is a judge
 * running". The row is the owner's own sentence or nothing; the per-tick transcript
 * notice is where a verdict reached under the default is reported, and it names which
 * brief it used.
 */
export function judgeReading(loop: AutoNudgeLoop | null | undefined): JudgeReading {
  const wakeWhen = (loop?.judge?.wake_when ?? '').trim()
  const quietWhen = (loop?.judge?.quiet_when ?? '').trim()
  if (!wakeWhen && !quietWhen) return { kind: 'none' }
  const raw = loop?.judge_last_verdict
  const outcome = (raw?.outcome ?? '').trim()
  // No outcome means no answer yet. The item count alone is not enough to call it
  // one: a verdict is identified by what it decided, and a 0-item tick is a real
  // answer the judge gave on nothing.
  const verdict: JudgeVerdict | undefined = outcome
    ? { outcome, items: Math.max(0, Math.trunc(raw?.evidence_items ?? 0)), at: raw?.at ?? 0 }
    : undefined
  // Which SENTENCE the criterion is, not just its text. A brief may carry either one,
  // and they say opposite things: printing a `quiet_when` under a "wake when" label
  // tells the owner the inverse of what they armed, on every visit. `wake_when` wins
  // when both are present, because a wake condition is the one that costs a turn.
  return {
    kind: 'armed',
    sense: wakeWhen ? 'wake' : 'quiet',
    criterion: wakeWhen || quietWhen,
    verdict,
  }
}

/** The verdict's clock reading, e.g. "12:30", in the reader's own zone. */
export function judgeVerdictTime(at: number): string {
  // The SAME formatter the last-fire line one row above uses. A hand-rolled UTC
  // clock here put two times in one block that disagree by the reader's offset,
  // every visit, and spelled the zone as a bare `Z` that only names itself to
  // someone who already knows it.
  if (!at || at <= 0) return ''
  return fmtTimeNumeric(at)
}
