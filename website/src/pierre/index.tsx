/**
 * Public entry for Pierre-rendered surfaces. Import ONLY from here (or
 * `./config` for option types) — never from `@pierre/diffs` directly — so the
 * heavy Shiki/Pierre runtime stays behind one lazy chunk and every surface
 * shares the config in `./config`.
 *
 * Each component suspends into a plain monospace `<pre>` of the raw text while
 * the chunk loads, so content is readable immediately (and test environments
 * that never resolve the chunk still render the text).
 *
 * `PierrePatch` additionally makes that plain render the FINAL one when the
 * user has turned off highlighted diffs (see `usePlainDiff`), which is why the
 * fallback component is a real surface here rather than a loading state.
 *
 * A chunk that fails to load shows its notice with Try Again where the view
 * would be (`lazyRetry`), under the plain text where the surface draws one.
 */
import { createContext, forwardRef, memo, type ComponentProps, type ComponentPropsWithoutRef, type CSSProperties, type Ref, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import type { BaseCodeOptions, FileContents, LineAnnotation, SelectedLineRange } from '@pierre/diffs'
import type { FileOptions } from '@pierre/diffs/react'
import type { PierreDiffOptions } from './config'
import type { EditorMarker, PierreEditorHandle, PierreEditorImpl as PierreEditorImplType } from './PierreEditorImpl'
import type { PierreCodeImpl as PierreCodeImplType, PierreFilePairImpl as PierreFilePairImplType, PierrePatchImpl as PierrePatchImplType } from './PierreImpl'
import { PlainCodeFallback, PlainFilePairFallback, PlainFilePairHeader } from './PlainCodeFallback'
import { isPierreFilePairWithinBudget } from './renderBudget'
import { computePairPatch } from './diffOffThread'
import { computeGatewayPatch, type GatewayDiffSource } from '../components/largeDiff/gatewayPatch'
import { countDiffStats } from '../utils/diffLineCounts'
import { PierreFarmHoldContext, WarmSwapHeldContext } from '../components/pierreStaging'
import { usePlainDiff } from '../hooks/usePlainDiff'
import { lazyRetry } from '../components/lazyRetry'
import { i18nT } from '../i18n/t'
import { useLanguageGeneration } from '../i18n/useLanguageGeneration'
import { registerModuleStateReset } from '../lib/moduleStateReset'

// No hand-off: the chat composer and the open file editors beside these views
// may hold unsaved drafts.
const VIEW_FAILURE = { layout: 'block', askAgent: false, title: () => i18nT('components.pierre.code_view_load_failed') } as const
type PatchImplProps = ComponentProps<typeof PierrePatchImplType>
const CodeImpl = lazyRetry<ComponentProps<typeof PierreCodeImplType>>(() => import('./PierreImpl').then(m => ({ default: m.PierreCodeImpl })), { ...VIEW_FAILURE, scope: 'pierre-code' })
const PatchImpl = lazyRetry<PatchImplProps>(() => import('./PierreImpl').then(m => ({ default: m.PierrePatchImpl })), { ...VIEW_FAILURE, scope: 'pierre-patch' })
const FilePairImpl = lazyRetry<ComponentProps<typeof PierreFilePairImplType>>(() => import('./PierreImpl').then(m => ({ default: m.PierreFilePairImpl })), { ...VIEW_FAILURE, scope: 'pierre-file-pair' })
// The opted-in oversized pair renders its worker-computed patch through the
// SAME hunk renderer as chat patches (PierrePatchImpl): the patch arrives
// ready, so main-thread cost is parse + hunk render, proportional to changed
// lines, never file size. Only the header slots differ, passed as props.
const PairPatchImpl = lazyRetry<PatchImplProps>(() => import('./PierreImpl').then(m => ({ default: m.PierrePatchImpl })), { ...VIEW_FAILURE, scope: 'pierre-pair-patch' })
// The component lazyRetry returns is a function component, which React 18
// hands no `ref`, so the editor's handle travels as `handleRef`.
type EditorImplProps = ComponentPropsWithoutRef<typeof PierreEditorImplType> & { handleRef: Ref<PierreEditorHandle> }
const EditorImpl = lazyRetry<EditorImplProps>(async () => {
  const { PierreEditorImpl } = await import('./PierreEditorImpl')
  return { default: function PierreEditorWithHandle({ handleRef, ...props }: EditorImplProps) { return <PierreEditorImpl ref={handleRef} {...props} /> } }
}, { ...VIEW_FAILURE, title: () => i18nT('components.pierre.editor_load_failed'), scope: 'pierre-editor' })

/** Identity of the pair a line-by-line request was made for — referential, so
 *  a prop change (new file objects) invalidates the request. */
interface PairIdentity {
  oldFile: FileContents | null
  newFile: FileContents | null
}

export type { EditorMarker, PierreEditorHandle }

/** A one-shot line-reveal request: `nonce` distinguishes repeat clicks on the
 *  same `file.py:447` chip, which would otherwise be `===` and re-fire nothing. */
export interface RevealTarget {
  line: number
  endLine?: number
  nonce: number
}

/* All public wrappers are memoized: a heavy file renders thousands of shadow
   DOM rows, so an unrelated ancestor re-render (sidebar toggle, chat
   keystroke) must stop here. Call sites keep `file`/`options` referentially
   stable via useMemo, so the bailout actually holds. */
export const PierreEditor = memo(forwardRef<PierreEditorHandle, {
  file: FileContents
  /** Markdown fence tag, resolved to a safe highlight language in the impl. */
  langHint?: string
  options?: BaseCodeOptions
  onChange: (contents: string) => void
  onSave?: () => void
  markers?: EditorMarker[]
  onCursorChange?: (line: number, column: number) => void
  /** Live-diff editing: baseline contents to diff against while editing
   *  (`null` = new file). `undefined` renders the plain editor. */
  diffBase?: string | null
  /** Split vs unified layout for the live-diff surface. */
  diffSplit?: boolean
  /** Show unchanged regions in the live-diff surface instead of folding them. */
  diffExpandUnchanged?: boolean
  /** Live-diff editing only: whether the live diff was dropped for being
   *  over the inline budget (see `PierreEditorImpl`). */
  onLiveDiffDegraded?: (degraded: boolean) => void
  /** A `.md` file: spreadsheet cells pasted in become a GFM table. */
  tablePaste?: boolean
  className?: string
}>(function PierreEditor(props, ref) {
  // The lazy views below render translated notices; repaint them on a language switch.
  useLanguageGeneration()
  // The caller's `className` is the editor's sizing contract (a chat block
  // caps it at 480px), so it must bound every render path: the plain
  // fallback shown while the chunk loads as much as the Virtualizer after.
  return <EditorImpl handleRef={ref} loading={<PlainCodeFallback text={props.file.contents} className={props.className} />} {...props} />
}))


/** A surface under this height is still Pierre's pre-highlight empty shell,
 *  not painted content: one rendered line inside body padding exceeds it. */
const WARM_PAINT_MIN_PX = 24
/** Fail-safe for a surface that never crosses the threshold. At this deadline
 *  a hold whose fallback is itself tiny (an empty file, a one-row stub) swaps,
 *  so nothing wedges on a fallback that shows nothing either. A hold whose
 *  fallback is readable text keeps it: revealing an impl that has still not
 *  painted would trade that text for Pierre's empty shell, which is a code
 *  block with a label and a blank body. Such a hold releases on the impl's
 *  first rows, or on the plain text the pool hands the surface once its own
 *  request watchdog gives up on the worker; past the deadline it drops the
 *  pending cue, because the wait is no longer a short highlight pass. */
const WARM_SWAP_DEADLINE_MS = 2500

/** Painted height of surfaces that completed a swap this page load, keyed
 *  on content identity. A virtualized row unmounts whenever it leaves the
 *  mounted window, and per-instance state dies with it -- so every remount
 *  re-ran the fallback-then-swap cycle, pulsing the row's height (plain
 *  fallback vs painted impl differ by hundreds of px on a big diff).
 *  Rendering the impl DIRECTLY on remount is NOT the answer: the impl is
 *  ~zero height until its highlight worker answers, so the row collapses
 *  to nothing and springs back -- a worse pulse, visible as the surface
 *  "reloading" in place. Instead a remount of a known surface keeps the
 *  fallback visible inside a box floored at the LAST PAINTED HEIGHT, so
 *  the re-highlight happens behind a layout that does not move, and the
 *  swap lands at (approximately) the height already reserved.
 *  Bounded: cleared wholesale past a cap rather than LRU-tracked -- keys
 *  are content hashes of surfaces the reader actually saw this session. */
const warmSwapHeights = new Map<string, number>()
/** Test seam: no painted height remembered, as at load. */
function __resetWarmSwapHeightsForTests(): void {
  warmSwapHeights.clear()
}
registerModuleStateReset(__resetWarmSwapHeightsForTests)
const WARM_SWAP_DONE_CAP = 2000

/** Cheap stable id for swap memory: length-anchored FNV-1a over a prefix.
 *  Collisions only re-skip a fallback for an already-warm worker: benign. */
function warmKeyOf(text: string): string {
  let h = 0x811c9dc5
  const n = Math.min(text.length, 512)
  for (let i = 0; i < n; i++) {
    h ^= text.charCodeAt(i)
    h = Math.imul(h, 0x01000193)
  }
  return `${text.length}:${(h >>> 0).toString(36)}`
}

/** Whether the nearest WarmSwap has revealed its children. `true` outside any
 *  WarmSwap, so a bare surface keeps its ordinary loading fallback. */
const WarmSwapRevealedContext = createContext(true)

/** The impl's stand-in under a WarmSwap, while its chunk loads or after it
 *  failed to load. While the WarmSwap still shows its own fallback it is
 *  nothing: a second copy of the text would duplicate content for transcript
 *  search and its height would look like a paint. Once revealed — by paint or
 *  by the deadline fail-safe — the fallback is real, so a chunk that outlives
 *  the deadline shows plain text, not blank. */
function StagedFallback({ fallback }: { fallback: React.ReactNode }) {
  const revealed = useContext(WarmSwapRevealedContext)
  return <>{revealed ? fallback : null}</>
}

/**
 * Keeps a readable fallback ON SCREEN while the Pierre impl mounts and its
 * async highlight runs, swapping only once the impl has real painted height.
 *
 * Every impl behind this module renders ~zero height until the highlight
 * worker answers. That window used to hide off-screen; viewport-gated staging
 * moved Pierre mounts to where the reader is looking, so the window became a
 * visible collapse: a code block shrank to its border line, an expanded file
 * diff showed only its title row — and the row was measured at that collapsed
 * height, which is a scroll jump when the real height lands. The impl mounts
 * invisibly (absolute, zero footprint) so its chunk load, worker round-trip,
 * and paint all happen while the fallback holds the layout.
 *
 * The measurement is taken on an in-flow wrapper INSIDE that invisible box,
 * never on the box itself. The box is pinned to the wrapper's four edges, so
 * it is exactly as tall as the fallback beside it, and `scrollHeight` never
 * reads below an element's own height: measured there, the fallback's own
 * height would pass for a paint the moment the impl mounts, and the surface
 * would collapse to Pierre's empty container until the highlight pool answers.
 * The inner wrapper has no height but the impl's, so it reads 0 until Pierre
 * has applied rows (or a failed pool has handed the surface plain text), and
 * the deadline below is what releases a surface whose fallback is too small to
 * be worth holding (see `WARM_SWAP_DEADLINE_MS`).
 *
 * `header` is a row the caller wants ABOVE the revealed content — it renders
 * outside the measured wrapper, and only once the hold has released. Inside
 * the wrapper its own height would pass for painted content and release the
 * hold before a single row exists; before release the caller's fallback
 * already carries the same row, so showing it early would double it.
 *
 * While the hold lasts, the fallback is rendered under `WarmSwapHeldContext`
 * (`true` unless the caller passes `heldHint={false}`), and a fallback that
 * has a header row carries the one-line "Highlighting code…" cue at that row's end
 * (`PlainFallbackHeader`): the plain fallback is readable but uncoloured, and
 * for the seconds a slow highlight pool takes, uncoloured text reads as a
 * deliberate display mode rather than as a load in progress (#13937). The cue
 * exists for exactly as long as the hold does — gone the moment `painted`
 * flips true, whether on the first rows, on the plain text a failed pool hands
 * the surface, or on the deadline fail-safe; a hold the deadline keeps for
 * its readable text drops the cue at the deadline too. It lives in a row that exists in
 * both states (the fallback's header while held, Pierre's own header with its
 * metadata in the same place once painted), so it costs the hold no height and
 * sits outside the measured wrapper. A hold whose fallback has no header row
 * shows no cue at all: an in-flow line of its own would grow the box and
 * shrink it back on the paint, and an overlay was ruled out (#13937), so the
 * ruling's "no change to the hold's geometry" leaves those surfaces silent by
 * design. A caller whose fallback already carries a pending cue of its own
 * passes `heldHint={false}`, so one hold never shows two.
 */
function WarmSwap({ fallback, header, heldHint = true, children, warmKey, onVisible }: {
  fallback: React.ReactNode
  header?: React.ReactNode
  heldHint?: boolean
  children: React.ReactNode
  warmKey?: string
  onVisible?: () => void
}) {
  const implRef = useRef<HTMLDivElement | null>(null)
  // The hold's outer box. While held, the impl sits in an absolute box out of
  // its flow, so this box is as tall as the fallback on screen (or the frozen
  // known height, which is only ever recorded above the paint threshold).
  const holdRef = useRef<HTMLDivElement | null>(null)
  const [painted, setPainted] = useState(false)
  // The deadline passed with readable fallback text still on screen and the
  // impl still unpainted: keep the text, drop the pending cue.
  const [overdue, setOverdue] = useState(false)
  // Measure-farm render: the fallback IS the measured geometry -- mounting the
  // impl invisibly would burn main thread for a surface that is never shown.
  const farm = useContext(PierreFarmHoldContext)
  // Height floor for a KNOWN surface's warm-up (see warmSwapHeights).
  const knownH = warmKey !== undefined ? warmSwapHeights.get(warmKey) : undefined
  useEffect(() => {
    if (farm || painted) return
    // The impl's own in-flow height (see the note above): 0 until it paints.
    const el = implRef.current
    if (!el || typeof ResizeObserver === 'undefined') {
      setPainted(true)
      return
    }
    // Record the surface's real painted height for future remounts. The
    // wrapper is the impl's own, so scrollHeight is the impl height.
    const release = (h: number) => {
      if (warmKey !== undefined) {
        if (warmSwapHeights.size >= WARM_SWAP_DONE_CAP && !warmSwapHeights.has(warmKey)) warmSwapHeights.clear()
        warmSwapHeights.set(warmKey, h)
      }
      setPainted(true)
    }
    // No synchronous read here: this effect runs in the commit that mounts the
    // row, and a `scrollHeight` read there forces style and layout of the whole
    // new block in the middle of it. A new observer delivers once on its own,
    // after the browser's layout and before paint, where the read is free.
    const ro = new ResizeObserver(() => {
      const h = el.scrollHeight
      if (h > WARM_PAINT_MIN_PX) {
        ro.disconnect()
        release(h)
      }
    })
    ro.observe(el)
    const deadline = setTimeout(() => {
      const h = el.scrollHeight
      if (h > WARM_PAINT_MIN_PX) {
        ro.disconnect()
        release(h)
        return
      }
      const fallbackH = holdRef.current ? holdRef.current.scrollHeight : 0
      if (fallbackH > WARM_PAINT_MIN_PX) {
        // Revealing now would blank readable text; the observer stays armed.
        setOverdue(true)
        return
      }
      setPainted(true)
    }, WARM_SWAP_DEADLINE_MS)
    return () => {
      ro.disconnect()
      clearTimeout(deadline)
    }
  }, [painted, farm, warmKey])
  useEffect(() => {
    if (painted) onVisible?.()
  }, [onVisible, painted])
  if (farm) return <>{fallback}</>
  return (
    <div
      ref={holdRef}
      className={painted ? undefined : 'relative'}
      // While warming, FREEZE the box at the height this surface painted at
      // last time (exact, overflow clipped): neither the fallback's own
      // height nor the impl's pre-paint collapse can move the layout.
      // Released once painted, so a genuine height change (width flip,
      // side-by-side toggle) still settles to the impl's own height.
      style={!painted && knownH !== undefined ? { height: knownH, overflow: 'hidden' } : undefined}
    >
      {painted && header}
      <div
        className={painted ? undefined : 'absolute inset-0 overflow-hidden invisible'}
        aria-hidden={painted ? undefined : true}
      >
        {/* The measured element: in flow, so it is as tall as the impl and
            nothing else -- the pinned box around it is as tall as the
            fallback, which is not a paint. */}
        <div ref={implRef}>
          <WarmSwapRevealedContext.Provider value={painted}>{children}</WarmSwapRevealedContext.Provider>
        </div>
      </div>
      {!painted && <WarmSwapHeldContext.Provider value={heldHint && !overdue}>{fallback}</WarmSwapHeldContext.Provider>}
    </div>
  )
}

export const PierreCode = memo(function PierreCode({ file, options, className, langHint, scrollClassName, lineAnnotations, selectedLines, renderAnnotation, renderGutterUtility }: {
  file: FileContents
  /** Accepts Pierre's full `FileOptions` surface (interaction callbacks like
   *  `enableLineSelection` / `onLineSelected` / `enableGutterUtility`
   *  included) — the impl merges it over the shared code-view defaults. */
  options?: FileOptions<unknown>
  className?: string
  /** Markdown fence tag, resolved to a safe highlight language in the impl. */
  langHint?: string
  /** Set for whole-file surfaces: Pierre takes over the scroll container and
   *  renders a window of rows instead of one per line. The caller's own box
   *  must then NOT scroll. */
  scrollClassName?: string
  /** Line-pinned annotation rows, rendered by Pierre inside its own surface
   *  (virtualization-correct). Payload type is the caller's; `renderAnnotation`
   *  narrows it back. Dashboard stylesheets do NOT reach Pierre's shadow DOM,
   *  so render-prop content must style itself inline (theme custom properties
   *  DO inherit through the boundary). */
  lineAnnotations?: LineAnnotation<unknown>[]
  /** Controlled line selection: set it (null clears) and Pierre shows exactly
   *  this range; leave it undefined and Pierre keeps its own. */
  selectedLines?: SelectedLineRange | null
  renderAnnotation?: (annotation: LineAnnotation<unknown>) => React.ReactNode
  /** Hover gutter slot (e.g. a comment button). Same inline-style rule as
   *  `renderAnnotation`. */
  renderGutterUtility?: (getHoveredLine: () => { lineNumber: number } | undefined) => React.ReactNode
}) {
  useLanguageGeneration()
  // Whole-file surfaces own their scroll container and cannot be wrapped in
  // an invisible measurement box, so they retain a direct loading fallback.
  // A failed load shows the notice alone: that absolute scroller would cover it.
  if (scrollClassName) {
    return (
      <CodeImpl loading={<div className={scrollClassName}><PlainCodeFallback text={file.contents} /></div>} file={file} options={options} className={className} langHint={langHint} scrollClassName={scrollClassName} lineAnnotations={lineAnnotations} selectedLines={selectedLines} renderAnnotation={renderAnnotation} renderGutterUtility={renderGutterUtility} />
    )
  }
  // WarmSwap owns the visible fallback while it stages; StagedFallback keeps
  // the hidden impl from duplicating that text, then supplies its own once the
  // surface is revealed so a slow or failed chunk never shows blank.
  const fallback = <PlainCodeFallback text={file.contents} />
  const staged = <StagedFallback fallback={fallback} />
  return (
    <WarmSwap warmKey={warmKeyOf(file.contents)} fallback={fallback}>
      <CodeImpl loading={staged} keepOnFailure={staged} file={file} options={options} className={className} langHint={langHint} lineAnnotations={lineAnnotations} selectedLines={selectedLines} renderAnnotation={renderAnnotation} renderGutterUtility={renderGutterUtility} />
    </WarmSwap>
  )
})

export const PierrePatch = memo(function PierrePatch({ patch, options, className, renderHeaderMetadata, onVisible }: {
  patch: string
  options?: PierreDiffOptions
  className?: string
  /** Injected into the FIRST file header's metadata slot (patch-level
   *  controls). Only rendered when the file header is enabled. */
  renderHeaderMetadata?: () => React.ReactNode
  /** Called after WarmSwap reveals the real implementation. Never called in
   *  plain-diff mode, which has no swap. */
  onVisible?: () => void
}) {
  useLanguageGeneration()
  // Plain-diff preference (Settings → Display): render the raw patch text and
  // never request the Pierre chunk at all. This is the seam for EVERY unified-
  // patch surface — chat fences, tool-call cards, tool input, PR file diffs —
  // so one preference covers all of them instead of each call site opting in.
  //
  // Not requesting the chunk is the point rather than a side effect: loading it
  // is what pulls in Pierre + Shiki, and the first surface inside it that wants
  // colour is what builds the highlight worker pool (`highlightWorkerPool` in
  // ./PierreImpl). So plain mode on a patch surface costs a `<pre>` and nothing
  // else — no chunk, no pool, no workers.
  //
  // `PierreFilePair` below honours the same preference but cannot take this
  // route: it is handed two file bodies and no patch, so there is nothing to
  // print raw and the diff still has to be computed inside the chunk. It drops
  // the colour and the workers instead — see `PierreFilePairImpl`.
  const [plain] = usePlainDiff()
  // The fallback carries no header actions: the caller's cluster can be three
  // buttons, and a diff-added row of three is barred (`max-two-buttons-per-row`).
  // Pierre's own header carries them, exactly as on main.
  if (plain) return <PlainCodeFallback text={patch} className={className} />
  const fallback = <PlainCodeFallback text={patch} />
  const staged = <StagedFallback fallback={fallback} />
  return (
    <WarmSwap warmKey={warmKeyOf(patch)} fallback={fallback} onVisible={onVisible}>
      <PatchImpl loading={staged} keepOnFailure={staged} patch={patch} options={options} className={className} renderHeaderMetadata={renderHeaderMetadata} />
    </WarmSwap>
  )
})

export const PierreFilePair = memo(function PierreFilePair({ oldFile, newFile, options, className, fallbackText, fallbackClassName, fallbackContentStyle, onVisible, renderHeaderMetadata, renderHeaderPrefix, renderHeaderFilenameSuffix, titleClickable, autoLineByLine, gatewayDiff }: {
  oldFile: FileContents | null
  newFile: FileContents | null
  options?: PierreDiffOptions
  className?: string
  /** Optional caller-specific warm/Suspense fallback text and bounds. */
  fallbackText?: string
  fallbackClassName?: string
  /** Light-DOM sizing for the plain oversized fallback. Pierre's `unsafeCSS`
   *  styles its shadow root and cannot reach that fallback. */
  fallbackContentStyle?: CSSProperties
  /** Called after WarmSwap reveals the real implementation. */
  onVisible?: () => void
  /** Injected into the file header's metadata slot. Also rendered while
   *  `options.collapsed` is set, where the header IS the whole surface. */
  renderHeaderMetadata?: () => React.ReactNode
  /** Injected before the change icon and filename in the header. */
  renderHeaderPrefix?: () => React.ReactNode
  /** Injected directly after the filename in the header. */
  renderHeaderFilenameSuffix?: () => React.ReactNode
  /** The caller opens the file when the header's filename is clicked. Pierre's
   *  own header takes that cue from the caller's `unsafeCSS`; the light-DOM
   *  header rows this component draws for the oversized pair (its fallback and
   *  its opted-in state) cannot, so they take it from here. */
  titleClickable?: boolean
  /** Start an over-budget pair's diff without the click. Off by default:
   *  transcript surfaces must not compute unopened pairs (#13430), so each
   *  caller turns it on for an opened, visible pair. */
  autoLineByLine?: boolean
  /** The file the pair is the gateway's diff of. Set: an over-budget pair is
   *  computed by the gateway (`computeGatewayPatch`) and falls back to the
   *  browser worker only when the gateway has no patch to give. Set it only
   *  when the two texts are exactly what the gateway reads for that base. */
  gatewayDiff?: GatewayDiffSource
}) {
  useLanguageGeneration()
  const withinBudget = isPierreFilePairWithinBudget(oldFile, newFile)
  const [plain] = usePlainDiff()
  // Opt-in state machine for the oversized path: idle → computing → ready
  // (or error → back to idle with a notice). The diff itself runs in a Web
  // Worker (`diffOffThread.ts`), so the click never freezes the renderer —
  // the plain fallback stays interactive with a cancellable "computing" strip
  // until the patch arrives, then the hunk-based patch path renders it.
  const [request, setRequest] = useState<
    | { pair: PairIdentity; status: 'computing' }
    | { pair: PairIdentity; status: 'ready'; patch: string }
    | { pair: PairIdentity; status: 'error' }
    | null
  >(null)
  // The opted-in patch surface draws the BODY only; this component keeps the
  // header (see the ready branch below). Memoized on `options`, because Pierre
  // re-initialises its view when its options change identity.
  const patchOptions = useMemo<PierreDiffOptions>(() => ({ ...options, disableFileHeader: true }), [options])
  const abortRef = useRef<AbortController | null>(null)
  // Primitives, so a caller's fresh `gatewayDiff` object each render does not
  // restart the compute.
  const gatewayPath = gatewayDiff?.path
  const gatewayBase = gatewayDiff?.base
  const gatewaySlot = gatewayDiff?.slot
  /** The pair auto mode is done with: cancelled, ready or failed. It never
   *  restarts that one, so Cancel sticks and an error waits for the retry. */
  const [autoDone, setAutoDone] = useState<PairIdentity | null>(null)
  const pairMatches = request != null && request.pair.oldFile === oldFile && request.pair.newFile === newFile
  const active = pairMatches ? request : null
  // Exact ± counts for the header row, which Pierre's header used to carry.
  const readyPatch = active?.status === 'ready' ? active.patch : null
  const readyStats = useMemo(() => (readyPatch == null ? undefined : countDiffStats(readyPatch)), [readyPatch])
  useEffect(() => () => abortRef.current?.abort(), [])
  const startLineByLineDiff = useCallback(() => {
    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller
    const pair: PairIdentity = { oldFile, newFile }
    setRequest({ pair, status: 'computing' })
    const browser = () => computePairPatch(oldFile, newFile, controller.signal)
    const compute = gatewayPath
      ? computeGatewayPatch({ path: gatewayPath, base: gatewayBase, slot: gatewaySlot }, (newFile ?? oldFile)?.name ?? '', controller.signal)
        .catch((err: unknown) => {
          if (err instanceof DOMException && err.name === 'AbortError') throw err
          return browser()
        })
      : browser()
    compute.then(
      patch => {
        setAutoDone(pair)
        setRequest(prev => (prev?.pair === pair ? { pair, status: 'ready', patch } : prev))
      },
      (err: unknown) => {
        if (err instanceof DOMException && err.name === 'AbortError') return
        setAutoDone(pair)
        setRequest(prev => (prev?.pair === pair ? { pair, status: 'error' } : prev))
      },
    )
  }, [oldFile, newFile, gatewayPath, gatewayBase, gatewaySlot])
  const cancelLineByLineDiff = () => {
    abortRef.current?.abort()
    setAutoDone({ oldFile, newFile })
    setRequest(null)
  }
  const autoEligible = autoLineByLine === true && !withinBudget && options?.collapsed !== true
    && !(autoDone?.oldFile === oldFile && autoDone.newFile === newFile)
  useEffect(() => {
    if (!autoEligible) return
    startLineByLineDiff()
    return () => {
      // Settling lands here too; aborting a finished compute is a no-op. A
      // cleanup with no setup after it (prop off, collapse) must not leave a
      // computing strip whose work was aborted.
      abortRef.current?.abort()
      setRequest(prev => (prev?.status === 'computing' && prev.pair.oldFile === oldFile && prev.pair.newFile === newFile ? null : prev))
    }
  }, [autoEligible, startLineByLineDiff, oldFile, newFile])
  // Before the effect has run, an auto pair already reads as computing, so
  // the first paint never shows the idle button.
  const lineByLineState = active?.status === 'computing' || (autoEligible && active == null)
    ? 'computing'
    : active?.status === 'error' ? 'error' : 'idle'
  const plainFilePairFallback = (
    <PlainFilePairFallback
      oldFile={oldFile}
      newFile={newFile}
      options={options}
      className={className}
      contentStyle={fallbackContentStyle}
      renderHeaderMetadata={renderHeaderMetadata}
      renderHeaderPrefix={renderHeaderPrefix}
      renderHeaderFilenameSuffix={renderHeaderFilenameSuffix}
      titleClickable={titleClickable}
      onShowLineByLineDiff={startLineByLineDiff}
      lineByLineState={lineByLineState}
      onCancelLineByLineDiff={cancelLineByLineDiff}
    />
  )
  if (!withinBudget && active?.status !== 'ready') return plainFilePairFallback

  if (!withinBudget && active?.status === 'ready') {
    // The caller's expand/collapse control lives in the header slots, and
    // Pierre's own header exists only while its renderer has a highlight
    // result to draw: `FileDiff.render` applies no header when
    // `DiffHunksRenderer.renderDiff` returns nothing, which with a worker pool
    // is every render until that pool's generation has initialised (its first
    // generation, and each recovery after a failure — including one after the
    // diff first painted), and `PierrePatchImpl` renders header-less plain text
    // outright while it has no generation at all or the patch will not parse.
    // Plain-diff mode prints the patch raw, with no header either. A slot in
    // a header that is not there is a control the reader cannot reach, and a
    // light-DOM mount of that slot proves nothing about the shadow header it
    // is meant to project into — so the header is not Pierre's to draw here.
    // The surface keeps the row the fallback was already showing, the same
    // component before and after the swap, and Pierre draws the body beneath
    // it (`patchOptions` disables its file header). One header in every
    // state, by construction rather than by detection. Only the body moves.
    const header = options?.disableFileHeader === false
      ? (
        <PlainFilePairHeader
          filename={(newFile ?? oldFile)?.name ?? ''}
          titleClickable={titleClickable}
          stats={readyStats}
          renderHeaderPrefix={renderHeaderPrefix}
          renderHeaderFilenameSuffix={renderHeaderFilenameSuffix}
          renderHeaderMetadata={renderHeaderMetadata}
        />
      )
      : null
    // Plain-diff mode drops colour everywhere; the computed patch printed raw
    // keeps the ± markers, matching what the preference means on every other
    // patch surface (and preserving PatchImpl's colour-is-on invariant).
    if (plain) {
      return (
        <>
          {header}
          <PlainCodeFallback text={active.patch} className={className} />
        </>
      )
    }
    // The impl renders ~zero height until the highlight worker answers, so the
    // plain view must hold the layout until real paint (same WarmSwap contract
    // as every other Pierre surface) — otherwise the card visibly collapses
    // and re-expands on swap. The held fallback keeps the "computing" strip:
    // the work is not done until the diff is on screen.
    const holdFallback = (
      <PlainFilePairFallback
        oldFile={oldFile}
        newFile={newFile}
        options={options}
        className={className}
        contentStyle={fallbackContentStyle}
        renderHeaderMetadata={renderHeaderMetadata}
        renderHeaderPrefix={renderHeaderPrefix}
        renderHeaderFilenameSuffix={renderHeaderFilenameSuffix}
        titleClickable={titleClickable}
        onShowLineByLineDiff={startLineByLineDiff}
        lineByLineState="computing"
        onCancelLineByLineDiff={cancelLineByLineDiff}
      />
    )
    // A collapsed pair is header-only (~32px) — under the paint threshold by
    // design — so it must not warm-swap or it would sit on the fallback until
    // the deadline (same rule as the within-budget branch below). The header
    // row is the whole surface while the chunk loads.
    if (options?.collapsed) {
      return (
        <>
          {header}
          <PairPatchImpl patch={active.patch} options={patchOptions} className={className} />
        </>
      )
    }
    // The impl's loading stand-in INSIDE the hold must be nothing (lazyRetry's
    // default): WarmSwap measures the impl's own wrapper, and a visible
    // fallback there would pass for a paint. With nothing the wrapper stays at
    // zero height through the chunk load and the pre-highlight mount, so the
    // held plain view owns the layout until the diff truly paints. The header
    // goes to the hold as `header`, NOT as a child, for the same reason:
    // inside the wrapper its own height would satisfy the paint measurement
    // and release the hold before a single row exists. No held hint either:
    // the fallback's "computing" strip above is already this hold's pending
    // cue. A failed load keeps the computed patch as plain text.
    return (
      <WarmSwap fallback={holdFallback} header={header} heldHint={false} onVisible={onVisible}>
        <PairPatchImpl keepOnFailure={<PlainCodeFallback text={active.patch} className={className} />} patch={active.patch} options={patchOptions} className={className} />
      </WarmSwap>
    )
  }

  const fallbackNode = (
    <PlainFilePairFallback
      oldFile={oldFile}
      newFile={newFile}
      options={options}
      geometry="pierre-swap"
      text={fallbackText}
      className={fallbackClassName}
      renderHeaderMetadata={renderHeaderMetadata}
      renderHeaderPrefix={renderHeaderPrefix}
      renderHeaderFilenameSuffix={renderHeaderFilenameSuffix}
    />
  )
  // Collapsed pairs render outside WarmSwap, where StagedFallback is always
  // revealed and is the fallback itself.
  const staged = <StagedFallback fallback={fallbackNode} />
  const impl = (
    <FilePairImpl
      loading={staged}
      keepOnFailure={staged}
      oldFile={oldFile}
      newFile={newFile}
      options={options}
      className={className}
      fallbackClassName={fallbackClassName}
      fallbackContentStyle={fallbackContentStyle}
      renderHeaderMetadata={renderHeaderMetadata}
      renderHeaderPrefix={renderHeaderPrefix}
      renderHeaderFilenameSuffix={renderHeaderFilenameSuffix}
    />
  )

  // A collapsed pair renders ONLY its header (~32px) — under the paint
  // threshold by design — so it must not warm-swap or it would sit on the
  // fallback until the deadline. Expanded pairs get the same treatment as
  // Patch: readable text holds the layout until the diff paints. The hold's
  // pending cue rides in the fallback's header row (none when the caller
  // disabled the header), and not in plain-diff mode, where the impl drops
  // the colour and nothing is being highlighted.
  if (options?.collapsed) return impl
  return (
    <WarmSwap
      warmKey={warmKeyOf((newFile ?? oldFile)?.contents ?? '')}
      fallback={fallbackNode}
      heldHint={!plain}
      onVisible={onVisible}
    >
      {impl}
    </WarmSwap>
  )
})

export type { BaseCodeOptions, PierreDiffOptions, FileContents, GatewayDiffSource }
