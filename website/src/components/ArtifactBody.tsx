import { memo, useEffect, useId, useMemo, useRef, useState, type ComponentProps } from 'react'
import { createPortal } from 'react-dom'
import { Download, Eye, Image as ImageIcon, ImageOff, RotateCw } from 'lucide-react'
import { RemountOnHostMove } from './AdoptPaneHost'
import { useTheme } from '../hooks/useTheme'
import { useSandboxDoc } from '../hooks/useSandboxDoc'
import { useFrameSrc } from '../hooks/useFrameSrc'
import { FRAME_ALIVE_TIMEOUT_MS, useFrameAliveRecovery } from '../hooks/useFrameAliveRecovery'
import { useSilentLoadWatch } from '../hooks/useSilentLoadWatch'
import { useScrollMemory } from '../hooks/useScrollMemory'
import { useCommentBridge, type IframeSelection } from '../hooks/useCommentBridge'
import { useFrameLinkBridge } from '../hooks/useFrameLinkBridge'
import { hasGesture } from '../hooks/useFrameOpenLink'
import { useFrameFragmentScroll } from '../hooks/useFrameFragmentScroll'
import { BANNER_AUTO_HIDE_MS } from '../hooks/notificationBanner'
import { useLocalCrewHidden } from './overlayRoot'
import { InlineCommentOverlay } from './InlineCommentOverlay'
import { Btn } from './ui'
import ErrorNotice from './ErrorNotice'
import StatusNotice from './StatusNotice'
import { buildSrcdoc, readThemeVars } from '../lib/widgetSrcdoc'
import { artifactFrame } from '../lib/artifactFrame'
import { offerWidgetAction } from '../lib/widgetAction'
import {
  widgetHeightKey, getWidgetHeight, setWidgetHeight, estimateWidgetHeight,
  clampFrameHeight,
} from '../utils/widgetHeights'
import { ContentRenderer, langFor, wrapCode } from './ContentRenderer'
import type { FileType } from './FileRenderers'
import type { Artifact, ArtifactComment } from '../types'
import type { PierreEditorHandle } from '../pierre'
import MarkdownOutlineRail from './MarkdownToc'

import { i18nT } from '../i18n/t'
import { saveBlob } from '../utils/download'
import { dispatchLightbox } from './markdown/Lightbox'
import { useLanguageGeneration } from '../i18n/useLanguageGeneration'
// Shared renderer for the full-page route and the chat side-panel Artifacts
// tab (markdown/text/json/svg natively via ContentRenderer; widget/html via
// the sandboxed iframe).

/** Key space for measured detail-frame heights. Heights are only comparable
 * between frames laid out at the same width, and the full-page detail frame is
 * neither the chat/panel width (the empty space) nor the thumbnail's fixed base
 * width — so it keeps its own space rather than reading and polluting theirs. */
const DETAIL_HEIGHT_SPACE = 'artifact-detail'

/** Height of the placeholder / failure box shown when there is NO document to
 * size against. Deliberately not a floor on a rendered document: a floor is
 * what put a short artifact in a taller frame and forced a nested scroll on a
 * phone. */
const NO_DOCUMENT_BOX_HEIGHT = 480

/** How long after a frame reports `load` its document has to report a height
 * before the surface offers a retry.
 *
 * The document URL is single-use — the gateway spends it on the first GET — so a
 * navigation the ENGINE starts on its own (memory pressure, a back/forward cache
 * eviction) re-requests a spent URL and lands the frame on a 404 page. That
 * fires `load` like any other navigation, so without this the user is left with
 * a silent empty box and no affordance, while `failed` stays false because the
 * mint itself succeeded. Every document this surface builds carries the injected
 * height reporter, and the reporter re-posts unconditionally after its own
 * window `load` (see HEIGHT_REPORTER_BODY) precisely so that a report racing
 * ahead of the load event -- layout settles before images finish -- cannot be
 * the last one; silence past this window therefore means the frame is showing
 * something that is not ours.
 *
 * This window outlasts `useFrameAliveRecovery`'s deadline, so its automatic
 * re-mint starts first and the notice is the reader's way back once those tries
 * stop (docs/system-specs/modules/artifacts.md). It re-arms on EVERY load rather
 * than only on a new url: whatever moved the frame, it has stopped showing the
 * artifact. The causes cannot be told apart from outside the opaque sandbox, so
 * the notice for this state is cause-neutral ("no longer showing" / "Show artifact")
 * rather than the `failed` state's failure claim. */
const DOC_REPORT_GRACE_MS = FRAME_ALIVE_TIMEOUT_MS + 1000


/** Map an artifact `kind` to the FileType the ContentRenderer expects.
 * Only used for non-iframe kinds (widget/html still go through the iframe). */
export function fileTypeForKind(kind: Artifact['kind']): FileType {
  switch (kind) {
    case 'markdown': return 'markdown'
    case 'json':     return 'json'
    case 'svg':      return 'svg'
    case 'text':     return 'code'
    // image is served as raw bytes from its asset URL, not rendered from
    // content — it never flows through ContentRenderer, but map it explicitly
    // so a stray call can't misroute image bytes into the markdown path.
    case 'image':    return 'image'
    // A dashboard artifact's content is a layout PACKAGE, not a document:
    // `artifact_store/dashboard_package.py` canonicalises every dashboard write
    // into a JSON object (`bound_to` / `model` / `view` / `theme`), so the
    // stored bytes are always JSON and the json view is the renderer that
    // already matches them. Without this case it took the default branch and
    // the package was flowed through the prose renderer, which collapsed its
    // newlines and interpreted markup inside a label instead of showing it.
    case 'dashboard': return 'json'
    // A canvas is a JSON document too. Its renderer is the canvas view; this
    // keeps any caller without one off the prose path, which collapses JSON.
    case 'canvas': return 'json'
    // widget / html shouldn't reach here, but fall back to markdown rather
    // than throwing — keeps the page survivable for unexpected enum values.
    default:         return 'markdown'
  }
}

/** Pseudo-extension used when rendering text artifacts as code. */
export function extForKind(kind: Artifact['kind']): string {
  switch (kind) {
    case 'json': return '.json'
    case 'svg':  return '.svg'
    case 'text': return '.txt'
    default:     return '.md'
  }
}

/** Whether this artifact kind supports inline editing.
 * Widget / html are agent-managed (raw HTML editing has too many edge cases —
 * see design discussion); markdown / text / json / svg are
 * editable text formats. */
export function isEditableKind(kind: Artifact['kind']): boolean {
  return kind === 'markdown' || kind === 'text' || kind === 'json' || kind === 'svg'
}

/** Renders a non-iframe artifact body — markdown / text / json / svg.
 * Theme vars are inherited naturally because we're not in a sandboxed
 * iframe; nothing to inject. When `editing` is true, swaps the preview
 * for a Pierre code editor. The `previewRef` is owned by the parent so
 * the detail page / side panel can attach selection-to-comment handlers
 * above it. */
export const ArtifactBodyNative = memo(function ArtifactBodyNative({
  kind, content, editing, onChange, previewRef, editorRef,
  comments, activeCommentId, scrollNonce, onActivateComment, unreadRootIds,
  heightStyle, flush, scrollMemoryKey, headingRail = false, scrollRef,
}: {
  kind: Artifact['kind']
  content: string
  editing: boolean
  onChange: (v: string) => void
  previewRef: React.RefObject<HTMLDivElement | null>
  /** The editor's focus handle, live while `editing`. */
  editorRef?: React.Ref<PierreEditorHandle>
  comments?: ArtifactComment[]
  activeCommentId?: string | null
  scrollNonce?: number
  onActivateComment?: (id: string) => void
  unreadRootIds?: Set<string>
  /** Override the body height/min-height (the side panel fills its
   *  flex container instead of the full-page `calc(100vh - 240px)`). */
  heightStyle?: React.CSSProperties
  /** Drop the card chrome (border + rounding + reading padding) and render
   *  edge-to-edge, matching how `MarkdownPanel` renders a FILE in the chat side
   *  panel. The full-page route keeps the card, because there the artifact is a
   *  document floating on the page background and the border is what bounds it;
   *  inside the panel that same border is a redundant box drawn just inside the
   *  panel's own border, and it made a markdown artifact look nothing like the
   *  markdown file rendered by the tab next to it. Also forwarded to
   *  `ContentRenderer`, whose non-markdown paths draw a second border of their
   *  own unless told to run flush. */
  flush?: boolean
  /** Cross-remount scroll identity (slot + tab id) — see `useScrollMemory`.
   *  Passed only by the side panel's EMBEDDED body: a chat-slot switch
   *  unmounts that instance, and this brings the document back where the
   *  user left it. The full-page route and the fullscreen overlay omit it
   *  (different lifecycles, and a second instance sharing the key would
   *  fight the first over recording). */
  scrollMemoryKey?: string
  /** Show the heading rail beside a read-only markdown body, the same rail a
   *  markdown FILE gets (#26608). Opt-in per caller: the full-page viewer
   *  and the chat side panel pass it. It wraps the scroller in a positioned box for the rail, so a
   *  caller keeps it fixed for an instance's life, which keeps the scroller
   *  (and its scroll position) mounted across edit toggles. The rail itself
   *  shows only for two or more headings. */
  headingRail?: boolean
  /** The body's own scroll box, for a host that reads where the reader is in it
   *  (the detail page's Edit opens at the block at its top edge). */
  scrollRef?: React.RefObject<HTMLDivElement>
}) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const fileType = fileTypeForKind(kind)
  const ext = extForKind(kind)
  const isRichType = fileType === 'json' || fileType === 'svg' || fileType === 'html' || fileType === 'image' || fileType === 'csv' || fileType === 'pdf'
  const isMarkdown = fileType === 'markdown'
  const lang = langFor(ext)
  const ownScrollerRef = useRef<HTMLDivElement>(null)
  const scrollerRef = scrollRef ?? ownScrollerRef
  // This div is the REAL scroll container for natively-rendered artifacts —
  // the panel's outer wrapper never overflows (measured in the #5701 capture
  // harness), so the memory must live here to observe anything.
  const scrollMemory = useScrollMemory(scrollMemoryKey, scrollerRef, content !== '')
  const displayContent = isMarkdown ? content : wrapCode(content, ext)
  // Comment overlay for every natively-rendered body that has a previewRef —
  // markdown (rendered DOM) AND the code path (text/json/svg). Widgets/HTML use
  // the iframe bridge instead.
  const showOverlay = !editing && !!onActivateComment && (comments?.length ?? 0) > 0
  const showRail = headingRail && isMarkdown && !editing
  const scroller = (
    <div
      ref={scrollerRef}
      onScroll={scrollMemory.onScroll}
      className={`relative overflow-auto ${flush ? '' : 'rounded-xl border border-border bg-card'}`}
      style={heightStyle ?? { minHeight: 480, height: 'calc(100vh - 240px)' }}
    >
      {/* pr-8 keeps the text clear of the rail's ticks. */}
      <div className={`${flush ? 'h-full' : 'p-5 h-full'} ${showRail ? 'pr-8' : ''}`}>
        <ContentRenderer
          isRichType={isRichType}
          fileType={fileType}
          content={content}
          editing={editing}
          lang={lang}
          lineNums={true}
          wordWrap={true}
          onChange={onChange}
          previewRef={previewRef}
          editorRef={editorRef}
          displayContent={displayContent}
          isMarkdown={isMarkdown}
          flush={flush}
          markdownClassName="msg-content text-sm leading-relaxed"
        />
      </div>
      {showOverlay && (
        <InlineCommentOverlay
          scrollRef={scrollerRef}
          textRef={previewRef}
          comments={comments ?? []}
          activeId={activeCommentId ?? null}
          scrollNonce={scrollNonce}
          unreadRootIds={unreadRootIds}
          onActivate={onActivateComment!}
        />
      )}
    </div>
  )
  if (!headingRail) return scroller
  // The rail floats over the scroller's right edge, so it sits in a box that
  // shares the scroller's size rather than inside the scrolled content. A
  // caller's `heightStyle` sizes the scroller from its container (the side
  // panel's `height: 100%`), so the box fills that container too.
  return (
    <div className={heightStyle ? 'relative h-full' : 'relative'}>
      {scroller}
      {showRail && <MarkdownOutlineRail containerRef={scrollerRef} />}
    </div>
  )
})

/** Renders widget / html artifacts in a sandboxed iframe with theme-var
 * injection. In a kept host that moves (the chat's side panel across a fold),
 * the browser reloads the frame onto its spent single-use document URL, a 404,
 * so the frame starts over with a new document instead (`RemountOnHostMove`). */
export const ArtifactBodyIframe = memo(function ArtifactBodyIframe(props: ComponentProps<typeof ArtifactDocumentFrame>) {
  return <RemountOnHostMove><ArtifactDocumentFrame {...props} /></RemountOnHostMove>
})

function ArtifactDocumentFrame({
  artifact, slug, previewStyle, comments, onSelect, onOpenThread, scrollToCommentId, activeId, unreadRootIds,
  heightStyle, relayWheel = false, shown = true, chatClosed = false, noticeSlot,
}: {
  artifact: Artifact
  slug: string
  /** Reading-width constraint applied to the full-page wrapper (max-width).
   *  Does not affect the frame's height, which follows its document. */
  previewStyle?: React.CSSProperties
  comments?: ArtifactComment[]
  onSelect?: (sel: IframeSelection) => void
  onOpenThread?: (commentId: string, rect?: { x: number; y: number; w: number; h: number }) => void
  scrollToCommentId?: { id: string; nonce: number } | null
  activeId?: string | null
  unreadRootIds?: Set<string>
  /** Override the iframe height (side-panel fit). */
  heightStyle?: React.CSSProperties
  /** Report the frame's horizontal wheel runs its own content does not scroll
   *  to a host page's trackpad swipe (`relayWheel` in lib/widgetSrcdoc). The
   *  frame relays only once that host arms it, so a page with no swipe is
   *  unchanged. Set by the side panel, whose swipe can close it over the frame. */
  relayWheel?: boolean
  /** False while the host keeps this frame mounted out of view: a page nobody
   *  sees must not change the draft. */
  shown?: boolean
  /** The page has an Agent chat that is not open: the notice says to open it. */
  chatClosed?: boolean
  /** Where the host shows the notice; above the frame without one. */
  noticeSlot?: HTMLElement | null
}) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const { theme, colorTheme, themeVersion } = useTheme()
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const themeVars = useMemo(() => readThemeVars(), [theme, colorTheme, themeVersion])
  const iframeRef = useRef<HTMLIFrameElement>(null)
  // Set once the current document reports its own height, which is the signal
  // that the frame is showing a document THIS surface built rather than an error
  // page — see DOC_REPORT_GRACE_MS.
  const reportedRef = useRef(false)
  const loadedUrlRef = useRef<string | null>(null)
  const [docSilent, setDocSilent] = useState(false)
  const [loadNonce, setLoadNonce] = useState(0)
  // The frame is sized to its document's OWN height, never to a fixed box.
  //
  // A frame taller than its content is not merely cosmetic: iOS WebKit leaves
  // such a frame unpainted, so a short artifact rendered as an empty box on
  // iPhone while the SAME document was fine in the gallery — whose thumbnail
  // frame is always shorter than its content — and fine on desktop, which
  // paints either way. Measured on the reporting device: content 385/465px in a
  // 573px frame was blank; 617/800px in the same frame rendered. Sizing to the
  // reported height removes that condition rather than working around it, and
  // it also drops the nested scroll, so a phone scrolls the page instead of a
  // pane inside the page.
  const heightKey = useMemo(
    () => widgetHeightKey(artifact.content ?? '', DETAIL_HEIGHT_SPACE),
    [artifact.content],
  )
  const [frameHeight, setFrameHeight] = useState(
    () => clampFrameHeight(getWidgetHeight(heightKey) ?? estimateWidgetHeight(DETAIL_HEIGHT_SPACE)),
  )
  // A different artifact adopts its own measured height when there is one. With
  // no sample for it, the current height is kept until the document reports —
  // reverting to the space's median would be a visible jump in exchange for
  // nothing, since the real value is one message away.
  useEffect(() => {
    const cached = getWidgetHeight(heightKey)
    if (cached != null) setFrameHeight(clampFrameHeight(cached))
  }, [heightKey])
  useEffect(() => {
    function onMessage(e: MessageEvent) {
      // Source-checked: the document is built from model- or user-authored HTML
      // and its scripts can postMessage the parent directly, so a report is only
      // honored from THIS frame's own window.
      if (!iframeRef.current || e.source !== iframeRef.current.contentWindow) return
      if (e.data?.type !== 'mc-widget-height') return
      const raw = e.data.height
      if (typeof raw !== 'number' || !Number.isFinite(raw)) return
      // Applied as reported. The reporter already defers a SHRINK in-document
      // (a reload or a JIT reflow briefly measures smaller before the content
      // settles), so re-deferring here would only add a second delay to a value
      // that has already waited.
      // Bounded at both ends, and bounded again when read back from the cache.
      // Not a threat model — ordinary CSS (`min-height` in viewport units) makes a
      // document's height depend on the frame's viewport, and a self-sizing frame
      // then feeds its own measurement. See clampFrameHeight for the measurements.
      const next = clampFrameHeight(raw)
      reportedRef.current = true
      setDocSilent(false)
      setFrameHeight(prev => (prev === next ? prev : next))
      setWidgetHeight(heightKey, next)
    }
    window.addEventListener('message', onMessage)
    return () => window.removeEventListener('message', onMessage)
  }, [heightKey])
  // A crewmate's report opens in the crewmate Dashboard page's sandbox; every
  // other artifact keeps the library frame (lib/artifactFrame.ts).
  const frame = artifactFrame(artifact)
  const srcdoc = useMemo(
    () => artifact.content
      ? buildSrcdoc({
        html: artifact.content, themeVars, mode: theme, enableComments: true,
        includeHeightReporter: true, linkBridge: frame.linkBridge,
        offlineScripts: frame.offlineScripts, rewriteBareLinks: frame.rewriteBareLinks,
        pageScripts: frame.pageScripts,
        relayWheel,
        aliveReply: true,
      })
      : null,
    [artifact.content, themeVars, theme, frame.linkBridge, frame.offlineScripts, frame.rewriteBareLinks, frame.pageScripts, relayWheel],
  )
  // One shared hook rather than this effect in four components: the previous
  // document survives both an in-flight and a failed re-mint, and `failed`
  // clears on a successful settle (or when the srcdoc goes away) — `pending`
  // acknowledges the click.
  // See hooks/useSandboxDoc.ts for why each rule
  // exists.
  const { url: blobUrl, failed, tooLarge, pending, retry } = useSandboxDoc(srcdoc)
  // A document the gateway refused as too large fails the same way on every
  // retry, so the notice offers the file itself instead. It is the toolbar's
  // export (useArtifactDetailPageDocument): a downloaded report keeps the CSP it
  // opens with. Built on the click, not memoized: the document is the large one.
  const [downloadFailed, setDownloadFailed] = useState(false)
  const downloadContent = () => {
    setDownloadFailed(false)
    const html = buildSrcdoc({
      html: artifact.content ?? '', themeVars, mode: theme,
      offlineScripts: frame.offlineScripts, pageScripts: frame.pageScripts,
    })
    saveBlob(new Blob([html], { type: 'text/html' }), `${slug}.html`)
      .catch(() => setDownloadFailed(true))
  }
  // Later documents replace the first in place: an attribute change would leave
  // the spent url in the page's history for Back to 404 on (hooks/useFrameSrc.ts).
  const frameSrc = useFrameSrc(iframeRef, blobUrl)
  // The browser can reload this frame by itself onto its spent url: re-mint when
  // the document stops answering (both artifactFrame grants allow scripts).
  useFrameAliveRecovery(iframeRef, blobUrl, true, retry)
  // ArtifactBody has always carried `docSilent`, but it covers a DIFFERENT
  // silent condition: a frame that loaded and then never reported its height
  // (its timer arms only once `loadedUrlRef.current === blobUrl`, i.e. after
  // `load` has fired). The case where `load` NEVER fires — the mint succeeded
  // but the document never loaded at all — leaves that timer un-armed and
  // `everLoaded` false, so the frame stays invisible with no notice. That is
  // the same never-load trap the three sibling frames had, so ArtifactBody
  // uses the same shared watch for it rather than a fourth private timer.
  const { silent: loadSilent, onLoaded: onFrameLoaded } = useSilentLoadWatch(blobUrl)
  // A new document starts the observation over. Declared before the arming
  // effect below so a url change clears the previous document's verdict in the
  // same commit that re-arms.
  useEffect(() => {
    reportedRef.current = false
    setDocSilent(false)
  }, [blobUrl])
  useEffect(() => {
    // Only arm for a load that belongs to the CURRENT url: on a re-mint the
    // nonce still carries the previous document's load, and arming on that would
    // start the window before the new document has had a chance to load at all.
    if (!blobUrl || loadedUrlRef.current !== blobUrl) return
    if (reportedRef.current) return
    const timer = setTimeout(() => {
      if (!reportedRef.current) setDocSilent(true)
    }, DOC_REPORT_GRACE_MS)
    return () => clearTimeout(timer)
  }, [loadNonce, blobUrl])
  // Visibility is gated on the FIRST document only, and deliberately NOT reset
  // when a new url lands. A re-mint (theme settle, content refetch, retry)
  // navigates the frame again, and re-hiding on every new url leaves the frame
  // blank until the next `load` fires — a document that is already rendering
  // must not be taken away from the reader to cover a swap it cannot see. A
  // brief engine canvas during that swap is the lesser cost.
  const [everLoaded, setEverLoaded] = useState(false)
  // Bridge: push anchored highlights into the iframe, surface in-iframe text
  // selections (-> popover) and highlight clicks (-> flash the sidebar row).
  const { scrollToAnchor, onIframeLoad } = useCommentBridge({
    iframeRef, comments: comments ?? [], onSelect, onOpenThread, activeId, unreadRootIds,
  })
  useEffect(() => {
    if (scrollToCommentId?.id) scrollToAnchor(scrollToCommentId.id)
  }, [scrollToCommentId, scrollToAnchor])
  // Links in the page open through the host after a real click in this frame
  // (the frame itself grants no popups), or through the button it returns.
  const linkChip = useFrameLinkBridge([iframeRef])
  // A frame sized to its document cannot scroll to its own `#section` links, so
  // the page around it does. A side panel's fixed-height frame scrolls itself.
  useFrameFragmentScroll(iframeRef, !heightStyle)
  // Whether a chat took the last button's text. Said beside this frame: full screen
  // or a phone's side panel covers the page's toast, and some pages have none.
  const [action, setAction] = useState<{ taken: boolean | 'failed' } | null>(null) // an object: each press starts its time over
  const inView = !useLocalCrewHidden() && shown
  useEffect(() => {
    setAction(null)
    if (!inView) return
    function onMessage(e: MessageEvent) {
      if (!iframeRef.current || e.source !== iframeRef.current.contentWindow) return
      if (e.data?.type !== 'mc-widget-action') return
      // Only for a press in this frame; a script's message without one gets no notice either. Once somebody has
      // pressed there, the script can still take the focus and pass with their next keys, so nothing is ever sent.
      if (!hasGesture(iframeRef.current)) return
      const taken = offerWidgetAction(e.data)
      if (taken !== null) setAction({ taken })
    }
    window.addEventListener('message', onMessage)
    return () => window.removeEventListener('message', onMessage)
  }, [inView, chatClosed, slug])
  useEffect(() => {
    if (action?.taken !== true) return
    const timer = setTimeout(() => setAction(null), BANNER_AUTO_HIDE_MS)
    return () => clearTimeout(timer)
  }, [action])
  // In the layout flow, so it covers none of the document.
  const notice = action && (action.taken === 'failed' ? (
    // No hand-off: the page's form and an unsent comment beside it would be lost.
    <ErrorNotice className="mb-2 shrink-0" onDismiss={() => setAction(null)} message={i18nT('components.artifactBody.widget_action_no_composer')} />
  ) : (
    <StatusNotice tone="info" className="mb-2 shrink-0" onDismiss={() => setAction(null)}
      message={action.taken ? i18nT('components.webPreviewPanel.annotate_added_ack')
        : chatClosed ? i18nT('components.artifactBody.widget_action_chat_closed') : i18nT('components.artifactBody.widget_action_no_composer')} />
  ))
  return (<div className="flex flex-col" style={heightStyle}>
    {noticeSlot ? createPortal(notice, noticeSlot) : notice}
    {/* The side panel's heightStyle still wins outright — that surface fits a
        fixed pane and scrolls inside it. On the full page the wrapper takes no
        height of its own: the frame it contains is exactly its document's height,
        so a floor here would put a short artifact in a taller frame and bring
        back the nested scroll on a phone. The placeholder/failure box is the one
        case with no document to size against. */}
    <div
      className="relative rounded-xl border border-border bg-card overflow-hidden"
      style={heightStyle ? { flex: '1 1 0', minHeight: 0 } : {
        ...(blobUrl ? {} : { minHeight: NO_DOCUMENT_BOX_HEIGHT }),
        ...previewStyle,
      }}
    >
      {/* Two shapes for the same notice, because the two situations read very
          differently. With a document still showing, the notice OVERLAYS it: a
          failed re-mint must not displace what the user is reading. With no
          document at all, the same overlay is a thin strip along the top of an
          empty box, which reads as a broken page rather than a failed load — so
          it centres instead.

          Two COPIES too, because only one of the states is a known failure.
          `failed` means the mint itself failed, so asserting a render failure is
          accurate and the action is honestly a retry. `docSilent` means the frame
          navigated to something that is not ours, and from outside the opaque
          sandbox an engine renavigation onto a spent url (a failure) is
          indistinguishable from the page moving itself in place (see
          DOC_REPORT_GRACE_MS). The copy must not assert a failure the surface cannot
          verify, and the action — the same re-mint — is labeled by what it does
          for the user (bring the artifact back), not as a "retry" of an error
          they may not have had. `failed` wins when both are set: a known failed
          mint is the more specific diagnosis. */}
      {(failed || docSilent || loadSilent) && (
        <div
          className={
            blobUrl
              ? 'absolute top-0 left-0 right-0 z-10 px-6 py-3 flex flex-wrap items-center gap-3 text-text bg-bg-elevated/95 border-b border-border'
              : 'absolute inset-0 z-10 flex flex-wrap items-center justify-center gap-3 text-text'
          }
        >
          {/* The live region is the text span, not the container: a region
              holding the button would re-announce the control's name as status
              prose on every state flip (implicit aria-atomic). While a re-mint
              is in flight it carries the existing "Rendering…" string so a
              screen-reader user who pressed the action hears that something
              happened — the visual disabled state alone is silent to AT. */}
          {failed && tooLarge && !pending ? (
            <ErrorNotice
              variant="inline"
              askAgent
              testId="artifact-body-too-large"
              className="min-w-0"
              message={i18nT(downloadFailed
                ? 'components.markdownPanel.download_failed'
                : 'components.artifactBody.too_large')}
            />
          ) : failed && !pending ? (
            // The mint request itself was rejected — a read failure with nothing
            // in this subtree to lose, so the hand-off is on. `docSilent` is a
            // status about a frame that did not report, not a failure, and keeps
            // the live-region status text below.
            <ErrorNotice
              variant="inline"
              askAgent
              testId="artifact-body-mint-error"
              className="min-w-0"
              message={i18nT('components.artifactBody.could_not_render')}
            />
          ) : (
            <span role="status" className="min-w-0">
              {i18nT(pending
                ? 'components.artifactBody.rendering'
                : 'components.artifactBody.no_longer_showing')}
            </span>
          )}
          {/* The click is acknowledged by DISABLING the button, never by
              clearing `docSilent`: a re-mint can resolve with the same url
              string (a React no-op — no new `load`, so nothing would ever
              re-arm the silence window) or hang, and a notice cleared at click
              time would leave the reader on a dead frame with no affordance at
              all. The glyph branches with the copy: a reload arrow asserts the
              same failure the docSilent string just stopped claiming. Btn (the
              design-system button), not a raw `btn btn-sm` button: that class
              has no CSS behind it, and this control is the only recovery
              affordance the reader has — it must look pressable. */}
          {/* aria-disabled + aria-busy, not native disabled: a disabled button
              leaves the tab order, so a keyboard press of this recovery control
              would drop focus to the page while the re-mint runs. The guard
              ignores a second press; the class repeats the default disabled look
              (opacity-30) so busy looks unchanged. The click is still
              acknowledged by the busy state, per the note above. */}
          {failed && tooLarge && !pending ? (
            <Btn onClick={downloadContent}>
              <Download className="lucide-inline" />
              {i18nT('pages.artifactDetailPage.download')}
            </Btn>
          ) : (
            <Btn
              aria-disabled={pending || undefined}
              aria-busy={pending || undefined}
              className="aria-disabled:opacity-30 aria-disabled:cursor-not-allowed aria-disabled:active:scale-100"
              onClick={() => { if (!pending) retry() }}
            >
              {failed ? <RotateCw className="lucide-inline" /> : <Eye className="lucide-inline" />}
              {i18nT(failed
                ? 'components.artifactBody.retry'
                : 'components.artifactBody.show_artifact')}
            </Btn>
          )}
        </div>
      )}
      {blobUrl ? (
        <>
          {/* The frame is TRANSPARENT until its FIRST document reports load, with
              a themed panel underneath. Swapping the placeholder for the iframe
              the moment the URL arrives shows the browser's own canvas for the
              length of the document fetch — and some engines paint that canvas
              WHITE regardless of this element's background, which reads as a flash
              on every open. WidgetFrame already fades in on load for this reason;
              this is the same guard on the artifact frame. It covers the first
              load ONLY — see `everLoaded` for why a re-mint must not re-hide a
              document that is already rendering. */}
          {!everLoaded && (
            <div aria-hidden className="absolute inset-0 bg-card" />
          )}
          {/* eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- onLoad is a document-load lifecycle handler (it arms the silent-document watch and reveals the frame), not a user interaction; the frame's own content is what a keyboard reaches, and nothing here can be triggered from one */}
          <iframe
            ref={iframeRef}
            src={frameSrc}
            onLoad={() => {
              loadedUrlRef.current = blobUrl
              // Every load restarts the observation, not just a new url. The case
              // this exists for is the engine renavigating a SPENT url after a
              // successful render (a back/forward-cache eviction), so keeping a
              // previous document's report would skip the window exactly when it
              // is needed and leave a 404 in the frame with no affordance.
              reportedRef.current = false
              setDocSilent(false)
              setLoadNonce(n => n + 1)
              setEverLoaded(true)
              onFrameLoaded()
              onIframeLoad?.()
            }}
            sandbox={frame.sandbox}
            // The mark a listening host arms by (hooks/useTrackpadSwipe): only
            // a frame whose document carries the relay is ever told anything.
            data-wheel-relay={relayWheel ? '' : undefined}
            // NO clipboard-write delegation here, deliberately. These frames host
            // agent-generated HTML whose scripts run on load, so a delegated
            // permission would let one overwrite the user's clipboard with no Copy
            // action at all. Copying still works: lib/widgetSrcdoc.ts injects an
            // execCommand fallback that a real button press satisfies and a
            // gesture-less on-load script does not.
            className="w-full border-none bg-card"
            style={{
              ...(heightStyle ?? { height: frameHeight }),
              // iOS WebKit skips this frame's FIRST paint: measured on the
              // reporting device, the document loaded, its injected scripts ran,
              // it reported a correct 385px layout height, and it sat in a
              // visible 385px frame — painting nothing. Four unrelated
              // invalidations applied AFTER that state each made it appear (a
              // 1px resize, a transform toggle, an opacity flip, a display
              // toggle), so the engine had laid the document out and simply
              // never rasterized it. Promoting the frame to its own compositing
              // layer is the one remedy that needs no timing: the other three
              // have to be fired after load, and anything scheduled off a load
              // event is a race on a slow connection.
              transform: 'translateZ(0)',
              // `color-scheme` is cheap insurance on top: it tells the engine
              // which base canvas to paint for the embedded document before that
              // document's own CSS is parsed.
              colorScheme: theme,
              opacity: everLoaded ? 1 : 0,
              transition: 'opacity .12s ease',
            }}
            title={i18nT('components.artifactBody.artifact', { slug })}
          />
          {linkChip}
        </>
      ) : (
        !failed && (
          <div className="p-6 text-muted">{i18nT('components.artifactBody.rendering')}</div>
        )
      )}
    </div>
  </div>)
}

/** The URL the image bytes stream from. The server sets Content-Type, so the
 * browser renders it directly in an <img> / downloads it via an anchor — the
 * artifact JSON never carries base64. Slugs are already URL-safe, but encode
 * defensively so an unexpected character can't break the path. */
export function artifactAssetUrl(slug: string): string {
  return `/api/artifacts/${encodeURIComponent(slug)}/asset`
}

/** Renders an image artifact: the picture itself streamed from the asset URL,
 * plus a Download control pointing at the same URL. No editor, no iframe —
 * image is not an editable text kind, so it never reaches ArtifactBodyNative /
 * ArtifactBodyIframe. Reads the optional `image` metadata defensively: `alt`
 * drives the accessible description (falling back to the artifact name), and
 * `width`/`height` set the intrinsic aspect ratio so the layout doesn't jump
 * before the bytes arrive. Download names the file from `original_filename`,
 * or a slug + extension when that is absent. */
export const ArtifactBodyImage = memo(function ArtifactBodyImage({
  artifact, slug, heightStyle,
}: {
  artifact: Artifact
  slug: string
  /** Override the body height/min-height (side-panel fit), mirroring the other
   *  bodies. Falls back to the full-page reading height. */
  heightStyle?: React.CSSProperties
}) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const url = artifactAssetUrl(slug)
  // Blank or whitespace-only text is no description: it would leave the image,
  // and the button that wraps it, with no accessible name.
  const alt = artifact.image?.alt?.trim() || artifact.name?.trim() || ''
  const viewFullSize = i18nT('components.artifactBody.view_full_size')
  const viewHintId = useId()
  const downloadName =
    artifact.image?.original_filename || `${slug}.${artifact.image?.ext || 'png'}`
  // The asset endpoint can legitimately fail (missing sidecar, unreadable file,
  // a mime the read path refuses). Without this the user gets the browser's
  // broken-image glyph and no explanation on an otherwise healthy page.
  const [failed, setFailed] = useState(false)
  return (
    <div
      className="rounded-xl border border-border bg-card overflow-hidden flex flex-col"
      style={heightStyle ?? { minHeight: 480, height: 'calc(100vh - 240px)' }}
    >
      <div className="flex-1 min-h-0 flex items-center justify-center overflow-auto p-4">
        {failed ? (
          <div className="flex flex-col items-center gap-2 text-center">
            <ImageOff size={24} className="text-muted" aria-hidden="true" />
            {/* Read failure of a stored image; the viewer holds no draft, so the hand-off is on. */}
            <ErrorNotice
              variant="inline"
              askAgent
              testId="artifact-body-image-error"
              message={i18nT('components.artifactBody.image_could_not_be_loaded')}
            />
          </div>
        ) : (
          /* A button around the image opens it in the app-wide image viewer
             (zoom and pan), the same one a chat image opens: fit-to-view is
             the only size this body can show, and a large screenshot's small
             text is unreadable at it (#28760). A button, not a click on the
             <img>, so a keyboard reaches it too. The button takes its name
             from the image's `alt`, so a screen reader still hears what the
             image is, and "View full size" is its description through a
             visually hidden line (`title` alone is not read reliably). With
             no text to name the image at all, "View full size" is the name. */
          <>
          <span id={viewHintId} hidden>{viewFullSize}</span>
          <button
            type="button"
            className="w-full h-full flex items-center justify-center p-0 border-none bg-transparent cursor-zoom-in rounded focus-visible:outline-2 focus-visible:outline-accent"
            title={viewFullSize}
            {...(alt ? { 'aria-describedby': viewHintId } : { 'aria-label': viewFullSize })}
            data-testid="artifact-body-image-open"
            onClick={(e) => { const img = e.currentTarget.querySelector('img'); if (img) dispatchLightbox(img) }}
          >
            {/* eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- onError is an image-load lifecycle handler (degrade to the "could not be loaded" notice), not a user interaction */}
            <img
              src={url}
              alt={alt}
              width={artifact.image?.width}
              height={artifact.image?.height}
              loading="lazy"
              className="max-w-full max-h-full object-contain"
              draggable={false}
              // The viewer's Download names the file from this, as the body's own Download does.
              data-lightbox-filename={downloadName}
              onError={() => setFailed(true)}
            />
          </button>
          </>
        )}
      </div>
      <div className="flex items-center justify-between gap-2 border-t border-border px-4 py-2 text-sm text-muted">
        <span className="flex items-center gap-1.5 min-w-0">
          <ImageIcon size={14} className="shrink-0" />
          <span className="truncate">{downloadName}</span>
        </span>
        <a
          href={url}
          download={downloadName}
          className="flex items-center gap-1.5 rounded-md border border-border px-2 py-1 text-text hover:border-border-strong transition-colors shrink-0"
        >
          <Download size={14} /> {i18nT('pages.artifactDetailPage.download')}
        </a>
      </div>
    </div>
  )
})
