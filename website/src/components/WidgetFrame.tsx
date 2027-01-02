import { useState, useRef, useEffect, useMemo, useCallback, useContext, type RefObject } from 'react'
import { WidgetFrameProfileContext, widgetFramePolicy } from './widgetFrameProfile'
import { widgetHeightKey, getWidgetHeight, setWidgetHeight, estimateWidgetHeight, clampFrameHeight } from '../utils/widgetHeights'
import { Maximize2, Minimize2, ExternalLink, Download, RotateCw, Eye } from 'lucide-react'
import { Btn, IconButton, IconButtonGroup } from './ui'
import { RemountOnHostMove } from './AdoptPaneHost'
import { useTheme } from '../hooks/useTheme'
import { AGENT_PAGE_SANDBOX, POPOUT_FRAME_ATTR, appendPopoutFrameLoader, appendPopoutLinkBridge, buildSrcdoc, readThemeVars } from '../lib/widgetSrcdoc'
import { openBlobPopout, openMintedPopout } from '../lib/widgetPopoutWindow'
import { isRelayedPane, withoutPaneBase } from '../lib/basePath'
import { analyzeWidgetComplexity } from '../lib/widgetComplexity'
import { useWidgetArtifact, WidgetArtifactTitle, WidgetStarButton } from './WidgetArtifact'
import ErrorNotice from './ErrorNotice'
import StatusNotice from './StatusNotice'
import { isDesktopAppPane } from '../lib/hostRelay'
import { openPopout as openArtifactPopout } from '../utils/artifactPopout'

import { i18nT } from '../i18n/t'
import { useSandboxDoc } from '../hooks/useSandboxDoc'
import { useFrameSrc } from '../hooks/useFrameSrc'
import { useFrameAliveRecovery } from '../hooks/useFrameAliveRecovery'
import { useFrameLinkBridge } from '../hooks/useFrameLinkBridge'
import { blockedLinkFor, type BlockedLink } from './blockedLinkRecords'
import { useSilentLoadWatch } from '../hooks/useSilentLoadWatch'
import { useNearViewport } from '../hooks/useNearViewport'
import { useWidgetKit } from '../hooks/useWidgetKit'
import { htmlUsesKit } from '../lib/widgetKit'
import { offerWidgetAction } from '../lib/widgetAction'
import { htmlNamesIcons, useWidgetIconInliner } from '../hooks/useWidgetIconInliner'
import { registerModuleStateReset } from '../lib/moduleStateReset'

// Height shrinks are deferred this long. A reload / Tailwind JIT reflow briefly
// reports a smaller height before the content settles; applying it immediately
// collapses-then-regrows the row, which accumulates into a growing gap at the
// bottom (see the height message handler).
const HEIGHT_SHRINK_DEBOUNCE_MS = 250

// A JUMP (↑ button / search / nav) lands several widgets near the viewport in
// the same commit. Building each widget's Tailwind iframe is a synchronous,
// frame-dropping burst, so a batch building together stacks their JITs into one
// long task. During a jump we therefore stagger each widget in the batch onto
// its own macrotask. Manual scroll has no jump signal, so widgets build
// immediately as they near the viewport (one at a time, amortized across
// frames) — building during the scroll means the content is ready by the time
// it stops, with no skeleton→iframe flash on settle.
// COUPLING (read before changing this number): the scroll convergence polls in
// `utils/searchScroll.ts` must outlast this delay, or a jump to a widget row
// settles before the iframe has grown and lands off-target. `MIN_QUIET_MS` there
// is calibrated above this value, and `searchScroll.coupling.test.ts` fails if
// that relationship is ever broken — so raising this delay is safe, it will tell
// you if the poll needs to follow. Exported for that assertion.
export const PROGRAMMATIC_BUILD_DELAY_MS = 450
let lastProgrammaticScrollAt = 0
if (typeof window !== 'undefined') {
  window.addEventListener('mc-chat-scroll-jump', () => { lastProgrammaticScrollAt = Date.now() })
}
const BUILD_STAGGER_MS = 120
// The stagger slot is capped so the worst-case build wait stays bounded.
// Without a ceiling a batch of N widgets pushes the last one's build out by
// N * BUILD_STAGGER_MS, making the worst-case build wait unknowable, and the
// scroll convergence poll cannot be calibrated against an unbounded number (a
// target in a late slot stays static past the poll's quiet window, settles
// early, then resizes and moves off-target). Capping the slot bounds it:
// beyond this many widgets the tail of the batch shares the last slot, which
// still spreads the JIT cost across several tasks without making the deadline
// unbounded. Exported so the cap's effect on the actual delay is testable, not
// just its value.
export const MAX_STAGGER_SLOTS = 3
/**
 * Worst-case delay from a programmatic jump to a widget in that batch having
 * built. `utils/searchScroll.ts` calibrates `MIN_QUIET_MS` above this, and
 * `searchScroll.coupling.test.ts` fails if that relationship breaks — so both
 * numbers here are safe to change, CI will tell you if the poll must follow.
 */
export const MAX_WIDGET_BUILD_WAIT_MS =
  PROGRAMMATIC_BUILD_DELAY_MS + MAX_STAGGER_SLOTS * BUILD_STAGGER_MS

/**
 * Stagger delay for the widget in slot `slot` of a jump batch, measured from
 * `baseWait`.
 *
 * Extracted and exported ONLY so the cap is directly testable: with the
 * expression inlined, deleting the `Math.min` left every coupling test green
 * (they assert the constants' relationship, not the arithmetic that uses them)
 * while late-slot widgets silently went back to building after convergence had
 * already settled. `staggeredBuildWait` is asserted to plateau beyond the cap.
 */
export function staggeredBuildWait(baseWait: number, slot: number): number {
  return baseWait + Math.min(slot, MAX_STAGGER_SLOTS) * BUILD_STAGGER_MS
}
// Stable empty list for a frame with no link bridge, so the hook's input never churns.
const NO_FRAMES: ReadonlyArray<RefObject<HTMLIFrameElement | null>> = []
let jumpBuildSlot = 0
let jumpBuildResetAt = 0
/** Test seam: no scroll jump seen and no build slot taken, as at load. */
function __resetWidgetBuildTimingForTests(): void {
  lastProgrammaticScrollAt = 0
  jumpBuildSlot = 0
  jumpBuildResetAt = 0
}
registerModuleStateReset(__resetWidgetBuildTimingForTests)


interface WidgetFrameProps {
  html: string
  title?: string
  /** Explicit slug attribute on `<mcwidget slug="...">`. When the agent
   * re-emits a previously-saved artifact it MUST include this attribute so
   * the impression binds to the same artifact. For brand-new emissions the
   * agent may omit it and we derive a stable slug from `messageTs + html`
   * instead. */
  slug?: string
  /** Parent message timestamp. Threaded through from AssistantMessage so
   * widgets without an explicit slug get a stable, location-anchored
   * identity that survives refreshes and prevents save-then-refresh
   * duplicate creation. */
  messageTs?: string
  /** Chat slot this widget was rendered in. Used to attribute a
   * fallback-created artifact to its session and to refresh the in-session
   * Artifacts tab after a star/unstar. Absent for embedded/detached renders. */
  slotKey?: string
  /** The reply's blocked-link records: the frame never opens a link that
   * matches one, the way the reply's own text draws it as its chip. */
  blockedLinks?: readonly BlockedLink[]
  /** The reply is still streaming, so its records are not known yet: the frame
   * opens no web link until they are. */
  linksPending?: boolean
}

const NO_BLOCKED: readonly BlockedLink[] = []

/** In a kept host that moves (the chat's side panel across a fold), the browser
 *  reloads this frame onto its spent single-use document URL, a 404, so the
 *  widget starts over with a new document instead (`RemountOnHostMove`). */
export default function WidgetFrame(props: WidgetFrameProps) {
  return <RemountOnHostMove><WidgetDocumentFrame {...props} /></RemountOnHostMove>
}

function WidgetDocumentFrame({ html, title = 'Widget', slug, messageTs, slotKey, blockedLinks = NO_BLOCKED, linksPending = false }: WidgetFrameProps) {
  // Re-read theme CSS vars whenever the resolved theme, active color theme,
  // or themeVersion counter changes. themeVersion is the trigger for
  // in-place custom-theme edits via the theme editor: the slug stays the
  // same but the injected CSS values change, so theme/colorTheme alone
  // wouldn't fire the memo. useTheme bumps themeVersion on every
  // loadCustomThemes completion and on every applyTheme.
  const { theme, colorTheme, themeVersion } = useTheme()
  // `chat` unless a warm welcome brief wraps this widget (widgetFrameProfile.ts).
  const policy = widgetFramePolicy(useContext(WidgetFrameProfileContext))
  const iframeRef = useRef<HTMLIFrameElement>(null)
  const containerRef = useRef<HTMLDivElement>(null)
  const [expanded, setExpanded] = useState(false)
  // Why the last "Open in new tab" showed nothing: the window was refused, or
  // its document could not be minted.
  const [popoutNotice, setPopoutNotice] = useState<'blocked' | 'failed' | null>(null)
  const [actionTaken, setActionTaken] = useState<ReturnType<typeof offerWidgetAction>>(null)
  // Two-stage reveal. The IntersectionObserver marks the widget "near" the
  // viewport; the expensive iframe build (Tailwind CDN runtime + JIT, on the
  // parent's main thread) is normally done as soon as it's near — cheap for a
  // single widget during a manual scroll. But right after a chat JUMP we delay
  // it (see PROGRAMMATIC_BUILD_DELAY_MS) so a span full of widgets doesn't all
  // build in the same frame. `visible` is one-way false→true; the chat
  // virtualizer unmounts the whole row to actually free the iframe.
  const [visible, setVisible] = useState(false)

  const near = useNearViewport(containerRef)

  useEffect(() => {
    if (visible || !near) return
    const now = Date.now()
    // Manual scroll (and tests): build immediately as the widget nears the
    // viewport, so it's ready by the time scrolling stops — no skeleton→iframe
    // flash on settle.
    const baseWait = lastProgrammaticScrollAt + PROGRAMMATIC_BUILD_DELAY_MS - now
    if (baseWait <= 0) {
      setVisible(true)
      return
    }
    // Jump path: stagger this batch so the widgets don't all JIT in one task.
    // A fresh batch (no jump within the last delay window) resets the counter.
    if (now > jumpBuildResetAt) jumpBuildSlot = 0
    const slot = jumpBuildSlot++
    jumpBuildResetAt = now + PROGRAMMATIC_BUILD_DELAY_MS
    const wait = staggeredBuildWait(baseWait, slot)
    const id = setTimeout(() => setVisible(true), wait)
    return () => clearTimeout(id)
  }, [near, visible])
  // Measured heights live in `utils/widgetHeights` — ONE map, one debounce timer,
  // one persist. Two modules each holding their own map and each persisting a
  // whole-map overwrite of the same storage key would erase each other's fresh
  // entries, whichever flushed last. This frame lays out at its container's
  // width, so it takes the default key space; a caller measuring at a different
  // width takes its own.
  const key = useMemo(() => widgetHeightKey(html), [html])
  const [height, setHeight] = useState(() => clampFrameHeight(getWidgetHeight(key) ?? estimateWidgetHeight()))
  // Mirror of `height` so the message handler (wired once per `key`) can
  // compare against the live value, plus a timer used to defer shrinks.
  const heightRef = useRef(height)
  heightRef.current = height
  const shrinkTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  // eslint-disable-next-line react-hooks/exhaustive-deps
  const themeVars = useMemo(() => readThemeVars(), [theme, colorTheme, themeVersion])

  // Analyze widget complexity to decide rendering path. Cached per html content.
  const complexity = useMemo(() => analyzeWidgetComplexity(html), [html])

  // A widget that names Lucide icons waits for the on-demand icon module, and a
  // fragment with the `kc` root class waits for the kit chunk (lib/widgetKit.ts),
  // so its frame is built once, with both in it.
  const icons = useWidgetIconInliner(useMemo(() => htmlNamesIcons(html), [html]))
  const widgetKit = useWidgetKit(useMemo(() => htmlUsesKit(html), [html]))
  const buildable = visible && icons.ready && widgetKit.ready

  const srcdoc = useMemo(
    () => buildable ? buildSrcdoc({
      html,
      themeVars,
      mode: theme,
      includeHeightReporter: true,
      // Chat: links open through the host (useFrameLinkBridge below, or the
      // popped-out tab's own bridge); the frame itself grants no popups.
      // Welcome: no bridge, no CDN script origin (widgetFrameProfile.ts).
      ...policy.srcdoc,
      // Heavy widgets get an in-iframe indicator so a perceptible Tailwind
      // compile reads as progress rather than a broken render. The label is
      // passed in because the iframe cannot reach the parent's i18n catalog.
      showLoadingOverlay: complexity.needsProgressIndicator,
      loadingLabel: i18nT('components.widgetFrame.rendering'),
      // Answers the host's ping, so a reload onto the spent url is re-minted.
      aliveReply: true,
      inlineIcons: icons.inline,
      widgetKit: widgetKit.kit,
    }) : '',
    [html, themeVars, theme, buildable, complexity.needsProgressIndicator, policy, icons.inline, widgetKit.kit],
  )

  // Blob URL — only created once the frame can be built
  // See hooks/useSandboxDoc.ts: the frame loads a gateway-served document
  // rather than a `blob:` URL, and the previous document survives both an
  // in-flight and a failed re-mint.
  const { url: blobUrl, failed: mintFailed, pending: mintPending, retry: retryMint } = useSandboxDoc(
    buildable ? srcdoc : null,
  )
  // Later documents replace the first in place (hooks/useFrameSrc.ts).
  const frameSrc = useFrameSrc(iframeRef, blobUrl)
  // The browser can reload this frame by itself onto its spent url: re-mint when
  // the document stops answering (AGENT_PAGE_SANDBOX grants scripts).
  useFrameAliveRecovery(iframeRef, blobUrl, true, retryMint)
  const refuseLink = useCallback(
    (url: string) => linksPending || blockedLinkFor(url, blockedLinks) !== null,
    [linksPending, blockedLinks],
  )
  const linkChip = useFrameLinkBridge(policy.linkBridge ? [iframeRef] : NO_FRAMES, undefined, undefined, undefined, refuseLink)
  // Fade the iframe in once its document loads, so the reveal is a soft fade
  // instead of an abrupt blink-then-appear. Reset to false whenever a new blob
  // is built (first reveal, theme change, content rebuild) so each fresh render
  // fades in too.
  // Gated on the FIRST load only, and deliberately never reset when the document
  // is rebuilt. Re-hiding on every new srcdoc leaves the frame blank until the
  // next `load` fires; with the document now minted over the network (rather than
  // a local blob:) that gap is a real round trip, long enough on a phone reaching
  // the gateway through a tunnel to read as the widget vanishing after it had
  // already rendered — and permanent if a further rebuild lands first. Same
  // reasoning as ArtifactBody's `everLoaded`; keep the two in step.
  const [iframeLoaded, setIframeLoaded] = useState(false)
  // A mint can succeed (blobUrl in hand) while the frame never fires `load` —
  // an engine that navigates but never rasterizes. Without a watch the frame
  // stays at opacity 0 forever with no notice. `silent` arms the same recovery
  // affordance mintFailed uses; the reveal below also un-hides the frame so a
  // slow-but-eventual document is never trapped invisible. Same affordance
  // ArtifactBody carries; keep the four in step.
  const { silent: loadSilent, onLoaded: onFrameLoaded } = useSilentLoadWatch(blobUrl)

  useEffect(() => {
    const handler = (e: MessageEvent) => {
      if (!iframeRef.current || e.source !== iframeRef.current.contentWindow) return
      if (e.data?.type === 'mc-widget-height' && typeof e.data.height === 'number') {
        // Bounded at both ends by the shared clamp. Chat frames have always been
        // self-sizing off this same report with no bound at all, so a
        // viewport-coupled document could grow one without limit here.
        const h = clampFrameHeight(e.data.height)
        // No-op when the clamped height is unchanged. An animated widget can
        // post the same height every frame; without this guard each report
        // re-ran applyHeight → persistHeightCache (synchronous localStorage
        // write), a per-frame main-thread stall that showed up as scroll jank.
        if (h === heightRef.current) {
          if (shrinkTimerRef.current) { clearTimeout(shrinkTimerRef.current); shrinkTimerRef.current = null }
          return
        }
        const applyHeight = (next: number) => {
          heightRef.current = next
          setHeight(next)
          setWidgetHeight(key, next)
        }
        // A pending shrink is always superseded by the newest reading.
        if (shrinkTimerRef.current) { clearTimeout(shrinkTimerRef.current); shrinkTimerRef.current = null }
        if (h > heightRef.current) {
          // Growth applies immediately.
          applyHeight(h)
        } else {
          // Defer shrinks. A reload / Tailwind JIT reflow briefly reports a
          // smaller height before the content settles; applying it at once
          // collapses-then-regrows the row, and at the bottom (where the
          // follow-pin and overflow-anchor both write scrollTop) that leaves a
          // residual gap which accumulates over repeated reloads. Only shrink
          // once the smaller height holds.
          shrinkTimerRef.current = setTimeout(() => {
            shrinkTimerRef.current = null
            applyHeight(h)
          }, HEIGHT_SHRINK_DEBOUNCE_MS)
        }
      }
      // A welcome widget never reaches the composer (widgetFrameProfile.ts).
      if (e.data?.type === 'mc-widget-action' && policy.widgetActions) setActionTaken(offerWidgetAction(e.data))
    }
    window.addEventListener('message', handler)
    return () => {
      window.removeEventListener('message', handler)
      // The virtualizer can unmount this widget row (it leaves the window)
      // while a deferred shrink is still pending; clear it so it can't fire
      // applyHeight → setHeight / setWidgetHeight / persist after unmount.
      if (shrinkTimerRef.current) { clearTimeout(shrinkTimerRef.current); shrinkTimerRef.current = null }
    }
  }, [key, policy])

  // The artifact this widget is: its slug, whether it exists and is starred, and
  // the star action. Shared with the markdown-bodied widget (`WidgetArtifact`).
  const artifact = useWidgetArtifact({ body: html, title, slug, messageTs, slotKey })

  const { existingSlug, recheckExisting } = artifact
  const openInNewTab = useCallback(async () => {
    // A crew's pane in the desktop app runs on the crew's port, and the desktop
    // app refuses a window for a blob that port made. So open the widget's own
    // artifact in the artifact pop-out, which the hub frames. Only a derived slug
    // proves that artifact holds this body; a welcome widget is never shown on an
    // artifact page. With no such artifact the refusal below still says so.
    if (isDesktopAppPane() && policy.saveAsArtifact && !slug) {
      const artifactSlug = existingSlug ?? await recheckExisting()
      if (artifactSlug) {
        openArtifactPopout(artifactSlug)
        return
      }
    }
    // The tab holds the widget as its own minted /sandbox-doc/ document, not as
    // srcdoc: a srcdoc (and the blob: page around it) runs under the dashboard's
    // script policy, which a fetched document does not inherit. The frame in the
    // transcript has already spent its single-use url, so the tab gets a new one,
    // minted after the tab opens (lib/widgetPopoutWindow.ts says why).
    // A relayed crew pane keeps srcdoc: its tab is an opaque blob: page, which
    // the served document's frame-ancestors refuses, and the pane's own policy
    // keeps inline script (pane_csp, dashboard/instance_pane_relay_route.py).
    const relayed = isRelayedPane()
    // Build the wrapper via DOM API instead of template literals: the browser
    // handles attribute escaping and HTML serialization, so LLM-generated
    // srcdoc/title can't break out of the document. The blob page sandboxes
    // the inner iframe so its origin doesn't grant LLM content access to the
    // parent app's cookies/storage.
    const doc = document.implementation.createHTMLDocument(title)
    // Set the title through the setter too: createHTMLDocument's title arg
    // creates the <title> element in jsdom/browsers, but happy-dom ignores it.
    // The setter creates + text-assigns <title> on every engine, and the
    // browser HTML-escapes the text on serialization (the XSS guard this
    // popout relies on).
    doc.title = title
    const charsetMeta = doc.createElement('meta')
    charsetMeta.setAttribute('charset', 'utf-8')
    doc.head.insertBefore(charsetMeta, doc.head.firstChild)
    doc.body.style.margin = '0'
    doc.body.style.height = '100vh'
    const iframe = doc.createElement('iframe')
    iframe.setAttribute('sandbox', AGENT_PAGE_SANDBOX)
    // Scrubbed of the pane's base (its live capability), as useSandboxDoc does.
    if (relayed) iframe.setAttribute('srcdoc', withoutPaneBase(srcdoc))
    // No src yet: the tab's frame loader sets it once the document is minted.
    else iframe.setAttribute(POPOUT_FRAME_ATTR, '')
    iframe.style.width = '100%'
    iframe.style.height = '100%'
    iframe.style.border = 'none'
    doc.body.appendChild(iframe)
    if (!relayed) appendPopoutFrameLoader(doc)
    // The tab's own link bridge: the widget's links post to this wrapper, which
    // opens them after a real click in the frame. A fixed same-origin file; no
    // widget content. A welcome widget has no link bridge, popped out or not.
    if (policy.linkBridge) {
      appendPopoutLinkBridge(doc, i18nT('hooks.frameLinkBridge.openHost', { host: '%HOST%' }))
    }

    const html = `<!DOCTYPE html>\n${doc.documentElement.outerHTML}`
    // A refused window or mint says so: without this the click does nothing visible.
    const outcome = relayed
      ? (openBlobPopout(html) ? 'opened' : 'blocked')
      : await openMintedPopout(html, srcdoc)
    setPopoutNotice(outcome === 'opened' ? null : outcome)
  }, [srcdoc, title, policy, slug, existingSlug, recheckExisting])

  const downloadAsHtml = useCallback(() => {
    // Note: downloaded HTML runs with file:// origin when opened locally.
    // This is expected for an explicit download action — the user chose
    // to save the file. The content is LLM-generated, same as any code
    // the agent writes to disk.
    const blob = new Blob([srcdoc], { type: 'text/html' })
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = `${title.replace(/[^a-zA-Z0-9-_ ]/g, '')}.html`
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    setTimeout(() => URL.revokeObjectURL(a.href), 60_000)
  }, [srcdoc, title])

  return (
    <div
      ref={containerRef}
      data-fills-bubble=""
      className={`mc-md-chrome group my-2 transition-colors ${expanded ? 'fixed inset-4 z-[100] flex flex-col rounded-xl border border-border bg-card overflow-hidden shadow-2xl' : ''}`}
    >
      {!buildable ? (
        /* Skeleton — mirrors the visible layout (same header bar + a reserved
           body of the cached iframe height) so the row keeps EXACTLY the same
           height when the iframe later mounts. Reserving only the iframe height
           (without the header) made the row grow by the header's height on
           becoming visible, which showed as a scroll-up "jump" as each widget
           entered from the top. */
        <>
          <div className="flex items-center justify-between px-3 py-2">
            <span className="text-[13px] font-medium text-muted truncate">{title}</span>
          </div>
          <div aria-hidden style={{ height }} />
        </>
      ) : (<>
      <div className={`flex items-center justify-between px-3 py-2 ${expanded ? 'border-b border-border bg-bg-elevated' : ''}`}>
        <WidgetArtifactTitle title={title} artifact={artifact} />
        <IconButtonGroup reveal={!expanded}>
          {/* A welcome widget is not saved: an artifact page would draw it under the chat profile. */}
          {policy.saveAsArtifact && <WidgetStarButton artifact={artifact} />}
          <IconButton onClick={downloadAsHtml} aria-label={i18nT('components.widgetFrame.download_as_html')}>
            <Download size={12} />
          </IconButton>
          <IconButton onClick={() => { void openInNewTab() }} aria-label={i18nT('components.widgetFrame.open_in_new_tab')}>
            <ExternalLink size={12} />
          </IconButton>
          <IconButton onClick={() => setExpanded(!expanded)} aria-label={expanded ? i18nT('components.widgetFrame.minimize') : i18nT('components.widgetFrame.expand')}>
            {expanded ? <Minimize2 size={12} /> : <Maximize2 size={12} />}
          </IconButton>
        </IconButtonGroup>
      </div>

      {/* A refused popout leaves nothing to destroy, so the hand-off is safe. */}
      {popoutNotice && (
        <ErrorNotice
          askAgent
          className="mx-3 my-2"
          message={i18nT(popoutNotice === 'blocked' ? 'components.widgetFrame.popout_blocked' : 'components.widgetFrame.popout_failed')}
          onDismiss={() => setPopoutNotice(null)}
        />
      )}

      {actionTaken === false && (
        <StatusNotice tone="info" className="mx-3 my-2" onDismiss={() => setActionTaken(null)}
          message={i18nT('components.artifactBody.widget_action_no_composer')} />
      )}
      {/* No hand-off: a form in the widget would be lost. */}
      {actionTaken === 'failed' && (
        <ErrorNotice className="mx-3 my-2" onDismiss={() => setActionTaken(null)}
          message={i18nT('components.artifactBody.widget_action_no_composer')} />
      )}

      {mintFailed && <div className="px-3 py-2 flex items-center gap-3 text-text">
        <span>{i18nT('components.widgetFrame.could_not_render')}</span>
        {/* Btn, not a raw `btn btn-sm` button: that class has no CSS behind it,
            so the recovery control rendered as bare text. */}
        <Btn
          disabled={mintPending}
          onClick={retryMint}
        >
          <RotateCw className="lucide-inline" />
          {i18nT('components.widgetFrame.retry')}
        </Btn>
      </div>}

      {/* Silent load: the mint succeeded but the frame never reported `load`
          within the grace window, so it is showing an empty box. Distinct from
          mintFailed (a known read failure) — this is a frame that did not
          report, so the copy does not assert a failure and the action is
          labeled by what it does (bring the widget back), matching
          ArtifactBody's docSilent branch.

          Guarded on `loadSilent && !mintFailed`, NOT on `!iframeLoaded`:
          `loadSilent` is cleared by `onFrameLoaded` on every real load, so it is
          already false whenever the current document loaded. `iframeLoaded`, by
          contrast, is set once on the FIRST load and never reset (it gates the
          fade-in), so a silent RE-mint after a good first render leaves it true
          — and an `!iframeLoaded` guard would then suppress the very notice this
          exists for. `mintFailed` still wins, so a known read failure shows the
          retry row above rather than this cause-neutral one. */}
      {loadSilent && !mintFailed && <div className="px-3 py-2 flex items-center gap-3 text-text">
        <span role="status">{i18nT('components.artifactBody.no_longer_showing')}</span>
        {/* Eye + "Show artifact", NOT a reload arrow + "Retry": a silent load is
            a frame that did not report, not a known failure, so the recovery
            must not assert an error the surface cannot verify. This matches
            ArtifactBody's docSilent branch exactly — one recovery affordance
            for the one silent-load situation across every consumer. */}
        <Btn
          disabled={mintPending}
          onClick={retryMint}
        >
          <Eye className="lucide-inline" />
          {i18nT('components.artifactBody.show_artifact')}
        </Btn>
      </div>}

      {/* While the document URL is in flight the row must keep the height the
          skeleton reserved. Rendering nothing here collapsed the row to its
          header for a full round trip and then regrew it — the exact scroll
          jump the skeleton above was built to prevent, now reachable on every
          widget because the url arrives over the network instead of instantly. */}
      {!blobUrl && !mintFailed && <div aria-hidden style={{ height: expanded ? '100%' : height }} />}

      {blobUrl && <div className={expanded ? 'relative flex-1 min-h-0 bg-card' : 'relative'}>
        {/* Parent-side progress indicator. REQUIRED in addition to the in-iframe
            overlay: the iframe below renders at opacity 0 until its onLoad
            fires, so anything inside it is invisible during exactly the window
            where the user is most likely to think the widget is broken. Only
            shown for widgets heavy enough for that window to be perceptible. */}
        {!iframeLoaded && complexity.needsProgressIndicator && (
          <div
            // Pinned to the TOP, not centred. The height reporter grows this box
            // to the widget's full height (measured: 200px -> 1781px), and a
            // centred indicator drifts below the fold — mounted but invisible,
            // which is the very failure this is meant to prevent.
            className="absolute inset-0 z-10 flex items-start justify-center gap-2 rounded bg-card pt-6 text-[12px] text-muted"
            style={{ height: expanded ? '100%' : height }}
          >
            <span
              className="inline-block h-4 w-4 animate-spin rounded-full border-2 border-border motion-reduce:animate-none"
              style={{ borderTopColor: 'var(--accent)' }}
              aria-hidden
            />
            {i18nT('components.widgetFrame.rendering')}
          </div>
        )}
        {/* onLoad is a frame-load lifecycle handler (fade the iframe in), not a
            user interaction; the rule flags onLoad regardless. */}
        {/* eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions */}
        <iframe
          ref={iframeRef}
          src={frameSrc}
          onLoad={() => { setIframeLoaded(true); onFrameLoaded() }}
          sandbox={AGENT_PAGE_SANDBOX}
          // NO clipboard-write delegation here, deliberately. These frames host
          // agent-generated HTML whose scripts run on load, so a delegated
          // permission would let one overwrite the user's clipboard with no Copy
          // action at all. Copying still works: lib/widgetSrcdoc.ts injects an
          // execCommand fallback that a real button press satisfies and a
          // gesture-less on-load script does not.
          className="w-full border-none bg-card transition-opacity duration-200 ease-out motion-reduce:transition-none"
          style={{
            height: expanded ? '100%' : height,
            // Same compositing promotion the artifact frame carries, for the same
            // reason: an engine can lay this document out, run its scripts and
            // report a correct height while never rasterizing it, which presents
            // as an empty box rather than an error. Promoting the frame to its
            // own layer is the one remedy that needs no timing — the others have
            // to be fired after load, which races a slow document. This frame was
            // left out when the artifact frame was promoted, so the inline-widget
            // surface still had the gap.
            transform: 'translateZ(0)',
            // Reveal on load OR when the silence window elapses: a frame that
            // never fires `load` must not stay invisible forever. If the
            // document does eventually paint the user sees it; if it never
            // does, the notice below explains the blank.
            opacity: iframeLoaded || loadSilent ? 1 : 0,
          }}
          title={title}
        />
        {linkChip}
      </div>}

      {expanded && (
        // Click-outside backdrop to collapse; keyboard users collapse via the
        // Minimize toolbar button above, which sets the same state.
        // eslint-disable-next-line jsx-a11y/no-static-element-interactions, jsx-a11y/click-events-have-key-events
        <div className="fixed inset-0 bg-black/40 -z-10" onClick={() => setExpanded(false)} />
      )}
      </>)}
    </div>
  )
}
