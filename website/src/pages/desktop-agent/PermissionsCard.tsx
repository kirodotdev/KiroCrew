import { useEffect, useRef } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, ExternalLink } from 'lucide-react'
import ErrorNotice from '../../components/ErrorNotice'
import InfoTip from '../../components/InfoTip'
import { Btn } from '../../components/ui'
import { useAppRelaunch } from '../../hooks/useAppRelaunch'
import { i18nT } from '../../i18n/t'
import { GrantAnswerLine, useGrantRequest } from '../settings/ComputerUseSetupStatus'
import { STEP_ACTION_LABEL, grantAnswerFailed, openSystemSettings, type AskableGrant } from '../settings/computerUseSetup'
import {
  GRANT_ROWS,
  GRANT_ROW_HINT,
  GRANT_ROW_LABEL,
  canReadGrantState,
  grantNeedsPerson,
  grantRowView,
  readGrantState,
  type GrantRowView,
} from './permissionGrants'

/** One read of this app's grant readings per window, which every card shares. */
export const GRANT_STATE_QK = ['computer-use-grant-state']

export interface PermissionsCardProps {
  /** Show nothing while no row needs the person (the panel). */
  onlyWhenNeeded?: boolean
  /** A Screen Recording turn-on the host saw that waits for a restart. */
  screenRecordingRestart?: boolean
  /** An Allow put the person in macOS's request or System Settings. */
  onAsked?: () => void
  /** The host's decision on its notices' hand-off. Each host passes it, with a
   *  `No hand-off` comment naming the draft it protects when it is false. */
  handoff?: boolean
  /** The panel's summon count: each summon reads the grants again, since the
   *  reused panel never takes focus the way a window does. */
  summons?: number
  className?: string
}

/**
 * Read the grants again when something may have changed them: the window takes
 * focus, the desktop app reports a change while a guide this window's Allow
 * showed is open, or the panel is summoned. Never on a timer: each read runs
 * the desktop app's local-dashboard gate.
 */
function useGrantRereads(enabled: boolean, summons: number | undefined) {
  const queryClient = useQueryClient()
  const seen = useRef(summons)
  useEffect(() => {
    if (!enabled) return
    // A focus joins a read already out; a reported change starts a new one.
    const onFocus = () => { void queryClient.invalidateQueries({ queryKey: GRANT_STATE_QK }, { cancelRefetch: false }) }
    const onChanged = () => { void queryClient.invalidateQueries({ queryKey: GRANT_STATE_QK }) }
    window.addEventListener('focus', onFocus)
    const off = window.computerUseGrantAPI?.onChanged?.(onChanged)
    return () => {
      window.removeEventListener('focus', onFocus)
      if (typeof off === 'function') off()
    }
  }, [enabled, queryClient])
  useEffect(() => {
    if (seen.current === summons) return
    seen.current = summons
    if (enabled) void queryClient.invalidateQueries({ queryKey: GRANT_STATE_QK }, { cancelRefetch: false })
  }, [enabled, queryClient, summons])
}

/** A grant that is on: the reading's own word, with a check. */
function GrantAllowed({ grant }: { grant: AskableGrant }) {
  return (
    <span className="flex shrink-0 items-center gap-1 text-[12px] text-ok-text" data-testid={`permissions-on-${grant}`}>
      <Check size={13} aria-hidden="true" />
      {/* The grant reading's own word, as the setup status reads it: a bare "On"
          is a lone connector word the catalog checks refuse. */}
      {i18nT('pages.settings.computerUseSetup.perm_granted')}
    </span>
  )
}

function GrantRow({ grant, view, handoff, onAsked }: { grant: AskableGrant; view: GrantRowView; handoff: boolean; onAsked: () => void }) {
  const { asking, answer, ask } = useGrantRequest(grant, onAsked)
  // A grant that waits for a restart: macOS applies it only to an app started
  // after it, so the row quits and reopens this app. A relaunch the app accepted
  // is the app quitting, so the button stays held from then on.
  const relaunch = useAppRelaunch()
  const restarting = relaunch.isPending || relaunch.isSuccess
  const allowLabel = i18nT('desktopAgent.card.allow')
  // An ask the app refused or could not make leaves the pane: its line says to use it.
  const paneOnly = answer !== null && answer !== 'no_click' && grantAnswerFailed(answer)
  return (
    <>
      <div className="flex items-center justify-between gap-2 py-1.5" data-testid={`permissions-row-${grant}`} data-view={view}>
        {/* The macOS name, with what it lets the app do behind the tip, not in the row. */}
        <span className="flex min-w-0 items-center gap-1 text-[13px] text-text">
          <span className="min-w-0">{i18nT(GRANT_ROW_LABEL[grant])}</span>
          <span className="inline-flex shrink-0" data-testid={`permissions-hint-${grant}`}>
            <InfoTip text={i18nT(GRANT_ROW_HINT[grant])} />
          </span>
        </span>
        {view === 'on' ? (
          <GrantAllowed grant={grant} />
        ) : view === 'restart' ? (
          // Allowed already: the restart only lets macOS apply it.
          <span className="flex shrink-0 items-center gap-2">
            <GrantAllowed grant={grant} />
            <Btn onClick={() => relaunch.mutate()} disabled={restarting} busy={restarting} data-testid={`permissions-restart-${grant}`}>
              {i18nT('desktopAgent.permissions.restart_app')}
            </Btn>
          </span>
        ) : paneOnly ? (
          <Btn onClick={() => { openSystemSettings(grant); onAsked() }} data-testid={`permissions-open-${grant}`}>
            {i18nT(STEP_ACTION_LABEL.open_settings)}
            <ExternalLink size={13} aria-hidden="true" />
          </Btn>
        ) : (
          <Btn onClick={ask} disabled={asking} busy={asking} data-testid={`permissions-allow-${grant}`}>
            {allowLabel}
          </Btn>
        )}
      </div>
      {view === 'restart' && (
        <>
          <div className="pb-1 text-[12px] text-muted" data-testid={`permissions-restart-cost-${grant}`}>
            {i18nT('pages.settings.computerUseSetup.restart_cost')}
          </div>
          <ErrorNotice
            variant="inline"
            askAgent={handoff}
            askAgentTone="neutral"
            message={relaunch.isError ? i18nT('desktopAgent.permissions.restart_failed') : null}
            testId={`permissions-restart-error-${grant}`}
            className="pb-1 text-[12px]"
          />
        </>
      )}
      {view === 'allow' && answer && (
        <GrantAnswerLine answer={answer} handoff={handoff} button={allowLabel} testId={`permissions-answer-${grant}`} className="pb-1 text-[12px]" />
      )}
    </>
  )
}

/**
 * Computer Use's two macOS grants as one card, Accessibility and Screen
 * Recording, each under the name macOS gives it with an InfoTip on what it lets
 * the app do, and with Allow or reading Allowed; a Screen Recording grant that
 * waits for a restart reads Allowed beside the app's own relaunch. The rows read the desktop
 * app's own readings (`computer-use:grant-state`); an Allow asks macOS through the app,
 * which then opens the grant's pane and the permission guide. Shown only where
 * the desktop app runs the gateway it spawned and has the readings: its host
 * decides the first, and the card the second, so a plain browser tab or a remote
 * window renders nothing here. A read that fails, where the bridge is there,
 * shows the card's error line and Retry in place of the rows, in the panel too.
 */
export default function PermissionsCard({ onlyWhenNeeded = false, screenRecordingRestart = false, onAsked, handoff = false, summons, className = '' }: PermissionsCardProps) {
  const bridged = canReadGrantState()
  const queryClient = useQueryClient()
  const grants = useQuery({
    queryKey: GRANT_STATE_QK,
    queryFn: readGrantState,
    enabled: bridged,
    retry: false,
    // The app's client keeps a query fresh forever; these readings are read on
    // every mount, and useGrantRereads reads them on focus.
    staleTime: 0,
    refetchOnWindowFocus: false,
  })
  useGrantRereads(bridged, summons)
  if (!bridged) return null
  const title = <div className="pt-1.5 text-[13px] font-medium text-text">{i18nT('desktopAgent.permissions.title')}</div>
  // The newest read failed: rows from an earlier read may no longer hold, so
  // none shows. A focus or a summon reads again, as Retry does.
  if (grants.isError) {
    return (
      <div className={className} data-testid="permissions-card" data-state="error">
        {title}
        <div className="flex flex-wrap items-center gap-2 py-1.5">
          <ErrorNotice variant="inline" askAgent={handoff} askAgentTone="neutral" message={i18nT('desktopAgent.permissions.read_failed')} testId="permissions-read-error" className="min-w-0" />
          <Btn onClick={() => { void grants.refetch() }} disabled={grants.isFetching} busy={grants.isFetching} data-testid="permissions-retry">
            {i18nT('pages.settings.computerUsePanel.retry')}
          </Btn>
        </div>
      </div>
    )
  }
  const state = grants.data
  if (!state) return null
  if (onlyWhenNeeded && !grantNeedsPerson(state, screenRecordingRestart)) return null
  // An answer that put the person in macOS's request or System Settings reads
  // the grants again at once and tells the host.
  const asked = () => {
    void queryClient.invalidateQueries({ queryKey: GRANT_STATE_QK })
    onAsked?.()
  }
  return (
    <div className={className} data-testid="permissions-card">
      {title}
      {GRANT_ROWS.map(grant => (
        <GrantRow
          key={grant}
          grant={grant}
          view={grantRowView(grant, state[grant], screenRecordingRestart)}
          handoff={handoff}
          onAsked={asked}
        />
      ))}
    </div>
  )
}
