import React, { useContext, useEffect, useRef, useState } from 'react'
import type { ExtraProps } from 'react-markdown'
import { Check, Copy, Film, Image as ImageIcon, ImageOff, Music } from 'lucide-react'
import type { Element as HastElement } from 'hast'
import { getImageDims, rememberImageDims } from '../../utils/imageDims'
import { ImageCommentCtx } from '../../utils/imageComments'
import { ImageCommentLayer } from '../ImageCommentLayer'
import { mediaKindOf } from '../../utils/mediaExts'
import { WINDOWS_ABS_PATH_RE, decodeLocalPath, decodeUnwrappedPath } from '../../utils/urlTransform'
import { i18nT } from '../../i18n/t'
import ErrorNotice from '../ErrorNotice'
import { BasePathCtx, CompactImagesCtx, ImageVersionCtx, MdBlockStartCtx, MdSourceCtx, QuotedContentCtx } from './contexts'
import { useTitleCuedCopy } from './copyFeedback'
import { basenameOf } from './pathReferences'
import {
  DeferredMedia,
  GatewayMediaRefused,
  REMOTE_MEDIA_CHIP_CLASS,
  RemoteHostFact,
  RemoteMediaDisclosure,
  isGatewayRouteMediaUrl,
  isRemoteMediaUrl,
  useApprovalFocus,
} from './remoteMedia'
import { dispatchLightbox } from './Lightbox'

/** A deep stand-in for the document's folder. URL resolution stops at the root,
 *  so `..` past a shallow base would make `../d.png` and `../../d.png` look the
 *  same; a relative path that climbs out of this base resolves to null instead. */
const IMAGE_LINK_BASE_ROOT = '/d0/'
const IMAGE_LINK_BASE = 'http://image.invalid' + Array.from({ length: 64 }, (_, i) => `/d${i}`).join('') + '/'

function resolveImageLink(value: string): string | null {
  let absolute = value.startsWith('/')
  try {
    new URL(value)
    absolute = true
  } catch { /* relative */ }
  const url = new URL(value, IMAGE_LINK_BASE)
  if (!absolute && !url.pathname.startsWith(IMAGE_LINK_BASE_ROOT)) return null
  return url.href
}

/** Whether a link around an image points at that same image, the common
 *  "click to enlarge" shape. Both sides are resolved against one fixed base,
 *  so `./d.png` and `d.png` match. Any other link (a heading, an artifact, a
 *  session, another file or web page) keeps its own click. */
function linkIsTheImage(href: string | null, src: string | undefined): boolean {
  if (!href || !src) return false
  try {
    const a = resolveImageLink(href)
    return a !== null && a === resolveImageLink(src)
  } catch {
    return false
  }
}

/** One click does one thing. Markdown often wraps an image in a link to the
 *  image (`[![d](d.png)](d.png)`), and that link opens in a new tab, so a
 *  click left to bubble opened the viewer here AND a new tab. A plain click
 *  on such an image opens only the viewer. A modified click (Cmd/Ctrl/Shift/
 *  Alt) is left to the link, and so is any click on an image whose link goes
 *  somewhere else. */
function onImageClick(e: React.MouseEvent<HTMLImageElement>, src: string | undefined): void {
  const img = e.currentTarget
  const link = img.closest('a[href]')
  if (link) {
    const modified = e.metaKey || e.ctrlKey || e.shiftKey || e.altKey
    if (modified || !linkIsTheImage(link.getAttribute('href'), src)) return
    // Stop the anchor's own handlers too: a local-path link would otherwise
    // open the file beside the viewer.
    e.preventDefault()
    e.stopPropagation()
  }
  dispatchLightbox(img)
}

/** Markdown image with a React-rendered fallback chip when the URL is broken
 *  (see `BrokenImage`). The fallback is React-rendered rather than a hand-built
 *  SVG swapped in via .replaceWith(), so it never mutates DOM React owns —
 *  which could otherwise trigger "removeChild on Node" reconciliation crashes. */
/** Fallback chip for an image whose bytes failed to load.
 *
 * Chat images are read from disk at VIEW time (`/api/file-raw`), not stored in
 * the message — so the dominant failure is a local file that no longer exists
 * (a screenshot written to a temp directory that has since been cleaned), long
 * after the message rendered fine for its author. The failure is stated by an
 * inline `ErrorNotice`, and beside it a chip names
 * the image and copies its on-disk path: recovery starts from knowing WHICH
 * file is gone, and the path is the one thing the transcript still holds.
 *
 * The `<img>` error event carries no status, so "file no longer exists" is
 * NOT asserted from the error alone — a backend hiccup, a sensitive-path
 * denial (403), or a file still being written all fire the same event. A
 * cheap HEAD probe re-asks the endpoint, and only a confirmed 404 (the
 * backend's not-found refusal) earns the missing-file wording; every other
 * outcome — including a failed probe — keeps the generic load-failure line,
 * so the chip never states a cause it did not verify. Remote URLs are never
 * probed: a cross-origin HEAD says nothing reliable and the generic wording
 * is already honest there.
 */
function BrokenImage({ path, alt, probeUrl, media }: { path: string; alt?: string; probeUrl?: string; media?: 'video' | 'audio' }) {
  // Names the path's tail, as the path chip does, so the reader knows WHICH
  // image's path failed to copy (#14294).
  const { copied, press, failureBubble } = useTitleCuedCopy(path, () => i18nT('components.markdownRenderer.couldnt_copy_the_image_path_label', { label: basenameOf(path.replace(/[\\/]+$/, '')) || path }))
  const [confirmedGone, setConfirmedGone] = useState(false)
  useEffect(() => {
    // The verdict belongs to THIS probeUrl. A reused instance handed a different
    // one must not keep the previous path's "confirmed missing" wording while its
    // own probe is still in flight.
    setConfirmedGone(false)
    if (!probeUrl) return
    let cancelled = false
    fetch(probeUrl, { method: 'HEAD' })
      .then(r => { if (!cancelled && r.status === 404) setConfirmedGone(true) })
      .catch(() => { /* unknown stays unknown — generic wording */ })
    return () => { cancelled = true }
  }, [probeUrl])
  const handleCopy = (e: React.MouseEvent<HTMLElement> | React.KeyboardEvent<HTMLElement>) => {
    e.preventDefault()
    e.stopPropagation()
    press(e.currentTarget)
  }
  // The path leads the tooltip (same rule as the file-path chip) so a
  // truncated chip still discloses the real target — except when alt is
  // empty: the visible label already IS the path, and repeating it in the
  // tooltip adds nothing.
  const idle = alt
    ? `${path}\n${i18nT('components.markdownRenderer.click_to_copy')}`
    : i18nT('components.markdownRenderer.click_to_copy')
  // A video or audio reference states the failure as media, not as an image:
  // the reader wrote a clip, and "image" would name the wrong thing.
  const failure = media
    ? (confirmedGone
      ? i18nT('components.markdownRenderer.media_file_no_longer_exists')
      : i18nT('components.markdownRenderer.media_failed_to_load'))
    : (confirmedGone
      ? i18nT('components.markdownRenderer.image_file_no_longer_exists')
      : i18nT('components.markdownRenderer.image_failed_to_load'))
  const chipIcon = media === 'video'
    ? <Film size={14} aria-hidden="true" className="shrink-0" />
    : media === 'audio'
      ? <Music size={14} aria-hidden="true" className="shrink-0" />
      : <ImageOff size={14} aria-hidden="true" className="shrink-0" />
  // The load failure renders through ErrorNotice like every other failure
  // (errors-use-error-notice); the chip beside it keeps the one recovery the
  // transcript itself can offer, copying the on-disk path.
  return (
    <>
    <span className="mc-md-chrome inline-flex max-w-full flex-wrap items-center gap-x-2 gap-y-1 align-baseline">
      <span
        className="inline-flex max-w-full items-center gap-1.5 rounded-md border border-border bg-bg-elevated px-2 py-1 text-sm text-muted cursor-pointer hover:text-text"
        role="button"
        tabIndex={0}
        onClick={handleCopy}
        onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') handleCopy(e) }}
        title={copied ? i18nT('components.markdownRenderer.copied') : idle}
        data-testid="md-broken-image-chip"
      >
        {chipIcon}
        <span className="truncate">{alt || path}</span>
        {copied
          ? <Check size={12} aria-hidden="true" className="shrink-0 text-ok" />
          : <Copy size={12} aria-hidden="true" className="shrink-0 opacity-70" />}
      </span>
      {/* No hand-off: this fallback renders in every MarkdownRenderer host,
          including the Meetings app's note Preview, where the note
          draft lives only in the view the hand-off would unmount, and which
          withholds the hand-off on its own notice for that reason. A shared
          renderer cannot tell which host holds a draft, so it never offers
          the navigation. */}
      <ErrorNotice variant="inline" message={failure} testId="md-broken-image-error" />
    </span>
    {failureBubble}
    </>
  )
}
/** Style reserving a not-yet-loaded transcript image's EXACT display box.
 *
 * The loaded layout follows the replaced-element min/max rules, which
 * BACK-PROPAGATE a max-height cap into the width (a tall screenshot capped at
 * 60vh also narrows). Neither width/height attributes nor a bare aspect-ratio
 * reproduce that transfer — with either, max-height clamps the box's height
 * while the width stays at max-width, leaving the image letterboxed centered
 * inside a full-width border band. So spell the native resolution out:
 * width = min(natural, heightCap × ratio), the class's max-width still capping
 * on top; aspect-ratio derives the height. Same expression the loaded image
 * resolves to, so the reserve is invisible — same size, same left edge,
 * border hugging the image.
 */
export function reservedImageStyle(dims: { w: number; h: number }): React.CSSProperties {
  // NUMBERS only — the min()/calc()/aspect-ratio arithmetic lives in the
  // `.mc-img-reserve` rule (index.css), which is where a CSS value belongs and
  // keeps this component free of CSS-shaped string literals.
  return { '--mc-img-w': dims.w, '--mc-img-h': dims.h } as React.CSSProperties
}

/** Class pair applying `reservedImageStyle`'s custom properties: the shared
 *  reserve arithmetic plus the mode's height cap (see index.css). */
export function reservedImageClass(compact: boolean): string {
  return compact ? 'mc-img-reserve mc-img-reserve-compact' : 'mc-img-reserve'
}

/** Fixed placeholder box for an image whose dimensions are not yet known
 *  (first-ever load, nothing learned). An unloaded <img> has NO intrinsic
 *  size — the max-w/max-h classes are only caps, so without a definite box it
 *  collapses to a 0-wide border sliver. A fixed ~16:9 box (not full width —
 *  full-width placeholders stack into a wall when a message carries several
 *  images) reserves believable space; the compact box matches the sent-prompt
 *  thumbnail caps exactly. Numbers are the DISPLAY size, so they sit under
 *  each mode's max-w/max-h caps. */
export function pendingImageBoxStyle(compact: boolean): React.CSSProperties {
  return compact ? { width: '240px', height: '180px' } : { width: '420px', height: '236px' }
}

/** How many directories above a previewed file a root-relative image is tried
 *  against. Covers a site or repository root several levels up while bounding
 *  the 404s a genuinely missing image costs. */
const MAX_SITE_ROOT_ANCESTORS = 8

/** `path` with its last component cut off, or `path` unchanged when it has no
 *  separator. `\` counts as a separator only on a drive-rooted Windows path
 *  (`windows`, read from the path itself unless the caller pins it for a walk
 *  up from one file); on POSIX a backslash is a legal file-name character. */
export function parentDirOf(path: string, windows = WINDOWS_ABS_PATH_RE.test(path)): string {
  return windows ? path.replace(/[\\/][^\\/]*$/, '') : path.replace(/\/[^/]*$/, '')
}

/** Fallback on-disk paths for a root-relative image (`/images/a.png`) in a
 *  previewed file, nearest directory first.
 *
 *  A leading `/` in a markdown image usually means "the root of the repository
 *  or site this file belongs to", not the root of the disk: GitHub resolves it
 *  against the repository root in a README, and Zenn, Docusaurus and similar
 *  setups write images the same way (issue #23623). Nothing in the file says
 *  where that root is, so the directories above the file are the candidates,
 *  starting with the file's own. On POSIX the filesystem root is left out
 *  because that candidate IS the absolute path, which the caller tries first.
 *  A Windows drive root is kept (`D:/images/a.png`): the caller's absolute
 *  reading resolves against the gateway's own drive, which need not be the
 *  previewed file's.
 *
 *  Separators follow `parentDirOf`. */
export function siteRootImageCandidates(filePath: string, rootRelative: string): string[] {
  const rel = rootRelative.replace(/^\/+/, '')
  if (!rel) return []
  const windows = WINDOWS_ABS_PATH_RE.test(filePath)
  const parentOf = (p: string) => parentDirOf(p, windows)
  let dir = parentOf(filePath)
  // No separator at all: there is no directory to walk from.
  if (dir === filePath) return []
  const out: string[] = []
  while (dir && out.length < MAX_SITE_ROOT_ANCESTORS) {
    out.push(`${dir}/${rel}`)
    // A drive (`D:`) is the top of a Windows path: nothing above it.
    if (/^[A-Za-z]:$/.test(dir)) break
    const next = parentOf(dir)
    if (next === dir) break
    dir = next
  }
  return out
}

/** Media kind of a remote http(s) reference, read from the URL's pathname so a
 *  query string (`?v=.mp4`) or fragment never decides it. */
function remoteMediaKind(url: string): 'video' | 'audio' | null {
  if (!isRemoteMediaUrl(url)) return null
  try { return mediaKindOf(new URL(url).pathname) } catch { return null }
}

/** The hast element a raw-HTML `<video src controls>` would parse to, so a
 *  markdown media reference reaches `DeferredMedia` in the same shape and the
 *  remote-media gate sees exactly one URL to disclose. */
function remoteMediaNode(tag: 'video' | 'audio', src: string, alt?: string): HastElement {
  return {
    type: 'element',
    tagName: tag,
    properties: { src, controls: true, preload: 'metadata', ...(alt ? { alt } : {}) },
    children: [],
  }
}

/** Range-capable stream URL for a local clip; same image-version parameter as
 *  the /api/file-raw URL, so a rewritten file is not served from cache. */
export function localMediaUrl(path: string, version: string | null): string {
  return `/api/file-stream?path=${encodeURIComponent(path)}${version ? `&v=${encodeURIComponent(version)}` : ''}`
}

/** Inline player for a local video or audio file referenced with image syntax.
 *  Same size caps as a transcript image, so a clip takes the space a
 *  screenshot would. A `<span>` wrapper because it renders inside a `<p>`.
 *
 *  A video reserves its box the way a transcript image does (see `imgStyle`
 *  in ImgWithFallback): until its metadata arrives a `<video>` is 300x150
 *  whatever the clip, and the row it sits in is mounted again each time the
 *  virtualized window scrolls back over it. The size learned on the first
 *  load reserves the exact box on every later mount; before anything is
 *  learned, the same fixed pending box an unloaded image gets. */
export function LocalMedia({ kind, src, label, title, compact, onError, autoPlay = false, heldBox }: {
  kind: 'video' | 'audio'
  src: string
  label: string
  title: string
  compact: boolean
  onError: () => void
  /** Start playing once loaded: the player replaced a press-to-play card, so
   *  the press is the person's own gesture. */
  autoPlay?: boolean
  /** The box a caller already drew for this video (a press-to-play card), as
   *  the size it was drawn with. The player holds that box until the clip's
   *  metadata arrives, then takes the clip's own box, so the picture fills
   *  the frame edge to edge. Any gap while it loads is black, like a player. */
  heldBox?: { w: number; h: number }
}) {
  // `sizedSrc` is the src whose metadata this instance has seen: a reused
  // instance handed another clip is unsized again without an effect.
  const [sizedSrc, setSizedSrc] = useState<string | null>(null)
  // Sized once the clip's size is learned: a sound-only .mp4 reports 0x0,
  // learns nothing, and keeps the held box.
  const sized = sizedSrc === src && (!heldBox || !!getImageDims(src))
  const learned = heldBox && !sized ? heldBox : (kind === 'video' ? getImageDims(src) : undefined)
  const unsizedStyle = sized ? undefined : pendingImageBoxStyle(compact)
  // A player that replaced a pressed card takes the focus the unmounted
  // button had, and starts from script too: iOS Safari can ignore the
  // `autoplay` attribute once the press handler has returned.
  const mediaRef = useRef<HTMLVideoElement & HTMLAudioElement>(null)
  useEffect(() => {
    if (!autoPlay) return
    const el = mediaRef.current
    el?.focus()
    el?.play()?.catch(() => {})
  }, [autoPlay])
  return (
    <span className="mc-md-chrome block my-2">
      {kind === 'video'
        ? (
          // eslint-disable-next-line jsx-a11y/media-has-caption -- local files carry no track sidecar; captions are out of scope
          <video
            ref={mediaRef}
            controls
            autoPlay={autoPlay}
            // In place on iPhone Safari, not fullscreen (the prefixed form is
            // for older iOS).
            playsInline
            webkit-playsinline="true"
            preload="metadata"
            src={src}
            aria-label={label}
            title={title}
            onError={onError}
            onLoadedMetadata={(e) => {
              const el = e.currentTarget
              rememberImageDims(src, el.videoWidth, el.videoHeight)
              setSizedSrc(src)
            }}
            className={`${learned ? reservedImageClass(compact) + ' ' : ''}${heldBox ? 'object-contain bg-black ' : 'bg-bg-elevated '}${compact
              ? 'ms-auto block max-w-[min(240px,100%)] max-h-[180px] rounded-md border border-border'
              : 'block max-w-[min(100%,760px)] max-h-[calc(60*var(--rest-vh,1vh))] rounded-md border border-border'}`}
            style={learned ? reservedImageStyle(learned) : unsizedStyle}
          />
        )
        : (
          // eslint-disable-next-line jsx-a11y/media-has-caption -- local files carry no track sidecar; captions are out of scope
          <audio
            ref={mediaRef}
            controls
            autoPlay={autoPlay}
            preload="metadata"
            src={src}
            aria-label={label}
            title={title}
            onError={onError}
            className={compact ? 'ms-auto block w-[240px] max-w-full h-[54px]' : 'block w-[28rem] max-w-full'}
          />
        )}
    </span>
  )
}

export function ImgWithFallback({
  node,
  src,
  alt,
  ...props
}: React.ImgHTMLAttributes<HTMLImageElement> & ExtraProps) {
  const [errored, setErrored] = useState(false)
  const [loaded, setLoaded] = useState(false)
  // A remote image the user explicitly chose to load.
  // Per-src like the outcome flags: a reused instance handed a different src
  // must not inherit the previous image's approval.
  const [remoteApproved, setRemoteApproved] = useState(false)
  // Which on-disk candidate is loading: 0 is the path as written; a
  // root-relative path in a previewed file advances through
  // `siteRootImageCandidates` on each load error.
  const [attempt, setAttempt] = useState(0)
  const approvedImageRef = useApprovalFocus<HTMLSpanElement>(remoteApproved)
  // Both flags describe the outcome of loading THIS `src`, so neither may
  // outlive it. React reuses an instance whenever the element at a key keeps its
  // type, so a reused image can be handed a different `src`; without this a good
  // image inherits a previous one's failure and renders as broken, with nothing
  // to clear it short of a full remount. Adjusted during render rather than in an
  // effect, per React's own guidance for resetting state on a prop change: an
  // effect runs after paint, so it would show one frame of the previous image's
  // outcome. Setting state here is a bail-out when the value is unchanged.
  const [outcomeSrc, setOutcomeSrc] = useState(src)
  if (outcomeSrc !== src) {
    setOutcomeSrc(src)
    setErrored(false)
    setLoaded(false)
    setRemoteApproved(false)
    setAttempt(0)
  }
  const basePath = useContext(BasePathCtx)
  // The candidate list is derived from the previewed file too, so neither an
  // index into one file's list nor that list's outcome may carry over to
  // another file's: an unkeyed FileViewer reuses this instance when the user
  // switches tabs, and a stale `errored` would never try the new file's list.
  // Keyed on the candidate PATHS, not on `basePath`: two files in one folder
  // naming the same image resolve to the same list, and resetting then would
  // drop `loaded` for an `<img src>` React leaves untouched, which fires no
  // new `load` event and leaves the skeleton over a loaded image. The image
  // version is not part of the key, so a rewritten file keeps the behaviour
  // it had before this list existed.
  const [attemptKey, setAttemptKey] = useState<string | null>(null)
  const compact = useContext(CompactImagesCtx)
  const version = useContext(ImageVersionCtx)
  const source = useContext(MdSourceCtx)
  // Present only where the host collects box comments on images (the file
  // viewer); everywhere else the image renders with no overlay.
  const commentHost = useContext(ImageCommentCtx)
  const quoted = useContext(QuotedContentCtx)
  const commentImgRef = useRef<HTMLImageElement | null>(null)
  // Tell the host where this image sits, loaded or not, so it can count every
  // use of the same file (an offscreen lazy image included) when a saved box
  // has to find its own use again after an edit.
  const registerImage = commentHost?.register
  // The parsed line counts from this image's block; the box needs its line in
  // the document, as a text comment gets through data-block-start.
  const blockStart = useContext(MdBlockStartCtx)
  const blockLine = node?.position?.start?.line
  const srcLine = blockLine == null ? undefined : blockLine + blockStart - 1
  const srcColumn = node?.position?.start?.column
  useEffect(() => (registerImage && src ? registerImage(src, srcLine, srcColumn) : undefined), [registerImage, src, srcLine, srcColumn])
  if (!src) return null
  // A quoted copy never requests the image: its alt text stands in (QuotedContentCtx).
  if (quoted) return alt ? <span>{alt}</span> : null
  // A Windows drive/UNC path (`C:/…` — urlTransform passes it through for
  // image src) is as local as a POSIX `/…` path and must route to
  // /api/file-raw the same way; it must NOT take the basePath-relative branch
  // below, which is only for genuinely relative paths (issue #3497).
  const isWinAbs = WINDOWS_ABS_PATH_RE.test(src)
  // Root-relative gateway routes are URLs, not on-disk paths. Keeping them
  // out of the file-path rewrite lets the media gate defer proxy endpoints
  // while allowing only its explicit local-bytes routes through.
  const isGatewayRoute = src.startsWith('/api/')
  const isLocal = (!isGatewayRoute && (src.startsWith('/') || src.startsWith('~') || src.startsWith('.') || isWinAbs))
    || (basePath && !src.startsWith('http') && !isGatewayRoute)
  let url: string
  // The on-disk path the backend is asked to read — what the broken-image
  // fallback discloses and copies. Stays `src` verbatim for remote URLs.
  let diskPath = src
  // The on-disk file the current request reads. Differs from `diskPath` only
  // once a root-relative image falls back to a directory above the file.
  let loadingPath = src
  // Every /api/file-raw URL this image may try, in order; more than one only
  // for a root-relative path in a previewed file. The broken-image chip probes
  // all of them.
  let candidateUrls: string[] = []
  if (isLocal) {
    // micromark percent-encodes destinations in BOTH forms, so wrap-ness is
    // recovered from the source text at this node's position: only a
    // `<…>`-wrapped destination is producer-emitted (mdImageDest) and safe to
    // decode whole. An unwrapped one is what an agent types: only the
    // sequences micromark added are decoded, so `演示.mp4` is found and a file
    // literally named `photo%20copy.png` stays verbatim. decodeLocalPath
    // keeps the raw form on malformed sequences and on decoded control
    // characters (a `%00` NUL would crash the backend's realpath).
    const start = node?.position?.start?.offset
    const end = node?.position?.end?.offset
    const written = source != null && start != null && end != null ? source.slice(start, end) : null
    const wrapped = written != null && /\]\(\s*</.test(written)
    // An inline image's text ends with `)`. `![alt][ref]` ends with `]` and holds
    // no destination: its definition is elsewhere in the source.
    const localPath = wrapped ? decodeLocalPath(src)
      : source != null && written != null ? decodeUnwrappedPath(src, written.endsWith(')') ? written : source)
        : src
    // See ImageVersionCtx: without this every impression of a rewritten file
    // shares one cache entry and a new message renders the previous bytes. The
    // backend reads only `path`, so the extra parameter is inert server-side.
    const rawUrl = (p: string) => `/api/file-raw?path=${encodeURIComponent(p)}${version ? `&v=${encodeURIComponent(version)}` : ''}`
    let candidatePaths: string[]
    if (basePath && !src.startsWith('/') && !src.startsWith('~') && !isWinAbs) {
      const resolved = parentDirOf(basePath) + '/' + localPath
      diskPath = resolved
      candidatePaths = [resolved]
    } else {
      diskPath = localPath
      // A root-relative path in a previewed file: the absolute reading goes
      // first, so a real absolute path still loads on the first request, then
      // the directories above the file (issue #23623). `//` is a protocol-
      // relative URL or UNC share, never a site root. The chip keeps naming
      // the path as written, which is what the author can act on.
      candidatePaths = basePath && src.startsWith('/') && !src.startsWith('//')
        ? [localPath, ...siteRootImageCandidates(basePath, localPath)]
        : [localPath]
    }
    candidateUrls = candidatePaths.map(rawUrl)
    let effectiveAttempt = attempt
    const candidateKey = candidatePaths.join('\n')
    if (attemptKey !== candidateKey) {
      // First render, or the list changed (another previewed file). The path
      // on screen only changes when the new list starts somewhere else, and
      // only then can the old `loaded` be wrong.
      if (attemptKey !== null) {
        const previous = attemptKey.split('\n')
        const shownPath = previous[Math.min(attempt, previous.length - 1)]
        if (shownPath !== candidatePaths[0]) setLoaded(false)
        setAttempt(0)
        setErrored(false)
        effectiveAttempt = 0
      }
      setAttemptKey(candidateKey)
    }
    url = candidateUrls[Math.min(effectiveAttempt, candidateUrls.length - 1)]
    loadingPath = candidatePaths[Math.min(effectiveAttempt, candidatePaths.length - 1)]
  } else {
    url = src
  }
  if (isGatewayRouteMediaUrl(url)) return <GatewayMediaRefused />
  // Markdown has no video syntax, so `![clip](demo.mp4)` is how a message
  // references a recording. An <img> cannot play it (and /api/file-raw refuses
  // a non-image body), so a video or audio extension renders a player instead.
  const mediaKind = isLocal ? mediaKindOf(diskPath) : remoteMediaKind(url)
  if (mediaKind && !isLocal) {
    // A remote clip goes through the same click-to-load gate as a raw-HTML
    // <video>/<audio>, so nothing is fetched from the host before consent.
    // A failed remote clip states the failure through the same chip and
    // ErrorNotice as a local one. No probe: a HEAD to the host would be a
    // second fetch the reader never approved.
    if (errored) return <BrokenImage path={src} alt={alt} media={mediaKind} />
    return <DeferredMedia tag={mediaKind} node={remoteMediaNode(mediaKind, src, alt)} onError={() => setErrored(true)} />
  }
  if (mediaKind) {
    if (errored) {
      // Probe the endpoint the player asked: /api/file-raw refuses every
      // non-image body, so only /api/file-stream can confirm a 404.
      return <BrokenImage path={diskPath} alt={alt} probeUrl={localMediaUrl(diskPath, version)} media={mediaKind} />
    }
    // Same bounded candidate walk as an image: a root-relative clip in a
    // previewed file is tried at its absolute path, then at the directories
    // above the file, before the failure chip is shown.
    return (
      <LocalMedia
        kind={mediaKind}
        src={localMediaUrl(loadingPath, version)}
        label={alt || basenameOf(diskPath.replace(/[\\/]+$/, '')) || diskPath}
        title={alt || src}
        compact={compact}
        onError={() => {
          if (attempt + 1 < candidateUrls.length) setAttempt(attempt + 1)
          else setErrored(true)
        }}
      />
    )
  }
  if (isRemoteMediaUrl(url) && !remoteApproved) {
    return (
      <button
        type="button"
        onClick={(e) => { e.preventDefault(); e.stopPropagation(); setRemoteApproved(true) }}
        title={src}
        className={`mc-md-chrome ${REMOTE_MEDIA_CHIP_CLASS}`}
      >
        <ImageIcon size={14} aria-hidden="true" className="shrink-0" />
        <span className="font-medium text-text transition-colors group-hover/remote-media:text-accent">
          {i18nT('components.markdownRenderer.remote_image_click_to_load')}
        </span>
        <RemoteMediaDisclosure description={alt || undefined} remotes={[src]} />
      </button>
    )
  }
  if (errored) {
    // The chip names the path as written, so it probes that path: the URL main
    // probed for every image. A root-relative image's fallbacks are not
    // probed, which keeps a refused (403) as-written file out of the
    // missing-file wording however its fallbacks answer.
    return <BrokenImage path={diskPath} alt={alt} probeUrl={isLocal ? candidateUrls[0] : undefined} />
  }
  // SVGs authored with only a `viewBox` (no width/height) carry no intrinsic
  // size. Under the max-w/max-h-only CSS below they collapse to ~0px and look
  // missing — so uploading several SVGs appears to render only the ones that
  // happen to declare width/height. Give SVGs a definite width basis; the
  // viewBox aspect ratio then derives the height, clamped by max-h.
  const isSvg = /\.svg([?#]|$)/i.test(src)
  // Reserve layout space BEFORE the bytes decode. A markdown image has no
  // intrinsic dimensions in the source, so without this it lays out at ~0px
  // (zero WIDTH too — an unloaded <img> has no intrinsic size and max-width is
  // only a cap, so the element collapses to a border-thin sliver) until the
  // network/decode completes, then snaps to its natural size — shoving every
  // sibling below it (still-streaming text, the next block) down in one
  // discrete jump. For a user reading a streaming message (or lazily loading
  // an image below the fold) that reads as a "flash". Holding a placeholder
  // box until `onLoad` reserves the space up front and bounds the on-load
  // shift; the placeholder is released once loaded so the final layout is
  // pixel-exact and history/completed images carry no reserve.
  // The box is a FIXED size, not full-width (a deliberate product decision:
  // a full-width band reads as a much larger pending change than the image
  // usually is, and several loading images stack into a wall). The size is a
  // heuristic (markdown gives us no aspect ratio): a ~16:9 box near the
  // common screenshot case, sized under each mode's max-w/max-h caps so the
  // pending box never exceeds what the loaded image could occupy. See
  // MarkdownRenderer.streamingImageShift.test.tsx.
  // Learned exact dimensions trump the heuristic box: a transcript image
  // remounts every time the virtualized window scrolls back over it, and a
  // heuristic box under a 400-600px screenshot still realizes the difference
  // as a visible jump on every (re)load. Recording naturalWidth/Height on
  // first successful load (keyed by resolved URL, same mechanism as the
  // artifact gallery's thumbnails) lets every later mount reserve the real
  // aspect box before any bytes arrive.
  const learned = !isSvg ? getImageDims(url) : undefined
  // The reserved box must resolve to EXACTLY the size the loaded image will
  // take, or the difference shows as a border wrapping empty space with the
  // image floated centered inside (object-contain letterboxing). The loaded
  // layout follows the replaced-element min/max rules, which BACK-PROPAGATE a
  // max-height cap into the width (a tall screenshot capped at 60vh also
  // narrows). Neither width/height attributes nor an explicit aspect-ratio
  // reproduce that transfer — with either, max-height clamps the box's height
  // while the width stays at max-width, leaving a wide letterboxed band. So
  // spell the native resolution out: width = min(natural, heightCap × ratio),
  // with the class's max-width still capping on top; aspect-ratio then derives
  // the height. Same expression the loaded image resolves to, so the reserve
  // is invisible — same size, same left edge, border hugging the image.
  const imgStyle: React.CSSProperties | undefined = isSvg
    ? { width: compact ? '240px' : '760px', height: 'auto' }
    : learned
      ? reservedImageStyle(learned)
      : (loaded ? undefined : pendingImageBoxStyle(compact))
  // Sent-prompt (user message) images render as a small preview so an attached
  // screenshot doesn't dominate the bubble; the lightbox still opens full size
  // on click. Response images keep the large inline size. See CompactImagesCtx.
  // The className stays inline in the JSX attribute (rather than hoisted to a
  // variable) so the i18n lint's className exemption still recognizes these as
  // class strings, not untranslated copy.
  return (
    // tabIndex=-1: focusable by script (the approval hand-off) but never a Tab
    // stop of its own, so the gate adds no new stop for users who never
    // approve anything.
    <span className="relative block my-2" ref={approvedImageRef} tabIndex={-1}>
      {/* Loading skeleton: a decorative overlay ON TOP of the (still
          transparent) <img>, never a wrapper around it — the img's own layout
          contract (ms-auto on the IMG, definite max-w caps, no shrink-to-fit
          wrapper; see the className comment below) must not change shape
          between loading and loaded. The overlay is a SIBLING that replicates
          the img's box (same reserve class/style, same caps, same edge
          alignment) and unmounts on load, so the img itself never remounts.
          pointer-events-none keeps hover/click reaching the img. */}
      {!loaded && !isSvg && (
        <span
          aria-hidden="true"
          className={`mc-md-chrome pointer-events-none absolute top-0 ${compact ? 'end-0' : 'start-0'} flex items-center justify-center overflow-hidden rounded-md border border-border bg-bg-accent ${learned ? reservedImageClass(compact) + ' ' : ''}${compact ? 'max-w-[240px] max-h-[180px]' : 'max-w-[min(100%,760px)] max-h-[calc(60*var(--rest-vh,1vh))]'}`}
          style={learned ? reservedImageStyle(learned) : pendingImageBoxStyle(compact)}
        >
          <span className="absolute inset-0 animate-pulse bg-bg-hover" />
          <ImageIcon size={28} className="relative animate-pulse text-muted" aria-hidden="true" />
        </span>
      )}
      {/* The <img> is the lightbox trigger; dispatchLightbox needs the image
          element itself as currentTarget and the [data-lightbox-image] query
          relies on it being an <img>, so it can't be a <button>. Keyboard users
          reach the same lightbox via other focusable controls; a visible <img>
          preview is presentational here. */}
      {/* eslint-disable-next-line jsx-a11y/click-events-have-key-events, jsx-a11y/no-noninteractive-element-interactions */}
      <img
        ref={commentImgRef}
        src={url} alt={alt || ''} loading="lazy"
        // A remote image the user approved is fetched with NO referrer. The
        // approval binds the request this renderer initiates, but a server can
        // still 302 it onward, and a redirect target that receives the
        // dashboard URL learns the conversation it was embedded in. Suppressing
        // the referrer costs nothing here (no remote host needs it to serve an
        // image) and is the part of the redirect residual a renderer CAN close;
        // binding the final host needs the fetch under our control, which the
        // RFC records as a step-3 decision.
        {...(isRemoteMediaUrl(url) ? { referrerPolicy: 'no-referrer' as const } : {})}
        // Sent-prompt images align to the END edge, matching the bubble they
        // were sent from. `ms-auto` (logical, RTL-correct) sits on the IMG, never
        // on its wrapper: preflight makes <img> display:block so text-align is
        // inert here, and a shrink-to-fit wrapper makes the percentage in
        // `max-w-[min(100%,240px)]` resolve against its own content — silently
        // dropping the 240px cap and scattering mixed-width images. It reads
        // right only because the bubble shrink-wraps (`w-fit` in UserMessage):
        // inside a bubble stretched to its cap, moving the image to one edge
        // only moves the empty band to the other. The cap is a DEFINITE 240px,
        // not `min(100%,240px)`: a percentage max-width makes the image's
        // max-content contribution indefinite, so the bubble's `w-fit` falls
        // back to the full available width and the band never closes. 240px sits
        // below the bubble's own cap at every width the app supports, so the
        // percentage guard was redundant.
        className={`${learned && !isSvg ? reservedImageClass(compact) + ' ' : ''}${compact
          ? 'ms-auto max-w-[240px] max-h-[180px] object-contain rounded-md border border-border cursor-pointer hover:opacity-90 transition-opacity'
          : 'max-w-[min(100%,760px)] max-h-[calc(60*var(--rest-vh,1vh))] object-contain rounded-md border border-border cursor-pointer hover:opacity-90 transition-opacity'}`}
        style={imgStyle}
        onClick={(e) => onImageClick(e, src)}
        data-lightbox-image=""
        // Pages with the turn's file cards (see dispatchLightbox).
        data-lightbox-turn=""
        title={alt || src}
        onLoad={(e) => {
          const el = e.currentTarget
          if (el.naturalWidth > 0 && el.naturalHeight > 0) rememberImageDims(url, el.naturalWidth, el.naturalHeight)
          setLoaded(true)
        }}
        onError={() => {
          if (attempt + 1 < candidateUrls.length) setAttempt(attempt + 1)
          else setErrored(true)
        }}
        {...props}
        // Where boxes can be drawn, a press-and-drag on the image draws one, so
        // the browser must not take that drag to carry the image out as a file.
        {...(commentHost ? { draggable: false } : {})}
      />
      {/* Mounted once the bytes are in: before that the image is a placeholder,
          and a box drawn on it would not cover anything in the picture. */}
      {commentHost && loaded && (
        <ImageCommentLayer
          host={commentHost}
          imgRef={commentImgRef}
          src={src}
          // The file this preview loaded, decoded, so the agent is named the
          // file on disk rather than the percent-encoded destination, and a
          // root-relative image by the fallback it loaded from.
          path={loadingPath}
          alt={alt || undefined}
          line={srcLine}
          column={srcColumn}
        />
      )}
      {/* Provenance survives the click. Once loaded, a remote image is pixel
          for pixel indistinguishable from a local one, so the only record of
          where it came from would be a chip that no longer exists — and a
          reader coming back to the conversation, or reading it with a screen
          reader, has no way to tell that this chart was fetched from the
          network. The same one-key sentence the chip used, in a muted caption. */}
      {isRemoteMediaUrl(url) && <RemoteHostFact remotes={[url]} loaded className="mc-md-chrome mt-1 block text-[11px] leading-relaxed text-muted" />}
    </span>
  )
}
