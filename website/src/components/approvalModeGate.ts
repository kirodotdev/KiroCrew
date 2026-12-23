import { queryClient as dashboardQueryClient } from '../api/queryClient'
import { useViewerClearsOwnerGate, useViewerIsNotOwner } from '../hooks/sharedCrew/useSharedCrew'
import { useAppSelector } from '../store'

/**
 * Who may set approval modes beyond the chat in front of them: the mode new
 * chats start on, moving every open chat, and a chat's own YOLO. One gate for
 * the chat menu and Settings > Chat > Sessions, so both change together.
 *
 * The machine owner, and a Shared Crew teammate who is in a session
 * (`sessionKey`, the slot row's `teammate_session`: never a Bot's chat), as the
 * server decides it; the request then names that session, and the server checks
 * it again. A remote session belongs to the other machine, so it never passes.
 */
/** Settings query param naming the session the chat menu opened Settings from. */
export const APPROVAL_SESSION_PARAM = 'session'

export function useCanSetApprovalModes(
  remote = false,
  /** `false` reads only the cached answer: the Command Bar's root issues no request. */
  { fetch = true, sessionKey = '' }: { fetch?: boolean; sessionKey?: string } = {},
): boolean {
  const { owner } = useViewerIsNotOwner(dashboardQueryClient, fetch)
  const teammateSession = useAppSelector(s => !!sessionKey && s.dashboard.slots?.find(r => r.key === sessionKey)?.teammate_session === true)
  const gate = useViewerTeammateGate(!remote && !owner && teammateSession, fetch)
  return !remote && (owner || (teammateSession && gate.clears))
}

/** A teammate's own access check, read only when it can matter. `failed` and
 *  `retry` say a read that failed with no answer yet, as `useViewerClearsOwnerGate`. */
export function useViewerTeammateGate(needed: boolean, fetch = true) {
  const gate = useViewerClearsOwnerGate(dashboardQueryClient, needed && fetch)
  return { clears: gate.clears, failed: needed && gate.failed, retry: gate.retry }
}
