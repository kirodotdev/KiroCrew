/**
 * When the "What's new in your apps" dialog opens, and what closing it records
 * (rfc-app-release-notes §7).
 *
 * - The unseen notes are fetched once, the first time the launch hold is released
 *   (`held` false). A hold that comes back before the dialog opens keeps the fetched
 *   state and opens it once the hold clears again. Once open it stays open until the
 *   person closes it, and it never opens a second time on this page load.
 * - Every app in `baselinePending` gets one `{baseline: true}` post right after the
 *   fetch. Its notes are never shown on that load.
 * - Closing posts, for each app still shown, its shown keys plus its omitted keys.
 *   A post that fails is not retried: those sections show again on the next load,
 *   which is better than losing them.
 * - Muting an app removes its part at once, posts the mute and marks its sections
 *   seen; with no part left the dialog closes once every mute has saved. A mute
 *   that fails is said in the dialog, which then stays open until closed.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import { seenKeysFor, type AppReleaseNotesPart } from './appReleaseNotesData'

/** The listing's query key; one per page load, never refetched. */
export const APP_RELEASE_NOTES_KEY = ['release-notes', 'apps'] as const
/** One app's switch state, read by its Permissions card. */
export const appReleaseNotesStateKey = (name: string) => ['release-notes', 'apps', name] as const

type Phase = 'waiting' | 'open' | 'closed'

export function useAppReleaseNotes(held: boolean) {
  const queryClient = useQueryClient()
  // Latched the first time the hold clears: the one fetch this load makes.
  const [released, setReleased] = useState(false)
  if (!held && !released) setReleased(true)
  const listing = useQuery({
    queryKey: APP_RELEASE_NOTES_KEY,
    queryFn: () => api.releaseNotesApps(),
    enabled: released,
    staleTime: Infinity,
    gcTime: Infinity,
    retry: false,
    refetchOnMount: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })
  // The parts as fetched, then as muted away. Taken from the first answer only, so
  // a later refetch of the same key cannot reopen or refill the dialog.
  const [parts, setParts] = useState<AppReleaseNotesPart[] | null>(null)
  const [phase, setPhase] = useState<Phase>('waiting')
  const [muteFailed, setMuteFailed] = useState('')
  const baselined = useRef(false)
  // Mutes still in flight, and whether one failed: the last part's mute closes the
  // dialog only when every earlier one saved too.
  const mutes = useRef({ pending: 0, failed: false, partsLeft: -1 })
  const data = listing.data
  useEffect(() => {
    if (!data || baselined.current) return
    baselined.current = true
    setParts(data.apps)
    for (const name of data.baselinePending) {
      void api.markReleaseNotesSeen(name, { baseline: true }).catch(() => {})
    }
  }, [data])
  if (phase === 'waiting' && !held && parts !== null && parts.length > 0) setPhase('open')

  const markSeen = useCallback((part: AppReleaseNotesPart) => {
    const keys = seenKeysFor(part)
    if (keys.length) void api.markReleaseNotesSeen(part.name, { keys }).catch(() => {})
  }, [])

  const close = useCallback(() => {
    if (phase !== 'open') return
    setPhase('closed')
    for (const part of parts ?? []) markSeen(part)
  }, [phase, parts, markSeen])

  const mute = useCallback((name: string) => {
    const part = parts?.find(p => p.name === name)
    if (phase !== 'open' || !part) return
    const rest = (parts ?? []).filter(p => p.name !== name)
    setParts(rest)
    markSeen(part)
    mutes.current.pending += 1
    mutes.current.partsLeft = rest.length
    api.muteReleaseNotes(name, true)
      .then(() => { void queryClient.invalidateQueries({ queryKey: appReleaseNotesStateKey(name) }) })
      .catch(() => {
        mutes.current.failed = true
        setMuteFailed(part.displayName)
      })
      .finally(() => {
        mutes.current.pending -= 1
        // With no part left, the dialog closes once every mute has saved; one that
        // failed keeps it open so the notice is read.
        const m = mutes.current
        if (m.partsLeft === 0 && m.pending === 0 && !m.failed) setPhase('closed')
      })
  }, [phase, parts, markSeen, queryClient])

  return { open: phase === 'open', parts: parts ?? [], close, mute, muteFailed }
}
