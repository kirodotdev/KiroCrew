/**
 * The markdown renderer, and the composition root of its pipeline.
 *
 * What must be decided in ONE place lives here: the ordered remark and rehype
 * chains, the element-to-renderer map (`MD_COMPONENTS`), the per-block source
 * passes and their order (`MarkdownBlock`), the fence dispatch (`BlockRenderer`)
 * and the root component with its context providers. The pieces it composes
 * live under `./markdown/`, and this module re-exports their public surface
 * unchanged. The owner map is in website/docs/frontend-conventions.md.
 */
import React, { createContext, useSyncExternalStore, useContext, memo, useEffect, useId, useLayoutEffect, useMemo, useCallback, useRef, useState } from 'react'
import { capWhitespaceRuns, rehypeBoundRawDepth } from '../utils/markdownDepthBound'
import { REMARK_BASE_PLUGINS } from './markdown/remarkBase'
import { CALLOUT_ICON_TAG, CALLOUT_TITLE_TAG, MD_FRAME_CLS, MD_THEME_ROOT_CLS, rehypeMarkdownHooks } from './markdown/themeHooks'
import { CalloutIcon, CalloutTitle } from './markdown/CalloutParts'
import { canonicalChatHref, chatHrefSid, namesASession, rosterKeyFrom } from '../utils/sessionKeys'
import { propsEqualExceptRoster } from '../utils/sessionRoster'
import type { Components, ExtraProps } from 'react-markdown'
import remarkAutolinkRules from '../utils/remarkAutolinkRules'
import remarkLinkPreviewText from '../linkPreview/remarkLinkPreviewText'
import { subscribeTextPatterns, textPatternGeneration } from '../linkPreview/textPatterns'
import { remarkLatexDelimiters } from '../utils/remarkLatexDelimiters'
import remarkMath from 'remark-math'
import remarkParse from 'remark-parse'
import { unified } from 'unified'
import rehypeRaw from 'rehype-raw'
import { rehypeKatexLazy, subscribeKatex, katexGeneration, mayHoldMath } from './markdown/lazyKatex'
import type { PluggableList } from 'unified'
import type { Element as HastElement } from 'hast'
import { useBlockAssembler, maskInlineCode } from '../hooks/useBlockAssembler'
import SegmentedControl from './SegmentedControl'
import GoLink from '../guide/GoLink'
import { isGuideLinkHref } from '../guide/guideLinkHref'
import { urlTransform, ALLOWED_PROTOCOLS } from '../utils/urlTransform'
import { isDesktopAppPane } from '../lib/hostRelay'
import { safeHttpUrl } from '../lib/safeUrl'
import { useLinkMeta, type LinkMeta } from '../lib/linkMeta'
import { LinkChip, LinkCard } from './LinkPreview'
import { parseSourceLinkUrl, forgeChipLabel, type PullRequestLink } from '../utils/pullRequestLinks'
import { JiraHostsCtx } from '../lib/jiraHosts'
import { autolinkRulesGeneration, configScanBudgetExhausted, rearmConfigScanBudget } from '../utils/autolinkRules'
import { parseMarkdown } from './markdown/parseCache'
import JiraLogo from './icons/JiraLogo'
import SourceProviderMark from './SourceProviderMark'
import DiffBlock from './DiffBlock'
import ErrorNotice from './ErrorNotice'
import {
  BlockedLinkChip,
  CredentialTag,
  RedactedCodeBlock,
  RedactionCardSlot,
  RedactionProvider,
  codeHasRedactionMarkers,
  countCredentialTags,
  normalizeBlockedLinks,
  normalizeCredentialRecords,
  rehypeRedactionMarkers,
  useAllowHolds,
  type RedactionMarkers,
} from './RedactionCards'
import FoldableDiffBlock from './FoldableDiffBlock'
import RunnableCodeBlock from './RunnableCodeBlock'
import FilePathMenu, { useRevealFailure } from './FilePathMenu'
import { SmoothResize } from './SmoothResize'
import type { ContentBlock } from '../types'
import { useLanguageGeneration } from '../i18n/useLanguageGeneration'
import { CodeBlock } from './CodeBlock'
import { ExcalidrawBlock } from './ExcalidrawBlock'
import WidgetFrame from './WidgetFrame'
import MarkdownWidget from './MarkdownWidget'
import WidgetPlaceholder from './WidgetPlaceholder'
import { i18nT } from '../i18n/t'
import { toDate } from '../i18n/format'
import {
  CompactImagesCtx,
  ImageVersionCtx,
  InsideLinkCtx,
  LinkOverrideCtx,
  LinkUnfurlCtx,
  LiteralHtmlCtx,
  MdSourceCtx,
  MdBlockStartCtx,
  ParagraphNoticeSlotCtx,
  BasePathCtx,
  ChatProjectDirCtx,
  GatewayPlatformCtx,
  ChatSlotCtx,
  PathActionCtx,
  PathProbeCtx,
  QuotedContentCtx,
  ReadOnlyCodeCtx,
  SessionActionCtx,
  type InsideLink,
  type LinkUnfurl,
  type PathActions,
  type SessionActions,
} from './markdown/contexts'
import { useGatewayPlatform } from '../hooks/useGatewayPlatform'
import { artifactSlugFromHref, authoredLinkLabel, classifySessionLink, soleLinkInParagraph, useSessionChip, useUnfurlHref } from './markdown/linkTargets'
import { dashboardPreviewRef, dashboardPreviewTargetFromHref } from '../utils/dashboardPreview'
import { claimChatKey, claimChatLink } from '../app-sdk/chatLinkClaims'
import { openInternalLink } from '../utils/internalNav'
import { ClosedSessionNotice } from './markdown/ClosedSessionNotice'
import { withPeerMarkdown } from './markdown/PeerMarkdown'
import { activatePath, isFileLinkDest, isPathCandidate, splitLineRef, usePathResolution } from './markdown/pathReferences'
import { ELEMENT_OVERRIDES, sp, textOf } from './markdown/elements'
import { wearsRefusedLinkCue } from './markdown/refusedLinkCue'
import { linkAddress, useLinkAddressTip } from './markdown/linkAddressTip'
import { useFilePeek } from './markdown/filePeek'
import { SourceTitleTip } from './markdown/sourceTitleTip'
import { MD_FLOW_ROOT_CLS, MD_PARAGRAPH_CLS } from './markdown/typography'
import { InlineCode } from './markdown/InlineCode'
import { MarkdownTable } from './markdown/MarkdownTable'
import { ImgWithFallback, parentDirOf } from './markdown/ImgWithFallback'
import { WINDOWS_ABS_PATH_RE, decodeLocalPath } from '../utils/urlTransform'
import { DeferredMedia, MdSourceEl } from './markdown/remoteMedia'
import { MermaidBlock } from './markdown/MermaidBlock'
import { PlantUmlBlock } from './markdown/PlantUmlBlock'
import { APPROVAL_COMMAND_TAG } from '../lib/approvalNotificationBody'
import { FormattedPayloadCard } from '../pages/chat/ToolDetails'
import { isGenericLang, looksLikeMarkdown } from './markdown/markdownSniff'
import { ALLOWED_TAGS, VERBATIM_CONTENT_TAGS, rehypeSanitize, remarkVerbatimUnknownTags } from './markdown/sanitize'
import { remarkLiteralHtml } from './markdown/literalHtml'
import { rehypeMarkSvgWithoutWidth } from './markdown/markSvgWithoutWidth'
import { directionProps, rehypeContentDirection } from './markdown/contentDirection'
import { holdsSessionRef, rehypeMarkFencedCode, rehypeSessionRefPunctuation, rehypeSourcepos, rehypeStableRootKeys, rehypeUnwrapBlocks, remarkSoftBreaks, SESSION_REF_TRAILING } from './markdown/treeTransforms'
import { GLOW_TAIL_CHARS, REVEAL_IDLE_SETTLE_MS, rehypeStreamingCaret, rehypeStreamingGlow, rehypeStreamingReveal } from './markdown/streamingEffects'
import { deferIncompleteStreamingTable, holdPartialTableRow } from './markdown/streamingTable'
import { closeCjkAutolinkBoundaries, encodeRefusedLinkDestinations } from './markdown/linkBoundaryRepair'
import { guideUntrusted } from '../guide/guideMarkers'

export { artifactSlugFromHref, soleLinkInParagraph, unfurlableHref } from './markdown/linkTargets'
export { isPathCandidate, splitLineRef } from './markdown/pathReferences'
export { BasePathCtx, CompactImagesCtx, ImageVersionCtx, LinkOverrideCtx, LinkUnfurlCtx, MdSourceCtx } from './markdown/contexts'
export type { LinkOverride, LinkUnfurl } from './markdown/contexts'
export { MERMAID_FONTS_READY_CAP_MS } from './markdown/MermaidBlock'
export { COPIED_FLASH_MS, COPY_FAILED_FLASH_MS } from './markdown/copyFeedback'
export { pendingImageBoxStyle, reservedImageClass, reservedImageStyle } from './markdown/ImgWithFallback'
export { rehypeSanitize, remarkVerbatimUnknownTags } from './markdown/sanitize'
export { rehypeStableRootKeys } from './markdown/treeTransforms'
export { dispatchLightbox, Lightbox } from './markdown/Lightbox'

/** A leading URL scheme (`https:`, `mailto:`, `vscode:`), RFC 3986 spelling. */
const URL_SCHEME_RE = /^[a-z][a-z\d+.-]*:/i

/** Default markdown anchor, unless a `LinkOverrideCtx` provider claims the href.
 *
 * Extracted from the inline `MD_COMPONENTS.a` so it can read context (it is a
 * component, so hooks are legal here). Only ALLOWED_PROTOCOLS links (editor
 * schemes) keep in-place navigation; everything else opens in a new tab. */
type MdAnchorProps = React.AnchorHTMLAttributes<HTMLAnchorElement> & ExtraProps & {
  /** Sentence punctuation that followed a session link, moved here by
   *  `rehypeSessionRefPunctuation` so it renders before the inline notice. */
  [SESSION_REF_TRAILING]?: string
}

/** Whether a link's visible text is a URL of the issue, pull request or merge
 *  request that its href points to, as for a bare URL or an autolink. The label
 *  is parsed like the href, Jira hosts included. Parsing drops a trailing slash
 *  and lowercases the host, and a label without a scheme gets `https://`. An
 *  empty label also counts, because it holds no text to keep. */
function labelIsSourceUrl(label: string, source: PullRequestLink, jiraHosts: readonly string[]): boolean {
  const text = label.trim()
  if (!text) return true
  let candidate = text
  try {
    new URL(text)
  } catch {
    candidate = `https://${text}`
  }
  return parseSourceLinkUrl(candidate, [], jiraHosts)?.url === source.url
}

/** A guide link (`/go/setting/<id>`, `/go/place/<id>`) is claimed before any
 *  other reading of the href: never probed as a file, never unfurled, and its
 *  press starts the guide (`GoLink`). A `LinkOverrideCtx` claim still wins. */
function MdAnchor(props: MdAnchorProps) {
  const override = useContext(LinkOverrideCtx)
  const { href, children } = props
  const claimed = href && override ? override({ href, children }) : null
  // `InsideLinkCtx`: a code span in the label renders as text, so the press
  // reaches the link instead of copying the label.
  if (!claimed && isGuideLinkHref(href)) return <GoLink href={href as string} {...directionProps(props.node)}><InsideLinkCtx.Provider value="local">{children}</InsideLinkCtx.Provider></GoLink>
  return <MdAnchorBody {...props} />
}

function MdAnchorBody({ node, href, children, [SESSION_REF_TRAILING]: trailing }: MdAnchorProps) {
  const override = useContext(LinkOverrideCtx)
  const probeEnabled = useContext(PathProbeCtx)
  const actions = useContext(PathActionCtx)
  const chatProjectDir = useContext(ChatProjectDirCtx)
  const basePath = useContext(BasePathCtx)
  // The override is resolved FIRST and wins outright — Issue Radar's in-app
  // issue/PR affordance must keep beating a link preview. Feeding `null` into
  // the unfurl gate for a claimed href also means a claimed link is never
  // fetched, so the priority holds at the network boundary, not just visually.
  const claimed = href && override ? override({ href, children }) : null
  // Jira, GitHub, and GitLab issue / PR / MR URLs chip synchronously from the
  // URL alone (provider mark + reference) — no fetch, unlike the unfurl chip
  // below, so these chips render in user messages and with `link_previews`
  // off. Jira instances sit behind auth, so an unfurl of one can never
  // succeed; GitHub/GitLab pages unfurl fine but only in assistant messages
  // and only when the operator opted in, which left forge links as raw text
  // in most contexts (#2579). The parser matches hostnames EXACTLY
  // (`github.com` / `gitlab.com`, `www.` stripped) — a lookalike host such as
  // `evil-github.com.attacker.test` falls through to the plain anchor.
  // Self-hosted Jira instances come through `JiraHostsCtx` from the operator
  // allowlist. Forge chips additionally require `safeHttpUrl`: the chip keeps
  // the AUTHORED href (preserving e.g. `#issuecomment` fragments the parser's
  // canonical url drops), so a credential-smuggling `user:pass@github.com`
  // href must never be dressed up as a trusted-looking chip.
  const jiraHosts = useContext(JiraHostsCtx)
  const sessionActions = useContext(SessionActionCtx)
  const source = useMemo(() => {
    if (!href || claimed) return null
    const link = parseSourceLinkUrl(href, [], jiraHosts)
    if (!link) return null
    if (link.provider === 'jira') return link
    return safeHttpUrl(href) ? link : null
  }, [href, claimed, jiraHosts])
  // A chipped link is never handed to the unfurl gate — mirroring `claimed`,
  // so the no-fetch guarantee holds at the network boundary, not just visually.
  const target = useUnfurlHref(claimed || source ? null : href)
  const meta = useLinkMeta(target ?? undefined, target !== null)
  let localHref: string | null = null
  // Set when `localHref` is a relative link joined to the previewed document.
  let docRelative = false
  // The previewed file's folder: '' for a file at the POSIX root, `~` for one
  // directly in the home folder. null when no rooted document names itself, or
  // when this host has no open handler and so nothing could follow the link.
  const docDir = basePath && (actions.onFileOpen || actions.onFolderOpen) && (basePath.startsWith('/') || basePath.startsWith('~/') || WINDOWS_ABS_PATH_RE.test(basePath)) ? parentDirOf(basePath) : null
  // A drive path (`C:/…`, or `C:\…` as micromark's `C:%5C…`) is the Windows
  // form of a rooted `/…` link: the same probe and file-panel open.
  // shortcut: in the backslash form CommonMark reads a backslash before ASCII
  // punctuation as an escape, so `C:\me\.kiro\a.md` arrives as `C:\me.kiro\a.md`
  // and the probe names a different path (`<…>` destinations unescape too).
  // The forward-slash form has no such loss. Upgrade only if agents commonly
  // emit backslash links into dot- or underscore-led folders: that needs a
  // remark pass that reads the raw source offsets.
  const driveHref = href ? decodeLocalPath(href) : ''
  const isDriveLink = WINDOWS_ABS_PATH_RE.test(driveHref)
  if (href?.startsWith('/')) {
    try {
      const decodedHref = decodeURIComponent(href)
      if (!decodedHref.startsWith('//')) localHref = decodedHref
    } catch { /* keep it a normal link */ }
  } else if (isDriveLink) {
    localHref = driveHref
  } else if (href && !URL_SCHEME_RE.test(href) && !href.startsWith('#') && !href.startsWith('?')) {
    // A scheme-less, unrooted destination shaped like a path (`src/a.ts`,
    // `~/notes.md`) is the same file reference the inline chip resolves: the
    // chip joins it to the chat's project and opens it, while as a link it
    // used to open a new tab at a dashboard URL that names nothing. Only the
    // probe's confirmation changes the click (see `onPathClick`), so a
    // relative link to something that is not a file stays an ordinary link.
    //
    // A RELATIVE destination needs a folder it is relative to. A previewed
    // document (`BasePathCtx`, the file's own absolute path) supplies its
    // directory, the same base its relative images use, so the link is joined
    // to it here and probed as an absolute path. `..` is kept for the
    // backend's realpath, as the image join keeps it. A chat transcript
    // supplies its project (`ChatProjectDirCtx`), which `usePathResolution`
    // joins. With neither, a relative link keeps its plain link rather than
    // opening a same-named file from the gateway's directory. `~/` names the
    // gateway user's home on every host, so it needs no base.
    try {
      const decodedHref = decodeURIComponent(href)
      const path = splitLineRef(decodedHref).path
      if (decodedHref.startsWith('~/')) {
        if (isPathCandidate(path)) localHref = decodedHref
      } else if (docDir != null) {
        // The shape test runs on the JOINED path: an authored link to a bare
        // `sibling.md` carries no separator of its own, and once joined it is
        // a rooted path like any other.
        // A `?query` or `#heading` suffix is for the browser, not part of the
        // file name, so it is cut from the RAW href before decoding: an
        // encoded `%23` is a filename character and stays.
        // shortcut: the heading itself is not revealed, only the file opens.
        const rel = decodeURIComponent(href.replace(/[?#].*$/, '')).replace(/^\.\//, '')
        const joined = docDir + (WINDOWS_ABS_PATH_RE.test(docDir) ? '\\' : '/') + rel
        if (isPathCandidate(splitLineRef(joined).path)) {
          localHref = joined
          docRelative = true
        }
      } else if (chatProjectDir != null && isPathCandidate(path)) {
        localHref = decodedHref
      }
    } catch { /* keep it a normal link */ }
  }
  // Where the link goes, for the code spans in its label (`InsideLinkCtx`): a
  // scheme or a protocol-relative `//host` leaves the dashboard; anything else
  // is a local address.
  const linkKind: InsideLink = href && !isDriveLink && (URL_SCHEME_RE.test(href) || href.startsWith('//')) ? 'external' : 'local'
  // Decoded but NOT narrowed to root-relative: the app mints its own share links
  // absolute, and the recognizer's origin check is what refuses a foreign one.
  let sessionCandidate: string | null = null
  if (href) {
    try {
      sessionCandidate = decodeURIComponent(href)
    } catch { /* keep it a normal link */ }
  }
  // The session parameter this href carries, verbatim. Handed to
  // `classifySessionLink` below rather than a pre-resolved key, because that
  // helper owns which spellings name a session — so a short `?sid=chat-1380`
  // resolves here exactly as the same short name does in a backtick chip.
  const sessionHrefSid = sessionCandidate ? chatHrefSid(sessionCandidate) : null
  // Whether this href NAMES a same-origin chat session: by SHAPE (closed/unknown
  // too, `namesASession`), or as an exact open roster key of another shape (a
  // cron-born title key, `rosterKeyFrom`, #41426), so its active session is inert
  // like a chat-shaped one. Shared helpers rather than re-spelled here: declining
  // only the full key left an authored
  // `?sid=chat-9999` to navigate to exactly the dead session view this interception
  // exists to prevent (#9914), and a spelling added to the resolver alone would
  // re-open that hole if this gate kept its own copy of the grammar.
  const sessionHrefNamesSession = !!sessionHrefSid && (namesASession(sessionHrefSid) || (!!sessionActions.sessions && rosterKeyFrom(sessionHrefSid, sessionActions.sessions) !== null))
  // Whether this renderer is wired to route sessions at all — the SAME predicate
  // `resolveSessionChip` guards on (`onSessionOpen` AND `sessions`), so the link
  // affordance and the click handler can never disagree. Both must be present:
  // `ChatPage` keeps `onSessionOpen` wired but WITHHOLDS `sessions` while offline
  // (`sessions={connected ? sessionTitles : undefined}`), and a no-controller
  // render (e.g. an SDK `user` message row) has neither. In either case there is
  // nothing that could switch sessions, so a `?sid=` link must stay an ordinary
  // navigating link rather than be swallowed.
  const sessionRouting = !!(sessionActions.onSessionOpen && sessionActions.sessions)
  // Same gate as the inline chip, so a link and a bare key naming one session
  // cannot disagree about whether it is reachable.
  // A closed session the page can resume counts too (`useSessionChip`): its
  // background probe can turn a `?sid=` the open roster does not hold into a live,
  // resumable chip, so this — not the roster alone — is the switchable case.
  // The label is what the reader sees standing for the session, so a notice
  // about it says "the old run" rather than a key the prose never showed.
  const sessionLink = useSessionChip(sessionHrefSid, sessionActions, sessionHrefSid ? textOf(children) : undefined)
  // ONE classification drives the hover text, so the anchor never resolves the
  // key a second time of its own — a second copy drifts, and that drift is the
  // false "not open" tooltip (#18036). `classifySessionLink` reports `not-open`
  // ONLY for a sid the roster genuinely does not hold (a full key the roster
  // lacks, or a short name whose number no open slot answers to): the active
  // session is open, and a short name we cannot pin to one slot (ambiguous, or a
  // message with no write time) may name an open session, so both stay silent
  // rather than lie. The extra `!sessionLink` guard keeps the tooltip off a
  // CLOSED-but-resumable session `useSessionChip` has resolved into a live chip —
  // "not open" would be false for a session the reader can reopen from here.
  const sessionClass = sessionHrefSid ? classifySessionLink(sessionHrefSid, sessionActions) : null
  const sessionHrefNotOpen = !sessionLink && sessionClass?.kind === 'not-open'
  // The attribute carries the canonical key: a modified click goes to the browser,
  // and an authored `dashboard_…` sid would open a session `?sid=` cannot resolve.
  const sessionHref = sessionLink && sessionCandidate ? canonicalChatHref(sessionCandidate, sessionLink.key) : null
  const onSessionClick = (e: React.MouseEvent<HTMLAnchorElement>) => {
    // Only the PLAIN click is reinterpreted; the href stays real so Cmd+click
    // still opens the session in its own tab.
    const plainPrimaryClick = e.button === 0 && !e.metaKey && !e.ctrlKey && !e.altKey && !e.shiftKey
    if (!plainPrimaryClick) return
    // A resolvable session opens in place. A chat-session href that does NOT
    // resolve is swallowed rather than left to the browser. `useSessionChip`
    // returns null in two cases, both correctly declined here:
    //   - an unknown key, or a closed one whose probe has not answered yet — its
    //     raw `?sid=` would navigate to a session the controller cannot load,
    //     landing on a dead/blank view (#9914);
    //   - the ACTIVE session's own key (`resolveSessionChip` rejects
    //     `key === activeSession`) — a plain click is a no-op on the session you
    //     are already in, matching the backtick chip, which renders the active
    //     key as inert. Cmd/Ctrl/middle-click still opens the real href for
    //     anyone who actually wants a duplicate tab.
    //
    // Both branches require `sessionRouting` — the renderer must actually be
    // able to route sessions. When it cannot (offline: `sessions` withheld; or a
    // no-controller render: neither wired), a `?sid=` link is an ordinary
    // external link and keeps navigating as before, never a dead no-op.
    if (sessionLink) {
      e.preventDefault()
      // Claim before switching: a pinned panel would switch straight back. Open
      // chats only; a closed one keeps its click-time check and failure notice.
      if (sessionActions.claimChatLinks && sessionActions.sessions?.has(sessionLink.key) && claimChatKey(sessionLink.key)) return
      sessionLink.open(sessionLink.key)
    } else if (sessionHrefNamesSession && sessionRouting) {
      e.preventDefault()
    }
  }
  // Every gate on the probe but the streaming one (`probeEnabled`), which
  // opens when the block closes.
  const probeable = !claimed
    && !!localHref
    // `C:/artifacts/x` parses as scheme `c:` with path `/artifacts/x`, which is
    // not an artifact route: a drive link is always a file reference.
    && (isDriveLink || !artifactSlugFromHref(localHref))
    && !!(actions.onFileOpen || actions.onFolderOpen)
  const pathResolution = usePathResolution(localHref ?? '', probeEnabled && probeable)
  // A path-shaped link to a FILE (not a route, see `isFileLinkDest`) whose probe
  // says `missing` carries a local-path href, which the browser resolves against
  // the dashboard origin into a new tab that names nothing. It drops its
  // navigation and link dress to match the inline copy chip for the same path,
  // while a rooted route-shaped link keeps working. The `candidate` and
  // `missing` guards hold a confirmed file/dir and a route to their own paths.
  const missingFileLink = pathResolution.candidate
    && pathResolution.kind === 'missing'
    && (docRelative || isFileLinkDest(pathResolution.splitPath))
  // askAgent on: a transcript link holds no draft (the host composer's draft is
  // persisted per slot), and a blocked or failed reveal is gateway-side.
  const reveal = useRevealFailure(localHref ?? undefined)
  const onPathClick = (e: React.MouseEvent<HTMLAnchorElement>) => {
    const plainPrimaryClick = e.button === 0 && !e.metaKey && !e.ctrlKey && !e.altKey
    if (pathResolution.probePending && plainPrimaryClick) {
      e.preventDefault()
      return
    }
    // A missing file link swallows the plain click rather than letting the
    // browser follow its local-path href to a dead dashboard tab. A modified
    // click (Cmd/Ctrl/middle) still reaches the browser, exactly as the muted
    // not-open session link leaves it.
    if (missingFileLink) {
      if (plainPrimaryClick) e.preventDefault()
      return
    }
    if (!pathResolution.candidate
      || (pathResolution.kind !== 'file' && pathResolution.kind !== 'dir')
      || !plainPrimaryClick) return
    e.preventDefault()
    activatePath(
      pathResolution.path,
      pathResolution.kind,
      e.shiftKey,
      actions,
      reveal.onError,
      pathResolution.line,
      pathResolution.endLine,
    )
  }
  // In a desktop-app pane, CSP `frame-src` refuses an in-place navigation to an
  // editor scheme and blanks the frame, so ask the app to open it instead.
  const onEditorLinkClick = (e: React.MouseEvent<HTMLAnchorElement>) => {
    const plainPrimaryClick = e.button === 0 && !e.metaKey && !e.ctrlKey && !e.altKey && !e.shiftKey
    if (!plainPrimaryClick || !href || !isDesktopAppPane()) return
    e.preventDefault()
    window.open(href, '_blank', 'noopener,noreferrer')
  }
  // A destination `urlTransform` REJECTED arrives here as '' — react-markdown's
  // defaultUrlTransform sentinel for a scheme outside its allowlist (a custom
  // scheme like `obsidian:`, a `javascript:`/`data:` payload the gate refuses
  // on purpose, or an empty `[x]()` destination). '' is not nullish, so the
  // plain-anchor return's `sessionHref ?? href` handed the DOM `<a href="">` —
  // an ordinary-looking link the browser resolves against the CURRENT page, so
  // "copy link address" yielded the dashboard's own session URL (issue #9925).
  // A rejected destination must not be an anchor at all: render the label as
  // inert text — no href, no target/rel, no click handlers — the same trade
  // TrustAppModal's `safeHref` makes for an untrusted destination. The absent
  // case (`<a>` with no href at all) is a non-navigating placeholder anyway and
  // takes the same path. `InsideLinkCtx` is deliberately NOT provided: it only
  // exists to keep a label's code span from stealing the enclosing anchor's
  // click, and with no anchor the label is ordinary prose — its code spans
  // re-enter the normal inline-code ladder (click-to-copy, and for session-key
  // or confirmed-path shaped spans, their usual chips), pinned by the
  // rejected-destinations tests.
  // Punctuation `rehypeSessionRefPunctuation` lifted off the text after a
  // session link is the sentence's own; whatever this anchor renders as, it
  // goes back right after it, so no branch can swallow a full stop.
  const keep = (el: React.ReactElement) => (trailing ? <>{el}{trailing}</> : el)
  // Where a plain link goes, shown when the pointer rests on it or keyboard
  // focus lands on it; only the plain anchor below renders it. A session link
  // already explains itself on hover; `linkAddress` decides which other links
  // have an address to show.
  const addressTip = useLinkAddressTip(
    href && !sessionHrefNamesSession ? linkAddress(href) : undefined,
  )
  // The file peek (`markdown/filePeek.tsx`): a link the probe confirmed as a
  // local FILE, carrying a line reference, shows the lines around that line
  // when the pointer rests on it or keyboard focus lands on it, unless
  // `dashboard.feature_previews.link_peeks` is off. A path has no address for the bubble to
  // show, so the two never meet on one link; the peek's handlers replace the
  // bubble's below all the same, so one link has one pop-up. The click is
  // `onPathClick`, unchanged.
  const peekId = useId()
  const peekFile = useMemo(
    () => (pathResolution.candidate && !pathResolution.probePending && pathResolution.kind === 'file' && pathResolution.line != null
      ? { path: pathResolution.path, line: pathResolution.line, endLine: pathResolution.endLine }
      : null),
    [pathResolution.candidate, pathResolution.probePending, pathResolution.kind, pathResolution.path, pathResolution.line, pathResolution.endLine],
  )
  // The read is made on behalf of the chat (`ChatSlotCtx`), as the side
  // panel's own read of the file is, so a chat on a remote environment is
  // refused the gateway host's copy by the server, not only by the client.
  const chatSlot = useContext(ChatSlotCtx)
  const filePeek = useFilePeek(peekFile, `${peekId}-file-peek`, chatSlot)
  // A source chip names its change or issue in the bubble once the gateway
  // answers with a title; until then, and when it has none, it shows the address.
  const forgeLabel = source ? forgeChipLabel(source) : null
  const jiraLabel = source?.provider === 'jira' ? `${source.repo}-${source.number}` : null
  const sourceLabel = jiraLabel ?? forgeLabel
  // The inert label carries the refused-link cue: a muted dotted underline and
  // a generic reason, as the hover title and as visually-hidden generated
  // content for touch, keyboard and screen-reader users. The reason lives in a
  // `::after` pseudo-element rather than a text node, so the label's DOM text
  // stays exactly what the source renders: inline commenting's sourcePos
  // alignment walks text nodes against the source span, and copying a message
  // must not paste the reason into the sentence. Both forms of a refusal reach
  // here: urlTransform's '' sentinel (a custom scheme, an empty destination)
  // and an href the sanitizer deleted outright (`javascript:`, `data:`), which
  // arrives absent exactly like a raw `<a>` that never had one, so the absent
  // case wears the cue too, except a named in-page anchor or an empty one
  // (`wearsRefusedLinkCue`), which stay plain prose. The reason never names
  // the destination: it is already gone by the time this component runs.
  if (!href && wearsRefusedLinkCue(node)) {
    const reason = i18nT('components.markdownRenderer.refused_link_destination')
    return keep(
      <span
        {...sp(node)}
        data-refused-link=""
        data-refused-reason={` (${reason})`}
        title={reason}
        className="text-muted underline decoration-dotted decoration-muted underline-offset-2 after:sr-only after:content-[attr(data-refused-reason)]"
      >
        {children}
      </span>,
    )
  }
  if (!href) return keep(<span {...sp(node)}>{children}</span>)
  if (claimed) return keep(<>{claimed}</>)
  if (source && sourceLabel && !labelIsSourceUrl(textOf(children), source, jiraHosts)) {
    // Text the author wrote in place of the URL stays visible: the chip would
    // replace it with a reference built from the URL. The provider's mark
    // beside the text still identifies the source. A Jira link points at the
    // parser's canonical url, as the Jira chip does: a Jira source skips the
    // `safeHttpUrl` check, so its raw href may carry credentials.
    const address = source.provider === 'jira' ? source.url : href
    return keep(
      <SourceTitleTip url={source.url} label={sourceLabel} address={address}>
        {handlers => (
          <a
            {...sp(node)}
            href={address}
            target="_blank"
            rel="noopener noreferrer"
            className="text-accent underline underline-offset-2 decoration-accent/40 hover:decoration-accent"
            {...handlers}
          >
            <span className="mr-1 inline-flex align-middle">
              <SourceProviderMark provider={source.provider} size={12} />
            </span>
            <InsideLinkCtx.Provider value={linkKind}>{children}</InsideLinkCtx.Provider>
          </a>
        )}
      </SourceTitleTip>,
    )
  }
  if (source && jiraLabel) {
    return keep(
      <SourceTitleTip url={source.url} label={jiraLabel} address={source.url}>
        {handlers => (
          <span className="group inline-flex max-w-full items-center gap-1 rounded-md border border-border/60 bg-accent/10 px-1.5 py-px align-baseline text-[13px] mc-md-ref-chip mc-md-chrome transition-colors hover:border-border hover:bg-accent/20 focus-within:border-border">
            <a
              href={source.url}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex min-w-0 items-center gap-1.5 text-text no-underline focus-ring"
              {...handlers}
            >
              <JiraLogo size={12} className="shrink-0" />
              <span className="truncate max-w-[24ch]">{jiraLabel}</span>
            </a>
          </span>
        )}
      </SourceTitleTip>,
    )
  }
  if (source && forgeLabel) {
    return keep(
      <SourceTitleTip url={source.url} label={forgeLabel} address={href}>
        {handlers => (
          <span className="group inline-flex max-w-full items-center gap-1 rounded-md border border-border/60 bg-accent/10 px-1.5 py-px align-baseline text-[13px] mc-md-ref-chip mc-md-chrome transition-colors hover:border-border hover:bg-accent/20 focus-within:border-border">
            <a
              href={href}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex min-w-0 items-center gap-1.5 text-text no-underline focus-ring"
              {...handlers}
            >
              {/* The provider's logo, a registered provider's own mark, or the one
                  neutral glyph every source-link surface shares. */}
              <SourceProviderMark provider={source.provider} size={12} />
              <span className="truncate max-w-[32ch]">{forgeLabel}</span>
            </a>
          </span>
        )}
      </SourceTitleTip>,
    )
  }
  if (target && meta) {
    return keep(
      <LinkChip meta={meta} href={target} authored={authoredLinkLabel(textOf(children), target)}>
        <InsideLinkCtx.Provider value={linkKind}>{children}</InsideLinkCtx.Provider>
      </LinkChip>,
    )
  }
  let ext = false
  try { ext = !!href && ALLOWED_PROTOCOLS.has(new URL(href, 'http://x').protocol) } catch { /* not a URL */ }
  const editorLink = ext && !sessionLink && !href?.startsWith('#')
  // A confirmed session link is in-app navigation, so it keeps in-place semantics.
  // So does a `#heading` link: the renderer scrolls to it (see handleClick).
  if (sessionLink || href?.startsWith('#')) ext = true
  // A missing file link keeps no `target="_blank"`: the plain click is swallowed,
  // and dropping the new-tab attribute keeps it from advertising a dead tab. It
  // joins `ext` here (after `editorLink` is read, which a local-path href already
  // excludes) so the anchor's target/rel branch stays untouched.
  if (missingFileLink) ext = true
  // A link the probe confirmed as a file or folder gets the path chip's
  // right-click menu. Its text is the author's, not the path, so the menu
  // names the path before any row opens or runs it. A link that can get the
  // menu is wrapped from its first render, probed yet or not, with the menu
  // off until the probe confirms it: wrapping only then would replace the
  // <a>, dropping its focus or hover. So the wrap reads no input that the
  // probe or a closing stream changes.
  const pathMenuLink = probeable && pathResolution.shaped && !sessionHrefSid
  const pathMenuKind = pathMenuLink && pathResolution.candidate && (pathResolution.kind === 'file' || pathResolution.kind === 'dir') ? pathResolution.kind : null
  const withPathMenu = (el: React.ReactElement) => (pathMenuLink
    ? (
        <FilePathMenu
          filePath={pathResolution.path}
          kind={pathMenuKind ?? undefined}
          line={pathResolution.line}
          disabled={!pathMenuKind}
          onFileOpen={actions.onFileOpen && pathMenuKind ? () => activatePath(pathResolution.path, pathMenuKind, false, actions, reveal.onError, pathResolution.line, pathResolution.endLine) : undefined}
          onFolderOpen={actions.onFolderOpen}
          showPath
        >
          {el}
        </FilePathMenu>
      )
    : el)
  // A touch hold on a path chip inside the label, or a gesture from inside that
  // chip's open menu (a portal, outside this anchor), belongs to the chip: a
  // cancelled event makes the link's own trigger stand aside.
  const leaveToNestedMenu = (e: React.PointerEvent<HTMLAnchorElement> | React.MouseEvent<HTMLAnchorElement>) => {
    if ('pointerType' in e && e.pointerType === 'mouse') return
    const target = e.target as Element
    if (!e.currentTarget.contains(target) || target.closest('[data-path-kind]')) e.preventDefault()
  }
  return (
    <>
    {withPathMenu(<a
      {...sp(node)}
      // A drive path in the DOM would parse as a one-letter `c:` scheme, which
      // a click the probe does not take (a modified click, a non-file answer)
      // would hand to the OS as an external protocol. Rooting it on the
      // dashboard origin gives it what an unopened `/home/…` link has: a
      // same-origin address. With no file handler, a plain click opens a new
      // dashboard tab at `/C:/…`; it never reaches the OS as a `c:` protocol.
      // website/docs/frontend-conventions.md (URL sanitization) rests on this.
      href={sessionHref ?? (isDriveLink ? `/${href}` : href)}
      // A `/chat?sid=` href is never a path, so the session branch wins outright.
      // One predicate gates the handler, because a link that RESOLVES necessarily
      // names a session too (shape or roster key) — so the two branches inside the handler
      // split the same population rather than needing different gates: resolvable
      // switches in place, and one that names a session but does not resolve (a
      // closed or unknown key, a short name no open session answers to, or the
      // active session's own key) is intercepted and declined rather than left to
      // navigate the browser to a dead `?sid=` view (#9914) or a duplicate tab.
      onClick={sessionHrefNamesSession
        ? onSessionClick
        : (pathResolution.candidate ? onPathClick : (editorLink ? onEditorLinkClick : undefined))}
      title={sessionLink && !sessionLink.failure
        ? `${sessionLink.title}\n${i18nT('components.markdownRenderer.click_to_switch_to_this_session')}`
        : sessionHrefNotOpen
          ? i18nT('components.markdownRenderer.session_closed_link_disabled')
          : undefined}
      {...(ext ? {} : { target: '_blank', rel: 'noopener noreferrer' })}
      // A session link that names a session but cannot open one drops the live-link
      // affordance rather than keeping it and doing nothing. The click is swallowed
      // deliberately (#9914: navigating a dead `?sid=` is worse than not moving), so
      // the accent underline was promising an action that never came — every time,
      // for every old transcript naming a session that has since closed. Muted and
      // unadorned is the same answer the backtick chip gives an unresolved key: no
      // affordance, and the href stays intact so a modified click still works.
      className={missingFileLink || (sessionHrefNamesSession && !sessionLink && sessionRouting)
        ? 'text-muted'
        : 'text-accent underline underline-offset-2 decoration-accent/40 hover:decoration-accent'}
      // Before the tip's handlers: a link with an address tip is never a path
      // link, so neither pair overrides the other.
      onPointerDown={pathMenuKind ? leaveToNestedMenu : undefined}
      onContextMenu={pathMenuKind ? leaveToNestedMenu : undefined}
      // One pop-up per link: the file peek's handlers when it has one, else the
      // address bubble's. The peek's pointer-down runs after the nested-menu
      // guard above, so neither shadows the other on a path link.
      ref={filePeek.ref}
      {...(filePeek.active
        ? { ...filePeek.handlers, onPointerDown: (e: React.PointerEvent<HTMLAnchorElement>) => { if (pathMenuKind) leaveToNestedMenu(e); filePeek.handlers.onPointerDown?.(e) } }
        : addressTip.handlers)}
    >
      <InsideLinkCtx.Provider value={linkKind}>{children}</InsideLinkCtx.Provider>
      {/* The not-open explanation reaches touch / keyboard / AT users as a
          visually-hidden description APPENDED to the anchor's accessible name —
          a native `title` renders only on mouse hover, so without this the muted
          link stayed the "dead link or bug?" mystery #10344 reported for exactly
          those users. It is a trailing span (not an `aria-label`) so the link's
          own text stays the accessible NAME and screen readers still announce it
          — the review finding on #18036 was that an `aria-label` REPLACED the
          text, making several such links sound identical. Same string, gated by
          the same `not-open` classification, so it never claims a state we cannot
          verify (the ambiguous / no-timestamp cases stay silent here too). */}
      {sessionHrefNotOpen && (
        <span className="sr-only">{` (${i18nT('components.markdownRenderer.session_closed_link_disabled')})`}</span>
      )}
    </a>)}
    {addressTip.bubble}
    {filePeek.panel}
    {/* The sentence's own punctuation, before the notice: "See the old run."
        keeps its full stop beside the link, and the notice follows the
        sentence instead of splitting it. */}
    {trailing}
    <ClosedSessionNotice failure={sessionLink?.failure} name={sessionLink?.title ?? ''} />
    {reveal.error && (
      <ErrorNotice variant="inline" className="mc-md-chrome ml-1.5 align-baseline" message={reveal.error} askAgent onDismiss={reveal.clear} testId="md-link-reveal-error" />
    )}
    </>
  )
}

/**
 * Default markdown paragraph — except when the paragraph IS a single link, in
 * which case the resolved link renders as a block card instead.
 *
 * Position is the whole selection rule: a link surrounded by prose is a chip
 * (see `MdAnchor`), a link standing alone is a card. `LinkCard` replaces the
 * `<p>` rather than nesting inside it, so the card is a block-level sibling of
 * the surrounding paragraphs.
 *
 * Jira issue URLs take a synchronous branch of the same rule, mirroring
 * `MdAnchor`'s chip: Jira instances sit behind auth, so the unfurl fetch can
 * never be relied on to produce a preview for them. The card is built from the
 * URL alone (provider mark, issue key, instance host) with NO request, and
 * recognition is the same allowlist-gated parse as the chip (`JiraHostsCtx`).
 * It obeys the same `enabled`/`live` gate as the fetched card, so ungated
 * surfaces (file previews, artifact pages, sourcePos mode) and streaming tails
 * keep today's inline chip.
 */
function MdParagraph({ node, children }: React.HTMLAttributes<HTMLParagraphElement> & ExtraProps) {
  const override = useContext(LinkOverrideCtx)
  const { enabled: cardsOn, live } = useContext(LinkUnfurlCtx)
  const jiraHosts = useContext(JiraHostsCtx)
  const sole = soleLinkInParagraph(node)
  const jira = useMemo(() => {
    if (!sole?.href || !cardsOn || live) return null
    const link = parseSourceLinkUrl(sole.href, [], jiraHosts)
    return link?.provider === 'jira' ? link : null
  }, [sole?.href, cardsOn, live, jiraHosts])
  // A recognized Jira link never reaches the unfurl machinery: its card is
  // synchronous, so handing the href on would only add a fetch whose result
  // is discarded.
  const target = useUnfurlHref(jira ? null : sole?.href)
  // Same priority rule as MdAnchor: a link the override owns stays an in-app
  // affordance inside an ordinary paragraph, never a card. The provider is a
  // pure render prop (Issue Radar's returns a RefLink element), and the probe
  // only runs when a card is otherwise on the table.
  const cardHref = jira ? sole?.href ?? null : target
  const claimed = !!(cardHref && override && override({ href: cardHref, children: sole?.text }))
  const unfurl = claimed ? null : target
  const meta = useLinkMeta(unfurl ?? undefined, unfurl !== null)
  if (jira && !claimed) {
    // `jira.url` (the parser's canonical form), NEVER `sole.href`: this branch
    // sits before the `safeHttpUrl()` rejection the unfurl path gets, so the
    // raw href could still carry Basic-auth userinfo. The canonical URL is
    // rebuilt from hostname+port alone — credentials cannot survive into it —
    // and it is the same target the inline chip's anchor already uses.
    return (
      <LinkCard
        meta={jiraCardMeta(jira)}
        href={jira.url}
        icon={<JiraLogo size={18} className="shrink-0" />}
      />
    )
  }
  if (unfurl && meta) return <LinkCard meta={meta} href={unfurl} authored={authoredLinkLabel(sole?.text, unfurl)} />
  // A paragraph holding a session reference draws a slot right after itself,
  // where that reference's closed-session notice renders (`ClosedSessionNotice`
  // portals into it). Below the paragraph, the notice leaves the sentence whole
  // whether the reference ends it or sits mid-sentence. Only such a paragraph
  // gets the slot, so every other paragraph keeps its exact DOM.
  if (holdsSessionRef(node)) return <ParagraphWithNoticeSlot node={node}>{children}</ParagraphWithNoticeSlot>
  return <p {...sp(node)} data-fills-bubble={unfurl && meta === undefined ? '' : undefined} className={MD_PARAGRAPH_CLS}>{children}</p>
}

function ParagraphWithNoticeSlot({ node, children }: { node?: HastElement; children?: React.ReactNode }) {
  // State, not a ref: the slot element must exist before a notice can portal
  // into it, and the provider's value has to change once it does.
  const [slot, setSlot] = useState<HTMLElement | null>(null)
  return (
    <ParagraphNoticeSlotCtx.Provider value={slot}>
      <p {...sp(node)} className={MD_PARAGRAPH_CLS}>{children}</p>
      {/* A `div` so the notices stack as blocks; empty, it takes no height. */}
      <div ref={setSlot} data-paragraph-notices="" className="mc-md-chrome" />
    </ParagraphNoticeSlotCtx.Provider>
  )
}

/**
 * Synthetic `LinkMeta` for the Jira card, from the parsed URL alone: the issue
 * key is the title and the instance host is the domain — the same information
 * the inline chip carries, in card layout. No description on purpose: main has
 * no Jira issue fetch, and inventing one here would put this card behind auth.
 */
function jiraCardMeta(link: PullRequestLink): LinkMeta {
  let domain = ''
  try { domain = new URL(link.url).host } catch { /* unreachable: link.url came out of the parser */ }
  return {
    url: link.url,
    title: `${link.repo}-${link.number}`,
    description: '',
    siteName: '',
    domain,
    icon: '',
    iconDark: '',
    fetchedAt: 0,
  }
}

const MD_COMPONENTS = {
  code({ className, children, ...props }) {
    // Only a <code> inside a <pre> may render a block-level component here
    // (CodeBlock / MermaidBlock / ExcalidrawBlock are each rooted in a <div>).
    // rehypeMarkFencedCode stamps those with `data-fenced`; a bare <code> in
    // prose stays inline whatever class it carries, because a <div> inside the
    // enclosing <p> crashes React's reconciler. That comment carries the full
    // reasoning. `data-fenced` is destructured out so it never reaches the DOM.
    const { 'data-fenced': fenced, 'data-cred-base': credBase, ...rest } = props as Record<string, unknown>
    if (fenced === undefined) return <InlineCode {...rest}>{children}</InlineCode>

    // remark-rehype stamps `language-<first word of the info string>`; keep the
    // whole tag (`error-report`, `c++`, `asp.net`), not just its leading `\w+`
    // run, so the header label and highlighter hint match what the author
    // wrote. A class token has no whitespace, so `\S+` is the whole tag. Same
    // rule as FENCE_OPEN (useBlockAssembler) / fixCodeFences.
    const match = /language-(\S+)/.exec(className || '')
    const lang = match?.[1]
    // An empty fence has no children; String(undefined) would show "undefined".
    const codeStr = String(children ?? '').replace(/\n$/, '')

    // `rehypeRedactionMarkers` stamps the ordinal of this block's first
    // credential tag when it holds any this reply has a record for. It is
    // checked before the diagram and special-fence renderers, which would
    // otherwise show the placeholder without its lock tag and card.
    if (typeof credBase === 'string') return <RedactedCodeBlock code={codeStr} lang={lang} base={Number(credBase)} />
    if (lang === 'mermaid') return <MermaidBlock code={codeStr} />
    if (lang === 'excalidraw') return <ExcalidrawBlock code={codeStr} />

    // No `sourceStartLine` here: a fence the block assembler extracts never
    // reaches react-markdown (see `renderBlock`'s 'code' case, which is the
    // commentable path). A fence that DOES land here is one it leaves in the
    // text (e.g. `~~~`, indented, or nested in a blockquote / list), where
    // block-relative sourcepos does not map to a document line without the
    // block-offset dance — so these stay non-commentable rather than growing a
    // gutter that can't anchor.
    const block = <CodeBlock code={codeStr} lang={lang} complete={true} data-sourcepos={sp(props.node)['data-sourcepos']} />
    return lang === 'plantuml' ? <PlantUmlBlock code={codeStr}>{block}</PlantUmlBlock> : block
  },
  pre({ children }) { return <>{children}</> },
  // The message bubble sets `overflow-wrap:anywhere; word-break:break-word`
  // (AssistantMessage.tsx / UserMessage.tsx) so an unbreakable token can never
  // widen a message past the viewport. Table cells must NOT inherit either one.
  // `anywhere` participates in MIN-CONTENT sizing, so every cell's min-content
  // collapsed to a single character — removing the one guarantee that keeps a
  // table readable (a table is never squeezed below min-content). On a phone a
  // wide table then compressed until each cell wrapped one CHARACTER per line,
  // vertically. Verified: resetting `overflow-wrap` alone is NOT enough, because
  // Chrome still shrinks columns on the inherited `word-break:break-word`, which
  // splits `$765.72` into `$76 / 5.72`. Both are reset here.
  //
  // With word-based column widths restored, `min-w-full` (NOT `w-full`) lets a
  // table wider than the viewport overflow to its real width and scroll inside
  // the wrapper, while a narrow table still fills the container. A genuinely
  // oversized token now widens its column instead of breaking, which the
  // horizontal scroll already handles. Those classes now live on
  // `MarkdownTable`, which also adds the copy row beneath the table.
  table({ node, children }) { return <MarkdownTable node={node}>{children}</MarkdownTable> },
  ...ELEMENT_OVERRIDES,
  a: MdAnchor,
  p: MdParagraph,
  img: ImgWithFallback,
  video({ node, children }) { return <DeferredMedia tag="video" node={node}>{children}</DeferredMedia> },
  audio({ node, children }) { return <DeferredMedia tag="audio" node={node}>{children}</DeferredMedia> },
  source: MdSourceEl,
  // Custom element names the `rehypeRedactionMarkers` pass injects after
  // sanitize. `Components` is keyed by the intrinsic HTML tags, so the custom
  // keys are added through the assertion below rather than inline — react-markdown
  // resolves the component by tag name at runtime regardless of the static type.
  'blocked-link'({ node }: { node?: HastElement }) {
    const p = node?.properties
    return <BlockedLinkChip domain={String(p?.domain ?? '')} block={String(p?.block ?? '')} />
  },
  'cred-tag'({ node }: { node?: HastElement }) {
    return <CredentialTag ordinal={Number(node?.properties?.ordinal)} placeholder={String(node?.properties?.placeholder ?? '')} />
  },
  'redaction-card-slot'({ node }: { node?: HastElement }) {
    return <RedactionCardSlot ids={String(node?.properties?.ids ?? '')} />
  },
  // A GFM alert's title row and glyph (`rehypeMarkdownHooks`).
  [CALLOUT_TITLE_TAG]: CalloutTitle,
  [CALLOUT_ICON_TAG]: CalloutIcon,
} as Components

// Disable single-$ inline math so currency strings like `$9.99` don't
// accidentally trigger KaTeX math parsing. With singleDollarTextMath=true (the
// default in remark-math v6), chat messages containing multiple dollar amounts
// get parsed as one giant math expression spanning the first $ to the last,
// which KaTeX then fails to render -- producing HTML that React cannot commit
// and crashing the whole dashboard with "DOMException: String contains an
// invalid character" during completeWork. Only $$...$$ display-math blocks
// are treated as math now; single $ is plain text.

// CommonMark has a known emphasis defect (commonmark/commonmark-spec#650): a
// closing `**` is only right-flanking when it is NOT preceded by punctuation, or
// IS followed by whitespace/punctuation. `**中文（带括号）。**这句` fails both —
// preceded by `。`, followed by the letter `这` — so it renders as literal
// asterisks. English prose sidesteps this by putting a space after the `**`; CJK
// cannot, because a space there is visibly wrong.
//
// `remark-cjk-friendly` implements the CJK-friendly flanking amendment. ORDER IS
// LOAD-BEARING: it must run BEFORE remark-gfm (it changes how emphasis
// delimiters are classified), and the strikethrough companion AFTER, because it
// extends gfm's own `~~` construct.
const REMARK_PLUGINS: PluggableList = [
  // FIRST: depth bound, CJK-friendly emphasis, gfm and its strikethrough
  // companion, in the order `remarkBase.ts` explains. Shared with the
  // rich-text copy so both parse a reply the same way.
  ...REMARK_BASE_PLUGINS,
  [remarkMath, { singleDollarTextMath: false }],
  // LaTeX-native `\( … \)` / `\[ … \]` → the same math nodes remark-math emits,
  // from ELIGIBLE TEXT NODES only (code, html, link destinations and reference
  // definitions are other node types and are never touched). After remark-math
  // so `$$` math is already tokenized; before the verbatim pass -- and told
  // which paired tags that pass will show as literal source, so text inside
  // them is never converted (a `<customBlock>` shown verbatim must not carry
  // a rendered KaTeX span in the middle of its source).
  [remarkLatexDelimiters, { verbatimTag: (tag: string) => VERBATIM_CONTENT_TAGS.has(tag) || !ALLOWED_TAGS.has(tag) }],
  // After gfm so an autolink literal is already a `link` node, but BEFORE the
  // verbatim pass, which retypes an unknown tag to text and hides it.
  remarkAutolinkRules,
  remarkVerbatimUnknownTags,
]

// `rehypeBoundRawDepth` sits ahead of `rehypeRaw`: raw HTML that would nest
// past the depth bound is downgraded to text before rehype-raw's recursive
// hast conversion can overflow on it.
// `rehypeSessionRefPunctuation` runs after the sanitizer so the marker it
// stamps is the only one a session reference can carry into `MdAnchor` / `InlineCode`,
// and `rehypeMarkdownHooks` for the same reason (the footnote and callout hooks).
const REHYPE_PLUGINS: PluggableList = [rehypeBoundRawDepth, [rehypeRaw, { passThrough: ['math', 'inlineMath'] }], rehypeMarkFencedCode, rehypeUnwrapBlocks, rehypeSanitize, rehypeMarkdownHooks, rehypeMarkSvgWithoutWidth, rehypeSessionRefPunctuation, rehypeKatexLazy]

// User-message variant: base remark chain plus soft-break → hard-break.
const REMARK_PLUGINS_WITH_BREAKS: PluggableList = [...REMARK_PLUGINS, remarkSoftBreaks]

// Chat-message variants: app `textPatterns` spans, right after the autolink pass
// (so an autolinked token stays a link) and before the verbatim pass (which
// hides text shown as literal tag source). See linkPreview/textPatterns.ts.
function withTextPreviews(list: PluggableList): PluggableList {
  const at = list.indexOf(remarkAutolinkRules)
  return [...list.slice(0, at + 1), remarkLinkPreviewText, ...list.slice(at + 1)]
}
/** A person's own message (`LiteralHtmlCtx`): raw HTML shows as typed. */
function withLiteralHtml(list: PluggableList): PluggableList {
  return list.map(plugin => plugin === remarkVerbatimUnknownTags ? remarkLiteralHtml : plugin)
}
const REMARK_PLUGINS_TEXT_PREVIEWS = withTextPreviews(REMARK_PLUGINS)
const REMARK_PLUGINS_WITH_BREAKS_TEXT_PREVIEWS = withTextPreviews(REMARK_PLUGINS_WITH_BREAKS)
const REMARK_PLUGINS_LITERAL_HTML = withLiteralHtml(REMARK_PLUGINS_WITH_BREAKS)
const REMARK_PLUGINS_LITERAL_HTML_TEXT_PREVIEWS = withLiteralHtml(REMARK_PLUGINS_WITH_BREAKS_TEXT_PREVIEWS)
/** Set by `MarkdownRenderer`'s `textPreviews` prop (chat messages only): 0 when off,
 *  otherwise the text-pattern generation + 1, so a pattern change re-renders every
 *  block of the message after the message itself has re-armed its scan budget. */
const TextPreviewsCtx = createContext(0)

const REHYPE_PLUGINS_WITH_SOURCEPOS: PluggableList = [rehypeBoundRawDepth, [rehypeRaw, { passThrough: ['math', 'inlineMath'] }], rehypeMarkFencedCode, rehypeUnwrapBlocks, rehypeSanitize, rehypeMarkdownHooks, rehypeMarkSvgWithoutWidth, rehypeSessionRefPunctuation, rehypeKatexLazy, rehypeSourcepos]
// NOTE: remark plugin config is shared via REMARK_PLUGINS above (singleDollarTextMath:
// false). The sourcepos variant only differs in the rehype chain.

// Which regions are off-limits (code, existing links, raw HTML, math) is NOT
// decided by hand-rolled scanning — it is read off remark's own parse of the
// source. Anything inside a fence, an indented block, an inline-code span
// (including a multi-line one), an existing link/image, an angle autolink, a raw
// HTML tag, or a math span simply never becomes an autolink-literal node, so it
// is unreachable here by construction. Built from the SAME `REMARK_PLUGINS` the
// render pipeline uses, so a future plugin addition cannot make the span-finder
// and the renderer disagree about what a link is.
const AUTOLINK_PARSER = unified().use(remarkParse).use(REMARK_PLUGINS).freeze()

/** `closeCjkAutolinkBoundaries` over the renderer's own grammar. NOT safe while
 *  `data-sourcepos` is in play: it shifts later columns (see MarkdownBlock). */
export function fixCjkAutolinkBoundaries(content: string): string {
  return closeCjkAutolinkBoundaries(content, AUTOLINK_PARSER)
}

/** `encodeRefusedLinkDestinations` over the renderer's own grammar. NOT safe
 *  while `data-sourcepos` is in play, for the same reason. */
export function fixUnencodedLinkDestinations(content: string): string {
  return encodeRefusedLinkDestinations(content, AUTOLINK_PARSER)
}

export function fixCodeFences(s: string): string {
  // Escape bare "N." lines so markdown doesn't render them as ordered lists.
  // CommonMark: 0-3 leading spaces = list item, 4+ = indented code block.
  // Tracks backtick and tilde fences with length matching per CommonMark spec.
  let inFence = false
  let fenceMarker = ''
  s = s.replace(/^( {0,3}(```+|~~~+)[\w+#-]*.*|( {0,3}\d+)\.([ \t\r]*))$/gm, (match, _, fence, num, trail) => {
    if (fence) {
      if (!inFence) { inFence = true; fenceMarker = fence }
      else if (
        fence[0] === fenceMarker[0] &&
        fence.length >= fenceMarker.length &&
        /^[ \t\r]*$/.test(match.slice(match.indexOf(fence) + fence.length))
      ) { inFence = false }
      return match
    }
    if (inFence || num === undefined) return match
    return num + '\\.' + trail
  })
  // Ensure blank line before opening fences that are glued to preceding text.
  // The info string may be a tag (FENCE_OPEN's tag rule in useBlockAssembler,
  // after optional whitespace) plus an optional `{...}` attribute block, and
  // nothing more: a ``` run followed by more words is a mid-sentence mention,
  // and moving it onto its own line would open a fence over the prose after it.
  // Indentation alone is not glued text: it is how a list item holds its fence,
  // and moving that fence to column 0 would take it out of the item.
  s = s.replace(/([^\n])(\n?)(```(?:[ \t]*[^`\s]+)?(?:[ \t]+\{[^`\n]*\})?[ \t\r]*\n)/g, (match, pre, nl, fence, at: number, src: string) =>
    nl || /^[ \t]*$/.test(src.slice(src.lastIndexOf('\n', at) + 1, at + 1)) ? match : pre + '\n\n' + fence
  )
  // Split closing fences glued to trailing text: ```358KB → ```\n358KB
  // Preserves valid opening fences (```diff, ``` python, ```c++, ```asp.net)
  // via negative lookahead: optional info-string whitespace may precede a tag
  // that starts with a letter and continues as a backtick-free info string,
  // while a size like ```358KB still splits.
  // An indented fence (inside a list item) splits too, with the split line at
  // the fence's indentation so both stay in the item. An indented line whose
  // rest holds another ``` run is inline code (```npm i``` then ...), left alone.
  s = s.replace(/^([ \t]*)(```)(?!\s*[a-zA-Z][^`]*$)(.+)$/gm, (line, indent: string, fence: string, rest: string) =>
    indent && rest.includes('```') ? line : indent + fence + '\n' + indent + rest
  )
  // Split opening fences glued to uppercase text. The split line keeps the
  // fence's indentation, so a fence inside a list item stays in that item.
  s = s.replace(/(^[ \t]*)?```([A-Z])/gm, (_, indent: string | undefined, c: string) =>
    indent === undefined ? '```\n' + c : indent + '```\n' + indent + c
  )
  return s
}

/** An HTML element tag: `<div`, `<svg`, `</p>`, `<br/>`. Comments and `<` in text do not match. */
const HTML_ELEMENT_RE = /<\/?[a-zA-Z][\w-]*(?:\s[^<>]*)?\/?>/

/** Whether a widget body is markdown rather than HTML: it has text and no element tag. */
function isMarkdownWidgetBody(body: string): boolean {
  return body.trim().length > 0 && !HTML_ELEMENT_RE.test(body)
}

const MCWIDGET_STRIP_RE = /<mcwidget[\s\S]*?<\/mcwidget>|<mcwidget[\s\S]*$/g

// Anthropic tool-use protocol markup occasionally leaks into the visible
// text stream (model emits a literal `<tool_use>...</tool_use>` block alongside
// the real ACP tool call). The wrapper element is unknown to the markdown
// renderer, so the JSON body — including its escaped `\n` literals — collapses
// into a single unbroken paragraph, fragmenting the surrounding markdown.
// Mirror MCWIDGET_STRIP_RE: catch complete tag pairs and unclosed openers
// (mid-stream).
const TOOL_USE_STRIP_RE = /<tool_use[\s\S]*?<\/tool_use>|<tool_use[\s\S]*$/g

/**
 * Strip stray protocol tags (`<mcwidget>`, `<tool_use>`) that leak through to
 * a markdown block during streaming transitions, while preserving any tag
 * mentions that appear inside inline-code spans (e.g. when the agent is
 * documenting the syntax).
 *
 * Builds a per-line inline-code mask, runs the strip regex against the masked
 * text to find ranges, then splices those ranges out of the original content.
 * Mask preserves offsets so match indices are valid against the original.
 *
 * `openMarker` is a fast-path substring check to skip work when the tag is
 * not present at all. `stripRe` is the actual matcher; it must be a global
 * regex with sticky-safe semantics (advance lastIndex on zero-length match).
 */
function stripStrayTags(content: string, openMarker: string, stripRe: RegExp): string {
  if (!content.includes(openMarker)) return content
  const masked = content.split('\n').map(l => maskInlineCode(l)).join('\n')
  if (!masked.includes(openMarker)) return content
  const ranges: Array<[number, number]> = []
  stripRe.lastIndex = 0
  let m: RegExpExecArray | null
  while ((m = stripRe.exec(masked)) !== null) {
    ranges.push([m.index, m.index + m[0].length])
    if (m[0].length === 0) stripRe.lastIndex++
  }
  if (ranges.length === 0) return content
  let out = ''
  let pos = 0
  for (const [start, end] of ranges) {
    out += content.slice(pos, start)
    pos = end
  }
  out += content.slice(pos)
  return out
}

const stripStrayWidgetTags = (content: string) => stripStrayTags(content, '<mcwidget', MCWIDGET_STRIP_RE)
const stripStrayToolUseTags = (content: string) => stripStrayTags(content, '<tool_use', TOOL_USE_STRIP_RE)

const noSubscribe = () => () => {}

/** The markers of a streaming reply with no records yet: its web links are drawn as
 *  text until the reply lands with its blocked-link records. */
const STREAMING_LINK_HOLD: RedactionMarkers = Object.freeze({
  ordinals: new Set<number>(),
  links: [],
  held: new Set<string>(),
  credentials: new Map(),
  base: 0,
  block: 0,
  pending: true,
})

/**
 * One parse of a block's prepared text. react-markdown parses again on every
 * render, and the streaming tail block renders on every animation frame, so
 * this is memoized on what the parse reads: the text, the plugin switches and
 * the redaction records. A frame that leaves all of them alone skips the parse,
 * and a block that mounts again reuses it through `parseMarkdown` (./markdown/parseCache).
 * The gates that change without the text (`live`, `typing`, link unfurl) reach
 * the rendered elements through the contexts MarkdownBlock provides.
 */
const ParsedMarkdown = memo(function ParsedMarkdown({ text, sourcePos, glow, smooth, softBreaks, markers }: { text: string; sourcePos?: boolean; glow?: boolean; smooth?: boolean; softBreaks?: boolean; markers?: RedactionMarkers }) {
  const languageGen = useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  // Parse again once KaTeX lands, only where the text may hold math.
  const math = mayHoldMath(text)
  const katexGen = useSyncExternalStore(math ? subscribeKatex : noSubscribe, katexGeneration, katexGeneration)
  // A change to an app's text patterns moves this context, which re-parses.
  const previewsGen = useContext(TextPreviewsCtx)
  const textPreviews = previewsGen > 0 && !sourcePos
  const literalHtml = useContext(LiteralHtmlCtx) && !!softBreaks
  const baseRehype = sourcePos ? REHYPE_PLUGINS_WITH_SOURCEPOS : REHYPE_PLUGINS
  // Streaming tail block only (see MarkdownRenderer's `glow` prop):
  //   - in immediate mode: append the glow plugin for trailing-word shimmer;
  //   - in smooth mode: append the reveal plugin for per-char fade entrance.
  let rehypePlugins: PluggableList = baseRehype
  if (glow) {
    const tail: PluggableList = []
    // Inline caret first, so the glow/reveal plugins still see (and animate)
    // the trailing text node that the caret is inserted after.
    tail.push(rehypeStreamingCaret)
    if (!smooth) tail.push([rehypeStreamingGlow, { tailChars: GLOW_TAIL_CHARS }])
    if (smooth) tail.push(rehypeStreamingReveal)
    rehypePlugins = [...baseRehype, ...tail]
  }
  // After sanitize (baseRehype ends with it) and after the streaming tail, so
  // the injected marker elements are not stripped and the glow/reveal passes
  // have already claimed the trailing text. Only added when the message
  // carries records, so every other surface is untouched.
  if (markers && (markers.pending || markers.ordinals.size > 0 || markers.links.length > 0 || (markers.held?.size ?? 0) > 0)) {
    rehypePlugins = [...rehypePlugins, [rehypeRedactionMarkers, markers]]
  }
  // Last, so it wraps the root shape every other plugin has finished producing:
  // an earlier position would let a later plugin read `div` where it expects the
  // block itself.
  rehypePlugins = [...rehypePlugins, rehypeContentDirection, rehypeStableRootKeys]
  // Only blocks that can mount again with the same text are shared. Not the
  // streaming tail (new text every frame), not a block with redaction records
  // (per-message records), and not a source-position document (the file panel,
  // where every keystroke of an edit is a new text and nothing remounts).
  const cacheKey = glow || markers || sourcePos
    ? null
    : `${languageGen}:${math ? katexGen : 0}:${textPreviews ? previewsGen : 0}:${autolinkRulesGeneration()}:${softBreaks ? 1 : 0}${literalHtml ? 'h' : ''}:${text}`
  // Not kept: a parse that ran out of the operator link rules' scan budget
  // (some text left unlinked), and math parsed before KaTeX loaded (that parse
  // is what starts a KaTeX retry, so the next mount must run it again).
  return parseMarkdown(cacheKey, () => !configScanBudgetExhausted() && !(math && katexGen === 0), {
    remarkPlugins: literalHtml ? (textPreviews ? REMARK_PLUGINS_LITERAL_HTML_TEXT_PREVIEWS : REMARK_PLUGINS_LITERAL_HTML) : textPreviews ? (softBreaks ? REMARK_PLUGINS_WITH_BREAKS_TEXT_PREVIEWS : REMARK_PLUGINS_TEXT_PREVIEWS) : (softBreaks ? REMARK_PLUGINS_WITH_BREAKS : REMARK_PLUGINS),
    rehypePlugins,
    urlTransform,
    components: MD_COMPONENTS,
    children: text,
  })
})

const MarkdownBlock = memo(function MarkdownBlock({ content, sourcePos, startLine, glow, smooth, softBreaks, live, typing, unfurl, markers }: { content: string; sourcePos?: boolean; startLine?: number; glow?: boolean; smooth?: boolean; softBreaks?: boolean; live?: boolean; typing?: boolean; unfurl?: boolean; markers?: RedactionMarkers }) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  // Declared before the early return below — Rules of Hooks.
  //
  // `sourcePos` force-disables unfurl: the inline-commenting flow maps a DOM
  // selection back to source coordinates through `data-sourcepos`, and a card
  // REPLACES the `<p>` that carries it, so a standalone link would become an
  // uncommentable hole. The two are mutually exclusive in practice today (only
  // the chat transcript enables previews, and it renders without sourcepos) —
  // this makes that a guarantee instead of a coincidence.
  const unfurlCtx = useMemo<LinkUnfurl>(
    () => ({ enabled: !!unfurl && !sourcePos, live: !!live }),
    [unfurl, sourcePos, live],
  )
  // One platform read per block, handed to its code spans (`GatewayPlatformCtx`).
  const gatewayPlatform = useGatewayPlatform()
  // Strip any <mcwidget> or <tool_use> tags that leak through during
  // streaming transitions or when the agent emits protocol markup as text.
  // Both passes preserve mentions inside inline-code spans. In a person's own
  // message they are text the person typed, and stay.
  const typed = useContext(LiteralHtmlCtx)
  let clean = typed ? content : stripStrayToolUseTags(stripStrayWidgetTags(content))
  // Cap whitespace runs before parsing. Tree depth is bounded on the parsed
  // tree (see markdownDepthBound), but the parser's own per-line container
  // scan is O(depth), so a list indented to hundreds of levels costs seconds
  // before any tree exists. Lexical, construct-agnostic, and an identity on
  // any message without a whitespace run wider than 256 columns.
  //
  // Gated off in sourcePos mode, like every other column-shifting pass in
  // this function: `data-sourcepos` maps a DOM selection back to source
  // coordinates, and a shortened run would shift every later column on that
  // line and anchor a comment to the wrong occurrence. The crash bound does
  // not depend on the cap (the tree bounds hold either way); only the
  // parser-time bound is given up on that surface.
  if (!sourcePos) clean = capWhitespaceRuns(clean)
  // `glow` marks the live streaming tail block: while streaming, hold back an
  // incomplete trailing table so it doesn't paint as pipe text then snap into a
  // <table> when the delimiter row arrives, and hold back the row still being
  // typed so the table is parsed once per row, not once per frame. Both wait
  // for text that is still to come, so they apply only while this block's own
  // text is arriving (`typing`). A block the assembler closed because a fence
  // or widget opened after it is still the last markdown block, but its text
  // is final: the line break or delimiter row a hold waits for never comes.
  if (glow && typing) clean = holdPartialTableRow(deferIncompleteStreamingTable(clean))
  if (!clean.trim()) return null
  // `fixCodeFences` runs FIRST: its later passes CREATE code blocks the raw
  // source did not have (blank line before a fence glued to preceding text,
  // splitting a closing fence glued to trailing text). Rewriting boundaries
  // before that would judge such a region as prose and leave a literal `<…>`
  // inside what ends up displayed as code.
  //
  // `sourcePos` mode maps a DOM selection back to source coordinates through
  // `data-sourcepos` for inline commenting. fixCjkAutolinkBoundaries inserts two
  // characters per fixed URL, which shifts every later column on that line and
  // would anchor a comment to the wrong occurrence — so that surface keeps the
  // unfixed (but coordinate-accurate) render.
  const fenced = fixCodeFences(clean)
  // `fixUnencodedLinkDestinations` runs BEFORE the CJK pass: repairing a
  // refused `[text](url)` turns the URL's autolinked head back into a real
  // link node, so the CJK boundary pass must judge the repaired shape, not
  // the broken one. Both passes shift columns, so both are gated off in
  // sourcePos mode together.
  const prepared = sourcePos ? fenced : fixCjkAutolinkBoundaries(fixUnencodedLinkDestinations(fenced))
  const md = (
    <MdSourceCtx.Provider value={prepared}>
      <ParsedMarkdown text={prepared} sourcePos={sourcePos} glow={glow} smooth={smooth} softBreaks={softBreaks} markers={markers} />
    </MdSourceCtx.Provider>
  )
  const body = sourcePos
    ? <div data-block-start={startLine ?? 1}><MdBlockStartCtx.Provider value={startLine ?? 1}>{md}</MdBlockStartCtx.Provider></div>
    : md
  // The providers carry no DOM node, so sourcepos / lightbox scoping upstream
  // is unaffected. They are the only way MdAnchor / MdParagraph / InlineCode,
  // which react-markdown instantiates deep inside its own tree, can see the
  // gates. PathProbeCtx follows `typing` per block, not the whole message: the
  // text still being typed may hold a partial path ('/Users' en route to
  // '/Users/me/x.ts') that must neither burn requests nor flash the wrong
  // affordance, while a block the assembler has closed is final, so its chips
  // open while the turn runs. Not `live`: that also covers the last markdown
  // block when a fence or widget after it is the stream's tail.
  return (
    <PathProbeCtx.Provider value={!typing}>
      <GatewayPlatformCtx.Provider value={gatewayPlatform}>
        <LinkUnfurlCtx.Provider value={unfurlCtx}>{body}</LinkUnfurlCtx.Provider>
      </GatewayPlatformCtx.Provider>
    </PathProbeCtx.Provider>
  )
})

/** Languages whose fenced content IS markdown, so a rendered view is
 *  meaningful. Kept in sync with `NESTABLE_LANGS` in useBlockAssembler for the
 *  markup/doc subset a reader would want rendered — mdx is included because its
 *  markdown structure still renders, its JSX just passes through as text. */
const MARKDOWN_LANGS = new Set(['markdown', 'md', 'mdx'])
function isMarkdownLang(lang?: string): boolean {
  return lang != null && MARKDOWN_LANGS.has(lang.toLowerCase())
}

/** A ```markdown fence, or an untagged / generic one whose content is clearly
 *  markdown. Any real language (```python, ```bash) is never sniffed. */
function isMarkdownBlock(lang: string | undefined, content: string): boolean {
  if (isMarkdownLang(lang)) return true
  return isGenericLang(lang) && looksLikeMarkdown(content)
}

/** A markdown content card in the chat transcript: a ```markdown fence with a
 *  Formatted | Raw view toggle in the upper right, matching the segmented
 *  control tool detail cards carry (see pages/chat/ToolDetails.tsx). Formatted
 *  renders through the same pipeline as agent prose; Raw is the verbatim source
 *  with the edit affordance, which keeps editing Raw-only. Opens Formatted; the
 *  control overrides per card. Only mounted for a COMPLETE fence — see the
 *  caller in BlockRenderer. */
const MarkdownContentCard = memo(function MarkdownContentCard(
  { content, lang, markers }: { content: string; lang?: string; markers?: RedactionMarkers },
) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const [view, setView] = useState<'formatted' | 'raw'>('formatted')

  return (
    <div className="my-2">
      <div className="mc-md-chrome flex items-center justify-end mb-1">
        <SegmentedControl<'formatted' | 'raw'>
          segments={[
            {
              key: 'formatted',
              label: i18nT('components.markdownCard.formatted'),
              tooltip: i18nT('components.markdownCard.render_the_markdown_headings_lists_tables_links'),
            },
            {
              key: 'raw',
              label: i18nT('components.markdownCard.raw'),
              tooltip: i18nT('components.markdownCard.show_the_exact_markdown_source'),
            },
          ]}
          value={view}
          onChange={setView}
          layoutId="md-card-view"
          collapse={false}
        />
      </div>
      {/* Both views stay MOUNTED; the inactive one is hidden with `hidden`
          rather than unmounted, so switching back shows the view as it was
          left instead of rendering and highlighting it again. */}
      <div className={view === 'formatted' ? undefined : 'hidden'}>
        {/* The reply's link decisions reach the formatted card too: a blocked link
            is its chip here, never a live anchor. */}
        <MarkdownBlock content={content} markers={markers} />
      </div>
      <div className={view === 'raw' ? undefined : 'hidden'}>
        <CodeBlock code={content} lang={lang} complete={true} />
      </div>
    </div>
  )
})

/** Try to extract a file path from chat text immediately preceding a diff
 * block. Tools sometimes emit "Created /path/to/file:" or "Modified ..."
 * before a bare diff with no +++/--- headers; this hint lets DiffBlock's
 * Open file button work in those cases.
 */
function extractPathHintFromText(text: string | undefined): string | undefined {
  if (!text) return undefined
  // Last non-empty line before the diff is the most likely carrier of
  // "Created /path:" or "Edited /path:" — scan a few lines back rather
  // than the whole block, to keep this cheap and avoid false positives.
  const lines = text.trimEnd().split('\n').slice(-5)
  for (let i = lines.length - 1; i >= 0; i--) {
    const line = lines[i].trim().replace(/[:.,]+$/, '')
    if (!line) continue
    // Patterns we accept:
    //   Created /abs/path
    //   Modified /abs/path
    //   Wrote /abs/path
    //   Updated /abs/path
    //   /abs/path        (bare absolute path)
    //   ~/relative/path  (home-relative)
    //   `/abs/path`      (backtick-wrapped)
    const stripped = line.replace(/^`|`$/g, '')
    const m = /(?:Created|Modified|Wrote|Updated|Edited|Saved|File|Path)?\s*[:\s]?\s*`?(\/[^\s`]+|~\/[^\s`]+)`?/i.exec(stripped)
    if (m && m[1]) return m[1]
  }
  return undefined
}

function BlockRenderer({ block, prevBlock, onFileOpen, sourcePos, messageTs, slotKey, glow, smooth, softBreaks, live, typing, unfurl, collapseDiffs, mdCardToggle, runYourselfCards, readOnlyCode, markers }: { block: ContentBlock; prevBlock?: ContentBlock; onFileOpen?: (path: string) => void; sourcePos?: boolean; messageTs?: string; slotKey?: string; glow?: boolean; smooth?: boolean; softBreaks?: boolean; live?: boolean; typing?: boolean; unfurl?: boolean; collapseDiffs?: boolean; mdCardToggle?: boolean; runYourselfCards?: boolean; readOnlyCode?: boolean; markers?: RedactionMarkers }) {
  const readOnlyCodeCtx = useContext(ReadOnlyCodeCtx)
  const quoted = useContext(QuotedContentCtx)
  // A fence holding lock tags renders them in place whatever its language:
  // the diagram, diff and formatted-markdown renderers would show the
  // placeholder without its tag and card (see RedactedCodeBlock).
  if (
    (block.type === 'code' || block.type === 'diff' || block.type === 'mermaid' || block.type === 'excalidraw')
    && block.complete && markers && markers.ordinals.size > 0
    && codeHasRedactionMarkers(block.content, markers.base, markers.credentials)
  ) {
    const lang = block.type === 'code' ? block.language : block.type
    return <RedactedCodeBlock code={block.content} lang={lang} base={markers.base} />
  }
  switch (block.type) {
    case 'diff': {
      const pathHint = prevBlock?.type === 'markdown'
        ? extractPathHintFromText(prevBlock.content)
        : undefined
      // `collapseDiffs` is the CHAT TRANSCRIPT's opt-in, and only its opt-in.
      // A fence in an assistant message is the model's own retelling of a
      // change, and several of them bury the prose. Everywhere else this
      // renderer is used — artifacts, specs, knowledge documents, the
      // changelog, review reports — the patch IS the content, and collapsing
      // it would take the text out of the DOM for find-in-page, whole-surface
      // selection and printing.
      //
      // `foldKey` is slot + message + the fence's line, which is the identity
      // the block list already keys on: stable across streaming, so an opened
      // patch survives a re-mount. All THREE parts are required. Keyed on the
      // line alone, two messages whose fences start on the same line would
      // share one entry and open together; without the slot, a fork — which
      // preserves the parent's message timestamps — would collide with the
      // session it was forked from. Without a key the state is local, which
      // only costs the re-mount memory.
      const foldKey = slotKey != null && messageTs != null && block.startLine != null
        ? `${slotKey}:${messageTs}:${block.startLine}`
        : undefined
      // A finalized fence that never closed may have swallowed the rest of the
      // reply, so the chat must not leave it folded: the same chip stays
      // mounted, opens itself and says why it looks wrong.
      const node = !collapseDiffs
        ? <DiffBlock code={block.content} complete={block.complete} onFileOpen={onFileOpen} pathHint={pathHint} />
        : <FoldableDiffBlock code={block.content} complete={block.complete} onFileOpen={onFileOpen} pathHint={pathHint} foldKey={foldKey}
            warning={block.unclosed ? i18nT('components.markdownRenderer.unclosed_diff_warning') : undefined} />
      // Smooth mode: wrap so the block height eases as lines arrive. The wrapper
      // is mounted for the whole message lifecycle (smooth is constant) so the
      // child never remounts when streaming flips to complete.
      return smooth ? <SmoothResize enabled={!block.complete}>{node}</SmoothResize> : node
    }
    case 'mermaid':
      return block.complete ? <MermaidBlock code={block.content} /> : (
        <div data-fills-bubble="" className="mc-md-chrome my-2 p-3 bg-bg-elevated border border-border rounded-md text-muted text-[12px] italic animate-pulse">{i18nT('components.markdownRenderer.generating_diagram')}</div>
      )
    case 'excalidraw':
      // Held back until the fence closes: a half-streamed scene is invalid JSON,
      // so attempting to draw it would only flash the raw-source fallback.
      return block.complete ? <ExcalidrawBlock code={block.content} /> : (
        <div data-fills-bubble="" className="mc-md-chrome my-2 p-3 bg-bg-elevated border border-border rounded-md text-muted text-[12px] italic animate-pulse">{i18nT('components.markdownRenderer.generating_diagram')}</div>
      )
    case 'code': {
      // A ```markdown / ```md / ```mdx fence (or an untagged one that is
      // clearly markdown, see isMarkdownBlock) is the "markdown content card":
      // elsewhere it renders as verbatim source. In the chat transcript
      // (`mdCardToggle`) give it a Formatted | Raw segmented control like tool
      // detail cards carry, so long docs can be read rendered. Raw is that same
      // verbatim code block.
      // Only fenced content whose CLOSE has arrived is offered a rendered view:
      // a half-streamed markdown source would flip structure as delimiters land.
      if (mdCardToggle && block.complete && isMarkdownBlock(block.language, block.content)) {
        const mdNode = <MarkdownContentCard content={block.content} lang={block.language} markers={markers} />
        return smooth ? <SmoothResize enabled={!block.complete}>{mdNode}</SmoothResize> : mdNode
      }
      // `readOnlyCode` / `ReadOnlyCodeCtx`: the content is a record the reader
      // must not act on from here -- an approval's command awaiting
      // authorization, or a message the user already sent. A Run in terminal
      // on a shell fence there would act on the record outside its own
      // controls (Approve, Edit & resend). Plain CodeBlock keeps copy only.
      // `sourceStartLine` (the block's first content line in the raw source)
      // is the handle line-anchored code commenting keys on — see
      // codeComments.ts. Only meaningful where source positions are on
      // (artifact pages); chat renders without them and stays inert.
      const node = readOnlyCode || readOnlyCodeCtx
        ? <CodeBlock code={block.content} lang={block.language} complete={block.complete} />
        : <RunnableCodeBlock code={block.content} lang={block.language} complete={block.complete} sourceStartLine={sourcePos ? block.startLine : undefined} sourceEndLine={sourcePos ? block.endLine : undefined} runYourselfCard={runYourselfCards} info={block.info} unclosed={block.unclosed} />
      // A closed ```plantuml fence becomes the host's PlantUML picture when it
      // can be drawn, and stays this code block when it cannot. A closed
      // approval command opens on the chat approval card's Formatted view when
      // it is JSON, with this code block as its Raw view.
      const shown = !block.complete ? node
        : block.language === 'plantuml' ? <PlantUmlBlock code={block.content}>{node}</PlantUmlBlock>
        : block.language === APPROVAL_COMMAND_TAG ? <FormattedPayloadCard text={block.content}>{node}</FormattedPayloadCard>
        : node
      // Height-grow only — streaming code renders as one plain <pre> text node
      // so per-line content animation isn't applied here.
      return smooth ? <SmoothResize enabled={!block.complete}>{shown}</SmoothResize> : shown
    }
    case 'widget':
      if (quoted) return null
      if (!block.complete) return <WidgetPlaceholder title={block.language} />
      // A widget whose body holds no HTML element is markdown an agent wrapped in
      // the widget tag (a "Task board" table, say). Drawn in the frame it reads as
      // raw `**` and `|` text, so it is rendered as the markdown it is, under its title.
      // The title row keeps the widget's artifact link and star (`MarkdownWidget`).
      if (isMarkdownWidgetBody(block.content)) {
        return <MarkdownWidget body={block.content} title={block.language} slug={block.slug} messageTs={messageTs} slotKey={slotKey}>
          <MarkdownBlock content={block.content.trim()} sourcePos={false} startLine={block.startLine} glow={false} smooth={false} softBreaks={softBreaks} live={false} unfurl={unfurl} markers={markers} />
        </MarkdownWidget>
      }
      return <WidgetFrame html={block.content} title={block.language} slug={block.slug} messageTs={messageTs} slotKey={slotKey}
        blockedLinks={markers?.links} linksPending={markers?.pending} />
    case 'markdown':
      // `live` = this block is the streaming tail (see MarkdownRenderer), and
      // `typing` = its text is still arriving. Both are ORed with the block's
      // own `complete` flag so a provisional block is treated as live and
      // typing too, whatever produced it.
      return <MarkdownBlock content={block.content} sourcePos={sourcePos} startLine={block.startLine} glow={glow} smooth={smooth} softBreaks={softBreaks} live={!block.complete || !!live} typing={!block.complete || !!typing} unfurl={unfurl} markers={markers} />
  }
}

export default withPeerMarkdown(memo(function MarkdownRenderer({ content, streaming = false, onFileOpen, onFolderOpen, onArtifactOpen, onSessionOpen, sessions, activeSession, rawMode = false, sourcePos = false, messageTs, slotKey, glow = false, smooth, softBreaks = false, compactImages = false, linkPreviews = false, textPreviews = false, textPreviewsPaused = false, collapseDiffs = false, mdCardToggle = false, runYourselfCards, readOnlyCode = false, blockedLinks, redactions, redactionCoach = false, redactionSlot, claimChatLinks = false, peekSlot, themeScope = false }: { content: string; streaming?: boolean; onFileOpen?: (path: string, opts?: { line?: number; endLine?: number }) => void; onFolderOpen?: (path: string) => void; onArtifactOpen?: (slug: string) => void; onSessionOpen?: (key: string) => void; sessions?: ReadonlyMap<string, string>; activeSession?: string; rawMode?: boolean; sourcePos?: boolean; messageTs?: string; slotKey?: string; glow?: boolean; smooth?: boolean; softBreaks?: boolean; compactImages?: boolean; linkPreviews?: boolean; /** Chat transcript only: wrap text an enabled app's `contributes.linkPreviews[].textPatterns` match in a hoverable span. */ textPreviews?: boolean; /** With `textPreviews`: keep the chat scope but scan nothing yet. A streaming reply passes it so each frame's growing tail is not queued as new text (the scan cache is bounded); the final text is scanned once. */ textPreviewsPaused?: boolean; /** Chat transcript only: render a ```diff fence collapsed to a chip. Off everywhere else, where the patch IS the content rather than a retelling of it. */ collapseDiffs?: boolean; /** Chat transcript only: give a ```markdown content card a Formatted | Raw view toggle. Off everywhere else, where the fence IS the source being shown. */ mdCardToggle?: boolean; /** Assistant chat turns only: draw a closed ```run-yourself fence as the run-it-yourself card (RunYourselfCard). Off everywhere else, so text from outside the agent (an issue, a PR, a skill description) cannot pass as the agent's own hand-over; there the fence is a plain code block. */ runYourselfCards?: boolean; /** Render fenced code with the plain CodeBlock (copy only) instead of RunnableCodeBlock. For content the reader must not act on in place -- an approval's command beside its Approve control. */ readOnlyCode?: boolean; /** Raw `meta.link_blocks` off the assistant message: the links the server decided are not rendered live (`security/blocked_links.py`). Validated here; a link whose address matches one is drawn as a Blocked link chip, and the text keeps the address as written. */ blockedLinks?: unknown; /** Raw `meta.redactions` off the assistant message: one record per credential placeholder, validated here. */ redactions?: unknown; /** This reply is the session's first with removed values: show the one-time coach after its first such block. */ redactionCoach?: boolean; /** The LOCAL slot the reply's removed credentials were kept for, so the lock-tag card can offer the owner's reveal; falls back to `slotKey`. A host drawing another gateway's rows (the crew window) passes neither. */ redactionSlot?: string; /** Chat message text only: offer a plain click on a chat link to a routed app page's `useClaimChatLinks` claim before the in-app navigator. Off everywhere else, so a link in a notification body or other overlay still navigates and closes that overlay. */ claimChatLinks?: boolean; /** The LOCAL chat a file link's hover peek reads on behalf of, and nothing else: a host passes it when it cannot pass that chat as `slotKey` or `redactionSlot`, which also key folds, widgets and the Blocked link card's Allow (the completion cards). Absent, the peek reads for `slotKey`, then `redactionSlot`. */ peekSlot?: string; /** The Markdown file preview only: mark the root `mc-markdown` inside the product-owned `mc-md-frame` (website/docs/theming-contract.md, *Markdown hooks*). */ themeScope?: boolean }) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  // One message = one config-rule scan pool. The blocks below each mount their
  // OWN remark tree, so the rearm cannot live at the plugin's tree entry — a
  // fence-heavy message would restore the pool once per block and multiply the
  // 50ms ceiling by the block count. Render-phase on purpose (same discipline
  // as ChatPage's registry write): the pool must be full before the first
  // block's synchronous remark pass, and parent-then-children render order
  // guarantees exactly that. Double-invoke under StrictMode is harmless — the
  // pool is refilled before any drain either way.
  rearmConfigScanBudget()
  // Re-parse when an app's text patterns arrive or change (the app list loads after
  // the first messages paint). Subscribed HERE, not per block: this render re-arms
  // the scan budget above before any block re-parses, so a pattern change never
  // re-scans against a pool an earlier render already spent.
  const scanText = textPreviews && !textPreviewsPaused
  const textPatternGen = useSyncExternalStore(scanText ? subscribeTextPatterns : noSubscribe, textPatternGeneration, textPatternGeneration)

  /** Chip activation lives on the chip itself (see InlineCode); this handler is
   *  only link delegation: `#heading` jumps, `/artifacts/<slug>` links,
   *  staged-dashboard links and in-app dashboard links. */
  const handleClick = useCallback((e: React.MouseEvent<HTMLDivElement>) => {
    const el = e.target as HTMLElement
    // `#heading` links scroll within THIS message, never the whole document:
    // several renderers coexist and may repeat one heading.
    const frag = e.defaultPrevented ? null : el.closest('a[href^="#"]')
    if (frag) {
      e.preventDefault()
      let id = frag.getAttribute('href')!.slice(1)
      try { id = decodeURIComponent(id) } catch { /* keep it raw */ }
      Array.from(e.currentTarget.querySelectorAll('[id]')).find(n => n.id === id)?.scrollIntoView({ block: 'start' })
      return
    }
    // e.target may be an inline child of the `/artifacts/<slug>` anchor (e.g.
    // <em>/<code>), so walk up with closest(). preventDefault stops the
    // relative href from navigating full-page instead of opening the panel.
    // Only a PLAIN primary click: Cmd/Ctrl/Alt/Shift-click and middle-click
    // keep the real href, so the browser can still open a new tab.
    if (onArtifactOpen && e.button === 0 && !e.metaKey && !e.ctrlKey && !e.altKey && !e.shiftKey) {
      const anchor = el.closest('a[href^="/artifacts/"]') as HTMLAnchorElement | null
      if (anchor) {
        const slug = artifactSlugFromHref(anchor.getAttribute('href'))
        if (slug) {
          e.preventDefault()
          onArtifactOpen(slug)
          return
        }
      }
    }
    // A staged dashboard's link opens beside the chat, through the same host
    // action. Only a PLAIN click: Cmd/Ctrl/Alt/Shift-click and middle-click keep
    // the real href, so the browser can still open the URL itself.
    if (onArtifactOpen && e.button === 0 && !e.metaKey && !e.ctrlKey && !e.altKey && !e.shiftKey) {
      const anchor = el.closest('a[href]') as HTMLAnchorElement | null
      const previewTarget = dashboardPreviewTargetFromHref(anchor?.getAttribute('href'))
      if (previewTarget) {
        e.preventDefault()
        onArtifactOpen(dashboardPreviewRef(previewTarget))
        return
      }
    }
    // A link to a page of this dashboard opens in place, through the router and
    // the page's leave check, rather than in a new tab. Last, and only when no
    // handler above or on the anchor (a session link, a file path) took the
    // click. A plain click only: a modified or middle click keeps the anchor's
    // own new-tab target, and a link `openInternalLink` refuses keeps it too.
    // In chat message text, a routed app page on screen may show a chat link itself (`useClaimChatLinks`).
    if (!e.defaultPrevented && e.button === 0 && !e.metaKey && !e.ctrlKey && !e.altKey && !e.shiftKey) {
      const href = el.closest('a[href]')?.getAttribute('href')
      if (href && ((claimChatLinks && claimChatLink(href)) || openInternalLink(href))) e.preventDefault()
    }
  }, [onArtifactOpen, claimChatLinks])

  // Repeated headings get GitHub's -1/-2 suffixes so each `#` link has one target.
  // `ids` remembers each heading's [own slug, id written here]: an id that still
  // equals what we wrote keeps its slug; anything else is React's fresh slug.
  // The pass itself runs below, once the values that decide the rendered tree exist.
  const rootRef = useRef<HTMLDivElement>(null)
  const ids = useRef(new WeakMap<Element, [string, string]>())

  /** Stable identity so every chip in a long transcript doesn't re-render when
   *  this component does. */
  const pathActions = useMemo<PathActions>(() => ({ onFileOpen, onFolderOpen }), [onFileOpen, onFolderOpen])
  // The message's redaction records, validated once. The sets are what the
  // injection pass gates on; the full records ride down through context.
  // A host allowed from a card still open keeps that card's records here:
  // the reloaded reply renders the host's links live and carries none of
  // them, so they describe the card, never a link to draw as a chip.
  const replyKey = (redactionSlot ?? slotKey) && messageTs ? `${redactionSlot ?? slotKey}|${messageTs}` : undefined
  const holds = useAllowHolds(replyKey)
  const ownBlocked = useMemo(() => normalizeBlockedLinks(blockedLinks), [blockedLinks])
  const heldDomains = useMemo(() => {
    const own = new Set(ownBlocked.map(r => r.domain))
    return new Set([...holds.keys()].filter(d => !own.has(d)))
  }, [ownBlocked, holds])
  const blockedRecords = useMemo(
    () => heldDomains.size ? [...ownBlocked, ...[...heldDomains].flatMap(d => holds.get(d)?.records ?? [])] : ownBlocked,
    [ownBlocked, heldDomains, holds],
  )
  const credentialRecords = useMemo(() => normalizeCredentialRecords(redactions), [redactions])
  // A redaction card's id names the rendered block holding its chip, and an
  // allowed host's card reopens by that id after the reply reloads, unsplit.
  // So a reply carrying any redaction record is never split into paragraph
  // pieces: its block numbering must match the reloaded render.
  const blocks = useBlockAssembler(content, streaming, blockedRecords.length === 0 && credentialRecords.length === 0)
  const credentialMap = useMemo(() => new Map(credentialRecords.map(r => [r.ordinal, r])), [credentialRecords])
  const credentialOrdinals = useMemo(() => new Set(credentialMap.keys()), [credentialMap])
  const sessionActions = useMemo<SessionActions>(
    // The write time the SHORT-name chip needs. Absent, non-absolute, or
    // unparseable yields undefined, and a short name then resolves to NOTHING —
    // fail closed, because this is compared against server-clock slot mint epochs
    // and a wrong comparison opens the wrong conversation silently.
    //
    // Validated, not trusted: `messageTs` is DECLARED `string` but crosses an API
    // boundary that does not enforce it, and the transcript endpoint really does
    // send epoch NUMBERS (see the fixture in `playwright/voice-recovery.spec.ts`).
    // Calling a string method on that value threw and blanked the transcript, so
    // the shape is checked here rather than assumed.
    //
    // A number is an epoch and already absolute; `toDate` owns the
    // seconds-vs-milliseconds rule for the whole app, so it is not re-guessed here.
    // A STRING has to carry `Z` or an explicit `±HH:MM`: `Date.parse('2026-09-11T23:39:00')`
    // reads a bare local time, so the same row would mean a different instant per
    // viewer timezone, and a viewer behind UTC shifts it forward far enough to let a
    // slot minted after the row pass the check.
    () => {
      const raw: unknown = messageTs
      const absolute = typeof raw === 'number'
        || (typeof raw === 'string' && /(?:Z|[+-]\d{2}:?\d{2})$/.test(raw.trim()))
      const when = absolute ? toDate(raw as string | number) : null
      return {
        onSessionOpen,
        sessions,
        activeSession,
        writtenAtEpoch: when ? Math.floor(when.getTime() / 1000) : undefined,
        claimChatLinks,
      }
    },
    [onSessionOpen, sessions, activeSession, messageTs, claimChatLinks],
  )

  // Index of the last markdown block — the streaming tail that gets the glow
  // (only when `glow` is set). -1 if the message ends in a non-markdown block.
  const lastMarkdownIdx = useMemo(() => {
    for (let i = blocks.length - 1; i >= 0; i--) if (blocks[i].type === 'markdown') return i
    return -1
  }, [blocks])
  // The block each renderer reads as its predecessor. A diff takes its path
  // hint from the last lines of the markdown before it, so when that markdown
  // was split into paragraph pieces, the predecessor is the whole source
  // block rebuilt from its pieces, blank lines included, not the last piece.
  // Only a diff reads its predecessor, so only a diff gets the rebuild; doing
  // it for every piece would cost O(pieces^2) on each streamed frame.
  const prevBlocks = useMemo(() => blocks.map((b, i) => {
    const prev = blocks[i - 1]
    if (b.type !== 'diff' || !prev?.split) return prev
    let first = i - 1
    while (first > 0 && blocks[first - 1].split?.from === prev.split.from) first--
    let text = blocks[first].content
    for (let k = first + 1; k < i; k++) {
      const gap = blocks[k].startLine! - blocks[k - 1].startLine! - blocks[k - 1].content.split('\n').length
      text += '\n'.repeat(gap + 1) + blocks[k].content
    }
    return { ...prev, content: text }
  }), [blocks])
  // First block of the live tail. The assembler splits the open markdown block
  // into paragraph pieces while streaming; all of them stay `live` (no link
  // unfurl mid-stream, as for the unsplit block), and only the last one glows.
  const liveFromIdx = useMemo(() => {
    if (lastMarkdownIdx < 0) return -1
    const from = blocks[lastMarkdownIdx].split?.from
    let i = lastMarkdownIdx
    if (from != null) while (i > 0 && blocks[i - 1].split?.from === from) i--
    return i
  }, [blocks, lastMarkdownIdx])
  // First block of the text still being typed: the live tail, but only while
  // that markdown ends the message. A fence or widget after it means the
  // assembler has closed it, even though it still glows. -1 when none is.
  const typingFromIdx = streaming && lastMarkdownIdx === blocks.length - 1 ? liveFromIdx : -1
  // Each block renders its own sub-document, so the credential ordinal its
  // first tag carries is the count of tags in every block before it.
  const blockMarkers = useMemo<Array<RedactionMarkers | undefined>>(() => {
    if (credentialOrdinals.size === 0 && ownBlocked.length === 0 && heldDomains.size === 0) {
      // One shared object while only the streaming hold applies, so a block whose
      // text did not change keeps its parse.
      return blocks.map(() => (streaming ? STREAMING_LINK_HOLD : undefined))
    }
    let base = 0
    return blocks.map((b, block) => {
      const m: RedactionMarkers = { ordinals: credentialOrdinals, links: ownBlocked, held: heldDomains, credentials: credentialMap, base, block, pending: streaming }
      base += countCredentialTags(b.content)
      return m
    })
  }, [blocks, credentialOrdinals, ownBlocked, heldDomains, credentialMap, streaming])

  // The heading-id pass declared above. It is keyed on what can move a
  // heading's id, because the scan is one full-document `querySelectorAll` plus
  // one write per heading (571 of them on a 200 KB document) and a render that
  // cannot have changed a heading has nothing for it to redo: React writes an
  // `id` attribute only when its OWN slug prop changes, so the suffixes written
  // here survive any commit that leaves the markdown alone.
  // Two values cover every re-parse this component drives. `blockMarkers` moves
  // with the block list — so with `content`, `streaming` and the streaming
  // split — and with the redaction records. `textPatternGen` moves with an
  // app's text patterns, which re-parse through `TextPreviewsCtx` and can
  // change a heading's own text. A late KaTeX or Mermaid parse is outside both:
  // `ParsedMarkdown` holds that subscription, so it re-renders inside a
  // memoized block without re-rendering this component at all. `rawMode`
  // swaps the rendered tree for the source and back, and the tree that
  // mounts again carries only React's own slugs, so a return to the
  // rendered view needs the pass too.
  useLayoutEffect(() => {
    const seen = new Map<string, number>()
    rootRef.current?.querySelectorAll('h1[id],h2[id],h3[id],h4[id],h5[id],h6[id]').forEach(h => {
      const prev = ids.current.get(h)
      const slug = prev && prev[1] === h.id ? prev[0] : h.id
      const n = seen.get(slug) ?? 0
      seen.set(slug, n + 1)
      h.id = n ? `${slug}-${n}` : slug
      ids.current.set(h, [slug, h.id])
    })
  }, [blockMarkers, textPatternGen, rawMode])

  // Settle the reveal edge once the content stops changing, and NEVER un-settle
  // it. One-way is the whole point: `.ft-word` spans persist across chunks
  // (hast-util-to-jsx-runtime keys element children by per-parent ordinal, and
  // `--ft-o` is a function of the span's slot, not of the character), so
  // REMOVING `.ft-idle` would transition the entire 32-character edge from the
  // settled 1 back down to `--ft-o` — an inverse of the fade-in #697 built, in
  // the same pixels. Pre-paint clearing cannot avoid that either, because a
  // transition starts from the previously COMPUTED style, not the last painted
  // frame. Making the settle one-way removes the downward transition by
  // construction: a character's opacity only ever rises.
  //
  // The cost is deliberate: after the first stall the rest of that row renders
  // at full opacity with no reveal. A latched class is harmless once streaming
  // ends — the spans only exist while `glow` is set, and the class's effect is
  // full opacity, which is the correct end state anyway.
  //
  // Skipped entirely when `smooth` is off: `.ft-idle` is inert there, and this
  // component has ~15 non-streaming call sites.
  const [revealIdle, setRevealIdle] = useState(false)
  useEffect(() => {
    if (!smooth || revealIdle) return
    const t = setTimeout(() => setRevealIdle(true), REVEAL_IDLE_SETTLE_MS)
    return () => clearTimeout(t)
  }, [content, smooth, revealIdle])

  if (rawMode) {
    // The raw view is the message's content too: its source is what a message action reads.
    return <pre dir="auto" data-message-body="" className="text-[13px] font-mono whitespace-pre-wrap break-words leading-relaxed text-muted text-start [unicode-bidi:plaintext]">{content}</pre>
  }

  // Root class drives the per-char entrance keyframe (.ft-word descendants
  // only exist in the streaming tail block, so this is inert otherwise).
  // ft-streaming scopes the animation to live streaming so history/scroll
  // re-mounts don't re-fade.
  const animOn = !!smooth
  const animClass = animOn ? ' ft-anim-smooth' : ''
  // The root tag below is laid out one attribute per line: the repo's
  // accessible-interactive-elements rule greps ADDED lines for a non-role div
  // or span carrying a click handler (check-added: true), so an attribute can
  // join the tag only if no single added line holds both the element and its
  // handler. The element, its class list and its delegating handler are the
  // base's; `data-tip-flow` is the one addition.
  const streamClass =
    (animOn && streaming ? ' ft-streaming' : '') +
    (animOn && revealIdle ? ' ft-idle' : '')

  const body = (
    // Presentational content wrapper for rendered markdown blocks. The onClick is
    // pure event delegation for `#heading` and `/artifacts/<slug>` links — path chips bind
    // their own handlers (see InlineCode), so this wrapper is not an interactive
    // control and carries no role. `data-image-scope` is the lightbox's grouping
    // root; `data-tip-flow` is the InstantTip flow container (one rendered
    // message, so a chip's bubble opens off the words it reports on) — two
    // attributes on the one per-message root, each owned by its feature.
    // `data-guide-untrusted`: authored content is never a guide target.
    // eslint-disable-next-line jsx-a11y/click-events-have-key-events, jsx-a11y/no-static-element-interactions
    <div
      ref={rootRef}
      className={`group${animClass}${streamClass} ${MD_FLOW_ROOT_CLS}${themeScope ? ` ${MD_THEME_ROOT_CLS}` : ''}`}
      onClick={handleClick}
      data-image-scope=""
      data-tip-flow=""
      // The message's own content: what an app's message action reads as plain
      // text (messageActions/messageText.ts). Anything else in a bubble is not.
      data-message-body=""
      // Chat messages only: the one place an app's link preview listens.
      data-link-preview-scope={textPreviews ? '' : undefined}
      // Authored content: nothing in it is a control a guide points at.
      {...guideUntrusted}
    >
      {/* PathActionCtx: where a confirmed chip sends its click. MD_COMPONENTS is
          module-level, so the renderer cannot pass these down as props. Whether a
          chip may probe at all is per block (PathProbeCtx in MarkdownBlock). */}
      <PathActionCtx.Provider value={pathActions}>
      <SessionActionCtx.Provider value={sessionActions}>
      {/* CompactImagesCtx: user-message ("sent prompt") callers pass compactImages
          so their attached images render as small previews. The provider wraps the
          blocks here (a context Provider renders no DOM node, so data-image-scope /
          lightbox scoping on the div above is unaffected) and lives in this module
          so a caller that mocks it in tests never needs to re-export the context. */}
      <CompactImagesCtx.Provider value={compactImages}>
      {/* Remote media is always click-to-load; deferral is unconditional inline. */}
      {/* ImageVersionCtx: scopes local image URLs to this message so an agent
          rewriting one file across turns is not served the previous bytes from
          the in-document resource cache. */}
      <ImageVersionCtx.Provider value={messageTs ?? null}>
      {/* RedactionProvider: this reply's credential and blocked-link records,
          and which of their cards is open. A Provider renders no DOM node, so
          the scoping on the wrapper div above is unaffected. */}
      <TextPreviewsCtx.Provider value={scanText ? textPatternGen + 1 : 0}>
      {/* ChatSlotCtx: the local chat this transcript belongs to, for the file
          peek's read of a local file, which the gateway refuses for a remote
          chat. `redactionSlot` is that chat on a host that passes no
          `slotKey` (a split-view pane, a Bot's chat, the Side Chat). */}
      <ChatSlotCtx.Provider value={peekSlot ?? slotKey ?? redactionSlot ?? null}>
      <RedactionProvider credentials={credentialRecords} blockedLinks={blockedRecords} slotKey={redactionSlot ?? slotKey} replyKey={replyKey} messageTs={messageTs} coached={redactionCoach && credentialRecords.length > 0}>
        {blocks.map((block, i) => (
          // Key on startLine (stable across streaming) instead of block.type, so
          // a code -> diff reclassification mid-stream doesn't unmount the
          // in-progress component. Falls back to index for blocks without a
          // startLine (e.g. extracted widgets). The "idx-" prefix avoids
          // collision with real startLine numbers.
          <BlockRenderer
            // A paragraph piece keys on its source block and index, so it
            // survives lines above it being reclassified and the end of the
            // stream; piece 0 shares the unsplit block's key.
            key={block.split ? (block.split.part ? `line-${block.split.from}.${block.split.part}` : `line-${block.split.from}`) : block.startLine != null ? `line-${block.startLine}` : `idx-${i}`}
            block={block} prevBlock={prevBlocks[i]} onFileOpen={onFileOpen} sourcePos={sourcePos}
            messageTs={messageTs}
            slotKey={slotKey}
            glow={glow && i === lastMarkdownIdx}
            // Same gate `glow` uses — the last markdown block of a streaming
            // message IS the live tail. Reusing it means the unfurl suppression
            // and the shimmer can never disagree about which block is still
            // being typed. `streaming` rather than `glow` because a caller may
            // render a streaming transcript without asking for the shimmer.
            live={streaming && liveFromIdx >= 0 && i >= liveFromIdx && block.type === 'markdown'}
            typing={typingFromIdx >= 0 && i >= typingFromIdx && block.type === 'markdown'}
            unfurl={linkPreviews}
            smooth={smooth}
            softBreaks={softBreaks}
            collapseDiffs={collapseDiffs}
            mdCardToggle={mdCardToggle}
            runYourselfCards={runYourselfCards}
            readOnlyCode={readOnlyCode}
            markers={blockMarkers[i]}
          />
        ))}
      </RedactionProvider>
      </ChatSlotCtx.Provider>
      </TextPreviewsCtx.Provider>
      </ImageVersionCtx.Provider>
      </CompactImagesCtx.Provider>
      </SessionActionCtx.Provider>
      </PathActionCtx.Provider>
    </div>
  )
  // The frame sits outside the scope, so no pack rule matches it.
  return themeScope ? <div className={MD_FRAME_CLS}>{body}</div> : body
// A sidebar change rebuilds the roster; only a renderer whose text names a
// changed session has anything new to draw.
}, (prev, next) => propsEqualExceptRoster(prev, next, [next.content])))
