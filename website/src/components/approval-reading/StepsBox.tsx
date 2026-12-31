import { useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { MoreBelow, cueRoom } from './MoreBelow'

/** The most of the screen the steps take before they scroll, and a ceiling in px. */
const SHARE = 0.45
const CEILING = 420

/** The nearest box above *node* that scrolls, or null. */
function scroller(node: HTMLElement): HTMLElement | null {
  for (let box = node.parentElement; box; box = box.parentElement) {
    if (/auto|scroll/.test(getComputedStyle(box).overflowY)) return box
  }
  return null
}

/** Where the box ends: under the last whole step that fits, with room for the
 *  cue, and never fewer than two steps; null when all fit. The steps fit the
 *  screen's share, and the room the box around the card leaves them. */
function capOf(box: HTMLElement, content: HTMLElement): number | null {
  const steps = [...(content.querySelector('ol')?.children ?? [])] as HTMLElement[]
  const top = content.getBoundingClientRect().top
  // The same room the cue judges a step unseen by, so the step under it is named.
  const cue = cueRoom(content)
  let budget = Math.min(window.innerHeight * SHARE, CEILING)
  const host = scroller(box)
  if (host && host.clientHeight > 0) {
    const room = host.clientHeight - (host.scrollHeight - box.offsetHeight)
    if (room > 0) budget = Math.min(budget, room)
  }
  if (content.scrollHeight <= budget) return null
  // One or two steps taller than the budget: one of them is long, and only
  // scrolling shows all of it.
  if (steps.length < 3) return Math.ceil(Math.max(budget, cue * 2))
  // Each step's box ends where the next step starts, so the cue's bar and its
  // fade sit in the gap between steps, not over the last whole one.
  const rects = steps.map(step => step.getBoundingClientRect())
  const ends = rects.map((rect, i) => Math.max(rect.bottom, rects[i + 1]?.top ?? rect.bottom) - top)
  let last = 1
  while (last + 1 < ends.length && ends[last + 1] + cue <= budget) last++
  return Math.ceil(ends[last] + cue)
}

/** The steps of a compact card, in a box of their own: the hint and the view
 *  switch above stay in view, and the box ends on a step's edge, so no step is
 *  cut through while the card is at rest. */
export function StepsBox({ children }: { children: ReactNode }) {
  const box = useRef<HTMLDivElement>(null)
  const content = useRef<HTMLDivElement>(null)
  const [cap, setCap] = useState<number | null>(null)
  useLayoutEffect(() => {
    const outer = box.current
    const node = content.current
    if (!outer || !node) return
    const measure = () => setCap(capOf(outer, node))
    measure()
    const sizes = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure)
    sizes?.observe(node)
    const host = scroller(outer)
    if (host) sizes?.observe(host)
    // The cue appears once the box is cut, and its height decides the cut.
    const cue = new MutationObserver(measure)
    // Its words change with the step it names, and wrapped words take more room.
    cue.observe(node, { childList: true, subtree: true, characterData: true })
    window.addEventListener('resize', measure)
    return () => {
      sizes?.disconnect()
      cue.disconnect()
      window.removeEventListener('resize', measure)
    }
  }, [])
  return (
    <div ref={box} data-testid="approval-steps-box" className="overflow-y-auto overscroll-contain" style={cap === null ? undefined : { maxHeight: cap }}>
      <div ref={content} className="relative">
        {children}
        <MoreBelow />
      </div>
    </div>
  )
}
