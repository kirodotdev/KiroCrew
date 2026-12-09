import { useCallback, useEffect, useState } from 'react'
import { api } from '../../api/client'
import ErrorNotice from '../../components/ErrorNotice'
import { i18nT } from '../../i18n/t'
import { reportForError, type ErrorReport } from '../../utils/errorReport'
import { WorkConfirmDeclined } from '../../utils/workInFlight'
import { RestartGatewayButton } from './AboutPanelUpdateFlow'

/**
 * Settings → About's Restart gateway in the desktop app.
 *
 * The app restarts the gateway it runs (stop, respawn, reconnect) instead of
 * this page calling `POST /api/restart`: that endpoint replaces the process in
 * place, which the app's supervisor cannot follow (see
 * electron/runtime/gateway/user-restart.js). So the control is shown only where
 * the app says its restart works: the main window, connected to a gateway this
 * app started. A remote crew, an adopted gateway and a browser tab never see it.
 *
 * `available` is read by the panel too: where it is true, the gateway-side
 * restart controls stand down so the card shows one.
 *
 * Before the app stops the gateway, the gateway is asked what that would cut
 * (`api.confirmRestartIfWorkRunning`), so running work gets the same "Work is
 * still running" question and "Restart anyway" as every other restart control.
 */
export function useDesktopGatewayRestart() {
  const [available, setAvailable] = useState(false)
  const [pending, setPending] = useState(false)
  const [restarting, setRestarting] = useState(false)
  const [error, setError] = useState('')
  // Set only when the gateway's own work-running read failed, not the app's restart.
  const [errorReport, setErrorReport] = useState<ErrorReport>()

  useEffect(() => {
    const bridge = window.gatewayRestartAPI
    if (!bridge) return
    let live = true
    bridge.available().then(
      ok => { if (live) setAvailable(ok === true) },
      () => { if (live) setAvailable(false) },
    )
    return () => { live = false }
  }, [])

  const restart = useCallback(async () => {
    const bridge = window.gatewayRestartAPI
    if (!bridge) return
    setPending(true)
    setError('')
    setErrorReport(undefined)
    let asked = false
    try {
      await api.confirmRestartIfWorkRunning()
      asked = true
      // "restarting" replaces this page with the app's splash, so the button
      // stays busy until the page goes.
      if ((await bridge.restart()) === 'restarting') {
        setRestarting(true)
        return
      }
      setError(i18nT('pages.settings.aboutPanel.desktop_restart_unavailable'))
    } catch (err) {
      // Declining the "work is running" question is a quiet cancel.
      if (err instanceof WorkConfirmDeclined) return
      if (!asked) setErrorReport(reportForError(err))
      setError(i18nT('pages.settings.aboutPanel.desktop_restart_unavailable'))
    } finally {
      setPending(false)
    }
  }, [])

  return { available, pending, restarting, error, errorReport, restart }
}

export function DesktopGatewayRestartRow({ state }: { state: ReturnType<typeof useDesktopGatewayRestart> }) {
  const { available, pending, restarting, error, errorReport, restart } = state
  if (!available) return null
  return (
    <>
      {/* The button names the action, so it stands alone at the row's start.
          A restart stops replies in progress, so that cost stays visible
          under the button. The line is already short, so no info button. */}
      <div className="mt-2.5 pt-2.5 border-t border-border"
        data-testid="desktop-gateway-restart-row">
        <div className="shrink-0">
          <RestartGatewayButton
            pending={pending}
            restarting={restarting}
            onConfirm={() => { void restart() }}
            testId="gateway-restart-desktop"
          />
        </div>
        <p className="mt-1 text-[12px] text-muted" data-testid="desktop-gateway-restart-row-note">
          {i18nT('pages.settings.aboutPanel.desktop_restart_row_note')}
        </p>
      </div>
      {/* askAgent on, as on the browser row: nothing on this card is a draft. */}
      <ErrorNotice message={error} report={errorReport} askAgent testId="desktop-gateway-restart-error" />
    </>
  )
}
