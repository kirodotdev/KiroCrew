/**
 * Under the newest post of a Bot's home channel, when no post by the Bot came
 * after it, the Bot is idle, and a turn of the Bot has finished since the post:
 * one quiet line that the Bot has not replied in the channel, with a link to its
 * working transcript (the Bot is not bound to post here). It claims only what
 * the channel shows: it names no reply and points at none, and its link opens
 * the transcript at its end.
 */
import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'

import Clickable from '../../../components/Clickable'
import { useAppSelector } from '../../../store'
import { slotRowByKey } from '../../../store/slotIndex'
import type { Msg } from './botMessagingApi'
import { botMessagingView, useBotMessagingUsers } from './useBotMessaging'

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
  /** The Bot's own chat: whether it runs a turn, and when it last spoke. */
  slotKey: string
  /** The page reads the Bot as idle and waiting on no one. */
  idle: boolean
}) {
  const { t } = useTranslation()
  const { me, name } = useBotMessagingUsers()
  const post = unansweredPost(msgs, bot)
  const slot = useAppSelector(s => (slotKey ? slotRowByKey(s.dashboard.slots, slotKey) : undefined))
  const running = !!slot?.running
  // Anything the Bot runs (another session too) hides the line while it runs.
  const busy = !idle || running
  // A turn of the Bot's OWN chat finished since the post: that chat spoke after
  // it, or this page saw that chat go from running to idle while the post was
  // the newest. Another session ending is no turn in the working transcript.
  const spokeAfter = !!post && Date.parse(slot?.last_agent_ts ?? '') > post.ts
  const [endedAfter, setEndedAfter] = useState<{ slot: string; post: number } | null>(null)
  // Keyed by the chat it was read for, so another Bot's running turn never carries over.
  const wasRunning = useRef<{ slot: string; running: boolean }>({ slot: slotKey, running })
  const postId = post?.id ?? null
  useEffect(() => {
    const prev = wasRunning.current
    if (prev.slot === slotKey && prev.running && !running && postId !== null) setEndedAfter({ slot: slotKey, post: postId })
    wasRunning.current = { slot: slotKey, running }
  }, [slotKey, running, postId])
  const ended = endedAfter?.slot === slotKey && endedAfter.post === post?.id
  if (!post || busy || !(spokeAfter || ended)) return null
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
