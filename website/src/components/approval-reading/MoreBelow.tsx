import { useEffect, useRef, useState } from 'react'
import { ChevronDown } from 'lucide-react'
import { i18nT } from '../../i18n/t'
import { Btn } from '../ui'

/** Room for the pill above the edge, clear of a host's bottom fade. */
const LIFT = 44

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
 *  Placed by measurement: `sticky` holds to the nearest overflow box, which on a
 *  phone page is one that never scrolls. */
export function MoreBelow() {
  const marker = useRef<HTMLDivElement>(null)
  const [cut, setCut] = useState<number | null>(null)
  useEffect(() => {
    const root = marker.current?.parentElement
    if (!root) return
    const measure = () => setCut(cutAt(root))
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
        <Btn type="button" data-offline-local="" data-testid="approval-more-below" onClick={() => marker.current && pageOn(marker.current)} style={{ top: Math.max(0, cut - LIFT) }} className="absolute left-1/2 z-10 inline-flex -translate-x-1/2 items-center gap-1 whitespace-nowrap rounded-full border border-border-strong bg-bg-elevated px-2.5 py-0.5 font-body text-[12px] leading-4 text-accent shadow-lg">
          <ChevronDown size={12} className="shrink-0" />{i18nT('components.approvalReading.more_below')}
        </Btn>
      )}
      <div ref={marker} aria-hidden className="h-px" />
    </>
  )
}
