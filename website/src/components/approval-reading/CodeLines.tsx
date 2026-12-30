import { Fragment, useContext, useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useIsTouchDevice } from '../../hooks/useIsTouchDevice'
import { Btn } from '../ui'
import { PreviewHostCtx, previewQuery } from './preview'
import { PreviewBody } from './PreviewBody'
import { showInvisible } from '../../utils/invisibleText'
import type { ReadingLine, ReadingSegment } from './types'
import { say } from './say'
import { i18nT } from '../../i18n/t'

const SEGMENT_CLASS: Record<string, string> = {
  kw: 'font-semibold text-accent',
  st: 'text-text',
  op: 'text-muted',
  cm: 'text-muted italic',
}

const GAP = 2
/** A path reads its file only once the pointer has rested on it. */
const PREVIEW_DELAY_MS = 300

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

/** The longest piece held on one line: it fits the narrowest card. */
const WHOLE_MAX = 28

/** *text* with each flag or name that holds a ``-`` kept on one line where the
 *  card is narrow: a flag cut after its hyphen reads as two. A path breaks after a
 *  ``/``, and a piece too long for a line still wraps. No box is added, so a
 *  part's outline is drawn as before. */
function whole(text: string): ReactNode {
  return showInvisible(text).split(/(\s+|(?<=\/))/).map((piece, i) => (
    <Fragment key={i}>
      {piece.includes('-') && piece.length <= WHOLE_MAX ? <span className="whitespace-nowrap @[34rem]:whitespace-pre-wrap">{piece}</span> : piece}
      {piece.endsWith('/') && <wbr className="@[34rem]:hidden" />}
    </Fragment>
  ))
}

/** One line of code. A part with a meaning is outlined; hover, focus or a tap
 *  shows the meaning by that part, inside the card. */
function CodeLine({ line }: { line: ReadingLine }) {
  const [hover, setHover] = useState<number | null>(null)
  const [pinned, setPinned] = useState<number | null>(null)
  const id = useId()
  const row = useRef<HTMLDivElement>(null)
  const tipBox = useRef<HTMLSpanElement>(null)
  const open = hover ?? pinned
  const tip: ReadingSegment | undefined = open === null ? undefined : line.segs[open]
  const host = useContext(PreviewHostCtx)
  const touch = useIsTouchDevice()
  const client = useQueryClient()
  const rest = useRef<ReturnType<typeof setTimeout>>(undefined)
  const settle = () => clearTimeout(rest.current)
  useEffect(() => settle, [])
  const shownPath = host ? tip?.p : undefined
  const preview = useQuery({ ...previewQuery(shownPath ?? '', host?.slot ?? ''), enabled: !!shownPath })
  /** Open in the side panel, as a chat's file link does. A path with nothing to
   *  open keeps its popover, which says why. */
  const openPath = async (i: number, path: string) => {
    if (!host) return
    const found = await client.fetchQuery(previewQuery(path, host.slot)).catch(() => undefined)
    if (found?.type === 'dir' && host.onFolderOpen) host.onFolderOpen(path)
    else if (found && found.type !== 'dir' && found.type !== 'missing' && found.type !== 'refused') host.onFileOpen(path)
    else setPinned(i)
  }
  const close = () => { settle(); setHover(null); setPinned(null) }
  useLayoutEffect(() => {
    const part = row.current?.querySelector<HTMLElement>(`[data-seg="${open}"]`)
    if (row.current && part && tipBox.current) placeTip(row.current, part, tipBox.current)
  })
  return (
    <div ref={row} className="relative">
      {/* The command's own characters and spacing: a box takes room from its margin only. */}
      <span data-testid="approval-line" className={`block min-h-[1lh] whitespace-pre-wrap break-words -indent-[2ch] ${line.indent ? 'pl-[calc(2ch+1rem)]' : 'pl-[2ch]'}`}>
        {line.segs.map((seg, i) => {
          const path = host ? seg.p : undefined
          return seg.k || path ? (
            <span
              key={i}
              role="button"
              tabIndex={0}
              data-testid="approval-part"
              data-seg={i}
              data-path={path}
              aria-describedby={open === i ? id : undefined}
              className={`box-decoration-clone -mx-0.5 rounded-sm px-0.5 outline outline-1 outline-border-strong hover:bg-bg-hover focus-visible:outline-2 focus-visible:outline-accent ${path ? 'cursor-pointer text-accent underline-offset-2 hover:underline' : `cursor-help ${SEGMENT_CLASS[seg.c ?? ''] ?? ''}`}`}
              onMouseEnter={() => {
                settle()
                if (path) rest.current = setTimeout(() => setHover(i), PREVIEW_DELAY_MS)
                else setHover(i)
              }}
              onMouseLeave={() => { settle(); setHover(null) }}
              // A tap focuses too; on touch it is the tap that opens the popover.
              onFocus={() => { if (!(path && touch)) setHover(i) }}
              onBlur={close}
              onClick={() => {
                if (path && !touch) void openPath(i, path)
                else setPinned(v => (v === i ? null : i))
              }}
              onKeyDown={e => {
                if (e.key === 'Escape') close()
                if (e.key !== 'Enter' && e.key !== ' ') return
                e.preventDefault()
                if (path && !touch) void openPath(i, path)
                else setPinned(v => (v === i ? null : i))
              }}
            >
              {whole(seg.t)}
            </span>
          ) : (
            <span key={i} className={SEGMENT_CLASS[seg.c ?? '']}>{whole(seg.t)}</span>
          )
        })}
      </span>
      {(tip?.k || shownPath) && (
        // Keeps focus on the part while the popover is pressed, so it stays open.
        <span ref={tipBox} id={id} role="tooltip" onPointerDown={e => e.preventDefault()} className={`absolute left-0 top-full z-20 max-w-[min(100%,24rem)] rounded-md border border-border-strong bg-bg-elevated px-2 py-1 font-body text-[12px] leading-4 text-text shadow-lg ${shownPath ? 'w-[24rem]' : 'w-max'}`}>
          {tip?.k && <span className="block whitespace-pre-line">{say({ k: tip.k, a: tip.a })}</span>}
          {shownPath && <PreviewBody path={shownPath} wrote={tip?.w} data={preview.data ?? (preview.isError ? { type: 'refused' } : undefined)} />}
          {shownPath && touch && open !== null && preview.data && preview.data.type !== 'missing' && preview.data.type !== 'refused' && (preview.data.type !== 'dir' || host?.onFolderOpen) && (
            <Btn type="button" onClick={() => { void openPath(open, shownPath); setPinned(null) }} className="mt-1 rounded-md border border-border-strong bg-transparent px-2 py-0.5 text-[12px] text-accent">
              {i18nT('components.approvalReading.preview_open')}
            </Btn>
          )}
        </span>
      )}
    </div>
  )
}

/** The smallest area a finger is given, in CSS pixels. */
const TAP = 44

/** A tap that just misses a small part goes to the nearest one: a sign is one or two
 *  characters wide. Nothing is drawn for it, so the code's layout is unchanged. */
function tapNearest(box: HTMLElement, target: Element, x: number, y: number) {
  if (target.closest('[data-testid="approval-part"], [role="tooltip"], button')) return
  let nearest: HTMLElement | undefined
  let best = Infinity
  for (const part of box.querySelectorAll<HTMLElement>('[data-testid="approval-part"]')) {
    for (const rect of part.getClientRects()) {
      const dx = Math.max(rect.left - x, 0, x - rect.right)
      const dy = Math.max(rect.top - y, 0, y - rect.bottom)
      const reachable = dx <= Math.max(0, TAP - rect.width) / 2 && dy <= Math.max(0, TAP - rect.height) / 2
      if (reachable && Math.hypot(dx, dy) < best) {
        nearest = part
        best = Math.hypot(dx, dy)
      }
    }
  }
  nearest?.focus()
  nearest?.click()
}

export function CodeLines({ lines }: { lines: ReadingLine[] }) {
  const touch = useIsTouchDevice()
  return (
    // Each part is a button of its own for keyboard and screen readers.
    <div role="presentation" onClick={touch ? e => tapNearest(e.currentTarget, e.target as Element, e.clientX, e.clientY) : undefined} className="font-mono text-[13px] leading-5 text-text" style={{ fontVariantLigatures: 'none' }}>
      {lines.map(line => <CodeLine key={line.n} line={line} />)}
    </div>
  )
}
