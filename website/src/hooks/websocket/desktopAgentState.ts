/**
 * The `desktop_agent_state` frame: the gateway's push of the desktop agent's
 * State to the owner's sockets, written into the query entry
 * `api/desktopAgentStateQuery.ts` owns.
 */
import type { QueryClient } from '@tanstack/react-query'
import { DESKTOP_AGENT_STATE_QUERY_KEY, DUPLEX_VOICE_CHOICE_QUERY_KEY, readDesktopAgentState } from '../../api/desktopAgentStateQuery'

export const DESKTOP_AGENT_STATE_FRAME = 'desktop_agent_state'

/** Route one `desktop_agent_state` frame's `data` into the query cache. The
 *  gateway sends the frame as every owner frame, `{"type", "data"}`
 *  (`deliver_ws_host_owners`), with the State as `data`. */
export function handleDesktopAgentStateFrame(queryClient: QueryClient, data: unknown): void {
  const state = readDesktopAgentState(data)
  if (!state) return
  queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state)
  // The owner's voice provider may be another now, or a missing one removed, in another window.
  void queryClient.invalidateQueries({ queryKey: DUPLEX_VOICE_CHOICE_QUERY_KEY })
}
