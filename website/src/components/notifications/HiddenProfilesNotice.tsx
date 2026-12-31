import { X } from 'lucide-react'
import Glass from '../Glass'
import { IconButton } from '../ui'
import { providerLabelFromWire } from '../kasProviderLabel'
import { i18nT } from '../../i18n/t'
import { clearHiddenProfilesNotice, useHiddenProfilesNotice } from '../../lib/hiddenProfilesNotice'

/** A landed sign-in's count, kept outside the screens its completion unmounts. */
export default function HiddenProfilesNotice() {
  const notice = useHiddenProfilesNotice()
  if (!notice) return null
  return (
    <Glass variant="panel" radius={16} role="status" aria-live="polite"
      data-testid="hidden-profiles-notice"
      className="notif-material glass-shadow pointer-events-auto mt-2 block rounded-2xl px-3 py-2.5 text-[13px]">
      <div className="flex items-start gap-2">
        <div className="flex-1 min-w-0 break-words">
          <p className="font-semibold text-text-strong">{i18nT('app.signed_in_with', { provider: providerLabelFromWire(notice.provider) })}</p>
          <p className="mt-1 text-muted">{i18nT('components.kasLogin.choose_profile_hidden', { hidden: notice.hidden })}</p>
        </div>
        <IconButton aria-label={i18nT('components.notifications.notificationBanner.dismiss_notification')} onClick={clearHiddenProfilesNotice}>
          <X size={14} aria-hidden="true" />
        </IconButton>
      </div>
    </Glass>
  )
}
