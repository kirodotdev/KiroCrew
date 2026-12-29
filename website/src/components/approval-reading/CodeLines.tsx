import { useId, useLayoutEffect, useRef, useState } from 'react'
import { showInvisible } from '../../utils/invisibleText'
import type { ReadingLine, ReadingSegment } from './types'
import { say } from './words'
import { i18nT } from '../../i18n/t'

const SEGMENT_CLASS: Record<string, string> = {
  kw: 'font-semibold text-accent',
  st: 'text-text',
  op: 'text-muted',
  cm: 'text-muted italic',
}

const GAP = 2

/** The part of the window that *el*'s scrolling ancestors leave visible, top and bottom. */
function visibleSpan(el: Element): [number, number] {
  let top = 0
  let bottom = window.innerHeight
  for (let box = el.parentElement; box; box = box.parentElement) {
    const overflow = getComputedStyle(box).overflowY
    if (!overflow || overflow === 'visible') continue
    const rect = box.getBoundingClientRect()
    top = Math.max(top, rect.top)
    bottom = Math.min(bottom, rect.bottom)
  }
  return [top, bottom]
}

/** Put *tip* under *part*, pulled left to stay inside *row*, and above the part
 *  when the card would cut it off below. */
export function placeTip(row: HTMLElement, part: HTMLElement, tip: HTMLElement) {
  const frame = row.getBoundingClientRect()
  const rects = part.getClientRects()
  // A part that wraps has one box per visual line.
  const first = rects[0] ?? part.getBoundingClientRect()
  const last = rects[rects.length - 1] ?? first
  const size = tip.getBoundingClientRect()
  const [top, bottom] = visibleSpan(row)
  const above = last.bottom + GAP + size.height > bottom && first.top - GAP - size.height >= top
  tip.style.left = `${Math.max(0, Math.min(last.left - frame.left, frame.width - size.width))}px`
  tip.style.top = `${above ? first.top - frame.top - GAP - size.height : last.bottom - frame.top + GAP}px`
}

/** One numbered line. A part with a meaning is outlined; hover, focus or a tap
 *  shows the meaning by that part, inside the card. */
function CodeLine({ line }: { line: ReadingLine }) {
  const [hover, setHover] = useState<number | null>(null)
  const [pinned, setPinned] = useState<number | null>(null)
  const id = useId()
  const row = useRef<HTMLDivElement>(null)
  const tipBox = useRef<HTMLSpanElement>(null)
  const open = hover ?? pinned
  const tip: ReadingSegment | undefined = open === null ? undefined : line.segs[open]
  useLayoutEffect(() => {
    const part = row.current?.querySelector<HTMLElement>(`[data-seg="${open}"]`)
    if (row.current && part && tipBox.current) placeTip(row.current, part, tipBox.current)
  })
  return (
    <div ref={row} className="relative flex gap-2">
      <span aria-hidden className="w-6 shrink-0 select-none text-right text-muted">{line.n}</span>
      {/* Wider spaces keep neighbouring boxed parts apart; their padding eats one space. */}
      <span className={`min-w-0 flex-1 whitespace-pre-wrap break-words ${line.indent ? 'pl-4' : ''} ${line.segs.some(seg => seg.k) ? '[word-spacing:4px]' : ''}`}>
        {line.segs.map((seg, i) =>
          seg.k ? (
            <span
              key={i}
              role="button"
              tabIndex={0}
              data-testid="approval-part"
              data-seg={i}
              aria-describedby={open === i ? id : undefined}
              className={`cursor-help box-decoration-clone -mx-[3px] rounded-sm px-[3px] outline outline-1 outline-border-strong hover:bg-bg-hover focus-visible:outline-2 focus-visible:outline-accent ${SEGMENT_CLASS[seg.c ?? ''] ?? ''}`}
              onMouseEnter={() => setHover(i)}
              onMouseLeave={() => setHover(null)}
              onFocus={() => setHover(i)}
              onBlur={() => { setHover(null); setPinned(null) }}
              onClick={() => setPinned(v => (v === i ? null : i))}
              onKeyDown={e => {
                if (e.key === 'Escape') { setHover(null); setPinned(null) }
                if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setPinned(v => (v === i ? null : i)) }
              }}
            >
              {showInvisible(seg.t)}
            </span>
          ) : (
            <span key={i} className={SEGMENT_CLASS[seg.c ?? '']}>{showInvisible(seg.t)}</span>
          ),
        )}
      </span>
      {tip?.k && (
        <span ref={tipBox} id={id} role="tooltip" className="absolute left-0 top-full z-20 w-max max-w-[min(100%,24rem)] rounded-md border border-border-strong bg-bg-elevated px-2 py-1 font-body text-[12px] leading-4 text-text shadow-lg">
          {say({ k: tip.k, a: tip.a })}
          {/* A command's meaning rests on its name being the usual program. */}
          {tip.k.startsWith('p.') && <span className="block text-muted">{i18nT('components.approvalReading.path_note')}</span>}
        </span>
      )}
    </div>
  )
}

export function CodeLines({ lines }: { lines: ReadingLine[] }) {
  return (
    <div className="font-mono text-[13px] leading-5 text-text">
      {lines.map(line => <CodeLine key={line.n} line={line} />)}
    </div>
  )
}
