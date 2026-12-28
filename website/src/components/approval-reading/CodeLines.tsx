import { useId, useState } from 'react'
import { showInvisible } from '../../utils/invisibleText'
import type { ReadingLine, ReadingSegment } from './types'
import { say } from './words'

const SEGMENT_CLASS: Record<string, string> = {
  kw: 'font-semibold text-accent',
  st: 'text-warn-text',
  op: 'text-muted',
  cm: 'text-muted italic',
}

/** One numbered line. A part with a meaning is outlined; hover, focus or a tap
 *  shows the meaning under the line, so it never leaves the card sideways. */
function CodeLine({ line }: { line: ReadingLine }) {
  const [hover, setHover] = useState<number | null>(null)
  const [pinned, setPinned] = useState<number | null>(null)
  const id = useId()
  const open = hover ?? pinned
  const tip: ReadingSegment | undefined = open === null ? undefined : line.segs[open]
  return (
    <div className="relative flex gap-2">
      <span aria-hidden className="w-6 shrink-0 select-none text-right text-muted">{line.n}</span>
      <span className={`min-w-0 flex-1 whitespace-pre-wrap break-words ${line.indent ? 'pl-4' : ''}`}>
        {line.segs.map((seg, i) =>
          seg.k ? (
            <span
              key={i}
              role="button"
              tabIndex={0}
              data-testid="approval-part"
              aria-describedby={open === i ? id : undefined}
              className={`cursor-help rounded-sm outline outline-1 outline-border-strong hover:bg-bg-hover ${SEGMENT_CLASS[seg.c ?? ''] ?? ''}`}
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
        <span id={id} role="tooltip" className="absolute left-8 right-0 top-full z-20 rounded-md border border-border-strong bg-bg-elevated px-2 py-1 font-body text-[12px] leading-4 text-text shadow-lg">
          {say({ k: tip.k, a: tip.a })}
        </span>
      )}
    </div>
  )
}

export function CodeLines({ lines }: { lines: ReadingLine[] }) {
  return (
    <div className="rounded-md border border-border bg-bg-elevated px-1.5 py-1.5 font-mono text-[12px] leading-5 text-text">
      {lines.map(line => <CodeLine key={line.n} line={line} />)}
    </div>
  )
}
