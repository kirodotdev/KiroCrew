/**
 * SessionControlHost and the app SDK it provides, loaded with the first session
 * control a person opens instead of with the dashboard.
 *
 * While the chunk loads, the popover stands where the control will open, with
 * the line SessionControlHost shows while the control's own bundle loads, so
 * the press answers at once and the popover does not move when it arrives. A
 * failed load shows its notice in that same popover: in the composer row it sat
 * under the transcript, which took its Try Again clicks.
 */
import { useEffect, useRef, type ReactNode } from 'react'
import type { SessionControlHostProps } from './SessionControlHost'
import { lazyRetry } from './lazyRetry'
import { OverlayPortal, useLocalCrewHidden } from './overlayRoot'
import { useDocumentImeLatch } from '../hooks/useImeGuard'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import { i18nT } from '../i18n/t'
import { anchoredPopupBox } from '../lib/pickerMenu'

// A chunk that fails to load shows its notice in the popover, with Try Again.
const LoadedSessionControlHost = lazyRetry(() => import('./SessionControlHost'), {
  layout: 'inline',
  title: () => i18nT('components.appHost.failed_to_load'),
  scope: 'session-control',
})

/**
 * The popover's frame at SessionControlHost's own place: the loading line, then
 * the failure notice if the chunk fails. Empty, and so hidden, once the host has
 * loaded: it draws its own popover.
 */
function SessionControlFrame({ anchorRect, openBelow = false, children }: { anchorRect: DOMRect; openBelow?: boolean; children: ReactNode }) {
  // The same placement SessionControlHost computes: above the trigger (below it
  // when `openBelow`), clamped into the viewport.
  const width = Math.max(0, Math.min(340, window.innerWidth - 16))
  const left = Math.max(8, Math.min(anchorRect.left, window.innerWidth - width - 8))
  const vertical = anchoredPopupBox(anchorRect, openBelow, 6)
  return (
    <OverlayPortal>
      <div
        data-testid="session-control-frame"
        className={`fixed z-[9999] animate-slide-up rounded-lg bg-bg-elevated border border-border shadow-lg ${openBelow ? 'overflow-x-hidden overflow-y-auto' : 'overflow-hidden'} p-2 empty:hidden`}
        style={{ ...vertical, left, width }}
      >
        {children}
      </div>
    </OverlayPortal>
  )
}

const FRAME_SELECTOR = '[data-testid="session-control-frame"]'

/**
 * While the frame stands in for the host (loading, or the load failed), it
 * closes as the host's popover does: on Escape through the page-wide stack and
 * on a press outside it. A failed load moves focus to Try Again, so a keyboard
 * user does not tab past the page to reach it. Unmounted once the host loads,
 * which then owns both.
 */
function FrameDismiss({ onClose, focusRetry = false }: { onClose: () => void; focusRetry?: boolean }) {
  const ime = useDocumentImeLatch()
  const marker = useRef<HTMLSpanElement>(null)
  useEscapeLayer(true, e => {
    if (!ime.claimKey(e)) return 'yield'
    onClose()
    return 'take'
  }, ESCAPE_PRIORITY.menu)
  // Not while its Crew is hidden behind a remote one: those presses are the front Crew's.
  const crewHidden = useLocalCrewHidden()
  useEffect(() => {
    if (crewHidden) return
    const onDown = (e: MouseEvent) => {
      const target = e.target as HTMLElement | null
      // The chip toggles the popover itself; mousedown runs before its click.
      if (target?.closest?.('[data-session-control-chip]') || target?.closest?.(FRAME_SELECTOR)) return
      onClose()
    }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [onClose, crewHidden])
  useEffect(() => {
    if (focusRetry) marker.current?.closest(FRAME_SELECTOR)?.querySelector<HTMLButtonElement>('button')?.focus()
  }, [focusRetry])
  return <span ref={marker} hidden />
}

export default function LazySessionControlHost(props: SessionControlHostProps) {
  const loading = (
    <div role="status" data-testid="session-control-loading" className="p-1 text-[11px] text-muted">
      {i18nT('components.sessionControlHost.loading', { label: props.control.label })}
      <FrameDismiss onClose={props.onClose} />
    </div>
  )
  // No anchor, no popover: SessionControlHost draws nothing either.
  if (!props.anchorRect) return <LoadedSessionControlHost {...props} />
  return <SessionControlFrame anchorRect={props.anchorRect} openBelow={props.openBelow}><LoadedSessionControlHost {...props} loading={loading} keepOnFailure={<FrameDismiss onClose={props.onClose} focusRetry />} /></SessionControlFrame>
}
