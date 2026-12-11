import { isPermissionRefusal } from '../api/apiError'
import { parseErrorCode } from './errorReport'

/**
 * True only for the gateway's own `instances_disabled` 403 from
 * `/api/instances`: the one denial a UI treats as "feature off" and leaves
 * silent. That endpoint's other 403s (a non-owner caller, a Slack-origin
 * request) return false, so no caller (the top bar, the sidebar's
 * embedded-pane notice, the Instances and Remote crew settings panels, the
 * Deploy my crew registry read and the digit-chord shortcuts) reads them as
 * "feature off". The top bar and that notice leave an `owner_only` refusal
 * silent on their own (`isPermissionRefusal`: the list is not that person's
 * to read); every other caller shows it as a failure or keeps working.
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
 * `refetchInterval` for the shared `['instances']` poll: once a minute, so
 * token TTLs and connection dots stay current, and not at all while the
 * feature is off or the list refuses this caller (`owner_only`: not the machine
 * owner, such as a Shared Crew teammate). Either 403 is an answer, not a
 * failure, and each ask writes a
 * denied row to the gateway's security event log. It is re-read where the
 * answer can change: `RemoteCrewPanel`'s enable action and the reconnect in
 * `hooks/websocket/serverState.ts` invalidate the key, and a reader mounting
 * later still asks. The key's retry and focus rules are `instancesQueryDefaults`
 * in `api/queryClient.ts`; the poll is the viewport's alone.
 */
export const instancesPollInterval = (query: { state: { error?: unknown } }): number | false =>
  isInstancesDisabledError(query.state.error) || isPermissionRefusal(query.state.error) ? false : 60_000
