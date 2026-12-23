import { queryClient as dashboardQueryClient } from '../api/queryClient'
import { useViewerIsNotOwner } from '../hooks/sharedCrew/useSharedCrew'

/**
 * Who may set approval modes beyond the chat in front of them: the mode new
 * chats start on, moving every open chat, and a chat's own YOLO. One gate for
 * the chat menu and Settings > Chat > Sessions, so both change together.
 *
 * A remote session belongs to the other machine, so it never passes here.
 *
 * The machine owner only: the default it sets is written without a chat, and the
 * All chats route takes a Shared Crew teammate only from a session. In a session
 * the chat menu offers a teammate the chat's own YOLO row on its own check.
 */
export function useCanSetApprovalModes(
  remote = false,
  /** `false` reads only the cached answer: the Command Bar's root issues no request. */
  { fetch = true }: { fetch?: boolean } = {},
): boolean {
  const { owner } = useViewerIsNotOwner(dashboardQueryClient, fetch)
  return !remote && owner
}
