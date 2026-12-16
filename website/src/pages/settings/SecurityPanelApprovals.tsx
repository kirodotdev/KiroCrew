/**
 * Settings -> Security -> Auto-approve: the ad-hoc auto-approve duration, the
 * owner grant that relaxes a default for a bounded time, and the switch that
 * turns it on or off for every session. One of the sections `SecurityPanel.tsx`
 * composes.
 */
import { useEffect, useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { Lock, CheckCircle2, Circle, Clock, Rocket, ShieldCheck } from 'lucide-react'
import { useAppDispatch, useAppSelector } from '../../store'
import { changeApprovalMode, setYoloDuration, sseStatus } from '../../store/dashboardSlice'
import { useYoloAcknowledgement, YoloConfirmationText, YoloUnlockedDenyRulesNote } from '../../components/yoloConfirmation'
import { SettingsCard } from '../../components/settings'
import { Btn } from '../../components/ui'
import { api } from '../../api/client'
import { i18nT } from '../../i18n/t'
import { fmtTimeNumeric } from '../../i18n/format'
import ErrorNotice from '../../components/ErrorNotice'
import InfoTip from '../../components/InfoTip'

/* ── Ad-hoc auto-approve duration ── */

export interface KirocrewCfgShape { agent?: { yolo_duration?: string; apps_allow_third_party?: unknown } }

const YOLO_DURATION_KEYS = ['30m', '1h', '6h', '12h', '24h', 'until_shutdown'] as const
type YoloDurationKey = (typeof YOLO_DURATION_KEYS)[number]

/** How long auto-approve lasts when it is turned on AD HOC — from the dashboard
 *  picker, Slack, or the API. All of those share this one value; the separate
 *  per-surface timers are gone. `until_shutdown` is disabled + lock-badged when
 *  an enterprise policy forbids it (status.yolo_until_shutdown_permitted ===
 *  false), the same ceiling the backend clamps at the source.
 *
 *  Turn on asks the chat picker's own confirmation (and honours its "Don't show
 *  again"), then makes the picker's YOLO request; it is disabled while the
 *  `approval_modes` policy forbids YOLO. Turn off ends the grant for every
 *  session through `POST /api/chat/yolo-off` and leaves each chat's own mode.
 *
 *  Deliberately does NOT expose the never-expiring DECLARED grant
 *  (agent.dangerouslySkipPermissions) — that stays config-file-only; Turn off
 *  ends one until the next start, as a Normal pick does. */
export function YoloDurationCard() {
  const qc = useQueryClient()
  const dispatch = useAppDispatch()
  const status = useAppSelector(s => s.dashboard.status)
  const untilShutdownPermitted = status?.yolo_until_shutdown_permitted ?? true
  const { data, isError: cfgError } = useQuery<KirocrewCfgShape>({ queryKey: ['kirocrewConfig'], queryFn: api.kirocrewConfig })
  const configured = data?.agent?.yolo_duration
  const current: YoloDurationKey =
    YOLO_DURATION_KEYS.find(k => k === configured) ?? '6h'
  const save = useMutation({
    mutationFn: (v: YoloDurationKey) => api.patchConfig('agent.yolo_duration', v),
    onSuccess: (_data, saved) => {
      qc.invalidateQueries({ queryKey: ['kirocrewConfig'] })
      // The approval-mode picker reads the duration from `dashboard.status`,
      // which only the HTTP status reply carries (the WebSocket push omits it).
      // Record the save in the store, or the picker keeps naming the duration
      // from page load until a reload while the gateway already grants this one.
      dispatch(setYoloDuration(saved))
    },
  })

  const yoloOn = status?.yolo === true
  const yoloLocked = (status?.disabled_approval_modes ?? []).includes('yolo')
  const yoloAck = useYoloAcknowledgement()
  const [confirming, setConfirming] = useState(false)
  const [dontAsk, setDontAsk] = useState(false)
  const [switching, setSwitching] = useState(false)
  const [toggleError, setToggleError] = useState('')
  // YOLO turned on elsewhere (the chat picker, another tab) answers an open
  // confirmation: close it, or it would show again by itself once YOLO ends.
  useEffect(() => {
    if (yoloOn) { setConfirming(false); setDontAsk(false) }
  }, [yoloOn])
  // The status the card, the chat picker and the header read, stored the way
  // the shell's own status read stores it, so they all change at once rather
  // than on the next status frame.
  const refreshStatus = () => api.status().then(s => { dispatch(sseStatus(s)) }).catch(() => {})
  const turnOn = async () => {
    setSwitching(true)
    const r = await dispatch(changeApprovalMode({ mode: 'yolo' }))
    if (r.meta.requestStatus === 'rejected') {
      setToggleError((r.payload as { code?: string } | undefined)?.code === 'mode_disabled_by_policy'
        ? i18nT('components.approvalModePicker.mode_disabled_by_policy')
        : i18nT('pages.settings.securityPanel.yolo_turn_on_failed'))
    } else {
      setConfirming(false)
      setDontAsk(false)
      await refreshStatus()
    }
    setSwitching(false)
  }
  const pressTurnOn = () => {
    setToggleError('')
    yoloAck.setSaveFailed(false)
    if (yoloAck.acknowledged()) void turnOn()
    else setConfirming(true)
  }
  const pressTurnOff = async () => {
    setToggleError('')
    setConfirming(false)
    setSwitching(true)
    try {
      await api.chatYoloOff()
      await refreshStatus()
    } catch {
      setToggleError(i18nT('pages.settings.securityPanel.yolo_turn_off_failed'))
    }
    setSwitching(false)
  }
  const yoloAckFailure = yoloAck.failure(confirming)

  // Live "when does this end" line, so a no-expiry grant is never mistaken for
  // a bounded one.
  let activeNote: string | null = null
  if (status?.yolo) {
    if (status.yolo_until_shutdown) {
      activeNote = i18nT('pages.settings.securityPanel.yolo_active_until_restart')
    } else if (status.yolo_expires_at) {
      activeNote = i18nT('pages.settings.securityPanel.yolo_active_expires_at', {
        time: fmtTimeNumeric(status.yolo_expires_at),
      })
    }
  }

  function optionLabel(k: YoloDurationKey): string {
    switch (k) {
      case '30m': return i18nT('pages.settings.securityPanel.yolo_duration_30m')
      case '1h': return i18nT('pages.settings.securityPanel.yolo_duration_1h')
      case '6h': return i18nT('pages.settings.securityPanel.yolo_duration_6h')
      case '12h': return i18nT('pages.settings.securityPanel.yolo_duration_12h')
      case '24h': return i18nT('pages.settings.securityPanel.yolo_duration_24h')
      default: return i18nT('pages.settings.securityPanel.yolo_duration_until_shutdown')
    }
  }

  return (
    <SettingsCard>
      <div className="flex items-center gap-1.5 mb-2">
        <div className="text-[13px] font-semibold text-text">{i18nT('pages.settings.securityPanel.yolo_duration_title')}</div>
        <InfoTip text={i18nT('pages.settings.securityPanel.yolo_duration_desc')} placement="top" />
      </div>
      {/* One card row: the switch, its confirmation and its notices. */}
      <div>
        <div className="flex items-start gap-3">
          <div className="flex-1 min-w-0">
            {activeNote && (
              <div className="text-[12px] text-accent flex items-center gap-1">
                <Clock size={12} className="shrink-0" />{activeNote}
              </div>
            )}
          </div>
          {/* Only the short button sits beside the note; its sentences go on
              full-width lines below, so the row wraps at 320px in every locale. */}
          {yoloOn ? (
            <Btn
              type="button"
              busy={switching}
              onClick={() => { void pressTurnOff() }}
              className="shrink-0 text-[12px] focus-visible:outline-2 focus-visible:outline-accent/50"
            >
              <ShieldCheck size={12} className="shrink-0" />
              {i18nT('pages.settings.securityPanel.yolo_turn_off')}
            </Btn>
          ) : (
            <Btn
              type="button"
              disabled={yoloLocked}
              busy={switching}
              onClick={pressTurnOn}
              className="shrink-0 text-[12px] text-danger font-medium disabled:opacity-60 focus-visible:outline-2 focus-visible:outline-accent/50"
            >
              {yoloLocked ? <Lock size={12} className="shrink-0" /> : <Rocket size={12} className="shrink-0" />}
              {i18nT('pages.settings.securityPanel.yolo_turn_on')}
            </Btn>
          )}
        </div>
        {yoloOn && (
          <div className="text-[11px] text-muted text-right mt-1">{i18nT('pages.settings.securityPanel.yolo_turn_off_keeps_modes')}</div>
        )}
        {/* The confirmation below carries the same line while it is open. */}
        {!(confirming && !yoloOn) && <YoloUnlockedDenyRulesNote className="text-[12px] mt-1" />}
        {!yoloOn && yoloLocked && (
          <div className="text-[11px] text-muted flex items-center justify-end gap-1 mt-1">
            <Lock size={11} className="shrink-0" />
            {i18nT('pages.settings.securityPanel.yolo_duration_locked')}
          </div>
        )}
        {confirming && !yoloOn && (
          <div className="rounded-md border border-border px-3 py-2 mt-2 text-[12px]">
            <YoloConfirmationText duration={status?.yolo_duration} />
            <div className="flex flex-wrap items-center gap-2 mt-1.5">
              <Btn
                type="button"
                autoFocus
                busy={switching}
                className="text-[12px] bg-card text-danger font-medium focus-visible:outline-2 focus-visible:outline-accent/50"
                onClick={() => { if (dontAsk) yoloAck.remember(); void turnOn() }}
              >
                {i18nT('components.approvalModePicker.enable')}
              </Btn>
              <Btn
                type="button"
                className="text-[12px] text-muted hover:text-text border-none focus-visible:outline-2 focus-visible:outline-accent/50"
                onClick={() => { setConfirming(false); setDontAsk(false) }}
              >
                {i18nT('components.approvalModePicker.cancel')}
              </Btn>
              <label className="flex items-center gap-1 text-[11px] text-muted cursor-pointer ml-auto">
                <input type="checkbox" className="rounded" aria-label={i18nT('components.approvalModePicker.don_t_show_again')} checked={dontAsk} onChange={e => setDontAsk(e.target.checked)} />
                {i18nT('components.approvalModePicker.don_t_show_again')}
              </label>
            </div>
          </div>
        )}
        {toggleError && (
          <ErrorNotice variant="inline" className="mt-2" message={toggleError} askAgent />
        )}
        {yoloAckFailure && (
          <ErrorNotice variant="inline" impact="partial" className="mt-2" message={yoloAckFailure} askAgent />
        )}
      </div>
      {/* data-setting-label: deep-link anchor for the manual registry entry
          (settingsManual.ts) — the highlight hook queries the rendered label. */}
      <div className="flex flex-col gap-1.5" role="radiogroup" aria-label={i18nT('pages.settings.securityPanel.yolo_duration_title')} data-setting-label={i18nT('pages.settings.securityPanel.yolo_duration_title')}>
        {YOLO_DURATION_KEYS.map(k => {
          const selected = current === k
          const disabled = k === 'until_shutdown' && !untilShutdownPermitted
          return (
            <button
              key={k}
              type="button"
              role="radio"
              aria-checked={selected}
              disabled={disabled || save.isPending}
              onClick={() => { if (!disabled && !selected) save.mutate(k) }}
              className={`flex items-center gap-2.5 text-left rounded-md border px-3 py-2 transition-colors bg-transparent cursor-pointer disabled:cursor-not-allowed disabled:opacity-60 ${selected ? 'border-accent bg-accent-subtle' : 'border-border hover:bg-bg-hover'}`}
            >
              <span className="shrink-0">
                {selected ? <CheckCircle2 size={14} className="text-accent" /> : <Circle size={14} className="text-muted" />}
              </span>
              <span className="text-[12px] text-text flex-1">{optionLabel(k)}</span>
              {disabled && (
                <span className="text-[11px] text-muted flex items-center gap-1">
                  <Lock size={11} className="shrink-0" />
                  {i18nT('pages.settings.securityPanel.yolo_duration_locked')}
                </span>
              )}
            </button>
          )
        })}
      </div>
      {/* A pick never shortens or extends a grant already running, which only
          matters while one is. */}
      {activeNote && (
        <div className="text-[11px] text-muted mt-2">{i18nT('pages.settings.securityPanel.yolo_duration_next_activation_note')}</div>
      )}
      {/* Picker-only card, nothing to lose on either: the read failure means the
          highlighted option is the '6h' default rather than what is stored; the
          save failure means the click did not persist. */}
      {cfgError && (
        <ErrorNotice variant="inline" className="mt-1.5" message={i18nT('pages.settings.securityPanel.yolo_duration_load_failed')} askAgent />
      )}
      {save.isError && (
        <ErrorNotice variant="inline" className="mt-1.5" message={i18nT('pages.settings.securityPanel.failed_to_save_yolo_duration')} askAgent />
      )}
    </SettingsCard>
  )
}
