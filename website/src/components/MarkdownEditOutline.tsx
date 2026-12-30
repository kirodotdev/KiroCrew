import { memo, useCallback, useEffect, useMemo, useRef, useState, type RefObject } from 'react'
import { createPortal } from 'react-dom'
import { ChevronRight, MoreHorizontal } from 'lucide-react'

import { guideUntrusted } from '../guide/guideMarkers'
import { i18nT } from '../i18n/t'
import { useLanguageGeneration } from '../i18n/useLanguageGeneration'
import type { PierreEditorHandle } from '../pierre'
import { firstVisibleLine } from '../pierre/pierreRows'
import MarkdownOutlineRail, { OutlineRail, type TocEntry } from './MarkdownToc'
import headingWorkerUrl from './markdownSourceHeadings.worker.ts?worker&url'
import {
  headingIndexAt,
  headingPathAt,
  type SourceHeading,
  type SourceHeadingsWorkerResponse,
} from './markdownSourceHeadings'
import { workerUrlWithBuildKey } from '../utils/workerCacheKey'
import { Btn } from './ui'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from './ui/dropdown-menu'

/**
 * The editor's scroll surface under `host`, once Pierre has mounted it. The
 * editor chunk loads lazily, so the surface appears some commits after the
 * Edit view does; a MutationObserver waits for it and drops it when it goes.
 */
function useEditorSurface(host: RefObject<HTMLElement | null>): HTMLElement | null {
  const [surface, setSurface] = useState<HTMLElement | null>(null)
  useEffect(() => {
    const root = host.current
    if (!root) return
    const find = () => setSurface(root.querySelector<HTMLElement>('.pierre-surface'))
    find()
    const mo = new MutationObserver(find)
    mo.observe(root, { childList: true, subtree: true })
    return () => mo.disconnect()
  }, [host])
  return surface
}

/** Whether `surface` scrolls and is at (within 2px of) its bottom. */
function atBottom(surface: HTMLElement): boolean {
  const max = surface.scrollHeight - surface.clientHeight
  return max > 2 && surface.scrollTop >= max - 2
}

/**
 * The one-based line the outline treats as "where the reader is": the editor's top
 * line, re-read on scroll (one read per frame). At the very bottom it is the last
 * line instead, so a final section shorter than the view, whose heading can never
 * reach the top, still lights up once the reader has scrolled to it, as the
 * Preview rail does.
 */
function useTopLine(surface: HTMLElement | null): number {
  const [line, setLine] = useState(1)
  useEffect(() => {
    if (!surface) return
    let raf = 0
    const read = () => { raf = 0; setLine(atBottom(surface) ? Number.MAX_SAFE_INTEGER : firstVisibleLine(surface) ?? 1) }
    const onScroll = () => { if (!raf) raf = requestAnimationFrame(read) }
    read()
    surface.addEventListener('scroll', onScroll, { passive: true })
    // Two changes move the top line without a scroll event: the editor first lays
    // out estimated row heights, so a view opened mid-file can read as "at the
    // bottom" until the real rows are measured; and a hidden tab reads no rows
    // at all until it is shown again. Re-read when the scrolled content or the
    // surface itself changes size.
    const ro = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(onScroll)
    ro?.observe(surface)
    const content = surface.firstElementChild
    if (content) ro?.observe(content)
    return () => { surface.removeEventListener('scroll', onScroll); ro?.disconnect(); cancelAnimationFrame(raf) }
  }, [surface])
  return line
}

/**
 * Section navigation for the markdown Edit view: a one-line bar above the editor
 * naming the heading path of the editor's top line, and the same outline rail the
 * Preview shows, on the editor's right edge. Both read headings from the source
 * text (the editor builds only the rows on screen, so there are no rendered
 * headings to read) and jump by putting the heading's line at the top of the
 * editor. Renders nothing for a file with no headings.
 *
 * Mount it inside the panel's `position: relative` flex column: the bar takes the
 * column's first row, and the rail positions over the column.
 */
/** The rail draws a tick and a flyout row per heading, so a source with more
 *  headings than this keeps only the section bar: thousands of rows would stall
 *  the Edit view, and the editor itself stays usable. */
export const RAIL_MAX_HEADINGS = 1000

/**
 * Parse only in a bounded worker and apply only the latest source snapshot. A
 * worker that cannot start, errors or runs out of time leaves no headings: the
 * outline is a navigation aid over an editor that keeps working, so it goes
 * quiet rather than putting a notice inside the editor.
 */
function useSourceHeadings(content: string): { headings: SourceHeading[]; source: string } {
  const [parsed, setParsed] = useState<{ headings: SourceHeading[]; source: string }>({
    headings: [],
    source: '',
  })

  useEffect(() => {
    let worker: Worker | null = null
    let timeout: ReturnType<typeof setTimeout> | undefined

    const stop = () => {
      clearTimeout(timeout)
      worker?.terminate()
      worker = null
    }
    const fail = () => {
      if (!worker) return
      stop()
      setParsed({ headings: [], source: content })
    }

    const debounce = setTimeout(() => {
      // A host without Worker support cannot parse safely off the main thread.
      // That environment limit is an unavailable feature, not a failed attempt.
      if (typeof Worker === 'undefined') {
        setParsed({ headings: [], source: content })
        return
      }
      try {
        worker = new Worker(workerUrlWithBuildKey(headingWorkerUrl), { type: 'module' })
      } catch {
        setParsed({ headings: [], source: content })
        return
      }
      worker.onmessage = ({ data }: MessageEvent<SourceHeadingsWorkerResponse>) => {
        if (!worker) return
        stop()
        setParsed({ headings: data, source: content })
      }
      worker.onerror = worker.onmessageerror = fail
      // One deadline from spawn to answer. It covers a cold worker that still
      // has to load the remark chunk, and a runaway parse, which runs off the
      // main thread and is also ended by the next edit or unmount.
      timeout = setTimeout(fail, 15_000)
      try {
        worker.postMessage(content)
      } catch {
        fail()
      }
    }, 180) // wait for a short typing pause

    return () => {
      clearTimeout(debounce)
      stop()
    }
  }, [content])

  return parsed
}

/**
 * Whether `surface` is taller than its view. The decision uses the editor height
 * available without the section bar: while an actual bar is mounted, its
 * measured row height is added back. Measuring the element avoids subtracting
 * a row while headings are still being parsed and no bar exists.
 */
function useScrollable(surface: HTMLElement | null, content: string, bar: HTMLElement | null): boolean {
  const [scrollable, setScrollable] = useState(false)
  useEffect(() => {
    if (!surface) return
    let raf = 0
    const read = () => {
      raf = 0
      const barHeight = bar?.getBoundingClientRect().height ?? 0
      setScrollable(surface.scrollHeight - (surface.clientHeight + barHeight) > 2)
    }
    const schedule = () => { if (!raf) raf = requestAnimationFrame(read) }
    read()
    schedule() // once more after the editor lays out this edit
    const ro = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(schedule)
    ro?.observe(surface)
    const scrollContent = surface.firstElementChild
    if (scrollContent) ro?.observe(scrollContent)
    return () => { ro?.disconnect(); cancelAnimationFrame(raf) }
  }, [surface, content, bar])
  return scrollable
}

/**
 * The scroll box's top edge inside its positioned column, re-read when the box
 * resizes: a find bar, a banner or the section bar above it shrinks the box,
 * since it is the column's flex-1 row.
 */
function useBoxTop(hostRef: RefObject<HTMLElement | null>): number {
  const [top, setTop] = useState(0)
  useEffect(() => {
    const host = hostRef.current
    if (!host) return
    const read = () => setTop(host.offsetTop)
    read()
    const ro = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(read)
    ro?.observe(host)
    return () => ro?.disconnect()
  }, [hostRef])
  return top
}

const MarkdownEditOutline = memo(function MarkdownEditOutline({ hostRef, content, editor, barSlot }: {
  /** The scroll box the editor renders into. */
  hostRef: RefObject<HTMLElement | null>
  content: string
  editor: PierreEditorHandle | null
  /** Where the section bar renders: an element the panel puts right before its
   *  scroll box, so the bar comes before the editor in the focus order too.
   *  Inline when absent. */
  barSlot?: HTMLElement | null
}) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const parsed = useSourceHeadings(content)
  const { headings } = parsed
  const entries = useMemo<TocEntry[]>(() => headings.map((h, index) => ({ level: h.level, text: h.text, index })), [headings])
  const surface = useEditorSurface(hostRef)
  // A new ref object per surface, so the rail re-attaches its scroll listeners.
  const surfaceRef = useMemo(() => ({ current: surface }), [surface])
  const [barElement, setBarElement] = useState<HTMLElement | null>(null)
  const scrollable = useScrollable(surface, content, barElement)
  const topLine = useTopLine(surface)
  const path = headingPathAt(headings, topLine)
  // At most two controls in the bar: past two headings, the ancestors share one
  // overflow menu and only the current heading stays a button.
  const ancestors = path.length > 2 ? path.slice(0, -1) : []
  // Above the first heading there is no section yet. The bar keeps its row (a
  // bar that comes and goes would shift the text under the reader's eyes) and
  // offers the first heading, muted, as the next place to go, as the rail
  // lights its first tick there.
  const beforeFirst = path.length === 0
  const visiblePath = beforeFirst ? headings.slice(0, 1) : ancestors.length > 0 ? path.slice(-1) : path
  const ancestorLabel = ancestors.length > 0
    ? `${i18nT('components.markdownToc.contents')}: ${ancestors.map(h => h.text).join(' > ')}`
    : ''
  const active = Math.max(0, headingIndexAt(headings, topLine))
  const boxTop = useBoxTop(hostRef)
  const jump = useCallback((i: number) => {
    if (parsed.source !== content) return
    const h = headings[i]
    if (h) editor?.jumpToLine(h.line, undefined, 'top')
  }, [parsed.source, content, headings, editor])
  // An ancestor picked from the menu jumps once the menu has closed: Radix puts
  // focus back on the trigger after `onSelect`, which would take it from the
  // editor the jump just focused. Escape keeps the normal return to the trigger.
  const pendingAncestor = useRef<number | null>(null)
  const onMenuCloseAutoFocus = useCallback((event: Event) => {
    const i = pendingAncestor.current
    pendingAncestor.current = null
    if (i === null) return
    event.preventDefault()
    jump(i)
  }, [jump])

  // No Pierre surface (still loading, or the plain-textarea fallback): nothing
  // to track or jump in, so show no outline rather than a dead one.
  if (headings.length === 0 || !surface) return null
  const bar = scrollable && (
      <nav
        ref={setBarElement}
        aria-label={i18nT('components.markdownToc.current_section')}
        data-testid="markdown-edit-section"
        // Heading text comes from the file, so no guide may match a control here.
        {...guideUntrusted}
        className="flex items-center gap-0.5 h-[28px] px-3 shrink-0 min-w-0 overflow-hidden border-b border-border text-[11.5px] text-muted"
      >
        {ancestors.length > 0 && (
          <>
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Btn
                  type="button"
                  className="shrink-0 bg-transparent border-none p-1 rounded hover:bg-bg-hover hover:text-text"
                  aria-label={ancestorLabel}
                  title={ancestorLabel}
                >
                  <MoreHorizontal size={14} aria-hidden />
                </Btn>
              </DropdownMenuTrigger>
              <DropdownMenuContent
                align="start"
                className="min-w-[180px] max-w-[min(320px,calc(100vw-16px))]"
                // Radix listens in capture and still dismisses because this does
                // not prevent default; stop the same key before the panel's
                // document-level bubble listener can close the file too.
                onEscapeKeyDown={event => event.stopPropagation()}
                onCloseAutoFocus={onMenuCloseAutoFocus}
                {...guideUntrusted}
              >
                {ancestors.map(h => (
                  <DropdownMenuItem key={h.line} onSelect={() => { pendingAncestor.current = headings.indexOf(h) }} title={h.text}>
                    <span className="truncate">{h.text}</span>
                  </DropdownMenuItem>
                ))}
              </DropdownMenuContent>
            </DropdownMenu>
            <ChevronRight size={12} className="shrink-0 opacity-60" aria-hidden />
          </>
        )}
        {visiblePath.map((h, i) => (
          <span key={h.line} className="flex items-center gap-0.5 min-w-0 shrink">
            {i > 0 && <ChevronRight size={12} className="shrink-0 opacity-60" aria-hidden />}
            <Btn
              type="button"
              className={`block truncate bg-transparent border-none px-1 py-0.5 rounded text-[length:inherit] hover:bg-bg-hover hover:text-text ${!beforeFirst && h === path[path.length - 1] ? 'text-text font-medium' : 'text-inherit'}`}
              onClick={() => jump(headings.indexOf(h))}
              title={h.text}
            >
              {h.text}
            </Btn>
          </span>
        ))}
      </nav>
  )
  return (
    <>
      {/* Without a slot the bar renders here, after the scroll box, and only
          `order-first` lifts it to the top: the focus order then trails. */}
      {bar && (barSlot ? createPortal(bar, barSlot) : <div className="contents [&>nav]:order-first">{bar}</div>)}
      {/* The rail positions against its nearest positioned box. This one starts
          at the scroll box's top edge, so the rail spans the editor alone: no
          tick lands on the bar or a banner above it, and the rail's height is
          the editor's. */}
      {entries.length <= RAIL_MAX_HEADINGS && (
        <div data-testid="markdown-edit-rail-box" className="absolute inset-x-0 bottom-0 pointer-events-none" style={{ top: boxTop }} {...guideUntrusted}>
          <OutlineRail containerRef={surfaceRef} entries={entries} active={active} onJump={jump} />
        </div>
      )}
    </>
  )
})

/**
 * `MarkdownPanel`'s section navigation for whichever view is showing: the rendered
 * outline rail in Preview, the source outline in Edit (not in an edit-mode diff,
 * whose rows are not the file's lines). `containerRef` is the panel's scroll box;
 * `barSlot` is the element right before it that holds the Edit section bar.
 */
export function MarkdownPanelOutline({ isMarkdown, editing, diffMode, containerRef, content, editor, barSlot }: {
  isMarkdown: boolean
  editing: boolean
  diffMode: boolean
  containerRef: RefObject<HTMLElement | null>
  content: string
  editor: PierreEditorHandle | null
  barSlot?: HTMLElement | null
}) {
  if (!isMarkdown) return null
  if (!editing) return <MarkdownOutlineRail containerRef={containerRef} />
  return diffMode ? null : <MarkdownEditOutline hostRef={containerRef} content={content} editor={editor} barSlot={barSlot} />
}

export default MarkdownEditOutline
