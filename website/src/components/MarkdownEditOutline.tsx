import { memo, useCallback, useEffect, useMemo, useState, type RefObject } from 'react'
import { ChevronRight, MoreHorizontal } from 'lucide-react'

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
import ErrorNotice from './ErrorNotice'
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
    return () => { surface.removeEventListener('scroll', onScroll); cancelAnimationFrame(raf) }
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

interface SourceHeadingsState {
  headings: SourceHeading[]
  failed: boolean
}

/** Parse only in a bounded worker and apply only the latest source snapshot. */
function useSourceHeadings(content: string): SourceHeadingsState {
  const [result, setResult] = useState<SourceHeadingsState>({ headings: [], failed: false })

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
      setResult({ headings: [], failed: true })
    }

    const debounce = setTimeout(() => {
      // A host without Worker support cannot parse safely off the main thread.
      // That environment limit is an unavailable feature, not a failed attempt.
      if (typeof Worker === 'undefined') {
        setResult({ headings: [], failed: false })
        return
      }
      try {
        worker = new Worker(workerUrlWithBuildKey(headingWorkerUrl), { type: 'module' })
      } catch {
        setResult({ headings: [], failed: true })
        return
      }
      worker.onmessage = ({ data }: MessageEvent<SourceHeadingsWorkerResponse>) => {
        if (!worker) return
        if (!data) {
          clearTimeout(timeout)
          // Module loading has its own wider deadline below. Once ready, remark
          // work gets the original tight bound so pathological input cannot run on.
          timeout = setTimeout(fail, 2_000)
          try {
            worker.postMessage(content)
          } catch {
            fail()
          }
          return
        }
        stop()
        setResult({ headings: data, failed: false })
      }
      worker.onerror = worker.onmessageerror = fail
      // A cold worker downloads and evaluates the remark chunk before it can
      // signal ready. Give that one-time load a bounded but separate window.
      timeout = setTimeout(fail, 15_000)
    }, 180) // wait for a short typing pause

    return () => {
      clearTimeout(debounce)
      stop()
    }
  }, [content])

  return result
}

const MarkdownEditOutline = memo(function MarkdownEditOutline({ hostRef, content, editor }: {
  /** The scroll box the editor renders into. */
  hostRef: RefObject<HTMLElement | null>
  content: string
  editor: PierreEditorHandle | null
}) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const { headings, failed } = useSourceHeadings(content)
  const entries = useMemo<TocEntry[]>(() => headings.map((h, index) => ({ level: h.level, text: h.text, index })), [headings])
  const surface = useEditorSurface(hostRef)
  // A new ref object per surface, so the rail re-attaches its scroll listeners.
  const surfaceRef = useMemo(() => ({ current: surface }), [surface])
  const topLine = useTopLine(surface)
  const path = headingPathAt(headings, topLine)
  const ancestors = path.length > 2 ? path.slice(0, -1) : []
  const collapsed = ancestors.length > 0
  const visiblePath = collapsed ? path.slice(-1) : path
  const ancestorLabel = collapsed
    ? `${i18nT('components.markdownToc.contents')}: ${ancestors.map(h => h.text).join(' > ')}`
    : ''
  const active = Math.max(0, headingIndexAt(headings, topLine))
  const jump = useCallback((i: number) => {
    const h = headings[i]
    if (h) editor?.jumpToLine(h.line, undefined, 'top')
  }, [headings, editor])

  if (failed) {
    return (
      <div className="order-first flex min-h-[28px] items-center border-b border-border px-3 py-1">
        {/* No hand-off: the Markdown editor may hold unsaved edits. */}
        <ErrorNotice
          message={i18nT('components.markdownToc.outline_unavailable')}
          variant="inline"
          impact="partial"
          testId="markdown-edit-outline-error"
        />
      </div>
    )
  }
  // No Pierre surface (still loading, or the plain-textarea fallback): nothing
  // to track or jump in, so show no outline rather than a dead one.
  if (headings.length === 0 || !surface) return null
  return (
    <>
      {/* order-first: the panel mounts this after its scroll box (beside the
          rail), and the bar must sit on top of the column it shares. */}
      <nav
        aria-label={i18nT('components.markdownToc.current_section')}
        data-testid="markdown-edit-section"
        className="order-first flex items-center gap-0.5 h-[28px] px-3 shrink-0 min-w-0 overflow-hidden border-b border-border text-[11.5px] text-muted"
      >
        {collapsed && (
          <>
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <button
                  type="button"
                  className="shrink-0 bg-transparent border-none p-1 rounded cursor-pointer hover:bg-bg-hover hover:text-text"
                  aria-label={ancestorLabel}
                  title={ancestorLabel}
                >
                  <MoreHorizontal size={14} aria-hidden />
                </button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="start" className="min-w-[180px] max-w-[min(320px,calc(100vw-16px))]">
                {ancestors.map(h => (
                  <DropdownMenuItem key={h.line} onSelect={() => jump(headings.indexOf(h))} title={h.text}>
                    <span className="truncate">{h.text}</span>
                  </DropdownMenuItem>
                ))}
              </DropdownMenuContent>
            </DropdownMenu>
            <ChevronRight size={12} className="shrink-0 opacity-60" aria-hidden />
          </>
        )}
        {visiblePath.map((h, i) => (
          <span key={h.line} className="flex items-center gap-0.5 min-w-0">
            {i > 0 && <ChevronRight size={12} className="shrink-0 opacity-60" aria-hidden />}
            <button
              type="button"
              className={`truncate bg-transparent border-none px-1 py-0.5 rounded cursor-pointer hover:bg-bg-hover hover:text-text ${h === path[path.length - 1] ? 'text-text font-medium' : ''}`}
              onClick={() => jump(headings.indexOf(h))}
              title={h.text}
            >
              {h.text}
            </button>
          </span>
        ))}
      </nav>
      {entries.length <= RAIL_MAX_HEADINGS && <OutlineRail containerRef={surfaceRef} entries={entries} active={active} onJump={jump} />}
    </>
  )
})

/**
 * `MarkdownPanel`'s section navigation for whichever view is showing: the rendered
 * outline rail in Preview, the source outline in Edit (not in an edit-mode diff,
 * whose rows are not the file's lines). `containerRef` is the panel's scroll box.
 */
export function MarkdownPanelOutline({ isMarkdown, editing, diffMode, containerRef, content, editor }: {
  isMarkdown: boolean
  editing: boolean
  diffMode: boolean
  containerRef: RefObject<HTMLElement | null>
  content: string
  editor: PierreEditorHandle | null
}) {
  if (!isMarkdown) return null
  if (!editing) return <MarkdownOutlineRail containerRef={containerRef} />
  return diffMode ? null : <MarkdownEditOutline hostRef={containerRef} content={content} editor={editor} />
}

export default MarkdownEditOutline
