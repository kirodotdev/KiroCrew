import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { ListTree } from 'lucide-react'
import { api } from '../../api/client'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn } from '../../components/ui'
import { durableMessageId } from '../../chat-core/transcript/caughtUpMarker'
import { useAppSelector, useAppStore } from '../../store'
import { selectSlotMessages } from '../../store/chatSlice'
import type { ChatMessage } from '../../types'
import { pickRecap, type SessionSummary } from '../../types/sessionSummary'
import NoticeCard from './NoticeCard'
import { AWAY_MS, loadDismissed, loadLeftAt, saveDismissed, saveLeftAt } from './whereYouLeftOff'

/** The newest row's identity. Loading older history prepends rows, so it leaves this unchanged. */
function tailOf(messages: readonly ChatMessage[]): string {
  const last = messages[messages.length - 1]
  return last ? [last.role, durableMessageId(last) ?? ''].join('\u0000') : ''
}

/** The part of the `/api/config/kirocrew` body the row reads. */
interface SummaryFlagBody { session_summary?: { enabled?: boolean; where_you_left_off?: boolean } }
/** The shared config query, which the app shell already holds. */
const CONFIG_KEY = ['kirocrewConfig']
/** Off until the config says summaries and this row are both on. */
const summariesOn = (body: SummaryFlagBody | undefined) =>
  body?.session_summary?.enabled === true && body.session_summary.where_you_left_off === true

/**
 * One "Where you left off" row at the tail of a chat the person returns to: the
 * session summary's newest live intent, its goal and what is true now, the
 * same recap the sidebar's needs-me card shows (`pickRecap`).
 *
 * While `session_summary.enabled` is off, or the config is not known yet, it
 * reads nothing, keeps no leave time and draws nothing. Otherwise it reads
 * `GET /api/chat/slots/{slot}/summary` under the key the Summary tab uses, once
 * per open, and never generates. It draws nothing while there is no live intent
 * or while the summary is stale. When this open's read fails on an open where
 * the row would show, it draws one inline error instead of a cached recap,
 * unless the copy cached before the open says summaries are off.
 *
 * An open counts as a return when this browser has no record of the chat
 * leaving the screen, when it left at least `AWAY_MS` ago, or when the summary
 * was written after it left and before this open. A reopen soon after leaving shows none, because the
 * person has just seen what the row would repeat. Dismiss hides it in this chat
 * until a newer summary exists.
 *
 * The host mounts it once per opened chat (`key={slot}`). It shows only while
 * the transcript is as the person found it: a chat that is busy when it opens
 * shows none, and the row goes for the rest of the visit once the chat gets
 * busy or a new row lands, because the person then reads that new part itself.
 */
export default function WhereYouLeftOffRow({ slot, busy }: {
  slot: string
  /** A turn runs, or the gateway is writing a catch-up row: the transcript is about to move on. */
  busy: boolean
}) {
  const { t } = useTranslation()
  const store = useAppStore()
  const queryClient = useQueryClient()
  const { data: config } = useQuery<SummaryFlagBody>({ queryKey: CONFIG_KEY, queryFn: () => api.kirocrewConfig() })
  const enabled = summariesOn(config)
  const tail = useAppSelector(s => tailOf(selectSlotMessages(s, slot)))
  const [openedTail] = useState(tail)
  // Read before this visit stamps its own leave.
  const [opened] = useState(() => ({ at: Date.now(), leftAt: loadLeftAt(slot) }))
  const [dismissed, setDismissed] = useState(() => loadDismissed(slot))
  const [saveRefused, setSaveRefused] = useState(false)
  const movedOnRef = useRef(false)
  // The chat leaves the screen on a switch to another chat, when the page goes,
  // and when the page hides, which also covers a browser reload or a closed tab.
  useEffect(() => {
    // The flag is read when the chat leaves: summaries can be turned off meanwhile.
    const leave = () => { if (summariesOn(queryClient.getQueryData(CONFIG_KEY))) saveLeftAt(slot, Date.now()) }
    const onVisibility = () => { if (document.visibilityState === 'hidden') leave() }
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      document.removeEventListener('visibilitychange', onVisibility)
      // The host also unmounts the row while the open chat reloads in place (its
      // re-fetch on a return from another page, a click on the open chat), and
      // the chat stays on screen then. That counts as a leave only once this
      // visit has moved on, so the remount keeps the row gone.
      const { activeSlot, slotSwitchTarget } = store.getState().chat
      if (activeSlot === slot && slotSwitchTarget === slot && !movedOnRef.current) return
      leave()
    }
  }, [slot, store, queryClient])
  const changed = busy || tail !== openedTail
  // Latched, so the row stays gone after the turn ends; `changed` hides it in the same render.
  const [latched, setLatched] = useState(false)
  useEffect(() => {
    if (!changed) return
    setLatched(true)
    movedOnRef.current = true
  }, [changed])
  const movedOn = latched || changed
  const { data, isError, isFetchedAfterMount } = useQuery<SessionSummary>({
    queryKey: ['session-summary', slot],
    queryFn: () => api.sessionSummary(slot),
    enabled: enabled && !movedOn,
    // Each open reads again: the dashboard's default staleTime is Infinity, and
    // `stale` can turn true with no summary write to invalidate the entry.
    staleTime: 0,
    refetchOnWindowFocus: false,
    retry: false,
  })
  // Only this open's own successful read counts: a failed read keeps the copy
  // cached before the open, which can be stale by now.
  const fresh = isFetchedAfterMount && !isError && data?.enabled && !data.stale
  const recap = !movedOn && fresh ? pickRecap(data, undefined) : null
  // That cached copy still says whether summaries are on, so a failed read of a
  // feature it says is off draws nothing (fail open, as SidePanel reads the flag).
  const failed = !movedOn && isFetchedAfterMount && isError && data?.enabled !== false
  const generatedAt = data?.generated_at ?? 0
  const { at, leftAt } = opened
  // A summary counts only when it was written while the chat was away. One
  // written during this visit, which the summary event refetches, describes
  // what the person has just seen.
  const writtenAt = generatedAt * 1000
  const returned = leftAt === null || at - leftAt >= AWAY_MS || (writtenAt > leftAt && writtenAt <= at)
  // While off, the side panel's own read of this summary can still fail, and that draws nothing here.
  if (!enabled || !returned || (dismissed !== null && generatedAt <= dismissed)) return null
  if (failed) {
    return (
      <div className="px-4 mx-auto w-full py-1" style={{ maxWidth: 'var(--mc-content-width, 900px)' }} data-testid="where-you-left-off-failed">
        {/* Hand-off on: this row holds no draft, the composer's draft is kept per
            chat, and an in-chat hand-off opens a fresh chat without leaving the page. */}
        <ErrorNotice variant="inline" impact="minor" message={t('pages.chat.sessionSummary.where_you_left_off_failed')} askAgent />
      </div>
    )
  }
  if (!recap) return null
  const dismiss = () => {
    if (!saveDismissed(slot, generatedAt)) {
      setSaveRefused(true)
      return
    }
    setDismissed(generatedAt)
  }
  return (
    <div className="px-4 mx-auto w-full py-1" style={{ maxWidth: 'var(--mc-content-width, 900px)' }} data-testid="where-you-left-off">
      <NoticeCard
        content=""
        tone="info"
        icon={ListTree}
        body={t('pages.chat.sessionSummary.where_you_left_off', { recap: recap.text })}
        action={
          // A link in the line of text, like the other notices' Dismiss: no box, and the card's own color.
          <Btn
            type="button"
            data-testid="where-you-left-off-dismiss"
            className="inline-block p-0 border-0 rounded-none text-inherit hover:bg-transparent whitespace-nowrap underline underline-offset-2 hover:text-text focus-visible:text-text"
            onClick={dismiss}
          >
            {t('app.dismiss')}
          </Btn>
        }
      />
      {/* No hand-off: the browser just refused a storage write, and the chat
          composer's draft is kept in that same storage, so it may be unsaved. */}
      <ErrorNotice variant="inline" message={saveRefused ? t('components.shortcutsModal.save_refused') : null} className="mt-1" />
    </div>
  )
}
