/**
 * SessionControlHost and the app SDK it provides, loaded with the first session
 * control a person opens instead of with the dashboard.
 *
 * While the chunk loads, the popover stands where the control will open, with
 * the line SessionControlHost shows while the control's own bundle loads, so
 * the press answers at once and the popover does not move when it arrives.
 */
import type { SessionControlHostProps } from './SessionControlHost'
import { lazyRetry } from './lazyRetry'
import { OverlayPortal } from './overlayRoot'
import { i18nT } from '../i18n/t'

// A chunk that fails to load shows its notice in the composer row, with Try Again.
const LoadedSessionControlHost = lazyRetry(() => import('./SessionControlHost'), {
  layout: 'inline',
  title: () => i18nT('components.appHost.failed_to_load'),
  scope: 'session-control',
})

/** The popover's frame at SessionControlHost's own place, holding its loading line. */
function SessionControlLoading({ control, anchorRect }: SessionControlHostProps) {
  if (!anchorRect) return null
  // The same placement SessionControlHost computes: above the trigger, clamped into the viewport.
  const width = Math.max(0, Math.min(340, window.innerWidth - 16))
  const left = Math.max(8, Math.min(anchorRect.left, window.innerWidth - width - 8))
  const bottom = window.innerHeight - anchorRect.top + 6
  return (
    <OverlayPortal>
      <div
        role="status"
        data-testid="session-control-loading"
        className="fixed z-[9999] animate-slide-up rounded-lg bg-bg-elevated border border-border shadow-lg overflow-hidden"
        style={{ bottom, left, width }}
      >
        <div className="p-3 text-[11px] text-muted">
          {i18nT('components.sessionControlHost.loading', { label: control.label })}
        </div>
      </div>
    </OverlayPortal>
  )
}

export default function LazySessionControlHost(props: SessionControlHostProps) {
  return <LoadedSessionControlHost {...props} loading={<SessionControlLoading {...props} />} />
}
