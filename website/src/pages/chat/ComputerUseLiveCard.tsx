import { memo, useCallback, useEffect, useRef, useState } from 'react'
import { motion, useReducedMotion } from 'framer-motion'
import { AppWindow, Maximize2 } from 'lucide-react'

import type { ChatMessage } from '../../types'
import { Btn, IconButton } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import { useComputerUseLive, type ComputerUseLiveView } from '../../hooks/useComputerUseLive'
import { useShows, useTurnRelayedPicture } from '../../hooks/useComputerUseFrame'
import { stepFromRow } from '../desktop-agent/desktopAgentSteps'
import { frameBoxStyle, useFrameFit } from './browserLiveFit'
import { REFUSED_AS, SETUP_STATUS_ID, cardCaption } from './computerUseLiveCaption'
import { AgentName, AppPill, CaptionLine, ComputerUseLiveSheet, DesktopPicture, EmptyPicture, agentLabel, appLabel } from './ComputerUseLiveParts'
import type { DrivingRun } from '../../types/drivingRun'
import { runAnchor, type TurnLive } from './turnLiveCards'
import { LiveBadge, LiveCardRow, liveCardClass, liveCardTransition } from './liveCardShell'

/**
 * ComputerUseLiveCard: the window the agent drives, in the chat, while it drives it.
 *
 * One card per turn, placed like the browser card and in its shell (`liveCardShell`):
 * anchored on the turn's FIRST Computer Use call and drawn after its LAST one
 * (`TurnBlock`), the width of the message column. The card is ONE motion element
 * through every state, and its canvas one element too, so the picture never blanks:
 * - live: the stream from `useComputerUseLive`, painted on the canvas, under the live
 *   badge;
 * - paused or waiting: the last frame (or the relayed screenshot) stays, and the line
 *   under it says why: a password field, a locked screen, the live view off (with a
 *   link to its switch in Settings), no frame yet. A card waiting for another chat's
 *   stream with no picture yet says only that, in the picture's place;
 * - ended: once the turn is over the card folds to the browser card's done row, the
 *   same canvas as its thumbnail, with View full screen. A turn that ended with no
 *   picture (a past turn of a reopened chat) draws nothing;
 * - expanded: Expand moves the picture to a full-screen sheet and the card folds to one
 *   line; closing the sheet brings the picture back.
 *
 * While the turn runs, the header (live badge, app, Expand) is sticky in the chat's
 * scroller, just under the title row and the pinned prompt (`useFrameFit`'s
 * `topInset`), so it stays in view while the card scrolls past. The frame is capped so
 * the whole card fits above the rows under it and the composer (`fitBelow`), as long as
 * that leaves a picture that can be read: under a longer reply the card keeps that size
 * and scrolls away with the chat, under its header.
 * Only the running turn's card watches, and only while it is on screen (or expanded)
 * in a visible tab, so a scrolled-off card stops the stream as the browser card does.
 * A sub-agent's window has the same card (`run`), in the turn that started the run
 * (`turnLiveCards`): it says which sub-agent drives it, follows the run and not the turn,
 * and watches through the chat, which the gateway checks the run against.
 * Strictly read-only: there is no takeover, no click-through and no input relay.
 */

/** Whether a row is a Computer Use call the card shows (never `computer_end_turn`). */
export function isComputerUseToolMessage(msg: ChatMessage): boolean {
  return stepFromRow(msg, 0) !== null
}

export interface ComputerUseLiveCardProps {
  sessionKey: string
  /** The turn's first Computer Use row (`browserLiveAnchor`): the card's identity. */
  anchorKey: string
  /** When that row was written, ms on the gateway's clock; null when it names no time. */
  anchorTs: number | null
  /** The turn is still running, or, with `run`, the run is: only then does the card watch. */
  running: boolean
  /** The sub-agent of this chat whose window the card shows, instead of the chat's own. */
  run?: { id: string; session: string; name: string }
}

type CardState = 'live' | 'paused' | 'off' | 'relay' | 'waiting' | 'ended'

function cardState(live: ComputerUseLiveView, hasPicture: boolean, running: boolean): CardState {
  if (!running) return 'ended'
  if (live.live) return 'live'
  if (live.status) return 'paused'
  if (live.refusal !== null && REFUSED_AS[live.refusal]) return 'off'
  return hasPicture ? 'relay' : 'waiting'
}

/** Copy what one canvas shows onto another, at its size. */
function copyPixels(from: HTMLCanvasElement | null, to: HTMLCanvasElement | null): void {
  if (!from || !to || from.width === 0 || from.height === 0) return
  to.width = from.width
  to.height = from.height
  to.getContext('2d')?.drawImage(from, 0, 0)
}

function ComputerUseLiveCard({ sessionKey, anchorKey, anchorTs, running, run }: ComputerUseLiveCardProps) {
  useLanguageGeneration()
  const reduce = useReducedMotion()
  const rootRef = useRef<HTMLDivElement>(null)
  const boxRef = useRef<HTMLDivElement>(null)
  // The canvas the stream paints: the card's own, or the sheet's while it is open.
  const paintRef = useRef<HTMLCanvasElement | null>(null)
  const inlineRef = useRef<HTMLCanvasElement | null>(null)
  const sheetRef = useRef<HTMLCanvasElement | null>(null)
  // The button that opens the sheet: it leaves the card while the sheet is open, so the
  // sheet hands keyboard focus to the one that is back once it closes.
  const expandRef = useRef<HTMLButtonElement>(null)
  const [onScreen, setOnScreen] = useState(false)
  const [expanded, setExpanded] = useState(false)
  const [relaySize, setRelaySize] = useState<{ w: number; h: number } | null>(null)

  const live = useComputerUseLive(sessionKey, running && (onScreen || expanded), paintRef, run?.id)
  const relay = useTurnRelayedPicture(run?.session ?? sessionKey, anchorKey, anchorTs, running, run?.id)
  const caption = cardCaption(live, relay)
  const hasPicture = caption.canvas || relay.frame !== null
  const state = cardState(live, hasPicture, running)
  useShows(run?.session ?? sessionKey, anchorKey, hasPicture || expanded)
  // An ended turn with no picture draws nothing (below), and the same card can run
  // again (a reload that draws the turn before it reads as running, a running latch
  // that drops and comes back): the observer and the fit attach to each new root.
  const shown = running || hasPicture || expanded
  // The frame leaves room for what follows the card in the chat.
  const fit = useFrameFit(rootRef, boxRef, { fitBelow: true, shown })
  // Waiting for another chat's stream with nothing to show yet: that line alone, in
  // the picture's place.
  const busyWait = !hasPicture && live.status?.reason === 'busy'

  // On-screen tracking, as the browser card: an observer where the host has one; a host
  // without counts the card as visible, so the stream is never stuck off.
  // A new root starts unseen, as the first one does, until its observer answers.
  useEffect(() => {
    const el = rootRef.current
    if (!el) return
    if (typeof IntersectionObserver !== 'function') {
      setOnScreen(true)
      return () => setOnScreen(false)
    }
    const io = new IntersectionObserver(entries => setOnScreen(entries.some(e => e.isIntersecting)), { threshold: 0.05 })
    io.observe(el)
    return () => {
      io.disconnect()
      setOnScreen(false)
    }
  }, [shown])

  const attachInline = useCallback((el: HTMLCanvasElement | null) => {
    inlineRef.current = el
    if (!sheetRef.current) paintRef.current = el
  }, [])
  // The sheet's canvas takes the card's frame as it opens and hands the newest back as
  // it closes, so the picture moves instead of starting blank.
  const attachSheet = useCallback((el: HTMLCanvasElement | null) => {
    if (el) {
      copyPixels(inlineRef.current, el)
      sheetRef.current = el
      paintRef.current = el
    } else {
      copyPixels(sheetRef.current, inlineRef.current)
      sheetRef.current = null
      paintRef.current = inlineRef.current
    }
  }, [])
  const expand = useCallback(() => setExpanded(true), [])
  const collapse = useCallback(() => setExpanded(false), [])

  const frame = caption.canvas ? live.size : relaySize
  const done = state === 'ended'
  const label = appLabel(caption.app)
  const expandLabel = i18nT('pages.chat.browserLiveCard.expand')
  const viewFullScreen = i18nT('components.computerUseLiveView.view_full_screen')
  const liveBadge = state === 'live' ? <LiveBadge label={i18nT('pages.chat.browserLiveCard.live')} testId="cu-live-badge" /> : null

  // One tree for every face: the text, then the frame box (the canvas never moves in
  // the tree, so it keeps its pixels), then the caption line. The done row puts the
  // frame box first on screen; the staged line hides it.
  let head
  if (expanded) {
    head = (
      <div className="flex items-center gap-2 px-3 py-2 min-h-[44px]" data-testid="cu-live-staged">
        {liveBadge}
        <span className="min-w-0 flex-1 truncate text-[13px] text-muted">
          {`${run ? `${agentLabel(run.name)} · ` : ''}${label} · ${i18nT('pages.chat.browserLiveCard.showing_full_screen')}`}
        </span>
      </div>
    )
  } else if (done) {
    const meta = [i18nT('components.computerUseLiveView.ended')]
    if (caption.taken !== null) meta.push(caption.taken)
    head = (
      <div className="order-last min-w-0 flex-1 flex flex-col justify-center gap-1 py-1" data-testid="cu-live-done">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[14px] font-semibold text-text-strong">
          <AppWindow size={15} aria-hidden="true" className="text-muted shrink-0" />
          <span className="min-w-0 max-w-[calc(100%-1.5rem)] truncate" data-testid="cu-live-app">{label}</span>
          {run && <AgentName name={run.name} />}
        </div>
        <div className="text-[12px] text-muted" data-testid="cu-live-done-meta">{meta.join(' · ')}</div>
        {hasPicture && (
          <div className="mt-1 flex items-center gap-2">
            <Btn ref={expandRef} onClick={expand} data-testid="cu-live-expand">
              <Maximize2 size={13} aria-hidden="true" />
              {viewFullScreen}
            </Btn>
          </div>
        )}
      </div>
    )
  } else {
    // Sticky in the chat's scroller (the card clips with `overflow: clip`, which makes
    // no scroll container of its own), stopping under the transcript's top overlay. Its
    // `before` is the card's surface above it, so the frame never shows between the
    // overlay and the header once it has scrolled past.
    head = (
      <div className="sticky z-[1] flex flex-wrap items-center gap-2 px-3 py-2 border-b border-border bg-card min-h-[44px] before:absolute before:inset-x-0 before:bottom-full before:h-screen before:bg-card before:content-['']" style={{ top: fit.topInset }} data-testid="cu-live-head">
        {liveBadge}
        {run && <AgentName name={run.name} first />}
        <AppPill app={caption.app} />
        <IconButton ref={expandRef} aria-label={expandLabel} onClick={expand} data-testid="cu-live-expand">
          <Maximize2 size={14} aria-hidden="true" />
        </IconButton>
      </div>
    )
  }

  const boxClass = expanded
    ? 'hidden'
    : done
      ? 'relative order-first shrink-0 w-[112px] sm:w-[200px] overflow-hidden rounded-md border border-border bg-bg'
      : 'relative bg-bg'
  const boxStyle = expanded ? undefined : done ? { aspectRatio: '16 / 10' } : frameBoxStyle(frame, fit.maxHeight)

  // An ended turn with no picture has nothing to show. An open sheet stays until it closes.
  if (!shown) return null

  return (
    <LiveCardRow>
      <motion.div
        ref={rootRef}
        layout
        layoutId={`computer-use-live-${sessionKey}-${anchorKey}`}
        transition={liveCardTransition(reduce)}
        role={run ? 'group' : undefined}
        aria-label={run ? agentLabel(run.name) : undefined}
        data-testid="computer-use-live-card"
        data-state={state}
        data-expanded={expanded ? 'true' : undefined}
        className={liveCardClass(false, 'clip')}
      >
        <div className={`@container ${done && !expanded ? 'flex items-stretch gap-3 p-2' : 'flex flex-col'}`}>
          {/* The header sticks within this box, so it leaves with the frame and never
              covers the caption. The done row lays its children out itself. */}
          <div className={done && !expanded ? 'contents' : undefined}>
            {head}
            <div ref={boxRef} className={boxClass} style={boxStyle} data-testid="cu-live-frame-box">
              <DesktopPicture
                canvasRef={attachInline}
                canvasTestId="cu-live-canvas"
                canvas={caption.canvas}
                old={caption.link === SETUP_STATUS_ID}
                relayFrame={relay.frame}
                onRelaySize={setRelaySize}
                fit={done ? 'cover' : 'contain'}
                empty={done
                  ? <div className="absolute inset-0 grid place-items-center text-muted"><AppWindow size={22} aria-hidden="true" /></div>
                  : <EmptyPicture line={busyWait ? caption.line ?? undefined : undefined} />}
              />
            </div>
          </div>
          {!done && !expanded && !busyWait && <CaptionLine caption={caption} />}
        </div>
      </motion.div>
      {expanded && (
        <ComputerUseLiveSheet
          onClose={collapse}
          returnFocus={expandRef}
          canvasRef={attachSheet}
          caption={caption}
          relayFrame={relay.frame}
          live={state === 'live'}
          oneLine={busyWait}
          agent={run?.name}
        />
      )}
    </LiveCardRow>
  )
}

const LiveCard = memo(ComputerUseLiveCard)
export default LiveCard

/** The card of a window a sub-agent drives. */
export const SubagentLiveCard = ({ sessionKey, run }: { sessionKey: string; run: DrivingRun }) => (
  <LiveCard sessionKey={sessionKey} run={run} anchorKey={runAnchor(run)} anchorTs={run.since} running={run.running} />
)

/** The same below a row that is no turn of its own: a prompt, or a lone reply, that a
 *  person retried from. The cards show while the row is hidden for the pinned prompt
 *  that stands in for its bubble (`data-pinned-standin`), as its actions do. */
export const RowLiveCards = ({ sessionKey, live }: { sessionKey: string | null | undefined; live: TurnLive | undefined }) => (
  sessionKey && live?.runs.length ? <div style={{ visibility: 'visible' }}>{live.runs.map(run => <SubagentLiveCard key={run.id} sessionKey={sessionKey} run={run} />)}</div> : null
)
