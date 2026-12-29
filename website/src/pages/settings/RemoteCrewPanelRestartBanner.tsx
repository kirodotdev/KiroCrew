/**
 * Remote Crew's "on, but not active yet" banner. Remote crew management takes
 * effect at the next gateway start, so the banner offers that restart in place:
 * the same `POST /api/restart` and two-step button Settings → About uses, which
 * runs on every install, the desktop app's embedded gateway included. That
 * restart reloads the page on reconnect, as Settings → About's does; after one
 * from a terminal, the reconnect re-reads the crew list and the banner leaves
 * once it reads active.
 *
 * The status region (and the id Connect's `aria-describedby` names) holds the
 * sentence only, so neither announces the button's label as it changes.
 */
import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { AlertTriangle } from 'lucide-react'
import { api, ApiError } from '../../api/client'
import ErrorNotice from '../../components/ErrorNotice'
import { i18nT } from '../../i18n/t'
import { RestartGatewayButton } from './AboutPanelUpdateFlow'
import { RestartToActivateText } from './InstancesPanel'
import { CREW_NEEDS_RESTART_BANNER_ID } from './RemoteCrewPanelCrewRow'
import { WorkConfirmDeclined } from '../../utils/workInFlight'
import { useRestartRefusal } from '../../hooks/useRestartRefusal'
import { useAppSelector } from '../../store'

export function RemoteCrewRestartBanner() {
  const [restarting, setRestarting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // The restart reloads the page, which empties every crew form the store holds.
  // An add link alone is not counted; an add form on screen copies it into `add`.
  const hasCrewDraft = useAppSelector(s =>
    !!(s.instances.crewForms?.add || s.instances.crewForms?.edit || s.instances.crewForms?.launch))
  const restartRefusal = useRestartRefusal(detail => {
    setRestarting(false)
    setError(detail || i18nT('pages.settings.aboutPanel.restart_failed'))
  })
  const restart = useMutation({
    mutationFn: () => api.restartGateway(),
    onMutate: () => { setError(null); restartRefusal.begin() },
    onSuccess: () => setRestarting(true),
    // The gateway answers before it restarts, so only its 200 is an accepted
    // restart: any rejection, a request that never arrived included, is a failure.
    onError: (e: unknown) => {
      restartRefusal.end()
      // Declining the "work is running" confirmation is a quiet cancel.
      if (e instanceof WorkConfirmDeclined) return
      setError(e instanceof ApiError && e.message ? e.message : i18nT('pages.settings.aboutPanel.restart_failed'))
    },
  })
  return (
    <div className="px-3 py-2 mb-3 text-[13px] rounded-md bg-warn/10 text-warn-text border border-warn/30">
      <div id={CREW_NEEDS_RESTART_BANNER_ID} role="status" className="flex items-start gap-2">
        <AlertTriangle size={14} className="lucide-inline mt-0.5 shrink-0" />
        <RestartToActivateText />
      </div>
      {/* Filled, with the strong edge: the plain edge vanishes on the tint. */}
      <div className="mt-2">
        <RestartGatewayButton
          className="border-border-strong bg-bg-elevated"
          pending={restart.isPending}
          restarting={restarting}
          onConfirm={() => restart.mutate()}
          testId="remote-crew-restart-gateway"
          armedNote={hasCrewDraft ? i18nT('pages.settings.remoteCrewPanel.restart_clears_draft') : undefined}
        />
      </div>
      {/* The agent hand-off keeps the crew drafts: the store outlives an in-app
          navigation. The Restart above reloads and clears them; its armed step says so. */}
      {error && <ErrorNotice message={error} variant="inline" askAgent className="mt-2" testId="remote-crew-restart-failed" />}
    </div>
  )
}
