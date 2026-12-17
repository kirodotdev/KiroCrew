/**
 * The YOLO confirmation's acknowledgement and text, shared by the chat
 * approval-mode picker and Settings > Security's YOLO card, so both ask the same
 * question and honour the same "Don't show again".
 *
 * The acknowledgement has two copies: the browser's `mc-yolo-ack` and, for the
 * machine owner only, the gateway record behind `/api/chat/yolo-ack` (an
 * owner-only record the agent cannot write), so a fresh browser profile skips
 * the confirmation too; a Shared Crew teammate and a remote session keep the
 * per-browser copy only.
 */
import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Clock } from 'lucide-react'
import { api } from '../api/client'
import { safeSetItem } from '../utils/safeStorage'
import { queryClient as dashboardQueryClient } from '../api/queryClient'
import { useViewerIsNotOwner } from '../hooks/sharedCrew/useSharedCrew'
import { i18nT } from '../i18n/t'

/** The owner's YOLO acknowledgement as the gateway holds it. */
const YOLO_ACK_QUERY_KEY = ['chat-yolo-ack'] as const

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

/** The acknowledgement read and write behind the YOLO confirmation.
 *
 *  The machine owner's gateway record is read once per page load. Until it
 *  answers, and on any failure, it counts as absent, so the confirmation shows.
 *  The write skips only a known teammate and a remote session: an unanswered
 *  owner check leaves it to the gateway's owner gate. The explicit client is the
 *  dashboard's one cache, so a caller also renders outside the provider.
 *
 *  `onSaveFailed` runs when the gateway write fails, after `saveFailed` is set,
 *  so a surface that closed itself can re-open to report it. */
export function useYoloAcknowledgement({ remote = false, onSaveFailed }: { remote?: boolean; onSaveFailed?: () => void } = {}) {
  const { owner, notOwner, failed: ownerCheckFailed } = useViewerIsNotOwner(dashboardQueryClient)
  const ownerRecord = owner && !remote
  const [saveFailed, setSaveFailed] = useState(false)
  const record = useQuery({
    queryKey: YOLO_ACK_QUERY_KEY,
    queryFn: () => api.yoloAck(),
    enabled: ownerRecord,
    staleTime: Infinity,
    retry: false,
    retryOnMount: false,
    refetchOnMount: false,
    refetchOnWindowFocus: false,
  }, dashboardQueryClient)
  // Read from the cache at pick time, so a click right after the answer sees it.
  const acknowledged = () => !!localStorage.getItem('mc-yolo-ack')
    || (ownerRecord && dashboardQueryClient.getQueryData<{ acknowledged?: unknown }>(YOLO_ACK_QUERY_KEY)?.acknowledged === true)
  const remember = () => {
    safeSetItem('mc-yolo-ack', '1')
    if (notOwner || remote) return
    // A background write: the browser copy above still skips the confirmation
    // here, so the switch neither waits on it nor undoes itself.
    api.setYoloAck(true)
      .then(answer => { setSaveFailed(false); dashboardQueryClient.setQueryData(YOLO_ACK_QUERY_KEY, answer) })
      .catch(() => { setSaveFailed(true); onSaveFailed?.() })
  }
  // A failed read only matters while the confirmation it would have skipped is
  // showing; a failed owner check is a failed read of the record there. The
  // notice names what failed in our own words, never the raw error.
  const failure = (confirmShowing: boolean): string => {
    if (saveFailed) return i18nT('components.approvalModePicker.yolo_ack_save_failed')
    const readFailed = confirmShowing && ((ownerRecord && record.isError) || ownerCheckFailed)
    return readFailed ? i18nT('components.approvalModePicker.yolo_ack_read_failed') : ''
  }
  return { acknowledged, remember, saveFailed, setSaveFailed, failure }
}

/** The line every YOLO description carries, in the theme's danger color: YOLO
 *  also passes the denied-command rules that offer an override card, while
 *  floors, the credential and self-protection families and governance-pinned
 *  rules still refuse. */
export function YoloUnlockedDenyRulesNote({ className = '' }: { className?: string }) {
  return <span className={`block text-danger ${className}`}>{i18nT('components.approvalModePicker.yolo_unlocked_deny_rules')}</span>
}

/** What the YOLO confirmation says: an app-wide setting, every tool
 *  auto-approved in every session, what else it passes, and how long it lasts
 *  (`duration`, the gateway's `status.yolo_duration`). */
export function YoloConfirmationText({ duration }: { duration: string | undefined }) {
  return (
    <>
      <p className="font-medium text-text">{i18nT('components.approvalModePicker.yolo_mode_is_an_app_wide_setting')}</p>
      <p className="text-muted mt-0.5">{i18nT('components.approvalModePicker.all_tools_will_get_auto_approved_across_all_sess')}</p>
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
