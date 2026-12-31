import { useAppSelector } from '../store'
import { i18nT } from '../i18n/t'
import type { StatusData } from '../types'
import ErrorNotice from './ErrorNotice'

type NotSavingCause = NonNullable<StatusData['data_home_not_saving']>

function titleText(cause: NotSavingCause): string {
  switch (cause) {
    case 'disk_full': return i18nT('components.dataHomeNotSavingNotice.title_disk_full')
    case 'quota': return i18nT('components.dataHomeNotSavingNotice.title_quota')
    case 'read_only': return i18nT('components.dataHomeNotSavingNotice.title_read_only')
  }
}

function messageText(cause: NotSavingCause): string {
  return cause === 'read_only'
    ? i18nT('components.dataHomeNotSavingNotice.message_read_only')
    : i18nT('components.dataHomeNotSavingNotice.message_free_space')
}

/**
 * The gateway's data folder stopped saving (a full disk, a quota, a read-only
 * remount): chats still answer, but their messages live only in memory and are
 * lost if the gateway stops. The status frame carries the persistence
 * watchdog's confirmed cause, so this shows on every page while it lasts and
 * goes away on the frame after saving works again. Not dismissible: it is true
 * until then.
 */
export default function DataHomeNotSavingNotice() {
  const cause = useAppSelector(s => s.dashboard.status?.data_home_not_saving)
  if (cause !== 'disk_full' && cause !== 'quota' && cause !== 'read_only') return null
  return (
    <ErrorNotice
      testId="data-home-not-saving"
      className="mx-3 md:mx-6 mt-4 mb-2 shrink-0"
      impact="blocking"
      title={titleText(cause)}
      message={messageText(cause)}
      noHandoffReason="The chat a hand-off opens could not be saved either: the gateway saves no chat while this notice shows."
    />
  )
}
