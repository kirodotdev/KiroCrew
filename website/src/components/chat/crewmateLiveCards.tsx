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
import ComputerUseLiveCard, { isComputerUseToolMessage } from '../../pages/chat/ComputerUseLiveCard'
import { isTurnEnd, opensRunTurn } from '../../pages/chat/groupDisplayItems'
import type { MessageRenderer } from '../../app-sdk/messageRenderers'
import type { ChatMessage } from '../../types'
import { filterCrewmateChat, isCrewmateChatRow } from './crewmateBubbles'

/** The role a turn's first `browser` call is drawn under in a crewmate's chat. */
export const CREWMATE_BROWSER_ROLE = 'crewmate_browser_live'
/** The role a turn's first Computer Use call is drawn under in a crewmate's chat. */
export const CREWMATE_COMPUTER_USE_ROLE = 'crewmate_computer_use_live'

const CARD_KINDS: { role: string; isCall: (m: ChatMessage) => boolean }[] = [
  { role: CREWMATE_BROWSER_ROLE, isCall: isBrowserToolMessage },
  { role: CREWMATE_COMPUTER_USE_ROLE, isCall: isComputerUseToolMessage },
]

/** `filterCrewmateChat`, plus each turn's first call of each kind as a card row.
 *  Read over the unfiltered rows, so a patrol wake (a nudge or inject row the
 *  chat hides) still ends the turn before it: a card a later turn follows
 *  carries `cardTurnOver`, the "turn complete" `TurnBlock` reads from its turn. */
export function filterCrewmateChatWithLiveCards(messages: ChatMessage[]): ChatMessage[] {
  if (!messages.some(m => CARD_KINDS.some(k => k.isCall(m)))) return filterCrewmateChat(messages)
  const out: ChatMessage[] = []
  // Where this turn's card row of each kind sits in `out`; -1 until it makes that call.
  const cards = CARD_KINDS.map(() => -1)
  const endTurn = () => {
    cards.forEach((at, i) => {
      if (at >= 0) out[at] = { ...out[at], meta: { ...out[at].meta, cardTurnOver: true } }
      cards[i] = -1
    })
  }
  for (const m of messages) {
    if (opensRunTurn(m)) endTurn()
    const kind = CARD_KINDS.findIndex(k => k.isCall(m))
    if (kind >= 0) {
      if (cards[kind] < 0) {
        cards[kind] = out.length
        out.push({ ...m, role: CARD_KINDS[kind].role })
      }
    } else if (isCrewmateChatRow(m)) {
      out.push(m)
    }
    // shortcut: a turn that ends with no reply carries no stats, so a parked
    // turn after it joins its card; a dispatch marker on the row would fix it.
    if (isTurnEnd(m)) endTurn()
  }
  return out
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
        const anchor = browserLiveAnchor(m)
        const running = ctx.running && !m.meta?.cardTurnOver
        return ctx.row(<ComputerUseLiveCard sessionKey={sessionKey} anchorKey={anchor.key} anchorTs={anchor.ts} running={running} />)
      },
    },
  ]
}
