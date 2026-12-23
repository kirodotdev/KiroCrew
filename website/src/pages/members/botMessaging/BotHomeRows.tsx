/**
 * A Bot's home channel drawn as today's Bot chat (the owner's call, 12-21): the
 * same bubbles, from the same components. The Bot's messages are its chat's
 * gray bubbles on the left (`AssistantMessage` in `CrewmateMessage`, grouped
 * corners along a run), the reader's own are the accent bubbles on the right
 * (`UserMessage`), and the time shows as a line between messages
 * (`CrewmateTimeDivider`). A teammate's message sits on the left as the Bot
 * chat draws a Shared Crew teammate's (an outlined bubble under their name).
 * With more than one person in the channel (a team chat) each left-side run
 * opens with its author's face and name; with one, it reads exactly as today.
 */
import CrewAvatar from '../../../components/CrewAvatar'
import CrewmateTimeDivider, { opensTimeGroup } from '../../../components/chat/CrewmateTimeDivider'
import { crewmateBubbleClass, isCrewmateSpeech, type CrewmateRunPosition } from '../../../components/chat/crewmateBubbles'
import AssistantMessage from '../../chat/AssistantMessage'
import CrewmateMessage from '../../chat/CrewmateMessage'
import UserMessage from '../../chat/UserMessage'
import MarkdownRenderer from '../../../components/MarkdownRenderer'
import MessageErrorBoundary from '../../../components/MessageErrorBoundary'
import { PeerContentCtx } from '../../../components/markdown/contexts'
import type { ChatMessage } from '../../../types'
import type { Msg } from './botMessagingApi'
import { useBotMessagingUsers } from './useBotMessaging'

const iso = (ts: number) => new Date(ts).toISOString()

/** *id*'s name in channel *names* (`Conversation.names`): own string entries
 *  only, so an id such as `constructor` never reads Object's. */
export function channelName(names: Record<string, string> | undefined, id: string): string | undefined {
  const v = names && Object.hasOwn(names, id) ? names[id] : undefined
  return typeof v === 'string' && v ? v : undefined
}

/** Where row *i* sits in its author's run: consecutive messages by one author
 *  group, as a Bot chat groups its replies. A system row breaks a run. */
export function runPosition(msgs: readonly Msg[], i: number): CrewmateRunPosition {
  const same = (j: number) => j >= 0 && j < msgs.length && !msgs[j].system && msgs[j].by === msgs[i].by
  const before = same(i - 1)
  const after = same(i + 1)
  return before ? (after ? 'cont' : 'end') : after ? 'start' : 'single'
}

/** The rows as the chat's time lines read them: the Bot's speech and people's. */
export function asChatRows(msgs: readonly Msg[], bot: string): ChatMessage[] {
  return msgs.map(m => ({ role: m.system ? 'system' : m.by === bot ? 'assistant' : 'user', content: m.text || ' ', ts: iso(m.ts) }) as ChatMessage)
}

/** The Bot's newest reply that it wrote only in its own chat, not in its home
 *  channel. Its turn opens at the newest `user` row before it (the home post as
 *  the chat got it; without one, the newest person's post in *home* before it),
 *  and the reply reached the channel when *bot* posted there at any point since
 *  that opening, before or after the reply's own text (a Bot often closes with
 *  a line after its post). Null when it did, or when no person asked.
 *  shortcut: matched by time, not by turn id (a turn's posts carry none); a
 *  progress post in the same turn counts as the answer, which the Working
 *  transcript switch still reaches. Pair by turn once posts name theirs (#57059).
 *  *at*: the reply's time (ms). */
export function chatOnlyReply(chat: readonly ChatMessage[], home: readonly Msg[], bot: string): { ts: string; mid?: string; at: number } | null {
  for (let i = chat.length - 1; i >= 0; i--) {
    const m = chat[i]
    // Only a reply the transcript draws: a quiet turn's empty row has no target.
    if (!isCrewmateSpeech(m) || typeof m.ts !== 'string') continue
    const at = new Date(m.ts).getTime()
    if (!Number.isFinite(at)) continue
    let opened: number | null = null
    for (let j = i - 1; j >= 0 && opened === null; j--) {
      const u = chat[j]
      if (u.role !== 'user' || typeof u.ts !== 'string') continue
      const t = new Date(u.ts).getTime()
      if (Number.isFinite(t)) opened = t
    }
    const asked = home.filter(h => !h.system && h.by !== bot && h.ts < at)
    if (!asked.length) return null
    const since = opened ?? Math.max(...asked.map(h => h.ts))
    if (home.some(h => !h.system && h.by === bot && h.ts > since)) return null
    const mid = m.meta?.mid
    return { ts: m.ts, at, ...(typeof mid === 'string' && mid ? { mid } : {}) }
  }
  return null
}

function PersonFace({ name, size }: { name: string; size: number }) {
  return (
    <span
      className="shrink-0 grid place-items-center rounded-full bg-info-subtle text-info-text font-semibold"
      style={{ width: size, height: size, fontSize: Math.max(10, Math.round(size * 0.45)) }}
      aria-hidden="true"
    >
      {name.slice(0, 1).toUpperCase()}
    </span>
  )
}

/** A left-side run's opener in a team chat: its author's face and name. */
function Author({ id, name, isBot }: { id: string; name: string; isBot: boolean }) {
  return (
    <div className="mb-1 flex items-center gap-1.5 px-1" data-testid="bot-home-author">
      {isBot ? <CrewAvatar seed={id} size={20} className="shrink-0" /> : <PersonFace name={name} size={20} />}
      <span className="truncate text-[12px] font-semibold leading-5 text-text">{name}</span>
    </div>
  )
}

const HUMAN: Record<string, unknown> = { human: true }

// A channel post is the text a person typed, drawn as another person's text
// (`PeerContentCtx`): plain Markdown, where none of the chat's own markup acts.
// A pasted "[attached_file 1] /path" line, a typed <mcwidget> or <tool_use>,
// raw HTML or an image stays the text it was written as, and code is copy-only.
const content = (m: Msg) => (c: string) => (
  <MessageErrorBoundary rawContent={c}>
    <PeerContentCtx.Provider value={true}>
      <MarkdownRenderer content={c} softBreaks messageTs={iso(m.ts)} />
    </PeerContentCtx.Provider>
  </MessageErrorBoundary>
)

/** One home-channel message, as the Bot chat would draw it. *team*: more than
 *  one person writes here, so left-side runs name their author. *msgs* holds
 *  no system row (the home channel draws none). */
export function HomeRow({ msgs, rows, index, bot, team, names }: {
  /** The channel's own names for its people (`Conversation.names`). */
  names?: Record<string, string>
  msgs: readonly Msg[]
  /** `asChatRows(msgs, bot)`, built once for the list. */
  rows: readonly ChatMessage[]
  index: number
  bot: string
  team: boolean
}) {
  const users = useBotMessagingUsers()
  const { me } = users
  // A teammate is named by the channel, the owner and the Bot by the user list.
  const name = (id: string) => channelName(names, id) ?? users.name(id)
  const m = msgs[index]
  const pos = runPosition(msgs, index)
  const opens = pos === 'single' || pos === 'start'
  const time = opensTimeGroup(rows, index) ? <div className="px-4 w-full"><CrewmateTimeDivider ts={iso(m.ts)} /></div> : null
  let row
  if (m.by === bot) {
    row = (
      <CrewmateMessage pos={pos} author={name(bot)}>
        {team && opens && <Author id={bot} name={name(bot)} isBot />}
        <AssistantMessage
          content={m.text}
          isStreaming={false}
          bubbleClassName={crewmateBubbleClass(pos)}
          showFooter={pos === 'single' || pos === 'end'}
          speakerName={name(bot)}
          actionsBeside
          // A channel post: [OPTIONS:] and [GRILL:] lines stay text (no composer here answers them).
          plainMarkers
          messageTs={iso(m.ts)}
        />
      </CrewmateMessage>
    )
  } else if (m.by === me) {
    row = (
      <div className={pos === 'single' || pos === 'start' ? 'mt-3' : 'mt-1.5'}>
        {/* A person's own post: never read a session delivery line off its text. */}
        <UserMessage content={m.text} meta={HUMAN} tone="accent" continuesRun={!opens} messageTs={iso(m.ts)} renderContent={content(m)} hideSteerBadge />
      </div>
    )
  } else {
    // A teammate: on the left, outlined, under their name, as the Bot chat
    // draws a Shared Crew teammate's message.
    row = (
      <div className={`flex flex-col items-start max-w-full ${opens ? 'mt-3' : 'mt-1.5'}`} role="group" aria-label={name(m.by)} data-testid="bot-home-teammate">
        {opens && (team ? <Author id={m.by} name={name(m.by)} isBot={false} /> : <div className="text-[12px] leading-5 text-muted mb-0.5 px-1 truncate max-w-full">{name(m.by)}</div>)}
        <div
          className="message-bubble mc-message-font-scope msg-content px-4 py-2 leading-relaxed rounded-xl flow-root overflow-clip min-w-0 w-fit max-w-full user-bubble user-bubble-other text-text ring-1 ring-inset ring-border-strong forced-colors:border"
          style={{ overflowWrap: 'anywhere', wordBreak: 'break-word', fontSize: 'var(--mc-message-font-size, 14px)' }}
        >
          {content(m)(m.text)}
        </div>
      </div>
    )
  }
  return <>{time}{row}</>
}
