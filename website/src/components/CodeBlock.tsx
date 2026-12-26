import { memo, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useState, useRef, type CSSProperties } from 'react'
import { Copy, Check, MessageSquare, MessageSquarePlus, WrapText } from 'lucide-react'
import type { LineAnnotation, SelectedLineRange } from '@pierre/diffs'
import { copyCode } from '../utils/clipboard'
import { PierreCode } from '../pierre'
import { HOVER_NONE_ACTIONS_ROW_CLS, HOVER_NONE_ACTION_BTN_CLS } from '../utils/touchActions'
import { useStagedMount, VIEWPORT_PRELOAD_MARGIN_PX } from './pierreStaging'
import { useNearViewport } from '../hooks/useNearViewport'
import { useScrollEdges } from '../hooks/useScrollEdges'
import { offscreenKeyOf, useOffscreenSkip } from './offscreenSkip'
import { CodeCommentContext, holdCodeBlock, holdCodeChip, type CodeLineAnnotationMeta } from './codeComments'
import { useCodeBlockWrap } from './codeBlockProse'
import ErrorNotice from './ErrorNotice'

import { i18nT } from '../i18n/t'
import { useLanguageGeneration } from '../i18n/useLanguageGeneration'
import { holdVisibleCodeText } from '../utils/visibleText'
import { codeShadowRoots, watchText } from '../utils/pierreShadow'

/** Module constant so the options reference is stable across renders — Pierre
 *  diffs options/files by reference first (same pattern as CMD_CODE_OPTIONS in
 *  ToolDetails.tsx; the `file` object below is memoized for the same reason). */
const PROSE_CODE_OPTIONS = { overflow: 'wrap' } as const

/** A wrapped block never scrolls sideways, but Pierre still reserves its
 *  scrollbar height (6 px) under the last line, an empty strip. Pierre's sheet
 *  is in a shadow root, and this custom property is the one input that crosses
 *  the boundary: it sets that reserved height. */
const WRAPPED_SURFACE_STYLE = { '--diffs-scrollbar-gutter-override': '0px' } as CSSProperties

/** Where the sticky header stops: under the chat transcript's title row and
 *  pinned prompt (`--mc-transcript-top-inset`, which usePinnedPrompt writes on
 *  this header itself), else the top of its scroller. */
const STICKY_HEADER_STYLE: CSSProperties = { top: 'var(--mc-transcript-top-inset, 0px)' }

/** The nearest ancestor that scrolls vertically, or null for the page itself. */
function verticalScroller(el: HTMLElement): HTMLElement | null {
  for (let p = el.parentElement; p; p = p.parentElement) {
    const y = getComputedStyle(p).overflowY
    // `hidden` too: sticky uses that box as its scrollport, as the inset reset
    // in chat-transcript.css does.
    if (y === 'auto' || y === 'scroll' || y === 'overlay' || y === 'hidden') return p
  }
  return null
}

/** Whether the block is taller than the part of its scroller the header can
 *  stick in: the scroller's height less the transcript's top inset and less
 *  its bottom padding (the strip the floating composer covers), and in the
 *  top-down layout less its top padding too (the composer dock). Only then does
 *  the header need to stick: a block that fits shows its header and its last
 *  line together, and a sticky header on it only slides down over its code
 *  while it scrolls past the stop line.
 *
 *  The inset (the title row plus the pinned prompt) changes while the
 *  transcript scrolls. usePinnedPrompt publishes it on the scroller as
 *  `data-transcript-top-inset`, an attribute no selector reads, and writes
 *  `--mc-transcript-top-inset` only on the headers marked
 *  `data-transcript-sticky-header`: a custom property on the scroller is
 *  inherited by every row, and each write restyled all of them mid-scroll.
 *  So this marks the header, and gives it the current value, only when the
 *  block's own scroller is the transcript (`.chat-container`). A block inside
 *  a scroll box nested in a row (a capped card body, a sideways table) sticks
 *  to that box's top: its header is not marked and the property stays unset.
 *
 *  A box that clips only for a while stops being the scroller when it opens:
 *  SmoothResize's wrapper around a streaming block turns `overflow: visible`
 *  when the fence closes, and a Reveal drops `overflow-hidden` once it has
 *  slid open. So while the scroller is not the transcript, a change to its
 *  `style` or `class` looks for the scroller again.
 *  shortcut: a box that starts clipping after the block mounted (a Reveal
 *  closing) is not seen, so its header keeps the transcript's line for that
 *  animation; watch every ancestor if such a box ever stays clipped. */
function useTallerThanView(rootRef: React.RefObject<HTMLElement | null>, headerRef: React.RefObject<HTMLElement | null>): boolean {
  const [tall, setTall] = useState(false)
  const [rescan, setRescan] = useState(0)
  useLayoutEffect(() => {
    const el = rootRef.current
    if (!el) return
    const scroller = verticalScroller(el)
    const transcript = scroller?.classList.contains('chat-container') ? scroller : null
    const header = headerRef.current
    const marked = transcript && header ? header : null
    if (marked && transcript) {
      marked.setAttribute('data-transcript-sticky-header', '')
      const value = transcript.dataset.transcriptTopInset
      if (value) marked.style.setProperty('--mc-transcript-top-inset', value)
    }
    const measure = () => {
      const inset = transcript ? parseFloat(transcript.dataset.transcriptTopInset ?? '') || 0 : 0
      // Top-down (TranscriptScrollShell marks the scroller): the composer dock
      // is the scroller's top padding and the inset counts from inside it, so
      // that padding comes off the view as well. The bottom layout's top
      // padding stays inside the view, as it always was.
      const head = transcript?.hasAttribute('data-live-edge-at-top') ? parseFloat(getComputedStyle(transcript).paddingTop) || 0 : 0
      const floor = scroller ? parseFloat(getComputedStyle(scroller).paddingBottom) || 0 : 0
      const view = (scroller ? scroller.clientHeight : window.innerHeight) - head - inset - floor
      setTall(el.getBoundingClientRect().height > view)
    }
    // The first measurement comes from the observer's first delivery, after
    // the browser's own layout: a read here forced style and layout of the
    // whole new row inside the commit that mounted it.
    const ro = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure)
    if (!ro) measure()
    ro?.observe(el)
    // A scroller's resize reaches the observer; only the page itself needs the
    // window's resize event.
    const onWindow = !scroller || !ro
    if (scroller) ro?.observe(scroller)
    if (onWindow) window.addEventListener('resize', measure)
    // The inset (pinned prompt expanding) and the bottom padding (composer
    // height) change on the scroller without resizing it.
    const onMutation = () => {
      if (!transcript && verticalScroller(el) !== scroller) setRescan(n => n + 1)
      else measure()
    }
    const mo = scroller && typeof MutationObserver !== 'undefined' ? new MutationObserver(onMutation) : null
    if (scroller) mo?.observe(scroller, { attributes: true, attributeFilter: transcript ? ['style', 'data-transcript-top-inset', 'data-live-edge-at-top'] : ['style', 'class'] })
    return () => {
      if (onWindow) window.removeEventListener('resize', measure)
      ro?.disconnect()
      mo?.disconnect()
      marked?.removeAttribute('data-transcript-sticky-header')
      marked?.style.removeProperty('--mc-transcript-top-inset')
    }
  }, [rootRef, headerRef, rescan])
  return tall
}

/** The element that scrolls the code sideways: Pierre's `[data-code]` box once
 *  the highlighter has drawn, else the plain `<pre>` standing in for it (this
 *  block's own, or Pierre's fallback). */
function codeScroller(root: HTMLElement): HTMLElement | null {
  const drawn = codeShadowRoots(root)[0]?.querySelector<HTMLElement>('[data-code]')
  return drawn ?? root.querySelector<HTMLElement>('pre.pierre-plain')
}

/** Whether code continues past the block's right edge, for the `edge-fade-x`
 *  cue: the dashboard paints no scrollbar at rest, so a clipped line would
 *  read as ending there. The scroller is not an element this component
 *  renders: it is the stand-in `<pre>` until the highlight lands, then a box
 *  in Pierre's shadow root, which Pierre fills after its host mounts. So it is
 *  looked up again each time `watchText` reports a change, and re-attached
 *  when it is a new element. `wrapped` and `code` remeasure on changes that
 *  move the scroll width without resizing the box or adding nodes. */
function useCodeFadeRight(rootRef: React.RefObject<HTMLElement | null>, wrapped: boolean, code: string): boolean {
  const [attach, edges, remeasure] = useScrollEdges<HTMLElement>()
  useEffect(() => {
    const root = rootRef.current
    if (!root) return
    let scroller: HTMLElement | null = null
    const sync = () => {
      const next = codeScroller(root)
      if (next === scroller) remeasure()
      else { scroller = next; attach(next) }
    }
    sync()
    const stop = watchText(root, sync)
    return () => { stop(); attach(null) }
  }, [rootRef, attach, remeasure])
  // Only on a CHANGE of `wrapped` or `code`: at mount the observer `attach`
  // creates delivers the first measurement after layout, and a read here would
  // force layout of the new block inside the commit that mounts it.
  const measuredFor = useRef({ wrapped, code })
  useEffect(() => {
    if (measuredFor.current.wrapped === wrapped && measuredFor.current.code === code) return
    measuredFor.current = { wrapped, code }
    remeasure()
  }, [wrapped, code, remeasure])
  return edges.right
}

/** The header's right-hand row: the copy button plus any caller-supplied
 *  actions (e.g. Run in terminal). The Wrap toggle sits in the header's
 *  left group beside the language label. */
function CodeBlockActions(
  {
    headerActions,
    copied,
    onCopy,
  }: {
    headerActions?: React.ReactNode
    copied: boolean
    onCopy: () => void
  },
) {
  return (
    <div className={`flex items-center gap-1 opacity-0 group-hover/code:opacity-100 group-focus-within/code:opacity-100 transition-opacity ${HOVER_NONE_ACTIONS_ROW_CLS}`}>
      {headerActions}
      <button
        type="button"
        className="p-1 rounded text-muted hover:text-text hover:bg-bg-hover cursor-pointer"
        onClick={onCopy}
        title={copied ? i18nT('components.codeBlock.copied') : i18nT('components.codeBlock.copy')}
        aria-label={copied ? i18nT('components.codeBlock.copied') : i18nT('components.codeBlock.copy')}
      >
        {copied ? <Check size={13} /> : <Copy size={13} />}
      </button>
    </div>
  )
}

/* Styling note for the gutter button and annotation chips: they render inside
 * Pierre's shadow DOM (the library portals render-prop content into its rows),
 * where the dashboard's stylesheets — Tailwind included — do not apply. They
 * must therefore style themselves INLINE. Theme CUSTOM PROPERTIES do inherit
 * through the shadow boundary, so colors ride `var(--accent)` etc. with
 * literal fallbacks. */
const chipBaseStyle: React.CSSProperties = {
  display: 'inline-flex',
  alignItems: 'center',
  gap: 4,
  borderRadius: 9999,
  padding: '1px 8px',
  margin: '2px 0',
  fontSize: 12,
  lineHeight: '16px',
  fontFamily: 'inherit',
  cursor: 'pointer',
}

/** A code thread's count chip. It registers itself as the thread's live
 *  anchor, so the popover tracks it on scroll and can find it from the
 *  sidebar (it sits in Pierre's shadow DOM, out of `querySelector`'s reach). */
function ThreadChip(
  { meta, active, onActivate }: { meta: CodeLineAnnotationMeta; active: boolean; onActivate: (id: string) => void },
) {
  // Filled while unread or selected (the page's active thread, which stays
  // set after its popover closes), outline once read — mirrors the prose
  // overlay's bubble language. The label names which of the two filled it,
  // so the fill never has to be guessed.
  const filled = meta.unread || active
  const label = meta.unread
    ? i18nT('components.codeBlock.comment_thread_unread', { count: meta.count })
    : active
      ? i18nT('components.codeBlock.comment_thread_selected', { count: meta.count })
      : i18nT('components.codeBlock.comment_thread', { count: meta.count })
  const ref = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    const el = ref.current
    return el ? holdCodeChip(meta.id, el) : undefined
  }, [meta.id])
  return (
    <button
      ref={ref}
      type="button"
      // CommentThreadPopover's click-away skips this marker (read through
      // the composed path), so re-clicking the open thread's chip keeps
      // the popover and its unsent reply.
      data-mc-code-chip=""
      aria-label={label}
      title={label}
      style={{
        ...chipBaseStyle,
        border: '1px solid var(--accent, #5a8cff)',
        background: filled ? 'var(--accent, #5a8cff)' : 'transparent',
        color: filled ? 'var(--accent-fg, #fff)' : 'var(--accent, #5a8cff)',
      }}
      onClick={() => onActivate(meta.id)}
    >
      <MessageSquare size={12} aria-hidden="true" />
      {meta.count}
    </button>
  )
}

/** The lines a gutter press comments on: the selected range when the hovered
 *  line is inside it, else the hovered line alone. */
function commentRange(hovered: number, selected: SelectedLineRange | null): { start: number; end: number } {
  if (!selected) return { start: hovered, end: hovered }
  const lo = Math.min(selected.start, selected.end)
  const hi = Math.max(selected.start, selected.end)
  return hovered >= lo && hovered <= hi ? { start: lo, end: hi } : { start: hovered, end: hovered }
}

const gutterLabel = (r: { start: number; end: number } | null) => (r && r.start !== r.end
  ? i18nT('components.codeBlock.comment_on_lines', { start: r.start, end: r.end })
  : i18nT('components.codeBlock.add_comment'))

/** GitHub-model gutter button: hovering a line shows it; clicking comments on
 *  {@link commentRange}. Pierre moves ONE button between rows, so its label is
 *  re-read on every pointer entry and focus, and names the range it acts on. */
function GutterButton(
  { getHoveredLine, selectedRef, onComment }: {
    getHoveredLine: () => { lineNumber: number } | undefined
    selectedRef: React.MutableRefObject<SelectedLineRange | null>
    onComment: (range: { start: number; end: number }, x: number, y: number) => void
  },
) {
  const rangeNow = () => {
    const hovered = getHoveredLine()?.lineNumber
    return hovered == null ? null : commentRange(hovered, selectedRef.current)
  }
  const [label, setLabel] = useState(() => gutterLabel(rangeNow()))
  const refresh = () => setLabel(gutterLabel(rangeNow()))
  // Pierre's line selection listens for `pointerdown` on its `<pre>`, inside
  // the shadow root the button is slotted into, so it sees a press on the
  // button before React does. With a range selected, that press would start a
  // NEW one-line selection and drop the range it means to comment on, so a
  // native listener stops it first. With nothing selected the press passes
  // through: a drag that starts on the button is how a range is picked.
  const keepSelectionOnPress = useCallback((el: HTMLButtonElement | null) => {
    el?.addEventListener('pointerdown', e => { if (selectedRef.current) e.stopPropagation() })
  }, [selectedRef])
  return (
    <button
      type="button"
      ref={keepSelectionOnPress}
      aria-label={label}
      title={label}
      onPointerEnter={refresh}
      onPointerMove={refresh}
      onFocus={refresh}
      style={{
        display: 'inline-flex',
        alignItems: 'center',
        justifyContent: 'center',
        width: 18,
        height: 18,
        border: 'none',
        borderRadius: 4,
        background: 'var(--accent, #5a8cff)',
        color: 'var(--accent-fg, #fff)',
        cursor: 'pointer',
        padding: 0,
        // Pierre's own utility button sits at z-index 4 over the line-number
        // column; without it the number span takes the click.
        position: 'relative',
        zIndex: 4,
        // Pierre's own button offset: it hangs past the number column's
        // right edge instead of covering the digits, so a drag that picks a
        // range can still start on the hovered line's number (Pierre ignores
        // a press on the utility itself).
        marginRight: 'calc(-1lh + 1ch)',
      }}
      onClick={e => {
        const r = rangeNow()
        if (r) onComment(r, e.clientX, e.clientY)
      }}
    >
      <MessageSquarePlus size={13} aria-hidden="true" />
    </button>
  )
}

export const CodeBlock = memo(function CodeBlock(
  { code, lang, complete, headerActions, sourceStartLine, sourceEndLine, 'data-sourcepos': sourcepos }: {
    code: string; lang?: string; complete: boolean; headerActions?: React.ReactNode
    /** 1-based line (in the enclosing markdown source) of this block's FIRST
     *  CONTENT line — the block assembler's `startLine`. Only set where the
     *  renderer runs with source positions (artifact pages); combined with a
     *  mounted `CodeCommentContext` it enables line-anchored commenting. */
    sourceStartLine?: number
    /** The block assembler's `endLine`, set beside `sourceStartLine`. */
    sourceEndLine?: number
    /** A fence the block assembler leaves to react-markdown has no `sourceStartLine`;
     *  its block-relative `data-sourcepos` (rehypeSourcepos) places it instead. */
    'data-sourcepos'?: string
  },
) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const [copied, setCopied] = useState(false)
  // Await and check the result -- copyCode resolves false on the legacy
  // execCommand fallback reporting failure and never rejects, so the boolean is
  // the only failure signal. Flipping to the "Copied" tick unconditionally
  // would confirm a copy that never happened; mirrors the established pattern
  // in TailnetMobileCard.
  const copy = async () => {
    if ((await copyCode(code)) === false) return
    setCopied(true)
    setTimeout(() => setCopied(false), 1500)
  }
  // The chat's one wrap choice, shared with the code editor in Edit & resend.
  const { isWrapped, toggle: toggleWrap, saveFailed: wrapSaveFailed, dismissSaveFailed: dismissWrapSaveFailed } = useCodeBlockWrap(lang)
  // Stable file identity per (code, lang): Pierre diffs options/files by
  // reference first, so a fresh object every render would force re-renders.
  const file = useMemo(() => ({ name: `snippet.${lang || 'txt'}`, contents: code }), [code, lang])
  // Pierre HIGHLIGHTING is staged; the block itself is not. Mounting Pierre
  // costs ~90ms of main thread per block and a turn commits 4-5 at once —
  // measured on a real transcript: 21 long tasks (worst 441ms) in 12s of
  // scrolling, which is the reader's "scrolling卡顿". The stand-in below is the
  // REAL text at Pierre's exact metrics (not an empty bar), so a queued block
  // is readable immediately and the release restyles without moving layout.
  // The earlier attempt to stage whole blocks starved on scroll churn (every
  // remount re-queued); the latchKey makes admission one-way per content, so
  // only the FIRST mount pays the queue and remounts render instantly.
  // Viewport-gated: a block far from the viewport never even queues — the
  // burst the queue spreads out is the mount-everything commit, and most of
  // those blocks are off-screen. It joins the queue ~600px before the reader
  // reaches it, so the highlight usually lands before the block is seen.
  const nearRef = useRef<HTMLDivElement | null>(null)
  const near = useNearViewport(nearRef, `${VIEWPORT_PRELOAD_MARGIN_PX}px 0px`)
  // Off screen, a finished block whose laid-out size is known is skipped by
  // the browser's style and layout until it nears the viewport (offscreenSkip).
  const offscreenKey = useMemo(
    () => (complete ? offscreenKeyOf(`cb:${lang ?? ''}:${isWrapped ? 'wrap' : ''}`, code) : undefined),
    [complete, lang, isWrapped, code],
  )
  const { ref: offscreenRef, style: offscreenStyle } = useOffscreenSkip(offscreenKey)
  const setRoot = useCallback((el: HTMLDivElement | null) => {
    nearRef.current = el
    offscreenRef(el)
  }, [offscreenRef])
  const highlighted = useStagedMount(!complete, `cb\u0000${lang ?? ''}\u0000${code.length}\u0000${code.slice(0, 40)}`, !near)
  // Right edge only: a left fade would fade the line-number gutter.
  const fadeRight = useCodeFadeRight(nearRef, isWrapped, code)
  const headerRef = useRef<HTMLDivElement>(null)
  const stickHeader = useTallerThanView(nearRef, headerRef)

  // ── Line-anchored commenting (artifact pages only) ───────────────────────
  // Selection capture and highlight painting for prose live in light DOM and
  // cannot reach Pierre's shadow-DOM rows, so code commenting rides Pierre's
  // own primitives instead: line selection + the gutter utility to CREATE,
  // `lineAnnotations` to SHOW. Inert (context null / no sourcepos) everywhere
  // but the artifact detail surface.
  const ctx = useContext(CodeCommentContext)
  // Bundle the narrowed values once: closures below capture `commenting.ctx`
  // (already non-null) instead of re-narrowing `ctx` through TS closure rules.
  const commenting = ctx != null && sourceStartLine != null && complete
    ? { ctx, blockStartLine: sourceStartLine }
    : null
  // The selection is CONTROLLED (Pierre's `selectedLines`) so a posted comment
  // can clear it. The ref mirrors the state: the gutter button's native
  // pointerdown listener and its click handler both read it, and neither may
  // see a stale render's value.
  const [selected, setSelected] = useState<SelectedLineRange | null>(null)
  const selectedRef = useRef<SelectedLineRange | null>(null)
  const select = useCallback((r: SelectedLineRange | null) => { selectedRef.current = r; setSelected(r) }, [])
  // A comment just posted on this block: drop the range it was made on, or
  // its shading would read as that comment's highlight. A range picked since
  // (a different one) is the reader's next pick and stays.
  const posted = ctx && sourceStartLine != null && ctx.postedFor?.blockStartLine === sourceStartLine
    ? ctx.postedFor
    : null
  const postedSeq = posted?.seq ?? null
  useEffect(() => {
    const cur = selectedRef.current
    if (!posted || !cur) return
    if (Math.min(cur.start, cur.end) === posted.start && Math.max(cur.start, cur.end) === posted.end) select(null)
    // eslint-disable-next-line react-hooks/exhaustive-deps -- fires once per post (seq)
  }, [postedSeq, select])
  const annotations = useMemo<LineAnnotation<unknown>[] | undefined>(() => {
    if (!commenting) return undefined
    const metas = commenting.ctx.annotationsFor(commenting.blockStartLine)
    if (metas.length === 0) return undefined
    return metas.map(m => ({ lineNumber: m.line, metadata: m }))
    // eslint-disable-next-line react-hooks/exhaustive-deps -- commenting is derived per-render from ctx/sourceStartLine/complete
  }, [ctx, sourceStartLine, complete])
  // Prose tags keep their soft-wrap; commenting adds the interaction options
  // on top. Without commenting the stable module constant is passed as-is.
  const codeOptions = useMemo(
    () => commenting
      ? { ...(isWrapped ? PROSE_CODE_OPTIONS : {}), enableLineSelection: true, onLineSelectionChange: select, onLineSelected: select, enableGutterUtility: true }
      : isWrapped ? PROSE_CODE_OPTIONS : undefined,
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only the boolean presence matters
    [commenting != null, isWrapped],
  )
  const renderGutter = commenting
    ? (getHoveredLine: () => { lineNumber: number } | undefined) => (
      <GutterButton
        getHoveredLine={getHoveredLine}
        selectedRef={selectedRef}
        onComment={({ start, end }, x, y) => commenting.ctx.onCommentRange({ blockStartLine: commenting.blockStartLine, start, end, x, y })}
      />
    )
    : undefined
  const renderAnnotation = commenting
    ? (a: LineAnnotation<unknown>) => {
      const m = a.metadata as CodeLineAnnotationMeta
      return <ThreadChip meta={m} active={commenting.ctx.activeId === m.id} onActivate={commenting.ctx.onActivate} />
    }
    : undefined
  // A reader of the block's visible text (utils/visibleText) gets exactly this
  // code: the highlighter draws it in a shadow root, with line numbers and buttons
  // around it, none of which is the code.
  useEffect(() => {
    const el = nearRef.current
    return el ? holdVisibleCodeText(el, code) : undefined
  }, [code])
  // Each routed thread's fallback anchor is this block, so a sidebar click on
  // a thread whose chip is not mounted yet still scrolls here.
  useEffect(() => {
    const el = nearRef.current
    if (!el || !annotations) return
    const releases = annotations.map(a => holdCodeBlock((a.metadata as CodeLineAnnotationMeta).id, el))
    return () => releases.forEach(r => r())
  }, [annotations])

  return (
    // 'code-block' is a stable theming hook — see website/docs/theming-contract.md
    // `overflow-clip`, not `overflow-hidden`: clip rounds the corners without
    // making the block a scroll container, so the sticky header below sticks to
    // the page's scroller instead of to this box.
    // `data-source-lines`: the fence's own source lines, opening to closing, which
    // a copy of a preview selection as Markdown reads (markdownPanelSourcePos.ts),
    // as it reads `data-sourcepos` on a fence without them.
    // `pb-7` with the code body's `-mb-7`: the block keeps its height, but its
    // content box, which bounds how far the sticky header can slide, ends one
    // code line plus its bottom padding (28px) short of the bottom edge. So the
    // sticky header of a tall block leaves with it before it reaches the last
    // line.
    // In chat the line follows the message font size, and so does this reserve
    // (styles/message-font-size.css).
    <div ref={setRoot} style={offscreenStyle} dir="ltr" data-source-lines={sourceStartLine != null && sourceEndLine != null ? `${sourceStartLine - 1}-${sourceEndLine}` : undefined} data-sourcepos={sourcepos} className="code-block group/code rounded-xl border border-border bg-bg-elevated overflow-clip pb-7 has-[>.pierre-surface:focus-visible]:outline-2 has-[>.pierre-surface:focus-visible]:outline-solid has-[>.pierre-surface:focus-visible]:outline-accent has-[>.pierre-surface:focus-visible]:outline-offset-[-2px]">
      {/* Sticky on a block taller than its view (useTallerThanView), so the
          header stays in view while any part of a long block is on screen. A
          shorter block's header scrolls with it and never covers its code.
          In a chat transcript it stops under the title row and the
          pinned prompt (`--mc-transcript-top-inset`, written on this header
          by usePinnedPrompt);
          elsewhere at the top of its scroller. z-[1] over the code body's own
          stacking context, and under the transcript's top overlay. */}
      <div ref={headerRef} className={`${stickHeader ? 'sticky' : 'relative'} z-[1] bg-bg-elevated flex items-center justify-between px-3 py-1`} style={stickHeader ? STICKY_HEADER_STYLE : undefined}>
        <div className="flex items-center gap-1.5 min-w-0">
          <span data-code-lang={lang} className="text-muted text-[13px] font-mono">{lang || i18nT('components.codeBlock.code_label')}</span>
          <button
            type="button"
            data-testid="code-block-wrap-toggle"
            className={`p-1 rounded cursor-pointer transition-colors opacity-0 group-hover/code:opacity-100 group-focus-within/code:opacity-100 ${HOVER_NONE_ACTION_BTN_CLS} ${
              isWrapped ? 'text-text bg-bg-hover' : 'text-muted hover:text-text hover:bg-bg-hover'
            }`}
            onClick={toggleWrap}
            title={isWrapped ? i18nT('components.codeBlock.unwrap') : i18nT('components.codeBlock.wrap')}
            aria-label={i18nT('components.codeBlock.wrap')}
            aria-pressed={isWrapped}
          >
            <WrapText size={13} />
          </button>
        </div>
        <CodeBlockActions
          headerActions={headerActions}
          copied={copied}
          onCopy={copy}
        />
      </div>
      {/* No hand-off: code blocks render inside hosts holding unsaved drafts they
          cannot identify (the editable preview, the job dialog, the chat
          composer), so navigating to the chat could discard what was typed.
          Dismissable, as the table notice is. */}
      {wrapSaveFailed && (
        <ErrorNotice variant="inline" className="px-3 pb-1" message={i18nT('components.codeBlock.wrap_not_saved')} onDismiss={dismissWrapSaveFailed} />
      )}
      {/* tabIndex=0 + role/label: a horizontally-scrollable region must be keyboard
          focusable so keyboard-only users can scroll it (axe scrollable-region-focusable).
          The region role is a labelled landmark, so the tabIndex here is intentional.
          A prose block no longer scrolls horizontally, but it keeps the focus stop:
          conditioning tabIndex on the tag would move keyboard behavior with content
          type, and a focusable non-scrolling region is harmless. */}
      {/* eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex */}
      <div /* focus-cue-ok: the ring is drawn on the .code-block card above, via has-[>.pierre-surface:focus-visible]. */ className="pierre-surface relative z-0 -mb-7 outline-hidden" style={isWrapped ? WRAPPED_SURFACE_STYLE : undefined} tabIndex={0} role="region" aria-label={lang ? i18nT('components.codeBlock.code_region', { lang }) : i18nT('components.codeBlock.code_label')}>
        {/* The fade sits on this inner box, not on the focusable region: a
            mask hides everything outside its box, the focus ring included. */}
        <div data-fade-right={fadeRight ? 'true' : undefined} className="edge-fade-x">
        {complete && highlighted ? (
          <PierreCode
            file={file}
            langHint={lang}
            options={codeOptions}
            lineAnnotations={annotations}
            selectedLines={commenting ? selected : undefined}
            renderAnnotation={renderAnnotation}
            renderGutterUtility={renderGutter}
          />
        ) : (
          /* `pierre-plain` is what makes the swap a restyle instead of a reflow.
             The utilities here LOSE to `.msg-content pre` (two selectors beat one
             class), which imposes 10px vertical padding and a 4px margin -- and
             the existing `.code-block>pre` reset misses this element because it
             sits inside `.pierre-surface`, not directly under the block. Measured
             in a browser: 4px of padding surplus plus 8px of unreset margin made
             every code block 12px taller than the Pierre surface it stands in
             for, so a row with three of them dropped 36px the moment its chunks
             resolved, moving a reader scrolling above it. This stand-in is the
             real code text -- a queued block is readable, never a bare bar.
             Prose tags wrap here too (mirrors PlainFilePairFallback's wraps
             branch), so the stand-in and the highlighted surface agree on line
             count and the swap stays a restyle in the prose case as well. */
          <pre className={`pierre-plain ${isWrapped ? 'whitespace-pre-wrap break-words' : 'overflow-x-auto'} px-3 py-2 m-0`}><code className="text-[13px] font-mono leading-5">{code}</code></pre>
        )}
        </div>
        {!complete && <div className="px-3 pb-2 text-muted text-[12px] italic animate-pulse">{i18nT('components.codeBlock.generating')}</div>}
      </div>
    </div>
  )
})
