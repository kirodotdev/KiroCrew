import { queryClient as dashboardQueryClient } from '../api/queryClient'
import { useViewerIsAdmittedTeammate, useViewerIsNotOwner } from '../hooks/sharedCrew/useSharedCrew'
import { useAppSelector } from '../store'

/**
 * Who may set approval modes beyond the chat in front of them: the mode new
 * chats start on and moving every open chat. One gate for the chat menu and
 * Settings > Chat > Sessions, so both change together.
 *
 * A remote session belongs to the other machine, so it never passes here.
 * The machine owner, and a Shared Crew teammate the gateway says it admits
 * (`/api/auth/me`'s `teammate_admitted`), as the All chats route and the default's
 * save take them; the gateway checks it again at the write.
 */
export function useCanSetApprovalModes(
  remote = false,
  /** `false` reads only the cached answer: the Command Bar's root issues no request. */
  { fetch = true }: { fetch?: boolean } = {},
): boolean {
  const { owner, notOwner } = useViewerIsNotOwner(dashboardQueryClient, fetch)
  const teammate = useViewerIsAdmittedTeammate(dashboardQueryClient, !remote && notOwner && fetch)
  return !remote && (owner || (notOwner && teammate.admitted))
}

/**
 * Who sees a chat's own YOLO row: the machine owner, and a Shared Crew teammate in a
 * session (the slot row's `teammate_session`: never a Bot's chat) whom the gateway
 * says it admits (`/api/auth/me`'s `teammate_admitted`); the pick names that session,
 * and the server checks it again.
 *
 * `checkFailed`: in a teammate's session, the owner check or the teammate's admission
 * check failed with no answer yet, so the row stays hidden and the menu says so
 * (`retry` reads the check that failed again).
 */
export function useChatYoloGate(remote = false, sessionKey = '') {
  const ownerCheck = useViewerIsNotOwner(dashboardQueryClient, true)
  const { owner, notOwner } = ownerCheck
  const teammateSession = useAppSelector(s => !!sessionKey && s.dashboard.slots?.find(r => r.key === sessionKey)?.teammate_session === true)
  const needed = !remote && notOwner && teammateSession
  const admitted = useViewerIsAdmittedTeammate(dashboardQueryClient, needed)
  const ownerFailed = !remote && teammateSession && ownerCheck.failed
  return {
    can: !remote && (owner || (needed && admitted.admitted)),
    checkFailed: ownerFailed || (needed && admitted.failed),
    retry: ownerFailed ? ownerCheck.retry : admitted.retry,
  }
}
