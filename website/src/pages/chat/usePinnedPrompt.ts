import { type Dispatch, type RefObject, type SetStateAction, useCallback, useEffect, useRef, useState } from 'react'

import type { ChatMessage } from '../../types'
import type { DisplayItem } from './types'
import { leadMessage, rowOfMessage } from '../../chat-core/transcript/rowKeys'
import { useStableMessageKey } from '../../chat-core/transcript/useStableMessageKey'
import type { PasteBlock } from '../../utils/pasteTokens'
import {
  DEFAULT_PINNED_CARD_H,
  PINNED_BYLINE_H,
  ROW_PAD_Y,
  computeLiveCardH,
  computePinnedCardMaxH,
  computePinPush,
  PROMPT_ABOVE_IDX,
  findNextPromptIdx,
  findPinnedPromptIdx,
  isPromptMessage,
  jumpAnchorIdx,
  nextPinnedPromptState,
  pinHandoffY,
  pinPushTravel,
  type PinnedPromptState,
} from '../../utils/pinnedPrompt'
import { attachUserScrollIntent } from '../../utils/searchScroll'
import { glideDurationMs, runConvergingGlide } from '../../utils/convergingGlide'
import { HEIGHT_REST_MS, afterQuiet } from '../../utils/afterQuiet'
import { afterSlideSettles, releaseReadingPosition, slideSettling } from '../../utils/panelSlide'

/**
 * Whether `node` is one of the transcript's own row wrappers. Rows are never
 * nested, so a `data-display-index` node inside another row came from message
 * content (the markdown sanitizer admits arbitrary `data-*`). Every row read in
 * this hook goes through here so a message cannot forge the index it reads, and
 * so does the turn stepper's (useTurnStepper).
 */
export function isTranscriptRow(node: Element, scroller: Element): boolean {
  const owner = node.parentElement?.closest('[data-display-index]')
  return !(owner && scroller.contains(owner))
}

/** The transcript row wrapper for `idx`, skipping any forged copy in message content. */
export function findTranscriptRow(scroller: Element, idx: number): HTMLElement | null {
  for (const node of scroller.querySelectorAll(`[data-display-index="${idx}"]`)) {
    if (isTranscriptRow(node, scroller)) return node as HTMLElement
  }
  return null
}

/**
 * The row's own user root when someone else sent it: UserMessage's
 * `div[data-role="user"]` carrying `data-user-side="start"`, the mark of the
 * rule the pinned card reads its sender by (`OtherSenderBubble`). That card
 * carries the sender's name above its box, so this is how the geometry knows
 * a card will be named before one is mounted. Reached from the bubble by
 * walking UP, for the reason `userRoot` in updatePinnedPrompt gives: a prompt
 * can mint `data-*` inside its bubble, never on an ancestor of it.
 */
function otherSenderRoot(row: Element): Element | null {
  const root = row.querySelector('.message-bubble')?.closest('[data-role="user"]') ?? null
  return root && row.contains(root) && root.getAttribute('data-user-side') === 'start' ? root : null
}

/**
 * How far below the fold `row` hands over to the card, in px. 0 for every row
 * but one kind.
 *
 * A named card's box rests PINNED_BYLINE_H lower than an unnamed one's. A row
 * that shows the name above its own bubble lines up with that by itself: its
 * top on the fold puts name on name and bubble on box. A row in the middle of
 * one person's run shows no name (`continuesRun`), so its bubble meets the
 * card's box while its top is still that far below the fold. Handing over
 * there keeps the swap a box replaced by a box at the same pixel, with the
 * name arriving above it; handing over at the fold moved the text down by the
 * name's height on the frame it pinned. Measured from the row, so whatever
 * else a row puts above its bubble (a steer's badge) counts against the lead.
 *
 * Only a bubble that fits a resting named card gets the lead. A taller one is
 * held back by the tall-prompt gate in updatePinnedPrompt until it has
 * scrolled behind the band, and a row that has "reached the line" but cannot
 * pin drops the card before it: with the lead, that card would vanish the
 * name's height short of the end of its push.
 */
function pinBylineLead(row: HTMLElement, rowTop: number, foldY: number): number {
  if (!otherSenderRoot(row)) return 0
  const bubble = row.querySelector('.message-bubble')!.getBoundingClientRect()
  if (bubble.bottom - foldY - ROW_PAD_Y > DEFAULT_PINNED_CARD_H + PINNED_BYLINE_H + 0.5) return 0
  return Math.max(0, PINNED_BYLINE_H - (bubble.top - rowTop - ROW_PAD_Y))
}

/**
 * The identity of a pin candidate: the prompt's transcript index AND its `ts`.
 *
 * Two readers key on it and must agree on what counts as a change, so there is
 * one definition. `usePinnedPrompt` resets the resting height to the seed when
 * it changes (the measured height belongs to one prompt's card), and the host
 * passes it to `PinnedPrompt` as `promptKey` so a card that stays mounted
 * across the change — the same text at a new index, one image-only prompt
 * handing off to another — re-measures and reports its height for the new
 * identity. The index is part of the key because a transcript whose messages
 * carry no timestamp (an import, a legacy log) reads `ts` as '' for every
 * prompt, and `ts` alone would then never change across a hand-off.
 */
export function pinCandidateKey(idx: number, ts: string | undefined): string {
  return `${idx}:${ts ?? ''}`
}

export interface UsePinnedPromptOptions {
  /** The transcript scroll container. Rows inside it carry `data-display-index`. */
  scrollerRef: RefObject<HTMLElement | null>
  /** A gap at the hand-off line is unmounted spacer, not transcript content. */
  requiresMountedHandoff?: boolean
}

/**
 * The pinned-prompt banner's DOM-driven geometry, shared by every transcript
 * host (the main chat page, split-view panes, the Crew Members DM thread).
 *
 * The hook owns WHAT is pinned and HOW FAR it has been pushed out; it does not
 * own how the transcript scrolls. It reads `[data-display-index]` rows inside
 * `scrollerRef` and the host-maintained `displayItemsRef` (the list those
 * indices point into), so any host that can (a) mark its rows and (b) keep the
 * ref current can wear the banner. `pinFoldRef` is a zero-height sentinel the
 * host mounts on the fold line the banner sticks to (directly under its header,
 * or the scroller's own top edge when there is no header); `pinCardRef` goes on
 * the rendered `PinnedPrompt` card so the push geometry can measure it.
 *
 * Jumping back to the pinned prompt needs the host's virtualizer — the target
 * row may not be mounted — so the hook exposes `pinnedJumpChrome` (the landing
 * inset, solved from the live banner geometry) plus `jumpToPinnedPromptInPlace`,
 * which takes the host's `mountIndex` / `estimateRowTop` steer and drives one
 * converging glide from them.
 */
export function usePinnedPrompt({ scrollerRef, requiresMountedHandoff = false }: UsePinnedPromptOptions) {
  const displayItemsRef = useRef<DisplayItem[]>([])
  // The row identity rule the transcript keys its rows by, for the jump.
  const msgKey = useStableMessageKey()
  // Pinned-prompt banner. `pinFoldRef` is a zero-height sentinel sitting
  // directly under the title row: its top edge is the fold line the banner
  // sticks to, and it is always mounted so the fold stays measurable even when
  // nothing is pinned yet. `pinCardRef` is measured for the push geometry.
  const pinFoldRef = useRef<HTMLDivElement | null>(null)
  const pinCardRef = useRef<HTMLDivElement | null>(null)
  const pinEnabledRef = useRef(true)
  // The newest prompt ABOVE the rows the list holds: the slot-detail read's
  // `prompt_above` (api/promptAbove), kept current by a host that pages its
  // transcript. When no loaded prompt precedes the hand-off it is the answer,
  // pinned at PROMPT_ABOVE_IDX, so a long session's banner needs no older page.
  const promptAboveRef = useRef<ChatMessage | null>(null)
  const [pinned, setPinnedState] = useState<PinnedPromptState | null>(null)
  // Every writer goes through this setter, so the ref holds the newest value
  // React will commit. The recompute runs on every scroll and list change and
  // usually lands on the state it already has; comparing here schedules nothing
  // then, where an updater returning `prev` still makes React re-run the page
  // body to discover it whenever the page has other work pending.
  const pinnedRef = useRef<PinnedPromptState | null>(null)
  const ceilingRested = useRef(afterQuiet(HEIGHT_REST_MS))
  const setPinned = useCallback<Dispatch<SetStateAction<PinnedPromptState | null>>>((action) => {
    const next = typeof action === 'function' ? action(pinnedRef.current) : action
    if (Object.is(next, pinnedRef.current)) return
    pinnedRef.current = next
    setPinnedState(next)
  }, [])
  const [pinExpanded, setPinExpanded] = useState(false)
  // Collapsed card height — the hand-off line is derived from it, so it must be
  // known even while nothing is pinned (no card mounted to measure). Seeded with
  // the computed default and then reported by PinnedPrompt itself, which is the
  // only place the SETTLED height is knowable: measuring the card from here would
  // sample the expand/collapse morph mid-flight and drag the line with it.
  const pinCollapsedHRef = useRef(DEFAULT_PINNED_CARD_H)
  // True until the candidate's own card has reported: the height above is then
  // still the seed, and the seed of a named card is taller (see the gate).
  const pinCollapsedSeededRef = useRef(true)
  // The prompt the hook last resolved as the pin candidate (pinCandidateKey).
  // `pinCollapsedHRef` is reset when it changes and the card re-reports for the
  // new identity; see updatePinnedPrompt.
  const pinCandidateKeyRef = useRef<string | null>(null)
  const onPinCollapsedHeight = useCallback((h: number) => {
    if (h > 0) { pinCollapsedHRef.current = h; pinCollapsedSeededRef.current = false }
  }, [])
  // Scroll the transcript on the card's behalf. The card is interactive so its text
  // stays selectable and its buttons keep working, but it sits in a
  // `pointer-events-none` overlay that is a SIBLING of this scroller, so a wheel
  // over it finds no scrollable ancestor and the transcript would not move at all.
  // The card reports the delta and this applies it, because the scroller is ours.
  // Returns whether the transcript moved, so a fling the card drives stops at
  // an edge instead of pressing against it.
  const scrollTranscriptBy = useCallback((dy: number): boolean => {
    const el = scrollerRef.current
    if (!el || !dy) return false
    const before = el.scrollTop
    el.scrollTop += dy
    return el.scrollTop !== before
  }, [scrollerRef])
  // Recompute which prompt is pinned, and how far the incoming prompt has
  // pushed it out, from the current scroll position.
  const recomputePinned = useCallback(() => {
    // A ceiling still waiting for the pane to rest is out of date from here, whichever way this ends.
    ceilingRested.current.cancel()
    const el = scrollerRef.current
    if (!el) return
    // A side panel sliding, or the transcript settling its place after it
    // (utils/panelSlide): the rows rewrap and the reading position is put
    // back within the frame, so a read now can see one in-between layout.
    // The prompt in a reflowing column measured taller for that frame, failed
    // the tall-prompt gate below and dropped the card, which came back a frame
    // later: the flash at the top of the chat. The reader has not moved, so
    // the card holds and is worked out once, when the place has settled.
    if (slideSettling(el)) { afterSlideSettles(el, () => updatePinnedPromptRef.current()); return }
    // No rows, nothing to pin: the walk below would end in the same
    // `setPinned(null)`. Answered without reading layout, because the commit
    // that opens a session (its transcript still empty) runs this, and the
    // first read there forces a layout of the whole page.
    if (displayItemsRef.current.length === 0) { setPinned(null); return }
    // A page hidden with `display: none` lays every row out at 0, and a card placed
    // by that is a sliver in the frame the page comes back in. So the card holds.
    const frame = el.getBoundingClientRect()
    if (frame.width === 0 && frame.height === 0) return
    // Measure with getBoundingClientRect (viewport-relative) so the origin
    // matches the scroller regardless of which ancestor is the items'
    // offsetParent — consistent with useScrollManager, which also deliberately
    // avoids offsetTop. The fold sits BELOW the scroller's top edge (under the
    // title row), which is what the sentinel gives us.
    const items = el.querySelectorAll('[data-display-index]')
    const foldY = pinFoldRef.current?.getBoundingClientRect().top ?? frame.top
    // A prompt hands over to the banner once its row TOP has risen above the
    // card's own resting top, so the bubble stops travelling at the pixel the
    // card occupies. Independent of the card's height — see pinHandoffY.
    const handoffY = pinHandoffY(foldY)
    // First row whose top has NOT yet reached that line = the topmost row still
    // below it. STRICT `>`, and that is load-bearing rather than a taste: the
    // outgoing card is dropped the moment the incoming row's top reaches the fold
    // (`push >= pinPushTravel`, below), so a row sitting exactly ON the line must
    // already be pinnable. With `>=` it was not, and the banner disappeared
    // entirely for the frames where the gap was zero — one hand-off replaced by a
    // blink. The two predicates are the same instant by construction.
    //
    // The row must also REACH the line: a far jump or fast upward fling can leave
    // unmounted spacer between the viewport and the first mounted row for one
    // commit, and treating that later row as the hand-off would select a prompt
    // below what the reader can see. With a top-edge rule that shows up as the
    // FIRST mounted row already sitting below the line — every contiguous case has
    // a mounted row above the boundary.
    let handoffIdx = -1
    let first = true
    let lastMountedIdx = -1
    for (const item of items) {
      const htmlItem = item as HTMLElement
      // Only the transcript's own row wrappers count (see isTranscriptRow).
      if (!isTranscriptRow(htmlItem, el)) continue
      const rect = htmlItem.getBoundingClientRect()
      const rowIdx = parseInt(htmlItem.getAttribute('data-display-index') || '0', 10)
      // Only a row inside the name's height of the line can have a lead, so
      // the row's subtree is read for at most one row per frame.
      const lead = rect.top > handoffY && rect.top <= handoffY + PINNED_BYLINE_H
        ? pinBylineLead(htmlItem, rect.top, foldY)
        : 0
      if (rect.top > handoffY + lead) {
        if (requiresMountedHandoff && first) { setPinned(null); return }
        handoffIdx = rowIdx
        break
      }
      lastMountedIdx = rowIdx
      first = false
    }
    const list = displayItemsRef.current
    // Every mounted row has reached the line. When the last of them is the END of
    // the list, the reader is inside the final row — typically a reply taller than
    // the viewport — and no row is left below the line. Without a hand-off index
    // the loop found nothing and the banner vanished exactly while the reader
    // scrolled through the last answer, then reappeared the moment its top
    // dropped back under the fold.
    //
    // The final row itself is treated as the row straddling the line: it stays
    // readable and is never swapped for the banner, and the prompt BEFORE it is
    // pinned. One PAST the end would make the final row pinnable, and a tall
    // final prompt (just sent, reply not streamed yet) would then pin ITSELF —
    // its row becomes the hidden stand-in and the folding card shows only its
    // head, so the prompt's own tail could no longer be read. Naming the row
    // before it instead costs nothing when the final row is a reply (that reply's
    // prompt is exactly what the banner should hold — the point of this branch),
    // and when the final row is a prompt it is also the INCOMING prompt, already
    // past the fold, so the push below drops the card and the prompt has the band
    // to itself.
    //
    // A last mounted row short of the list end means unmounted rows lie below, so
    // the boundary is unknown and nothing is pinned, as before.
    if (handoffIdx < 0 && lastMountedIdx >= 0 && lastMountedIdx === list.length - 1) {
      handoffIdx = list.length - 1
    }

    if (!pinEnabledRef.current || handoffIdx < 0) { setPinned(null); return }
    let pinIdx = findPinnedPromptIdx(list, handoffIdx)
    let pinItem = pinIdx >= 0 ? list[pinIdx] : undefined
    // Every row above the hand-off is loaded and none is a prompt: the one the
    // reader last typed is older than the list. It has no row, so it takes the
    // path of a prompt whose row is unmounted (no stand-in, no fold), and the
    // first loaded prompt still pushes it out.
    const above = promptAboveRef.current
    if (pinIdx < 0 && above && isPromptMessage(above)) {
      pinIdx = PROMPT_ABOVE_IDX
      pinItem = { kind: 'single', msg: above, idx: PROMPT_ABOVE_IDX }
    }
    if (!pinItem || pinItem.kind !== 'single') { setPinned(null); return }
    // The measured collapsed height belongs to the card it was measured on, and
    // collapsed heights differ between prompts (an image-only card is two lines
    // tall, a text card one). So when the candidate changes, the seed comes back
    // until this prompt's own card reports. A previous card's height read by the
    // gate below would let a card mount that then measures shorter, fails the
    // gate and unmounts with no scroll in between.
    //
    // The card reports for the new identity whether or not it remounts: the host
    // hands it this same key as `promptKey`, and its collapsed-height measure
    // re-runs on a key change, so a card that keeps its text while its index
    // moves (older history prepended) still re-reports rather than leaving the
    // seed in place under a taller card. See pinCandidateKey for why the index
    // is part of the key.
    const candidateKey = pinCandidateKey(pinIdx, pinItem.msg.ts)
    if (pinCandidateKeyRef.current !== null && pinCandidateKeyRef.current !== candidateKey) {
      pinCollapsedHRef.current = DEFAULT_PINNED_CARD_H
      pinCollapsedSeededRef.current = true
    }
    pinCandidateKeyRef.current = candidateKey
    // The incoming prompt pushes the banner out; when its row is not mounted it
    // is still far below the fold, so there is nothing to push against yet. Its
    // TOP edge against the fold drives the push (see computePinPush) — an earlier
    // line than the hand-off, so a tall prompt shoves the card fully out while it
    // scrolls in, and only takes the pin once its own bottom clears the band.
    const nextIdx = findNextPromptIdx(list, pinIdx)
    const nextEl = nextIdx >= 0 ? findTranscriptRow(el, nextIdx) : null
    const nextTop = nextEl ? nextEl.getBoundingClientRect().top : null
    const pinEl = findTranscriptRow(el, pinIdx)
    // The pinned row is `visibility: hidden` while the card stands in for it, so
    // it keeps its layout box and stays measurable — which is what makes the
    // progressive fold possible.
    //
    // The BUBBLE, not the row, for both the ceiling and the fold's bottom edge. A
    // user row is not just padding around its bubble: UserMessage puts an action
    // row (copy / copy-link / pin / edit / timestamp) beneath it, so the row's
    // box overshoots the bubble by that strip's height (26px measured) plus its
    // 4px gap. The card stands in for the bubble alone — the strip is re-shown in
    // place under the hidden row (index.css `[data-pinned-standin]`), so a card
    // folding down to the ROW's bottom would cover exactly the controls that
    // hand-off leaves visible. `.message-bubble` is the theming contract's hook
    // for the bubble box (website/docs/theming-contract.md), carried by the
    // plain `.user-bubble` and by a steer's accent bubble alike, so a pinned
    // steer measures its bubble too instead of falling back to the row. Falls
    // back to the row's content box when a host renders no bubble node.
    const pinBubble = pinEl?.querySelector('.message-bubble') as HTMLElement | null
    // The row's own user root: UserMessage's `div[data-role="user"]`, the parent
    // of the bubble and of the action strip. Reached from the bubble by walking
    // UP, never by searching the row down, because the rendered message body is
    // inside the bubble and MarkdownRenderer admits `data-*` on it — a
    // `<div data-role="user">` minted by a prompt would be found first by a
    // `querySelector`, but can never be an ANCESTOR of the bubble it sits in.
    // The two markers below are read off this root and its direct children for
    // the same reason: a `[data-message-…]` search over the whole row subtree
    // put a forged marker inside the bubble ahead of the real one.
    const userRoot = pinBubble?.closest('[data-role="user"]') ?? null
    // A row being edited is never the stand-in. Editing swaps the bubble for a
    // textarea + Cancel/Send tree (UserMessage's `if (editing)` render), and the
    // stand-in state hides the whole row: an edit opened BEFORE the row reached
    // the fold would then carry on inside an invisible field — keystrokes landing
    // where nothing can be seen, and a Send below the viewport that scrolling can
    // never reveal. A card over an editor would also be a copy of text the reader
    // is changing. Editing state lives inside UserMessage, so the hook reads its
    // `data-message-editing` marker off the DOM it already measures. The editing
    // render has NO bubble, so there is no root to walk up from; the fallback
    // searches the row for a user root that carries the marker, which is safe
    // only because MarkdownRenderer reserves `data-message-*` (isAllowedAttr) —
    // a body can mint `data-role`, but never that pair.
    const editing = userRoot
      ? userRoot.hasAttribute('data-message-editing')
      : !!pinEl?.querySelector('[data-role="user"][data-message-editing]')
    if (editing) { setPinned(null); return }
    const pinRect = pinEl?.getBoundingClientRect()
    const bubbleRect = pinBubble?.getBoundingClientRect()
    // The fold's ceiling: the card's NATURAL height, i.e. from its own top to the
    // bubble's bottom at the hand-off frame. The card's top sits ROW_PAD_Y under
    // the row's top (both put that padding above their content), so this is the
    // bubble's height for a plain bubble — and more for a steer, whose accent
    // bubble starts under its badge (20px line + 4px gap): a ceiling of the
    // bubble's own height there stopped the card 24px short of the bubble's
    // bottom, a blank band above the re-shown strip that only closed once the
    // reader had scrolled that far. Measured from the row rather than assumed,
    // so whatever a host renders above its bubble is accounted for.
    const standinH = (bubbleRect && pinRect)
      ? bubbleRect.bottom - pinRect.top - ROW_PAD_Y
      : (pinRect ? Math.max(0, pinRect.height - ROW_PAD_Y * 2) : null)
    // The edge the fold tracks: the bubble's own bottom (the strip and the reply
    // begin below it), or the row's content-box bottom in the no-bubble fallback.
    const bubbleBottom = bubbleRect
      ? bubbleRect.bottom
      : (pinRect ? pinRect.bottom - ROW_PAD_Y : null)
    // Height for THIS frame. Derived from the row and the settled resting height,
    // never from the live card, so the card's own size is not an input to the
    // geometry that sets it (see computeLiveCardH).
    //
    // Reported ONLY while it exceeds the resting height, i.e. while there is
    // actually a fold in progress. At rest it is left undefined so the card goes
    // back to being content-driven and its own expand / peek morph owns the height.
    // The threshold lives here because this is where the resting height lives;
    // duplicating it in the card would let the two disagree about "at rest".
    // Another person's card carries their name above its box, so its seed is
    // taller by that name. Without this the gate below read a named card as
    // one line shorter than it is: the row stayed in the transcript until its
    // bubble had risen past the box it was about to become, and the text
    // dropped back by the difference on the frame it pinned.
    if (pinCollapsedSeededRef.current) {
      pinCollapsedHRef.current = DEFAULT_PINNED_CARD_H + (pinEl && otherSenderRoot(pinEl) ? PINNED_BYLINE_H : 0)
    }
    const restingH = pinCollapsedHRef.current
    // A prompt taller than the resting card is NOT pinned while any of it is
    // still below the card's resting bottom. Pinning it there hid the real,
    // scrollable bubble and grew the card over the page with a plain-text copy
    // clipped to the prompt's FIRST lines, so the reader scrolled and the
    // middle of a long message was unreachable. The real bubble stays in the
    // transcript until it has scrolled behind the band; only then does the
    // one-line card take over. No pin means the row stays visible.
    if (bubbleBottom != null && bubbleBottom - foldY - ROW_PAD_Y > restingH + 0.5) {
      setPinned(null)
      return
    }
    // The transcript FLOOR: the scroller's bottom edge minus its bottom padding.
    // That padding is each host's own statement of where readable content stops
    // — the main chat sets it to the floating composer dock's height plus a
    // clearance, a pane to a fixed inset — so reading it back is what keeps the
    // card's ceiling and the rows' floor one line. Read from computed style
    // rather than a prop so a host cannot set the two apart.
    const scrollerRect = el.getBoundingClientRect()
    const padBottom = parseFloat(getComputedStyle(el).paddingBottom) || 0
    const maxH = computePinnedCardMaxH(foldY, scrollerRect.bottom - padBottom)
    const liveRaw = (bubbleBottom != null && standinH != null)
      // Clamped to the ceiling: the fold tracks the pinned bubble's bottom, which
      // for a tall prompt is under the dock for the first stretch of the fold, and
      // a card held at that height painted over the composer. The card is capped
      // in the same way (its `maxH` prop), so this clamp is what keeps
      // `cardBottom` below honest about where the card actually ends.
      ? Math.min(maxH, computeLiveCardH(bubbleBottom - foldY, restingH, standinH))
      : undefined
    const liveH = liveRaw != null && liveRaw > restingH + 0.5 ? liveRaw : undefined
    // Whether the row's re-shown action strip is still UNCOVERED — any of it
    // below the card's bottom, i.e. on screen. This is what the hosts write as
    // the `folding` value of the row's `data-pinned-standin` marker (the value
    // index.css re-shows the strip on), and it is derived from occlusion, NOT
    // from the fold: the fold ends when the card reaches its clamp, but the
    // strip hangs under the bubble's bottom, so at that frame the whole strip is
    // still on screen below the card and slides under it over the next
    // strip's-height of scroll (its `mt-1` gap plus its buttons). Keyed on
    // `liveH` the marker dropped at the clamp — copy / copy-link / pin vanished
    // under the pointer and that band went blank for those last pixels. The
    // strip's OWN rect, so whatever a host renders there is measured rather than
    // assumed. A row without a strip falls back to the fold itself. The strip is
    // a direct child of the user root (UserMessage renders it beside the
    // bubble), never something found inside the bubble — see `userRoot`. The
    // row's pinned mark (`data-message-pinned-mark`, the same kind of direct
    // child) sits between the bubble and the strip, so it goes under the card
    // first; it is measured too, so it never stays visible under the card.
    const strip = userRoot
      ? Array.from(userRoot.children).find(c => c.hasAttribute('data-message-actions')) ?? null
      : null
    const stripBottom = strip ? strip.getBoundingClientRect().bottom : null
    const mark = userRoot
      ? Array.from(userRoot.children).find(c => c.hasAttribute('data-message-pinned-mark')) ?? null
      : null
    const markBottom = mark ? mark.getBoundingClientRect().bottom : null
    // Against the card's LIVE bottom — the one read of the live card this
    // geometry makes. The resting-height rule below exists because the card's
    // size must not feed the geometry that SETS the card's size; this flag only
    // decides the strip's visibility and feeds neither the fold nor the push
    // (both keep reading pinCollapsedHRef), so the peek/push oscillation
    // documented there cannot run through it. The live bottom is what keeps the
    // flag honest at rest: the hover peek and the expansion grow the card down
    // over the strip's last pixels — growth the row cannot show, and an opaque
    // card over a strip left `visible` is a Tab stop nobody can see and a click
    // meant for Copy swallowed by the card — while a card with nothing to reveal
    // does not grow, so a host's `expanded` flag outliving the prompt it was set
    // on (hosts reset it per session, not per prompt) cannot hide a shorter
    // prompt's still-uncovered strip. While folding, the bottom is the height
    // THIS frame sets, which sits on the bubble's bottom by construction: the
    // card's rect still carries the previous frame's fold, and a downward scroll
    // faster than the strip's height per frame would read the strip as under a
    // card that is about to shrink past it. The growth at rest arrives with no
    // scroll to run this recompute, so the card is observed for size below.
    const cardBottom = liveH != null
      ? foldY + ROW_PAD_Y + liveH
      : (pinCardRef.current?.getBoundingClientRect().bottom ?? (foldY + ROW_PAD_Y + restingH))
    const stripUncovered = stripBottom != null
      ? stripBottom > cardBottom + 0.5
      : liveH != null
    const markCovered = markBottom != null && markBottom <= cardBottom + 0.5
    // The SETTLED resting height, never the live card rect.
    //
    // The card grows past its resting size in two states — the hover peek
    // (PINNED_RESTING_LINES -> PINNED_PREVIEW_LINES) and the expansion — and
    // `peek` is itself gated on `pushUp <= 0`. Reading the live rect here
    // therefore closed a cycle: the peek grows the card, the taller card
    // lengthens `pinPushTravel`, the longer travel makes `push` positive for any
    // incoming prompt sitting between the resting and peeked travels, a positive
    // push closes the peek, the card shrinks back, `push` returns to 0, and the
    // peek reopens under the still-resting pointer. The card flipped between its
    // one-line and three-line heights for as long as the pointer stayed put.
    //
    // The resting height is what this geometry was always documented to use:
    // `pinHandoffY` above already derives from it, PinnedPrompt's own `peek`
    // comment says "`pinHandoffY` and `pinPushTravel` are derived from the
    // RESTING height", and PINNED_RESTING_LINES says a card growing after it
    // mounts "can never invalidate the pin that mounted it". This read was the
    // one place that was not true.
    //
    // No fallback is needed for an unmounted card: `pinCollapsedHRef` is seeded
    // with DEFAULT_PINNED_CARD_H, reset to it when the candidate changes, and
    // otherwise only written from PinnedPrompt's `!expanded && !peek` report, so
    // it is always known and always settled.
    const bannerH = pinCollapsedHRef.current
    const push = computePinPush(bannerH, foldY, nextTop)
    // Fully pushed out: DROP the banner instead of rendering it clipped to
    // nothing. A tall incoming prompt holds this state for its whole length (it
    // takes the pin only once its own bottom clears the band), and a card clipped
    // to zero still shows a hairline of its bottom edge under sub-pixel rounding
    // and browser zoom — a bubble fragment parked over the prompt being read.
    if (push >= pinPushTravel(bannerH)) { setPinned(null); return }
    // Only a user-authored prompt reaches here (isPrompt in utils/pinnedPrompt):
    // nudge and subagent rows are never pin candidates, so there is no machine
    // payload to substitute a label for.
    // Stored content is COLLAPSED (recollapsePastes), so a big paste is a
    // `[ Paste #N ]` token; the reducer unwraps it and decides whether to derive.
    //
    // A pane that opens or closes over some frames moves `maxH` on each, and each
    // new one renders the page. While the card ends clear of both the old ceiling and
    // the new, nothing on screen reads it, so the old one stays until the pane rests.
    const before = pinnedRef.current
    const cardH = pinCardRef.current?.getBoundingClientRect().height ?? 0
    const clear = liveH == null && cardH > 0 && before?.maxH != null && before.idx === pinIdx && before.ts === pinItem.msg.ts
      && cardH + ROW_PAD_Y < Math.min(before.maxH, maxH)
    if (clear && before.maxH !== maxH) {
      ceilingRested.current.ask(() => setPinned(p => (p && p.idx === pinIdx && p.ts === pinItem.msg.ts && p.maxH !== maxH ? { ...p, maxH } : p)))
    }
    setPinned(prev => nextPinnedPromptState(prev, {
      idx: pinIdx,
      ts: pinItem.msg.ts,
      raw: pinItem.msg.content,
      pastes: (pinItem.msg.meta?.pastes as PasteBlock[] | undefined) || [],
      meta: pinItem.msg.meta as Record<string, unknown> | undefined,
      push,
      bannerH,
      liveH,
      maxH: clear ? before.maxH : maxH,
      stripUncovered,
      markCovered,
    }))
  }, [requiresMountedHandoff, scrollerRef, setPinned])
  useEffect(() => () => ceilingRested.current.cancel(), [])
  // How far the title row and the pinned card reach down over the scroller:
  // the line a code block's sticky header stops at (CodeBlock). The card's
  // part is its displayed height (byline included, so an expanded or peeked
  // card counts in full),
  // floored by the collapsed `bannerH` before the card has laid out, plus the
  // band's padding: the opaque mask's bottom. A card the next prompt is pushing
  // up takes its push off, as PinnedPrompt takes it off the mask, so the line
  // rises with the card instead of leaving the block above showing under it.
  // Published after every recompute, including the card's ResizeObserver ones,
  // so a scroller that mounts, a fold that moves or a card that expands is
  // picked up on the next one, and written only when the value changes. A card
  // that is folding paints over a stuck header for those frames, as it does
  // over any row.
  // It goes on the scroller as `data-transcript-top-inset`, which no selector
  // reads, and as `--mc-transcript-top-inset` only on the code headers that
  // stick in this scroller (`data-transcript-sticky-header`, marked by
  // CodeBlock). The property used to sit on the scroller, where every row
  // inherited it, so each write mid-scroll restyled all mounted rows.
  const publishTopInset = useCallback(() => {
    const el = scrollerRef.current
    const foldTop = pinFoldRef.current?.getBoundingClientRect().top
    if (!el || foldTop == null) return
    const bannerH = pinnedRef.current?.bannerH
    const push = pinnedRef.current?.push ?? 0
    const cardH = bannerH == null ? null : Math.max(pinCardRef.current?.getBoundingClientRect().height ?? 0, bannerH)
    const fold = foldTop - el.getBoundingClientRect().top
    const inset = cardH == null ? fold : fold + pinPushTravel(cardH) + ROW_PAD_Y - push
    const value = `${Math.max(0, Math.round(inset))}px`
    if (el.dataset.transcriptTopInset === value) return
    el.dataset.transcriptTopInset = value
    for (const h of el.querySelectorAll<HTMLElement>('[data-transcript-sticky-header]')) h.style.setProperty('--mc-transcript-top-inset', value)
  }, [scrollerRef])
  const updatePinnedPrompt = useCallback(() => {
    recomputePinned()
    publishTopInset()
  }, [recomputePinned, publishTopInset])
  const updatePinnedPromptRef = useRef(updatePinnedPrompt)
  updatePinnedPromptRef.current = updatePinnedPrompt
  // The card grows at rest with no scroll to run the recompute — the hover peek
  // and the expansion — and the strip test above reads the card's live bottom,
  // so it has to re-run when that bottom moves. Observe the card's size for as
  // long as one is pinned: the observer fires once per committed size change
  // (each frame of the 150ms morph, then quiet), and a recompute that changes
  // nothing returns the same state, so it never re-enters itself. Keyed on the
  // pinned message because the card mounts and unmounts with it, and the ref is
  // attached before this effect runs. This replaces a callback the card would
  // otherwise have to report through every host; an environment without
  // ResizeObserver keeps the scroll-driven recompute alone.
  //
  // The SCROLLER is observed too, for the same reason from the other side: the
  // card's ceiling (`maxH`) is read off the scroller's box and bottom padding,
  // and both move with no scroll to notice — the window resizes, the composer
  // dock grows a status bar (which the main chat passes on as padding; the
  // observer's default content-box watches padding changes). Without this a
  // pane that shrank under an expanded card left it over the composer until the
  // next scroll.
  //
  // Keyed on the pinned INDEX as well as its `ts`: a transcript whose messages
  // carry no timestamp (an import, a legacy log) reads `ts` as '' for every
  // pin, so a hand-off from one such prompt to the next changed nothing the
  // effect was keyed on — the observer stayed on the previous card and the new
  // one was never watched.
  useEffect(() => {
    const card = pinCardRef.current
    if (!card || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(() => { updatePinnedPrompt() })
    observer.observe(card)
    if (scrollerRef.current) observer.observe(scrollerRef.current)
    return () => observer.disconnect()
  }, [pinned?.idx, pinned?.ts, updatePinnedPrompt, scrollerRef])
  // rAF-throttle the per-scroll recompute: updatePinnedPrompt does a
  // querySelectorAll + getBoundingClientRect loop (a forced layout read), and a
  // fling fires scroll dozens of times/sec. Coalesce to at most once per frame,
  // mirroring the virtualizer's own scroll-listener throttle so this handler
  // doesn't reintroduce scroll-time main-thread cost.
  // Cancel-and-reschedule, never latch-on-pending: a handle whose callback
  // never fires (bfcache-dropped frame) would block every later signal
  // permanently (frameSchedulerLatch guard). Coalesces identically.
  const pinRafRef = useRef(0)
  const onScrollPin = useCallback(() => {
    if (pinRafRef.current) cancelAnimationFrame(pinRafRef.current)
    pinRafRef.current = requestAnimationFrame(() => {
      pinRafRef.current = 0
      updatePinnedPrompt()
    })
  }, [updatePinnedPrompt])
  /** Landing inset for a pinned-prompt jump, solved from the banner's own
   *  push geometry so the PREVIOUS turn's banner pins COMPLETELY at the
   *  landing — the chained-jump flow: click the banner, land on the prompt's
   *  start, the previous prompt's banner is already fully formed above it,
   *  click again to keep walking back. computePinPush returns 0 (no push, no
   *  clipping) iff the landed row's top clears the fold by at least
   *  pinPushTravel(bannerH). The incoming banner's height is unknowable until
   *  it pins (different prompt, different wrap), so reserve for the SETTLED
   *  collapsed height (pinCollapsedHRef, what a clamped card measures) with a
   *  slack margin absorbing wrap variance and mid-glide shifts — over-reserving
   *  only shows a little more of the turn above; under-reserving clips the
   *  banner and breaks the chain. */
  const PINNED_JUMP_SLACK_PX = 24
  const pinnedJumpChrome = useCallback(() => {
    const el = scrollerRef.current
    const foldTop = pinFoldRef.current?.getBoundingClientRect().top
    const srTop = el?.getBoundingClientRect().top
    const fold = (foldTop != null && srTop != null) ? (foldTop - srTop) : 48
    // The banner that must fit is the PREVIOUS turn's, which pins mid-glide —
    // its height is unknowable at launch (different prompt, different wrap:
    // measured 69.5-92.3px across the same session). Read the LIVE card when
    // one is pinned (after the mid-glide swap that is already the incoming
    // banner), floored by the settled collapsed height for the gap while
    // nothing is pinned. The converging glide re-reads this every frame, so
    // the reserve tracks the swap instead of freezing at the old banner.
    const live = pinCardRef.current?.getBoundingClientRect().height ?? 0
    const bannerH = Math.max(live, pinCollapsedHRef.current)
    return fold + pinPushTravel(bannerH) + PINNED_JUMP_SLACK_PX
  }, [scrollerRef])

  /**
   * Jump back to the pinned prompt with one self-driven converging glide over
   * the host's virtualized transcript. `steer` is the host's virtualizer:
   * `mountIndex` preserves the current window for a far target so the glide
   * has rows to travel over, and `estimateRowTop` supplies the height-index
   * estimate until the row mounts. Every frame prefers live geometry, so row
   * measurement and the banner swap refine the landing; a frame with neither a
   * mounted row nor an estimate yields no goal (see runConvergingGlide). User
   * scroll intent aborts the glide, and owning each frame's write prevents
   * follow-controller writes from cancelling it. `exact` lands `target` itself
   * instead of the head of its prompt run: a quote jump must show the quoted
   * row, not the prompt above it. `onGliding` hears when the glide starts and when
   * it is over, however it ends.
   */
  const jumpCancelRef = useRef<(() => void) | null>(null)
  const jumpToPinnedPromptInPlace = useCallback((
    target: number,
    steer: {
      mountIndex: (index: number, opts?: { unionOnly?: boolean }) => boolean
      estimateRowTop: (index: number) => number | null
    },
    opts?: { exact?: boolean; onGliding?: (gliding: boolean) => void },
  ) => {
    jumpCancelRef.current?.()
    const sc0 = scrollerRef.current
    if (!sc0) return
    // Land at the head of the target's consecutive prompt run (a steer sent
    // before any output, a double-send) so the row on the hand-off line is a
    // non-prompt and the previous turn's banner survives the landing — see
    // jumpAnchorIdx.
    const anchor = opts?.exact ? target : jumpAnchorIdx(displayItemsRef.current, target)
    // The glide aims at that row's prompt and finds the prompt's row again on
    // each frame: a page that lands mid-glide renumbers the rows.
    const anchorItem = displayItemsRef.current[anchor]
    const prompt = anchorItem ? leadMessage(anchorItem) : null
    if (!prompt) return
    steer.mountIndex(anchor, { unionOnly: true })
    const goal = (): number | null => {
      const sc = scrollerRef.current
      if (!sc) return null
      const at = rowOfMessage(displayItemsRef.current, prompt, msgKey)
      if (at < 0) return null
      const row = findTranscriptRow(sc, at)
      const rowTop = row
        ? sc.scrollTop + (row.getBoundingClientRect().top - sc.getBoundingClientRect().top)
        : steer.estimateRowTop(at)
      if (rowTop == null) return null
      return Math.max(0, Math.min(sc.scrollHeight - sc.clientHeight, rowTop - pinnedJumpChrome()))
    }
    const first = goal()
    if (first == null) return
    const reduced = typeof window.matchMedia === 'function'
      && window.matchMedia('(prefers-reduced-motion: reduce)').matches
    // This jump owns the position from here (utils/panelSlide).
    releaseReadingPosition(sc0)
    const detach = attachUserScrollIntent(sc0, () => { jumpCancelRef.current?.() })
    const cancelGlide = runConvergingGlide({
      goal,
      read: () => scrollerRef.current?.scrollTop ?? 0,
      write: (top) => { const sc = scrollerRef.current; if (sc) sc.scrollTop = top },
      durationMs: glideDurationMs(first - sc0.scrollTop),
      reduced,
      onEnd: () => { detach(); jumpCancelRef.current = null; opts?.onGliding?.(false) },
    })
    jumpCancelRef.current = cancelGlide
    opts?.onGliding?.(true)
  }, [pinnedJumpChrome, scrollerRef, msgKey])
  /** Ends the in-place jump's glide, for a scroll that takes over from it. */
  const cancelJumpInPlace = useCallback(() => { jumpCancelRef.current?.() }, [])

  return {
    displayItemsRef,
    pinFoldRef,
    pinCardRef,
    pinEnabledRef,
    promptAboveRef,
    pinned,
    setPinned,
    pinExpanded,
    setPinExpanded,
    onPinCollapsedHeight,
    scrollTranscriptBy,
    updatePinnedPrompt,
    onScrollPin,
    pinnedJumpChrome,
    jumpToPinnedPromptInPlace,
    cancelJumpInPlace,
  }
}
