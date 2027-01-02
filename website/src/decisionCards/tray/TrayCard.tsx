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
import { useEffect, useLayoutEffect, useMemo, useReducer, useRef, type ReactNode } from 'react'
import { animate } from 'framer-motion'
import Clickable from '../../components/Clickable'
import { BotFace, type Bot } from '../BotFace'
import type { DecisionCard } from '../../api/decisionCards'
import { cardLook, lookOf } from '../cardLook'
import { DecisionCardBody } from '../DecisionCardBody'
import { CommandCardBody } from '../CommandCardBody'
import { commandOf } from '../useCommandCards'
import { DoneFace } from './DoneFace'
import { RIDER, SMALL_H, TICK_DELAY_MS, TICK_DRAW_MS } from './constants'
import { doneFrame } from './doneFrame'
import { BESIDE_VAR, LEAVE_TEXT_VAR } from './trayMotion'
import { ASKED_CARD, askTurn, DIM } from './trayPaint'
import { holdWarm, warmBeside, warmLater } from './warmFaces'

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
  asked: HTMLDivElement | null
}

export interface TrayCardProps {
  card: DecisionCard
  bot: Bot
  smallW: number
  stage: CardStage
  /** The open face is mounted (opening, open, closing or answered). */
  showLarge: boolean
  /** It stands at its open size now (open, closing or answered), not only with its open face mounted. */
  raised: boolean
  /** On a phone, next to the open card: a sideways finger on it is the row's (`cardSwipe`). */
  beside?: boolean
  /** Its open face may be drawn ahead (`warmFaces`). An id: also while that card, close to it, stands open. */
  ahead?: boolean | string
  /** The open card's width, and the most height it may take. */
  openW: number
  room: number
  titleId: string
  done: { label: string; declined?: boolean; refused?: boolean; over?: boolean; own?: boolean; receipt?: ReactNode; chatNote?: string } | null
  /** The answer last pressed on it, which the gateway would not take. */
  pressed?: string
  /** The answers picked and not sent, by question, for as long as each card waits. */
  picks?: Map<string, string>
  /** Why its answer did not go out, while it stands open. */
  refused?: { text: string; onDismiss: () => void }
  /** Leaving without an answer from here (withdrawn, expired, answered elsewhere). */
  gone?: boolean
  /** The bin has asked about it (`DeclineKey`). */
  asked?: boolean
  reduced: boolean
  parts: (p: TrayCardParts) => void
  onOpen: () => void
  /** A pointer came over it: it may be opened next, so its open face can be mounted ahead. */
  onNear?: () => void
  onAnswer: (card: DecisionCard, answerId: string, label: string) => void
  /** Whether the open card stands still now, so a press may send (`CardActions`). */
  still?: () => boolean
}

export function TrayCard(props: TrayCardProps) {
  const { card, bot, smallW, stage, showLarge, raised, beside, ahead = true, openW, room, titleId, done, pressed, picks, refused, gone, asked, reduced, parts, onOpen, onNear, onAnswer, still } = props
  const slot = useRef<HTMLDivElement>(null)
  const el = useRef<HTMLElement>(null)
  const small = useRef<HTMLDivElement>(null)
  const large = useRef<HTMLDivElement>(null)
  const rider = useRef<HTMLDivElement>(null)
  const title = useRef<HTMLDivElement>(null)
  const cover = useRef<HTMLDivElement>(null)
  const layer = useRef<HTMLDivElement>(null)
  const line = useRef<HTMLDivElement>(null)
  // The open face drawn ahead of the press, unseen and inert (`warmFaces`; not `visibility`, which
  // would style every part of it again at the press). A pointer that comes over the card first
  // (`onNear`) mounts the same face, which then stays. One that stood open is dropped as it closes
  // and drawn anew, so the next open starts with nothing picked, at its top. A face its Bot drew in stays as long
  // as the card does: its frame would load again, and stand empty meanwhile.
  const stays = card.drawn === true
  const warm = useRef(false)
  const stood = useRef(false)
  const [, redraw] = useReducer((n: number) => n + 1, 0)
  useEffect(() => {
    if (raised) { warm.current = stays; stood.current = true; return holdWarm() }
    // On a phone a card keeps its face while another one is open. If it stood open itself, that
    // face goes with the row's close too.
    if (showLarge) { warm.current = stays || !stood.current; return }
    stood.current = false
    if (!warm.current && !gone && ahead) return (typeof ahead === 'string' ? warmBeside : warmLater)(() => { warm.current = true; redraw() })
  }, [raised, showLarge, gone, stays, ahead])
  const mounted = showLarge || warm.current
  useLayoutEffect(() => {
    // The tray knows a face only while it is shown: a card at rest has none to move.
    parts({ slot: slot.current, card: el.current, small: small.current, large: showLarge ? large.current : null, rider: rider.current, title: title.current, cover: cover.current, layer: layer.current, asked: line.current })
  })
  // The bin's red line stays on a card the owner will not answer, and leaves with it. Only while it shows does a motion draw it (`cardFrame`).
  const lined = !!asked || !!done?.declined
  const unlight = () => { const l = line.current; if (l) { delete l.dataset.lit; l.style.top = l.style.right = l.style.borderRadius = '' } }
  useLayoutEffect(() => {
    if (lined && line.current) line.current.dataset.lit = '1'
    else if (reduced) unlight()
  }, [lined, reduced])
  // One question, also back under a new open after an answer that did not go out (`sameQuestion`).
  const question = card.created_at ?? card.open_id ?? ''
  // A face that stays starts its next open as a new one does: at its top.
  useEffect(() => {
    if (raised || !stays) return
    large.current?.querySelectorAll('[data-card-evidence], [data-card-answers]').forEach(e => { e.scrollTop = 0 })
  }, [raised, stays])
  // An open face mounted for a card not standing open (a phone's card near the open one) is not
  // seen until the row's motion draws it: its words never show over its own small face.
  useLayoutEffect(() => {
    const face = large.current
    if (face && !raised && face.style.opacity === '') face.style.opacity = '0'
  }, [mounted, raised])
  // Answered: the open face fades out under the done face's entrance.
  const wasDone = useRef(false)
  useLayoutEffect(() => {
    const face = large.current
    // Its answer was turned down: the title the done face took away comes back in full, and its
    // question with it where it stands at its open size; a small card shows its small face alone.
    if (wasDone.current && stage !== 'done') {
      wasDone.current = false
      if (title.current) title.current.style.opacity = ''
      if (face) face.style.opacity = raised ? '1.000' : '0'
    }
    if (!face) return
    // Only the open card takes presses: closing or answered, it is a picture.
    face.inert = stage !== 'open'
    if (stage !== 'done') return
    wasDone.current = true
    if (reduced) {
      face.style.opacity = '0'
      if (title.current) title.current.style.opacity = '0'
      return
    }
    // One clock for the old content going and the tick drawing in (`doneIn`).
    const path = el.current?.querySelector('[data-testid=decision-done-tick] path')
    const bin = el.current?.querySelector<HTMLElement>('[data-testid=decision-done-bin]')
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
        if (bin) bin.style.opacity = String(f.tick)
        if (!path) return
        path.setAttribute('stroke-dashoffset', String(f.tick - 1))
        path.setAttribute('opacity', f.tickShown ? '1' : '0')
      },
    })
    return () => a.stop()
  }, [stage, raised, reduced, mounted])
  const open = stage !== 'rest'
  const look = useMemo(() => cardLook(card), [card])
  // A replacement question under the same card id (a new `created_at`) starts with nothing picked,
  // so Send never carries a pick made for the question before it.
  const pickKey = `${card.card_id}:${question}`
  const kept = useRef<{ card: DecisionCard; box: string; name: string; raised: boolean; body: ReactNode } | null>(null), box = `${openW}:${room}`
  const command = commandOf(card)
  const body = command
    ? <CommandCardBody key={question} card={card} command={command} botName={bot.name} titleId={`${titleId}-${card.card_id}`} front={stage === 'open'} still={still} />
    : <DecisionCardBody key={question} kept={picks?.get(pickKey)} onPick={id => picks?.set(pickKey, id)} card={card} botName={bot.name} titleId={`${titleId}-${card.card_id}`} evidenceNow={raised || reduced || !showLarge || !!beside} box={box} onAnswer={onAnswer} pressed={pressed} refused={refused} front={stage === 'open'} still={still} />
  // Not the open card, it renders again only for a new card, another size or another name, so a press on another card does not pay for it.
  // Its title's id carries the card's own: *titleId* names a place in the row, which another card may take.
  const k = kept.current
  if (mounted && (raised || !k || k.raised || k.card !== card || k.box !== box || k.name !== bot.name)) kept.current = { card, box, name: bot.name, raised, body }
  if (!mounted) kept.current = null
  return (
    <div ref={slot} data-testid="decision-card-slot" data-card-id={card.card_id} data-w={smallW} data-gone={gone || undefined} {...(gone ? { inert: '', 'aria-hidden': true } as React.HTMLAttributes<HTMLDivElement> : {})} className="flex-none snap-start" style={{ width: smallW, height: SMALL_H }}>
      <article
        ref={el}
        aria-label={card.title}
        data-testid="decision-card"
        data-card-id={card.card_id}
        data-stage={stage}
        // Drawn at its open size: a phone leaves a sideways finger on it to the row (`tray.css`).
        data-card-large={raised ? '' : undefined}
        data-card-beside={beside ? '' : undefined}
        tabIndex={-1}
        onPointerEnter={onNear}
        // Its own stacking context: a resting card's rider never paints over the open card
        // or out from under the row's edge fades.
        className={`relative isolate w-full h-full outline-none ${beside ? 'touch-pan-y' : ''}`}
        // Its Bot's own colours, for all that is drawn of it, at rest, open and on its way.
        style={look}
      >
        <div
          ref={cover}
          aria-hidden
          data-card-cover=""
          className={`absolute inset-0 bg-card ${open ? 'rounded-[var(--card-radius,14px)] shadow-[0_0_0_1px_var(--border),0_14px_36px_rgba(0,0,0,.18)]' : 'rounded-[var(--card-radius,12px)] shadow-[0_0_0_1px_var(--border),0_2px_6px_rgba(0,0,0,.06)]'}`}
        />
        <div
          ref={rider}
          aria-hidden
          data-testid="decision-card-rider"
          data-fly="rider"
          className="absolute z-[3] pointer-events-none"
          style={{ left: RIDER.left, top: RIDER.top, width: RIDER.size, height: RIDER.size }}
        >
          {/* Over the avatar's own size, which is the open card's: on a small one it would stand taller than wide. */}
          <BotFace bot={bot} size={RIDER.openSize} className="!w-full !h-full" />
        </div>
        {/* Its content: a card leaving from over the page lets it go before its frame (`trayMotion.leaveFade`). */}
        <div ref={layer} data-card-layer="" className={`absolute inset-0 overflow-hidden ${open ? 'rounded-[var(--card-radius,14px)]' : 'rounded-[var(--card-radius,12px)]'}`} style={{ opacity: `var(${LEAVE_TEXT_VAR}, 1)` }}>
          <Clickable
            ref={small}
            aria-expanded={stage === 'open'}
            aria-label={card.title}
            aria-hidden={open || undefined}
            data-testid="decision-card-small"
            onClick={onOpen}
            className="absolute inset-0 flex flex-col gap-[5px] px-[10px] pt-[20px] pb-[7px] text-left text-card-fg rounded-[var(--card-radius,12px)] focus-visible:outline-2 focus-visible:outline-accent"
            tabIndex={open ? -1 : undefined}
            style={open ? { pointerEvents: 'none' } : undefined}
          >
            {/* Holds the title's place; the title a person sees is the shared one below. */}
            <span data-title-slot="" className="text-[12px] font-semibold leading-[1.2] truncate opacity-0 font-[family-name:var(--card-title-font,inherit)]">{card.title}</span>
            {card.subtitle && <span className={`text-[10.5px] leading-[1.3] text-muted line-clamp-3 break-words ${command ? 'font-mono whitespace-pre-wrap' : ''}`}>{card.subtitle}</span>}
          </Clickable>
          {mounted && (
            <div
              ref={large}
              data-open-face=""
              data-testid={showLarge ? 'decision-card-open' : undefined}
              className="absolute left-0 bottom-0 flex flex-col origin-bottom-left select-text rounded-[inherit]"
              // Opacity and scale belong to the motion (`trayMotion`), never to a render; it starts
              // unseen when mounted for a card not standing open (the layout effect above).
              style={{ width: openW, maxHeight: room }}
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
            className={`absolute z-[1] left-[10px] right-[10px] top-[20px] text-[12px] leading-[1.2] whitespace-nowrap text-ellipsis pointer-events-none ${command ? 'font-bold' : 'font-semibold'} text-card-fg overflow-hidden break-words font-[family-name:var(--card-title-font,inherit)]`}
          >
            {card.title}
          </div>
          {/* In a dark dashboard a card keeps its own colours, one tenth darker. */}
          {lookOf(card) && !command && <div aria-hidden data-testid="decision-card-shade" className="absolute inset-0 z-[2] pointer-events-none [[data-mode=dark]_&]:bg-black/10" />}
          {/* Beside the open card it is part of the dimmed page, its buttons with it: none of them has a look of its own there. How much goes by where the row stands, never on a time of its own. */}
          <div aria-hidden data-testid="decision-card-dim" className={`absolute inset-0 z-[2] pointer-events-none ${DIM}`} style={{ opacity: `var(${BESIDE_VAR}, 0)` }} />
          {stage === 'done' && done && <DoneFace answer={done.label} botName={bot.name} reduced={reduced} declined={done.declined} refused={done.refused} over={done.over} own={done.own} receipt={done.receipt} chatNote={done.chatNote} />}
        </div>
        <div ref={line} aria-hidden data-testid="decision-card-asked" className={`${ASKED_CARD} ${lined ? 'border-danger' : 'border-transparent'}`} style={{ transition: askTurn(reduced, /* phantom-class-ok: a CSS property, not a class */ 'border-color') }} onTransitionEnd={() => { if (!lined) unlight() }} />
      </article>
    </div>
  )
}
