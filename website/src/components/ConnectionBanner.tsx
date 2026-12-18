import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import ErrorNotice from './ErrorNotice'
import { Btn } from './ui'
import { apiTransport } from '../api/apiTransport'
import { refetchQueriesThatNeverLoaded } from '../api/queryClient'
import {
  claimOutageBanner,
  getTransportOutage,
  retryTransportNow,
  subscribeTransportOutage,
  type TransportOutage,
} from '../api/transportHealth'
import { fmtUnit } from '../i18n/format'
import { i18nT } from '../i18n/t'
import { useLanguageGeneration } from '../i18n/useLanguageGeneration'

/** The cause line: who refused, as far as the response said. */
function causeText(outage: TransportOutage): string {
  switch (outage.cause) {
    case 'relay_rate_limited': return i18nT('components.connectionBanner.cause_relay_rate_limited')
    case 'edge_rate_limited': return i18nT('components.connectionBanner.cause_edge_rate_limited')
    case 'rate_limited': return i18nT('components.connectionBanner.cause_rate_limited')
    case 'relay_offline': return i18nT('components.connectionBanner.cause_relay_offline')
    case 'proxy_unavailable': return i18nT('components.connectionBanner.cause_proxy_unavailable', { status: outage.status })
    case 'network': return i18nT('components.connectionBanner.cause_network')
  }
}

/**
 * The one notice for "the dashboard cannot reach its gateway" (api/transportHealth):
 * the reason, a countdown to the shared retry, and Retry. While it shows, each
 * panel whose read failed the same way shows a quiet wait line instead of its
 * own card (ErrorNotice).
 *
 * `covered`: the shell's offline cover already hides the content and says the
 * connection is down (the socket dropped too), so this stays out of its way.
 *
 * When the wait runs out it sends one probe (`/api/health`, through the same
 * transport, so it is the one read that goes out). A probe or any other request
 * the gateway answers ends the outage, and the reads that failed during it are
 * fetched again.
 */
export default function ConnectionBanner({ covered }: { covered: boolean }) {
  useLanguageGeneration()
  const outage = useSyncExternalStore(subscribeTransportOutage, getTransportOutage)
  const [now, setNow] = useState(() => Date.now())
  const wasDown = useRef(false)
  const probedFor = useRef(0)
  // While this is mounted, notices of the outage step aside for it.
  useEffect(() => claimOutageBanner(), [])

  useEffect(() => {
    if (!outage) {
      if (wasDown.current) {
        wasDown.current = false
        refetchQueriesThatNeverLoaded()
      }
      return
    }
    wasDown.current = true
    const tick = () => {
      const at = Date.now()
      setNow(at)
      if (at >= outage.retryAt && probedFor.current !== outage.retryAt) {
        probedFor.current = outage.retryAt
        void apiTransport.get('/api/health').catch(() => {})
      }
    }
    tick()
    const timer = setInterval(tick, 1_000)
    return () => clearInterval(timer)
  }, [outage])

  if (!outage || covered) return null
  const seconds = Math.ceil((outage.retryAt - now) / 1_000)
  const when = seconds > 0
    ? i18nT('components.connectionBanner.retry_in', { wait: fmtUnit(seconds, 'second') })
    : i18nT('components.connectionBanner.retrying_now')
  return (
    <ErrorNotice
      testId="connection-banner"
      className="mx-3 mt-2 shrink-0"
      impact="partial"
      title={i18nT('components.connectionBanner.title')}
      message={causeText(outage)}
      // Hidden from the live region: a countdown in it would be read out every second.
      footer={<span aria-hidden="true">{when}</span>}
      noHandoffReason="The agent runs behind the gateway this notice says cannot be reached, so the chat a hand-off opens could not run it."
      actions={(
        <Btn type="button" onClick={retryTransportNow}>
          {i18nT('components.connectionBanner.retry')}
        </Btn>
      )}
    />
  )
}
