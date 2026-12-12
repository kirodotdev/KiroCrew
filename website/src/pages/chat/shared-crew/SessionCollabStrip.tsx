/** Reports this tab's presence for the open session and says, once, when a
 *  shared-session read fails. It draws nothing otherwise: who is here shows in
 *  the composer's context row (`SessionPresence`), who is typing in the locked
 *  composer (`TypingLockBanner`). */
import { useEffect, useState } from 'react'
import { capabilityUsable, sharedCrewPreviewOn } from '../../../api/sharedCrewUi'
import { knownRelayTeamCrew } from '../../../api/sharedCrewMode'
import { isPermissionRefusal } from '../../../api/apiError'
import ErrorNotice from '../../../components/ErrorNotice'
import { Glass } from '../../../components/Glass'
import {
  useSessionDecisions,
  useSessionPresence,
  useSessionSendState,
  useSessionTypingLease,
  useSharedCrewCapabilities,
  useSharedCrewMode,
  useSharedCrewPeople,
  useSharedCrewViewer,
} from '../../../hooks/sharedCrew/useSharedCrew'
import { usePresenceReporter } from '../../../hooks/sharedCrew/usePresenceReporter'
import { i18nT } from '../../../i18n/t'

/** A composer `input` listener target: the strip tells the reporter about
 *  keystrokes without ever reading what was typed. */
export interface TypingSignal {
  subscribe(listener: () => void): () => void
  /** Fires when the composer's draft is sent, ending this tab's typing. */
  subscribeSent?(listener: (sessionKey: string | null) => void): () => void
}

export function SessionCollabStrip({ sessionKey, typing }: { sessionKey: string | null | undefined; typing?: TypingSignal }) {
  const caps = useSharedCrewCapabilities()
  const { capabilities } = caps
  const presenceOn = capabilityUsable(capabilities.presence)
  const attributionOn = capabilityUsable(capabilities.attribution)
  const viewer = useSharedCrewViewer(presenceOn || attributionOn)
  // Own MessageByline's shared reads here, once per chat even with the sidebar closed.
  // The mode is read with the preview off too: the chat page reads the cached mode
  // (`sharedCrewInUse`, `cachedViewerIds`), and the gateway answers it without a
  // catalogue walk then. People is built for the team surfaces only, so it waits
  // for the preview, as the sidebar does.
  const mode = useSharedCrewMode(attributionOn)
  const people = useSharedCrewPeople(attributionOn && sharedCrewPreviewOn(capabilities))
  const presence = useSessionPresence(sessionKey, presenceOn)
  // Read here so its failure is said once; `useResolvedElsewhere` and `useRaisedBy` use the cache.
  const decisions = useSessionDecisions(sessionKey, attributionOn)
  // The revision this tab's next send is based on (first submit wins). Read for
  // every open session: the host settles every send against it, whichever
  // capabilities the Crew reports, and app or automation sends count too.
  const sendState = useSessionSendState(sessionKey)
  // The same cached read `useComposerTypingLock` locks the composer from; the
  // strip is where its failure shows.
  const typingLease = useSessionTypingLease(sessionKey, presenceOn)
  const { noteTyping, noteSent } = usePresenceReporter(sessionKey, presenceOn)
  useEffect(() => typing?.subscribe(noteTyping), [typing, noteTyping])
  useEffect(() => typing?.subscribeSent?.(noteSent), [typing, noteSent])
  const [closed, setClosed] = useState<Record<string, number>>({})

  // A read refused to this caller (403 `owner_only` to a relay teammate, say) is
  // not a failure to report: the feature is simply not theirs (#32031).
  // With the preview off a failed mode read costs names only on a Crew known to
  // be a relay team Crew, so only there is it said.
  const modeSaid = sharedCrewPreviewOn(capabilities) || knownRelayTeamCrew(mode.data)
  // A closed notice stays hidden until that read succeeds again (a new
  // `dataUpdatedAt`) and then fails, in this session and tab only, not across a
  // reload. The read still retries: react-query marks a failed read stale
  // (`isInvalidated`), so the next window focus asks again, and a reopened socket
  // re-reads every Shared Crew key (`onSharedCrewSocketOpen`).
  const reads = { caps, viewer, ...(modeSaid ? { mode } : {}), people, presence, decisions, sendState, typingLease }
  const failedName = (Object.keys(reads) as (keyof typeof reads)[])
    .find(name => { const q = reads[name]!; return q.isError && !isPermissionRefusal(q.error) && closed[`${sessionKey}:${name}`] !== q.dataUpdatedAt })
  const failed = failedName && reads[failedName]
  if (!sessionKey || !failed || !failedName) return null
  // On the dock's glass at the `thick` step, like the Read aloud bar: bare text
  // lets the transcript scrolling under the dock show through it. No hue: red
  // text on a red-mixed pane falls below AA in some dark palettes.
  return (
    <div className="pt-1.5">
      <Glass variant="chip" thickness="thick" radius={8} className="flex px-3 py-1.5">
        <ErrorNotice message={failed.error instanceof Error ? failed.error.message : i18nT('sharedCrew.session_state_failed')} variant="inline" askAgent testId="session-collab-error" onDismiss={() => { setClosed(c => ({ ...c, [`${sessionKey}:${failedName}`]: failed.dataUpdatedAt })) }} />
      </Glass>
    </div>
  )
}
