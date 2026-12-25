/**
 * Settings -> Security -> YOLO (the rail's Danger zone): the switch, where YOLO
 * applies (per chat or the whole gateway), and how long it stays on. One of the
 * sections `SecurityPanel.tsx` composes.
 */
import { useEffect, useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { Lock, CheckCircle2, Circle, Clock, Rocket, ShieldCheck } from 'lucide-react'
import { useAppDispatch, useAppSelector } from '../../store'
import { setYoloDuration, sseStatus } from '../../store/dashboardSlice'
import { YoloConfirmationText, YoloUnlockedDenyRulesNote } from '../../components/yoloConfirmation'
import { SettingsCard } from '../../components/settings'
import { Btn } from '../../components/ui'
import { api } from '../../api/client'
import { ApiError } from '../../api/apiError'
import { i18nT } from '../../i18n/t'
import { fmtTimeNumeric } from '../../i18n/format'
import ErrorNotice from '../../components/ErrorNotice'
import InfoTip from '../../components/InfoTip'

/* ── Ad-hoc auto-approve duration ── */

export interface KirocrewCfgShape { agent?: { yolo_duration?: string; apps_allow_third_party?: unknown } }

const YOLO_DURATION_KEYS = ['30m', '1h', '6h', '12h', '24h', 'until_shutdown'] as const
type YoloDurationKey = (typeof YOLO_DURATION_KEYS)[number]

/** Where YOLO applies once on. Per chat first: the narrower one is the default. */
const YOLO_SCOPES = ['chat', 'gateway'] as const
type YoloOnScope = (typeof YOLO_SCOPES)[number]

/** The word the YOLO confirmation asks for, the same in every language. */
const YOLO_WORD = 'YOLO'

/** The scope radio: per chat or the whole gateway. */
function YoloScopeRadio({ value, onChange, disabled }: { value: YoloOnScope; onChange: (v: YoloOnScope) => void; disabled?: boolean }) {
  const title = i18nT('pages.settings.securityPanel.yolo_scope_title')
  return (
    <div className="mt-2">
      <div className="text-[12px] font-medium text-text mb-1">{title}</div>
      <div className="flex flex-col gap-1.5" role="radiogroup" aria-label={title}>
        {YOLO_SCOPES.map(k => {
          const selected = value === k
          return (
            <Btn
              key={k}
              type="button"
              role="radio"
              aria-checked={selected}
              disabled={disabled}
              data-testid={`yolo-scope-${k}`}
              onClick={() => { if (!selected) onChange(k) }}
              className={`flex items-start gap-2.5 text-left px-3 py-2 active:scale-100 disabled:opacity-60 ${selected ? 'border-danger bg-danger/10 hover:bg-danger/10' : ''}`}
            >
              <span className="shrink-0 mt-px">
                {selected ? <CheckCircle2 size={14} className="text-danger" /> : <Circle size={14} className="text-muted" />}
              </span>
              <span className="flex flex-col min-w-0 flex-1">
                <span className="text-[12px] text-text font-medium">
                  {k === 'chat' ? i18nT('pages.settings.securityPanel.yolo_scope_chat') : i18nT('pages.settings.securityPanel.yolo_scope_gateway')}
                </span>
                <span className="text-[11px] text-muted">
                  {k === 'chat' ? i18nT('pages.settings.securityPanel.yolo_scope_chat_desc') : i18nT('pages.settings.securityPanel.yolo_scope_gateway_desc')}
                </span>
              </span>
            </Btn>
          )
        })}
      </div>
    </div>
  )
}

/** The YOLO card. Off by default. Turn on asks the YOLO confirmation (the word
 *  YOLO typed every time), with the scope radio preselected on Per
 *  chat, then posts `POST /api/chat/yolo-scope`; it is disabled while the
 *  `approval_modes` policy forbids YOLO. While on, the radio moves YOLO from the
 *  whole gateway to per chat at once, and from per chat to the whole gateway
 *  only through the same typed confirmation; Turn off posts scope `off` and
 *  leaves each chat's own mode.
 *
 *  The duration is how long YOLO lasts once on: from the dashboard, Slack, or
 *  the API, and per chat each chat keeps its own timer. `until_shutdown` is
 *  disabled + lock-badged when an enterprise policy forbids it
 *  (status.yolo_until_shutdown_permitted === false), the same ceiling the
 *  backend clamps at the source.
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

  // An older gateway sends no scope: its `yolo` is the whole-gateway grant.
  const scope = status?.yolo_scope ?? (status?.yolo ? 'gateway' : 'off')
  const yoloOn = scope !== 'off'
  const yoloLocked = (status?.disabled_approval_modes ?? []).includes('yolo')
  const [confirming, setConfirming] = useState(false)
  // The confirmation's typed word: Enable takes only the exact word YOLO.
  const [typed, setTyped] = useState('')
  const [pendingScope, setPendingScope] = useState<YoloOnScope>('chat')
  const [switching, setSwitching] = useState(false)
  const [toggleError, setToggleError] = useState('')
  // YOLO turned on elsewhere (the chat picker, another tab) answers an open
  // confirmation: close it, or it would show again by itself once YOLO ends.
  useEffect(() => {
    if (yoloOn) { setConfirming(false); setTyped(''); setPendingScope('chat') }
  }, [yoloOn])
  // The status the card, the chat picker and the header read, stored the way
  // the shell's own status read stores it, so they all change at once rather
  // than on the next status frame.
  const refreshStatus = () => api.status().then(s => { dispatch(sseStatus(s)) }).catch(() => {})
  /** Post `next` as YOLO's scope; `failed` names the change if it is refused. */
  const setScope = async (next: 'off' | YoloOnScope, failed: string) => {
    setToggleError('')
    setSwitching(true)
    try {
      await api.chatYoloScope(next)
      setConfirming(false)
      setTyped('')
      await refreshStatus()
    } catch (e) {
      let code = ''
      try { code = JSON.parse((e instanceof ApiError ? e.body : '') || '{}')?.code ?? '' } catch { /* not JSON */ }
      setToggleError(code === 'mode_disabled_by_policy' ? i18nT('components.approvalModePicker.mode_disabled_by_policy')
        : code === 'chats_loading' ? i18nT('components.approvalModePicker.chats_loading') : failed)
    }
    setSwitching(false)
  }
  const turnOn = (next: YoloOnScope) => setScope(next, i18nT('pages.settings.securityPanel.yolo_turn_on_failed'))
  // YOLO approves nearly everything, so it is confirmed by typing its name every time.
  const pressTurnOn = () => {
    setToggleError('')
    setConfirming(true)
  }
  const pressTurnOff = () => setScope('off', i18nT('pages.settings.securityPanel.yolo_turn_off_failed'))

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
      {/* One card row: the switch, its confirmation and its notices. */}
      <div>
        <div className="flex items-start gap-3">
          <div className="flex-1 min-w-0">
            <div className="flex items-center gap-1.5 text-[13px] font-semibold text-danger">
              <Rocket size={13} className="shrink-0" />
              {i18nT('components.approvalModePicker.yolo_label')}
            </div>
            <div className="text-[12px] text-text mt-1">{i18nT('components.approvalModePicker.yolo_approves_everything')}</div>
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
        {yoloOn && (
          <YoloScopeRadio
            value={scope === 'gateway' ? 'gateway' : 'chat'}
            disabled={switching}
            onChange={v => {
              // Per chat to Whole gateway widens what YOLO reaches: it asks the
              // typed YOLO confirmation, as turning it on does. Narrowing is direct.
              if (v === 'gateway' && scope !== 'gateway') {
                setToggleError('')
                setPendingScope('gateway')
                setConfirming(true)
                return
              }
              void setScope(v, i18nT('pages.settings.securityPanel.yolo_scope_failed'))
            }}
          />
        )}
        {/* The confirmation below carries the same line while it is open. */}
        {!confirming && <YoloUnlockedDenyRulesNote className="text-[12px] mt-1" />}
        {!yoloOn && yoloLocked && (
          <div className="text-[11px] text-muted flex items-center justify-end gap-1 mt-1">
            <Lock size={11} className="shrink-0" />
            {i18nT('pages.settings.securityPanel.yolo_duration_locked')}
          </div>
        )}
        {confirming && (
          <div className="rounded-md border border-border px-3 py-2 mt-2 text-[12px]">
            <YoloConfirmationText duration={status?.yolo_duration} />
            <YoloScopeRadio value={pendingScope} onChange={setPendingScope} disabled={switching} />
            <label className="block mt-1.5 text-[11px] text-muted">
              {i18nT('pages.settings.securityPanel.yolo_type_to_confirm')}
              <input
                type="text"
                autoFocus
                autoComplete="off"
                spellCheck={false}
                data-testid="yolo-type-confirm"
                aria-label={i18nT('pages.settings.securityPanel.yolo_type_to_confirm')}
                className="block mt-1 w-32 rounded-md border border-border bg-card px-2 py-1 text-[12px] text-text"
                value={typed}
                onChange={e => setTyped(e.target.value)}
              />
            </label>
            <div className="flex flex-wrap items-center gap-2 mt-1.5">
              <Btn
                type="button"
                busy={switching}
                disabled={typed !== YOLO_WORD}
                className="text-[12px] bg-card text-danger font-medium disabled:opacity-60 focus-visible:outline-2 focus-visible:outline-accent/50"
                onClick={() => { if (typed === YOLO_WORD) void turnOn(pendingScope) }}
              >
                {i18nT('components.approvalModePicker.enable')}
              </Btn>
              <Btn
                type="button"
                className="text-[12px] text-muted hover:text-text border-none focus-visible:outline-2 focus-visible:outline-accent/50"
                onClick={() => { setConfirming(false); setTyped('') }}
              >
                {i18nT('components.approvalModePicker.cancel')}
              </Btn>
            </div>
          </div>
        )}
        {toggleError && (
          <ErrorNotice variant="inline" className="mt-2" message={toggleError} askAgent />
        )}
      </div>
      <div className="flex items-center gap-1.5 mt-3 mb-1">
        <div className="text-[12px] font-medium text-text">{i18nT('pages.settings.securityPanel.yolo_duration_title')}</div>
        <InfoTip text={i18nT('pages.settings.securityPanel.yolo_duration_desc')} placement="top" />
      </div>
      {scope === 'chat' && (
        <div className="text-[11px] text-muted mb-1.5">{i18nT('pages.settings.securityPanel.yolo_timer_per_chat')}</div>
      )}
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
