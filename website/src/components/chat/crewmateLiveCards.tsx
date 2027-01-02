/** The live cards in a crewmate's chat (Members page, member-mode slots).
 *
 *  A crewmate's chat draws no tool rows (`filterCrewmateChat`), so the turn
 *  grouping never sees the `browser` or Computer Use call that `TurnBlock`
 *  anchors its card on. This keeps each such call as ONE row per turn and kind,
 *  under its own role, and draws it as the same card the chat page mounts: the
 *  `BrowserLiveCard` (the stream, the step bar, replay, takeover and the sign-in
 *  sheet) and the `ComputerUseLiveCard` (the window it drives). A card is the
 *  person's own view of the work and the place they answer its asks, so it is
 *  not machinery. An MCP App is the same: every call that made one keeps a row
 *  that draws the app alone, without the tool pill. */
import { useEffect, useState } from 'react'
import { browserLiveAnchor, isBrowserToolMessage } from '../../pages/chat/browserLiveRow'
import { isComputerUseToolMessage } from '../../pages/chat/computerUseRow'
import { BrowserLiveCard, ComputerUseLiveCard, SubagentLiveCard, liveCardLoading } from '../../pages/chat/lazyLiveCards'
import { CREWMATE_MCP_APP_ROLE, endsRunTurn, isRecoveryInjection, opensRunTurn, startsNewTurnPart } from '../../pages/chat/groupDisplayItems'
import McpAppSlot from '../../pages/chat/McpAppSlot'
import { showsTurn } from '../../hooks/useComputerUseFrame'
import { isAppPlacedInline, placeAppInline, useAllAppTabs } from '../../hooks/usePanelTabs'
import type { MessageRenderer } from '../../app-sdk/messageRenderers'
import { useAppSelector } from '../../store'
import { mcpAppKey } from '../../store/chatSlice'
import type { ChatMessage } from '../../types'
import { perMessage } from '../../utils/perMessage'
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

/** The row that speaks for a call's MCP App: the backend flags every row of the
 *  call and marks one of them as its lead. */
const isMcpAppLead = (m: ChatMessage): boolean =>
  m.role === 'tool' && m.meta?.mcp_app === true && m.meta?.mcp_app_lead === true

/** One object per message, so the row keeps its key, and the app its iframe,
 *  each time the filter runs. */
const asMcpAppRow = perMessage(m => ({ ...m, role: CREWMATE_MCP_APP_ROLE }))
/** The row of a call whose ID a later app call reused. The store holds one app
 *  per ID, the later one, so this row drops the ID and draws the notice. */
const asPastMcpAppRow = perMessage(m => ({ ...asMcpAppRow(m), meta: { ...m.meta, tool_call_id: undefined } }))

/** `filterCrewmateChat`, plus each turn's first call of each kind as a card row
 *  and each call that made an MCP App as an app row.
 *  Read over the unfiltered rows, so a patrol wake (a nudge or inject row the
 *  chat hides) still ends the turn before it: a card a later turn follows
 *  carries `cardTurnOver`, the "turn complete" `TurnBlock` reads from its turn. */
export function filterCrewmateChatWithLiveCards(messages: ChatMessage[]): ChatMessage[] {
  if (!messages.some(m => isMcpAppLead(m) || CARD_KINDS.some(k => k.isCall(m)))) return filterCrewmateChat(messages)
  const out: ChatMessage[] = []
  const newestApp = new Map(messages.filter(isMcpAppLead).map(m => [m.meta?.tool_call_id, m]))
  // Where this turn's card row of each kind sits in `out`; -1 until it makes that call.
  const cards = CARD_KINDS.map(() => -1)
  // The desktop card of a turn a `recovery` may still take up again.
  let resumable = -1
  // The newest browser card since the last prompt, over or not: a reply cut short ends it too.
  let browserCard = -1
  const mark = (at: number, cardTurnOver: boolean) => { out[at] = { ...out[at], meta: { ...out[at].meta, cardTurnOver } } }
  const endTurn = (kind: number) => {
    if (cards[kind] >= 0) mark(cards[kind], true)
    cards[kind] = -1
  }
  for (const m of withoutFailedWakeRetries(messages)) {
    if (opensRunTurn(m)) {
      cards.forEach((_, kind) => endTurn(kind))
      resumable = browserCard = -1
    }
    // The turn goes on after a cut, and its next `browser` call has a record of its own.
    if (startsNewTurnPart(m)) endTurn(BROWSER)
    if (isRecoveryInjection(m) && resumable >= 0 && cards[DESKTOP] < 0) {
      mark(resumable, false)
      cards[DESKTOP] = resumable
    }
    // A call that made an app is never a card's call, whatever its tool is named.
    const kind = m.meta?.mcp_app === true ? -1 : CARD_KINDS.findIndex(k => k.isCall(m))
    if (kind >= 0) {
      if (cards[kind] < 0) {
        if (kind === BROWSER) {
          if (browserCard >= 0) out[browserCard] = { ...out[browserCard], meta: { ...out[browserCard].meta, cardReplaced: true } }
          browserCard = out.length
        }
        cards[kind] = out.length
        out.push({ ...m, role: CARD_KINDS[kind].role })
      }
    } else if (isMcpAppLead(m)) {
      out.push(newestApp.get(m.meta?.tool_call_id) === m ? asMcpAppRow(m) : asPastMcpAppRow(m))
    } else if (isCrewmateChatRow(m)) {
      out.push(m)
    }
    const end = endsRunTurn(m)
    if (end) {
      endTurn(BROWSER)
      resumable = end === 'resumable' ? cards[DESKTOP] : -1
      endTurn(DESKTOP)
    }
  }
  return out
}

/** Where the host draws an MCP App: in the row, or in its side panel's own tab. */
export interface CrewmateAppHost {
  appInPanel?: boolean | 'pending' | 'refused'
  onOpenApp?: (toolCallId: string) => void
}

function CrewmateMcpApp({ message, sessionKey, appInPanel, onOpenApp }: CrewmateAppHost & { message: ChatMessage; sessionKey: string }) {
  const toolCallId = message.meta?.tool_call_id as string | undefined
  const payload = useAppSelector(s => (toolCallId ? s.chat.mcpApps?.[mcpAppKey(sessionKey, toolCallId)] : undefined))
  // An app whose tab is open stays there when the setting goes off: drawn here too, it would run twice.
  const tabOpen = useAllAppTabs().some(tab => tab.slot === sessionKey && tab.appToolCallId === toolCallId
    && (!tab.appSpoolId || tab.appSpoolId === payload?.spool_id))
  // The render running here. It stays while the thread is confirmed again, since a stop
  // loses its state; no other one starts here then (`waits`).
  const [running, setRunning] = useState<string>()
  const runs = !!payload && payload.spool_id === running
  // An app placed in the chat stays there when the setting goes on, also after its row unmounted.
  const inPanel = tabOpen || (appInPanel === true && !(payload && isAppPlacedInline(payload.spool_id)))
  const waits = appInPanel === 'pending' || (appInPanel === true && !onOpenApp)
  const inline = !!payload && !inPanel && (waits ? runs : appInPanel !== 'refused')
  const next = inline ? payload.spool_id : undefined
  if (next !== running) setRunning(next)
  useEffect(() => { if (next) placeAppInline(next) }, [next])
  if (payload && !inPanel && !inline) return null
  return <McpAppSlot fitView payload={payload} notice server={(message.meta?.mcp_server as string | undefined) || ''} toolCallId={toolCallId} appInPanel={inPanel} onOpenApp={onOpenApp} />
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

/** Draws the card rows and the app rows. A card is the turn's live card while
 *  the slot runs and no later turn has started. */
export function crewmateLiveCardRenderers(sessionKey: string, appHost: CrewmateAppHost = {}): MessageRenderer[] {
  return [
    {
      id: CREWMATE_MCP_APP_ROLE,
      roles: [CREWMATE_MCP_APP_ROLE],
      render: (m, ctx) => ctx.row(<CrewmateMcpApp key={sessionKey} message={m} sessionKey={sessionKey} {...appHost} />),
    },
    {
      id: CREWMATE_BROWSER_ROLE,
      roles: [CREWMATE_BROWSER_ROLE],
      render: (m, ctx) => {
        const anchor = browserLiveAnchor(m)
        const running = ctx.running && !m.meta?.cardTurnOver
        // A replaced card keeps the record it has. Time 0 fits no record, so after a reload
        // it leaves the newest one to the card below, however close the two calls are.
        const anchorTs = m.meta?.cardReplaced ? 0 : anchor.ts
        return ctx.row(<BrowserLiveCard sessionKey={sessionKey} anchorKey={anchor.key} anchorTs={anchorTs} running={running} loading={running ? liveCardLoading : null} />)
      },
    },
    {
      id: CREWMATE_COMPUTER_USE_ROLE,
      roles: [CREWMATE_COMPUTER_USE_ROLE],
      render: (m, ctx) => {
        const anchor = desktopLiveAnchor(m)
        const running = ctx.running && !m.meta?.cardTurnOver
        return ctx.row(<ComputerUseLiveCard sessionKey={sessionKey} anchorKey={anchor.key} anchorTs={anchor.ts} running={running} loading={running ? liveCardLoading : null} />)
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
