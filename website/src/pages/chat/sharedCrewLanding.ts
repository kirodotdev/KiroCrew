/**
 * Where the chat page's own fallback to "the first chat" lands on a Shared Crew.
 * A row another person started is theirs to open: the fallback skips it, the
 * way the sidebar's "Started by" filter reads a row (`slotCreatorKey`). A chat
 * the person picked, a link, a stored, hinted or recent chat, and a personal
 * Crew pick exactly as before; the controller only consults this when none of
 * those applies.
 */
import { useEffect, useMemo, useState } from 'react'
import { CREATOR_MINE, CREATOR_UNATTRIBUTED, slotCreatorKey, type CrewModeResponse } from '../../api/sharedCrewMode'
import { capabilityUsable } from '../../api/sharedCrewUi'
import { viewerIdsOf } from '../../hooks/sharedCrew/cachedViewer'
import { useSharedCrewCapabilities, useSharedCrewMode } from '../../hooks/sharedCrew/useSharedCrew'
import type { ChatSlot } from '../../types'
import { FEATURE_PREVIEW_LOCK_WAIT_MS } from '../../utils/editionLocks'
import { lastActivityEpoch } from './sessionOrder'

type LandingRow = Pick<ChatSlot, 'key' | 'attribution' | 'restoring' | 'last_turn_ts' | 'last_ts' | 'created'>

/** The viewer's ids when the Crew is one other people use (`network`), its
 *  sessions carry a creator (the attribution capability is usable) and the mode
 *  names an identified viewer; `null` otherwise, which keeps today's pick. */
export function landingViewerIds(mode: CrewModeResponse | undefined, attributionUsable: boolean): ReadonlySet<string> | null {
  if (!attributionUsable || mode?.mode !== 'network') return null
  const ids = viewerIdsOf(mode)
  return ids.length > 0 ? new Set(ids) : null
}

/** The row the page's fallback opens: the first of *rows* (the auto-open rows,
 *  in list order), skipping, under the gate, every row another person started.
 *  `undefined` when none is left, and the page creates a chat instead.
 *
 *  A gateway that starts lists its chats newest first once it has them all back. Until
 *  then a row stands where it happened to arrive (`restoring`), so the newest is looked for. */
export function firstChatFallback<T extends LandingRow>(listed: readonly T[], viewerIds: ReadonlySet<string> | null): T | undefined {
  const rows = listed.some(row => row.restoring)
    ? [...listed].sort((a, b) => lastActivityEpoch(b) - lastActivityEpoch(a)) : listed
  if (!viewerIds) return rows[0]
  return rows.find(row => {
    const creator = slotCreatorKey(row.attribution, viewerIds)
    return creator === null || creator === CREATOR_MINE || creator === CREATOR_UNATTRIBUTED
  })
}

/** The gate for {@link firstChatFallback}, read through the chat strip's own
 *  mode query (same key, route and argument), so the pick re-runs when it
 *  answers. `waiting` holds while the capabilities read, then the mode read, has
 *  not answered, for at most FEATURE_PREVIEW_LOCK_WAIT_MS; a failed read ends it. */
export function useSharedCrewLanding(): { viewerIds: ReadonlySet<string> | null; waiting: boolean } {
  const caps = useSharedCrewCapabilities()
  const attribution = capabilityUsable(caps.capabilities.attribution)
  const mode = useSharedCrewMode(attribution)
  const unanswered = caps.isPending || (attribution && mode.isPending)
  const [lapsed, setLapsed] = useState(false)
  useEffect(() => {
    if (!unanswered) return
    const bound = setTimeout(() => setLapsed(true), FEATURE_PREVIEW_LOCK_WAIT_MS)
    return () => clearTimeout(bound)
  }, [unanswered])
  const viewerIds = useMemo(() => landingViewerIds(mode.data, attribution), [mode.data, attribution])
  return { viewerIds, waiting: unanswered && !lapsed }
}
