import { useState, useMemo, useEffect, useRef } from 'react'
import { Cloud, ImageOff, Rocket } from 'lucide-react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../../api/client'
import { widgetHeightKey, getWidgetHeight, setWidgetHeight, estimateWidgetHeight } from '../../utils/widgetHeights'
import { getImageDims, rememberImageDims } from '../../utils/imageDims'
import { useTheme } from '../../hooks/useTheme'
import { framablePreviewUrl } from '../../lib/safeUrl'
import { useCloudDeploymentEnabled } from '../../hooks/useCloudDeploymentEnabled'
import { useAppPreview } from '../WebAppArtifactCard'
import { buildSrcdoc, readThemeVars } from '../../lib/widgetSrcdoc'
import { artifactFrame } from '../../lib/artifactFrame'
import MarkdownRenderer from '../MarkdownRenderer'
import ErrorNotice from '../ErrorNotice'
import { i18nT } from '../../i18n/t'
import { stripMd } from '../notifications/notifMeta'
import { useSandboxDoc } from '../../hooks/useSandboxDoc'
import { useFrameSrc } from '../../hooks/useFrameSrc'
import { useFrameAliveRecovery } from '../../hooks/useFrameAliveRecovery'
import { useSilentLoadWatch } from '../../hooks/useSilentLoadWatch'
import { useNearViewport } from '../../hooks/useNearViewport'
import type { Artifact } from '../../types'
import { SvgShadow } from '../SvgShadow'
import { CanvasThumb } from '../canvas/lazyCanvas'
import { THUMB_SVG_CSS } from './artifactThumbSvgCss'
import { reportForError } from '../../utils/errorReport'

/** Read the current computed theme CSS vars (capped to the known set, each
 * value sanitized) so a sandboxed preview iframe matches the dashboard theme.
 * Mirrors the helper in ArtifactDetailPage. */

/** Key space for cached thumbnail heights. These are measured at BASE_W and
 *  clamped to VIEWPORT_H, so they are not comparable with the heights a
 *  full-width `WidgetFrame` measures and must not share its entries. */
const THUMB_HEIGHT_SPACE = 'thumb900'

/** Live preview of a widget/html artifact, rendered as a scaled-down
 * thumbnail: the iframe lays out at a fixed desktop width (BASE_W) so the
 * widget looks normal, then the whole frame is CSS-scaled to fit the column —
 * a minified webpage, not a cramped narrow render. */
export function WidgetThumb({ content, slug, goalReport }: {
  content: string
  slug: string
  /** The artifact's server-side `goal_report`: a crewmate's report previews in
   *  the same sandbox it opens in (lib/artifactFrame.ts). Required, so no caller
   *  falls back to the library frame by leaving it out. */
  goalReport: boolean
}) {
  const BASE_W = 900
  // Fixed iframe viewport height (in BASE_W space). The iframe NEVER grows past
  // this — it only shrinks for genuinely short flow-content. This makes
  // viewport-sized content (height:100vh / 100%, e.g. slide decks) impossible to
  // ratchet: the reported height is clamped to the viewport, so 100vh can't feed
  // itself taller. Tall flow-content (dashboards) is clipped to the viewport top.
  const VIEWPORT_H = 560
  const { theme, colorTheme, themeVersion } = useTheme()
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const themeVars = useMemo(() => readThemeVars(), [theme, colorTheme, themeVersion])
  const frame = artifactFrame({ goal_report: goalReport })
  const srcdoc = useMemo(
    () => (content
      ? buildSrcdoc({
        html: content, themeVars, mode: theme, includeHeightReporter: true,
        offlineScripts: frame.offlineScripts, rewriteBareLinks: false,
        pageScripts: frame.pageScripts,
        aliveReply: true,
      })
      : null),
    [content, themeVars, theme, frame.offlineScripts, frame.pageScripts],
  )
  // Reserve the height this content had last time, or the median of thumbnails
  // already measured, before falling back to the viewport ceiling.
  //
  // Seeding from VIEWPORT_H instead makes every thumbnail start at the MAXIMUM
  // and correct downward when the iframe reports — so the error is one-way, and
  // inside a virtualized list the corrections accumulate into a scroller whose
  // total height keeps shrinking as you scroll (measured: 4.1k px of height
  // change and 1.2k px of drift over eight swipes). `WidgetFrame` solved the
  // same problem the same way; the key space is separate because these
  // thumbnails lay out at a fixed BASE_W while a frame lays out at its
  // container's width, so the two sets of heights are not comparable.
  const heightKey = useMemo(() => widgetHeightKey(content, THUMB_HEIGHT_SPACE), [content])
  const [contentH, setContentH] = useState(
    () => getWidgetHeight(heightKey) ?? Math.min(VIEWPORT_H, estimateWidgetHeight(THUMB_HEIGHT_SPACE, VIEWPORT_H)),
  ) // iframe height at BASE_W (≤ VIEWPORT_H)
  const [colW, setColW] = useState(320) // measured column/preview width
  const wrapRef = useRef<HTMLDivElement>(null)
  const iframeRef = useRef<HTMLIFrameElement>(null)

  useEffect(() => {
    const el = wrapRef.current
    if (!el) return
    const measure = () => setColW(el.clientWidth || 320)
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(measure)
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  // A gateway-served document, not a `blob:` URL — the same reason the artifact
  // and widget frames moved: some WebKit-based in-app browsers refuse a blob
  // load outright and can take the whole page down with it.
  const near = useNearViewport(wrapRef)
  // Mint only once the thumb is near the viewport. A gallery renders every card
  // it has, and minting for all of them at once pushes a pile of documents the
  // gateway has to hold in flight simultaneously — with image-bearing artifacts
  // that is megabytes, and the stash then has to refuse mints it could otherwise
  // have served. Deferring keeps the pressure proportional to what is on screen.
  const { url: blobUrl, failed, retry } = useSandboxDoc(near ? srcdoc : null)
  // Later documents replace the first in place (hooks/useFrameSrc.ts).
  const frameSrc = useFrameSrc(iframeRef, blobUrl)
  // The browser can reload this frame by itself onto its spent url: re-mint when
  // the document stops answering (both artifactFrame grants allow scripts).
  useFrameAliveRecovery(iframeRef, blobUrl, true, retry)
  // No link bridge: every render site wraps the thumbnail in `pointer-events-none`
  // (the card's own click opens the artifact) and the frame is `tabIndex={-1}`,
  // so no click ever reaches it. `rewriteBareLinks: false` because the frame
  // grants no popups.
  // Gated on the FIRST document only, and deliberately NOT reset when a new url
  // lands. A re-mint navigates the frame again, and re-hiding on every new url
  // leaves the thumb blank until the next `load` fires — long enough to read as
  // the preview vanishing when the gateway is reached through a tunnel, and
  // permanent if a further re-mint arrives first. Same reasoning as
  // ArtifactBody's `everLoaded`; keep the two in step.
  const [everLoaded, setEverLoaded] = useState(false)
  // A mint can succeed while the frame never fires `load`, leaving the thumb at
  // opacity 0 forever. This is a grid cell, so the recovery affordance is NOT a
  // retry button (opening the artifact re-mints — see the failed branch below);
  // it is simply revealing the frame once the silence window elapses so a
  // blank-but-present preview is not trapped invisible across the whole grid.
  // Same watch WidgetFrame / ArtifactBody use; keep the four in step.
  const { silent: loadSilent, onLoaded: onFrameLoaded } = useSilentLoadWatch(blobUrl)
  // The load listener is bound on the ref rather than via an `onLoad` prop: the
  // a11y lint rule counts any handler prop on a non-interactive element as an
  // interaction, and the repo's eslint ratchet has no room for a new warning.
  useEffect(() => {
    const el = iframeRef.current
    if (!el || !blobUrl) return
    const onLoad = () => { setEverLoaded(true); onFrameLoaded() }
    el.addEventListener('load', onLoad)
    return () => el.removeEventListener('load', onLoad)
  }, [blobUrl, onFrameLoaded])

  useEffect(() => {
    const handler = (e: MessageEvent) => {
      if (!iframeRef.current || e.source !== iframeRef.current.contentWindow) return
      if (e.data?.type === 'mc-widget-height' && typeof e.data.height === 'number') {
        // Reject non-finite reports outright: `typeof NaN === 'number'`, and
        // NaN flows straight through min/max/round into BOTH the persisted
        // cache and contentH (rendering height:NaN). A misbehaving widget
        // must not be able to corrupt the geometry every later mount reserves
        // from.
        if (!Number.isFinite(e.data.height)) return
        // Clamp to the viewport ceiling so viewport-sized content (100vh) can
        // never grow the iframe — and thus can never grow itself.
        const next = Math.min(VIEWPORT_H, Math.max(80, Math.round(e.data.height)))
        // Remember it before the state update: this is what lets the NEXT mount
        // of the same content reserve the right box and not correct at all.
        setWidgetHeight(heightKey, next)
        setContentH((prev) => (next === prev ? prev : next))
      }
    }
    window.addEventListener('message', handler)
    return () => window.removeEventListener('message', handler)
  }, [heightKey])

  // Re-reserve when the CONTENT changes: the card mounts before its lazy
  // fetch resolves (`hasPreview` gates on kind, not content), so the useState
  // initializer above ran against the EMPTY content's key. Without this
  // resync the persisted height for the real content is ignored and every
  // mount pays one avoidable correction when the iframe reports — the same
  // height-churn class the virtualized gallery works to eliminate.
  useEffect(() => {
    setContentH(getWidgetHeight(heightKey) ?? Math.min(VIEWPORT_H, estimateWidgetHeight(THUMB_HEIGHT_SPACE, VIEWPORT_H)))
  }, [heightKey])

  const scale = colW / BASE_W
  // contentH is already clamped to VIEWPORT_H in the reporter, so the iframe
  // never grows past the fixed viewport — no feedback loop is possible.
  const renderH = contentH
  const scaledH = Math.round(renderH * scale)

  return (
    <div
      ref={wrapRef}
      className="relative w-full overflow-hidden bg-card"
      // The SAME box before and after the iframe exists. Reserving a different
      // placeholder height (and then swapping) is a second height change per
      // card on top of the report, and in a virtualized list every one of those
      // re-lays out everything below it.
      style={{ height: scaledH }}
    >
      {blobUrl ? (
        <iframe
          ref={iframeRef}
          src={frameSrc}
          sandbox={frame.sandbox}
          title={i18nT('pages.artifactsPage.preview', { slug })}
          tabIndex={-1}
          className="border-none bg-card block"
          style={{
            width: BASE_W,
            height: renderH,
            // `translateZ(0)` composed onto the scale, not instead of it: the
            // scale is the thumbnail's whole geometry. A 2D transform makes a
            // stacking context but does NOT force this frame onto its own
            // compositing layer, and an engine can then lay the document out,
            // run its scripts and report a correct height while rasterizing
            // nothing -- an empty card behind the same opacity-on-load reveal,
            // which across a grid is the whole gallery blank. The 3D form is
            // what promotes; it adds no visual offset with no perspective set.
            // Same remedy as ArtifactBody / WidgetFrame / RemoteArtifactDetail;
            // keep the four in step.
            transform: `scale(${scale}) translateZ(0)`,
            transformOrigin: 'top left',
            // Hidden until the document reports load: until then the engine may
            // paint its own WHITE canvas over this element's background, which
            // across a grid of cards reads as the page flashing.
            colorScheme: theme,
            opacity: everLoaded || loadSilent ? 1 : 0,
          }}
        />
      ) : failed ? (
        /* A static muted thumb, NOT the pulse: `animate-pulse` asserts progress,
           and after a failed mint nothing is in flight. Repeated across a grid an
           endless pulse reads as a hung page rather than a failed card. The card
           itself is the retry affordance — opening the artifact mints again. */
        <div className="h-full bg-bg-elevated flex items-center justify-center p-2">
          <span className="text-[11px] text-muted text-center leading-tight">
            {i18nT('components.artifactBody.could_not_render')}
          </span>
        </div>
      ) : (
        <div className="h-full bg-bg-elevated animate-pulse" />
      )}
    </div>
  )
}

/** How much content the mini markdown tile reads before flattening it.
 *
 * The same figure the non-mini markdown path hands `MarkdownRenderer`, kept
 * here so the two clamps move together: both exist because artifact content is
 * unbounded and neither surface can show more than a screenful of it. */
const MINI_MD_SCAN_LIMIT = 4000

/** Kind-aware preview for non-iframe artifacts: markdown is rendered, SVG is
 * drawn (sanitized), JSON is pretty-printed, everything else is a raw snippet.
 * All paths are height-capped so cards stay tidy. */
export function ContentThumb({ content, kind, mini = false }: {
  content: string
  kind: Artifact['kind']
  mini?: boolean
}) {
  // No content yet (the full read is loading or failed) shows the neutral tile for
  // every kind. A saved canvas, even an empty one, is non-empty JSON.
  if (!content.trim()) return <div className="h-[64px] bg-bg-elevated" />

  // A canvas draws its shapes, empty or not: its JSON is never something to read.
  // Its drawing code loads with the first canvas shown; the neutral tile holds
  // the card's place until then. A library card draws this tile in a
  // click-through layer under its full-size open button, or inside the link
  // that opens it, so the Try Again and Reload page of a failed load take
  // pointer events back, stack above that button, and keep their click from
  // following a link around them. The drawing has no button, so a loaded tile
  // stays click-through.
  if (kind === 'canvas') {
    return (
      <div
        role="presentation"
        className="contents [&_button]:relative [&_button]:z-10 [&_button]:pointer-events-auto"
        onClick={event => {
          const button = (event.target as Element).closest('button')
          if (button && event.currentTarget.contains(button)) event.preventDefault()
        }}
      >
        <CanvasThumb content={content} mini={mini} loading={<div className="h-[64px] bg-bg-elevated" />} />
      </div>
    )
  }

  if (mini && kind === 'markdown') {
    // stripMd drops heading / emphasis / list markers but keeps table pipes, and
    // a five-line tile has no room to lay a table out: the delimiter row renders
    // as literal `|---|---|`. Flatten table rows here, so the tile reads as prose
    // without changing the shared helper that notification previews and the turn
    // minimap depend on.
    //
    // Clamp FIRST, at the same 4000 the non-mini markdown path below uses -- keep
    // the two in step. The tile shows 240 characters, so everything past the clamp
    // is discarded either way; doing the tag strip, the split and the per-line pass
    // over full content first meant a large markdown artifact (the library holds
    // them; the sibling's own clamp is the proof) paid for all of it on every
    // render of the folder tile, with no recovery but leaving the gallery.
    const flat = content
      .slice(0, MINI_MD_SCAN_LIMIT)
      .replace(/<[^>]+>/g, ' ')
      .split('\n')
      .map(line => {
        if (!line.includes('|')) return line
        const cells = line.split('|').map(cell => cell.trim()).filter(Boolean)
        // A delimiter row carries no content of its own: drop it entirely. The
        // test is per trimmed CELL, against classes that cannot overlap, so a
        // pathological run of spaces or dashes in unbounded artifact content
        // cannot backtrack -- a single anchored regex over the whole line
        // (`\s*` and `[-:| ]+` both matching a space) could.
        if (cells.length && cells.every(cell => /^:?-+:?$/.test(cell))) return ''
        // Cells joined by a bare space read as one run-on phrase -- "Build
        // Passed" for two separate cells. A middot keeps them legible as the
        // sequence of values they are, in the width a tile actually has.
        return cells.join(' · ')
      })
      // Rows are joined with the SAME separator as the cells inside them, not
      // with the newline stripMd would collapse to a bare space. Otherwise the
      // weaker mark sits at the stronger boundary and the last cell of one row
      // binds to the first of the next -- "Check · Result Build · Passed" reads
      // "Result Build" as a pair. Blank lines (a dropped delimiter row, or a
      // paragraph break) contribute no separator of their own.
      .filter(line => line.trim())
      .join(' · ')
    const text = stripMd(flat).slice(0, 240)
    return (
      <div
        data-testid="artifact-mini-text"
        className="h-full px-2 py-1.5 overflow-hidden bg-bg-elevated text-[10px] leading-[1.35] text-muted line-clamp-5 break-words"
      >
        {text}
      </div>
    )
  }

  if (kind === 'markdown') {
    return (
      <div className="px-3 py-2 max-h-[300px] overflow-hidden bg-card msg-content text-[12px] leading-relaxed">
        <MarkdownRenderer content={content.slice(0, MINI_MD_SCAN_LIMIT)} />
      </div>
    )
  }

  if (kind === 'svg') {
    return (
      <div className="px-3 py-3 max-h-[300px] overflow-hidden bg-card flex items-center justify-center">
        <SvgShadow content={content} css={THUMB_SVG_CSS} />
      </div>
    )
  }

  let body = content
  if (kind === 'json') {
    try { body = JSON.stringify(JSON.parse(content), null, 2) } catch { /* keep raw on parse failure */ }
  }
  return (
    <pre className="m-0 px-3 py-2 text-[11px] leading-snug text-muted font-mono whitespace-pre-wrap break-words max-h-[260px] overflow-hidden bg-bg-elevated">
      {body.slice(0, 1200)}
    </pre>
  )
}

/** Thumbnail for image artifacts: the picture streamed straight from the
 * artifact's asset endpoint (the server sets Content-Type), object-fit
 * contained and height-capped so cards stay uniform. Lazy so off-screen
 * gallery cards don't fetch bytes until scrolled into view. Alt text prefers
 * the stored `image.alt`, falling back to the artifact name. */
export function ImageThumb({ a }: { a: Artifact }) {
  // The asset endpoint can legitimately 404/500 (pruned sidecar, unreadable
  // file, refused mime). A bare <img> would leave the browser's broken-image
  // glyph sitting in an otherwise healthy card with nothing to read.
  const [failed, setFailed] = useState(false)
  // Natural dimensions, best source first: the save-time header sniff in the
  // artifact metadata, else the client-side cache learned from a prior load
  // (legacy artifacts saved before the sniff existed). Either way the browser
  // derives an aspect ratio from the ATTRIBUTES and reserves the final
  // contain-fit box before any bytes arrive — without it the card mounts
  // ~16px tall and grows ~280px when the lazy load lands, shoving everything
  // below it mid-scroll on every pass (the virtualizer's row-height cache
  // sizes placeholders, not a remounted card's own empty <img> box).
  const meta = a.image
  const known = meta?.width && meta?.height ? { w: meta.width, h: meta.height } : getImageDims(a.slug)
  if (failed) {
    return (
      <div className="flex flex-col items-center justify-center gap-1 max-h-[300px] h-[120px] overflow-hidden bg-bg-elevated p-2 text-center">
        <ImageOff size={16} className="text-muted shrink-0" aria-hidden="true" />
        <span className="text-[11px] text-muted">
          {i18nT('pages.artifactsPage.image_could_not_be_loaded')}
        </span>
      </div>
    )
  }
  return (
    <div className="flex items-center justify-center max-h-[300px] overflow-hidden bg-bg-elevated p-2">
      {/* eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- onLoad/onError are image-load lifecycle handlers (learn the natural size, else degrade to the "could not be loaded" tile), not user interactions; the thumb stays a plain image with nothing for a keyboard to reach */}
      <img
        src={`/api/artifacts/${a.slug}/asset`}
        alt={a.image?.alt || a.name}
        loading="lazy"
        width={known?.w}
        height={known?.h}
        className="max-w-full max-h-[280px] object-contain"
        draggable={false}
        // Learn the natural size on a successful load so the NEXT mount of a
        // legacy image (no sniffed metadata) reserves correctly. Slug-keyed:
        // a re-upload overwrites on its next load.
        onLoad={(e) => {
          if (!meta?.width || !meta?.height) {
            rememberImageDims(a.slug, e.currentTarget.naturalWidth, e.currentTarget.naturalHeight)
          }
        }}
        onError={() => setFailed(true)}
      />
    </div>
  )
}

const WEBAPP_STATUS_DOT: Record<string, string> = {
  live: 'bg-ok',
  deploying: 'bg-warn animate-pulse',
  expired: 'bg-muted-strong',
  error: 'bg-danger',
}

/** Gallery preview for webapp artifacts — a mock browser window so an app
 * card reads as "a website" next to the html/widget iframe thumbs, never as
 * a wall of raw description text. Live CloudFront deployments embed the real
 * site (same scaled-viewport trick as WidgetThumb, no height reporter needed:
 * fixed 16:10 viewport); every other state gets a status hero. `mini` drops
 * the iframe (an 84px folder tile can't render a meaningful site). */
export function WebAppThumb({ art, mini = false }: { art: Artifact; mini?: boolean }) {
  const BASE_W = 1280
  const BASE_H = 800
  const meta = art.webapp_metadata
  const status = meta?.lifecycle?.status ?? 'draft'
  const publicUrl = meta?.deploy_target?.public_url || ''
  // When the platform withholds cloud deployment there is no deploy state worth
  // reporting: every artifact would read "Not deployed" for a capability that is
  // not on offer. The local preview below is unaffected and still renders.
  const cloudDeployEnabled = useCloudDeploymentEnabled()
  // Local-first: serve the app's local copy through the gateway preview
  // channel (works for every lifecycle state); fall back to iframing the
  // live CloudFront deployment; else a status hero.
  const { base: previewBase, remoteUrl } = useAppPreview(art.slug, !mini && !!meta, publicUrl)
  const frameUrl = previewBase
    || (!mini && status === 'live' && remoteUrl && remoteUrl === publicUrl.trim() ? framablePreviewUrl(remoteUrl) : null)
  const urlLabel = (() => {
    if (!publicUrl) return cloudDeployEnabled ? i18nT('pages.artifactsPage.not_deployed') : ''
    try {
      const u = new URL(publicUrl)
      return `${u.host}${u.pathname}`
    } catch {
      return cloudDeployEnabled ? i18nT('pages.artifactsPage.not_deployed') : ''
    }
  })()
  const wrapRef = useRef<HTMLDivElement>(null)
  const [colW, setColW] = useState(320)
  useEffect(() => {
    const el = wrapRef.current
    if (!el) return
    const measure = () => setColW(el.clientWidth || 320)
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(measure)
    ro.observe(el)
    return () => ro.disconnect()
  }, [])
  const scale = colW / BASE_W
  const heroIcon = status === 'expired'
    ? <Cloud size={mini ? 16 : 24} className="text-muted" aria-hidden="true" />
    : <Rocket size={mini ? 16 : 24} className={status === 'deploying' ? 'text-warn animate-pulse' : 'text-accent/70'} aria-hidden="true" />
  const heroLabel = status === 'expired' ? i18nT('pages.artifactsPage.expired') : status === 'deploying' ? i18nT('pages.artifactsPage.deploying') : status === 'live' ? i18nT('pages.artifactsPage.live') : cloudDeployEnabled ? i18nT('pages.artifactsPage.not_deployed_2') : i18nT('pages.artifactsPage.local_preview')
  return (
    <div className="bg-card">
      {/* chrome bar */}
      <div className={`flex items-center gap-1.5 px-2 ${mini ? 'py-1' : 'py-1.5'} bg-bg-elevated border-b border-border`}>
        <div className="flex gap-1 shrink-0" aria-hidden="true">
          <span className="w-1.5 h-1.5 rounded-full bg-danger/40" />
          <span className="w-1.5 h-1.5 rounded-full bg-warn/40" />
          <span className="w-1.5 h-1.5 rounded-full bg-ok/40" />
        </div>
        <div className="flex-1 min-w-0 flex items-center gap-1 px-1.5 py-0.5 rounded bg-card border border-border">
          <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${WEBAPP_STATUS_DOT[status] ?? 'bg-muted-strong'}`} aria-hidden="true" />
          <span className="text-[10px] text-muted truncate font-mono">{urlLabel}</span>
        </div>
      </div>
      {frameUrl ? (
        <div ref={wrapRef} className="relative w-full overflow-hidden bg-card" style={{ height: Math.round(BASE_H * scale) }}>
          <iframe
            src={frameUrl}
            // Local channel (/artifact-app/...): scripts ONLY — the path is
            // dashboard-origin, so allow-same-origin here would hand the app
            // the dashboard's cookies/DOM (the channel's own CSP `sandbox`
            // header enforces an opaque origin as a second layer).
            // Remote CloudFront fallback: allow-same-origin refers to the
            // site's own origin, never the dashboard's.
            sandbox={previewBase ? 'allow-scripts' : 'allow-scripts allow-same-origin'}
            referrerPolicy="no-referrer"
            loading="lazy"
            title={i18nT('pages.artifactsPage.app_preview', { slug: art.slug })}
            tabIndex={-1}
            className="border-none bg-card block"
            style={{ width: BASE_W, height: BASE_H, transform: `scale(${scale})`, transformOrigin: 'top left' }}
          />
        </div>
      ) : (
        <div className={`flex flex-col items-center justify-center gap-1.5 ${mini ? 'py-3' : 'py-8'} bg-gradient-to-br from-accent-subtle via-card to-bg-elevated`}>
          {heroIcon}
          <span className={`${mini ? 'text-[10px]' : 'text-[12px]'} text-muted font-medium`}>{heroLabel}</span>
          {!mini && meta?.architecture && (
            <span className="text-[10px] text-muted">
              {[meta.architecture.frontend && 'frontend', meta.architecture.backend && 'api', meta.architecture.state && 'db'].filter(Boolean).join(' \u00b7 ')}
            </span>
          )}
        </div>
      )}
    </div>
  )
}

/** Fixed-height preview tile for one artifact, picking the right thumb for its
 *  kind. It lazily fetches the full artifact under the shared
 *  ['artifact', slug] key the masonry cards and detail page use, because the
 *  list payload carries no content. A folder card shows three as "a glimpse of
 *  what's inside"; the Artifacts home rows show one per card, taller, through
 *  `className`. */
export function ArtifactMiniThumb({ a, className = 'h-[84px] rounded-md border border-border' }: { a: Artifact; className?: string }) {
  // The card grid is not virtualized, so a library of hundreds of cards would
  // otherwise fetch every artifact's full content on first paint. Fetch only
  // once the tile nears the viewport; the thumbs below gate their own frames.
  const tileRef = useRef<HTMLDivElement>(null)
  const near = useNearViewport(tileRef)
  const { data: full, error } = useQuery<Artifact>({
    queryKey: ['artifact', a.slug],
    queryFn: () => api.artifact(a.slug),
    staleTime: 60_000,
    enabled: !!a.slug && near,
  })
  const hasPreview = a.kind === 'widget' || a.kind === 'html'
  const content = full?.content || ''
  if (error) {
    // A content read that failed is said, not drawn as an empty preview. A
    // tile sits inside click-through preview areas (a folder card's) and under
    // a card's full-size open button, so this one takes pointer events back
    // and stacks above that button: the hand-off must receive its own click.
    // The hand-off is on: a library tile holds no unsaved input. The tile keeps
    // its caller's fixed height, so it scrolls rather than clips: in a narrow
    // folder card the wrapped notice is taller than the tile, and clipping would
    // hide the hand-off with no way to reach it.
    return (
      <div ref={tileRef} className={`${className} relative z-10 pointer-events-auto overflow-auto overscroll-contain bg-bg-elevated p-2`} title={a.name} data-testid="artifact-preview-error">
        <ErrorNotice
          variant="inline"
          messagePlacement="below"
          className="relative z-10 whitespace-normal"
          title={i18nT('pages.artifactsPage.preview_failed')}
          message={error instanceof Error ? error.message : String(error)}
          report={reportForError(error)}
          askAgent
        />
      </div>
    )
  }
  return (
    <div ref={tileRef} className={`${className} overflow-hidden bg-bg-elevated pointer-events-none`} title={a.name}>
      {a.kind === 'webapp' ? <WebAppThumb art={full ?? a} mini /> : a.kind === 'image' ? <ImageThumb a={a} /> : hasPreview ? <WidgetThumb content={content} slug={a.slug} goalReport={a.goal_report === true} /> : <ContentThumb content={content} kind={a.kind} mini />}
    </div>
  )
}
