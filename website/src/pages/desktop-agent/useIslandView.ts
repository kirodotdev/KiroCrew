/**
 * Which face the desktop agent's panel shows, and the caption on its run's
 * one row.
 *
 * - `orb`: the face the panel rests as, the ghost alone in a 36 pt circle.
 *   The typing face folds to it when its field loses the keys while it holds
 *   nothing but an empty field (`fold`, `IslandViewInputs.foldable`), with no
 *   timer; it stays until the person hides it (Escape, its close button, the
 *   menu bar item) or a summons, and a press on it opens typing
 *   again (`unfold`). A listening face never folds.
 * - `pill`: nothing runs. The one-row input (the ghost, the field, the voice
 *   switch), the listening faces of a hands-free session, and any notice.
 * - `mark`: a run is live. The orb with its ring, Stop beside it, and a
 *   caption with the newest step's words for STEP_CAPTION_MS, never a step of
 *   the run before (`stale`). Also the face a
 *   run ends with: the reply's plain words as its caption for
 *   REPLY_CAPTION_MS, held while the pointer is over it (`hold`, which takes
 *   back a fade that began), after which the face fades and the panel hides.
 *   An ending that is not done (a refused or failed step, the run's own
 *   error), or that left a step to the person, keeps its face until the person opens it or hides the panel. The caption is the
 *   reply, or else the failed step's words: an error shown at the end is the
 *   face's error line (`Mark`, through `ErrorNotice`), never the caption. A
 *   capture's error shows the same way, and never makes a run not done.
 * - `island`: the opened panel. The steps, Stop and the field. A press on the
 *   run's one row opens it; its orb or Escape closes it. A card the chat waits
 *   on holds it open until it is answered, and an error during a run opens it.
 *
 * An ending is unread (`unread`) from when it shows until the person hovers,
 * presses or focuses its face (`see`) or opens the run; a done or not done
 * one stays unread after its face is gone, until a summons, a new run or a
 * way out of that run (New, another chat, its rows gone). One
 * the opened run shows (its steps and reply, not a card's own face) is read:
 * as it comes, or once the card's face gives way to the run. A
 * summons (the shortcut, the tray's Ask) while an ending is unread opens the
 * ended run; any other summons shows the input. A live span ends on a mark
 * only when the feed changed during it: a send that went nowhere leaves an
 * earlier run's steps and reply in the feed, and those are not its ending, so
 * the pill and the field its words came back to show.
 */
import { useCallback, useEffect, useState } from 'react'
import { stripMd } from '../../components/notifications/notifMeta'
import { stepLabel, type DesktopAgentStep } from './desktopAgentSteps'

export type IslandView = 'orb' | 'pill' | 'mark' | 'island'

/** How a run that went out ended: done, stopped by the person, with a step left
 *  to the person as it should be, or not done (a refused or failed last step, a
 *  fast run that says so, the run's own error, Computer Use turned off). */
export type IslandEnding = 'done' | 'stopped' | 'needs-you' | 'not-done'

/** Whether an ending keeps its face until the person acts on it. */
export const endingStays = (ending: IslandEnding | null): boolean => ending === 'needs-you' || ending === 'not-done'

/** How long a step's words stay on the run's one row. */
export const STEP_CAPTION_MS = 4_000
/** How long the reply stays on the run's one row once the run is done. */
export const REPLY_CAPTION_MS = 8_000
/** How long the ending's face takes to fade before the panel hides. */
export const MARK_FADE_MS = 300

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
  if (chat !== run.chat || (steps.length === 0 && !reply)) return false
  return request === run.request || (steps[0]?.id ?? '') === run.first && (run.first !== '' || reply === run.reply)
}

export interface IslandViewInputs {
  live: boolean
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
  /** The typing face holds nothing but an empty field: no words, no
   *  listening, no notice. Only then does a fold show the orb. */
  foldable: boolean
  /** No fade: the system asks for reduced motion. */
  still: boolean
  /** Hides the panel (`desktopAgentAPI.hidePanel`). */
  hide: () => void
}

export function useIslandView({ live, chat, steps, reply, replyLast, request, reason, failure, alert, inView, cardUp, cardFace, summons, foldable, still, hide }: IslandViewInputs) {
  const [expanded, setExpanded] = useState(false)
  const [ending, setEnding] = useState<IslandEnding | null>(null)
  const [fading, setFading] = useState(false)
  /** The typing face lost the keys: the panel rests as the orb while it is
   *  `foldable`. */
  const [folded, setFolded] = useState(false)
  /** The ending the person has not seen yet: any but their own stop. */
  const [unread, setUnread] = useState<IslandEnding | null>(null)
  const [endedRun, setEndedRun] = useState<EndedRun | null>(null)
  /** The pointer is over the ending's face: its time to hide waits. */
  const [held, setHeld] = useState(false)

  // A run starting shows the mark; one ending leaves the mark with how it
  // ended. Taken in the render the change arrives in, so no render between
  // the run and its ending shows the pill. The ending is this span's only when
  // the feed it ends with is not the one it started on (`spanStart`): a send
  // that went nowhere ends with an earlier run's request, steps and reply
  // still in the feed, and those are not its ending. A panel that opens on a
  // live run counts its feed as that run's.
  const mark = feedMark(request, steps, reply)
  const [wasLive, setWasLive] = useState(live)
  const [spanStart, setSpanStart] = useState(live ? '' : mark)
  if (wasLive !== live) {
    setWasLive(live)
    setFading(false)
    setHeld(false)
    if (live) {
      setExpanded(false)
      setEnding(null)
      setFolded(false)
      setUnread(null)
      setEndedRun(null)
    } else {
      const ours = mark !== spanStart && (steps.length > 0 || reply)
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
    setFading(false)
    setHeld(false)
  }

  // A summons is for input: the pill, whatever the mark was showing, or, while
  // an ending is unread, the ended run opened with its field. It is taken in
  // the render it arrives in, so the face and its field are what that render
  // commits and a focus asked for with the summons lands on that field. The
  // ending is read once that run shows (above), which a card can hold off.
  const [summonsSeen, setSummonsSeen] = useState(summons)
  if (summonsSeen !== summons) {
    setSummonsSeen(summons)
    setExpanded(!live && unread !== null)
    setEnding(null)
    setFading(false)
    setFolded(false)
    setHeld(false)
  }

  const view: IslandView = expanded || cardUp ? 'island' : live || ending ? 'mark' : folded && foldable ? 'orb' : 'pill'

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
  if (unread !== null && seen && view === 'island' && !cardFace) setUnread(null)

  // An error during a run opens the island once; the person may close it.
  useEffect(() => { if (live && alert) setExpanded(true) }, [live, alert])

  // A card that comes while the ending fades takes the fade back: it waits on
  // the person, and the ending has its time again once it is answered.
  if (fading && cardUp) setFading(false)

  // A finished run's mark stays REPLY_CAPTION_MS, fades, and the panel hides;
  // not while a card holds the island open or the pointer is over it. A run that
  // ends opened stays open, with its field in use; its time starts as it closes.
  const fades = !live && !cardUp && !expanded && !held && (ending === 'done' || ending === 'stopped')
  useEffect(() => {
    if (!fades) return
    const timer = setTimeout(() => setFading(true), REPLY_CAPTION_MS)
    return () => clearTimeout(timer)
  }, [fades])
  useEffect(() => {
    if (!fading) return
    const timer = setTimeout(() => {
      setFading(false)
      setEnding(null)
      hide()
    }, still ? 0 : MARK_FADE_MS)
    return () => clearTimeout(timer)
  }, [fading, still, hide])

  // A send's own request is not in the feed until `ask` readied the chat, so
  // until then the feed is still the last run's: none of its steps is this
  // run's, to show or to announce.
  const stale = live && spanStart === mark
  // The newest step's words, for STEP_CAPTION_MS after it lands.
  const last = live ? steps.at(-1) : undefined
  const lastId = last?.id ?? ''
  const [captionStep, setCaptionStep] = useState('')
  useEffect(() => {
    setCaptionStep(lastId)
    if (!lastId) return
    const timer = setTimeout(() => setCaptionStep(''), STEP_CAPTION_MS)
    return () => clearTimeout(timer)
  }, [lastId])

  // The ending is read once the opened run is seen (above).
  const expand = useCallback(() => {
    setExpanded(true)
    setEnding(null)
    setFading(false)
  }, [])
  const collapse = useCallback(() => setExpanded(false), [])
  const fold = useCallback(() => setFolded(true), [])
  const unfold = useCallback(() => setFolded(false), [])
  // The person looked at the ending: a hover, a press or a focus on its face.
  // Only while that face is seen: a pointer or a focus left on one that a lock
  // or a copy covers looks at nothing, and holds nothing.
  const see = useCallback(() => { if (seen) setUnread(null) }, [seen])
  // A hold that comes while the face fades takes the fade back too, so the
  // ending stays; its release starts the whole time to hide again.
  const hold = useCallback((on: boolean) => {
    setHeld(on && seen)
    if (on && seen) setFading(false)
  }, [seen])

  let caption = ''
  if (view === 'mark') {
    if (live) caption = last && !stale && captionStep === lastId ? stepLabel(last) : ''
    else if (ending) {
      // Words from before a step that failed say nothing of it: its own do.
      const failedStep = steps.at(-1)?.failed ? steps.at(-1) : undefined
      caption = failedStep && !(reply && replyLast) ? stepLabel(failedStep) : stripMd(reply)
    }
  }

  return { view, expanded: view === 'island', ending: live ? null : ending, unread, fading, caption, stale, inView, shown, show, expand, collapse, fold, unfold, see, hold }
}

export type IslandViewState = ReturnType<typeof useIslandView>
