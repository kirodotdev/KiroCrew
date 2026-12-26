/**
 * One card of the tray: one element in every state, so the eye can follow it.
 *
 * At rest it is a small card in the row (its Bot riding the top-left edge, the question,
 * the Bot's subtitle). Opened, the same element grows on its slot into the open card
 * (`DecisionCardBody`), whose face is laid out at the open width and only scales while it
 * grows. That face is drawn ahead, unseen, while the tray rests (`warmFaces`). Answered, its
 * content fades and the done face (`DoneFace`) takes its place.
 * The motions themselves are the tray's (`trayMotion`, `flightLayer`); this draws the
 * faces and hands the tray the parts it moves.
 */
import { useEffect, useId, useLayoutEffect, useReducer, useRef, useState, type ReactNode } from 'react'
import { flushSync } from 'react-dom'
import { useTranslation } from 'react-i18next'
import { animate } from 'framer-motion'
import Clickable from '../../components/Clickable'
import CrewAvatar from '../../components/CrewAvatar'
import type { DecisionCard } from '../../api/decisionCards'
import { DecisionCardBody } from '../DecisionCardBody'
import { DoneFace } from './DoneFace'
import { RIDER, SMALL_H, TICK_DELAY_MS, TICK_DRAW_MS } from './constants'
import { doneFrame } from './doneFrame'
import { LEAVE_TEXT_VAR } from './trayMotion'
import { holdWarm, warmLater } from './warmFaces'


export type CardStage = 'rest' | 'open' | 'done'

export interface TrayCardParts {
  slot: HTMLDivElement | null
  card: HTMLElement | null
  small: HTMLDivElement | null
  large: HTMLDivElement | null
  rider: HTMLDivElement | null
  title: HTMLDivElement | null
  /** Its background, ring and shadow, and the layer that holds and cuts its content (a motion scales the one and clips the other). */
  cover: HTMLDivElement | null
  layer: HTMLDivElement | null
}

export interface TrayCardProps {
  card: DecisionCard
  botName: string
  avatar?: unknown
  smallW: number
  stage: CardStage
  /** The open face is mounted (opening, open, closing or answered). */
  showLarge: boolean
  /** It stands at its open size now (open, closing or answered), not only with its open face mounted. */
  raised: boolean
  /** On a phone, next to the open card: a sideways finger on it is the row's (`cardSwipe`). */
  beside?: boolean
  /** The open card's width, the most height it may take, and the most when it shows all its evidence. */
  openW: number
  room: number
  roomAll: number
  titleId: string
  done: { label: string } | null
  /** The answer on its way (kept while the card then leaves), and whether the gateway took it. */
  sending?: string
  sent?: boolean
  /** The answer last pressed on it, on its way or refused. */
  pressed?: string
  /** The answers picked and not sent, by question, while a card stands open. */
  picks?: Map<string, string>
  /** No card of the row is open or closing. */
  rowAtRest?: boolean
  /** Why its answer did not go out, while it stands open. */
  refused?: { text: string; onDismiss: () => void }
  /** Leaving without an answer from here (withdrawn, expired, answered elsewhere). */
  gone?: boolean
  reduced: boolean
  parts: (p: TrayCardParts) => void
  onOpen: () => void
  /** Its evidence is laid out unfolded or folded now, from *scroll*: the card goes to its new height. */
  onStretch?: (scroll: number) => void
  /** A pointer came over it: it may be opened next, so its open face can be mounted ahead. */
  onNear?: () => void
  onAnswer: (card: DecisionCard, answerId: string, label: string) => void
  onAsk: () => void
}

export function TrayCard(props: TrayCardProps) {
  const { card, botName, avatar, smallW, stage, showLarge, raised, beside, openW, room, roomAll, titleId, done, sending, sent, pressed, picks, rowAtRest, refused, gone, reduced, parts, onOpen, onStretch, onNear, onAnswer, onAsk } = props
  const { t } = useTranslation()
  const noteId = useId()
  const slot = useRef<HTMLDivElement>(null)
  const el = useRef<HTMLElement>(null)
  const small = useRef<HTMLDivElement>(null)
  const large = useRef<HTMLDivElement>(null)
  const rider = useRef<HTMLDivElement>(null)
  const title = useRef<HTMLDivElement>(null)
  const cover = useRef<HTMLDivElement>(null)
  const layer = useRef<HTMLDivElement>(null)
  // The open face drawn ahead of the press, unseen and inert (`warmFaces`; not `visibility`, which
  // would style every part of it again at the press). A pointer that comes over the card first
  // (`onNear`) mounts the same face, which then stays. One that stood open is dropped as it closes
  // and drawn anew, so the next open starts with nothing picked and its evidence folded.
  const warm = useRef(false)
  const stood = useRef(false)
  const [, redraw] = useReducer((n: number) => n + 1, 0)
  useEffect(() => {
    if (raised) { warm.current = false; stood.current = true; return holdWarm() }
    // On a phone a card keeps its face while another one is open. If it stood open itself, that
    // face goes with the row's close too.
    if (showLarge) { warm.current = !stood.current; return }
    stood.current = false
    if (!warm.current && !gone) return warmLater(() => { warm.current = true; redraw() })
  }, [raised, showLarge, gone])
  const mounted = showLarge || warm.current
  useLayoutEffect(() => {
    // The tray knows a face only while it is shown: a card at rest has none to move.
    parts({ slot: slot.current, card: el.current, small: small.current, large: showLarge ? large.current : null, rider: rider.current, title: title.current, cover: cover.current, layer: layer.current })
  })
  // "Show all" belongs to the question it was pressed on and to the face it was pressed in.
  const [allOf, setAllOf] = useState<string | null>(null)
  // One question, also back under a new open after an answer that did not go out (`sameQuestion`).
  const question = card.created_at ?? card.open_id ?? ''
  const all = allOf === question
  useEffect(() => { if (!mounted) setAllOf(null) }, [mounted])
  // An open face mounted for a card not standing open (a phone's card near the open one) is not
  // seen until the row's motion draws it: its words never show over its own small face.
  useLayoutEffect(() => {
    const face = large.current
    if (face && !raised && face.style.opacity === '') face.style.opacity = '0'
  }, [mounted, raised])
  // Answered: the open face fades out under the done face's entrance.
  useLayoutEffect(() => {
    const face = large.current
    if (!face) return
    // Only the open card takes presses: closing or answered, it is a picture.
    face.inert = stage !== 'open'
    if (stage !== 'done') return
    if (reduced) {
      face.style.opacity = '0'
      if (title.current) title.current.style.opacity = '0'
      return
    }
    // One clock for the old content going and the tick drawing in (`doneIn`).
    const path = el.current?.querySelector('[data-testid=decision-done-tick] path')
    const total = TICK_DELAY_MS + TICK_DRAW_MS
    // Timed from Send itself, not from the first frame the animation gets: the two must
    // not drift apart by the frame it waits for.
    const t0 = performance.now()
    const a = animate(0, 1, {
      duration: total / 1000,
      ease: 'linear',
      onUpdate: () => {
        // One clock and one condition for both (`doneFrame`): the content goes on the frame the
        // tick shows, so no frame between the two shows an empty card.
        const f = doneFrame(performance.now() - t0)
        face.style.opacity = String(f.content)
        if (title.current) title.current.style.opacity = face.style.opacity
        if (!path) return
        path.setAttribute('stroke-dashoffset', String(f.tick - 1))
        path.setAttribute('opacity', f.tickShown ? '1' : '0')
      },
    })
    return () => a.stop()
  }, [stage, reduced, mounted])
  const open = stage !== 'rest'
  // A replacement question under the same card id (a new `created_at`) starts with nothing picked,
  // so Send never carries a pick made for the question before it.
  const pickKey = `${card.card_id}:${question}`
  // The tray lets every pick go once no card is open: a face still mounted, or kept drawn, with one starts anew.
  const held = useRef(false)
  const round = useRef(0)
  const kept = useRef<{ card: DecisionCard; body: ReactNode } | null>(null)
  if (picks?.has(pickKey)) held.current = true
  else if (held.current && rowAtRest) { held.current = false; round.current++; kept.current = null }
  const body = <DecisionCardBody key={`${question}:${round.current}`} kept={picks?.get(pickKey)} onPick={id => picks?.set(pickKey, id)} card={card} botName={botName} titleId={`${titleId}-${card.card_id}`} evidenceNow={raised || reduced || !showLarge} box={`${openW}:${all ? roomAll : room}`} all={all} onAll={(v, scroll) => { flushSync(() => setAllOf(v ? question : null)); onStretch?.(scroll) }} onAnswer={onAnswer} sending={sending} pressed={pressed} refused={refused} onAsk={onAsk} />
  // Unseen, it renders again only for a new card, so a press elsewhere does not pay for it.
  // Its title's id carries the card's own: *titleId* names a place in the row, which another card may take.
  if (mounted && (showLarge || kept.current?.card !== card)) kept.current = { card, body }
  return (
    <div ref={slot} data-testid="decision-card-slot" data-card-id={card.card_id} data-w={smallW} data-gone={gone || undefined} {...(gone ? { inert: '', 'aria-hidden': true } as React.HTMLAttributes<HTMLDivElement> : {})} className="flex-none snap-start" style={{ width: smallW, height: SMALL_H }}>
      <article
        ref={el}
        aria-label={card.title}
        data-testid="decision-card"
        data-card-id={card.card_id}
        data-stage={stage}
        // Drawn at its open size: a fold copies its background (`foldGhosts`).
        data-card-large={raised ? '' : undefined}
        tabIndex={-1}
        onPointerEnter={onNear}
        // Its own stacking context: a resting card's rider never paints over the open card
        // or out from under the row's edge fades.
        className={`relative isolate w-full h-full outline-none ${beside ? 'touch-pan-y' : ''}`}
      >
        <div
          ref={cover}
          aria-hidden
          data-card-cover=""
          className={`absolute inset-0 bg-card ${open ? 'rounded-[14px] shadow-[0_0_0_1px_var(--border),0_14px_36px_rgba(0,0,0,.18)]' : 'rounded-[12px] shadow-[0_0_0_1px_var(--border),0_2px_6px_rgba(0,0,0,.06)]'}`}
        />
        <div
          ref={rider}
          aria-hidden
          data-testid="decision-card-rider"
          className="absolute z-[3] pointer-events-none"
          style={{ left: RIDER.left, top: RIDER.top, width: RIDER.size, height: RIDER.size }}
        >
          {/* Over the avatar's own size, which is the open card's: on a small one it would stand taller than wide. */}
          <CrewAvatar seed={botName} avatar={avatar} size={RIDER.openSize} className="!w-full !h-full" />
        </div>
        {/* Its content: a card leaving from over the page lets it go before its frame (`trayMotion.leaveFade`). */}
        <div ref={layer} className={`absolute inset-0 overflow-hidden ${open ? 'rounded-[14px]' : 'rounded-[12px]'}`} style={{ opacity: `var(${LEAVE_TEXT_VAR}, 1)` }}>
          <Clickable
            ref={small}
            aria-expanded={stage === 'open'}
            aria-label={card.title}
            aria-describedby={sending !== undefined ? noteId : undefined}
            aria-hidden={open || undefined}
            data-testid="decision-card-small"
            onClick={onOpen}
            className="absolute inset-0 flex flex-col gap-[5px] px-[10px] pt-[20px] pb-[7px] text-left text-card-fg rounded-[12px] focus-visible:outline-2 focus-visible:outline-accent"
            tabIndex={open ? -1 : undefined}
            style={open ? { pointerEvents: 'none' } : undefined}
          >
            {/* Holds the title's place; the title a person sees is the shared one below. */}
            <span data-title-slot="" className="text-[12px] font-semibold leading-[1.2] truncate opacity-0">{card.title}</span>
            {/* A small card whose answer was pressed says where that answer is, in the subtitle's place. */}
            {sending !== undefined
              ? <span id={noteId} data-testid="decision-card-note" className="text-[10.5px] leading-[1.3] text-text line-clamp-3 break-words">{sent ? t('decisionCards.sent_to', { name: botName }) : t('decisionCards.sending')}</span>
              : card.subtitle && <span className="text-[10.5px] leading-[1.3] text-muted line-clamp-3 break-words">{card.subtitle}</span>}
          </Clickable>
          {mounted && (
            <div
              ref={large}
              data-open-face=""
              data-all={all ? '' : undefined}
              data-testid={showLarge ? 'decision-card-open' : undefined}
              className="absolute left-0 bottom-0 flex flex-col origin-bottom-left select-text"
              // Opacity and scale belong to the motion (`trayMotion`), never to a render; it starts
              // unseen when mounted for a card not standing open (the layout effect above).
              style={{ width: openW, maxHeight: all ? roomAll : room }}
            >
              {kept.current?.body}
            </div>
          )}
          {/* The card's one title, in every state: it moves between the small title's
              place and the open heading's (`trayMotion`), so it never steps. */}
          <div
            ref={title}
            aria-hidden
            data-testid="decision-card-shared-title"
            data-shared-title=""
            // The resting place is in classes, so the motion's inline values clear back to it.
            className="absolute z-[1] left-[10px] right-[10px] top-[20px] text-[12px] leading-[1.2] whitespace-nowrap text-ellipsis pointer-events-none font-semibold text-card-fg overflow-hidden break-words"
          >
            {card.title}
          </div>
          {stage === 'done' && done && <DoneFace answer={done.label} botName={botName} reduced={reduced} />}
        </div>
      </article>
    </div>
  )
}
