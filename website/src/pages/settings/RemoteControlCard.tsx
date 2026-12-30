/**
 * Personal Remote Control: whether it is on, and one-click off.
 *
 * Renders nothing unless config asks for Remote Control or a relay is running, so a
 * Crew that never turned it on shows no card. On a build that locks the tunnel it
 * says the build manages Remote Control instead of asking for a restart that would
 * never connect. "Turn off" writes an explicit
 * `false`, so Remote Control stays off across a restart; turning it back on is the
 * terminal command. Turning it on connects only at the next start, so while this
 * gateway runs no relay client, or config names changed lease settings that pass
 * the relay's settings check while its relay runs but is not connected, or after a
 * start its lease settings refused (`restart_needed`), the owner on this machine is
 * offered the restart and its command. A relay that stopped says why, as the Tunnel
 * tile does (`stop_reason`), until a changed lease setting waits for the restart.
 *
 * A teammate reads the same status about this Crew but gets no Turn off: turning it
 * back on takes the host machine, so the switch is the machine owner's. For the same
 * reason the owner gets no Turn off on a page opened through the Kiro relay
 * (`relayed`); the server refuses that off too.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Trans } from 'react-i18next'
import { api, type RemoteControlState } from '../../api/client'
import { REMOTE_CONTROL_QUERY_KEY } from '../../api/client/remoteAccess'
import { ApiError } from '../../api/apiError'
import ErrorBoundary from '../../components/ErrorBoundary'
import ErrorNotice from '../../components/ErrorNotice'
import { SettingsCard, SettingsSection } from '../../components/settings'
import { CopyCommandButton } from '../../components/settingRef/CopyCommandButton'
import StatusNotice from '../../components/StatusNotice'
import { getRemoteControlNotice } from '../../components/remoteControlNotice'
import { Btn } from '../../components/ui'
import { useViewerIsNotOwner } from '../../hooks/sharedCrew/useSharedCrew'
import { useRestartRefusal } from '../../hooks/useRestartRefusal'
import { i18nT } from '../../i18n/t'
import { useAppSelector } from '../../store'
import { WorkConfirmDeclined } from '../../utils/workInFlight'
import { RestartGatewayButton } from './AboutPanelUpdateFlow'

export { REMOTE_CONTROL_QUERY_KEY }
const TURN_ON_COMMAND = 'kirocrew remote-control on'
const RESTART_COMMAND = 'kirocrew restart'

/** A command, verbatim and never translated, with a copy button, for the catalog's `<command/>` slot. */
function Command({ text }: { text: string }) {
  return (
    <span className="inline-flex items-center gap-1 align-middle">
      <code className="text-text">{text}</code>
      <CopyCommandButton text={text} />
    </span>
  )
}

export function RemoteControlCard() {
  const queryClient = useQueryClient()
  const [turnedOff, setTurnedOff] = useState(false)
  const { notOwner } = useViewerIsNotOwner()
  const { data, error: loadError } = useQuery<RemoteControlState>({
    queryKey: REMOTE_CONTROL_QUERY_KEY,
    queryFn: () => api.remoteControl(),
    refetchInterval: 15_000,
  })
  const off = useMutation({
    mutationFn: () => api.turnOffRemoteControl(),
    onSuccess: async (next) => {
      // A poll still in flight read the setting before the off landed; cancel it so
      // its late answer cannot overwrite this one.
      await queryClient.cancelQueries({ queryKey: REMOTE_CONTROL_QUERY_KEY })
      queryClient.setQueryData(REMOTE_CONTROL_QUERY_KEY, next)
      setTurnedOff(true)
    },
  })
  const [restarting, setRestarting] = useState(false)
  const [restartError, setRestartError] = useState<string | null>(null)
  // The restart reloads the page, which empties the crew forms the Remote Crew panel
  // above this card holds in the store; its armed step says so, as the panel's own does.
  const hasCrewDraft = useAppSelector(s =>
    !!(s.instances.crewForms?.add || s.instances.crewForms?.edit || s.instances.crewForms?.launch))
  const failRestart = (detail?: string) =>
    setRestartError(detail || i18nT('pages.settings.aboutPanel.restart_failed'))
  const restartRefusal = useRestartRefusal(detail => {
    setRestarting(false)
    failRestart(detail)
  })
  // The same restart Settings → About runs; the page reloads once the gateway is back.
  const restart = useMutation({
    mutationFn: () => api.restartGateway(),
    onMutate: () => { setRestartError(null); restartRefusal.begin() },
    onSuccess: () => setRestarting(true),
    onError: (e: unknown) => {
      restartRefusal.end()
      // Declining the "work is running" confirmation is a quiet cancel.
      if (!(e instanceof WorkConfirmDeclined)) failRestart(e instanceof ApiError ? e.message : undefined)
    },
  })

  // A non-owner is refused by design (the route is owner-only), so that 403 is not a
  // failure to show. Any other read failure is, even while an earlier read is still
  // cached: that cached status may be stale, and hiding the error would hide that.
  const readFailed =
    Boolean(loadError) && !(loadError instanceof ApiError && loadError.status === 403)
  // No hand-off: the Remote Crew panel above this card can hold an unsaved add-crew
  // form, and opening a chat would unmount it.
  const readError = readFailed ? (
    <ErrorNotice
      title={i18nT('pages.settings.remoteControlCard.load_failed')}
      message={loadError instanceof Error ? loadError.message : String(loadError)}
    />
  ) : null

  const shown = data?.requested || data?.running
  // Read-only here: a teammate, or the owner on a page the relay delivered.
  const relayed = Boolean(data?.relayed)
  const canTurnOff = !notOwner && !relayed
  // An edition with its own tunnel never runs the relay. Its own notice, when it
  // registered one, is the card's body; without one the card reads as locked.
  const editionTunnel = Boolean(data?.edition_tunnel)
  const editionNotice = editionTunnel ? getRemoteControlNotice() : null
  const managed = Boolean(data?.locked) || editionTunnel
  if (data && editionNotice) {
    const Notice = editionNotice.component
    return (
      <SettingsSection title={i18nT('pages.settings.remoteControlCard.title')}>
        <SettingsCard>
          <div className="space-y-3" data-testid="remote-control-card" data-setting-id="instances.remote-control">
            {readError}
            {/* A throwing notice leaves the card as with no notice: the locked line. */}
            <ErrorBoundary
              scope={`remote-control-notice:${editionNotice.id}`}
              fallback={
                <p className="m-0 text-[13px]" role="status">
                  {i18nT('pages.settings.remoteControlCard.locked')}
                </p>
              }
            >
              <Notice />
            </ErrorBoundary>
          </div>
        </SettingsCard>
      </SettingsSection>
    )
  }
  if (!data || (!shown && !turnedOff)) {
    if (!readError) return null
    return (
      <SettingsSection title={i18nT('pages.settings.remoteControlCard.title')}>
        {readError}
      </SettingsSection>
    )
  }
  // Only a restart connects it: offered where Turn off is, to the owner on this machine.
  // Never where the build manages it: no restart starts the relay there.
  const restartHere = canTurnOff && !managed && Boolean(data.restart_needed) && !data.connecting
  return (
    <SettingsSection title={i18nT('pages.settings.remoteControlCard.title')}>
      <SettingsCard>
        <div className="space-y-3" data-testid="remote-control-card" data-setting-id="instances.remote-control">
          {readError}
          {/* This build ignores the setting, so a restart would never connect. */}
          {shown && managed && (
            <p className="m-0 text-[13px]" role="status">
              {i18nT('pages.settings.remoteControlCard.locked')}
            </p>
          )}
          {shown && !managed && data.running && (
            <p className="m-0 text-[13px]">
              {notOwner
                ? i18nT('pages.settings.remoteControlCard.on_teammate')
                : i18nT('pages.settings.remoteControlCard.on')}
            </p>
          )}
          {/* The relay's id for this endpoint: a relay admin maps a Slack channel to it. */}
          {/* Hidden on any failed read, a 403 included: the cached id may be stale. */}
          {shown && !managed && data.running && data.endpoint_id && !loadError && (
            <p className="m-0 text-[13px]" data-testid="remote-control-endpoint-id">
              {i18nT('pages.settings.remoteControlCard.endpoint_id')}{' '}
              {/* Wraps the id inside the card on a narrow screen; the button keeps its size. */}
              <span className="inline-flex max-w-full items-center gap-1 align-middle">
                <code className="min-w-0 break-all text-text">{data.endpoint_id}</code>
                <CopyCommandButton
                  text={data.endpoint_id}
                  label={i18nT('pages.settings.remoteControlCard.copy_endpoint_id')}
                />
              </span>
            </p>
          )}
          {shown && !managed && !data.running && !data.problem && (
            <p className="m-0 text-[13px]" role="status">
              {/* A personal Crew on only by default that cannot host yet: one plain
                  line, not the restart and sign-in hints of a Crew someone turned on. */}
              {data.cannot_host_yet ? (
                i18nT('pages.settings.remoteControlCard.cannot_host_yet')
              ) : data.connecting ? (
                i18nT('pages.settings.remoteControlCard.connecting')
              ) : restartHere ? (
                <Trans
                  i18nKey="pages.settings.remoteControlCard.restart_needed"
                  components={{ command: <Command text={RESTART_COMMAND} /> }}
                />
              ) : (
                i18nT('pages.settings.remoteControlCard.not_connected')
              )}
            </p>
          )}
          {/* Outside the status line, so it does not announce the button's label. */}
          {restartHere && (
            <div>
              <RestartGatewayButton
                pending={restart.isPending}
                restarting={restarting}
                onConfirm={() => restart.mutate()}
                testId="remote-control-restart-gateway"
                label={i18nT('components.remoteUpdate.restart_now')}
                armedNote={hasCrewDraft ? i18nT('pages.settings.remoteCrewPanel.restart_clears_draft') : undefined}
              />
              {/* No hand-off: same reason as the read failure above. */}
              {restartError && <ErrorNotice message={restartError} variant="inline" className="mt-2" />}
            </div>
          )}
          {/* Why config keeps the relay from starting (a restart would not help), or
              why the relay stopped, until a changed lease setting waits for the restart.
              No hand-off: same reason as the read failure above. */}
          {shown && !managed && !data.running && (
            <ErrorNotice message={data.problem || (data.restart_needed ? undefined : data.stop_reason)} />
          )}
          {!shown && (
            <p className="m-0 text-[13px]" role="status">
              {/* Locked: `remote-control on` is refused here, so no turn-on hint. */}
              {managed ? (
                i18nT('pages.settings.remoteControlCard.off_saved_locked')
              ) : (
                <Trans
                  i18nKey="pages.settings.remoteControlCard.off_saved_turn_on_hint"
                  components={{ command: <Command text={TURN_ON_COMMAND} /> }}
                />
              )}
            </p>
          )}
          {/* No hand-off: same reason as the read failure above. */}
          {off.isError && (
            <ErrorNotice
              title={i18nT('pages.settings.remoteControlCard.turn_off_failed')}
              message={off.error instanceof Error ? off.error.message : String(off.error)}
            />
          )}
          {shown && notOwner && (
            <StatusNotice
              tone="info"
              testId="remote-control-owner-only"
              message={i18nT('pages.settings.remoteControlCard.owner_only')}
            />
          )}
          {shown && !notOwner && relayed && (
            <StatusNotice
              tone="info"
              testId="remote-control-local-only"
              message={i18nT('pages.settings.remoteControlCard.local_only')}
            />
          )}
          {shown && canTurnOff && (
            <Btn onClick={() => off.mutate()} disabled={off.isPending}>
              {off.isPending
                ? i18nT('pages.settings.remoteControlCard.turning_off')
                : i18nT('pages.settings.remoteControlCard.turn_off')}
            </Btn>
          )}
          {/* Says what the click costs: open relayed connections close, and undoing it
              needs the terminal (guard.stop_after_drain drains, then stops the relay). */}
          {/* Locked: `remote-control on` is refused here, so no turn-on hint. */}
          {shown && !managed && canTurnOff && (
            <p className="m-0 text-[12px] text-muted" data-testid="remote-control-off-effect">
              {data.running && (
                <>{i18nT('pages.settings.remoteControlCard.turn_off_disconnects')} </>
              )}
              <Trans
                i18nKey="pages.settings.remoteControlCard.turn_off_needs_terminal"
                components={{ command: <Command text={TURN_ON_COMMAND} /> }}
              />
            </p>
          )}
        </div>
      </SettingsCard>
    </SettingsSection>
  )
}
