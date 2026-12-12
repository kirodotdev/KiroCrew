/** Whose turn raised a pending approval or question, as one short label for its
 *  card: the teammate's name, spelled as their presence chip is, or the Crew owner. `''` when the viewer raised
 *  it under any id that names them (`useViewerIds`), when the gateway answers it by its approval mode, or on a Crew where
 *  nobody else has joined, so a solo chat shows nothing. `matches` picks the
 *  card's decision by id; `null` looks for none. */
import { isUnknownPrincipal } from '../../../api/sharedCrewUi'
import { displayName } from '../../../api/sharedCrewMode'
import { useSessionDecisions, useTeamAttribution, useViewerIds } from '../../../hooks/sharedCrew/useSharedCrew'

export function useRaisedBy(sessionKey: string | null, matches: ((decisionId: string) => boolean) | null): string {
  const team = useTeamAttribution()
  const viewerIds = useViewerIds(team)
  const items = useSessionDecisions(sessionKey, false).data?.items
  if (!team || !matches || viewerIds.length === 0) return ''
  const decision = items?.find(d => d.state === 'pending' && matches(d.decision_id))
  const who = decision?.initiator
  if (!decision || !who || isUnknownPrincipal(who) || viewerIds.includes(who.id) || decision.settled_by === 'host') return ''
  return displayName(who)
}
