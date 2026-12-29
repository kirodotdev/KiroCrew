import { Suspense, lazy, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Loader2 } from 'lucide-react'
import type { ExcalidrawImperativeAPI } from '@excalidraw/excalidraw/types'
import type { AppState as ExcalidrawAppState } from '@excalidraw/excalidraw/types'
import type * as ExcalidrawModuleType from '@excalidraw/excalidraw'
import { safeGetItem, safeSetItem } from '../utils/safeStorage'
import { Dialog, DialogContent, DialogTitle } from './ui/dialog'
import ErrorBoundary from './ErrorBoundary'
import ErrorNotice from './ErrorNotice'
import { Checkbox } from './ui'
import { i18nT } from '../i18n/t'
import { usePaneOnline } from '../lib/offlineReading'
import { offlineProps } from '../utils/offline'
import { useLanguage } from '../i18n/LanguageProvider'
import { withBase } from '@/lib/basePath'
import { registerModuleStateReset } from '../lib/moduleStateReset'

/**
 * Sketch pad: an Excalidraw whiteboard in a modal, opened from the composer's
 * pencil button. "Insert" exports the scene as a PNG (what a human reads) plus
 * the .excalidraw JSON sidecar (what an agent reads — element geometry and
 * labels beat pixels) and hands both to the composer's regular attachment
 * pipeline, so server-side validation, resizing, and attachment chips are all
 * reused unchanged.
 *
 * Excalidraw is ~1MB, so the component AND its stylesheet load lazily on first
 * open; the main bundle carries only this wrapper. The last scene is kept in a
 * ref for the lifetime of the composer, so reopening the dialog restores the
 * previous drawing instead of a blank canvas.
 */

/** The loaded Excalidraw module, captured when the lazy chunk resolves. The
 *  persistence path needs `serializeAsJSON`/`restore` — the LIBRARY's own
 *  round-trip — because a raw `JSON.stringify(getAppState())` snapshot is
 *  fragile: live appState holds non-JSON-safe fields (collaborators is a Map)
 *  and its schema shifts across Excalidraw versions, and a scene that fails
 *  to restore would crash the mount with no way to clear the storage from
 *  the UI. `restore()` exists precisely to normalize scenes of any vintage. */
let excalidrawModule: typeof ExcalidrawModuleType | null = null

/** Fetch the Excalidraw chunk (module + stylesheet), at most once in flight.
 *  Shared by the lazy boundary and by the prefetch the placement gate kicks
 *  off, so both paths run the asset-path assignment first — an import that
 *  reached the module without it would leave the fonts pointed at the CDN for
 *  the rest of the page's life — and so a prefetch already running is JOINED
 *  rather than raced.
 *
 *  A FAILED load is deliberately not cached here: the next `makeLazyExcalidraw`
 *  call (one per open, see the component) re-enters this function, and a
 *  memoized rejection would replay the failure forever. */
let loadInFlight: Promise<typeof ExcalidrawModuleType> | null = null
/** Test seam: the Excalidraw chunk is not loaded yet, as at load. */
function __resetExcalidrawLoadForTests(): void {
  excalidrawModule = null
  loadInFlight = null
}
registerModuleStateReset(__resetExcalidrawLoadForTests)

function loadExcalidraw(): Promise<typeof ExcalidrawModuleType> {
  if (loadInFlight) return loadInFlight
  // MUST be set before the module executes: Excalidraw's font machinery
  // resolves its lazily-loaded canvas fonts against this base, and without it
  // falls back to a third-party CDN (esm.sh) — which an air-gapped dashboard
  // can't reach and a private one shouldn't. The path is emitted into the
  // built dist (and served in dev) by vite.config's excalidrawFontsPlugin.
  ;(window as { EXCALIDRAW_ASSET_PATH?: string }).EXCALIDRAW_ASSET_PATH = withBase('/vendor/ex/')
  loadInFlight = Promise.all([
    import('@excalidraw/excalidraw'),
    // Vite splits the stylesheet into the same lazy chunk group; Excalidraw
    // renders unstyled without it.
    import('@excalidraw/excalidraw/index.css'),
  ]).then(([mod]) => {
    excalidrawModule = mod
    return mod
  }).catch((err: unknown) => {
    loadInFlight = null
    throw err
  })
  return loadInFlight
}

/** Build the lazy boundary component. NOT a module-level `lazy(...)`: React
 *  stores the factory's outcome on the lazy object itself, a REJECTION
 *  included, so a single shared component would replay an offline first open
 *  forever no matter how the boundary below it is keyed. The component mints a
 *  fresh one per open, so reopening re-runs this factory, re-enters
 *  `loadExcalidraw()` and re-issues the `import()`. Whether a request then goes
 *  out is the browser's call: Chromium keeps a failed module fetch in its
 *  module map for the page's life (whatwg/html#6768), so there the re-issued
 *  import rejects again without touching the network and a reload is still the
 *  way back. On the happy path this costs nothing — `loadExcalidraw()` hands
 *  back the already settled promise, so the new lazy resolves in a microtask
 *  without a refetch. */
function makeLazyExcalidraw() {
  return lazy(() => loadExcalidraw().then(mod => ({ default: mod.Excalidraw })))
}

/** Languages Excalidraw ships translations for, keyed loosely by our tags.
 *  Anything unmapped falls back to English inside Excalidraw itself. */
const EXCALIDRAW_LANG: Record<string, string> = {
  'zh-CN': 'zh-CN',
  de: 'de-DE',
  es: 'es-ES',
  fr: 'fr-FR',
  hi: 'hi-IN',
  it: 'it-IT',
  ja: 'ja-JP',
  ko: 'ko-KR',
  pt: 'pt-PT',
  ru: 'ru-RU',
}

/** An image to annotate: the pad opens with it as a locked background. */
export interface SketchBackground {
  dataURL: string
  mimeType: string
  width: number
  height: number
}

interface SketchDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  /** Receives the exported files on insert: PNG + .excalidraw source for a
   *  sketch; for an annotation one PNG, plus whether the person ticked
   *  "Attach original too". */
  onInsert: (files: File[], annotation?: { keepOriginal: boolean }) => void
  /** Focused when the dialog closes — the launcher row unmounts with the menu,
   *  so Radix's default restore target is `body`. */
  returnFocusRef?: React.RefObject<HTMLElement | null>
  /** Annotate this image instead of sketching on a blank canvas. The scene is
   *  then the image plus what is drawn on it, and lives only for this open:
   *  it never replaces the free sketch kept in localStorage. */
  background?: SketchBackground | null
  /** The image to annotate could not be read: the pad says so instead of
   *  opening on a blank canvas. */
  backgroundFailed?: boolean
  /** The image to annotate is still being read: the dialog opens on a
   *  loading state, and the pad appears once `background` arrives. */
  backgroundLoading?: boolean
}

/** The background image's file id in the annotation scene. */
const BACKGROUND_FILE_ID = 'annotate-background'

/** Whether a canvas element is the image being annotated. */
const isBackground = (e: { type: string; fileId?: unknown }) => e.type === 'image' && e.fileId === BACKGROUND_FILE_ID

/** The annotation scene's starting point: the image, locked so a stray drag
 *  cannot move or delete it, at its own pixel size so the export is the image
 *  at full resolution. */
function annotationScene(mod: typeof ExcalidrawModuleType, bg: SketchBackground) {
  const fileId = BACKGROUND_FILE_ID as never
  return {
    elements: mod.convertToExcalidrawElements([
      { type: 'image', fileId, x: 0, y: 0, width: bg.width, height: bg.height, locked: true },
    ]),
    files: { [BACKGROUND_FILE_ID]: { id: fileId, dataURL: bg.dataURL as never, mimeType: bg.mimeType as never, created: Date.now() } },
    scrollToContent: true,
  }
}

/** Where the last scene survives a reload or session switch — the drawing
 *  peer of `chatDrafts.ts`'s text-draft persistence. One key for the whole
 *  dashboard: split panes share it, last write wins, matching how a single
 *  physical sketch pad would behave. */
const SCENE_STORAGE_KEY = 'mc-sketch-scene'
/** Scenes with embedded images can outgrow localStorage's quota; past this
 *  size the scene stays in memory only rather than risking a quota throw. */
const SCENE_PERSIST_MAX_CHARS = 1_500_000

type StoredScene = {
  elements: readonly unknown[]
  appState: Record<string, unknown>
  files: unknown
}

/** Read the persisted scene THROUGH the library's `restore()`, which
 *  normalizes scenes of any vintage (including ones written by an older
 *  Excalidraw). A scene that fails to restore is dropped from storage right
 *  here — never handed to the mount, where a throw would leave the pad
 *  permanently broken for this browser profile (Suspense catches lazy
 *  loading, not render errors). Callable only once the lazy module is in;
 *  before that there is nothing to render a scene with anyway. */
function readStoredScene(): StoredScene | null {
  try {
    const raw = safeGetItem(SCENE_STORAGE_KEY)
    if (!raw || !excalidrawModule) return null
    const parsed = JSON.parse(raw)
    const restored = excalidrawModule.restore(parsed, null, null)
    if (!restored.elements.length) return null
    return {
      elements: restored.elements,
      appState: restored.appState as unknown as Record<string, unknown>,
      files: restored.files,
    }
  } catch {
    try {
      localStorage.removeItem(SCENE_STORAGE_KEY)
    } catch {
      // Storage unavailable — nothing to drop.
    }
    return null
  }
}

/** The pad's load-failure fallback. Through ErrorNotice, not the hand-written
 *  muted line this replaced: a chunk that would not load is a dead end the user
 *  cannot clear themselves, and ErrorNotice is the one surface that recovers
 *  the failed request's structured context and offers it to the agent.
 *  `askAgent` is ON because this fallback has nothing to lose: it renders only
 *  when the pad never mounted, so no drawing exists in this subtree, and the
 *  composer's text draft is persisted by chatDrafts.ts independently of it.
 *  `onHandoff` closes the dialog first — otherwise the modal sits over the
 *  chat the hand-off navigates to.
 *
 *  `onShown` fires when this mounts, i.e. the moment the boundary has caught
 *  something: ErrorBoundary exposes no onError, and this is the one place the
 *  dialog can learn that its "draw something first" hint has nothing to point
 *  at. Layout effect, not passive, so the hint is gone in the same paint the
 *  error appears in. */
function SketchLoadFailed({ onShown, onHandoff, message }: { onShown: () => void; onHandoff: () => void; message?: string }) {
  useLayoutEffect(() => {
    onShown()
  }, [onShown])
  return (
    <div className="w-full h-full flex items-center justify-center p-6">
      <ErrorNotice
        message={message ?? i18nT('components.sketchDialog.load_failed')}
        askAgent
        onHandoff={onHandoff}
      />
    </div>
  )
}

export default function SketchDialog({ open, onOpenChange, onInsert, returnFocusRef, background = null, backgroundFailed = false, backgroundLoading = false }: SketchDialogProps) {
  /** Whether the canvas holds something to attach. An annotation needs its
   *  image AND something drawn on it: the image is one locked element, but
   *  Excalidraw's "Unlock all" lets it be deleted, and an export without it
   *  would replace the original with the strokes alone. */
  const drawable = useCallback((elements: readonly { type: string; fileId?: unknown }[]) => (
    background ? elements.length > 1 && elements.some(isBackground) : elements.length > 0
  ), [background])
  /** The image was on the canvas and is gone: the header says how to get it back. */
  const [imageGone, setImageGone] = useState(false)
  const sawBackground = useRef(false)
  /** The image has been zoomed to fit the pad once; later changes leave the view alone. */
  const fitted = useRef(false)
  const [keepOriginal, setKeepOriginal] = useState(false)
  const paneOnline = usePaneOnline()
  const paneOnlineRef = useRef(paneOnline)
  paneOnlineRef.current = paneOnline
  const { resolved: uiLanguage } = useLanguage()
  const apiRef = useRef<ExcalidrawImperativeAPI | null>(null)
  /** Last scene — elements, appState AND the file map (embedded images live
   *  there, not in elements) — kept in a ref between opens. localStorage
   *  seeding does NOT happen here: at first render the lazy module (whose
   *  `restore()` the read path requires) is not in yet, so the stored scene
   *  is loaded through the promise form of `initialData` instead. */
  const sceneRef = useRef<StoredScene | null>(null)
  const persistTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const [hasElements, setHasElements] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [exportFailed, setExportFailed] = useState(false)
  /** Two-step confirm for "New sketch": first click arms (button restates the
   *  act as "Discard drawing?"), second click within the window executes.
   *  One click must never destroy the only copy of a drawing the pad
   *  otherwise teaches users always survives. */
  const [discardArmed, setDiscardArmed] = useState(false)
  const discardTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  /** True between a successful insert and the next canvas change: the reopened
   *  pad then says the drawing is already on the message instead of offering
   *  to attach it again with no cue. */
  const [attached, setAttached] = useState(false)
  /** The dialog element, held in STATE rather than a ref: Radix's Portal renders
   *  `null` on its first render and only mounts its child after a layout effect,
   *  so a ref read from an effect keyed on `open` alone is still null and the
   *  gate below would wave the pad straight through. */
  const [contentEl, setContentEl] = useState<HTMLDivElement | null>(null)
  /** False from the moment the dialog opens until it has stopped MOVING — see
   *  the placement effect below for why the pad must not mount before then. */
  const [placed, setPlaced] = useState(false)
  /** The lazy boundary component, minted fresh on every open (see
   *  `makeLazyExcalidraw`), so a load that failed last time is tried again
   *  rather than served from React's cached rejection. State, not a memo over
   *  an open counter: the counter would be a dependency the memo never reads. */
  const [Excalidraw, setExcalidraw] = useState(makeLazyExcalidraw)
  /** True while this open's load-failure fallback is showing: the header then
   *  stops asking the user to "draw something first" on a pad that never
   *  appeared. Set by the fallback itself when it mounts (ErrorBoundary has no
   *  onError), so it covers every path that reaches the fallback — a rejected
   *  chunk import and a throw inside an Excalidraw that did import alike. */
  const [loadFailed, setLoadFailed] = useState(false)
  const markLoadFailed = useCallback(() => setLoadFailed(true), [])

  /** Start the ~1MB chunk fetch as soon as the dialog opens, so the placement
   *  wait below overlaps the download instead of following it. The fresh lazy
   *  lands before `placed` can — the pad never mounts in the same commit the
   *  dialog opens in — so the pad always renders through this open's lazy. */
  useEffect(() => {
    if (!open) return
    setExcalidraw(() => makeLazyExcalidraw())
    // Closing unmounts the boundary subtree, so a failure from the last open
    // must not keep the hint hidden on a reopen that then loads fine.
    setLoadFailed(false)
    void loadExcalidraw().catch(() => {
      // The lazy boundary owns the failure path (ErrorBoundary below); this
      // prefetch only warms the cache, so a rejection here is not ours to show.
    })
  }, [open])

  /** Hold the pad back until the dialog's enter animation has finished.
   *
   *  Excalidraw measures its container's viewport rect ONCE, in
   *  `componentDidMount`, and refreshes it only on window resize, on scroll, or
   *  from a ResizeObserver on its own container. `DialogContent` animates in
   *  with a CSS `transform` (`zoom-in-95` + `slide-in-from-top-[48%]`), which
   *  changes the RENDERED rect while leaving the layout box untouched — so it
   *  fires none of those three. A pad that mounts mid-animation keeps the
   *  mid-flight origin for the rest of the dialog's life, and every pointer
   *  event is mapped through it: measured at 1512x900, the pad believed its
   *  origin was 7.1px right and 7.7px below the truth, so a rectangle dragged
   *  from a point landed 7px up-left of the cursor and every resize handle sat
   *  7px off the handle the user was aiming at. The same stale read leaves the
   *  canvas 8px narrower than its container — a dead strip down the right edge
   *  that never paints.
   *
   *  It bites from the SECOND open onwards, which is what makes it read as
   *  intermittent: the first open's lazy chunk outlasts the 200ms animation, so
   *  those offsets happen to be captured from a settled dialog.
   *
   *  Waiting, rather than correcting afterwards: the public `refresh()` fixes
   *  the offsets but NOT the stale width/height, so the dead edge strip would
   *  outlive that fix. */
  useEffect(() => {
    if (!open) {
      // Radix keeps the content mounted through the exit animation, so reset on
      // the state that actually means closed.
      setPlaced(false)
      return
    }
    if (!contentEl) return
    if (typeof contentEl.getAnimations !== 'function') {
      // No Web Animations API (jsdom) — nothing to wait for.
      setPlaced(true)
      return
    }
    // `getAnimations()` reads computed style, and this effect can run before the
    // recalc that creates the enter animation. Force the flush, otherwise an
    // empty list here would read as "already settled" and reinstate the bug.
    void contentEl.getBoundingClientRect()
    // Element-scoped, NOT `{ subtree: true }`: a descendant's infinite animation
    // (the export spinner's `animate-spin`) would never resolve.
    const anims = contentEl.getAnimations()
    if (!anims.length) {
      setPlaced(true)
      return
    }
    let cancelled = false
    const settle = () => {
      if (!cancelled) setPlaced(true)
    }
    // allSettled, not all: `finished` REJECTS on an animation cancelled
    // mid-flight, and a cancelled entrance still means the dialog has stopped
    // moving.
    void Promise.allSettled(anims.map(a => a.finished)).then(settle)
    // Backstop for an animation that neither finishes nor cancels: a pad that
    // never appears is a worse bug than a few pixels of offset.
    const timer = setTimeout(settle, 600)
    return () => {
      cancelled = true
      clearTimeout(timer)
    }
  }, [open, contentEl])

  /** The wrapper stays mounted while the dialog is closed, so a failure from
   *  the previous session would otherwise greet the next open as a stale
   *  red alert. */
  useEffect(() => {
    if (open) {
      setExportFailed(false)
      setKeepOriginal(false)
    }
  }, [open])

  // The resolved display mode ('dark' | 'light') is what to paint; reading it
  // at render time keeps this component free of the theme hook's re-renders.
  const mode = typeof document !== 'undefined' && document.documentElement.dataset.mode === 'light' ? 'light' : 'dark'

  const handleApi = useCallback((api: ExcalidrawImperativeAPI) => {
    apiRef.current = api
    setHasElements(drawable(api.getSceneElements()))
  }, [drawable])

  const handleChange = useCallback(() => {
    const api = apiRef.current
    if (!api) return
    const elements = api.getSceneElements()
    setHasElements(drawable(elements))
    setAttached(false)
    if (background) {
      const image = elements.find(isBackground)
      if (image) sawBackground.current = true
      setImageGone(sawBackground.current && !image)
      // `initialData.scrollToContent` only centres the image at 100 %, and a
      // staged image (up to 1568 px) is wider than the pad on most screens.
      // Once it is on the canvas, zoom it to fit, once. `maxZoom: 1` keeps a
      // small image at its own size instead of blowing it up to fill the pad.
      if (image && !fitted.current) {
        fitted.current = true
        api.scrollToContent([image], { fitToViewport: true, viewportZoomFactor: 0.95, maxZoom: 1, animate: false })
      }
    }
    // An annotation lives only for this open: neither the in-memory scene nor
    // the stored one may take it, or the + menu pad would reopen on it.
    if (background) return
    sceneRef.current = {
      elements,
      appState: api.getAppState() as unknown as Record<string, unknown>,
      files: api.getFiles(),
    }
    // Debounced localStorage write: Excalidraw fires onChange per pointer
    // move, and a synchronous serialize of a large scene on every event
    // would jank the stroke being drawn. The payload is `serializeAsJSON`
    // output — the library's own scene-file format — so the read path's
    // `restore()` accepts it across Excalidraw versions.
    if (persistTimer.current) clearTimeout(persistTimer.current)
    persistTimer.current = setTimeout(() => {
      try {
        const liveApi = apiRef.current
        const mod = excalidrawModule
        if (!liveApi || !mod) return
        const live = liveApi.getSceneElements()
        if (!live.length) {
          localStorage.removeItem(SCENE_STORAGE_KEY)
          return
        }
        const raw = mod.serializeAsJSON(live, liveApi.getAppState(), liveApi.getFiles(), 'local')
        if (raw.length <= SCENE_PERSIST_MAX_CHARS) {
          // safeSetItem, not bare setItem: under quota pressure it reclaims
          // lower-tier keys before giving up, where a bare catch drops the scene.
          safeSetItem(SCENE_STORAGE_KEY, raw)
        } else {
          // An oversized scene cannot be persisted — but leaving the previous
          // snapshot in place would make a reload silently roll the drawing
          // back to that stale state. No stored scene beats a wrong one; the
          // in-memory ref still covers reopen within this page's lifetime.
          localStorage.removeItem(SCENE_STORAGE_KEY)
        }
      } catch {
        // Quota or serialization failure: in-memory restore still works.
      }
    }, 500)
  }, [background, drawable])

  const handleInsert = useCallback(async () => {
    const api = apiRef.current
    if (!api || exporting || !paneOnlineRef.current) return
    const elements = api.getSceneElements()
    if (!drawable(elements)) return
    setExporting(true)
    setExportFailed(false)
    try {
      // The module is necessarily loaded once Insert is clickable (the button
      // lives behind the lazy boundary), so no second dynamic import.
      const mod = excalidrawModule
      if (!mod) return
      const appState = api.getAppState()
      const files = api.getFiles()
      if (background) {
        // No padding, so the copy is the image's own size unless a stroke
        // runs past its edge (the export frames every element). No sidecar:
        // its file map would carry the whole image again.
        const blob = await mod.exportToBlob({
          elements,
          appState: { ...appState, exportBackground: true },
          files,
          mimeType: 'image/png',
          exportPadding: 0,
        })
        const ts = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19)
        if (!paneOnlineRef.current) return
        onInsert([new File([blob], `annotated-${ts}.png`, { type: 'image/png' })], { keepOriginal })
        onOpenChange(false)
        return
      }
      const blob = await mod.exportToBlob({
        elements,
        appState: { ...appState, exportBackground: true },
        files,
        mimeType: 'image/png',
      })
      // Local-time stamp, mirroring nameClipboardImage's pasted-image naming.
      const ts = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19)
      const png = new File([blob], `sketch-${ts}.png`, { type: 'image/png' })
      // ".excalidraw" is the scene's own extension: the dashboard's read-only
      // scene renderer (FileRenderers) routes on it, so the chip renders as a
      // drawing instead of a wall of raw JSON, and external Excalidraw tooling
      // opens it directly. The agent still reads it fine — file readers are
      // extension-agnostic for text, and the structured scene (element
      // geometry, labels) is what lets a crew read the drawing as data.
      const json = mod.serializeAsJSON(elements, appState, files, 'local')
      const sidecar = new File([json], `sketch-${ts}.excalidraw`, { type: 'application/json' })
      // The link can drop while the export awaits: the upload could not reach
      // the gateway, so the sketch stays open and unattached for a retry.
      if (!paneOnlineRef.current) return
      onInsert([png, sidecar])
      setAttached(true)
      // Deliberately NOT clearing the scene here: onInsert hands the files to
      // the upload pipeline and returns before the server accepts them, so a
      // clear at this point would discard the only copy of a drawing whose
      // upload then fails. The visible "New sketch" button in the header is
      // the explicit path to a blank canvas.
      onOpenChange(false)
    } catch {
      // Offline chunk fetch or an oversized-canvas export rejection: without
      // this line the spinner just stops and Insert looks like a dead end.
      setExportFailed(true)
    } finally {
      setExporting(false)
    }
  }, [exporting, onInsert, onOpenChange, background, drawable, keepOriginal])

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        ref={setContentEl}
        maxWidth={1100}
        className="w-[min(1100px,94vw)] h-[min(720px,88vh)] p-0 gap-0 flex flex-col overflow-hidden"
        data-testid="sketch-dialog"
        // Radix's DismissableLayer catches Escape in the CAPTURE phase — before
        // Excalidraw's own handlers — so Escape meant to finish a text label or
        // cancel a shape would dismiss the whole modal. Yield Escape to the
        // canvas whenever an element is being edited or is selected; a second
        // Escape (idle canvas) still closes the dialog.
        onEscapeKeyDown={e => {
          const api = apiRef.current
          if (!api) return
          // Typed access on purpose (no `as unknown` escape hatch): an
          // Excalidraw upgrade that renames these appState fields must fail
          // tsc here, not silently resume dismissing the modal mid-edit.
          const s: ExcalidrawAppState = api.getAppState()
          const busy = Boolean(s.editingTextElement) || Boolean(s.newElement)
            || Object.keys(s.selectedElementIds ?? {}).length > 0
          if (busy) e.preventDefault()
        }}
        // An annotation attaches on Enter, as the Attach button does. Capture
        // phase, so it runs before the canvas's own Enter (start a text label in
        // a selected shape), which then never sees the key. Left alone: a text
        // label being typed (Enter is its newline), a line being edited, any
        // modified Enter (Cmd/Ctrl+Enter is the canvas's line editor), an IME
        // composition, and a focused button or text field (its own Enter). A
        // held Attach makes Enter a no-op through handleInsert's own guards
        // and the check below. The free sketch pad keeps the canvas's Enter.
        onKeyDownCapture={background ? e => {
          if (e.key !== 'Enter' || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.nativeEvent.isComposing) return
          const t = e.target as HTMLElement
          if (t.closest('button, textarea, select, [contenteditable="true"]')
            || (t instanceof HTMLInputElement && t.type !== 'checkbox')) return
          const api = apiRef.current
          if (!api || !hasElements || exporting || !paneOnline) return
          const s: ExcalidrawAppState = api.getAppState()
          if (s.editingTextElement || s.editingLinearElement || s.newElement) return
          e.preventDefault()
          e.stopPropagation()
          void handleInsert()
        } : undefined}
        // Radix records `body` as the restore target because the Sketch menu
        // row unmounts in the same commit that mounts this dialog — so without
        // this, Escape/close strands keyboard focus at the top of the document
        // (same fix as AgentSelector's onCloseAutoFocus).
        onCloseAutoFocus={e => {
          e.preventDefault()
          returnFocusRef?.current?.focus()
        }}
      >
        {/* flex-wrap + min-h (not a fixed h-12): on a phone-width window the
            hint and buttons wrap onto a second header line instead of the
            no-wrap row clipping the accent CTA under the close X. The hint
            stays visible at every width — it is the only place the two-chip
            outcome is explained, and mobile is where the unexplained chip
            confuses most. */}
        <div className="flex items-center flex-wrap gap-x-3 gap-y-1 px-4 py-2 min-h-12 shrink-0 border-b border-border">
          <DialogTitle className="text-sm font-semibold m-0 truncate min-w-0">
            {background || backgroundFailed || backgroundLoading ? i18nT('components.sketchDialog.annotate_title') : i18nT('components.sketchDialog.title')}
          </DialogTitle>
          <div className="flex-1 min-w-0" />
          {exportFailed && (
            <span role="alert" className="text-[12px] text-danger">
              {i18nT('components.sketchDialog.export_failed')}
            </span>
          )}
          {!exportFailed && !loadFailed && !backgroundLoading && (
            // Wraps (no truncate): this is the only place the two-chip outcome
            // is explained, and phone width is where it matters most — the
            // wrapping header absorbs the extra line. Hidden once the chunk
            // failed to load: "draw something first" beside an error saying
            // the pad never loaded is a hint nobody can satisfy.
            <span className="text-[11.5px] text-muted min-w-0">
              {imageGone
                ? i18nT('components.sketchDialog.image_removed')
                : !hasElements
                ? i18nT('components.sketchDialog.draw_something_first')
                : background
                  // An annotation attaches one picture; the sketch's two-file
                  // hint and its reopen state do not apply.
                  ? null
                  : attached
                    ? i18nT('components.sketchDialog.already_attached')
                    : i18nT('components.sketchDialog.insert_hint')}
            </span>
          )}
          {background && (
            <label className="flex items-center gap-1.5 text-[12px] text-text shrink-0 cursor-pointer">
              <Checkbox checked={keepOriginal} onChange={e => setKeepOriginal(e.target.checked)} />
              {i18nT('components.sketchDialog.attach_original_too')}
            </label>
          )}
          <button
            // mr-10, not mr-6: the dialog's built-in close X occupies the last
            // 44px before the right edge and renders on top — a narrower
            // margin lets an edge-click on the primary CTA hit Close instead.
            className="text-[13px] px-3.5 py-1.5 rounded-lg font-semibold bg-accent text-accent-fg border-none cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed hover:bg-accent-hover transition-colors mr-10 shrink-0"
            onClick={handleInsert}
            // Offline the attach is refused upstream; holding the button keeps
            // the sketch open and unmarked instead of closing on a refusal.
            disabled={!hasElements || exporting || !paneOnline}
            title={hasElements || loadFailed
              ? undefined
              : imageGone ? i18nT('components.sketchDialog.image_removed') : i18nT('components.sketchDialog.draw_something_first')}
            // After `title`, so the reconnect tooltip wins while offline.
            {...(paneOnline ? {} : offlineProps(false, i18nT('utils.offline.add_files')))}
            aria-label={i18nT('components.sketchDialog.attach_to_message')}
          >
            {exporting
              ? <Loader2 size={14} className="animate-spin lucide-inline" />
              : i18nT('components.sketchDialog.attach_to_message')}
          </button>
        </div>
        <div className="flex-1 min-h-0">
          {open && !placed && (
            // The same placeholder the Suspense fallback shows, so the ~200ms
            // the placement gate waits reads as part of one continuous load
            // rather than as an empty pane that then flashes a spinner.
            <div className="w-full h-full flex items-center justify-center gap-2 text-muted text-[13px]">
              <Loader2 size={16} className="animate-spin lucide-inline" />
              {i18nT('components.sketchDialog.loading')}
            </div>
          )}
          {open && placed && backgroundFailed && (
            <SketchLoadFailed
              message={i18nT('components.sketchDialog.image_load_failed')}
              onShown={markLoadFailed}
              onHandoff={() => onOpenChange(false)}
            />
          )}
          {open && placed && backgroundLoading && (
            <div role="status" aria-busy="true" className="w-full h-full flex items-center justify-center gap-2 text-muted text-[13px]">
              <Loader2 size={16} className="animate-spin lucide-inline" aria-hidden="true" />
              {i18nT('components.sketchDialog.loading_image')}
            </div>
          )}
          {open && placed && !backgroundFailed && !backgroundLoading && (
            // A rejected lazy import (offline with an uncached chunk) throws
            // through Suspense at render time — without this boundary it
            // climbs to the chat route's ErrorBoundary and replaces the whole
            // composer. Closing unmounts this subtree, so each open gets a
            // fresh boundary; the retry itself comes from the fresh lazy
            // component the open effect mints — a boundary reset alone would
            // re-render the cached rejection.
            <ErrorBoundary
              fallback={<SketchLoadFailed onShown={markLoadFailed} onHandoff={() => onOpenChange(false)} />}
            >
              <Suspense
              fallback={
                <div className="w-full h-full flex items-center justify-center gap-2 text-muted text-[13px]">
                  <Loader2 size={16} className="animate-spin lucide-inline" />
                  {i18nT('components.sketchDialog.loading')}
                </div>
              }
            >
              <Excalidraw
                excalidrawAPI={handleApi}
                onChange={handleChange}
                theme={mode}
                langCode={EXCALIDRAW_LANG[uiLanguage] ?? 'en'}
                // Function form: evaluated after the lazy module resolves, so
                // the localStorage fallback can run through `restore()`. The
                // in-memory scene wins (it is newer than or equal to storage);
                // `restore()` output needs no collaborators patch — it
                // normalizes appState itself.
                initialData={() => {
                  if (background) return excalidrawModule ? annotationScene(excalidrawModule, background) : null
                  const scene = sceneRef.current ?? readStoredScene()
                  if (!scene) return null
                  return {
                    elements: scene.elements as never,
                    appState: { ...(scene.appState as object), collaborators: new Map() } as never,
                    files: scene.files as never,
                  }
                }}
                // New sketch lives in the CANVAS's own top-right slot, not
                // the dialog header: the header already carries the primary
                // CTA plus the built-in close X, and a third peer action
                // there breaks the two-button row cap. The canvas toolbar
                // is a structurally separate region, and the discard action
                // sits next to the drawing it discards.
                // An annotation offers no "New sketch": resetting would wipe
                // the image; Excalidraw's own undo takes strokes back.
                renderTopRightUI={background ? undefined : () => (
                  <button
                    className={`text-[12px] px-2.5 py-1 rounded-lg bg-transparent border cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed transition-colors shrink-0 ${
                      discardArmed
                        ? 'text-danger hover:text-danger-text border-danger hover:bg-danger/10'
                        : 'text-muted border-border hover:text-text hover:bg-bg-hover'
                    }`}
                    onClick={() => {
                      if (!discardArmed) {
                        setDiscardArmed(true)
                        if (discardTimer.current) clearTimeout(discardTimer.current)
                        // Arm window: long enough to read the restated label, short
                        // enough that a stale armed state can't ambush a later click.
                        discardTimer.current = setTimeout(() => setDiscardArmed(false), 4000)
                        return
                      }
                      if (discardTimer.current) clearTimeout(discardTimer.current)
                      setDiscardArmed(false)
                      const api = apiRef.current
                      if (!api) return
                      api.resetScene()
                      if (persistTimer.current) clearTimeout(persistTimer.current)
                      sceneRef.current = null
                      setHasElements(false)
                      try {
                        localStorage.removeItem(SCENE_STORAGE_KEY)
                      } catch {
                        // Storage unavailable — the in-memory clear already covers reopen.
                      }
                    }}
                    disabled={!hasElements || exporting}
                    aria-label={discardArmed
                      ? i18nT('components.sketchDialog.confirm_discard')
                      : i18nT('components.sketchDialog.new_sketch')}
                  >
                    {discardArmed
                      ? i18nT('components.sketchDialog.confirm_discard')
                      : i18nT('components.sketchDialog.new_sketch')}
                  </button>
                )}
                UIOptions={{
                  canvasActions: {
                    // The dialog's Insert button is the one export path; hiding
                    // Excalidraw's own save/export menu avoids two competing
                    // "save" affordances in one modal.
                    export: false,
                    saveToActiveFile: false,
                    loadScene: false,
                    // "Reset the canvas" deletes every element, the locked
                    // image included; an annotation has Excalidraw's undo.
                    clearCanvas: !background,
                  },
                }}
              />
            </Suspense>
            </ErrorBoundary>
          )}
        </div>
      </DialogContent>
    </Dialog>
  )
}
