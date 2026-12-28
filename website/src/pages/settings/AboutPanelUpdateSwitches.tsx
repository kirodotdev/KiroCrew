import { useId } from 'react'
import { SettingsToggle } from '../../components/settings'
import { useAppSelector } from '../../store'
import { gatewayAutoUpdateCopy, useGatewayAutoUpdateEffect } from '../../utils/updateSwitches'
import { autoUpdatePinNote, useGatewayAutoUpdate, type SwitchState } from '../../hooks/useGatewayAutoUpdate'
import { useUpdateRemindersSwitch } from '../../hooks/useUpdateRemindersSwitch'
import ErrorNotice from '../../components/ErrorNotice'
import { reportForError } from '../../utils/errorReport'
import { i18nT } from '../../i18n/t'

/**
 * A switch row's notices: the saved value could not be read (the switch then
 * shows its default), a read failed while the switch shows a value known
 * otherwise (the last value read, or a save's answer), or the write failed or
 * was refused. askAgent on: the switch shows the value still
 * in effect, so nothing is lost by leaving.
 */
function SwitchNotices({ state, unreadable, testIdPrefix, onHandoff }: {
  state: SwitchState
  /** Omitted where another notice on the page already reports the read. */
  unreadable?: string
  testIdPrefix: string
  onHandoff?: () => void
}) {
  const readReport = state.readError ? reportForError(state.readError) : undefined
  return (
    <>
      {unreadable && state.readFailed && (
        <ErrorNotice variant="inline" message={unreadable} report={readReport} askAgent onHandoff={onHandoff}
          testId={`${testIdPrefix}-read-error`} />
      )}
      {state.refreshFailed && (
        <ErrorNotice variant="inline" message={state.refreshFailed} report={readReport}
          askAgent onHandoff={onHandoff} testId={`${testIdPrefix}-refresh-error`} />
      )}
      {state.saveError && (
        <ErrorNotice variant="inline" message={state.saveError} askAgent onHandoff={onHandoff}
          testId={`${testIdPrefix}-save-error`} />
      )}
    </>
  )
}

/**
 * "Remind me about updates" (`dashboard.update_reminders`), on by default. Off
 * hides the top-bar update pill; this page keeps showing the update and its actions, and
 * a required update is shown either way (`hooks/useUpdateReminders`). Drawn in
 * every window: the reminders exist in a browser and in the desktop app alike.
 * Held at the default, on, until the saved value has been read.
 */
export function UpdateRemindersSwitch() {
  const reminders = useUpdateRemindersSwitch()
  return (
    <div className="pt-2.5 border-t border-border">
      <SettingsToggle
        label={i18nT('pages.settings.aboutPanel.remind_me_about_updates')}
        hint={i18nT('pages.settings.aboutPanel.remind_me_about_updates_hint')}
        checked={reminders.checked}
        disabled={reminders.held}
        onChange={reminders.set}
        // A literal, so the settings registry reads the key (`npm run gen:settings`).
        configKey="dashboard.update_reminders"
      />
      <SwitchNotices state={reminders} testIdPrefix="update-reminders"
        unreadable={i18nT('pages.settings.aboutPanel.update_reminders_setting_unavailable')} />
    </div>
  )
}

/**
 * "Update overnight" (`overnight_update`), the one automatic-update switch. One
 * row in every state: what changes with the gateway's `update_auto_effect` is
 * whether the switch can be flipped and the line under it
 * (`gatewayAutoUpdateCopy`), so a verdict that arrives while the row is on
 * screen never swaps it for another element. Where the effect holds it, it
 * reads off, since nothing installs there. Held at the schema default, off,
 * until the saved value has been read. Where config.local.json sets the key,
 * the switch is held and that line says why (`autoUpdatePinNote`): the policy
 * that keeps it there when an edition owns the entry, else how to remove it.
 */
export function GatewayAutoUpdateSwitch({ anchor = true, readOnMount = false, onHandoff, contextNote, sectionHeading, desktopOwned = false }: {
  /** `false` for a copy outside Settings, so deep links land on About's row. */
  anchor?: boolean
  /** Re-read the saved value on every mount, not only once it is 30 s old. */
  readOnMount?: boolean
  onHandoff?: () => void
  /** Optional sub-heading rendered inside the gateway section (below the divider),
   *  before the context note and toggle. Makes the gateway controls visually
   *  separate from the app's own update card above. */
  sectionHeading?: string
  /** Optional context note rendered below the section heading, before the toggle. */
  contextNote?: string
  /** The desktop app updates this install overnight itself (it reads the same
   *  key), so the gateway's own effect neither holds the switch nor notes it. */
  desktopOwned?: boolean
}) {
  // `update_can_apply` answers for `POST /api/update` alone; a managed venv whose
  // policy turns unattended installs off still installs through its own Update.
  const canApply = useAppSelector(s =>
    s.dashboard.status?.update_can_apply === true || s.dashboard.status?.update_auto_manual_only === true)
  const effectCopy = gatewayAutoUpdateCopy(useGatewayAutoUpdateEffect(), { canApply })
  const gw = useGatewayAutoUpdate({ readOnMount })
  // The effect describes the 12-hour staging only: where the overnight update
  // can act anyway (`overnight_update_applies`, an edition's own restart path
  // included), the switch is usable.
  const copy: typeof effectCopy = desktopOwned || gw.applies ? { disabled: false } : effectCopy
  const noteId = useId()
  const pinNoteId = useId()
  // A refusal already says the same thing, through its notice.
  const showPinNote = gw.overlayPinned && !gw.saveError
  const describedBy = [copy.hint ? noteId : '', showPinNote ? pinNoteId : ''].filter(Boolean).join(' ') || undefined
  return (
    <div className="pt-2.5 border-t border-border">
      {sectionHeading && (
        <p className="text-[13px] font-semibold text-text mb-0.5">{sectionHeading}</p>
      )}
      {contextNote && (
        <p className="text-[13px] text-muted mb-2">{contextNote}</p>
      )}
      <SettingsToggle
        label={i18nT('pages.settings.aboutPanel.overnight_update')}
        // What the switch does sits in the tip; why it is held stays on the
        // page, in the line under the row.
        hint={i18nT('pages.settings.aboutPanel.overnight_update_description')}
        // A switch held by the effect cannot install whatever is saved, so it
        // reads off; the saved value comes back if the effect turns to install.
        checked={gw.checked && !copy.disabled}
        disabled={copy.disabled || gw.held || gw.overlayPinned}
        onChange={gw.set}
        configKey="overnight_update"
        describedBy={describedBy}
        anchor={anchor}
      />
      {/* A lock stays on the page: one short line under the row, and the
          switch's accessible description through describedBy. */}
      {(copy.hint || showPinNote) && (
        <p className="text-[12px] text-muted mt-1" data-testid="auto-update-held-line">
          {copy.hint && <span id={noteId} data-testid="auto-update-note">{copy.hint}</span>}
          {copy.hint && showPinNote && ' '}
          {showPinNote && <span id={pinNoteId} data-testid="auto-update-pin-note">{autoUpdatePinNote(gw.overlayPolicy)}</span>}
        </p>
      )}
      <SwitchNotices state={gw} testIdPrefix="auto-update" onHandoff={onHandoff}
        unreadable={i18nT('pages.settings.aboutPanel.auto_update_setting_unavailable')} />
    </div>
  )
}
