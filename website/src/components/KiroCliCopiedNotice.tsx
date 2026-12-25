import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, type KasBundleStatus } from '../api/client'
import { i18nT } from '../i18n/t'
import ErrorNotice from './ErrorNotice'
import { KiroSignInDialog } from './KiroSignInDialog'
import StatusNotice from './StatusNotice'
import { Btn } from './ui'
import { APP_NOTICE_CLASS } from './appNoticeLayout'

/** Same cache entry the engine notice and the chat's sign-in strip read. */
const STATUS_QUERY_KEY = ['kas-bundle'] as const

/**
 * The one-time banner that a gateway start signed Kiro Crew in with the Kiro CLI
 * account on this computer (`auth/kiro_cli_adopt.py`). The gateway decides who
 * sees it (`kiro_cli_sign_in_copied` on `GET /api/kas-bundle`: the machine owner,
 * after a real copy, while that sign-in is still the one stored, until closed).
 * It names the account: the company sign-in's host
 * (`kiro_cli_sign_in_copied_company`), or an AWS Builder ID when that is empty.
 *
 * **Switch account** opens the same sign-in dialog Settings > Kiro's Switch account
 * opens (`KiroSignInDialog reauth`). Closing records it on the gateway, so no
 * browser shows it again; a failed save shows the error, and closing that brings
 * the banner back.
 */
export default function KiroCliCopiedNotice() {
  const qc = useQueryClient()
  const [hidden, setHidden] = useState(false)
  const [switchOpen, setSwitchOpen] = useState(false)
  const statusQuery = useQuery<KasBundleStatus>({
    queryKey: STATUS_QUERY_KEY,
    queryFn: () => api.kasBundleStatus(),
    retry: false,
  })
  const dismissMut = useMutation({
    mutationFn: () => api.kiroCliCopiedNoticeDismiss(),
    onSuccess: () => {
      qc.setQueryData<KasBundleStatus | undefined>(STATUS_QUERY_KEY, prev =>
        prev ? { ...prev, kiro_cli_sign_in_copied: false } : prev)
    },
    // Not saved: the banner is still owed, so closing the error brings it back.
    onError: () => setHidden(false),
  })
  const dialog = <KiroSignInDialog open={switchOpen} onOpenChange={setSwitchOpen} reauth />
  if (dismissMut.isError) {
    return (
      <ErrorNotice
        className={APP_NOTICE_CLASS}
        message={i18nT('components.kiroCliCopiedNotice.dismiss_failed')}
        askAgent
        onDismiss={() => dismissMut.reset()}
      />
    )
  }
  const shown = statusQuery.data?.kiro_cli_sign_in_copied === true && !hidden
  if (!shown) return switchOpen ? dialog : null
  const company = statusQuery.data?.kiro_cli_sign_in_copied_company ?? ''
  const message = company
    ? i18nT('components.kiroCliCopiedNotice.message_company', { host: company })
    : i18nT('components.kiroCliCopiedNotice.message_builder_id')
  return (
    <>
      <StatusNotice
        className={APP_NOTICE_CLASS}
        tone="info"
        testId="kiro-cli-copied-notice"
        message={message}
        onDismiss={() => {
          setHidden(true)
          dismissMut.mutate()
        }}
        footer={(
          <div className="mt-1.5">
            <Btn
              type="button"
              className="text-[12px]"
              data-testid="kiro-cli-copied-switch-account"
              onClick={() => setSwitchOpen(true)}
            >
              {i18nT('components.kiroCliCopiedNotice.switch_account')}
            </Btn>
          </div>
        )}
      />
      {dialog}
    </>
  )
}
