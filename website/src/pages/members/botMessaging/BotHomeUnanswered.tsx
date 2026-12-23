/**
 * Under the newest post of a Bot's home channel, when no post by the Bot came
 * after it and the Bot is idle: one quiet line that the Bot has not replied in
 * the channel, and that its answer may be in its working transcript (the Bot is
 * not bound to post here). It claims only what the channel shows: it names no
 * reply and points at none, and its link opens the transcript at its end.
 */
import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'

import Clickable from '../../../components/Clickable'
import { useAppSelector } from '../../../store'
import { slotRowByKey } from '../../../store/slotIndex'
import type { Msg } from './botMessagingApi'
import { botMessagingView, useBotMessagingUsers } from './useBotMessaging'

/** How long after a post the line may show while no turn of the Bot has ended
 *  since: long enough that it does not flash before the Bot wakes. */
export const UNANSWERED_WAIT_MS = 30_000

/** The newest post, when a person wrote it: no post by the Bot came after it. */
export function unansweredPost(msgs: readonly Msg[], bot: string): Msg | null {
  for (let i = msgs.length - 1; i >= 0; i--) {
    const m = msgs[i]
    if (m.system) continue
    return m.by === bot ? null : m
  }
  return null
}

export function BotHomeUnanswered({ msgs, bot, slotKey, idle }: {
  msgs: readonly Msg[]
  bot: string
  /** The Bot's own chat: whether it runs a turn now. */
  slotKey: string
  /** The page reads the Bot as idle and waiting on no one. */
  idle: boolean
}) {
  const { t } = useTranslation()
  const { me, name } = useBotMessagingUsers()
  const post = unansweredPost(msgs, bot)
  const running = useAppSelector(s => !!(slotKey && slotRowByKey(s.dashboard.slots, slotKey)?.running))
  const busy = !idle || running
  // A turn of the Bot that ended while this post was the newest.
  const [endedAfter, setEndedAfter] = useState<number | null>(null)
  const wasBusy = useRef(busy)
  const postId = post?.id ?? null
  useEffect(() => {
    if (wasBusy.current && !busy && postId !== null) setEndedAfter(postId)
    wasBusy.current = busy
  }, [busy, postId])
  // Or the fixed wait since the post, for a Bot that never woke on it.
  const due = post ? post.ts + UNANSWERED_WAIT_MS : 0
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!due) return
    const left = due - Date.now()
    if (left <= 0) { setNow(Date.now()); return }
    const timer = setTimeout(() => setNow(Date.now()), left)
    return () => clearTimeout(timer)
  }, [due])
  if (!post || busy || (endedAfter !== post.id && now < due)) return null
  return (
    <div className={`flex pt-1 pb-2 text-[12.5px] text-muted ${post.by === me ? 'justify-end text-right' : ''}`} data-testid="bot-home-unanswered">
      <span className="min-w-0">
        {t('pages.botMessaging.unanswered_here', { name: name(bot) })}{' '}
        {/* Opened at its end, where the newest turn is: it points at no reply. */}
        <Clickable onClick={() => botMessagingView.setTranscript(bot)} className="text-accent hover:underline cursor-pointer" data-testid="bot-home-unanswered-open">
          {t('pages.botMessaging.unanswered_transcript')}
        </Clickable>
      </span>
    </div>
  )
}
