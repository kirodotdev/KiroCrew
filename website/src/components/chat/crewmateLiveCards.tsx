/** The live cards in a crewmate's chat (Members page, member-mode slots).
 *
 *  A crewmate's chat draws no tool rows (`filterCrewmateChat`), so the turn
 *  grouping never sees the `browser` or Computer Use call that `TurnBlock`
 *  anchors its card on. This keeps each such call as ONE row per turn and kind,
 *  under its own role, and draws it as the same card the chat page mounts: the
 *  `BrowserLiveCard` (the stream, the step bar, replay, takeover and the sign-in
 *  sheet) and the `ComputerUseLiveCard` (the window it drives). A card is the
 *  person's own view of the work and the place they answer its asks, so it is
 *  not machinery. */
import BrowserLiveCard, { browserLiveAnchor, isBrowserToolMessage } from '../../pages/chat/BrowserLiveCard'
import ComputerUseLiveCard, { SubagentLiveCard, isComputerUseToolMessage } from '../../pages/chat/ComputerUseLiveCard'
import { endsRunTurn, isRecoveryInjection, isTurnEnd, opensRunTurn } from '../../pages/chat/groupDisplayItems'
import { showsTurn } from '../../hooks/useComputerUseFrame'
import type { MessageRenderer } from '../../app-sdk/messageRenderers'
import type { ChatMessage } from '../../types'
import { desktopLiveAnchor, rowOfRun, runAnchor } from '../../pages/chat/turnLiveCards'
import type { DrivingRun } from '../../types/drivingRun'
import { filterCrewmateChat, isCrewmateChatRow, withoutFailedWakeRetries } from './crewmateBubbles'

/** The role a turn's first `browser` call is drawn under in a crewmate's chat. */
export const CREWMATE_BROWSER_ROLE = 'crewmate_browser_live'
/** The role a turn's first Computer Use call is drawn under in a crewmate's chat. */
export const CREWMATE_COMPUTER_USE_ROLE = 'crewmate_computer_use_live'

/** The role the card of a window a sub-agent drives is drawn under in a crewmate's chat. */
export const CREWMATE_AGENT_ROLE = 'crewmate_agent_live'

const CARD_KINDS: { role: string; isCall: (m: ChatMessage) => boolean }[] = [
  { role: CREWMATE_BROWSER_ROLE, isCall: isBrowserToolMessage },
  { role: CREWMATE_COMPUTER_USE_ROLE, isCall: isComputerUseToolMessage },
]
const [BROWSER, DESKTOP] = CARD_KINDS.keys()

/** `filterCrewmateChat`, plus each turn's first call of each kind as a card row.
 *  Read over the unfiltered rows, so a patrol wake (a nudge or inject row the
 *  chat hides) still ends the turn before it: a card a later turn follows
 *  carries `cardTurnOver`, the "turn complete" `TurnBlock` reads from its turn. */
export function filterCrewmateChatWithLiveCards(messages: ChatMessage[]): ChatMessage[] {
  if (!messages.some(m => CARD_KINDS.some(k => k.isCall(m)))) return filterCrewmateChat(messages)
  const out: ChatMessage[] = []
  // Where this turn's card row of each kind sits in `out`; -1 until it makes that call.
  const cards = CARD_KINDS.map(() => -1)
  // The desktop card of a turn a `recovery` may still take up again.
  let resumable = -1
  const mark = (at: number, cardTurnOver: boolean) => { out[at] = { ...out[at], meta: { ...out[at].meta, cardTurnOver } } }
  const endTurn = (kind: number) => {
    if (cards[kind] >= 0) mark(cards[kind], true)
    cards[kind] = -1
  }
  for (const m of withoutFailedWakeRetries(messages)) {
    if (opensRunTurn(m)) {
      cards.forEach((_, kind) => endTurn(kind))
      resumable = -1
    }
    if (isRecoveryInjection(m) && resumable >= 0 && cards[DESKTOP] < 0) {
      mark(resumable, false)
      cards[DESKTOP] = resumable
    }
    const kind = CARD_KINDS.findIndex(k => k.isCall(m))
    if (kind >= 0) {
      if (cards[kind] < 0) {
        cards[kind] = out.length
        out.push({ ...m, role: CARD_KINDS[kind].role })
      }
    } else if (isCrewmateChatRow(m)) {
      out.push(m)
    }
    if (isTurnEnd(m)) endTurn(BROWSER)
    const end = endsRunTurn(m)
    if (end) {
      resumable = end === 'resumable' ? cards[DESKTOP] : -1
      endTurn(DESKTOP)
    }
  }
  return out
}

/** The rows, with one more for each sub-agent of this chat that drove a window: right
 *  below the row that started it (`rowOfRun`). Read over the unfiltered rows, before
 *  `filterCrewmateChatWithLiveCards`: the row that started a run is mostly one this chat
 *  hides, and with nothing drawn above it (a first patrol, a prompt on an older page) the
 *  drawn rows alone would give the run no place. The card carries that row's time, so an
 *  earlier conversation folds with its cards, and is `optimistic`: this page made it, so no
 *  unread marker is saved from it. A run whose row is not loaded gets none, nor one that
 *  ended with nothing to show: each row of this chat is something a person sees. */
export function withAgentCardRows(messages: ChatMessage[], runs: readonly DrivingRun[]): ChatMessage[] {
  if (runs.length === 0) return messages
  const after = new Map<number, ChatMessage[]>()
  for (const run of runs) {
    const at = rowOfRun(messages, run)
    if (at < 0 || !(run.running || showsTurn(run.session, runAnchor(run)))) continue
    const card: ChatMessage = { role: CREWMATE_AGENT_ROLE, content: '', cls: '', ts: messages[at].ts, meta: { clientTs: `agent-live-${run.id}`, optimistic: true, drivingRun: run } }
    after.set(at, [...(after.get(at) ?? []), card])
  }
  return after.size ? messages.flatMap((m, i) => [m, ...(after.get(i) ?? [])]) : messages
}

/** Draws the card rows. Each is the turn's live card while the slot runs and no
 *  later turn has started. *viewOnly*: a read-only transcript's browser card
 *  (`BrowserLiveCardProps.viewOnly`); the Computer Use card only reads already. */
export function crewmateLiveCardRenderers(sessionKey: string, viewOnly = false): MessageRenderer[] {
  return [
    {
      id: CREWMATE_BROWSER_ROLE,
      roles: [CREWMATE_BROWSER_ROLE],
      render: (m, ctx) => {
        const anchor = browserLiveAnchor(m)
        const running = ctx.running && !m.meta?.cardTurnOver
        return ctx.row(<BrowserLiveCard sessionKey={sessionKey} anchorKey={anchor.key} anchorTs={anchor.ts} running={running} viewOnly={viewOnly} />)
      },
    },
    {
      id: CREWMATE_COMPUTER_USE_ROLE,
      roles: [CREWMATE_COMPUTER_USE_ROLE],
      render: (m, ctx) => {
        const anchor = desktopLiveAnchor(m)
        const running = ctx.running && !m.meta?.cardTurnOver
        return ctx.row(<ComputerUseLiveCard sessionKey={sessionKey} anchorKey={anchor.key} anchorTs={anchor.ts} running={running} />)
      },
    },
    {
      id: CREWMATE_AGENT_ROLE,
      roles: [CREWMATE_AGENT_ROLE],
      render: (m, ctx) => {
        const run = m.meta?.drivingRun as DrivingRun
        return ctx.row(<SubagentLiveCard sessionKey={sessionKey} run={run} />)
      },
    },
  ]
}
