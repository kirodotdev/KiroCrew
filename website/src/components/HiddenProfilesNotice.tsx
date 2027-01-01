import { i18nT } from '../i18n/t'
import { setHiddenProfiles, useHiddenProfiles } from '../lib/hiddenProfilesNotice'
import StatusNotice from './StatusNotice'

/**
 * App-level notice that the last sign-in, made with a code, left Kiro profiles out
 * because they don't allow one. The sign-in screens go away the moment it lands, so
 * it shows here, in every window with a chat a person can sign in from. It stays
 * until dismissed, a sign-out, or the next sign-in, which brings its own count.
 */
export default function HiddenProfilesNotice() {
  const hidden = useHiddenProfiles()
  return (
    <StatusNotice
      className="mx-3 md:mx-6 mt-4 mb-2 shrink-0"
      tone="info"
      message={hidden > 0 ? i18nT('components.kasLogin.choose_profile_hidden', { hidden }) : null}
      onDismiss={() => setHiddenProfiles(0)}
      testId="hidden-profiles-notice"
    />
  )
}
