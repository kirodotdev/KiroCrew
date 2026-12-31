import { Info } from 'lucide-react'
import { useSharedCrewCapacity } from '../../hooks/sharedCrew/useSharedCrew'
import { i18nT } from '../../i18n/t'
import { isRelayHostOffline } from '../../utils/relayHostOffline'
import { StartNowButton, useStartNowAllowed } from '../chat/shared-crew/StartNowButton'

/** The row's Start now. It reads the capacity query the chat's queued line shares, so a failed refresh warns here too.
 *  The failure shows as a quiet hint on the row; during a gateway outage the connection banner says it instead. */
export function RowStartNow({ slotKey, workId }: { slotKey: string; workId: string | undefined }) {
  const capacity = useSharedCrewCapacity(useStartNowAllowed() && !!workId)
  const hint = capacity.isError && !isRelayHostOffline(capacity.error) ? i18nT('sharedCrew.start_now_capacity_failed') : ''
  return (
    <>
      {hint && (
        <span className="shrink-0 inline-flex text-muted" title={hint} data-testid="row-capacity-hint">
          <Info size={10} aria-hidden />
          <span className="sr-only">{hint}</span>
        </span>
      )}
      <StartNowButton slotKey={slotKey} workId={workId} feedbackOverlay countUnknown={capacity.isError} />
    </>
  )
}
