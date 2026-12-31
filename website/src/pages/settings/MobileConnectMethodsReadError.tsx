import { useTranslation } from 'react-i18next'
import ErrorNotice from '../../components/ErrorNotice'
import { useMobileConnectMethods } from '../../components/mobileConnectMethods'
import { findReport } from '../../utils/errorReport'

/**
 * Shows a notice with a retry whenever the latest phone-connect methods read
 * failed, whether it was the first read or a refresh. The rail keeps drawing
 * from any cached answer while the notice explains the failed read.
 */
export function MobileConnectMethodsReadError() {
  const { t } = useTranslation()
  const methods = useMobileConnectMethods()
  if (!methods.isError) return null
  // The hand-off is on: nothing is typed here, so it cannot destroy a draft.
  return (
    <ErrorNotice
      askAgent
      className="mb-3"
      impact="partial"
      report={findReport(methods.error?.message)}
      message={t('components.mobileConnect.dialog_load_failed')}
      actions={
        <button type="button" disabled={methods.isFetching} onClick={() => void methods.refetch()}>
          {t('components.mobileConnect.try_again')}
        </button>
      }
    />
  )
}
