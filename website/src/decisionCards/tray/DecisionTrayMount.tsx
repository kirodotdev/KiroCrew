/**
 * Where the decision tray mounts: over the page, at the bottom of the window, on every page.
 *
 * Nothing loads while the `decision_cards` Feature Preview is off, so the tray's chunk
 * (its motion and its data read) costs nothing then and the page is as it is on main.
 * A tray that fails to render takes nothing else down with it, and says so.
 */
import { Suspense, lazy } from 'react'
import { useTranslation } from 'react-i18next'
import ErrorBoundary from '../../components/ErrorBoundary'
import ErrorNotice from '../../components/ErrorNotice'
import { usePreviewFlag } from '../../hooks/usePreviewFlag'
import { PREVIEW_DECISION_CARDS } from '../../utils/previewFlags'

const DecisionTray = lazy(() => import('./DecisionTray'))

function TrayFailed() {
  const { t } = useTranslation()
  return (
    // It takes no room from the page, as the tray does not. It stands under the top bar, clear of the input box.
    <div className="fixed left-safe right-safe top-safe-offset-[52px] z-[64] px-4 flex justify-center pointer-events-none">
      <div className="pointer-events-auto rounded-lg border border-border bg-bg-elevated px-3 py-2">
        {/* No hand-off: what the page above the tray holds (a chat draft, a form) is unsaved local state. */}
        <ErrorNotice message={t('decisionCards.tray_failed')} variant="inline" />
      </div>
    </div>
  )
}

export default function DecisionTrayMount() {
  const on = usePreviewFlag(PREVIEW_DECISION_CARDS)
  if (!on) return null
  return (
    <ErrorBoundary scope="decision-tray" fallback={<TrayFailed />}>
      <Suspense fallback={null}><DecisionTray /></Suspense>
    </ErrorBoundary>
  )
}
