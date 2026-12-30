/**
 * Which face the desktop agent's panel shows, and how an ended run says it.
 *
 * - `orb`: the round icon. Always, while the person does not attend to the
 *   panel (`useAttention`), whatever runs, waits or went wrong; the icon's
 *   ring, pose and mark say it (`orbRuling.ts`). Attended by a hover alone with
 *   nothing to show, it is the icon with the button that hides the panel.
 * - `pill`: nothing runs. The one-row input (the ghost, the field, the voice
 *   switch) once asked for or while it holds words, the listening faces of a
 *   hands-free session, and any notice.
 * - `mark`: a run's one row, live or ended. Ended, `caption` is the reply, or
 *   else the failed step's words: an error shown at the end is the face's error
 *   line (`Mark`, through `ErrorNotice`), never the caption. A capture's error
 *   shows the same way, and never makes a run not done.
 * - `island`: the opened panel. The steps, Stop and the field. A press on the
 *   run's one row opens it; its orb, Escape or the end of the attention closes
 *   it. A card the chat waits on holds it open until it is answered, and an
 *   error during a run opens it.
 *
 * A done or not done ending is unread (`unread`) until its face or the opened
 * run was on screen (a card's own face shows the card alone), so its mark stays
 * for as long as nobody looks; once read and left, the icon rests. A stop is the
 * person's own doing: the icon says it for `STOPPED_MS`. A new run, a summons or
 * a way out of that run (New, another chat, its rows gone) ends it too. A summons
 * (the shortcut, the tray's Ask) while an ending is unread opens the ended run;
 * any other summons shows the input. A live span ends on a mark only when the
 * feed changed during it: a send that went nowhere leaves an earlier run's steps
 * and reply in the feed, and those are not its ending, so the field its words
 * came back to shows.
 */
import { useCallback, useEffect, useState } from 'react'
import { stripMd } from '../../components/notifications/notifMeta'
import { stepLabel, type DesktopAgentStep } from './desktopAgentSteps'

export type IslandView = 'orb' | 'pill' | 'mark' | 'island'

/** How a run that went out ended: done, stopped by the person, with a step left
 *  to the person as it should be, or not done (a refused or failed last step, a
 *  fast run that says so, the run's own error, Computer Use turned off). */
export type IslandEnding = 'done' | 'stopped' | 'needs-you' | 'not-done'

/** Whether an ending leaves the person something to do, so its face says what. */
export const endingStays = (ending: IslandEnding | null): boolean => ending === 'needs-you' || ending === 'not-done'

/** How long the icon says that the person's own Stop landed. */
export const STOPPED_MS = 4_000

/** How a run ended, from the State's reason, its steps and the run's own
 *  failure shown (`IslandViewInputs.failure`). The person's Stop reads as
 *  stopped even when it failed the last step: it refuses the card that step
 *  waited on. */
export function islandEnding(reason: string, steps: readonly DesktopAgentStep[], failure: string): IslandEnding {
  if (failure) return 'not-done'
  if (reason === 'person') return 'stopped'
  if (reason === 'needs-you') return 'needs-you'
  if (steps.at(-1)?.failed || reason === 'computer_use_off' || reason === 'not-done') return 'not-done'
  return 'done'
}

/** The feed as one comparable value: the request it follows, its step count,
 *  its newest step and whether that step failed, and the reply. */
function feedMark(request: string, steps: readonly DesktopAgentStep[], reply: string): string {
  const last = steps.at(-1)
  return [request, String(steps.length), last?.id ?? '', last?.failed ? '1' : '0', reply].join('\u0000')
}

/** The run an ending is of: its chat, its request, and what the feed held of
 *  it as it ended. */
interface EndedRun { chat: string; request: string; first: string; reply: string }

/** Whether the feed on screen is still *run*'s. A read of the chat's history
 *  can give the same request another time stamp, so a run is also known by its
 *  first step, or with no step by its reply. */
function stillShows(run: EndedRun, chat: string, request: string, steps: readonly DesktopAgentStep[], reply: string): boolean {
  if (chat !== run.chat) return false
  // One the person stopped before its first step has its request alone.
  if (!run.first && !run.reply) return request === run.request
  if (steps.length === 0 && !reply) return false
  return request === run.request || (steps[0]?.id ?? '') === run.first && (run.first !== '' || reply === run.reply)
}

export interface IslandViewInputs {
  live: boolean
  /** The live run is one whose own turn is over: only its sub-agents work. */
  goesOn: boolean
  /** The chat the feed is of, or '' before there is one. */
  chat: string
  steps: readonly DesktopAgentStep[]
  reply: string
  /** `DesktopAgentFeed.replyLast`. */
  replyLast: boolean
  /** `DesktopAgentFeed.request`: the request the steps and reply follow. */
  request: string
  /** The end line's own word (`DesktopAgentFeed.ending`), else the State's run reason. */
  reason: string
  /** The run's own failure shown now, or '': it alone ends a run not done. */
  failure: string
  /** The error shown now, or '': the run's failure, else a capture's. */
  alert: string
  /** The panel is on a screen the person can see: not hidden, not locked. */
  inView: boolean
  /** An approval or question card the run waits on is showing. */
  cardUp: boolean
  /** That card is the island's own face (`DesktopAgentPage` `cardFace`): the
   *  card alone, not the run's steps and reply. A question's notice alone
   *  shows on the opened run. */
  cardFace: boolean
  /** `useDesktopAgentPanel().summons`. */
  summons: number
  /** The person attends to the panel, and holds it (`useAttention`). */
  attended: boolean
  held: boolean
  /** With no run there is nothing to show but an empty field. */
  empty: boolean
}

export function useIslandView({ live, goesOn, chat, steps, reply, replyLast, request, reason, failure, alert, inView, cardUp, cardFace, summons, attended, held, empty }: IslandViewInputs) {
  const [expanded, setExpanded] = useState(false)
  const [ending, setEnding] = useState<IslandEnding | null>(null)
  /** The ending the person has not seen yet: any but their own stop. */
  const [unread, setUnread] = useState<IslandEnding | null>(null)
  const [endedRun, setEndedRun] = useState<EndedRun | null>(null)

  // A run starting shows the mark; one ending leaves the mark with how it
  // ended. Taken in the render the change arrives in, so no render between
  // the run and its ending shows the pill. The ending is this span's only when
  // the feed it ends with is not the one it started on (`spanStart`): a send
  // that went nowhere ends with an earlier run's request, steps and reply
  // still in the feed, and those are not its ending. A panel that opens on a
  // live run counts its feed as that run's, and so does one whose run read as
  // done until the State said that its sub-agents work on (`goesOn`).
  const mark = feedMark(request, steps, reply)
  const [wasLive, setWasLive] = useState(live)
  const [spanStart, setSpanStart] = useState(live ? '' : mark)
  if (wasLive !== live) {
    setWasLive(live)
    if (live) {
      setExpanded(false)
      setEnding(null)
      setUnread(null)
      setEndedRun(null)
      if (goesOn) setSpanStart('')
    } else {
      const ours = mark !== spanStart && (steps.length > 0 || reply || (reason === 'person' && request))
      const ended = ours ? islandEnding(reason, steps, failure) : null
      setEnding(ended)
      setUnread(ended === 'stopped' ? null : ended)
      setEndedRun(ended ? { chat, request, first: steps[0]?.id ?? '', reply } : null)
    }
  } else if (!live && spanStart !== mark) {
    setSpanStart(mark)
  }
  // An ending is of the run on screen only: New, another chat, another request
  // or a chat whose rows went leaves that run, and its ending with it, so the
  // menu bar keeps no mark for a run nothing opens any more. A run that starts
  // takes the one before with it (above), so the next is judged by itself.
  if (!live && endedRun && !stillShows(endedRun, chat, request, steps, reply)) {
    setEndedRun(null)
    setEnding(null)
    setUnread(null)
  }

  // A summons is for input: the pill, whatever the mark was showing, or, while
  // a run is live or an ending unread, that run opened with its field. It is taken in
  // the render it arrives in, so the face and its field are what that render
  // commits and a focus asked for with the summons lands on that field. The
  // ending is read once that run shows (above), which a card can hold off.
  const [summonsSeen, setSummonsSeen] = useState(summons)
  if (summonsSeen !== summons) {
    setSummonsSeen(summons)
    setExpanded(live || unread !== null)
    if (unread === null) setEnding(null)
  }

  // Attention that ends closes what the person opened, and an ending they saw is over.
  const [wasAttended, setWasAttended] = useState(attended)
  if (wasAttended !== attended) {
    setWasAttended(attended)
    if (!attended) {
      setExpanded(false)
      if (unread === null) setEnding(null)
    }
  }

  const face: IslandView = expanded || cardUp ? 'island' : live || ending ? 'mark' : held || !empty ? 'pill' : 'orb'
  const view: IslandView = attended ? face : 'orb'

  // What the person can see, the one rule for all that reads an ending: the
  // panel is in view, and its surface shows this very face (`show`), not a face
  // that waits for the window's room under a copy of the last one. An ending
  // makes its face another, since its words can need more room.
  const on = `${cardFace ? 'card' : view}${endedRun ? ' ended' : ''}`
  const [surface, setSurface] = useState({ on: '', shown: false })
  const shown = surface.on === on && surface.shown
  const seen = inView && shown
  const show = useCallback((yes: boolean) => setSurface(now => (now.on === on && now.shown === yes ? now : { on, shown: yes })), [on])
  // The opened run shows its steps and reply: an ending there is read, as it
  // comes or once a card's own face gives way to it. A card's own face shows
  // the card alone, so an ending under it stays unread.
  if (unread !== null && seen && (view === 'island' || view === 'mark') && !cardFace) {
    setUnread(null)
    if (view === 'island') setEnding(null)
  }

  // An error during a run opens the island once; the person may close it.
  useEffect(() => { if (attended && live && alert) setExpanded(true) }, [attended, live, alert])

  // A stop is the person's own doing: the icon says so for a moment and rests.
  const rests = ending === 'stopped' && !attended
  useEffect(() => {
    if (!rests) return
    const timer = setTimeout(() => setEnding(null), STOPPED_MS)
    return () => clearTimeout(timer)
  }, [rests])

  // A send's own request is not in the feed until `ask` readied the chat, so
  // until then the feed is still the last run's: none of its steps is this
  // run's, to show or to announce.
  const stale = live && spanStart === mark
  // An unread ending is read, and goes, once the opened run is seen (above).
  const expand = useCallback(() => {
    setExpanded(true)
    if (unread === null) setEnding(null)
  }, [unread])
  const collapse = useCallback(() => setExpanded(false), [])
  // Words from before a step that failed say nothing of it: its own do.
  const failedStep = steps.at(-1)?.failed ? steps.at(-1) : undefined
  /** How the run that ended says it: its reply, or the step that failed. A reply from before
   *  its helpers were lost sight of says no longer how it is. */
  const caption = live || !ending ? '' : failedStep && !(reply && replyLast) ? stepLabel(failedStep) : reason === 'activity_unreadable' ? '' : stripMd(reply)

  return { view, expanded: view === 'island', ending: live ? null : ending, unread, caption, stale, inView, shown, show, expand, collapse }
}

export type IslandViewState = ReturnType<typeof useIslandView>
