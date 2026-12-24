import { queryClient as dashboardQueryClient } from '../api/queryClient'
import { useViewerClearsOwnerGate, useViewerIsNotOwner } from '../hooks/sharedCrew/useSharedCrew'
import { useAppSelector } from '../store'

/** Settings query param naming the session the chat menu opened Settings from. */
export const APPROVAL_SESSION_PARAM = 'session'

type GateOptions = {
  /** `false` reads only the cached answer: the Command Bar's root issues no request. */
  fetch?: boolean
  /** The session the viewer acts from, for a Shared Crew teammate. */
  sessionKey?: string
}

/**
 * Who may set approval modes beyond the chat in front of them: the mode new
 * chats start on, moving every open chat, and a chat's own YOLO. One gate for
 * the chat menu and Settings > Chat > Sessions, so both change together.
 *
 * The machine owner, and a Shared Crew teammate who is in a session
 * (`sessionKey`, the slot row's `teammate_session`: never a Bot's chat), as the
 * server decides it; the request then names that session, and the server checks
 * it again. A remote session belongs to the other machine, so it never passes.
 *
 * `checkFailed`: the viewer's access check failed with no answer yet, in a session
 * or with none named, so the controls stay hidden and the surface says so (`retry`
 * reads it again).
 * `teammate`: the gate is open for a teammate, not the owner: the new-chat default
 * then moves only with an All chats press from that session.
 */
export function useApprovalModeGate(remote = false, { fetch = true, sessionKey = '' }: GateOptions = {}) {
  // Both answers explicit: an owner check that failed opens nothing, neither way.
  const ownerCheck = useViewerIsNotOwner(dashboardQueryClient, fetch)
  const { owner, notOwner } = ownerCheck
  const teammateSession = useAppSelector(s => !!sessionKey && s.dashboard.slots?.find(r => r.key === sessionKey)?.teammate_session === true)
  const needed = !remote && notOwner && teammateSession
  const gate = useViewerClearsOwnerGate(dashboardQueryClient, needed && fetch)
  // In a session, or where no session is named (Settings opened directly, which only
  // the owner can use), a failed owner check is a failed access check too: the controls
  // stay closed, the surface says so, and Retry reads the check that failed.
  const ownerCheckFailed = !remote && (teammateSession || !sessionKey) && ownerCheck.failed
  return {
    can: !remote && (owner || (needed && gate.clears)),
    teammate: needed && gate.clears,
    checkFailed: (needed && gate.failed) || ownerCheckFailed,
    retry: ownerCheckFailed ? ownerCheck.retry : gate.retry,
  }
}

/** :func:`useApprovalModeGate`'s answer alone. */
export function useCanSetApprovalModes(remote = false, options: GateOptions = {}): boolean {
  return useApprovalModeGate(remote, options).can
}
