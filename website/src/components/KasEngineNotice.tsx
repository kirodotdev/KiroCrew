import { isRelayHostOffline } from '../utils/relayHostOffline'
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, type KasBundleStatus } from '../api/client'
import type { AcpBackendConfig } from '../api/acpBackend'
import { ACP_BACKEND_KAS } from '../api/acpBackend'
import { useOutageFailure } from '../hooks/useOutageFailure'
import { fmtPercent } from '../i18n/format'
import { i18nT } from '../i18n/t'
import { reportForError } from '../utils/errorReport'
import ErrorNotice from './ErrorNotice'
import StatusNotice from './StatusNotice'
import { Btn } from './ui'

/** Same cache entry the Agent Harness engine card reads (`KasBundleCard`). */
const STATUS_QUERY_KEY = ['kas-bundle'] as const

// In their own module so the setup gate reads them without pulling this
// lazily loaded notice into the first bundle.
export { KAS_ENGINE_IDLE_POLL_MS, KAS_ENGINE_INSTALL_POLL_MS } from './kasEnginePoll'
import { KAS_ENGINE_IDLE_POLL_MS, KAS_ENGINE_INSTALL_POLL_MS } from './kasEnginePoll'
import { APP_NOTICE_CLASS } from './appNoticeLayout'

/**
 * App-level notice for Kiro Crew's own KAS engine, mounted beside the sign-in
 * notice. Choosing KAS runs Crew's own engine where kiro-cli cannot run, and the
 * gateway downloads that engine the first time a chat needs it. The download
 * takes a while, and nothing else on screen says why the chat has not started,
 * so this says so while it runs; a failed download says why and how to retry
 * (the gateway's own text names `kirocrew kas install`), with a Retry button,
 * except on a host that cannot run the engine, where it says why and nothing more.
 *
 * Nothing while KAS is not the selected backend, with no install running, or
 * once the engine is installed.
 */
export default function KasEngineNotice() {
  const qc = useQueryClient()
  const [dismissedError, setDismissedError] = useState<string | null>(null)
  const cfgQuery = useQuery<AcpBackendConfig>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
  })
  const kas = cfgQuery.data?.agent?.acp_backend === ACP_BACKEND_KAS
  const statusQuery = useQuery<KasBundleStatus>({
    queryKey: STATUS_QUERY_KEY,
    queryFn: () => api.kasBundleStatus(),
    enabled: kas,
    retry: false,
    refetchInterval: query => (query.state.data?.installing
      ? KAS_ENGINE_INSTALL_POLL_MS
      : KAS_ENGINE_IDLE_POLL_MS),
  })
  const retryMut = useMutation({
    mutationFn: () => api.kasBundleInstall(),
    // A poll still in flight would write the older answer over this one.
    onSuccess: async data => {
      await qc.cancelQueries({ queryKey: STATUS_QUERY_KEY })
      qc.setQueryData(STATUS_QUERY_KEY, data)
    },
  })

  const outageFailure = useOutageFailure(
    statusQuery.isError,
    statusQuery.errorUpdatedAt,
    () => statusQuery.refetch({ cancelRefetch: false }),
  )

  const status = statusQuery.data
  if (!kas) return null
  // A read that failed because the gateway was down (a restart): the offline
  // state already says so, and nothing about the engine is known to be wrong.
  if (outageFailure || isRelayHostOffline(statusQuery.error)) return null
  // A failed status read, with or without an earlier answer cached: the lines
  // below would be stale, so this says the read failed instead.
  if (statusQuery.isError) {
    // Keyed by the error text, not its time: the poll keeps failing while the
    // gateway is down, and each failure must not bring a dismissed banner back.
    const key = `status:${statusQuery.error instanceof Error ? statusQuery.error.message : String(statusQuery.error)}`
    if (dismissedError === key) return null
    return (
      <ErrorNotice
        className={APP_NOTICE_CLASS}
        message={i18nT('pages.developer.kasBundleCard.status_unavailable')}
        report={reportForError(statusQuery.error)}
        read
        askAgent
        onDismiss={() => setDismissedError(key)}
        testId="kas-engine-status-error"
      />
    )
  }
  if (!status) return null

  if (status.installing || retryMut.isPending) {
    const { done, total } = status.progress
    return (
      <StatusNotice
        className={APP_NOTICE_CLASS}
        tone="info"
        message={total > 0
          ? i18nT('components.kasEngineNotice.downloading_progress', { percent: fmtPercent(done / total) })
          : i18nT('components.kasEngineNotice.downloading')}
        testId="kas-engine-downloading"
      />
    )
  }

  const error = status.installed ? '' : status.error
  if (!error || dismissedError === error) return null
  // On a host that cannot run the engine every retry is refused the same way,
  // so the notice explains and offers no Retry.
  const unsupported = Boolean(status.host_unsupported)
  // A Retry the gateway refused (another user's tab, an offline gateway) says so
  // under the install's own error rather than leaving the button looking dead.
  const retryError = retryMut.isError
    ? i18nT('components.kasEngineNotice.retry_failed', {
        reason: retryMut.error instanceof Error ? retryMut.error.message : String(retryMut.error),
      })
    : ''
  return (
    <ErrorNotice
      className={APP_NOTICE_CLASS}
      title={i18nT('components.kasEngineNotice.failed_title')}
      message={retryError ? `${error}\n${retryError}` : error}
      messagePlacement="below"
      actionPlacement="below"
      footer={unsupported ? undefined : (
        <div className="mt-1.5">
          <Btn type="button" primary onClick={() => retryMut.mutate()} data-testid="kas-engine-retry">
            {i18nT('components.kasEngineNotice.retry')}
          </Btn>
        </div>
      )}
      askAgent
      onDismiss={() => setDismissedError(error)}
      testId="kas-engine-failed"
    />
  )
}
