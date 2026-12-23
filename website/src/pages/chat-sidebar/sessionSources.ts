/** Where the rendered rows come from: the caller's local tabs, live peer rows from
 *  connected crews, and the federated Older Sessions search. */
import { useQuery } from '@tanstack/react-query'
import { useMemo } from 'react'
import { useAppSelector } from '../../store'
import { useRemoteCrewChat } from '../../hooks/usePreviewFlag'
import { api } from '../../api/client'
import type { InstanceView } from '../../api/client'
import { crewGroupsFor, useInstanceSessions } from '../../hooks/useInstanceSessions'
import { slackRowHidden } from '../../lib/crewMode'
import { fmtList } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { isInstancesDisabledError } from '../../utils/instancesDisabled'
import type { ErrorReport } from '../../utils/errorReport'
import { useSelectInstance } from '../../hooks/useSelectInstance'
import { useDebouncedSessionSearchState } from './search'
import type { Slot } from './types'
import { sessionRowIdentity } from './rowIdentity'

/** One identity, so an empty list never re-renders the sidebar. */
const NO_CREWS: readonly InstanceView[] = []

/** Every row this sidebar may show, and the federated Older Sessions search. */
export function useSessionSources({ historyFilter, slotTitleDigest, localSlots, searchScopeId = null }: {
  historyFilter: string
  slotTitleDigest: string
  localSlots: Slot[]
  /** The sidebar search's folder scope, or null: the history search keeps to it too. */
  searchScopeId?: string | null
}) {
  // The Older Sessions pane renders `history`, so the digest refreshes it for
  // every live-row rename and, while scoped, for folder-subtree changes.
  // Federated when any remote instance holds a live connection: the endpoint
  // then also covers every connected instance's sessions (rows tagged with
  // instance_id/_name render a badge and activate that instance's pane).
  // Guarded read: ChatSidebar is rendered by dozens of test harnesses whose
  // partial stores omit the instances slice entirely (unlike the instances-own
  // components, which only ever mount with it).
  const hasWarmInstances = useAppSelector(s => Object.keys(s.instances?.warm ?? {}).length > 0)
  // Live sessions on remote instances, grouped per crew by the sidebar.
  // The flag is read HERE and passed in, so a user who has not opted in issues no
  // per-instance request at all — this component mounts for every dashboard user,
  // so gating the render would gate the rows but not the wire. The SAME switch as
  // "New chat on crew": a chat started on a crew must have a group to return to.
  const instanceSessionsEnabled = useRemoteCrewChat()
  const { result: historySearch, failed: historySearchFailed } = useDebouncedSessionSearchState(
    historyFilter, (rows, scan, semantic) => ({ rows, scan, semantic }), slotTitleDigest, hasWarmInstances, searchScopeId,
  )
  // Both are fields of one state value, so each keeps its identity until the
  // next response lands: no memo needed for downstream dependency arrays.
  const historySearchResults = historySearch?.rows ?? null
  // Set only when THIS machine's scan window left older sessions out of the search.
  const historySearchScan = historySearch?.scan ?? null
  // Set only while the meaning index behind the search is still being built.
  const historySearchSemantic = historySearch?.semantic ?? null
  // Shared ['instances'] cache + shared select-and-maybe-reconnect semantics for
  // activating a remote row. THE ONLY `['instances']` observer in this component:
  // the merged-sessions hook takes this list as a parameter rather than opening a
  // second observer on the same key, because two observers notify the sidebar
  // twice for one cache write and a spurious render landing mid-rename cancels
  // the edit. Enabled for a warm connection OR for the merged-sessions preview,
  // since that preview needs the list even before anything is warm.
  const instancesQuery = useQuery({
    queryKey: ['instances'],
    queryFn: () => api.listInstances(),
    enabled: hasWarmInstances || instanceSessionsEnabled,
  })
  const instancesData = instancesQuery.data?.instances
  // The runners behind this person's own runner chats. Read from the same cache
  // (the viewport's poll fills it, whatever `enabled` says here), and listed with
  // the preview off too: the sessions belong to a chat already in this list.
  const runnerChats = instancesQuery.data?.runner_chats
  const instancesList = useMemo(
    () => (runnerChats?.length ? [...(instancesData ?? []), ...runnerChats] : instancesData ?? []),
    [instancesData, runnerChats],
  )
  const sessionCrews = useMemo(
    () => (instanceSessionsEnabled ? instancesList : runnerChats ?? NO_CREWS),
    [instanceSessionsEnabled, instancesList, runnerChats],
  )
  const crewSessionsShown = instanceSessionsEnabled || sessionCrews.length > 0
  // "The peer list has not answered yet", derived from state this component
  // ALREADY reads. Deliberately NOT `isLoading` / `isFetching`: react-query
  // tracks which result properties a consumer touches, so reading either one
  // subscribes the whole sidebar to fetch-status transitions — including every
  // background refetch — and one such render landing mid-rename blurs the rename
  // textarea and cancels the edit. That is the same failure the hook's deleted
  // `notifyOnChangeProps` workaround was suppressing, and reading `isLoading`
  // here reintroduced it from the other side (caught by
  // `integration/ChatSidebarRenameFocus.integration.test.tsx`, which is why that
  // spec belongs in the local gate for this hook and not only in CI).
  // `data` is already tracked for the list itself and `isError` flips at most
  // once per query lifecycle, so neither adds a new churn source. The error arm
  // matters: without it a permanently failing request would leave the sidebar
  // claiming "checking" forever.
  const instancesUnanswered = instancesData === undefined && !instancesQuery.isError
  const instanceSessions = useInstanceSessions(
    crewSessionsShown, sessionCrews, instanceSessionsEnabled && instancesUnanswered,
  )
  // BOTH reads the merged-sessions preview depends on, collapsed into one error
  // banner. Either can fail, and each used to vanish differently: a failing
  // `['instances']` only flipped `instancesUnanswered` false, so the "checking"
  // line disappeared and the list silently claimed a completeness it did not
  // have; a failing peer read was reduced to a hand-written warn box that threw
  // the peer's own message away. Both are read failures, so both belong in
  // `ErrorNotice` with the hand-off on.
  //
  // `message` is the JOURNAL LOOKUP KEY, so it carries the underlying error text
  // whenever there is one — that is what recovers the failed endpoint, HTTP
  // status and backend `code` (`peer_slots_refused`, `proxy_not_connected`, a 403
  // the user can fix by reconnecting) for the agent. A peer read passes its
  // pinned `report` too: the routine poll refusals are never journaled. The
  // localized sentence rides as `title` beside it, and stands in AS the message
  // only when nothing came back to look up, so the banner is never empty.
  //
  // ONE banner, not two: a failing instances list leaves `instancesList` empty,
  // so no peer query is ever created and `failed` cannot be non-empty at the same
  // time. Reading `instancesQuery.error` adds no render churn beyond the `isError`
  // already read above — both settle at most once per query lifecycle.
  //
  // Gated because this describes the crew rows. With the flag off and no runner
  // chat the sidebar makes no claim about peer sessions, and a new
  // sidebar-wide banner for the pre-existing warm-instance read would be a
  // different feature's decision to make.
  const remoteSessionsError = useMemo((): { title?: string, message: string, report?: ErrorReport } | null => {
    if (!crewSessionsShown) return null
    // The gateway's own "feature off" 403 is routine, not a failed read.
    if (isInstancesDisabledError(instancesQuery.error)) return null
    const say =(sentence: string, detail?: string) => (detail
      ? { title: sentence, message: detail }
      : { message: sentence })
    if (instanceSessionsEnabled && instancesQuery.isError) {
      return say(
        i18nT('pages.chatSidebar.remote_instances_list_unavailable'),
        instancesQuery.error instanceof Error ? instancesQuery.error.message : undefined,
      )
    }
    if (instanceSessions.failed.length > 0) {
      return {
        ...say(
          i18nT('pages.chatSidebar.sessions_from_instance_unavailable', {
            names: fmtList(instanceSessions.failed, { style: 'narrow' }),
          }),
          instanceSessions.failure,
        ),
        report: instanceSessions.failureReport,
      }
    }
    return null
  }, [
    crewSessionsShown, instanceSessionsEnabled, instancesQuery.isError, instancesQuery.error,
    instanceSessions.failed, instanceSessions.failure, instanceSessions.failureReport,
  ])
  // THE RENDERED COLLECTION: every row this sidebar may show, local tabs plus
  // live peer rows. Hoisted to a named memo rather than built inside
  // `filteredSlots` because a collection that exists only inside one memo cannot
  // be reached by anything else, and every other consumer that needed it reached
  // for `localSlots` instead — which is how a filter badge ended up counting a
  // different set than the filter renders. Anything describing what is ON SCREEN
  // reads this; anything that is genuinely about the user's own tabs reads
  // `localSlots`.
  //
  // Row ORDER here is deliberately the raw concatenation: `filteredSlots` owns
  // narrowing and sorting, so duplicating either would give two answers.
  const allRows = useMemo(
    () => {
      if (instanceSessions.rows.length === 0) return localSlots
      // DEDUPE BY IDENTITY, local wins. An adopted session resolves to the same
      // identity as the peer row it was bound from, which is what makes the row
      // transform in place — but it also means both can name the same row for as
      // long as the peer listing is stale, and rendering both would be a duplicate
      // React key on top of a duplicate row. The local slot is the survivor: it is
      // the one with a transcript and a `slot_key`, and it is the authority on a
      // session this machine now drives.
      //
      // The server drops a driven row from the listing too, so this is the second
      // of two guards rather than the only one; it exists because the client's copy
      // of that listing can be older than the binding.
      const local = localSlots as Slot[]
      const seen = new Set(local.map(sessionRowIdentity))
      // A peer's crew members STAY rows here. The local rule (`crewModeView`)
      // leaves a crew member out because its root's Crew panel lists it; a peer's
      // root opens in the crew window, which has no such panel, and the panel reads
      // this gateway's slots and routes, so for a peer's crew member this list is
      // the only way in. The rows keep their `crew_root` stamp for the marks. A
      // peer's Slack conversation its own `slack.show_in_session_list` leaves out
      // is left out here too, unless it waits on the person (`slackRowHidden`).
      const peers = (instanceSessions.rows as unknown as Slot[])
        .filter(row => !seen.has(sessionRowIdentity(row)) && !slackRowHidden(row))
      return peers.length === 0 ? local : [...local, ...peers]
    },
    [localSlots, instanceSessions.rows],
  )
  // The UNFILTERED live slot list, every surface. `localSlots` is what the chat page
  // shows; this is what the gateway has. Read for one purpose -- `creatorAnchors`,
  // the conductor lane's missing creators -- and nowhere else: anything describing
  // what is ON SCREEN reads `allRows`.
  const allLiveSlots = useAppSelector(st => st.dashboard.slots)
  // One sidebar group per crew: every crew in the preview, else the runner chats'.
  // Read off `allRows` so a local slot whose turns run on a crew gives that crew a
  // group even while it is offline.
  const crewGroups = useMemo(
    () => (crewSessionsShown
      ? crewGroupsFor(sessionCrews, allRows, instanceSessions.folders, instanceSessions.folderFailures)
      : []),
    [crewSessionsShown, sessionCrews, allRows, instanceSessions.folders, instanceSessions.folderFailures],
  )
  // `selectInstance` stays for the FEDERATED OLDER-SESSIONS rows the pane renders,
  // which genuinely have nowhere local to go: a history row names a closed
  // session on the peer, with no live peer slot to bind, so switching to that
  // crew's pane IS its outcome. The LIVE peer rows above no longer use it — they
  // adopt (see `adoptPeerSession` in ChatSidebar).
  const { selectInstance } = useSelectInstance(instancesList)
  return {
    historySearchResults, historySearchFailed, historySearchScan, historySearchSemantic, instancesList, instanceSessions, remoteSessionsError,
    allRows, allLiveSlots, selectInstance, crewGroups,
  }
}
