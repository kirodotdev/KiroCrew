import { useEffect, useRef, useState } from 'react'
import { ChevronDown } from 'lucide-react'
import { i18nT } from '../../i18n/t'
import { Btn } from '../ui'

/** Room for the pill above the edge, clear of a host's bottom fade. */
const LIFT = 44
const RECHECK_MS = 300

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
    // A sibling, a disclosure or a wrapper can move the reading without any event
    // of its own, so look again on a timer; scrolling is followed at once.
    const timer = window.setInterval(measure, RECHECK_MS)
    document.addEventListener('scroll', measure, { capture: true, passive: true })
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('scroll', measure, { capture: true })
    }
  }, [])
  return (
    <>
      {cut !== null && (
        <Btn type="button" data-offline-local="" data-testid="approval-more-below" onClick={() => marker.current?.scrollIntoView({ block: 'end' })} style={{ top: Math.max(0, cut - LIFT) }} className="absolute left-1/2 z-10 inline-flex -translate-x-1/2 items-center gap-1 whitespace-nowrap rounded-full border border-border-strong bg-bg-elevated px-2.5 py-0.5 font-body text-[12px] leading-4 text-accent shadow-lg">
          <ChevronDown size={12} className="shrink-0" />{i18nT('components.approvalReading.more_below')}
        </Btn>
      )}
      <div ref={marker} aria-hidden className="h-px" />
    </>
  )
}
