/** Transcript frames: stored rows, steer echoes, streamed content and
 *  reasoning, and tool calls, with the attention, recency, voice and
 *  run-status effects each one carries. */
import { useMemo, type MutableRefObject } from 'react'
import type { QueryClient } from '@tanstack/react-query'
import { store, type AppDispatch } from '../../store'
import { markSlotUnread } from '../../store/dashboardSlice'
import { sseChatMessage, appendSlotMessage, setSlotStatusDetail, sseToolActivity, markToolReturned, queueEntryQuote, queueEntryBanner, queueEntryDecisionCard, queueEntryKnowledgeEnvelope, selectSlotToolLog } from '../../store/chatSlice'
import { dispatchMcNotification, APPROVAL_KIND, shouldChimeOnPermissionRow } from '../notificationEvent'
import { chatMessageMarksUnread, isMemberThreadSlot, memberThreadRowMarksUnread, noteMemberThreadRow, unreadWatermarkTs } from '../unreadOnAttention'
import { appsMutingSessions, isSlotMuted } from '../sessionMute'
import { isTerminalErrorRow, noteTurnErrorRow, takeTurnErrored } from '../turnError'
import { noteUnsavedRowTs } from '../../lib/slotReadRelay'
import { emitThemeSound } from '../themeSound'
import { isWindowAway } from '../windowAway'
import { nativeNotificationPermitted, postNativeNotification } from '../../lib/nativeNotify'
import { approvalBannerKey } from '../../types/approvalTarget'
import { i18nT } from '../../i18n/t'
import { isReconcileNote } from '../../lib/noteContract'
import { sanitizeLlmOutput } from '../../utils/sanitize'
import { deriveToolCallTitle } from '../../utils/toolCallTitle'
import { toolReturned } from '../../utils/toolReturned'
import { sessionDisplayTitle } from '../../utils/sessionDisplayTitle'
import { attendArrival, crewWorkerRoot } from './attention'
import { emitToolCall } from './browserEvents'
import type { StreamBuffers } from './streamBuffers'
import { batchedUnlessOpen } from '../../lib/streamBatch'
import type { VoicePlayback } from './voicePlayback'
import { storeFocusedSlot } from '../../lib/storeFocusedSlot'
import type { FrameData } from './frames'
import type { ChatMessage } from '../../types'
import { readRelay } from '../../pages/chat/sessionRelay'
import { messageAuthor } from '../../api/sharedCrewUi'

export interface ChatStreamDeps {
  dispatch: AppDispatch
  queryClient: QueryClient
  buffers: StreamBuffers
  voice: VoicePlayback
  reconnectingRef: MutableRefObject<boolean>
}

export interface ChatStream {
  onChatMessage(data: FrameData): void
  onSteerPush(data: FrameData): void
  onChatChunk(data: FrameData): void
  onChatThinking(data: FrameData): void
  onToolCall(data: FrameData): void
  /** A tool call's effect on its slot's running-status line alone, shared by
   *  `tool_call` and `tool_status`. */
  applyToolStatus(data: FrameData): void
  /** `chat_phase`: a slot this tab does not watch moved to streaming or thinking. */
  onChatPhase(data: FrameData): void
  /** `tool_status`: a tool call on a slot this tab does not watch, or with
   *  `returned: true`, its return. */
  onToolStatus(data: FrameData): void
}

export function useChatStream({ dispatch, queryClient, buffers, voice, reconnectingRef }: ChatStreamDeps): ChatStream {
  return useMemo<ChatStream>(() => ({
    onChatMessage(data) {
      buffers.flushChunks()
      dispatch(batchedUnlessOpen(data.slot, sseChatMessage(data)))
      // Approval-blocked chime for an INTERACTIVE chat. The chat runner
      // parks its turn on this `permission` row and emits no `approval`
      // frame for it (that frame is the coordinator registry's, and chimes
      // on its own), so this row is where the sound is synthesized — the
      // `chat_done` / `question_card` layering: client-side, no feed row,
      // and the OS toast below rides the same gate. The row is delivered once, so one frame is
      // one sound; a row carrying `resolved` — the batch-rejection
      // re-append, or a turn with no budget left to wait, decided before
      // the append — and a reconnect replay stay silent. A Slack post
      // that fails after the row went out retires it via
      // `approval_resolved`; that arrival chime is the accepted residual.
      // A Crew Mode crew member's prompt sounds and toasts like any chat's: the
      // toast's title is the crew member's name, and its conductor's row shows
      // the wait (docs/decisions/2026-10-29-crew-member-approvals-notify.md).
      if (data.role === 'permission' && shouldChimeOnPermissionRow({ meta: data.meta, reconnecting: reconnectingRef.current })) {
        dispatchMcNotification(APPROVAL_KIND)
        // The same row is the OS toast for a user away from the window: no
        // feed note exists for it, so `useNativeNotification` never sees it.
        // One toast per pending prompt (the tag names slot and request, so
        // every window that receives the row collapses onto one banner),
        // silent because WebAudio owns the sound, and only with the OS
        // permission granted. Neither mute applies (the session's own per-row
        // mute or its creator's): a prompt is the session waiting on the
        // user, as for turn-done, so no `isSlotMuted` gate here.
        if (data.slot && nativeNotificationPermitted() && isWindowAway()) {
          // A session missing from the slot list keeps its key: its title is
          // unknown, not absent.
          const approvalSlot = store.getState().dashboard.slots.find(s => s.key === data.slot)
          const slotTitle = approvalSlot ? sessionDisplayTitle(approvalSlot) : data.slot
          const requestId = String(data.meta?.approval_id ?? data.ts ?? '')
          // Session name as the title, status as the body: the chat-done
          // toast's layout, so both banners from one chat read alike.
          postNativeNotification(slotTitle, {
            body: i18nT('hooks.useWebSocket.approval_waiting', { name: data.content || i18nT('hooks.useWebSocket.unknown') }),
            silent: true,
            tag: `kirocrew-approval:${data.slot}:${requestId}`,
            closeKey: approvalBannerKey({ origin: 'native', slot: data.slot, id: requestId }),
            // A new request can reuse a retired card's id (deferred_approvals.retire).
            closeVersion: typeof data.meta?.mid === 'string' ? data.meta.mid : undefined,
          })
        }
      }
      // Re-rank the sidebar the instant a session sees a message, instead of waiting
      // for the next full slots push. `last_ts` moves for agent output too (it feeds
      // "last message" reads); the ORDERING key moves only for an inbound prompt —
      // user or inject — so a running turn holds its position instead of shuffling the
      // list on every tool call. Fallback ts is computed here so the touchSlotActivity
      // reducer stays pure (Redux contract).
      if (data.slot && (data.role === 'user' || data.role === 'inject' || data.role === 'assistant' || data.role === 'tool_call' || data.role === 'tool_result')) {
        buffers.bufferSlotActivity(
          data.slot,
          data.ts || new Date().toISOString(),
          data.role === 'user' || data.role === 'inject',
        )
      }
      // The slot's last_ts skips an unsaved row, so reads this window
      // relays later carry its ts explicitly (see noteUnsavedRowTs).
      if (data.slot && unreadWatermarkTs(data.role, data.ts) === undefined && data.ts) noteUnsavedRowTs(data.slot, data.ts)
      // A crew member's pending prompt badges its live conductor (below), so the
      // conductor's read relay must carry this row's ts too, in every window that
      // received it, or a sibling window keeps the conductor's badge lit.
      const crewRoot = data.slot && data.role === 'permission' && !data.meta?.resolved ? crewWorkerRoot(data.slot) : ''
      if (crewRoot && unreadWatermarkTs(data.role, data.ts) === undefined && data.ts) noteUnsavedRowTs(crewRoot, data.ts)
      // The "only when done or waiting" opt-in leaves routine rows unbadged.
      // A member DM thread badges only on a row the crewmate wrote to the
      // user (`memberThreadRowMarksUnread`): its tool calls are its own work,
      // not a message, so they must not light the Crewmates rail.
      // Recorded whether or not the thread is on screen: the `chat_done`
      // badge for a member thread asks "did this turn say anything", and a
      // row the user watched arrive still counts as said.
      if (data.slot && isMemberThreadSlot(data.slot, store.getState().dashboard.slots)) noteMemberThreadRow(data.slot, data.role, data.meta?.notice)
      // Recorded on or off screen, like the member record: the turn's
      // `chat_done` reads it to exempt a failed turn from the mute.
      if (data.slot) noteTurnErrorRow(data.slot, data)
      attendArrival(data.slot, data.ts, reconnectingRef.current, slot => {
        const slots = store.getState().dashboard.slots
        const marks = isMemberThreadSlot(slot, slots)
          ? memberThreadRowMarksUnread(data.role, data.meta?.notice)
          : chatMessageMarksUnread(data.role, data.meta?.notice, data.meta?.kind)
        // Criterion 7: a muted session (per row, by its app or by its creator)
        // never becomes unread from its own activity. This is the chat_message
        // half of the two automatic markSlotUnread sites; turnCompletion.ts has
        // the other. A terminal error row is exempt: the worker has stopped, and a
        // silenced failure stalls it unseen just as a silenced approval would.
        if (data.background !== true && marks && (!isSlotMuted(slots, slot, appsMutingSessions(queryClient.getQueryData(['kirocrewConfig']))) || isTerminalErrorRow(data))) {
          dispatch(batchedUnlessOpen(slot, markSlotUnread({ slot, ts: unreadWatermarkTs(data.role, data.ts), localTs: data.ts || undefined })))
        }
      })
      // A crew member's pending prompt is also an arrival on its live conductor,
      // the row the person's lists show: badged off screen, relayed as read where
      // a window shows it, by the same rule (`attendArrival`).
      if (crewRoot) {
        attendArrival(crewRoot, data.ts, reconnectingRef.current, root => {
          dispatch(markSlotUnread({ slot: root, ts: unreadWatermarkTs(data.role, data.ts), localTs: data.ts || undefined }))
        })
      }
      // Theme audio: an agent reply arriving is the `message-received`
      // trigger (no-op unless an L2 theme with that manifest sound is
      // active + unmuted). User/tool messages don't chime.
      if (data.background !== true && data.role === 'assistant') emitThemeSound('message-received')
      // A note breadcrumb starts no turn, so no chat_done arrives to undo either
      // effect: cutting speech would strand it and a thinking status would never clear.
      const isPassiveNote = data.role === 'inject' && isReconcileNote(data.cls)
      // A sub-agent result steered into the running turn (`meta.steer`) joins that
      // turn, so the reply being spoken goes on.
      const joinsRunningTurn = data.role === 'subagent' && data.meta?.steer === true
      if (!isPassiveNote && !joinsRunningTurn && data.slot === storeFocusedSlot() && (data.role === 'user' || data.role === 'inject' || data.role === 'subagent')) {
        voice.resetForNewTurn()
      }
      if (!isPassiveNote && data.slot && (data.role === 'user' || data.role === 'inject' || data.role === 'subagent')) {
        dispatch(batchedUnlessOpen(data.slot, setSlotStatusDetail({ slot: data.slot, kind: 'thinking' })))
        // A new turn starts clean: an error row appended outside a turn (an
        // archive that failed after cancelling the turn) has no chat_done of
        // its own to take it, and must not break the mute on this turn.
        takeTurnErrored(data.slot)
      }
    },
    onSteerPush(data) {
      // Mid-turn steer echo: show the user's steered text inline in the
      // target slot's transcript. Uses appendSlotMessage so the bubble
      // appears whether or not the slot is currently active (background
      // tabs). Persisted server-side — survives page reload.
      // Drain the per-frame chunk buffer FIRST: a pre-steer chunk still
      // pending here means the reducer's finalize-on-steer would find no
      // streaming row to freeze, so that text would later flush BELOW
      // this card and post-steer chunks would append to the same row.
      buffers.flushChunks()
      // `sendId` (present when the initiating client minted one) rides
      // into the meta so the reconcile in appendSlotMessage can match the
      // optimistic bubble by id instead of by content (#6075).
      const steerSid = (data as { sendId?: unknown }).sendId
      // `steerState` says which of written/consumed/requeued this row is in.
      // The server sends `written` here and patches the row to consumed or
      // requeued later via `chat_message_update`, so the badge only claims a
      // successful mid-turn injection once the backend has confirmed one
      // (#7246). Absent on a pre-#7246 server, which the renderer treats as
      // the legacy row shape.
      const steerState = (data as { steerState?: unknown }).steerState
      // The server row's own id. Stored so the later `chat_message_update`,
      // which is keyed on `mid`, resolves this row -- without it that patch
      // matches nothing and the state never moves until a reload.
      const steerMid = (data as { mid?: unknown }).mid
      // Whether this steer can be taken back while it waits (the gateway stamps it
      // only where the harness can), so another tab draws the same controls.
      const steerRetract = (data as { steerRetract?: unknown }).steerRetract === true
      const steerMeta = (data as { meta?: unknown }).meta
      const steerFiles = steerMeta && typeof steerMeta === 'object' ? (steerMeta as { files?: unknown }).files : undefined
      const steerDirs = steerMeta && typeof steerMeta === 'object' ? (steerMeta as { dirs?: unknown }).dirs : undefined
      // The quote the steer carries (`messageQuote.ts`): without it another
      // tab would draw the blockquote as body text until a reload.
      const steerQuote = queueEntryQuote(steerMeta).quote
      const steerBanner = queueEntryBanner(steerMeta).banner
      // The send's collapsed paste blocks and knowledge mark, so another tab
      // draws the paste chips and folds the knowledge block as a reload does.
      const steerPastes = steerMeta && typeof steerMeta === 'object' ? (steerMeta as { pastes?: unknown }).pastes : undefined
      const steerKnowledge = queueEntryKnowledgeEnvelope(steerMeta)
      // The gateway-set cross-session sender of a peer's steer (`meta.relay`),
      // validated the way the transcript reads it, so the live row draws the
      // same incoming card a reload does.
      const steerRelay = readRelay(steerMeta && typeof steerMeta === 'object' ? (steerMeta as ChatMessage['meta']) : undefined)
      // The server-named Shared Crew author, so a teammate's steer draws with
      // their name on the start side live, as a reload does.
      const steerAuthor = messageAuthor(steerMeta && typeof steerMeta === 'object' ? (steerMeta as Record<string, unknown>) : undefined)
      dispatch(appendSlotMessage({
        slot: (data as { slot?: string }).slot || store.getState().chat.activeSlot || '',
        message: { role: 'user', content: (data as { content?: string }).content || '', cls: 'msg msg-u', meta: { steer: true, ...(typeof steerSid === 'string' && steerSid ? { sendId: steerSid } : {}), ...(typeof steerState === 'string' && steerState ? { steerState } : {}), ...(typeof steerMid === 'string' && steerMid ? { mid: steerMid } : {}), ...(steerRetract ? { steerRetract: true } : {}), ...(Array.isArray(steerFiles) ? { files: steerFiles } : {}), ...(Array.isArray(steerDirs) ? { dirs: steerDirs } : {}), ...(steerQuote ? { quote: steerQuote } : {}), ...(steerBanner ? { banner: steerBanner } : {}), ...(Array.isArray(steerPastes) && steerPastes.length ? { pastes: steerPastes } : {}), ...steerKnowledge, ...queueEntryDecisionCard(steerMeta), ...(steerRelay ? { relay: steerRelay } : {}), ...(steerAuthor ? { author: steerAuthor } : {}) }, ts: (data as { ts?: string }).ts },
      }))
      // Steering is the other way to type into a busy session, so it
      // settles the rank exactly like a queued send. The server appends a
      // real `user` row for it, so the authoritative snapshot already
      // agrees — this only avoids waiting for the next slots push.
      if ((data as { slot?: string }).slot) {
        buffers.bufferSlotActivity(
          (data as { slot: string }).slot,
          (data as { ts?: string }).ts || new Date().toISOString(),
          true,
        )
      }
    },
    onChatChunk(data) {
      // Buffer the chunk and flush once per frame instead of dispatching —
      // and recomputing the O(N) displayItems / index maps — on every token.
      const cs = data.slot
      if (cs) {
        // The flush also moves the slot's status to `streaming` (see
        // store/streamFlush.ts), so a chunk costs no dispatch of its own.
        const entry = buffers.bufferChunk(cs, data.seq, data.content ?? '', data.gen)
        if (!entry) return
        buffers.drainOrScheduleChunks(entry)
      }
    },
    onChatThinking(data) {
      // kiro-cli/ACP reasoning (agent_thought_chunk) -> collapsible block.
      // Buffered into the shared chunk buffer and flushed once per frame:
      // reasoning streams run for hundreds of tokens, and a per-token
      // dispatch recomputes the O(N) displayItems on each.
      const thinkSlot = data.slot as string | undefined
      const thinkText = (data as { content?: string }).content || ''
      // The flush moves the status to 'thinking' only on a genuine kind
      // TRANSITION (from neither 'streaming' nor 'thinking'), so a long
      // reasoning stream does not rewrite the entry, and with it the
      // slotStatusDetail map identity, on every frame.
      if (thinkSlot && thinkText) buffers.bufferThinking(thinkSlot, thinkText)
    },
    onToolCall(data) {
      emitToolCall(data)
      dispatch(batchedUnlessOpen(data.slot, sseToolActivity({ ...data as { slot: string; tool: string; kind: string; purpose: string; input_preview: string; is_shell?: boolean; tool_name?: string; mcp_server?: string }, auto: (data as Record<string, unknown>).auto === true, tool_call_id: (data as Record<string, unknown>).tool_call_id as string | undefined, is_update: (data as Record<string, unknown>).is_update === true, is_shell: (data as Record<string, unknown>).is_shell === true })))
      this.applyToolStatus(data)
      // Note: do NOT dispatch sseChatMessage here. The backend persists the
      // tool message via slot.append and broadcasts it as 'chat_message'.
      // Dispatching here would insert a duplicate entry in the message list.
    },
    applyToolStatus(data) {
      if (data.slot) {
        // A refinement (`is_update`) carries only the fields it refines,
        // so merge it into the live status the way sseToolActivity merges
        // the tool-log entry: an update that omits `purpose` must not
        // replace the purpose the initial tool_call supplied with the raw
        // command, and one that omits `tool` must not blank the title.
        // Without this the session-list row of a running session flips
        // from the agent's purpose to the literal command mid-call.
        // Merging is gated on the tool_call_id matching, so when several
        // tools run in parallel a refinement of one cannot inherit a
        // sibling's purpose.
        //
        // `purpose` holds the PURPOSE ALONE and stays empty when the agent
        // supplied none — the fallback to the tool title belongs to
        // toolStatusLabel, which owns the label rule. Storing the title
        // in `purpose` instead would make the two indistinguishable here,
        // and a purpose-less call would then pin the initial stub title
        // ("Terminal") for the whole call instead of advancing to the
        // refined command.
        //
        // `toolName` stays the RAW title, and `derivedTitle` carries the
        // argument-derived one (see utils/toolCallTitle) — a shell call's
        // `List files in src`, an MCP call's `Session send: …`. The label
        // rule that picks between them per the raw-titles preference lives
        // in toolStatusLabel, so this frame handler only stores the parts.
        const tcid = (data as Record<string, unknown>).tool_call_id as string | undefined
        const isUpdate = (data as Record<string, unknown>).is_update === true
        // A refinement can arrive AFTER its call's final result (the backend
        // relays a completed `tool_call_update` as an `is_update` frame behind
        // the result). The result already moved the line to thinking
        // (`sseToolResult`); the refinement still merges into the tool log
        // above, but it must not put the finished call back on the status line.
        if (isUpdate && tcid) {
          const entry = selectSlotToolLog(store.getState(), data.slot)
            .findLast((e) => e.type === 'tool' && e.tool_call_id === tcid)
          if (entry && (entry.turn_ended || (toolReturned(entry) && !entry.output_partial))) return
        }
        const purpose = sanitizeLlmOutput((data as Record<string, unknown>).purpose as string || '')
        const frame = data as Record<string, unknown>
        const toolName = sanitizeLlmOutput(data.tool || '')
        const derivedInfo = deriveToolCallTitle({
          title: (data.tool as string) || '',
          kind: (frame.kind as string) || '',
          rawInput: frame.input_preview,
          isShell: frame.is_shell === true,
          toolName: (frame.tool_name as string) || '',
          mcpServer: (frame.mcp_server as string) || '',
        })
        // A template's language-neutral action is stored and rendered at read
        // time (toolStatusLabel), so a language switch re-renders the status
        // line; only the backend's own description (R0.0), transport text that
        // is not localized, is stored as a string.
        const derivedAction = derivedInfo.action
        const derivedTitle = derivedInfo.derived && !derivedAction ? sanitizeLlmOutput(derivedInfo.title) : ''
        // A buffered label or chunk since the tool call has moved the line
        // off this tool, so a refinement then has nothing to merge into.
        const prev = buffers.hasPendingStatus(data.slot) ? undefined : store.getState().chat.slotStatusDetail[data.slot]
        const mergeInto = isUpdate && tcid && prev?.kind === 'tool' && prev.toolCallId === tcid
          ? prev
          : undefined
        // This write is newer than everything buffered for the slot, even
        // when it equals the stored entry and so leaves its identity alone.
        buffers.supersedePendingStatus(data.slot)
        dispatch(batchedUnlessOpen(data.slot, setSlotStatusDetail({
          slot: data.slot,
          kind: 'tool',
          purpose: purpose || mergeInto?.purpose || '',
          toolName: toolName || mergeInto?.toolName || '',
          derivedTitle: derivedTitle || mergeInto?.derivedTitle || '',
          ...(derivedAction
            ? { derivedAction, derivedMore: derivedInfo.more || 0 }
            : mergeInto?.derivedAction
              ? { derivedAction: mergeInto.derivedAction, derivedMore: mergeInto.derivedMore || 0 }
              : {}),
          ...(tcid ? { toolCallId: tcid } : {}),
        })))
      }
    },
    onToolStatus(data) {
      // The gateway sends this for a slot the tab renders no transcript for.
      // A return moves the status line off the call. A call seeds the slot's
      // tool log (an approval card reads its purpose there) WITHOUT its input:
      // the frame's input is shrunk, and a pane opened later reads the full
      // input from the persisted row instead (ToolCallLine).
      const frame = data as { returned?: unknown; tool_call_id?: unknown; output?: unknown }
      if (frame.returned === true) {
        if (data.slot && typeof frame.tool_call_id === 'string' && frame.tool_call_id) {
          const output = typeof frame.output === 'string' ? frame.output : undefined
          dispatch(batchedUnlessOpen(data.slot, markToolReturned({ slot: data.slot, tool_call_id: frame.tool_call_id, ...(output ? { output } : {}) })))
        }
        return
      }
      const call = data as Record<string, unknown>
      dispatch(batchedUnlessOpen(data.slot, sseToolActivity({ ...data as { slot: string; tool: string; kind: string; purpose: string; is_shell?: boolean; tool_name?: string; mcp_server?: string }, input_preview: '', auto: call.auto === true, tool_call_id: call.tool_call_id as string | undefined, is_update: call.is_update === true, is_shell: call.is_shell === true })))
      this.applyToolStatus(data)
    },
    onChatPhase(data) {
      // The status-line half of a run of chunks or reasoning, sent once per
      // transition. Same rule as the frame flush (store/streamFlush.ts): content
      // always moves the line to `streaming`, reasoning moves it to `thinking`
      // unless it already shows `streaming` or `thinking`.
      const slot = data.slot
      const phase = (data as { phase?: unknown }).phase
      if (!slot || (phase !== 'streaming' && phase !== 'thinking')) return
      const cur = store.getState().chat.slotStatusDetail[slot]
      if (phase === 'thinking' && (cur?.kind === 'streaming' || cur?.kind === 'thinking')) return
      buffers.supersedePendingStatus(slot)
      dispatch(batchedUnlessOpen(slot, setSlotStatusDetail({ slot, kind: phase })))
    },
  }), [dispatch, queryClient, buffers, voice, reconnectingRef])
}
