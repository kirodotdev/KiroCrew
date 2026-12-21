/**
 * The YOLO confirmation's text, which Settings > Security's YOLO card shows
 * every time YOLO is turned on.
 */
import { Clock } from 'lucide-react'
import { i18nT } from '../i18n/t'

/** Localized name for a configured ad-hoc duration, so no raw config token
 *  reaches user-facing copy. Static literal keys keep the dead-key and
 *  dynamic-key i18n guards happy. */
function durationLabel(token: string | undefined): string {
  switch (token) {
    case '30m': return i18nT('pages.settings.securityPanel.yolo_duration_30m')
    case '1h': return i18nT('pages.settings.securityPanel.yolo_duration_1h')
    case '12h': return i18nT('pages.settings.securityPanel.yolo_duration_12h')
    case '24h': return i18nT('pages.settings.securityPanel.yolo_duration_24h')
    default: return i18nT('pages.settings.securityPanel.yolo_duration_6h')
  }
}

/** The line every YOLO description carries, in the theme's danger color: YOLO
 *  also passes the denied-command rules that offer an override card, while
 *  floors, the credential and self-protection families and governance-pinned
 *  rules still refuse. */
export function YoloUnlockedDenyRulesNote({ className = '' }: { className?: string }) {
  return <span className={`block text-danger ${className}`}>{i18nT('components.approvalModePicker.yolo_unlocked_deny_rules')}</span>
}

/** What the YOLO confirmation says: everything approved with no card, what
 *  still refuses, and how long it lasts (`duration`, the gateway's
 *  `status.yolo_duration`). */
export function YoloConfirmationText({ duration }: { duration: string | undefined }) {
  return (
    <>
      <p className="font-medium text-text">{i18nT('components.approvalModePicker.yolo_confirm_title')}</p>
      <p className="text-muted mt-0.5">{i18nT('components.approvalModePicker.yolo_approves_everything')}</p>
      <p className="mt-0.5"><YoloUnlockedDenyRulesNote /></p>
      <p className="text-muted mt-1 flex items-center gap-1">
        <Clock size={11} className="shrink-0" />
        {duration === 'until_shutdown'
          ? i18nT('components.approvalModePicker.yolo_expiration_until_shutdown')
          : i18nT('components.approvalModePicker.yolo_expiration_timed', {
              duration: durationLabel(duration),
            })}
      </p>
    </>
  )
}
