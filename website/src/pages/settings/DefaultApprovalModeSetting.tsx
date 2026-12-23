/**
 * Settings ▸ Chat ▸ Sessions ▸ Default Approval Mode.
 *
 * The mode new chats start on (`dashboard.default_approval_mode`). A pick here
 * reaches new chats only. Turning on "Apply to open chats" then moves every open plain
 * chat as well, the owner's and every teammate's, a chat whose mode was picked by hand
 * included, never a Bot's chat, through
 * the All chats route (`POST /api/chat/all-chats-mode`); a chat that cannot hold
 * Approve for me gets Normal, as the route decides. A new pick turns the switch back off.
 *
 * The row is drawn for whoever passes `useCanSetApprovalModes`, the gate the
 * chat menu's "Change default mode" link uses; anyone else's save is refused. A
 * Shared Crew teammate passes only when the link named the session they came from
 * (`?session=`). The gateway refuses them the default alone, so their pick stays on
 * the page and the switch starts off: turning it on is an All chats press from that
 * session, also for an unchanged default. It sets the default and applies the mode to
 * every plain session on the machine, the owner's and other teammates' too, never a
 * Bot's chat (the row's help says so for everyone). The gateway checks the session.
 * Modes the `approval_modes` policy disables are not offered. A stored one shows
 * no value, with a note naming the blocked mode, so picking Normal stores `off`.
 */
import { useEffect, useId, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import { ApiError, saveFailureText } from '../../api/apiError'
import { fetchDashboardConfig } from '../../api/dashboardConfigQuery'
import { SettingsSelect } from '../../components/settings'
import { Btn, Toggle } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import { claimAllChatsPress, releaseAllChatsPress, useAllChatsPressInFlight } from '../../components/allChatsPress'
import { APPROVAL_SESSION_PARAM, useApprovalModeGate } from '../../components/approvalModeGate'
import { GuideTrustRootRegion } from '../../guide/trustRoot'
import { settingsPath } from '../../components/settingsPath'
import { useAppSelector } from '../../store'
import { i18nT } from '../../i18n/t'
import type { DashboardConfig } from '../chat/ChatSettings'

type StartMode = 'normal' | 'trust_reads' | 'approve_for_me' | 'trust'
const OPTIONS: StartMode[] = ['normal', 'trust_reads', 'approve_for_me', 'trust']

function modeLabel(m: StartMode): string {
  switch (m) {
    case 'trust_reads': return i18nT('components.approvalModePicker.reads_label')
    case 'approve_for_me': return i18nT('components.approvalModePicker.approve_for_me_label')
    case 'trust': return i18nT('components.approvalModePicker.trust_label')
    case 'normal':
    default: return i18nT('components.approvalModePicker.normal_label')
  }
}

/** The stored value as a mode: All chats off (`off`, or nothing stored) opens new chats on Normal. */
const asStartMode = (v: string | undefined): StartMode => (OPTIONS as string[]).includes(v ?? '') ? v as StartMode : 'normal'
/** What the store holds for a mode: Normal is All chats off, so it reaches new chats only. */
const stored = (m: StartMode): string => m === 'normal' ? 'off' : m

/** The answer's error code, message and current mode, '' where it has none. */
function failure(e: unknown): { code: string; error: string; mode: string } {
  try {
    const body = e instanceof ApiError ? JSON.parse(e.body || '{}') : {}
    const str = (v: unknown) => typeof v === 'string' ? v : ''
    return { code: str(body?.code), error: str(body?.error), mode: str(body?.mode) }
  } catch { return { code: '', error: '', mode: '' } }
}
/** config.local.json holds the default: the gateway's answer says where to change it. */
const OVERLAY_CODES = new Set(['all_chats_overlay_owned', 'config_overlay_owned'])

export function DefaultApprovalModeSetting({ disabled }: { disabled?: boolean }) {
  const [params] = useSearchParams()
  const sessionKey = params.get(APPROVAL_SESSION_PARAM) ?? ''
  const gate = useApprovalModeGate(false, { sessionKey })
  const canSet = gate.can
  const qc = useQueryClient()
  // Read again each time the row opens and each return to the window: no push says
  // another window saved a new default, and the press sends what this row shows as `shown`.
  const config = useQuery<DashboardConfig>({
    queryKey: ['dashboardConfig'], queryFn: fetchDashboardConfig, refetchOnMount: 'always', refetchOnWindowFocus: 'always',
  })
  // TanStack's focus refetch listens to `visibilitychange` only, which two windows
  // side by side never fire: the window's own `focus` reads it again too, as
  // ChatPane's settings reload does.
  const { refetch } = config
  useEffect(() => {
    const onFocus = () => { void refetch() }
    window.addEventListener('focus', onFocus)
    return () => window.removeEventListener('focus', onFocus)
  }, [refetch])
  // Until the first status frame the policy is unknown, not empty: no pick yet.
  const statusKnown = useAppSelector(s => s.dashboard.status != null)
  const policyDisabled = useAppSelector(s => s.dashboard.status?.disabled_approval_modes) ?? []
  const yoloScope = useAppSelector(s => s.dashboard.status?.yolo_scope)
  // "Apply to open chats" is on for the mode it applied, and only while that mode is
  // still the default: picking another mode here, or another window's, turns it off,
  // so it never stands for a mode it did not apply.
  const [onFor, setOnFor] = useState<StartMode | null>(null)
  // The pick of a teammate, kept on the page until their switch sends it: the
  // gateway refuses them the default alone.
  const [draft, setDraft] = useState<StartMode | null>(null)
  const switchId = useId()
  const unsentId = useId()
  // The answer to the switch: how many chats it applied to, and whether the default
  // was saved. A chat already on the mode counts; one a newer pick won does not.
  const [applied, setApplied] = useState<{ mode: StartMode; saved: boolean; count: number } | null>(null)
  const [applyFailed, setApplyFailed] = useState('')
  // The route refused the press because YOLO holds the whole gateway, which the
  // status frame may not say yet: an error with the link to turn it off. Holds the
  // frame that was current then; any later frame decides whether it still stands.
  const status = useAppSelector(s => s.dashboard.status)
  const [refusedFrame, setRefusedFrame] = useState<typeof status | undefined>(undefined)
  const yoloRefused = refusedFrame !== undefined
  const pressPending = useAllChatsPressInFlight()
  // The stored value a save landed but the disk did not confirm would survive a
  // power loss. A refused save keeps it; a confirmed one ends it.
  const [unconfirmed, setUnconfirmed] = useState<string | null>(null)
  const save = useMutation({
    mutationFn: (m: StartMode) => api.updateDashboardConfig({ default_approval_mode: stored(m) }),
    onSuccess: (data, m) => {
      setUnconfirmed((data as { saved?: boolean } | undefined)?.saved === false ? stored(m) : null)
      qc.setQueryData<DashboardConfig>(['dashboardConfig'], cached =>
        cached ? { ...cached, default_approval_mode: stored(m) as DashboardConfig['default_approval_mode'] } : cached)
      setApplied(null)
      setApplyFailed('')
    },
    onSettled: () => { void qc.invalidateQueries({ queryKey: ['dashboardConfig'] }) },
  })
  const current = asStartMode(config.data?.default_approval_mode)
  const refused = (m: StartMode) => m !== 'normal' && policyDisabled.includes(m)
  // A stored mode the policy disables shows no value (the note under the row names
  // it), so picking Normal is a real change and stores `off`.
  // No config yet means an unknown default, not Normal.
  const options = OPTIONS.filter(m => !refused(m))
  const loaded = config.isSuccess

  // The press sends the All chats mode this page read as `shown` (`off`, or a
  // mode: `normal` once Normal was applied to all chats). When another window
  // changed it since, the route applies nothing and says so.
  const shown = config.data?.default_approval_mode ?? 'off'
  const gatewayYolo = yoloScope === 'gateway'
  // A frame newer than the refusal that says gateway YOLO is off ends it, even when
  // the frame before also said off (YOLO went on and off between two frames).
  if (yoloRefused && status !== refusedFrame && !gatewayYolo) setRefusedFrame(undefined)
  const blocked = refused(current)
  const apply = useMutation({
    mutationFn: (m: StartMode) => api.chatAllChatsMode(m, sessionKey, shown),
    onSuccess: (reply, m) => {
      // The press set the default to the mode it applied: the row shows it at once,
      // and the switch stands for it (a teammate's pick turns it on here).
      // The press stores the mode itself (`normal` stays `normal`, unlike a save), which
      // the next press sends back as `shown`.
      qc.setQueryData<DashboardConfig>(['dashboardConfig'], cached =>
        cached ? { ...cached, default_approval_mode: m as DashboardConfig['default_approval_mode'] } : cached)
      setOnFor(m)
      setDraft(null)
      setApplied({ mode: m, saved: reply?.saved !== false, count: typeof reply?.applied === 'number' ? reply.applied : 0 })
      // The press saved the default again: a confirmed save ends the unconfirmed one.
      if (reply?.saved !== false) setUnconfirmed(null)
      // Each chat's picker reads Approve for me from its own capabilities read.
      void qc.invalidateQueries({ queryKey: ['slot-selection-capabilities'] })
    },
    onError: (e: unknown) => {
      // Nothing was applied: the switch goes back off.
      setOnFor(null)
      const { code, error, mode } = failure(e)
      if (OVERLAY_CODES.has(code) && error) setApplyFailed(error)
      else if (code === 'all_chats_changed') {
        // The row shows the default the answer names at once, so the notice is true
        // and a second press does not resend the stale one while the refetch runs.
        if (mode) {
          qc.setQueryData<DashboardConfig>(['dashboardConfig'], cached =>
            cached ? { ...cached, default_approval_mode: mode as DashboardConfig['default_approval_mode'] } : cached)
        }
        // The pick was made over a default that is no longer stored: the field shows
        // the new one, so a second press never sends a mode the viewer has not seen.
        setDraft(null)
        setApplyFailed(i18nT('settings.chat.defaultApprovalMode.apply_changed'))
      }
      else if (code === 'mode_disabled_by_policy') setApplyFailed(i18nT('components.approvalModePicker.mode_disabled_by_policy'))
      else if (code === 'gateway_yolo_on') setRefusedFrame(status)
      else setApplyFailed(saveFailureText(e, i18nT('settings.chat.defaultApprovalMode.apply_failed')))
    },
    onSettled: () => {
      releaseAllChatsPress()
      void qc.invalidateQueries({ queryKey: ['dashboardConfig'] })
    },
  })
  // A pick in the field. One by the owner saves the new-chat default only. One by a
  // teammate stays on the page: their switch sends it, so a pick alone changes no open chat.
  const onPick = (v: string) => {
    if (refused(v as StartMode)) return
    // A new default never rides the switch: it goes back off, so open chats keep their mode.
    setOnFor(null)
    if (gate.teammate) {
      setApplyFailed('')
      setApplied(null)
      // Back on the stored default: nothing left unsent.
      setDraft(v === current ? null : v as StartMode)
      return
    }
    save.mutate(v as StartMode)
  }
  // The mode the row shows: a pick by a teammate not sent yet, else the default.
  const picked = gate.teammate && draft ? draft : current
  // A pick by a teammate that differs from the stored default and is not sent yet:
  // the field says so, in the app's own words for a change not saved.
  const unsent = gate.teammate && draft !== null && draft !== current
  // A pick still saving shows as picked: the owner's save, or a teammate's press.
  const pendingPick = save.isPending && save.variables ? save.variables
    : gate.teammate && apply.isPending && apply.variables ? apply.variables : null
  const value = !config.data ? '' : pendingPick ? pendingPick : refused(picked) ? '' : picked
  // Another stored default seen here ends the unconfirmed notice for good, so
  // coming back to that mode later does not show it again.
  if (unconfirmed !== null && !save.isPending && config.data && config.data.default_approval_mode !== unconfirmed) setUnconfirmed(null)
  if (!canSet) {
    // A teammate's access check that failed: say so, with a retry, rather than drop
    // the row without a word. The row stays hidden until the gateway confirms. No
    // hand-off, for the same New Session Folders draft as the save notice: leaving the
    // page to ask the agent would discard it.
    if (!gate.checkFailed) return null
    return (
      <ErrorNotice
        message={i18nT('components.approvalModePicker.access_check_failed')}
        actions={<Btn onClick={() => { void gate.retry() }}>{i18nT('pages.settings.chatPanel.retry')}</Btn>}
      />
    )
  }
  // A different default seen here (a pick, or another window's) ends the switch's
  // result for good, so coming back to the earlier mode does not show it on again.
  if (onFor !== null && onFor !== picked) {
    setOnFor(null)
    setApplied(null)
  }
  const applyOn = onFor !== null
  const setApplyToOpenChats = (on: boolean) => {
    if (!on) {
      // Off applies nothing: open chats keep the mode they have.
      setOnFor(null)
      setApplied(null)
      return
    }
    // Until the first status frame the policy is unknown: the switch could send a blocked mode.
    if (!loaded || !statusKnown || save.isPending || refused(picked) || gatewayYolo || !claimAllChatsPress()) return
    setApplyFailed('')
    setRefusedFrame(undefined)
    // Only this answer may write a receipt: an older one must not stand beside its failure.
    setApplied(null)
    setOnFor(picked)
    apply.mutate(picked)
  }

  // The answer to the switch, while it is on.
  const done = applyOn && applied !== null && applied.mode === picked
  // The row shows only the field and the switch: the (i) says what each reaches. A
  // note is left only for a stored mode the policy blocks.
  const note = blocked ? i18nT('settings.chat.defaultApprovalMode.policy_fallback', { mode: modeLabel(current) }) : ''

  return (
    // The row is the card's own child, so it keeps the card's row padding.
    <div className="flex flex-col gap-2">
    {/* A trust root, as the chat picker is: no guide resolves or points at a grant. */}
    <GuideTrustRootRegion>
      <SettingsSelect
        label={i18nT('settings.chat.defaultApprovalMode.label')}
        hint={i18nT('settings.chat.defaultApprovalMode.description')}
        value={value}
        options={options}
        optionLabels={options.map(modeLabel)}
        onChange={onPick}
        disabled={disabled || !loaded || !statusKnown || pressPending || (gate.teammate && gatewayYolo)}
        busy={save.isPending || (gate.teammate && apply.isPending)}
        describedBy={unsent ? unsentId : undefined}
        // A literal: the settings-search extractor reads it from the source.
        configKey="dashboard.default_approval_mode"
      />
      {/* No hand-off: leaving the page to ask the agent would discard a typed
          New Session Folders path the panel keeps above this row for correction. */}
      {save.error && (
        <ErrorNotice
          variant="inline"
          message={OVERLAY_CODES.has(failure(save.error).code) && failure(save.error).error
            ? failure(save.error).error
            : saveFailureText(save.error, i18nT('pages.settings.chatPanel.failed_to_save_dashboard_config'))}
        />
      )}
      {/* No hand-off, for the same New Session Folders draft as the save notice. A
          report, not a retry: the default is in effect, only the disk did not confirm
          it. Shown only while the stored default is still that one. */}
      {unconfirmed !== null && !save.isPending && (
        <ErrorNotice variant="inline" impact="partial" message={i18nT('settings.chat.defaultApprovalMode.saved_not_synced')} />
      )}
      {loaded && (
        <div className="flex flex-wrap items-center justify-end gap-x-4 gap-y-2" data-testid="default-approval-mode-changed">
          <span role="status" className="mr-auto text-[12.5px] text-muted">
            {note}
            {unsent && <span id={unsentId} className={note ? 'ml-1' : undefined}>{i18nT('components.crewEditor.unsaved_changes')}</span>}
          </span>
          {/* Drawn once the picked mode is allowed: a pick by a teammate replaces a blocked default. */}
          {!refused(picked) && (
            <span className="flex items-center gap-2" data-testid="default-approval-mode-apply-open">
              <label htmlFor={switchId} className="text-[12.5px] text-text">{i18nT('settings.chat.defaultApprovalMode.apply_to_open_chats')}</label>
              <Toggle
                id={switchId}
                checked={applyOn}
                onChange={setApplyToOpenChats}
                disabled={disabled || !statusKnown || save.isPending || gatewayYolo}
                busy={pressPending}
                label={i18nT('settings.chat.defaultApprovalMode.apply_to_open_chats')}
              />
            </span>
          )}
          {/* No hand-off, for the same New Session Folders draft as the save notice. */}
          {applyFailed && <div className="basis-full"><ErrorNotice variant="inline" message={applyFailed} /></div>}
          {/* No hand-off, for the same draft. The counted chats took the mode; only the save did not. */}
          {done && !applied.saved && (
            // A report, not a retry: a second bulk apply would put the mode back on
            // chats changed by hand since, and a plain config save cannot confirm the
            // disk kept it either.
            <div className="basis-full">
              <ErrorNotice variant="inline" impact="partial" message={i18nT('settings.chat.defaultApprovalMode.applied_not_saved', { count: applied.count })} />
            </div>
          )}
          {gatewayYolo ? (
            <span className="basis-full text-[12px] text-muted">
              {i18nT('settings.chat.defaultApprovalMode.gateway_yolo')}{' '}
              <Link to={settingsPath({ tab: 'security', sub: 'approval' })} className="text-accent underline underline-offset-2">
                {i18nT('components.approvalModePicker.open_settings')}
              </Link>
            </span>
          ) : yoloRefused && (
            // The press's refusal, before the status frame says YOLO is on. No hand-off,
            // for the same New Session Folders draft as the save notice.
            <div className="basis-full flex flex-wrap items-center gap-x-2 gap-y-1" data-testid="default-approval-mode-yolo-refused">
              <ErrorNotice variant="inline" message={i18nT('settings.chat.defaultApprovalMode.gateway_yolo')} />
              <Link to={settingsPath({ tab: 'security', sub: 'approval' })} className="text-[12px] text-accent underline underline-offset-2">
                {i18nT('components.approvalModePicker.open_settings')}
              </Link>
            </div>
          )}
        </div>
      )}
    </GuideTrustRootRegion>
    </div>
  )
}
