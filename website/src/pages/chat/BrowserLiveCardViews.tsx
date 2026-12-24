import { useEffect, useRef, useState, type RefObject } from 'react'
import {
  Check, Copy, ExternalLink, Globe, Hand, History, Lock, LogIn, Maximize2,
  Monitor, MoreHorizontal, MousePointer2, PanelRight, Play, ShieldCheck, Undo2, X,
} from 'lucide-react'

import { Btn, IconButton } from '../../components/ui'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '../../components/ui/dropdown-menu'
import ErrorNotice from '../../components/ErrorNotice'
import ShownLink from '../../components/ShownLink'
import { i18nT } from '../../i18n/t'
import { fmtDuration } from '../../i18n/format'
import { isLoopbackHost } from '../../lib/loopbackHost'
import { sanitizeLlmOutput } from '../../utils/sanitize'
import { useCopyAck } from '../../components/FilePathMenu'
import { useLabelTip } from '../../components/InstantTip'
import { openExternal } from '../../hooks/useFrameOpenLink'
import type { BrowserKind, BrowserLiveTurn } from '../../hooks/useBrowserLive'
import type { BrowserHandbackSaid } from '../../api/client/browserLive'
import type { FrameSize } from '../../hooks/useBrowserLive.input'
import { useRecordedThumb } from '../../hooks/useBrowserLive.replay'
import BrowserLiveCardCanvas, { type BrowserLiveCanvasHandle } from './BrowserLiveCardCanvas'
import { frameBoxStyle, useFrameMaxHeight } from './browserLiveFit'
import { LiveBadge } from './liveCardShell'
import { BrowserLiveHandbackBar } from './BrowserLiveHandback'
import { BrowserLiveLoopLine } from './BrowserLiveLoop'
import { QuickAskZoom } from './quickAsk/QuickAskParts'
import { useQuickAsk } from './quickAsk/useQuickAsk'

/**
 * The three faces of BrowserLiveCard. Each is the INSIDE of the card's one
 * motion element (the card owns the element and the state); these only draw.
 * Row geometry belongs to the card; these fill it.
 */

/** A page URL as the host a person reads, or the raw text when it is not a URL. */
export function hostOf(url: string): string {
  if (!url) return ''
  try {
    const u = new URL(url)
    return u.hostname || url
  } catch {
    return url
  }
}

function isHttps(url: string): boolean {
  try { return new URL(url).protocol === 'https:' } catch { return false }
}

/** "Your Chrome", "Edge", "Kiro's browser (headless)": which browser the frame shows. */
export function browserLabel(kind: BrowserKind | null, headless: boolean): string {
  switch (kind) {
    case 'user_chrome': return i18nT('pages.chat.browserLiveCard.browser_user_chrome')
    case 'edge': return i18nT('pages.chat.browserLiveCard.browser_edge')
    case 'kiro_chromium': return headless ? i18nT('pages.chat.browserLiveCard.browser_kiro_headless') : i18nT('pages.chat.browserLiveCard.browser_kiro')
    default: return i18nT('pages.chat.browserLiveCard.browser_unknown')
  }
}

/** Whether the screen this dashboard is read on is the one "Open in …" raises
 *  the window on: the gateway host's. A dashboard served from a loopback origin
 *  is taken to be on that host; one read by its tailnet or LAN name is not.
 *  shortcut: the origin stands in for the machine, in both directions: a tunnel
 *  (the desktop shell's remote gateways, `ssh -L`) reads as loopback and keeps
 *  the button, and a person at the gateway host who reads the
 *  dashboard by a non-loopback name (a reverse proxy, the tailnet name) loses
 *  it; upgrade when the gateway tells the dashboard whether the request came
 *  from its own machine. */
function gatewayScreenIsHere(): boolean {
  return isLoopbackHost(window.location.hostname)
}

/** The window "Open in …" focuses; a headless browser has none, and a dashboard
 *  that cannot see the gateway's screen is offered none. */
export function openTarget(turn: BrowserLiveTurn): string | null {
  if (!gatewayScreenIsHere()) return null
  if (turn.browser === 'user_chrome') return i18nT('pages.chat.browserLiveCard.chrome')
  if (turn.browser === 'edge') return i18nT('pages.chat.browserLiveCard.edge')
  if (turn.browser === 'kiro_chromium' && !turn.headless) return i18nT('pages.chat.browserLiveCard.kiro_browser_short')
  return null
}

function title(turn: BrowserLiveTurn): string {
  return sanitizeLlmOutput(turn.title).slice(0, 120)
}

// Mirrors _URL_MAX in browser_harness/ops.py; the hub may cut a URL at this length.
const LIVE_URL_MAX = 4096
// Mirrors _LOOPBACK_HOST_NAMES in browser_harness/url_gate.py.
const GATEWAY_LOOPBACK_HOST_NAMES = new Set(['localhost', 'ip6-localhost', 'ip6-loopback'])

/** Whether "Open in new tab" can load *url* in the reader's browser: an http(s)
 *  page whose address carries no redaction marker and is shorter than the hub's
 *  URL bound. The gateway scrubs every outgoing live event (`redact_wire`), so
 *  a secret in the URL arrives as a `[REDACTED: ...]` marker and that address
 *  would not load the page. A loopback page (a Local preview origin) is the
 *  gateway host's own, and a loopback dashboard origin does not prove the
 *  reader is on that host (an `ssh -L` or desktop-shell tunnel reads as
 *  loopback too), so it is never offered. */
export function canOpenInNewTab(url: string): boolean {
  if (url.length >= LIVE_URL_MAX || url.includes('[REDACTED')) return false
  try {
    const { protocol, hostname } = new URL(url)
    return (protocol === 'http:' || protocol === 'https:')
      && !GATEWAY_LOOPBACK_HOST_NAMES.has(hostname)
      && !isLoopbackHost(hostname)
  } catch {
    return false
  }
}

/** Copy the page URL from either face: the acknowledgement (and its reset when
 *  the page changes) is `useCopyAck`'s. `copyStatus` flips back to idle after
 *  1.5s; the failure stays until dismissed, retried or the page changes, so it
 *  can be read and acted on. */
function useCopyPageUrl(url: string) {
  const { copyStatus, copyPath } = useCopyAck(url)
  const [failedUrl, setFailedUrl] = useState<string | null>(null)
  // `attempt` counts presses: `copyStatus` stays `failed` across a quick retry
  // that fails again, so the press itself re-raises the notice.
  const [attempt, setAttempt] = useState(0)
  useEffect(() => { if (copyStatus === 'failed') setFailedUrl(url) }, [copyStatus, url, attempt])
  // A success ends the failure; a retry that fails again keeps the notice up.
  useEffect(() => { if (copyStatus === 'copied') setFailedUrl(null) }, [copyStatus])
  // After the effect above on purpose: on the commit where the page changed,
  // `copyStatus` still reads `failed` for one render, and this clears what that
  // stale status just recorded.
  useEffect(() => { setFailedUrl(null) }, [url])
  return {
    copied: copyStatus === 'copied',
    failed: failedUrl !== null && failedUrl === url,
    copy: () => { setAttempt(n => n + 1); void copyPath() },
    dismiss: () => setFailedUrl(null),
  }
}

/** The page address could not be copied. The card shows only the host, so the
 *  full (already scrubbed) address is shown here to select by hand. The agent
 *  can run and nothing here is unsaved, so the hand-off is on. */
function CopyUrlFailedNotice({ url, onDismiss }: { url: string, onDismiss: () => void }) {
  return (
    <ErrorNotice
      message={i18nT('pages.chat.browserLiveCard.copy_url_failed')}
      askAgent
      onDismiss={onDismiss}
      footer={<ShownLink url={sanitizeLlmOutput(url)} plain wrap testId="browser-live-copy-url-text" />}
      testId="browser-live-copy-error-notice"
    />
  )
}

/** The address pill's own copy affordance (like an address bar's): copies the
 *  page URL exactly as the gateway sent it, so a secret is copied as its
 *  redaction marker, never in the clear. A failure is shown by the parent in
 *  a notice, not by this icon. */
function CopyUrlButton({ copied, onCopy }: { copied: boolean, onCopy: () => void }) {
  const label = copied ? i18nT('components.redaction.copied') : i18nT('components.redaction.link_copy_url')
  return (
    <button
      type="button"
      data-testid="browser-live-copy-url"
      className="shrink-0 rounded p-0.5 text-muted hover:text-text-strong focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
      aria-label={label}
      aria-live="polite"
      title={label}
      onClick={onCopy}
    >
      {copied ? <Check size={13} aria-hidden="true" /> : <Copy size={13} aria-hidden="true" />}
    </button>
  )
}

/** The done row's "Open in new tab", an icon beside the copy button so the
 *  row's two action buttons stay two. For an address `canOpenInNewTab` refuses
 *  it stays in place, names why it is inert and opens nothing; `aria-disabled`
 *  rather than `disabled` keeps it focusable and its reason readable, as
 *  `offlineProps` does. */
function OpenUrlButton({ url }: { url: string }) {
  const unavailable = !canOpenInNewTab(url)
  const label = i18nT('pages.chat.browserLiveCard.open_in_new_tab')
  const reason = unavailable ? i18nT('pages.chat.browserLiveCard.open_in_new_tab_unavailable') : undefined
  const { handlers, bubble } = useLabelTip(reason, {
    openOnTap: unavailable,
    openOnTouchRelease: unavailable,
  })
  return (
    <IconButton
      data-testid="browser-live-open-url"
      className="shrink-0 p-0.5 hover:text-text-strong focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent aria-disabled:opacity-30 aria-disabled:cursor-not-allowed aria-disabled:hover:text-muted"
      aria-label={label}
      aria-description={reason}
      aria-disabled={unavailable || undefined}
      title={unavailable ? undefined : label}
      {...handlers}
      onClick={() => { if (!unavailable) openExternal(url) }}
    >
      <ExternalLink size={13} aria-hidden="true" />
      {bubble}
    </IconButton>
  )
}

/** The live view menu's "Open in new tab". An unavailable row is dimmed with
 *  the primitive's `offline` weight, names its reason in the tooltip and a
 *  second line, and refuses on `onSelect` with `preventDefault` so the menu
 *  stays open on the reason instead of closing as though it ran. */
function OpenUrlMenuItem({ url }: { url: string }) {
  const unavailable = !canOpenInNewTab(url)
  const action = i18nT('pages.chat.browserLiveCard.open_in_new_tab')
  const reason = i18nT('pages.chat.browserLiveCard.open_in_new_tab_unavailable')
  return (
    <DropdownMenuItem
      data-testid="browser-live-open-url-menu"
      offline={unavailable}
      aria-disabled={unavailable || undefined}
      title={unavailable ? reason : undefined}
      onSelect={(e) => {
        if (unavailable) { e.preventDefault(); return }
        openExternal(url)
      }}
    >
      <ExternalLink size={14} aria-hidden="true" />
      {unavailable ? (
        <span className="flex flex-col">
          <span>{action}</span>
          <span className="text-[11px]">{reason}</span>
        </span>
      ) : action}
    </DropdownMenuItem>
  )
}

// ---- Waiting for Allow -------------------------------------------------------

// No "Switch to Chrome" here: until the person presses Allow there is no debugging
// connection and no tab to bring forward, so the card can only say where to look.
export function BrowserLiveAllowView({ turn, onUseKiroBrowser }: {
  turn: BrowserLiveTurn
  /** Absent on a view-only card: it offers no way out of the wait. */
  onUseKiroBrowser?: () => void
}) {
  const browser = browserLabel(turn.browser, turn.headless)
  return (
    <div className="p-3" data-testid="browser-live-allow">
      <div className="flex items-center gap-2 rounded-lg border border-border bg-bg px-3 py-1.5 text-[13px]">
        <Globe size={14} aria-hidden="true" className="text-muted shrink-0" />
        <span className="font-medium text-text-strong truncate">{hostOf(turn.url)}</span>
        <span className="text-muted truncate">· {i18nT('pages.chat.browserLiveCard.connecting_to', { browser })}</span>
      </div>
      <div className="mt-4 mb-1 flex items-start gap-4 px-1">
        <div className="shrink-0 grid place-items-center size-16 rounded-xl bg-accent-subtle text-accent">
          <ShieldCheck size={30} aria-hidden="true" />
        </div>
        <div className="min-w-0 flex-1">
          <div className="text-[15px] font-semibold text-text-strong">{i18nT('pages.chat.browserLiveCard.wants_browser', { browser })}</div>
          <p className="mt-1 text-[13px] leading-5 text-muted">
            {i18nT('pages.chat.browserLiveCard.allow_explainer_asked_once')}
          </p>
          {onUseKiroBrowser && (
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <Btn onClick={onUseKiroBrowser}>{i18nT('pages.chat.browserLiveCard.use_kiro_browser')}</Btn>
            </div>
          )}
        </div>
        <div className="shrink-0 self-center flex items-center gap-1.5 text-[12px] text-muted" role="status">
          <span aria-hidden="true" className="inline-block size-2 rounded-full bg-warn" />
          {i18nT('pages.chat.browserLiveCard.waiting_for_allow')}
        </div>
      </div>
    </div>
  )
}

// ---- Live and In control -----------------------------------------------------

export function BrowserLiveLiveView({ turn, onScreen, canvasRef, onClaim, onRelease, onOpenInBrowser, onExpand, onCloseLive, viewOnly = false }: {
  turn: BrowserLiveTurn
  onScreen: boolean
  canvasRef: RefObject<BrowserLiveCanvasHandle>
  onClaim: () => void
  /** Hand back; with what the person said on the hand-back bar, when they said it. */
  onRelease: (said?: BrowserHandbackSaid) => void
  /** Bring the Bot's real browser tab forward; absent on a view-only card. */
  onOpenInBrowser?: () => void
  /** Show the picture big: the side panel's Preview tab, or a full-screen sheet. */
  onExpand: () => void
  /** A reopened view (the turn is over): fold it back to the done line. */
  onCloseLive?: () => void
  /** `BrowserLiveCardProps.viewOnly`: the picture and the reading controls only. */
  viewOnly?: boolean
}) {
  const inControl = turn.state === 'in_control'
  const loginNeeded = turn.state === 'login_needed'
  const target = openTarget(turn)
  const pageTitle = title(turn)
  const step = turn.step ? sanitizeLlmOutput(turn.step.label).slice(0, 120) : ''
  const frameLabel = i18nT('pages.chat.browserLiveCard.frame_label', { host: hostOf(turn.url) })
  const rootRef = useRef<HTMLDivElement>(null)
  const boxRef = useRef<HTMLDivElement>(null)
  const [frameSize, setFrameSize] = useState<FrameSize | null>(null)
  const url = turn.url ?? ''
  const copyUrl = useCopyPageUrl(url)
  const maxHeight = useFrameMaxHeight(rootRef, boxRef)
  const quick = useQuickAsk(turn.sessionKey, turn.ask, 1)
  // A view-only card asks nothing and takes no input (the quick ask's scope
  // would make the picture interactive).
  const scoped = !viewOnly && quick.scoped

  // Two controls per row in either header: the primary (Take over or Hand back),
  // then everything else behind this one menu. Expand lives here in control too,
  // so a person driving from a phone can make the picture big: below `sm` a
  // lone icon-only "Open in" button in this spot reads as the expand control.
  const moreMenu = (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Btn className="!px-1.5" aria-label={i18nT('pages.chat.browserLiveCard.more_actions')} title={i18nT('pages.chat.browserLiveCard.more_actions')}>
          <MoreHorizontal size={14} aria-hidden="true" />
        </Btn>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="min-w-[190px]">
        {/* The big view has its own Take over. */}
        {!viewOnly && (
          <DropdownMenuItem onSelect={onExpand} data-testid="browser-live-expand">
            <Maximize2 size={14} aria-hidden="true" />
            {i18nT('pages.chat.browserLiveCard.expand')}
          </DropdownMenuItem>
        )}
        {target && onOpenInBrowser && (
          <DropdownMenuItem onSelect={onOpenInBrowser}>
            <ExternalLink size={14} aria-hidden="true" />
            {i18nT('pages.chat.browserLiveCard.open_in', { browser: target })}
          </DropdownMenuItem>
        )}
        {url && <OpenUrlMenuItem url={url} />}
        {!viewOnly && turn.turnOver && onCloseLive && (
          <DropdownMenuItem onSelect={onCloseLive} data-testid="browser-live-close-live">
            <X size={14} aria-hidden="true" />
            {i18nT('pages.chat.browserLiveCard.close_live')}
          </DropdownMenuItem>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  )

  // Narrow-first: one column at every width. The header's address pill is the
  // only flexible item (min-w-0 + truncate), the browser chip leaves below `sm`,
  // and the Take over label collapses to its icon below `sm`. The frame box takes the frame's own ratio and fits the visible
  // transcript height (`browserLiveFit`), so the whole page shows without scrolling.
  return (
    <div ref={rootRef} data-testid="browser-live-live">
      {/* Header */}
      <div className="flex flex-wrap items-center gap-2 px-3 py-2 border-b border-border min-h-[44px]">
        {inControl ? (
          <>
            <Hand size={16} aria-hidden="true" className="text-accent shrink-0" />
            <span className="text-[13px] font-semibold text-text-strong whitespace-nowrap">{i18nT('pages.chat.browserLiveCard.you_are_in_control')}</span>
            <span className="hidden sm:inline text-[12px] text-muted truncate min-w-0">{i18nT('pages.chat.browserLiveCard.kiro_paused')}</span>
            <span className="flex-1" />
            {/* Hand back is a write too: a view-only card leaves it to the live view. */}
            {!viewOnly && (
              <Btn primary onClick={() => onRelease()} className="whitespace-nowrap shrink-0">
                {i18nT('pages.chat.browserLiveCard.hand_back')}
                <kbd className="ml-0.5 rounded border border-accent-fg/40 px-1 py-px font-sans text-[10px] leading-4">Esc</kbd>
              </Btn>
            )}
            {moreMenu}
          </>
        ) : (
          <>
            <LiveBadge label={i18nT('pages.chat.browserLiveCard.live')} />
            <div className="flex min-w-0 flex-1 items-center gap-2 rounded-md border border-border bg-bg px-2.5 py-1 text-[13px]">
              {isHttps(turn.url)
                ? <Lock size={13} aria-hidden="true" className="text-muted shrink-0" />
                : <Globe size={13} aria-hidden="true" className="text-muted shrink-0" />}
              <span className="font-medium text-text-strong truncate">{hostOf(turn.url)}</span>
              {url && <CopyUrlButton copied={copyUrl.copied} onCopy={copyUrl.copy} />}
              {pageTitle && <span className="text-muted truncate">· {pageTitle}</span>}
              <span className="flex-1" />
              <span className="hidden sm:flex items-center gap-1 text-[12px] text-muted whitespace-nowrap">
                <Monitor size={13} aria-hidden="true" />
                {browserLabel(turn.browser, turn.headless)}
              </span>
            </div>
            {!viewOnly && (
              <Btn primary onClick={onClaim} data-testid="browser-live-take-over">
                <Hand size={14} aria-hidden="true" />
                <span className="hidden sm:inline">{i18nT('pages.chat.browserLiveCard.take_over')}</span>
                <span className="sr-only sm:hidden">{i18nT('pages.chat.browserLiveCard.take_over')}</span>
              </Btn>
            )}
            {moreMenu}
          </>
        )}
      </div>

      {/* A control write the gateway refused: a hand back or a keystroke (the lock
          is still held, so the card stays in control and says why; Hand back above
          is the retry), or a take over (the card stays live and says why; Take over
          above is the retry). Without this the click would simply do nothing. */}
      {turn.controlError && (
        <div className="px-3 py-1.5 border-b border-border">
          <ErrorNotice variant="inline" message={turn.controlError} askAgent testId="browser-live-control-error" />
        </div>
      )}

      {copyUrl.failed && (
        <div className="px-3 py-1.5 border-b border-border" data-testid="browser-live-copy-error">
          <CopyUrlFailedNotice url={url} onDismiss={copyUrl.dismiss} />
        </div>
      )}

      {/* A view-only card cannot take over, so it gives no sign-in instruction. */}
      {loginNeeded && !inControl && !viewOnly && (
        <div className="flex items-center gap-2 px-3 py-1.5 bg-accent-subtle text-[13px] text-text border-b border-border" role="status">
          <LogIn size={14} aria-hidden="true" className="text-accent shrink-0" />
          <span className="flex-1">{i18nT('pages.chat.browserLiveCard.take_over_to_sign_in')}</span>
          {/* Filled, with the strong edge: the plain edge vanishes on the tint. */}
          <Btn className="border-border-strong bg-bg-elevated" onClick={onClaim}>{i18nT('pages.chat.browserLiveCard.take_over')}</Btn>
        </div>
      )}

      {/* Frame */}
      <div ref={boxRef} data-testid="browser-live-frame-box" className={`group relative bg-card ${quick.zoom ? 'overflow-hidden' : ''}`} style={frameBoxStyle(frameSize, maxHeight)}>
        {turn.hasFrame ? (
          <QuickAskZoom zoom={quick.zoom}>
            <BrowserLiveCardCanvas
              ref={canvasRef}
              sessionKey={turn.sessionKey}
              turnId={turn.turnId}
              visible={onScreen}
              interactive={!viewOnly && (inControl || scoped)}
              onHandBack={() => onRelease()}
              onClaim={viewOnly || inControl || scoped ? undefined : onClaim}
              onFrameSize={setFrameSize}
              aria-label={!viewOnly && (inControl || scoped) ? i18nT('pages.chat.browserLiveCard.frame_label_in_control', { host: hostOf(turn.url) }) : frameLabel}
            />
          </QuickAskZoom>
        ) : (
          <div className="absolute inset-0 grid place-items-center text-[13px] text-muted" role="status">
            {i18nT('pages.chat.browserLiveCard.waiting_for_first_frame')}
          </div>
        )}
        {!viewOnly && !inControl && !scoped && turn.hasFrame && (
          // The hover cue. Pointer-events off: the click lands on the canvas.
          <div
            aria-hidden="true"
            className="pointer-events-none absolute inset-0 grid place-items-center bg-bg/40 opacity-0 transition-opacity duration-150 motion-reduce:transition-none group-hover:opacity-100"
          >
            <span className="flex items-center gap-1.5 rounded-full border border-border-strong bg-card/95 px-3 py-1.5 text-[13px] font-medium text-text-strong shadow-md">
              <Hand size={14} aria-hidden="true" />
              {i18nT('pages.chat.browserLiveCard.click_to_take_over')}
            </span>
          </div>
        )}
        {!inControl && step && (
          <div className="pointer-events-none absolute left-3 bottom-3 flex max-w-[80%] items-center gap-1.5 rounded-full bg-bg-elevated/95 border border-border px-3 py-1 text-[12px] text-text shadow-md" role="status">
            <MousePointer2 size={12} aria-hidden="true" className="text-accent shrink-0" />
            <span className="truncate">{step}</span>
          </div>
        )}
        {!viewOnly && !inControl && quick.frameOverlay}
      </div>

      {!viewOnly && (!inControl || scoped) && quick.askSlot}

      {!viewOnly && inControl && !scoped && (
        <BrowserLiveHandbackBar sessionKey={turn.sessionKey} turnId={turn.turnId} offered={turn.handbackOptions} onHandBack={onRelease} />
      )}

      {!inControl && turn.loop && <BrowserLiveLoopLine loop={turn.loop} className="px-3 py-2 border-t border-border" />}

      {/* No step list here: the card shows only the current action on the
          frame, and the side panel's big view lists every step. */}
    </div>
  )
}

// ---- Done ----------------------------------------------------------------------

function durationLabel(turn: BrowserLiveTurn): string {
  const ms = Math.max(0, (turn.endedAt ?? Date.now()) - turn.startedAt)
  const s = Math.round(ms / 1000)
  if (s < 60) return fmtDuration([[s, 'second']])
  return fmtDuration([[Math.floor(s / 60), 'minute'], [s % 60, 'second']], { dropZero: true })
}

export function BrowserLiveDoneRow({ turn, onScreen, canvasRef, onReplay, onOpenInBrowser, canOpenLive, onOpenLive }: {
  turn: BrowserLiveTurn
  onScreen: boolean
  canvasRef: RefObject<BrowserLiveCanvasHandle>
  /** Open the big view on this turn's replay, from its first step. */
  /** Open the big view on the replay; absent on a view-only card (the big view
   *  can move on to the live turn, with its Take over). */
  onReplay?: () => void
  /** Bring the tab forward; absent on a view-only card. */
  onOpenInBrowser?: () => void
  /** The tab is still open and this is the session's newest card: "Open live" works. */
  canOpenLive: boolean
  onOpenLive: () => void
}) {
  const count = turn.steps.length
  const target = openTarget(turn)
  const url = turn.url ?? ''
  const host = hostOf(url)
  const copyUrl = useCopyPageUrl(url)
  const parts = [
    i18nT('pages.chat.browserLiveCard.steps_count', { count }),
    durationLabel(turn),
    browserLabel(turn.browser, turn.headless),
  ]
  if (turn.tab === 'closed') parts.push(i18nT('pages.chat.browserLiveCard.tab_closed'))
  else if (turn.browser === 'user_chrome' || turn.browser === 'edge') parts.push(i18nT('pages.chat.browserLiveCard.tab_kept_open'))
  // The thumbnail is a shortcut to the first button: Open live when the tab is
  // still there, else Replay.
  // No frame in this page's memory (rebuilt after a reload or reconnect, or the
  // frames went to the recorder while no card showed): the recording's last one.
  const { url: recorded, failed: recordedFailed, retry: retryRecorded } = useRecordedThumb(turn.sessionKey, turn.turnId, !turn.hasFrame && onScreen)
  const replayable = !!onReplay && (turn.hasFrame || !!recorded)
  const thumbAction = canOpenLive ? onOpenLive : replayable ? onReplay : undefined
  const thumbLabel = canOpenLive
    ? i18nT('pages.chat.browserLiveCard.open_live')
    : i18nT('pages.chat.browserLiveCard.replay_steps', { count })

  // Narrow-first: the thumbnail is 112px wide on a phone and 200px from `sm`;
  // the text column truncates; the two buttons wrap under it when they must.
  return (
    <div className="flex items-stretch gap-3 p-2" data-testid="browser-live-done">
      <div className="relative shrink-0 w-[112px] sm:w-[200px] overflow-hidden rounded-md border border-border bg-bg" style={{ aspectRatio: '16 / 10' }}>
        {thumbAction && (
          <button
            type="button"
            onClick={thumbAction}
            aria-label={thumbLabel}
            title={thumbLabel}
            data-testid="browser-live-done-thumb"
            // A pointer shortcut for the Open live button beside it: out of the
            // tab order so a keyboard user meets that action once.
            tabIndex={-1}
            className="absolute inset-0 z-10 cursor-pointer rounded-md focus-ring-accent-inset"
          />
        )}
        {turn.hasFrame ? (
          <BrowserLiveCardCanvas
            ref={canvasRef}
            sessionKey={turn.sessionKey}
            turnId={turn.turnId}
            visible={onScreen}
            interactive={false}
            aria-label={i18nT('pages.chat.browserLiveCard.last_frame_label', { host })}
          />
        ) : recorded ? (
          <img
            src={recorded}
            alt={i18nT('pages.chat.browserLiveCard.last_frame_label', { host })}
            className="absolute inset-0 h-full w-full object-cover object-top"
            data-testid="browser-live-done-recorded"
          />
        ) : (
          <div className="absolute inset-0 grid place-items-center text-muted"><Globe size={22} aria-hidden="true" /></div>
        )}
      </div>
      <div className="min-w-0 flex-1 flex flex-col justify-center gap-1 py-1">
        <div className="flex items-center gap-2 text-[14px] font-semibold text-text-strong">
          <Globe size={15} aria-hidden="true" className="text-muted shrink-0" />
          <span className="truncate">{host ? i18nT('pages.chat.browserLiveCard.browsed_host', { host }) : i18nT('pages.chat.browserLiveCard.browsed')}</span>
          {url && <CopyUrlButton copied={copyUrl.copied} onCopy={copyUrl.copy} />}
          {url && <OpenUrlButton url={url} />}
        </div>
        <div className="text-[12px] text-muted truncate">{parts.join(' · ')}</div>
        {turn.state === 'error' && (
          <ErrorNotice variant="inline" message={turn.detail || i18nT('pages.chat.browserLiveCard.error_generic')} askAgent />
        )}
        {turn.controlError && (
          <ErrorNotice variant="inline" message={turn.controlError} askAgent testId="browser-live-control-error" />
        )}
        {recordedFailed && (
          <div className="flex flex-wrap items-center gap-2" data-testid="browser-live-recording-failed">
            <ErrorNotice variant="inline" message={i18nT('pages.chat.browserLiveCard.recording_load_failed')} askAgent />
            <Btn onClick={retryRecorded} data-testid="browser-live-recording-retry">
              {i18nT('pages.chat.browserLiveCard.recording_retry')}
            </Btn>
          </div>
        )}
        {copyUrl.failed && (
          <div data-testid="browser-live-copy-error">
            <CopyUrlFailedNotice url={url} onDismiss={copyUrl.dismiss} />
          </div>
        )}
        {/* Two actions, never three: Open live (whose live view carries "Open in
            Chrome" in its menu) and Replay; else Replay and Open in. */}
        <div className="mt-1 flex flex-wrap items-center gap-2" data-testid="browser-live-done-actions">
          {canOpenLive && (
            <Btn primary onClick={onOpenLive} data-testid="browser-live-open-live">
              <Hand size={13} aria-hidden="true" />
              {i18nT('pages.chat.browserLiveCard.open_live')}
            </Btn>
          )}
          {replayable && (
            <Btn onClick={onReplay} data-testid="browser-live-replay">
              <Play size={13} aria-hidden="true" />
              {i18nT('pages.chat.browserLiveCard.replay_steps', { count })}
            </Btn>
          )}
          {target && !canOpenLive && onOpenInBrowser && (
            <Btn onClick={onOpenInBrowser} className="border-transparent">
              <ExternalLink size={13} aria-hidden="true" />
              {i18nT('pages.chat.browserLiveCard.open_in', { browser: target })}
            </Btn>
          )}
        </div>
      </div>
    </div>
  )
}

// ---- Shown big elsewhere ------------------------------------------------------

/**
 * The card while its picture is in the big view: one line saying what it shows
 * and where, with Bring back. Same motion element as every other face, so the
 * fold reads as the card shrinking, not as a swap.
 */
export function BrowserLiveStagedRow({ turn, replaying, surface, onBringBack }: {
  turn: BrowserLiveTurn
  replaying: boolean
  surface: 'panel' | 'sheet'
  onBringBack: () => void
}) {
  const inControl = turn.state === 'in_control'
  const live = !replaying && (turn.state === 'live' || inControl || turn.state === 'login_needed')
  const where = surface === 'panel'
    ? i18nT('pages.chat.browserLiveCard.showing_in_side_panel')
    : i18nT('pages.chat.browserLiveCard.showing_full_screen')
  return (
    <div className="flex items-center gap-2 px-3 py-2 min-h-[44px]" data-testid="browser-live-staged">
      {live ? (
        <LiveBadge label={inControl ? i18nT('pages.chat.browserLiveCard.you_are_in_control') : i18nT('pages.chat.browserLiveCard.live')} />
      ) : (
        <span className="flex items-center gap-1.5 text-[12px] font-semibold text-text whitespace-nowrap">
          <History size={13} aria-hidden="true" className="text-muted" />
          {i18nT('pages.chat.browserLiveCard.replaying')}
        </span>
      )}
      <span className="min-w-0 flex-1 flex items-center gap-1.5 text-[13px] text-muted">
        <PanelRight size={13} aria-hidden="true" className="shrink-0" />
        <span className="truncate">{hostOf(turn.url) ? `${hostOf(turn.url)} · ${where}` : where}</span>
      </span>
      <Btn onClick={onBringBack} className="shrink-0" data-testid="browser-live-bring-back">
        <Undo2 size={13} aria-hidden="true" />
        {i18nT('pages.chat.browserLiveStage.bring_back')}
      </Btn>
    </div>
  )
}
