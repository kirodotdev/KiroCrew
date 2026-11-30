/**
 * `BrowserView` (`@kirocrew/app-sdk`): the live view of the browser in one of the
 * app's own chat slots, with take over and hand back.
 *
 * It is the dashboard's own live view, wrapped: the picture is
 * `BrowserLiveCardCanvas`, the state is `browserLiveStore` (the same record the
 * chat card reads), and input goes through `useBrowserLive.input` on the
 * canvas's ordered chain. So the password boxes, Esc to hand back, the IME proxy
 * and the screencast's visibility work exactly as on the card. Nothing here adds
 * a channel or a route (RFC app-sdk-browser, section 5).
 *
 * Marks are drawn by this component over the picture, in view coordinates, and
 * never enter the page. `useBrowserCoords(slot)` converts to and from the page's
 * frame pixels.
 *
 * Below the picture it lists what the Bot did this turn, from the turn's `steps`
 * (the side panel's big view lists the same ones), so it shows only this slot's own browsing.
 *
 * Shows a placeholder instead of the page when the `app_browser_sdk` preview is
 * off (`not enabled`) or the slot is not this app's (`denied`); see
 * `browserViewHooks.ts` for that rule and why it is not a security boundary.
 */
import { useCallback, useContext, useEffect, useId, useRef, useState } from 'react'
import { Check, ChevronDown, ChevronRight } from 'lucide-react'

import { Btn } from '../components/ui'
import ErrorNotice from '../components/ErrorNotice'
import { i18nT } from '../i18n/t'
import { browserLiveStore, useBrowserLiveCurrent, type BrowserLiveStep } from '../hooks/useBrowserLive'
import { api } from '../api/client'
import { errorCode } from '../api/cards'
import type { FrameSize } from '../hooks/useBrowserLive.input'
import type { BrowserHandbackSaid } from '../api/client/browserLive'
import { useDocumentVisible } from '../lib/pollRule'
import BrowserLiveCardCanvas, { type BrowserLiveCanvasHandle } from '../pages/chat/BrowserLiveCardCanvas'
import { hostOf } from '../pages/chat/BrowserLiveCardViews'
import { PictureBox } from '../pages/chat/BrowserLiveReplayStage'
import { BrowserLiveHandbackBar } from '../pages/chat/BrowserLiveHandback'
import { sanitizeLlmOutput } from '../utils/sanitize'
import { VIEW_KEEPALIVE_MS, reportBrowserViewGeometry, useBrowserSecondView, useBrowserView } from './browserViewHooks'
import { AppSdkContext } from './scopedApi'

/** One annotation, in view coordinates (CSS pixels from the view's top left). */
export interface BrowserViewMark {
  x: number
  y: number
  /** A box when both are given, else a dot at (x, y). */
  width?: number
  height?: number
  /** Plain text shown beside the mark; never HTML. */
  label?: string
}

export interface BrowserViewProps {
  /** One of this app's slot keys (`<app>-<id>`). */
  slot: string
  /**
   * One of the slot's own tabs (`useBrowserView(slot).tabs()`), shown in a second
   * view beside the slot's own: for two tabs side by side. Look only, so there is
   * no take over; absent shows the tab the slot's Bot is on.
   */
  tabId?: string
  /** May the person take over; default true (ignored when `tabId` is given). */
  interactive?: boolean
  /** The person took over in this view, once the gateway accepted it. */
  onTakeover?: () => void
  onHandBack?: (note?: string) => void
  onNavigate?: (e: { url: string; title: string }) => void
  marks?: readonly BrowserViewMark[]
  /**
   * Keep the picture when the Bot's turn ends while its tab is still open (music
   * still playing): the view streams that tab again by itself, once per turn,
   * while it is on screen. Default false: the view folds to "Show the live page".
   */
  stayLive?: boolean
  'aria-label': string
  className?: string
}

const LIVE = new Set(['live', 'in_control', 'waiting_allow', 'login_needed'])

/** CSS applied to every BrowserView root so it does not expand in a CSS grid cell.
 *  contain:inline-size stops the canvas's intrinsic min-width from propagating out.
 *  Removing any class here turns the layout regression test red. */
const ROOT_CSS = 'flex flex-col min-h-0 min-w-0 overflow-hidden'
const ROOT_STYLE = { contain: 'inline-size' } as const

/** Actions the view lists; the toggle counts them all. */
const BROWSER_VIEW_ACTIONS_SHOWN = 5

/**
 * What the Bot did on the page this turn: the turn's steps
 * (`browser_live` `steps`), newest last, the latest few only. Folded or open by the
 * person; the labels are agent text and go through `sanitizeLlmOutput`.
 */
function BrowserViewActions({ steps }: { steps: readonly BrowserLiveStep[] }) {
  const [open, setOpen] = useState(true)
  const listId = useId()
  const latest = steps.slice(-BROWSER_VIEW_ACTIONS_SHOWN)
  return (
    <div className="border-t border-border px-2 py-1.5 text-[12px]" data-testid="app-browser-view-actions">
      <button
        type="button"
        className="flex items-center gap-1 rounded text-muted hover:text-text focus-ring-accent"
        aria-expanded={open}
        aria-controls={listId}
        onClick={() => setOpen(o => !o)}
        data-testid="app-browser-view-actions-toggle"
      >
        {open ? <ChevronDown size={13} aria-hidden="true" /> : <ChevronRight size={13} aria-hidden="true" />}
        <span>{i18nT('appSdk.browserView.actions')}</span>
        <span className="rounded-full border border-border px-1.5 leading-4 tabular-nums">{steps.length}</span>
      </button>
      {open && (
        <ol id={listId} className="mt-1 grid gap-0.5" data-testid="app-browser-view-actions-list">
          {latest.map((s, i) => (
            <li
              key={`${steps.length - latest.length + i}`}
              aria-current={s.status === 'active' ? 'step' : undefined}
              className={`flex min-w-0 items-center gap-1.5 ${s.status === 'active' ? 'text-accent' : s.status === 'done' ? 'text-text' : 'text-muted'}`}
            >
              {s.status === 'done'
                ? <Check size={11} aria-hidden="true" className="shrink-0 text-ok" />
                : <span aria-hidden="true" className={`inline-block size-1.5 shrink-0 rounded-full ${s.status === 'active' ? 'bg-accent' : 'bg-border'}`} />}
              <span className="truncate">{sanitizeLlmOutput(s.label).slice(0, 120)}</span>
            </li>
          ))}
        </ol>
      )}
    </div>
  )
}

function Placeholder({ state, text, className, testId = 'app-browser-view' }: { state: string; text: string; className?: string; testId?: string | false }) {
  return (
    <div
      className={`${ROOT_CSS} grid place-items-center rounded-md border border-border bg-card p-6 text-center text-[13px] text-muted ${className ?? ''}`}
      style={ROOT_STYLE}
      {...(testId ? { 'data-testid': testId } : {})}
      data-state={state}
      role="status"
    >
      {text}
    </div>
  )
}

export default function BrowserView({
  slot, tabId, interactive: interactiveProp = true, onTakeover, onHandBack, onNavigate, marks, stayLive = false, 'aria-label': ariaLabel, className,
}: BrowserViewProps) {
  const view = useBrowserView(slot)
  const { access } = view
  const ok = access === 'ok'
  // A tabId shows a second view under its own key; the slot's own view otherwise.
  const second = useBrowserSecondView(slot, tabId, ok)
  const key = tabId ? second.viewKey : slot
  const interactive = interactiveProp && !tabId
  const turn = useBrowserLiveCurrent(ok && key ? key : null)
  const instanceId = useId()
  const [frame, setFrame] = useState<FrameSize | null>(null)
  const boxRef = useRef<HTMLDivElement>(null)
  const live = !!turn && LIVE.has(turn.state)
  const inControl = turn?.state === 'in_control'
  const turnId = turn?.turnId ?? null

  // On screen for the slot's current turn, so the gateway keeps streaming it, and
  // only while it is: a hidden host surface (a side-panel tab another tab covers,
  // `info.active` false) or a view scrolled off reports false, so neither the
  // screencast nor a takeover's keep-alive outlives what the person can see.
  const hostActive = useContext(AppSdkContext)?.info.active ?? true
  const [rootEl, setRootEl] = useState<HTMLDivElement | null>(null)
  const [onScreen, setOnScreen] = useState(true)
  useEffect(() => {
    // For the primary slot view (no tabId), falling back to true when there is no
    // ref preserves the pre-PR behaviour: a face with no ref (Placeholder, error)
    // should not set onScreen=false and cause a false->true visibility race on the
    // next live mount.  For the tabId second view the wrapper always mounts its ref,
    // so null only happens transiently; false is correct there.
    if (!rootEl) { setOnScreen(!tabId); return }
    if (typeof IntersectionObserver !== 'function') { setOnScreen(true); return }
    const io = new IntersectionObserver((entries) => setOnScreen(entries.some(e => e.isIntersecting)), { threshold: 0.05 })
    io.observe(rootEl)
    return () => io.disconnect()
  }, [rootEl, tabId])
  const shown = hostActive && onScreen
  // A new turn moves this view's report to it in ONE write. Reporting "off" for the
  // old turn and then "on" for the new one would send two writes the gateway may
  // take in either order; an "off" taken last stops the screencast under a view
  // that is on screen, and the store, having said "on", never says it again.
  // For a second view (tabId), use the view key so the gateway's idle timer
  // refreshes for the right session, not the parent slot.
  const sessionKey = key ?? slot
  const visibleTurn = ok ? turnId : null
  const reported = useRef<{ sessionKey: string; turnId: string } | null>(null)
  const documentVisible = useDocumentVisible()
  useEffect(() => {
    const was = reported.current
    if (was && (was.sessionKey !== sessionKey || !visibleTurn)) {
      browserLiveStore.setVisible(was.sessionKey, instanceId, false, was.turnId)
      reported.current = null
    }
    if (!visibleTurn) return
    browserLiveStore.setVisible(sessionKey, instanceId, shown, visibleTurn)
    reported.current = { sessionKey, turnId: visibleTurn }
  }, [sessionKey, instanceId, visibleTurn, shown])
  useEffect(() => () => {
    const was = reported.current
    reported.current = null
    if (was) browserLiveStore.setVisible(was.sessionKey, instanceId, false, was.turnId)
  }, [instanceId])
  // A second view: tell the gateway it is still looked at while on screen and the
  // browser tab is visible, so the view does not idle out from a reloaded page's
  // leftover.  Post directly (not through the store) so the gateway's idle timer
  // refreshes even when the page is still: the store deduplicates repeated
  // visibility writes and would suppress the refresh.  Document visibility gates
  // it so a hidden tab never re-enables the screencast.
  // A refusal (403 policy_denied when the app loses capabilities.browse) is
  // surfaced as a keepalive error so the person sees an explanation rather than
  // a silently frozen picture.  The error is scoped to the current key: a new key
  // (tab change) or a successful heartbeat both clear it so the view recovers.
  const [keepaliveError, setKeepaliveError] = useState<{ key: string; message: string } | null>(null)
  const keepaliveErrorMsg = keepaliveError?.key === key ? keepaliveError.message : null
  const { reopen: reopenView } = second
  // Track whether we already issued a reopen from a missed-done keepalive, so we
  // do not loop: each reopen starts a new turn and a new key, clearing this flag.
  const keepaliveReopened = useRef<string | null>(null)
  useEffect(() => {
    if (!ok || !tabId || !key || !shown) return
    // Set by the cleanup: a heartbeat still in flight for a previous key or
    // visibility state must not reopen the view or set an error once it is stale.
    let cancelled = false
    const id = setInterval(() => {
      if (document.visibilityState === 'visible') {
        api.browserLiveVisibility(key, true).then(() => {
          if (!cancelled) setKeepaliveError(null)
        }).catch((e: unknown) => {
          if (cancelled) return
          // `unknown_session`: the gateway reaped the view while the dashboard was
          // offline and we missed the `done` event.  Treat it as a silent expiry
          // and reopen once while the view is on screen, so the person never sees
          // a stuck error card.  Any other refusal (policy_denied, app_disabled…)
          // is a real error that the person needs to act on.
          const isUnknown = errorCode(e) === 'unknown_session'
          if (isUnknown && shown && documentVisible && keepaliveReopened.current !== key) {
            keepaliveReopened.current = key
            reopenView()
          } else if (!isUnknown) {
            setKeepaliveError({ key, message: e instanceof Error ? e.message : String(e) })
          }
        })
      }
    }, VIEW_KEEPALIVE_MS)
    return () => {
      cancelled = true
      clearInterval(id)
    }
  }, [ok, tabId, key, shown, documentVisible, reopenView])
  // Once per ended turn: a reopened view starts a new turn, so a view that keeps
  // failing to open is not retried in a loop. Only reopen when the view is on
  // screen and the browser tab is visible: an off-screen view idle-reaped by its
  // sibling's keepalive should not reopen until the user scrolls back to it.
  const viewEnded = !!tabId && turn?.state === 'done'
  const endedTurn = viewEnded ? turnId : null
  const reopenedFor = useRef<string | null>(null)
  useEffect(() => {
    if (!ok || !shown || !documentVisible || !endedTurn || reopenedFor.current === endedTurn) return
    reopenedFor.current = endedTurn
    reopenView()
  }, [ok, shown, documentVisible, endedTurn, reopenView])

  // The picture box's size, for useBrowserCoords.
  useEffect(() => {
    const el = boxRef.current
    // A second view (tabId) must not register under slot: it would overwrite the
    // primary view's geometry and delete it on unmount (useBrowserCoords reads slot).
    if (!ok || !el || tabId) return
    const report = () => reportBrowserViewGeometry(slot, { width: el.clientWidth, height: el.clientHeight, frame })
    report()
    if (typeof ResizeObserver === 'undefined') return () => reportBrowserViewGeometry(slot, null)
    const ro = new ResizeObserver(report)
    ro.observe(el)
    return () => { ro.disconnect(); reportBrowserViewGeometry(slot, null) }
  }, [ok, slot, tabId, frame, turn?.hasFrame])

  // Where the keyboard goes. In control (a Take over from the button, a click on
  // the frame, a second takeover after a hand back): the frame, so typing and Esc
  // reach the page at once, as on the chat card. Back from control, or a live page
  // shown again: the Take over button, but only when focus was inside this view
  // or nowhere, so a person who moved on is not pulled back.
  const canvasRef = useRef<BrowserLiveCanvasHandle>(null)
  const takeOverRef = useRef<HTMLButtonElement>(null)
  const wasInControl = useRef(inControl)
  const wasLive = useRef(live)
  const hasFrame = !!turn?.hasFrame
  const wasFramed = useRef(hasFrame)
  useEffect(() => {
    const before = { inControl: wasInControl.current, live: wasLive.current, framed: wasFramed.current }
    wasInControl.current = inControl
    wasLive.current = live
    wasFramed.current = hasFrame
    if (!ok) return
    // The frame mounts with the first picture, so a takeover before it focuses then.
    if (inControl && interactive && (!before.inControl || (hasFrame && !before.framed))) { canvasRef.current?.focus(); return }
    if (!live || inControl) return
    if (!before.inControl && before.live) return
    const active = typeof document === 'undefined' ? null : document.activeElement
    const focusIsOurs = !active || active === document.body || (!!rootEl && rootEl.contains(active))
    if (focusIsOurs) takeOverRef.current?.focus({ preventScroll: true })
  }, [ok, inControl, live, interactive, rootEl, hasFrame])

  const callbacks = useRef({ onTakeover, onHandBack, onNavigate })
  callbacks.current = { onTakeover, onHandBack, onNavigate }
  // The page this view shows: the second view's own tab when tabId is given.
  const url = turn?.url ?? (tabId ? '' : view.url)
  const title = turn?.title ?? (tabId ? '' : view.title)
  useEffect(() => {
    if (ok && url) callbacks.current.onNavigate?.({ url, title })
  }, [ok, url, title])

  const { claim: claimView, release: releaseView } = view
  // Told only once the gateway took the claim: the store shows in control at once
  // and rolls back on a refusal, and a failed hand back also returns to in control.
  const claim = useCallback(() => {
    void claimView().then((done) => { if (done) callbacks.current.onTakeover?.() })
  }, [claimView])
  const release = useCallback((said?: BrowserHandbackSaid) => {
    void releaseView(said).then((done) => {
      if (done) callbacks.current.onHandBack?.(said?.note || said?.choice || undefined)
    })
  }, [releaseView])
  const [reopenError, setReopenError] = useState<{ turnId: string; message: string } | null>(null)
  const reopen = useCallback(async (id: string): Promise<boolean> => {
    setReopenError(null)
    if (await browserLiveStore.reopen(slot, id)) return true
    const rec = browserLiveStore.turn(slot, id)
    setReopenError({ turnId: id, message: rec?.controlError || i18nT('appSdk.browserView.tab_gone') })
    return false
  }, [slot])

  // stayLive: the same reopen the "Show the live page" button sends, for the turn
  // this view already holds. Once per turn id, so a refusal, or the person folding
  // the reopened view, never starts a loop; a later turn that folds gets its own.
  const foldedOpen = turn?.state === 'done' && turn.tab === 'open'
  const autoReopened = useRef<string | null>(null)
  // The turn whose auto reopen is in flight: the live face holds its last frame
  // until the stream is back, so the fold does not blink through the done card.
  const [autoWait, setAutoWait] = useState<string | null>(null)
  useEffect(() => {
    if (!stayLive || !shown || !documentVisible || !foldedOpen || !turnId || autoReopened.current === turnId) return
    autoReopened.current = turnId
    setAutoWait(turnId)
    void reopen(turnId).then((done) => { if (!done) setAutoWait(w => w === turnId ? null : w) })
  }, [stayLive, shown, documentVisible, foldedOpen, turnId, reopen])
  // Live again: clear the hold so a later Close live view shows the done card.
  useEffect(() => {
    if (live) setAutoWait(null)
  }, [live])
  // Due as well as in flight, so the done card does not paint for the one frame
  // before the effect above runs.
  const autoDue = stayLive && shown && documentVisible && foldedOpen && !!turnId && autoReopened.current !== turnId
  const holdLive = stayLive && foldedOpen && !!turnId && (autoDue || autoWait === turnId)

  if (access === 'off') return <Placeholder state="off" text={i18nT('appSdk.browserView.not_enabled')} className={className} />
  if (access === 'app_off') return <Placeholder state="app_off" text={i18nT('appSdk.browserView.app_off')} className={className} />
  if (access === 'not_granted') return <Placeholder state="not_granted" text={i18nT('appSdk.browserView.not_granted')} className={className} />
  if (access === 'denied') return <Placeholder state="denied" text={i18nT('appSdk.browserView.denied')} className={className} />
  // Second view (tabId): all faces share one wrapper so the IntersectionObserver
  // ref stays mounted and visibility is never reset to true when the content face
  // changes (e.g. live → done/placeholder → live again).
  if (tabId) {
    let inner: React.ReactNode
    if (second.error) {
      inner = <ErrorNotice variant="inline" message={second.error} askAgent testId="app-browser-view-view-error" />
    } else if (keepaliveErrorMsg) {
      inner = <ErrorNotice variant="inline" message={keepaliveErrorMsg} askAgent testId="app-browser-view-keepalive-error" />
    } else if (!key || !turn || !(live || holdLive)) {
      inner = <Placeholder state="idle" text={i18nT('appSdk.browserView.waiting_for_frame')} testId={false} />
    } else {
      const viewHost = hostOf(url)
      const viewRatio = frame && frame.w > 0 && frame.h > 0 ? frame.w / frame.h : 16 / 10
      inner = (
        <>
          <div className="flex items-center gap-2 px-2 py-1.5 text-[13px]">
            <span className="min-w-0 flex-1 truncate">
              <span className="font-medium text-text-strong">{viewHost}</span>
              {title && <span className="text-muted"> · {sanitizeLlmOutput(title).slice(0, 120)}</span>}
            </span>
          </div>
          <div className="flex-1 min-h-0 flex">
            <PictureBox ratio={viewRatio} testId="app-browser-view-picture">
              <div ref={boxRef} className="absolute inset-0">
                {turn.hasFrame ? (
                  <BrowserLiveCardCanvas
                    ref={canvasRef}
                    sessionKey={key ?? slot}
                    turnId={turn.turnId}
                    visible={shown}
                    interactive={false}
                    onHandBack={undefined}
                    onClaim={undefined}
                    onFrameSize={setFrame}
                    aria-label={ariaLabel}
                  />
                ) : (
                  <Placeholder state="idle" text={i18nT('appSdk.browserView.waiting_for_frame')} testId={false} />
                )}
                {marks && marks.length > 0 && (
                  <div className="pointer-events-none absolute inset-0" data-testid="app-browser-view-marks" aria-hidden="true">
                    {marks.map((m, i) => (
                      <div
                        key={i}
                        className={m.width !== undefined && m.height !== undefined
                          ? 'absolute rounded-sm border-2 border-accent'
                          : 'absolute size-3 -translate-x-1/2 -translate-y-1/2 rounded-full bg-accent'}
                        style={{ left: m.x, top: m.y, ...(m.width !== undefined && m.height !== undefined ? { width: m.width, height: m.height } : {}) }}
                      >
                        {m.label && (
                          <span className="absolute left-full top-0 ml-1 whitespace-nowrap rounded bg-accent px-1 text-[11px] text-accent-fg">
                            {m.label}
                          </span>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </PictureBox>
          </div>
        </>
      )
    }
    const state = second.error || keepaliveErrorMsg ? 'view_error' : (!key || !turn || !(live || holdLive)) ? 'idle' : turn.state
    return (
      <div
        ref={setRootEl}
        className={`${ROOT_CSS} rounded-md border border-border bg-card ${className ?? ''}`}
        style={ROOT_STYLE}
        data-testid="app-browser-view"
        data-state={state}
      >
        {inner}
      </div>
    )
  }

  // Off the live view, a failed control write (take over, hand back, a hand-back
  // note) is shown on every face; nothing on those faces is unsaved.
  const controlNotice = turn?.controlError
    ? <ErrorNotice variant="inline" message={turn.controlError} askAgent testId="app-browser-view-control-error" />
    : null
  if (!turn || !(live || holdLive)) {
    // A Show the live page the gateway refused, kept here because a closed tab
    // also clears the record's own error (`tab_gone`).
    if (turn && reopenError?.turnId === turn.turnId) {
      return (
        <div className={`${ROOT_CSS} rounded-md border border-border bg-card p-4 ${className ?? ''}`} style={ROOT_STYLE} data-testid="app-browser-view" data-state="reopen_failed">
          <ErrorNotice variant="inline" message={reopenError.message} askAgent testId="app-browser-view-reopen-error" />
        </div>
      )
    }
    // The browser failed (a denied start, a crashed engine): say so, in the
    // gateway's own words when it sent some. Nothing on this surface is unsaved.
    if (turn && turn.state === 'error') {
      return (
        <div className={`${ROOT_CSS} rounded-md border border-border bg-card p-4 ${className ?? ''}`} style={ROOT_STYLE} data-testid="app-browser-view" data-state="error">
          <ErrorNotice variant="inline" message={turn.detail || i18nT('appSdk.browserView.browser_error')} askAgent testId="app-browser-view-error" />
          {controlNotice}
        </div>
      )
    }
    // The Bot's turn is over but its tab is still open: one click streams it again
    // (the chat card's "Open live", the same owner route).
    if (turn && !tabId && turn.tab === 'open' && browserLiveStore.isCurrentTurn(slot, turn.turnId)) {
      return (
        <div ref={setRootEl} className={`${ROOT_CSS} grid place-items-center gap-3 rounded-md border border-border bg-card p-6 text-center text-[13px] text-muted ${className ?? ''}`} style={ROOT_STYLE} data-testid="app-browser-view" data-state="done">
          {controlNotice}
          <span>{i18nT('appSdk.browserView.turn_over')}</span>
          <Btn primary onClick={() => { void reopen(turn.turnId) }} data-testid="app-browser-view-show-live">
            {i18nT('appSdk.browserView.show_live')}
          </Btn>
        </div>
      )
    }
    if (controlNotice) {
      // A failed write after the tab closed (a hand-back note that did not go out)
      // still says so, whatever the tab and the browser now show.
      return (
        <div className={`${ROOT_CSS} grid gap-3 rounded-md border border-border bg-card p-4 text-[13px] text-muted ${className ?? ''}`} style={ROOT_STYLE} data-testid="app-browser-view" data-state={turn?.state ?? 'idle'}>
          {controlNotice}
        </div>
      )
    }
    return <Placeholder state="idle" text={i18nT('appSdk.browserView.no_page')} className={className} />
  }

  const host = hostOf(url)
  const ratio = frame && frame.w > 0 && frame.h > 0 ? frame.w / frame.h : 16 / 10
  const canInteract = interactive && inControl

  return (
    <div
      className={`${ROOT_CSS} ${className ?? ''}`}
      style={ROOT_STYLE}
      ref={setRootEl}
      data-testid="app-browser-view"
      data-state={turn.state}
      role="region"
      aria-label={ariaLabel}
    >
      <div className="flex items-center gap-2 px-2 py-1.5 text-[13px]">
        <span className="min-w-0 flex-1 truncate">
          <span className="font-medium text-text-strong">{host}</span>
          {title && <span className="text-muted"> · {sanitizeLlmOutput(title).slice(0, 120)}</span>}
        </span>
        {/* While held over a fold the turn is over: a claim would be refused. */}
        {interactive && live && (inControl ? (
          <Btn primary onClick={() => release()} data-testid="app-browser-view-hand-back">
            {i18nT('appSdk.browserView.hand_back')}
          </Btn>
        ) : (
          <Btn primary ref={takeOverRef} onClick={claim} data-testid="app-browser-view-take-over">
            {i18nT('appSdk.browserView.take_over')}
          </Btn>
        ))}
      </div>
      {turn.controlError && (inControl ? (
        // No hand-off: the person holds the page and the hand-back bar below may
        // hold their unsent note; opening the chat would unmount both.
        <ErrorNotice variant="inline" message={turn.controlError} testId="app-browser-view-control-error" />
      ) : (
        <ErrorNotice variant="inline" message={turn.controlError} askAgent testId="app-browser-view-control-error" />
      ))}
      <div className="flex-1 min-h-0 flex">
        <PictureBox ratio={ratio} testId="app-browser-view-picture">
          <div ref={boxRef} className="absolute inset-0">
            {turn.hasFrame ? (
              <BrowserLiveCardCanvas
                ref={canvasRef}
                sessionKey={key ?? slot}
                turnId={turn.turnId}
                visible={shown}
                interactive={canInteract}
                onHandBack={() => release()}
                onClaim={interactive && live && !inControl ? claim : undefined}
                onFrameSize={setFrame}
                aria-label={ariaLabel}
              />
            ) : (
              <div className="absolute inset-0 grid place-items-center text-[13px] text-muted" role="status">
                {i18nT('appSdk.browserView.waiting_for_frame')}
              </div>
            )}
            {marks && marks.length > 0 && (
              <div className="pointer-events-none absolute inset-0" data-testid="app-browser-view-marks" aria-hidden="true">
                {marks.map((m, i) => (
                  <div
                    key={i}
                    className={m.width !== undefined && m.height !== undefined
                      ? 'absolute rounded-sm border-2 border-accent'
                      : 'absolute size-3 -translate-x-1/2 -translate-y-1/2 rounded-full bg-accent'}
                    style={{ left: m.x, top: m.y, ...(m.width !== undefined && m.height !== undefined ? { width: m.width, height: m.height } : {}) }}
                  >
                    {m.label && (
                      <span className="absolute left-full top-0 ml-1 whitespace-nowrap rounded bg-accent px-1 text-[11px] text-accent-fg">
                        {m.label}
                      </span>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        </PictureBox>
      </div>
      {!inControl && turn.steps.length > 0 && <BrowserViewActions steps={turn.steps} />}
      {inControl && interactive && (
        <BrowserLiveHandbackBar key={turn.turnId} sessionKey={slot} turnId={turn.turnId} offered={turn.handbackOptions} onHandBack={release} />
      )}
    </div>
  )
}
