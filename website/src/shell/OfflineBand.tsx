import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import { OverlayPortal } from '../components/overlayRoot'
import ErrorNotice from '../components/ErrorNotice'
import { i18nT } from '../i18n/t'
import { useLanguageGeneration } from '../i18n/useLanguageGeneration'
import type { OfflineCause } from '../store/dashboardSlice'
import { gatewayRestartPendingMs, gatewayRestartRequestedAt } from '../lib/gatewayRestart'
import { isLoopbackHost } from '../lib/loopbackHost'
import { isLinuxFramelessElectron, isWinElectron, LINUX_CAPTION_RESERVE_PX, TRAFFIC_LIGHT_INSET_PX } from '../lib/electron'
import { registerOfflineBand } from '../utils/errorReport'
import { offlineReason } from '../utils/offlineReason'

/** How long the gateway must stay unreachable from this machine's own dashboard
 *  before the band names the command that starts it. */
export const START_HINT_AFTER_MS = 60_000
/** The longest the band says "Restarting the gateway…" after this tab asked for
 *  a restart. A restart re-execs in seconds; one that has not come back by then
 *  is an outage, and the band says so. */
export const RESTART_SHOWN_MS = 60_000
/** How long the screen-reader region keeps "Back online." after the return. */
export const BACK_ONLINE_MS = 3_000

/**
 * The one place the dashboard says the gateway cannot be reached (#34355).
 *
 * A band at the top of the content area, at every width and on every origin.
 * The page under it stays as it was, with its last data; its write controls
 * are dimmed by `utils/offline`, and no panel adds an error of its own for the
 * same outage: while this band is drawn every `ErrorNotice` but its own draws
 * nothing, and so does a Retry a host wraps in `OnlineOnly`.
 *
 * It says one line: the gateway cannot be reached, or that the restart this
 * tab asked for is running, or a relay's own cause. The health probe keeps
 * trying every 3 s by itself, so the band has no countdown and no button. On
 * this machine's own dashboard, after a minute, it names the command that
 * starts the gateway, as selectable text.
 *
 * Leaving: it goes away by itself when the gateway answers, and cannot be closed
 * before, because it is the only sign the page shows old data. There is at most
 * one. Its leaving is the sign the gateway is back.
 *
 * Screen readers: one polite region speaks the drop once and the return once.
 * On a desktop that is the top bar's connection status; on a phone, which draws
 * no connection dot, it is the band's own (`announce`).
 */
export function OfflineBand({ offline, connected, cause, relayCrewWindow, announce, topPx = 0, macInset = false }: {
  /** Down and not still opening its first socket, and sign-in is not the cause. */
  offline: boolean
  /** The socket is up: only this ends an outage with a spoken "Back online.", not
   *  the session-expired banner taking over while still disconnected. */
  connected: boolean
  cause: OfflineCause | null
  relayCrewWindow: boolean
  /** Speak the change: on a phone, where the top bar draws no connection dot. */
  announce: boolean
  /** CSS px the shell keeps clear at the window's top (macOS full screen's menu bar). */
  topPx?: number
  /** The macOS traffic lights sit at the window's top-left. */
  macInset?: boolean
}) {
  useLanguageGeneration()
  const [now, setNow] = useState(() => Date.now())
  const [since, setSince] = useState<number | null>(() => (offline ? Date.now() : null))
  const [backUntil, setBackUntil] = useState<number | null>(null)
  const wasOffline = useRef(offline)

  useEffect(() => {
    if (offline && !wasOffline.current) {
      // The clock only ticks while something counts, so it is stale at a drop.
      setNow(Date.now())
      setSince(Date.now())
      setBackUntil(null)
    } else if (!offline && wasOffline.current) {
      setSince(null)
      if (connected) setBackUntil(Date.now() + BACK_ONLINE_MS)
    }
    wasOffline.current = offline
  }, [offline]) // eslint-disable-line react-hooks/exhaustive-deps -- `connected` is read at the transition only

  // A clock only while something is timed: the restart line, the start hint, or
  // the spoken "Back online."
  const ticking = offline || backUntil !== null
  useEffect(() => {
    if (!ticking) return
    const id = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(id)
  }, [ticking])
  useEffect(() => {
    if (backUntil !== null && now >= backUntil) setBackUntil(null)
  }, [now, backUntil])

  const restartedAt = gatewayRestartRequestedAt()
  // The first render of a drop runs before the effect above restarts the clock.
  const nowMs = offline && !wasOffline.current ? Date.now() : now
  // Bounded here, not by the 15 min restart latch (`lib/gatewayRestart`).
  const restartPending = offline && gatewayRestartPendingMs(nowMs) > 0 && restartedAt !== null && nowMs - restartedAt < RESTART_SHOWN_MS
  // A relay's own cause (session ended, refused, Remote Control off) keeps its
  // words; a plain drop says the gateway cannot be reached.
  const title = cause !== null
    ? offlineReason(cause, relayCrewWindow)
    : restartPending
      ? i18nT('app.offline_band_restarting')
      : relayCrewWindow
        ? i18nT('app.relay_crew_reconnecting')
        : i18nT('app.offline_band_title')

  // Who can fix it is the one thing the person cannot infer.
  const detail = offline && cause === 'remote_off' ? i18nT('app.relay_remote_control_off_detail') : ''
  const showStart = offline && !restartPending && cause === null && !relayCrewWindow
    && since !== null && nowMs - since >= START_HINT_AFTER_MS && isLoopbackHost(window.location.hostname)

  const spoken = offline ? title : backUntil !== null ? i18nT('app.offline_band_back_online') : ''

  return (
    <>
      {/* Mounted for the page's life, so it speaks the change it gets. */}
      {announce && <div role="status" className="sr-only" data-testid="offline-band-live">{spoken}</div>}
      {/* Mounted outside the local pane (App), so the portal resolves to <body>
          and the strip stays on screen over a remote instance too. */}
      {offline && (
        <OverlayPortal>
        <TopStrip topPx={topPx} macInset={macInset}>
          <DrawnBand>
            {/* The band's words are a notice like every other one; the outage
                hides only failures a gateway call recorded, so this one stays.
                A refused or ended session is an error; a plain drop or a
                restart is a warning. The band's live region is `announce`
                above, so this one has no role. */}
            <ErrorNotice
              variant="inline"
              impact={cause === 'refused' || cause === 'session_ended' ? 'blocking' : 'partial'}
              message={title}
              announce={false}
              noHandoffReason="The agent the hand-off would open needs the gateway this notice says is unreachable."
              className="flex-wrap gap-x-3 gap-y-1 text-xs"
              messageClassName="font-medium"
              testId="offline-band-notice"
              actions={detail ? <span className="text-muted" data-testid="offline-band-detail">{detail}</span> : undefined}
            />
            {showStart && (
              // The command as text a person can select; no copy button, whose
              // failure would have nowhere to show while the band is up.
              <span className="min-w-0 select-text break-words text-muted" data-testid="offline-band-start">
                {i18nT('app.offline_band_start_hint', { command: 'kirocrew gateway' })}
              </span>
            )}
          </DrawnBand>
        </TopStrip>
        </OverlayPortal>
      )}
    </>
  )
}

/**
 * The strip at the very top of the window that holds the band (#34355). It is portalled to `<body>` and painted above every
 * layer of the page, so nothing can cover it: a dialog, a side sheet, a maximized
 * terminal, a remote instance's pane. Mounted means seen. The shell's frame and
 * the full-height layers with controls at their top start below it, through its
 * height in `--offline-band-h` (0 when no strip shows); `offlineBand.topLayers`
 * keeps that list whole. Clear of the window's own controls: the macOS traffic
 * lights on the left, the Windows and Linux caption buttons on the right, as the
 * instance tab strips are (`InstancesViewport`).
 */
function TopStrip({ topPx, macInset, children }: { topPx: number; macInset: boolean; children: ReactNode }) {
  const innerRef = useRef<HTMLDivElement | null>(null)
  useLayoutEffect(() => {
    const root = document.documentElement
    const el = innerRef.current
    if (!el) return
    const measure = () => root.style.setProperty('--offline-band-h', `${Math.ceil(el.getBoundingClientRect().height)}px`)
    measure()
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure)
    observer?.observe(el)
    return () => { observer?.disconnect(); root.style.removeProperty('--offline-band-h') }
  }, [])
  const style: CSSProperties = {
    top: topPx,
    ...(macInset ? { paddingLeft: TRAFFIC_LIGHT_INSET_PX } : null),
    // Linux's caption buttons are page elements (electron linux-captions.js), so the
    // strip stops short of them rather than painting over them.
    ...(isLinuxFramelessElectron ? { right: LINUX_CAPTION_RESERVE_PX } : null),
    ...(isWinElectron ? { paddingRight: 'var(--mc-win-caption-reserve)' } : null),
  }
  return (
    <div data-testid="offline-top-strip" className="fixed inset-x-0 z-[2147483647] pt-safe px-safe bg-bg-elevated" style={style}>
      <div ref={innerRef}>{children}</div>
    </div>
  )
}

/**
 * The band's own element, and the only place that tells the rest of the page
 * it is drawn. Notices hide on its account (`registerOfflineBand`, read through
 * `isOutageCovered`) exactly while it is mounted. It is mounted only inside the
 * top strip, which nothing can cover, so mounted is seen. Every path that draws
 * no band (online, still connecting, the session-expired banner, the first-run
 * sign-in, a window with no band) mounts no `DrawnBand`, so nothing is hidden on
 * its account.
 */
function DrawnBand({ children }: { children: ReactNode }) {
  useEffect(() => registerOfflineBand(), [])
  return (
    <div
      data-testid="offline-band"
      className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-border bg-bg-elevated px-3 py-1.5 text-xs text-text"
    >
      {children}
    </div>
  )
}
