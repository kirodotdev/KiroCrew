/**
 * The part of an open card between its question and its last line. What the card has no room for
 * scrolls there, so the question, the answers and the last line stay where they are.
 *
 * An edge that hides something fades out, and nothing fades once the end is reached. A finger, a
 * wheel and the arrow keys move it, and at its end the page behind stays still. A sideways finger
 * is the row's (`tray/cardSwipe`).
 */
import { useCallback, useLayoutEffect, useRef, type ReactNode } from 'react'
import { edgeAttrs, edgeMask } from '../components/chat-input/CuedScrollBox'
import { useScrollEdgesY, type ScrollEdgesY } from '../hooks/useScrollEdges'
import { OPEN_LOW_ROOM, PHONE_OPEN_SHARE } from './tray/constants'
import { clearStretch } from './tray/stretchFace'

/** The least of the evidence that scrolls between a question and answers that stand still. */
export const SCROLL_MIN = 96

/** A drawing that misses the card's room by a little is drawn smaller instead of being cut: at least
 *  this much of its size, and never smaller than on the narrowest card (a 360 px screen), whose text is the least a person gets.
 *  In a card with no more room than a low window gives, it scrolls at its own size. */
const SHRINK_LEAST = 0.9
const NARROWEST_W = 360 * PHONE_OPEN_SHARE

/** Draws *art* smaller by the *over* px that do not fit, where that is little enough. Its frame keeps its own size, so it is not laid out again. */
function shrink(art: HTMLElement, over: number): void {
  const h = art.offsetHeight, by = Math.ceil(over)
  if (by <= 0 || by > Math.floor(h * (1 - Math.max(SHRINK_LEAST, NARROWEST_W / art.offsetWidth)) + 1e-6)) return
  art.style.transformOrigin = '50% 0'
  art.style.transform = `scale(${(h - by) / h})`
  art.style.marginBottom = `${-by}px`
}

/** A line and a half fades out at the lower edge, so no cut line reads as the last one. With more
 *  above too, the upper edge fades as `edgeMask` has it. */
const MORE_BELOW = '[mask-image:linear-gradient(to_bottom,black_calc(100%-30px),transparent)] [-webkit-mask-image:linear-gradient(to_bottom,black_calc(100%-30px),transparent)]'
const MORE_BOTH = '[mask-image:linear-gradient(to_bottom,color-mix(in_srgb,black_35%,transparent),black_20px,black_calc(100%-30px),transparent)] [-webkit-mask-image:linear-gradient(to_bottom,color-mix(in_srgb,black_35%,transparent),black_20px,black_calc(100%-30px),transparent)]'

/** No scroll bar: it would take a strip off a drawing's side, and the lower edge says that there is more. */
const SCROLLS = 'overflow-y-auto overflow-x-hidden scrollbar-none focus-ring-accent-inset'
const fade = (edges: ScrollEdgesY) => (edges.bottom ? (edges.top ? MORE_BOTH : MORE_BELOW) : edgeMask(edges))
/** The keyboard reaches a box only while it scrolls; the words *label* is the id of name it. */
const reach = (edges: ScrollEdgesY, label: string) => ({ ...edgeAttrs(edges), ...(edges.top || edges.bottom ? { tabIndex: 0, role: 'region', 'aria-labelledby': label } : {}) })

/** A shade along the lower edge while more is below: a drawing cut in a gap between two of its parts has nothing there to fade. It takes no room. */
const Shade = ({ on, className }: { on: boolean; className: string }) => (
  <div aria-hidden className={`relative h-0 shrink-0 pointer-events-none ${className}`}>
    <div data-more-shade={on ? '' : undefined} className={/* phantom-class-ok: an arbitrary gradient, which Tailwind emits as written */ `absolute bottom-0 -inset-x-4 h-3.5 transition-opacity duration-150 motion-reduce:transition-none bg-[linear-gradient(to_top,color-mix(in_srgb,var(--text)_16%,transparent),transparent)] ${on ? 'opacity-100' : 'opacity-0'}`} />
  </div>
)

/**
 * *children*, the evidence, scroll over *answers*, which stand still. In a window so short that the
 * answers leave no room for that, the two scroll as one. *fit*: a change fits it again in the commit
 * that makes it, since the tray reads the card's height there.
 */
export function CardScroll({ label, fit: key, answers, children }: { label: string; fit: string; answers: ReactNode; children?: ReactNode }) {
  const outer = useRef<HTMLDivElement>(null)
  const evidence = useRef<HTMLDivElement | null>(null)
  const [attachOuter, outerEdges, remeasure] = useScrollEdgesY<HTMLDivElement>()
  const [attach, edges, , attachContent] = useScrollEdgesY<HTMLDivElement>()
  const evidenceRef = useCallback((el: HTMLDivElement | null) => { evidence.current = el; attach(el) }, [attach])
  const has = !!children, still = !!answers
  useLayoutEffect(() => { attachOuter(outer.current); return () => attachOuter(null) }, [attachOuter])
  useLayoutEffect(() => {
    const o = outer.current, s = evidence.current, inner = s?.firstElementChild as HTMLElement | null | undefined
    if (!o || !s || !inner) return
    const face = s.closest<HTMLElement>('[data-open-face]')
    let frame = 0, sized: [HTMLElement, string] | undefined
    const fit = () => {
      const at = [o.scrollTop, s.scrollTop]
      // Writes only when something must change: a phone's row mounts the cards beside the open one
      // with it, and a write before each read would lay the page out once per card.
      if (s.style.minHeight) s.style.minHeight = ''
      // Once for a size of the card and of its drawing: a reply that is typed takes room, and the drawing stays as it is.
      const art = s.querySelector<HTMLElement>('[data-testid=decision-card-drawing][data-scales]')
      if (art && (sized?.[0] !== art || sized[1] !== art.style.height)) {
        sized = [art, art.style.height]
        if (art.style.transform) art.style.transform = art.style.marginBottom = ''
        if (!(parseFloat(face?.style.maxHeight ?? '') <= OPEN_LOW_ROOM + 0.01)) shrink(art, inner.offsetHeight - s.clientHeight)
      }
      const total = inner.offsetHeight
      if (still && total > s.clientHeight + 0.5) {
        s.style.minHeight = `${Math.min(SCROLL_MIN, total)}px`
        if (o.scrollHeight > o.clientHeight + 1) s.style.minHeight = `${total}px`
        if (o.scrollTop !== at[0]) o.scrollTop = at[0]
        if (s.scrollTop !== at[1]) s.scrollTop = at[1]
      }
      remeasure()
    }
    // While the tray draws the card between two heights it sets this one's: it is fitted once that has ended.
    const later = () => {
      cancelAnimationFrame(frame)
      if (s.style.maxHeight) frame = requestAnimationFrame(later)
      else fit()
    }
    if (face?.style.minHeight) clearStretch(face)
    fit()
    if (typeof ResizeObserver === 'undefined') return
    // The box: a reply that is typed or an answer that did not go out takes room from it.
    const ro = new ResizeObserver(later)
    ro.observe(o)
    ro.observe(inner)
    return () => { cancelAnimationFrame(frame); ro.disconnect() }
  }, [has, still, key, remeasure])
  return (
    <>
      {/* The padding keeps an answer's focus ring inside the box that clips it. */}
      <div ref={outer} data-card-answers="" {...reach(outerEdges, label)} className={`flex flex-col gap-3 min-h-0 -my-1 py-1 -mx-4 px-4 overscroll-contain ${SCROLLS} ${fade(outerEdges)}`}>
        {has && (
          <>
            {/* It holds a finger or a wheel only while it scrolls: else that is the box's around it, which then moves both. */}
            <div ref={evidenceRef} data-card-evidence="" {...reach(edges, label)} className={`min-h-0 shrink -mx-4 px-4 ${edges.top || edges.bottom ? 'overscroll-contain' : ''} ${SCROLLS} ${fade(edges)}`}>
              <div ref={attachContent} className="flex flex-col gap-3">{children}</div>
            </div>
            <Shade on={edges.bottom} className="-mt-3" />
          </>
        )}
        {answers}
      </div>
      <Shade on={outerEdges.bottom} className="-mt-2 -bottom-1" />
    </>
  )
}
