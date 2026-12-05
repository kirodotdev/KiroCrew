import { isPermissionRefusal } from '../api/apiError'
import { parseErrorCode } from './errorReport'

/**
 * True only for the gateway's own `instances_disabled` 403 from
 * `/api/instances`: the one denial a UI treats as "feature off" and leaves
 * silent. That endpoint's other 403s (a non-owner caller, a Slack-origin
 * request) return false, so every caller (the sidebar's
 * embedded-pane notice, the Instances and Remote crew settings panels, the
 * Deploy my crew registry read and the digit-chord shortcuts) shows them as
 * failures or keeps working, never as "feature off".
 *
 * Checked by shape (`status` + `body`) rather than `instanceof ApiError`, so it
 * reads the same field the client's own benign-denial parser keys on.
 */
export function isInstancesDisabledError(error: unknown): boolean {
  if (typeof error !== 'object' || error === null) return false
  const { status, body } = error as { status?: unknown; body?: unknown }
  return status === 403 && typeof body === 'string' && parseErrorCode(body) === 'instances_disabled'
}

/**
 * {@link isInstancesDisabledError}, or the route's `owner_only` refusal to a
 * dashboard caller who is not the owner (a Shared Crew teammate). Both answer
 * the same on every ask and neither is a failure for that page: the top bar
 * shows no crew list for them, and the poll, the focus re-read and the retry
 * stop. The Slack-origin 403 carries no code, so it still reads as a failure.
 */
export function isInstancesUnavailableError(error: unknown): boolean {
  return isInstancesDisabledError(error) || isPermissionRefusal(error)
}

const CREW_LIST_KEYS = new Set([JSON.stringify(['instances']), JSON.stringify(['relay-viewer', 'crews'])])

/**
 * The top bar's crew lists, refused with a permission code. Nothing re-reads
 * them after that but a possible caller change (`api/client.ts`), which asks
 * them again even when they kept an earlier value: no draft sits on them.
 */
export function isRefusedCrewList(q: { queryKey: readonly unknown[]; state: { error: unknown } }): boolean {
  return isPermissionRefusal(q.state.error) && CREW_LIST_KEYS.has(JSON.stringify(q.queryKey))
}

/**
 * `refetchInterval` for the shared `['instances']` poll: once a minute, so
 * token TTLs and connection dots stay current, and not at all while the
 * feature is off or the caller is not the owner. That 403 is an answer,
 * not a failure, and each ask writes a
 * denied row to the gateway's security event log. It is re-read where the
 * answer can change: `RemoteCrewPanel`'s enable action and the reconnect in
 * `hooks/websocket/serverState.ts` invalidate the key, and a reader mounting
 * later still asks. The key's retry and focus rules are `instancesQueryDefaults`
 * in `api/queryClient.ts`; the poll is the viewport's alone.
 */
export const instancesPollInterval = (query: { state: { error?: unknown } }): number | false =>
  isInstancesUnavailableError(query.state.error) ? false : 60_000
