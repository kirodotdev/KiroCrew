import { useCallback, useContext, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { FileCode } from 'lucide-react'
import { api } from '../../api/client'
import { queryClient } from '../../api/queryClient'
import { MORE_BELOW_MASK, useScrollEdgesY } from '../../hooks/useScrollEdges'
import { i18nT } from '../../i18n/t'
import { isRelayedPane } from '../../lib/basePath'
import { sliceCodePoints } from '../../utils/codePoints'
import { pathBasename } from '../../utils/pathBasename'
import { keyboardFocused, TOUCH_REPLAY_WINDOW_MS } from '../InstantTip'
import ErrorNotice from '../ErrorNotice'
import { OverlayPortal, useCloseWhenCrewHidden } from '../overlayRoot'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../../hooks/useEscapeLayer'
import { LinkUnfurlCtx } from './contexts'
import { fetchFilePeek, filePeekFallbackWindow, filePeekQueryKey, filePeekWindow, FILE_PEEK_STALE_MS } from './filePeekRead'

/** How long a mouse rests on a file link before its peek opens: the pause the
 *  address bubble and an app's link-preview card wait, so every link pop-up
 *  means the same thing by "resting". */
export const FILE_PEEK_OPEN_MS = 300
/** How long the peek stays after the mouse leaves the link, so the pointer can
 *  cross into the panel to read it. */
export const FILE_PEEK_CLOSE_MS = 200
/** The panel's width; the frame also keeps it inside the window. */
const PANEL_W = 340
/** The longest line drawn whole, in UTF-16 units; past it the line is cut, so
 *  one minified line cannot fill the panel with its wrapped rows. The cut
 *  never falls inside a surrogate pair: a line is the file's own text, and an
 *  emoji lying across the cap would otherwise be drawn as a broken glyph. */
const LINE_CAP = 160
/** The space between the link and its panel. */
const LINK_GAP = 4
/** The margin the panel keeps from the window's edges. */
const WINDOW_EDGE = 8
/** The rendered height of one source row (`leading-[16px]`). */
const LINE_ROW_PX = 16
/** The vertical padding on one side of the lines box (`py-1.5`). */
const LINES_PAD_PX = 6
/** Source rows the lines box keeps before the footer yields space. */
const LINES_FLOOR_ROWS = 3
/** Height of the bottom fade that `MORE_BELOW_MASK` paints. */
const MORE_BELOW_FADE_PX = 20
/** The lines of a panel that has none (a failed read). One array for every
 *  render, so an effect keyed on a panel's lines runs when they change. */
const NO_LINES: string[] = []

/** The confirmed local file a link points at, with the line it references. */
export interface PeekFile { path: string; line: number; endLine?: number }

type PeekHandlers = Pick<React.DOMAttributes<HTMLAnchorElement>,
  'onPointerEnter' | 'onPointerLeave' | 'onPointerDown' | 'onFocus' | 'onBlur'>

/** Where the link sits in the window: what its panel is placed against. */
interface Placement { left: number; top: number; bottom: number }

function linkBox(el: HTMLElement): Placement {
  const r = el.getBoundingClientRect()
  return { left: r.left, top: r.top, bottom: r.bottom }
}

/** Which side of its link a panel `height` tall takes, and the room it has
 *  there: under the link when the whole panel fits, else above it when it
 *  fits there, else the roomier of the two. The caller caps the panel to
 *  `room`; where even its source-row floor does not fit, the panel stays
 *  hidden instead of drawing past the window's edge or over the link. */
function panelSide(place: Placement, height: number): { below: boolean; room: number } {
  const under = window.innerHeight - place.bottom - LINK_GAP - WINDOW_EDGE
  const over = place.top - LINK_GAP - WINDOW_EDGE
  const below = height <= under || (height > over && under >= over)
  return { below, room: Math.max(0, below ? under : over) }
}

/** Whether `el` still shows on both axes, in the window and in `scroller`
 *  when that is the element that scrolled and it holds `el`. */
function stillInView(el: HTMLElement, scroller: EventTarget | null): boolean {
  const r = el.getBoundingClientRect()
  if (r.bottom < 0 || r.top > window.innerHeight || r.right < 0 || r.left > window.innerWidth) return false
  if (!(scroller instanceof Element) || scroller === el || !scroller.contains(el)) return true
  const box = scroller.getBoundingClientRect()
  return r.bottom >= box.top && r.top <= box.bottom && r.right >= box.left && r.left <= box.right
}

/**
 * The hover peek of one file link: a read-only panel the pointer can cross
 * into. The rules are the redaction markers' (`RedactionCards.tsx`): it opens
 * after a mouse rests on the link, or at once on keyboard focus; a press
 * (mouse, touch or pen) never opens it, so a tap still goes straight to the
 * click. A peek keyboard focus opened stays while the mouse passes over and
 * away; blur, Escape, a press anywhere else, or the link scrolling out of
 * view closes it. One the
 * mouse opened keeps a short close delay so the pointer can reach the panel.
 *
 * Not `useInstantTip`: that bubble closes on mouse leave, so the pointer
 * cannot cross into it, and a focus-opened tip would close under a passing
 * mouse. The touch-replay window is the shared one, so the two cannot drift on
 * what counts as a tap.
 *
 * `enabled` false hands back inert handlers and keeps the peek closed, so the
 * caller can switch it per render without changing its hook order.
 */
function useFilePeekHover(enabled: boolean) {
  const [open, setOpen] = useState(false)
  const [place, setPlace] = useState<Placement | null>(null)
  const linkRef = useRef<HTMLAnchorElement | null>(null)
  const panelRef = useRef<HTMLDivElement | null>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  // A press focuses the link too, and on touch that focus lands only after the
  // tap ends; a focus this soon after a press must not open the peek.
  const pressedAt = useRef(-Infinity)
  // Set while keyboard focus holds the peek open; a pointer leave ignores it.
  const heldByFocus = useRef(false)
  const shown = open && enabled

  const schedule = (fn: () => void, ms: number) => {
    clearTimeout(timer.current)
    timer.current = setTimeout(fn, ms)
  }
  const close = useCallback(() => {
    clearTimeout(timer.current)
    heldByFocus.current = false
    setOpen(false)
  }, [])
  const reveal = (viaFocus: boolean) => {
    clearTimeout(timer.current)
    if (viaFocus) heldByFocus.current = true
    if (linkRef.current) setPlace(linkBox(linkRef.current))
    setOpen(true)
  }
  useEffect(() => { if (!enabled) close() }, [enabled, close])
  useEffect(() => () => clearTimeout(timer.current), [])
  // Hide the peek when the local Crew is hidden, so no listener of it is left
  // behind when the remote Crew receives key events.
  useCloseWhenCrewHidden(shown, close)
  // Escape closes the peek, answered through the Escape stack as the surface
  // opened last (a menu's priority). While focus is on the link AND a visible
  // panel is on screen the press is taken, so a drawer or Modal holding the
  // transcript stays open and the first Escape closes only the peek. A peek
  // that is open but draws nothing (its read pending, intentionally refused,
  // aborted, or too cramped to show) has nothing for an Escape to close, so
  // the press passes on to the next layer and then to the dialog or composer,
  // as it does for one opened by hover alone.
  useEscapeLayer(shown, () => {
    const panel = panelRef.current
    const taken = document.activeElement === linkRef.current
      && panel !== null
      && panel.style.visibility !== 'hidden'
    close()
    return taken ? 'take' : 'pass'
  }, ESCAPE_PRIORITY.menu)
  // Keep the panel on its link while the transcript scrolls under it, and
  // close it once the link scrolls out of view.
  useEffect(() => {
    if (!shown) return
    const track = (e: Event) => {
      const el = linkRef.current
      if (!el) return
      // A scroll inside the panel moves no link. The panel and the reader
      // scroll its capped lines; placing it again for either scroll would
      // have it scroll them again.
      if (e.target instanceof Node && panelRef.current?.contains(e.target)) return
      if (stillInView(el, e.type === 'scroll' ? e.target : null)) setPlace(linkBox(el))
      else close()
    }
    // A press outside the link and the panel ends the peek. A control that
    // keeps its press from moving focus (a pane divider) leaves a focus-held
    // peek with no blur to close it, and its drag moves the link with no
    // scroll or resize of the window to place the panel again. Heard on the
    // way down, so a handler that stops the press from bubbling cannot hide it.
    const pressedElsewhere = (e: Event) => {
      const at = e.target
      if (at instanceof Node && (linkRef.current?.contains(at) || panelRef.current?.contains(at))) return
      close()
    }
    window.addEventListener('scroll', track, true)
    window.addEventListener('resize', track)
    window.addEventListener('pointerdown', pressedElsewhere, true)
    return () => {
      window.removeEventListener('scroll', track, true)
      window.removeEventListener('resize', track)
      window.removeEventListener('pointerdown', pressedElsewhere, true)
    }
  }, [shown, close])

  const mouseLeft = (e: React.PointerEvent) => {
    if (e.pointerType === 'mouse' && !heldByFocus.current) schedule(close, FILE_PEEK_CLOSE_MS)
  }
  const handlers: PeekHandlers = enabled ? {
    onPointerEnter: (e) => { if (e.pointerType === 'mouse' && e.buttons === 0) schedule(() => reveal(false), FILE_PEEK_OPEN_MS) },
    onPointerLeave: mouseLeft,
    onPointerDown: () => { pressedAt.current = performance.now(); close() },
    // Focus counts only when the browser would ring it, as the address bubble
    // decides, so the focus a mouse click leaves on the link paints nothing.
    onFocus: (e) => {
      if (performance.now() - pressedAt.current < TOUCH_REPLAY_WINDOW_MS) return
      if (keyboardFocused(e.currentTarget)) reveal(true)
    },
    onBlur: close,
  } : {}
  const panelHandlers = {
    onPointerEnter: (e: React.PointerEvent) => { if (e.pointerType === 'mouse') clearTimeout(timer.current) },
    onPointerLeave: mouseLeft,
  }
  return { shown, place, linkRef, panelRef, handlers, panelHandlers }
}

/** The `dashboard.feature_previews.link_peeks` switch, from the shared `['kirocrewConfig']` query.
 *  Read only for a link that could peek (`wanted`), and `false` until the answer
 *  says `true`: a failed read leaves a plain link. */
function useLinkPeeksSwitch(wanted: boolean): boolean {
  const { data } = useQuery<{ dashboard?: { feature_previews?: { link_peeks?: boolean } } }, Error, boolean>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
    enabled: wanted,
    select: c => c?.dashboard?.feature_previews?.link_peeks === true,
  }, queryClient)
  return data === true
}

/**
 * The hover peek `MdAnchor` gives a link to a confirmed local file with a line
 * reference: the file's name and the reference as header, the cited lines
 * with nearby context when the usual window holds them, the referenced lines
 * tinted, the file's full path and "Click to open" as the footer. The click
 * itself is untouched.
 *
 * On unless the owner turned off `dashboard.feature_previews.link_peeks`, and off until the
 * config read has answered, so a saved off never costs a read. Also off while the message is still streaming (`LinkUnfurlCtx.live`): a link
 * whose text is still arriving is not one the reader meant to rest on. It is
 * also off in a relayed pane (`isRelayedPane()`), where the remote serves the
 * read whole so a window request would move the whole file through the hub for
 * a panel that could not be drawn; no read starts there. The read
 * (`filePeekRead.ts`) starts only once the peek is open, so a pointer
 * crossing the link costs nothing, and it is the viewer's own owner-gated,
 * redacted `/api/file-read`, asked for the lines shown and no more. A read
 * the gateway refuses, a binary file, a gateway without the window, or a
 * window that does not hold this link's citation leaves the link exactly as
 * it is today: no panel, and never a prompt. A transport rejection, a 429 or a 5xx
 * gateway failure opens the same panel frame with a passive failure notice in
 * place of lines.
 *
 * `file` null means the link gets no peek and the hook hands back inert
 * handlers. `slot` is the chat the read is made for (`?slot=`), so the gateway
 * refuses a chat that runs on a remote environment the host's copy of the file;
 * a window is cached per slot too, so a remote chat never reads a local chat's.
 * A link whose host names no chat gets no peek either: a read that names no
 * chat is one the gateway's remote-chat guard cannot refuse.
 */
export function useFilePeek(file: PeekFile | null, panelId: string, slot?: string | null): {
  /** Whether this link has a peek: the caller then wires `handlers` and `ref`. */
  active: boolean
  handlers: PeekHandlers
  /** For the anchor's `ref`: the element the pointer rests on and focus lands on. */
  ref: (el: HTMLAnchorElement | null) => void
  panel: React.ReactNode
} {
  const { live } = useContext(LinkUnfurlCtx)
  const wanted = !live && file !== null && !!slot && !isRelayedPane()
  const switchedOn = useLinkPeeksSwitch(wanted)
  const active = wanted && switchedOn
  const hover = useFilePeekHover(active)
  const range = filePeekWindow(file?.line ?? 1, file?.endLine)
  // The shared client is named on every query here: the renderer also mounts
  // outside a `QueryClientProvider` (file previews, artifact pages, specs).
  const read = useQuery({
    queryKey: filePeekQueryKey(file?.path ?? '', range, slot),
    queryFn: ({ signal }) => fetchFilePeek(file?.path ?? '', range, signal, slot),
    enabled: active && hover.shown,
    staleTime: FILE_PEEK_STALE_MS,
    retry: false,
  }, queryClient)
  const firstCited = file?.line ?? 1
  const lastCited = file?.endLine ?? firstCited
  const shared = read.data
  // The gateway keeps whole lines from the window's start until one would
  // cross its character cap, so long lines above the citation can cut the
  // shared window before it reaches the cited lines, or empty it. Such a link
  // reads once more from its own first cited line; the answer to that read
  // never asks for another.
  const missedCitation = !!shared?.truncated
    && range.start < firstCited
    && (!shared.ok || shared.start + shared.lines.length - 1 < lastCited)
  const fallbackRange = filePeekFallbackWindow(firstCited, file?.endLine)
  const fallback = useQuery({
    queryKey: filePeekQueryKey(file?.path ?? '', fallbackRange, slot),
    queryFn: ({ signal }) => fetchFilePeek(file?.path ?? '', fallbackRange, signal, slot),
    enabled: active && hover.shown && missedCitation,
    staleTime: FILE_PEEK_STALE_MS,
    retry: false,
  }, queryClient)
  const ref = (el: HTMLAnchorElement | null) => { hover.linkRef.current = el }
  if (!active || !file) return { active: false, handlers: {}, ref, panel: null }
  const chosen = missedCitation ? fallback : read
  const data = chosen.data
  const end = data ? data.start + data.lines.length - 1 : 0
  // An untruncated answer holds every cited line the file has. A truncated
  // answer renders only when its whole lines hold every cited line. The rule
  // applies to the shared window, or to the fallback read once the shared
  // window missed the citation, so any citation whose lines together fit the
  // gateway's window cap is held by one of the two. Nearby links may share one
  // read, and each checks its own citation.
  const cited = data?.ok
    && file.line >= data.start
    && file.line <= end
    && (!data.truncated || lastCited <= end)
    ? data
    : null
  // Abort is a deliberate no-result state. Errors from an attempted read stay
  // stale in react-query, so the next hover asks again.
  const failed = chosen.isError && chosen.error.name !== 'AbortError'
  const panelBody = failed
    ? { failed: true as const }
    : cited
      ? { lines: cited.lines, start: cited.start }
      : null
  return {
    active: true,
    handlers: hover.handlers,
    ref,
    panel: hover.shown && hover.place && panelBody ? (
      <FilePeekPanel
        id={panelId}
        file={file}
        {...panelBody}
        place={hover.place}
        panelRef={hover.panelRef}
        handlers={hover.panelHandlers}
      />
    ) : null,
  }
}

/**
 * The panel: header (the file's name), the lines as plain text in a `<pre>`
 * with a line gutter and the referenced line(s) tinted, footer (the full path
 * and "Click to open"). A failed read puts a passive `ErrorNotice` in the same
 * frame instead of lines. Fixed under the link, or above it when the whole
 * panel fits only there (`panelSide`), kept inside the window, portalled to
 * the overlay root so no `overflow: hidden` ancestor clips it. In a window too
 * short for the panel on either side it is capped to the roomier side's room:
 * the lines give up height first, down to three rows (fewer for a shorter
 * file), and the capped lines scroll to show the cited lines while leaving
 * the reader free to scroll them too. If the header, source-row floor and
 * footer do not all fit under that cap, the mounted panel stays hidden. The
 * path is cut at two lines, with its whole value in the element's title.
 * Plain text only, never markdown: the body is whatever the file holds. No
 * `aria-describedby` on the link and no control
 * in here: the body is content the click opens in full, not a description of
 * the link, and assistive tech already reports a link's destination from its
 * `href`.
 */
function FilePeekPanel({ id, file, lines = NO_LINES, start = 1, failed = false, place, panelRef, handlers }: {
  id: string
  file: PeekFile
  lines?: string[]
  start?: number
  failed?: boolean
  place: Placement
  panelRef: React.MutableRefObject<HTMLDivElement | null>
  handlers: Pick<React.DOMAttributes<HTMLDivElement>, 'onPointerEnter' | 'onPointerLeave'>
}) {
  // Placed against the panel's real size. The width, so a short panel near
  // the right edge stays under its link instead of moving by the full width.
  // The height, so the side is chosen by what the panel needs: usually a dozen
  // lines, or exactly a longer cited range, fewer for a short file, a notice
  // for a failed read, and its footer wraps a long path. Measured again when
  // any of those changes, when the lines themselves do (a window read again
  // after its stale time can hold as many lines that wrap differently) or
  // when the link moves, and with the cap lifted, so a
  // panel already cut to its room still reports what its content needs;
  // nothing paints between lifting the cap and restoring it. The lines are
  // fitted to the cited rows until the reader scrolls them. Their place and
  // scroll end are read before the cap is lifted, so a position the browser
  // clamped to the grown box's end is fitted again rather than mistaken for
  // the reader's scroll.
  const [size, setSize] = useState({ width: PANEL_W, height: 0 })
  const [panelClipped, setPanelClipped] = useState(false)
  const linesRef = useRef<HTMLPreElement | null>(null)
  const lastFittedScrollTop = useRef(0)
  const [attachLines, linesEdges, remeasureLines] = useScrollEdgesY<HTMLPreElement>()
  const attachLinesRef = useCallback((node: HTMLPreElement | null) => {
    if (linesRef.current !== node) lastFittedScrollTop.current = 0
    linesRef.current = node
    attachLines(node)
  }, [attachLines])
  // New file text can change the scroll height without changing the capped
  // box's border-box, which its ResizeObserver would not report.
  useEffect(() => { remeasureLines() }, [lines, remeasureLines])
  useLayoutEffect(() => {
    const el = panelRef.current
    if (!el) return
    const box = linesRef.current
    const scrollTopBeforeMeasure = box?.scrollTop ?? 0
    const scrollEndBeforeMeasure = box ? box.scrollHeight - box.clientHeight : 0
    const cap = el.style.maxHeight
    el.style.maxHeight = 'none'
    const height = el.offsetHeight
    el.style.maxHeight = cap
    const width = el.offsetWidth || size.width
    if (width !== size.width || height !== size.height) setSize({ width, height })
    // Strict > hides every representable clipped pixel; a 1px tolerance would knowingly paint one.
    setPanelClipped(el.scrollHeight > el.clientHeight)
    // A capped panel cuts its lines from the bottom. The cited lines are what
    // the reader came for, so until the reader scrolls, fit the box just far
    // enough to end a fade's height below the last cited row and no further
    // than keeps the first in view when they do not all fit. A reader's place
    // is restored after measurement instead; a browser-clamped end is fitted
    // again. Both row offsets are taken from the unscrolled position, and the
    // box is written only when it has to move: a scripted scroll fires a scroll
    // event of its own.
    const cited = box?.querySelectorAll<HTMLElement>('[data-peek-line="ref"]')
    if (!box || !cited?.length) return
    // scrollTop can be fractional while scroll metrics are integral, so allow 1px at the end.
    const browserClampedToEnd = scrollTopBeforeMeasure < lastFittedScrollTop.current
      && Math.abs(scrollTopBeforeMeasure - scrollEndBeforeMeasure) <= 1
    if (scrollTopBeforeMeasure !== lastFittedScrollTop.current && !browserClampedToEnd) {
      if (box.scrollTop !== scrollTopBeforeMeasure) box.scrollTop = scrollTopBeforeMeasure
      return
    }
    const frame = box.getBoundingClientRect()
    const first = cited[0].getBoundingClientRect().top + box.scrollTop - frame.top
    const cut = cited[cited.length - 1].getBoundingClientRect().bottom + box.scrollTop - frame.bottom
    const want = Math.max(0, Math.min(Math.ceil(cut) + MORE_BELOW_FADE_PX, Math.floor(first)))
    if (box.scrollTop !== want) box.scrollTop = want
    lastFittedScrollTop.current = box.scrollTop
  }, [place, panelRef, size, lines, failed, file.path, file.line, file.endLine])
  const side = panelSide(place, size.height)
  const last = file.endLine ?? file.line
  const gutter = String(start + lines.length - 1).length
  // The header names the file and the reference the link carries, as the
  // link's own `:line` does; the footer keeps the full path.
  const title = `${pathBasename(file.path)}:${file.line}${last !== file.line ? `-${last}` : ''}`
  return (
    <OverlayPortal>
      <div
        ref={panelRef}
        id={id}
        role="tooltip"
        data-testid="file-peek-panel"
        {...handlers}
        className="fixed z-[130] flex w-[340px] flex-col overflow-hidden rounded-lg border border-border bg-bg-elevated text-[12px] leading-[18px] text-card-fg shadow-lg"
        style={{
          visibility: panelClipped ? 'hidden' : undefined,
          maxWidth: `min(${PANEL_W}px, calc(100vw - ${2 * WINDOW_EDGE}px))`,
          maxHeight: side.room,
          left: Math.max(WINDOW_EDGE, Math.min(place.left, window.innerWidth - size.width - WINDOW_EDGE)),
          top: side.below ? place.bottom + LINK_GAP : undefined,
          bottom: side.below ? undefined : window.innerHeight - place.top + LINK_GAP,
        }}
      >
        <div className="flex shrink-0 items-center gap-1.5 border-b border-border px-2.5 py-1.5 font-medium text-text-strong">
          <FileCode size={12} className="shrink-0" aria-hidden="true" />
          <span className="min-w-0 truncate" data-testid="file-peek-title">{title}</span>
        </div>
        {failed ? (
          <div className="px-2.5 py-2">
            {/* No hand-off: the chat this panel opens from sits beside the
                file panel, whose editor buffer may hold unsaved edits
                (`MarkdownPanel`), and this renderer cannot tell whether it
                does, so the navigation could discard what the user typed. */}
            <ErrorNotice
              variant="inline"
              impact="minor"
              message={i18nT('components.markdownRenderer.file_peek_failed_to_load')}
              testId="file-peek-error"
            />
          </div>
        ) : (
          // The lines give up height first when the panel is capped, down to
          // three rows (fewer for a shorter file), and then scroll. The scroll
          // stays in this box. No scrollbar shows at rest (the 2026-10-23
          // decision), and a fade marks lines below the fold. The first scroll
          // ends a fade's height under the cited lines. If the source floor and
          // the fixed header and footer do not fit, the whole panel stays hidden.
          // A line wider than the panel wraps, keeping its whitespace, so its
          // end stays readable: an 80-column line does not fit 340px at this size.
          <pre
            ref={attachLinesRef}
            data-testid="file-peek-lines"
            className={`m-0 overflow-x-hidden overflow-y-auto overscroll-contain whitespace-pre-wrap break-all px-2.5 py-1.5 font-mono text-[11px] leading-[16px] text-text ${linesEdges.bottom ? MORE_BELOW_MASK : ''}`}
            style={{ minHeight: Math.min(lines.length, LINES_FLOOR_ROWS) * LINE_ROW_PX + 2 * LINES_PAD_PX }}
          >
            {lines.map((text, i) => {
              const n = start + i
              const hit = n >= file.line && n <= last
              return (
                <div key={n} data-peek-line={hit ? 'ref' : undefined} className={hit ? '-mx-2.5 bg-accent-subtle px-2.5' : undefined}>
                  <span className="select-none text-muted" aria-hidden="true">{`${String(n).padStart(gutter, ' ')} `}</span>
                  {text.length > LINE_CAP ? `${sliceCodePoints(text, 0, LINE_CAP)}…` : text}
                </div>
              )
            })}
          </pre>
        )}
        <div className="shrink-0 border-t border-border px-2.5 py-1.5 text-[11px] leading-4 text-muted">
          <div className="line-clamp-2 break-all font-mono" data-testid="file-peek-path" title={file.path}>{file.path}</div>
          <div className="mt-0.5">{i18nT('components.markdownRenderer.file_peek_click_to_open')}</div>
        </div>
      </div>
    </OverlayPortal>
  )
}
