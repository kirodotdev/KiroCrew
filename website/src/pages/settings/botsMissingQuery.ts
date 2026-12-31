/**
 * The one read behind "Bots are missing from your settings": the card on
 * Settings > Security. Refreshed by the owner WebSocket event
 * `bots_missing_changed` (and once per reconnect) in `hooks/useWebSocket.ts`;
 * there is no polling. Kept apart from the card so the shell imports only this.
 */
import { useQuery } from '@tanstack/react-query'
import { api, type BotsMissingData } from '../../api/client'
import { retryPolicy } from '../../api/queryClient'
import { isOwnerOnlyRefusal } from '../../components/sessionEnvironmentHooks'

export const BOTS_MISSING_QUERY_KEY = ['bots-missing'] as const

/** The highlight id the gateway's bell note links to
 *  (`/settings/security?highlight=security.bots-missing`), and the card's
 *  `data-setting-id`. Registered in `settingsManual.ts`. */
export const BOTS_MISSING_SETTING_ID = 'security.bots-missing'

export function useBotsMissing() {
  return useQuery<BotsMissingData>({
    queryKey: BOTS_MISSING_QUERY_KEY,
    queryFn: api.botsMissing,
    // A viewer who is not the owner gets the same refusal every time.
    retry: (count, error) => !isOwnerOnlyRefusal(error) && retryPolicy(count, error),
  })
}
