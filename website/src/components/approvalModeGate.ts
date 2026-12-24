import { queryClient as dashboardQueryClient } from '../api/queryClient'
import { useViewerIsNotOwner } from '../hooks/sharedCrew/useSharedCrew'

/**
 * Who may set approval modes beyond the chat in front of them: the mode new
 * chats start on, moving every open chat, and a chat's own YOLO. One gate for
 * the chat menu and Settings > Chat > Sessions, so both change together.
 *
 * A remote session belongs to the other machine, so it never passes here.
 *
 * TODO(#56814): teammates in a session get the same permission settings as the
 * owner. When the All chats route takes teammates, change this check to the
 * one that route uses; today it is the machine owner, as that route requires.
 */
export function useCanSetApprovalModes(
  remote = false,
  /** `false` reads only the cached answer: the Command Bar's root issues no request. */
  { fetch = true }: { fetch?: boolean } = {},
): boolean {
  const { owner } = useViewerIsNotOwner(dashboardQueryClient, fetch)
  return !remote && owner
}
