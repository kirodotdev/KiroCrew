import { useEffect, useRef, useState, type ReactNode } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, ExternalLink } from 'lucide-react'
import ErrorNotice from '../../components/ErrorNotice'
import InfoTip from '../../components/InfoTip'
import { Btn } from '../../components/ui'
import { CARD_BUTTON_SM } from '../../components/compactCard'
import { ArmFade, COMMITS, usePressArm, type PressArm } from '../../components/pressArm'
import { useAppRelaunch } from '../../hooks/useAppRelaunch'
import { i18nT } from '../../i18n/t'
import { GrantAnswerLine, useGrantRequest, type KeptGrantAnswers } from '../settings/ComputerUseSetupStatus'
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
  /** The panel's compact card, under the summoned row: 30 pt rows on the
   *  panel's columns, Allow as the card's primary pill. */
  compact?: boolean
  /** Each row's last answer and the relaunch, held by a host that takes the card off the screen. */
  kept?: { answers: KeptGrantAnswers; relaunch: ReturnType<typeof useAppRelaunch> }
  /** A voice speaks: what the card says is no alert over it. */
  quiet?: boolean
  className?: string
}

/** The one read of the grants, as every card and `useGrantsNeedPerson` share it. */
function useGrantState() {
  const bridged = canReadGrantState()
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
  return { bridged, grants }
}

/** Why an `onlyWhenNeeded` card shows, in a few words, or '': the grants read
 *  failed, a grant needs the person, or a restart. The panel reads it to size the row above the card, and
 *  its rereads run here, for as long as the panel does: the orb it folds to
 *  mounts no card. *summons*: the panel's. */
export function useGrantsNeedPerson(summons?: number): string {
  const { bridged, grants } = useGrantState()
  useGrantRereads(bridged, summons)
  const words = !bridged ? '' : grants.isError ? i18nT('desktopAgent.permissions.read_failed')
    : !grants.data || !grantNeedsPerson(grants.data, false) ? ''
      : i18nT(GRANT_ROWS.some(grant => grantRowView(grant, grants.data[grant]) === 'allow') ? 'pages.settings.computerUseSetup.readiness_needs_permission' : 'desktopAgent.permissions.restart_app')
  // A read again after a failed one says nothing until it answers.
  const [last, setLast] = useState('')
  if (!grants.isPending && last !== words) setLast(words)
  return grants.isPending ? last : words
}

/**
 * Read the grants again when something may have changed them: the window takes
 * focus, the desktop app reports a change while a guide this window's Allow
 * showed is open, or the panel is summoned. Never on a timer: each read runs
 * the desktop app's local-dashboard gate.
 */
function useGrantRereads(enabled: boolean, summons?: number) {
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
function GrantAllowed({ grant, compact = false }: { grant: AskableGrant; compact?: boolean }) {
  return (
    <span className={`flex shrink-0 items-center gap-1 text-[12px] text-ok-text ${compact ? 'pr-1.5 font-medium' : ''}`} data-testid={`permissions-on-${grant}`}>
      <Check size={compact ? 12 : 13} aria-hidden="true" />
      {/* The grant reading's own word, as the setup status reads it: a bare "On"
          is a lone connector word the catalog checks refuse. */}
      {i18nT('pages.settings.computerUseSetup.perm_granted')}
    </span>
  )
}

/** A control of the card that commits: an Allow, or the restart that ends the
 *  app. On the panel's card (*arm*) it waits as an approval's Allow does, so a
 *  press meant for what stood there before lands on nothing. */
function GrantAction({ arm, act, held, primary, testId, children }: { arm: PressArm | null; act: () => void; held: boolean; primary: boolean; testId: string; children: ReactNode }) {
  const button = (
    <Btn {...COMMITS} primary={primary} onClick={arm ? arm.press(act) : act} disabled={held} busy={held} aria-disabled={(arm && !arm.armed) || undefined} className={arm ? CARD_BUTTON_SM : undefined} data-testid={testId}>
      {children}
    </Btn>
  )
  return arm ? <ArmFade arm={arm}>{button}</ArmFade> : button
}

function GrantRow({ grant, view, handoff, onAsked, arm, kept, quiet }: { grant: AskableGrant; view: GrantRowView; handoff: boolean; quiet: boolean; onAsked: () => void; arm: PressArm | null; kept: PermissionsCardProps['kept'] }) {
  const compact = arm !== null
  const { asking, answer, ask } = useGrantRequest(grant, onAsked, kept?.answers)
  // A grant that waits for a restart: macOS applies it only to an app started
  // after it, so the row quits and reopens this app. A relaunch the app accepted
  // is the app quitting, so the button stays held from then on.
  const own = useAppRelaunch()
  const relaunch = kept?.relaunch ?? own
  const restarting = relaunch.isPending || relaunch.isSuccess
  const allowLabel = i18nT('desktopAgent.card.allow')
  // An ask the app refused or could not make leaves the pane: its line says to use it.
  const paneOnly = answer !== null && answer !== 'no_click' && grantAnswerFailed(answer)
  // The compact card's lines start at its words column, under the row's words.
  const line = compact ? 'pr-2 pb-1 pl-3.5 text-[12px]' : 'pb-1 text-[12px]'
  return (
    <>
      {/* Compact, a row whose name and action do not fit on one line puts the
          action on the next line at the right end, so the name never runs
          under its tip or the action. */}
      <div className={compact ? 'flex min-h-7.5 flex-wrap items-center justify-end gap-x-2 gap-y-1 py-0.5 pr-2 pl-3.5' : 'flex items-center justify-between gap-2 py-1.5'} data-testid={`permissions-row-${grant}`} data-view={view}>
        {/* The macOS name, with what it lets the app do behind the tip, not in the row. */}
        <span className={`flex items-center gap-1 text-[13px] text-text ${compact ? 'grow' : 'min-w-0'}`}>
          <span className="min-w-0">{i18nT(GRANT_ROW_LABEL[grant])}</span>
          <span className="inline-flex shrink-0" data-testid={`permissions-hint-${grant}`}>
            <InfoTip text={i18nT(GRANT_ROW_HINT[grant])} />
          </span>
        </span>
        {view === 'on' ? (
          <GrantAllowed grant={grant} compact={compact} />
        ) : view === 'restart' ? (
          // Allowed already: the restart only lets macOS apply it.
          <span className="flex shrink-0 items-center gap-2">
            <GrantAllowed grant={grant} compact={compact} />
            <GrantAction arm={arm} act={() => relaunch.mutate()} held={restarting} primary={false} testId={`permissions-restart-${grant}`}>
              {i18nT('desktopAgent.permissions.restart_app')}
            </GrantAction>
          </span>
        ) : paneOnly ? (
          <Btn onClick={() => { openSystemSettings(grant); onAsked() }} className={compact ? CARD_BUTTON_SM : undefined} data-testid={`permissions-open-${grant}`}>
            {i18nT(STEP_ACTION_LABEL.open_settings)}
            <ExternalLink size={13} aria-hidden="true" />
          </Btn>
        ) : (
          <GrantAction arm={arm} act={ask} held={asking} primary={compact} testId={`permissions-allow-${grant}`}>
            {allowLabel}
          </GrantAction>
        )}
      </div>
      {view === 'restart' && (
        <>
          <div className={`${line} text-muted`} data-testid={`permissions-restart-cost-${grant}`}>
            {i18nT('pages.settings.computerUseSetup.restart_cost')}
          </div>
          <ErrorNotice
            variant="inline"
            askAgent={handoff}
            askAgentTone="neutral"
            announce={!quiet}
            message={relaunch.isError ? i18nT('desktopAgent.permissions.restart_failed') : null}
            testId={`permissions-restart-error-${grant}`}
            className={line}
          />
        </>
      )}
      {view === 'allow' && answer && (
        <GrantAnswerLine answer={answer} handoff={handoff} quiet={quiet} button={allowLabel} testId={`permissions-answer-${grant}`} className={line} />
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
export default function PermissionsCard({ onlyWhenNeeded = false, screenRecordingRestart = false, onAsked, handoff = false, compact = false, kept, quiet = false, className = '' }: PermissionsCardProps) {
  const { bridged, grants } = useGrantState()
  const queryClient = useQueryClient()
  // The panel's card leaves them to its page, whose orb shows no card.
  useGrantRereads(bridged && !onlyWhenNeeded)
  const arm = usePressArm()
  if (!bridged) return null
  const title = compact
    ? <div className="flex h-5.5 items-center pl-3.5 text-[12px] text-muted">{i18nT('desktopAgent.permissions.title')}</div>
    : <div className="pt-1.5 text-[13px] font-medium text-text">{i18nT('desktopAgent.permissions.title')}</div>
  // The newest read failed: rows from an earlier read may no longer hold, so
  // none shows. A focus or a summon reads again, as Retry does.
  if (grants.isError) {
    return (
      <div ref={compact ? arm.ref : undefined} className={className} data-testid="permissions-card" data-state="error" data-compact={compact ? 'true' : undefined}>
        {title}
        <div className={`flex flex-wrap items-center gap-2 py-1.5 ${compact ? 'pr-2 pl-3.5' : ''}`}>
          <ErrorNotice variant="inline" askAgent={handoff} askAgentTone="neutral" announce={!quiet} message={i18nT('desktopAgent.permissions.read_failed')} testId="permissions-read-error" className="min-w-0" />
          <Btn onClick={() => { void grants.refetch() }} disabled={grants.isFetching} busy={grants.isFetching} className={compact ? CARD_BUTTON_SM : undefined} data-testid="permissions-retry">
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
    <div ref={compact ? arm.ref : undefined} className={`${className} ${compact ? 'pb-1.5' : ''}`} data-testid="permissions-card" data-armed={compact ? String(arm.armed) : undefined} data-compact={compact ? 'true' : undefined}>
      {title}
      {GRANT_ROWS.map(grant => (
        <GrantRow
          key={grant}
          grant={grant}
          view={grantRowView(grant, state[grant], screenRecordingRestart)}
          handoff={handoff}
          onAsked={asked}
          arm={compact ? arm : null}
          kept={kept}
          quiet={quiet}
        />
      ))}
    </div>
  )
}
