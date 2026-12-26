/**
 * A Bot's home channel on its own page (Feature Preview `bot_messaging`): the
 * page keeps its header, Profile, Dashboard and side panel, and only the message
 * stream under the header comes from the Bot's home channel, an ordinary bot
 * messaging channel with that one Bot in it. Everyone who can open the Bot sees
 * and posts in the same conversation, each message under its author.
 *
 * Around the stream: the Bot's live status line over the composer, and the
 * "Working transcript" switch, which shows the Bot's own chat read only in
 * place of the stream, with the home channel's composer under it.
 */
import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { MessagesSquare, ScrollText } from 'lucide-react'

import { Btn } from '../../../components/ui'
import Clickable from '../../../components/Clickable'
import { DropdownMenuItem } from '../../../components/ui/dropdown-menu'
import ErrorNotice, { HiddenWhileWaiting } from '../../../components/ErrorNotice'
import { useSlotStop } from '../../../chat-core/stop/useSlotStop'
import { StopControls } from '../../../components/chat-input/StopControls'
import { useStopEscapeHatch } from '../../../hooks/useStopEscapeHatch'
import ActivityDock from '../../chat/backgroundTasks/ActivityDock'
import { CONTENT_WIDTH, loadChatConfig, type ChatConfig } from '../../chat/ChatSettings'
import { chatColumnWidth } from '../../chat/contentWidth'
import { useIsMobile } from '../../../hooks/useIsMobile'
import { useAppDispatch, useAppSelector } from '../../../store'
import { slotRowByKey } from '../../../store/slotIndex'
import { selectSlotStreamState } from '../../../store/chatSlice'
import HeaderControl from '../HeaderControl'
import { Conversation, HomeComposer } from './BotMessagingView'
import { BotHomeUnanswered } from './BotHomeUnanswered'
import { botMessagingView, useBotHome, useBotHomeOn, useBotMessagingUsers, useBotMessagingView, useConversation, useOpenChannel } from './useBotMessaging'

/** What the Bot page asks: show the home stream, the Bot's chat (a gateway with
 *  no home channels), or the open's failure with a retry. Once the Bot's own chat
 *  has stood in for a failed open this visit, it stays on screen until the
 *  reader presses Open (*ready*: the channel is there now): no Retry, refetch
 *  or later open swaps it out from under a draft. */
export function useBotHomeStream(bot: string): { channel: string | null; pending: boolean; transcript: boolean; error: Error | null; ready: boolean; ownChat: boolean; retry: () => void } {
  const home = useBotHome(bot)
  const on = useBotHomeOn()
  const { transcript, fallback, ownChat } = useBotMessagingView()
  const standIn = on && !!bot && !home.unsupported && !home.pending && !home.id
  useEffect(() => { if (standIn) botMessagingView.showFallback(bot) }, [standIn, bot])
  if (home.unsupported) return { channel: null, pending: false, transcript: false, error: null, ready: false, ownChat: false, retry: home.retry }
  // The Bot's own chat, editable, after the reader's click put a draft there:
  // shown at once, while the channel still opens too.
  if (on && ownChat === bot && !fallback.includes(bot)) return { channel: null, pending: false, transcript: false, error: null, ready: false, ownChat: true, retry: home.retry }
  if (on && (standIn || fallback.includes(bot))) return { channel: null, pending: false, transcript: false, error: home.id ? null : home.error, ready: !!home.id, ownChat: false, retry: home.retry }
  return { channel: home.id, pending: home.pending, transcript: !!home.id && transcript === bot, error: home.error, ready: false, ownChat: false, retry: home.retry }
}

/** Whether the page header offers the Working transcript switch: over the home
 *  stream, and over the Bot's own chat shown for a draft (pressing it shows
 *  that chat read only). */
export function transcriptSwitchShown(home: { channel: string | null; ownChat: boolean }): boolean {
  return !!home.channel || home.ownChat
}

/** The home channel could not be opened (not a missing route, for one the
 *  server is blocked by policy or not started yet): said above the Bot's own
 *  chat, which the page shows meanwhile, with a retry. Once it opens (*ready*),
 *  one line says so with Open: the chat stays until the reader presses it, and
 *  leaves as any chat does, its draft parked in it, a staged quote dropped. */
export function BotHomeOpenFailed({ bot, error, ready, onRetry }: { bot: string; error: Error | null; ready: boolean; onRetry: () => void }) {
  const { t } = useTranslation()
  const name = useBotMessagingUsers().name(bot)
  if (ready) {
    return (
      <div className="flex flex-wrap items-center gap-2 px-4 pb-2 text-[12.5px] text-muted" role="status" data-testid="bot-home-ready">
        <span className="min-w-0">{t('pages.botMessaging.home_ready', { name })}</span>
        <Btn onClick={() => botMessagingView.openHome(bot)} data-testid="bot-home-ready-open">{t('pages.botMessaging.open_home')}</Btn>
      </div>
    )
  }
  if (!error) return null
  // One plain sentence and Retry: what failed and what shows instead, with no
  // reason on screen.
  const message = error.message || t('pages.botMessaging.read_failed')
  return (
    <div className="flex flex-wrap items-center gap-2 px-4 pb-2" data-testid="bot-home-open-failed">
      {/* No hand-off: it leaves the page, and the Bot chat below would lose its
          staged quote (useMessageQuote keeps it in the pane only). */}
      <ErrorNotice variant="inline" askAgent={false} message={t('pages.botMessaging.home_open_failed', { name })} className="min-w-0" />
      {/* The connection banner owns Retry while the gateway is out. */}
      <HiddenWhileWaiting message={message}>
        <Btn onClick={onRetry} data-testid="bot-home-open-retry">{t('pages.botMessaging.retry')}</Btn>
      </HiddenWhileWaiting>
    </div>
  )
}

/** Over the composer while the Bot works or waits: its live status, its Stop,
 *  or the way to the card it waits on. Idle, it draws nothing. */
function StatusLine({ bot, slotKey, activity, needsYou }: { bot: string; slotKey: string; activity: { kind: string; label: ReactNode }; needsYou: boolean }) {
  const { t } = useTranslation()
  const botName = useBotMessagingUsers().name(bot)
  const working = activity.kind !== 'idle'
  const dispatch = useAppDispatch()
  const paneSlot = useAppSelector(s => (slotKey ? slotRowByKey(s.dashboard.slots, slotKey) : undefined))
  // Stop is the Bot's own chat's: shown only while that slot runs a turn (a wake
  // in another session shows its status here but is not this Stop's). The same
  // press and control as the chat's composer (`useSlotStop`, `StopControls`):
  // soft first, then a pulsing force stop that says it discards queued work.
  // Its phase follows the slot's server stop state, so a remount (the
  // transcript and back, another Bot) never re-arms a plain Stop mid-cancel.
  const ownTurn = !!slotKey && !!paneSlot?.running
  // Live steps to see: a turn of the Bot's own chat, by its slot or by its
  // stream (which a turn the page did not start can reach before the slot
  // row does). A wake or a worker in another session has none there.
  const ownStream = useAppSelector(s => (slotKey ? selectSlotStreamState(s, slotKey) !== 'idle' : false))
  const ownSteps = ownTurn || ownStream
  const stop = useSlotStop({ slotKey, busy: ownTurn, paneSlot, dispatch })
  // A force stop that stalls gives the button back as Force reset, as in the composer.
  const { escaped: killingEscaped } = useStopEscapeHatch(stop.paneStopState)
  return (
    <>
    {/* No hand-off: the home channel composer below holds the reader's unsent
        draft (kept per channel), and Ask the agent leaves the page. */}
    <ErrorNotice variant="inline" askAgent={false} className="mx-4 mt-2" title={stop.stopErrorDetail ? stop.stopError : undefined} message={stop.stopErrorDetail || stop.stopError} onDismiss={stop.dismissStopError} testId="bot-home-stop-error" />
    {/* Only while the Bot works or waits. A turn of its own chat leads to its
        live steps, which show only in the working transcript; a wake in
        another session has none there. */}
    {(needsYou || working) && (
    <div className="flex items-center gap-2 px-4 pt-2 text-[12.5px] text-muted" data-testid="bot-home-status-line" data-working={working || undefined}>
      {needsYou ? (
        // The answer is given in the working transcript, where the cards are:
        // the line opens it at them.
        <>
          <span className="h-2 w-2 shrink-0 rounded-full bg-warn" aria-hidden="true" />
          <Clickable onClick={() => botMessagingView.answerInTranscript(bot)} className="min-w-0 truncate font-medium text-accent hover:underline cursor-pointer" data-testid="bot-home-needs-you">{t('pages.botMessaging.needs_answer', { name: botName })}</Clickable>
        </>
      ) : working && (
        <>
          <span className="h-2 w-2 shrink-0 rounded-full bg-ok animate-pulse motion-reduce:animate-none" aria-hidden="true" />
          <span className="min-w-0 truncate" role="status">{activity.label}</span>
          {ownSteps && activity.kind !== 'stopping' && (!stop.paneStopState || stop.paneStopState === 'idle') && (
            <Clickable onClick={() => botMessagingView.setTranscript(bot)} className="shrink-0 text-accent hover:underline cursor-pointer" data-testid="bot-home-working-open">{t('pages.botMessaging.working_steps')}</Clickable>
          )}
        </>
      )}
      {working && ownTurn && (
        <span className="ml-auto flex shrink-0 items-center gap-1" data-testid="bot-home-stop">
          {/* The armed square says what it does; the later phases say it themselves. */}
          {(!stop.paneStopState || stop.paneStopState === 'idle') && <span className="text-danger" aria-hidden="true" data-testid="bot-home-stop-label">{t('pages.botMessaging.stop')}</span>}
          <StopControls stopState={stop.paneStopState} killingEscaped={killingEscaped} stopWithTap={stop.onStop} guideTarget={false} />
        </span>
      )}
    </div>
    )}
    {/* The Bot's background jobs, with their Stop, Stop all and Hide, above its
        composer as in its chat (docs/decisions/2026-12-21-a-bots-chat-draws-the-background-tasks-bar.md);
        off with that preview. */}
    {slotKey && (
      <div className="max-h-[50svh] overflow-y-auto pt-1" data-testid="bot-home-activity-dock">
        <ActivityDock key={slotKey} slot={slotKey} showSubagents={false} showTasks panelLinks={false} />
      </div>
    )}
    </>
  )
}

/** The Bot page's message stream from its home channel. *activity* is the page's
 *  own reading of what the Bot is doing (the identity pill's line); *covered*:
 *  something lies over the page (the phone roster drawer, an overlay panel), so
 *  nothing counts as read. */
export function BotHomeStream({ bot, slotKey, channelId, topInset, activity, covered = false, needsYou = false }: {
  /** The Bot's own chat: its live turn (Stop) and background jobs. */
  slotKey: string
  /** The Bot's turn waits on an approval or a question only a person answers. */
  needsYou?: boolean
  bot: string
  channelId: string
  topInset: number
  activity: { kind: string; label: ReactNode }
  covered?: boolean
}) {
  // A roster channel over the page hides the stream as the page's own overlays
  // do: nothing under it is read.
  const channelOver = useOpenChannel() !== null
  const hidden = covered || channelOver
  // The Bot chat's own reading measure (Settings > Chat > Content width), read
  // as ChatPane reads it: the messages and the composer keep its columns.
  const [chatConfig, setChatConfig] = useState<ChatConfig>(loadChatConfig)
  useEffect(() => {
    const reload = () => { const next = loadChatConfig(); setChatConfig(prev => JSON.stringify(prev) === JSON.stringify(next) ? prev : next) }
    window.addEventListener('focus', reload)
    window.addEventListener('mc-config-changed', reload)
    return () => { window.removeEventListener('focus', reload); window.removeEventListener('mc-config-changed', reload) }
  }, [])
  const column = chatColumnWidth(CONTENT_WIDTH[chatConfig.contentWidth], chatConfig.contentWidth, chatConfig.messageFontSize, useIsMobile())
  return (
    <div
      className="relative flex h-full min-h-0 min-w-0"
      // The Bot chat's own measure and type size (Settings > Chat), as ChatPane sets them.
      style={{ '--mc-content-width': column.messages, '--mc-input-width': column.input, '--mc-message-font-size': `${chatConfig.messageFontSize}px` } as CSSProperties}
      data-testid="bot-home-stream"
    >
      <Conversation
        channelId={channelId}
        bot={bot}
        covered={hidden}
        home={{
          topInset,
          aboveComposer: <StatusLine bot={bot} slotKey={slotKey} activity={activity} needsYou={needsYou} />,
          belowRows: msgs => <BotHomeUnanswered msgs={msgs} bot={bot} slotKey={slotKey} idle={activity.kind === 'idle' && !needsYou} />,
        }}
      />
    </div>
  )
}

/** The Working transcript switch's tooltip: what the view it leads to shows,
 *  since the two views share one header. */
function transcriptSwitchTip(on: boolean, name: string, t: (key: string, vars?: Record<string, unknown>) => string): string {
  return on ? t('pages.botMessaging.back_to_messages_tip') : t('pages.botMessaging.working_transcript_tip', { name })
}

/** The same switch as a menu row, for a header that holds a linked channel's
 *  chip in the switch's place (`BotLinkedChannels`' `leadRow`). */
export function WorkingTranscriptMenuRow({ bot }: { bot: string }) {
  const { t } = useTranslation()
  const on = useBotMessagingView().transcript === bot
  const name = useBotMessagingUsers().name(bot)
  return (
    <DropdownMenuItem onSelect={() => botMessagingView.setTranscript(on ? null : bot)} title={transcriptSwitchTip(on, name, t)} data-testid="bot-home-transcript-menu-row">
      {on ? <MessagesSquare size={13} className="shrink-0 text-muted" aria-hidden="true" /> : <ScrollText size={13} className="shrink-0 text-muted" aria-hidden="true" />}
      <span className="flex-1">{t(on ? 'pages.botMessaging.back_to_messages' : 'pages.botMessaging.working_transcript')}</span>
    </DropdownMenuItem>
  )
}

/** In the header's top-right spot, beside the Working transcript switch, while
 *  the Bot's own chat is shown for a draft: back to the home channel, whose
 *  own draft is untouched (the chat keeps its draft). */
export function OwnChatBackOpener({ inBar }: { inBar: boolean }) {
  const { t } = useTranslation()
  return (
    <HeaderControl
      inBar={inBar}
      chipClassName="glass-hover flex items-center justify-center gap-1.5 h-8 min-w-8 px-2 sm:px-3 rounded-full shrink-0 text-[12.5px] text-text cursor-pointer"
      barClassName="mc-touch-hit p-2 rounded-md shrink-0 text-text hover:text-text-strong hover:bg-bg-hover cursor-pointer bg-transparent border-none"
      onClick={() => botMessagingView.backToMessages()}
      data-testid="bot-home-own-chat-back"
    >
      <MessagesSquare size={inBar ? 18 : 14} aria-hidden="true" />
      <span className={inBar ? 'sr-only' : 'sr-only sm:not-sr-only'}>{t('pages.botMessaging.back_to_messages')}</span>
    </HeaderControl>
  )
}

/** The header's switch between the home channel and the Bot's working transcript. */
export function WorkingTranscriptOpener({ bot, inBar }: { bot: string; inBar: boolean }) {
  const { t } = useTranslation()
  const { transcript } = useBotMessagingView()
  const name = useBotMessagingUsers().name(bot)
  const on = transcript === bot
  return (
    <HeaderControl
      inBar={inBar}
      chipClassName="glass-hover flex items-center justify-center gap-1.5 h-8 min-w-8 px-2 sm:px-3 rounded-full shrink-0 text-[12.5px] text-text cursor-pointer"
      barClassName="mc-touch-hit p-2 rounded-md shrink-0 text-text hover:text-text-strong hover:bg-bg-hover cursor-pointer bg-transparent border-none"
      onClick={() => botMessagingView.setTranscript(on ? null : bot)}
      title={transcriptSwitchTip(on, name, t)}
      aria-pressed={on}
      data-testid="bot-home-transcript-toggle"
    >
      {/* Back to messages wears the messages icon wherever it shows. */}
      {on ? <MessagesSquare size={inBar ? 18 : 14} aria-hidden="true" /> : <ScrollText size={inBar ? 18 : 14} aria-hidden="true" />}
      {/* On, it says where it leads: back to the home channel. Icon only on a
          narrow window, where the label would run under the identity pill. */}
      <span className={inBar ? 'sr-only' : 'sr-only sm:not-sr-only'}>{t(on ? 'pages.botMessaging.back_to_messages' : 'pages.botMessaging.working_transcript')}</span>
    </HeaderControl>
  )
}

/** How long the answer jump waits for a card: the pane's first page plus the
 *  approval card's fade-in, with room for a slow load. */
const ANSWER_FOCUS_WAIT_MS = 5000

/** Bring the read-only transcript's answer cards (`data-answer-cards`, drawn by
 *  ChatPane) into view and focus the first control in them. Whether one was there. */

function focusAnswerCards(from: HTMLElement | null): boolean {
  // Only this transcript's own pane: another chat on the page (a session in the
  // side panel) marks its question cards the same way.
  const scope: ParentNode = from?.closest('[data-pane-slot]') ?? document
  const cards = Array.from(scope.querySelectorAll<HTMLElement>('[data-answer-cards]'))
  // A card's own control: not a notice's (a restored question notice's Dismiss
  // sits in the same column) and not one still held by its fade-in (`inert`).
  const control = cards
    .flatMap(c => Array.from(c.querySelectorAll<HTMLElement>('button:not([disabled]), input, [role="radio"], [role="option"]')))
    .find(el => !el.closest('[role="alert"], [role="status"], [inert], [data-settling]'))
  if (!control) return false
  control.scrollIntoView?.({ block: 'nearest' })
  control.focus()
  // Done only once focus is there; otherwise the next frame tries again.
  return document.activeElement === control
}

/** The read-only working transcript's footer, in the composer's place: the home
 *  channel's own composer (its draft, its post), under one line that says a
 *  reply goes there, so the reader can answer while watching the steps. Nothing
 *  is sent into the transcript's chat. Opened to answer a waiting card, it takes
 *  the reader to that card once the pane draws it. */
export function TranscriptReadOnlyBar({ bot, channelId }: { bot: string; channelId: string }) {
  const { t } = useTranslation()
  const name = useBotMessagingUsers().name(bot)
  const channel = useConversation(channelId)
  const { answer } = useBotMessagingView()
  const barRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!answer) return
    // The cards draw with the pane, and a card fades in before it takes
    // focus: try every frame, by time and not by count (a fast display runs
    // frames quicker than the fade), until focus lands or the wait runs out.
    const until = performance.now() + ANSWER_FOCUS_WAIT_MS
    let frame = 0
    const step = () => {
      // The reader typing a reply in the box below keeps their focus.
      const typing = !!barRef.current?.contains(document.activeElement)
      if (typing || focusAnswerCards(barRef.current) || performance.now() > until) { botMessagingView.answered(); return }
      frame = requestAnimationFrame(step)
    }
    frame = requestAnimationFrame(step)
    return () => cancelAnimationFrame(frame)
  }, [answer])
  return (
    <div
      ref={barRef}
      // Opaque, as the composer is: the transcript scrolls under the dock.
      className="mx-auto w-full bg-bg"
      style={{ maxWidth: 'var(--mc-input-width, 900px)' }}
      // Text dragged from the transcript lands in the reply box; the pane's
      // read-only drop guard still takes a dropped file.
      onDrop={e => { if (!e.dataTransfer.types.includes('Files')) e.stopPropagation() }}
      data-testid="bot-home-transcript-bar"
    >
      {/* The line names the box under it: none while the channel's row is not read yet. */}
      {channel && <div className="px-4 pt-2 text-[12.5px] text-muted" data-testid="bot-home-transcript-reply-to">{t('pages.botMessaging.transcript_reply_to', { name })}</div>}
      <HomeComposer channelId={channelId} bot={bot} />
    </div>
  )
}

/** A roster row's unread count from the Bot's home channel (`useBotHomeUnread`),
 *  in place of the row's own unread dot while home channels are on. */
export function BotHomeUnreadBadge({ count, testId }: { count: number; testId: string }) {
  const { t } = useTranslation()
  if (count === 0) return <span className="w-2 h-2 shrink-0" aria-hidden="true" data-testid={`${testId}-unread-space`} />
  return (
    <span
      className="shrink-0 rounded-full bg-accent px-1.5 text-[10.5px] font-semibold tabular-nums text-accent-fg"
      role="img"
      aria-label={t('pages.botMessaging.unread_count', { count })}
      data-testid={`${testId}-home-unread`}
    >
      {count}
    </span>
  )
}
