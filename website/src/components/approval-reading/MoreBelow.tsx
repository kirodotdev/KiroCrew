import { useEffect, useRef, useState } from 'react'
import { ArrowDown } from 'lucide-react'
import { i18nT } from '../../i18n/t'
import { Btn } from '../ui'

/** Clear room under the pill, so it never touches the buttons below the box. */
const GAP = 8
/** Height of the cue, which sits on the edge where the reading is cut: its pill
 *  and the room around it. */
const LIFT = 34 + GAP
/** How far the bar hangs past the cut, where the box clips it: a phone rounds
 *  the two edges apart and a strip of the cut text would show under the bar. */
const HANG = 2
/** The pill's height on one line; taller, its text wraps. */
const ONE_LINE = 32

/** The pill's drawn height inside *root*, or undefined before it is drawn. */
function pillHeight(root: HTMLElement): number | undefined {
  return root.querySelector<HTMLElement>('[data-testid=approval-more-below] > span')?.offsetHeight
}

/** The room the cue takes at the bottom of *root*'s visible part: its pill,
 *  wrapped or not, and the room around it. A step that starts in it is unseen. */
export function cueRoom(root: HTMLElement): number {
  return Math.max(LIFT, (pillHeight(root) ?? 0) + GAP + HANG)
}

/** Where *node*'s visible part ends, from its own top, or null when nothing of
 *  it is cut off. Every box that clips counts, and so does the screen. */
function cutAt(node: HTMLElement): number | null {
  const own = node.getBoundingClientRect()
  let bottom = window.innerHeight
  for (let box = node.parentElement; box; box = box.parentElement) {
    if (getComputedStyle(box).overflowY !== 'visible') bottom = Math.min(bottom, box.getBoundingClientRect().bottom)
  }
  return own.bottom > bottom + 1 && own.top < bottom ? bottom - own.top : null
}

/** The top of the text line that *y* would cut through, or *y* when it cuts none. */
function lineTop(root: HTMLElement, y: number): number {
  const range = document.createRange()
  if (typeof range.getClientRects !== 'function') return y
  const texts = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
  let top = y
  while (texts.nextNode()) {
    if (texts.currentNode.parentElement?.closest('[data-testid=approval-more-below], [role=tooltip]')) continue
    range.selectNodeContents(texts.currentNode)
    for (const line of range.getClientRects()) {
      if (line.top < y && line.bottom > y) top = Math.min(top, line.top)
    }
  }
  return top
}

/** Whether the bar, ending at *cut*, would cover the hint and view switch at the
 *  head of the reading: the reading itself is then not in view with room for it. */
function coversHead(root: HTMLElement, cut: number, barTop: number): boolean {
  const head = root.querySelector('[data-reading-head]')
  if (!head) return false
  const height = root.querySelector<HTMLElement>('[data-testid=approval-more-below]')?.offsetHeight || LIFT
  return Math.min(barTop, cut + HANG - height) < head.getBoundingClientRect().bottom - root.getBoundingClientRect().top
}

/** The first step below *bottom* that loses something, else the first that has
 *  an amber line. */
function unseenLoss(root: HTMLElement, bottom: number, lift: number): HTMLElement | null {
  for (const marked of ['[data-bad]', '[data-warn]']) {
    for (const step of root.querySelectorAll<HTMLElement>(marked)) {
      // Seen once its title line is above the bar's own room.
      // A step that starts right at the bar's top edge is under it too.
      if (step.getBoundingClientRect().top + lift >= bottom - 1) return step
    }
  }
  return null
}

/** The cue's words for a hidden line: a line with no description is named as one down there. */
function cueOf(said: string | undefined): string | undefined {
  return said === i18nT('components.approvalReading.u_line_unknown') ? i18nT('components.approvalReading.more_below_unknown') : said
}

/** Scrolls the box that holds *node* on by most of a page, so no step is passed unseen. */
function pageOn(node: HTMLElement) {
  for (let box = node.parentElement; box; box = box.parentElement) {
    if (box.scrollTop + box.clientHeight < box.scrollHeight - 1 && /auto|scroll/.test(getComputedStyle(box).overflowY)) {
      const { top, bottom } = box.getBoundingClientRect()
      box.scrollBy({ top: (Math.min(bottom, window.innerHeight) - Math.max(top, 0)) * 0.8 })
      return
    }
  }
  window.scrollBy({ top: window.innerHeight * 0.8 })
}

/** Says so while the reading's end is out of view; a fade alone reads as the end.
 *  It is a pill with a down arrow over a shadowed edge, so it reads as more to
 *  scroll to and never as a step that is folded shut.
 *  While a step that loses something is still below, its red title is the cue;
 *  failing that, an amber line still below.
 *  Placed by measurement: `sticky` holds to the nearest overflow box, which on a
 *  phone page is one that never scrolls. */
export function MoreBelow() {
  const marker = useRef<HTMLDivElement>(null)
  const [cut, setCut] = useState<number | null>(null)
  const [bar, setBar] = useState(0)
  const [over, setOver] = useState(false)
  const [wraps, setWraps] = useState(false)
  const [loss, setLoss] = useState<HTMLElement | null>(null)
  useEffect(() => {
    const root = marker.current?.parentElement
    if (!root) return
    const measure = () => {
      const at = cutAt(root)
      // A cue that wraps covers more than one line's room.
      const lift = cueRoom(root)
      setWraps((pillHeight(root) ?? 0) > ONE_LINE)
      setCut(at)
      if (at !== null) {
        const own = root.getBoundingClientRect().top
        const top = Math.max(0, lineTop(root, own + at - lift) - own)
        setBar(top)
        setOver(coversHead(root, at, top))
      }
      setLoss(at === null ? null : unseenLoss(root, root.getBoundingClientRect().top + at, lift))
    }
    measure()
    // A disclosure or a sibling card moves the reading inside the box that clips it.
    // Watch that box alone, so changes elsewhere on the page cost nothing.
    const boxes: HTMLElement[] = []
    for (let box = root.parentElement; box; box = box.parentElement) boxes.push(box)
    const own = boxes.find(box => box !== document.body && getComputedStyle(box).overflowY !== 'visible') ?? root
    let frame = 0
    const soon = () => { frame ||= requestAnimationFrame(() => { frame = 0; measure() }) }
    const mutations = new MutationObserver(soon)
    mutations.observe(own, { subtree: true, childList: true, attributes: true, characterData: true })
    const sizes = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(soon)
    for (const box of [root, ...boxes]) sizes?.observe(box)
    document.addEventListener('scroll', measure, { capture: true, passive: true })
    // Ends of loading and of motion change layout without touching the tree.
    const late = ['load', 'transitionend', 'animationend'] as const
    for (const name of late) document.addEventListener(name, soon, true)
    window.addEventListener('resize', soon)
    return () => {
      cancelAnimationFrame(frame)
      mutations.disconnect()
      sizes?.disconnect()
      document.removeEventListener('scroll', measure, { capture: true })
      for (const name of late) document.removeEventListener(name, soon, true)
      window.removeEventListener('resize', soon)
    }
  }, [])
  return (
    <>
      {cut !== null && (
        <Btn type="button" data-offline-local="" data-testid="approval-more-below" onClick={() => { if (loss) loss.scrollIntoView({ block: 'nearest' }); else if (marker.current) pageOn(marker.current) }} style={{ top: cut + HANG, minHeight: cut + HANG - bar, transform: 'translateY(-100%)' }} className={`${over ? 'invisible ' : ''}group absolute inset-x-0 z-10 flex items-end justify-center whitespace-normal rounded-none border-0 bg-card px-2.5 pt-0.5 pb-[10px] font-body text-[12px] leading-4 shadow-[0_-10px_12px_-2px_var(--card)] hover:bg-card`}>
          {/* One pill for both, so a taller button keeps the arrow with its text. */}
          <span className={`flex min-w-0 items-start gap-1 ${wraps ? 'rounded-md' : 'rounded-2xl'} border px-3 py-1 text-left group-hover:bg-bg-hover ${loss?.dataset.bad ? 'border-danger text-danger' : loss ? 'border-warn text-warn-text' : 'border-border-strong text-accent'}`}>
            <ArrowDown size={12} className="h-4 shrink-0" />
            <span className="min-w-0 break-words">{[i18nT('components.approvalReading.more_below'), loss && cueOf(loss.dataset.bad ?? loss.dataset.warn)].filter(Boolean).join(' · ')}</span>
          </span>
        </Btn>
      )}
      <div ref={marker} aria-hidden className="h-px" />
    </>
  )
}
