import { useState, useCallback, useMemo, type RefObject } from 'react'
import type { CrewmateIdentity } from '../pages/chat/CrewmateMessage'
import { queuedSendStash } from '../hooks/useQueuedMessageActions'
import { store, type AppDispatch, type RootState } from '../store'
import { capturePendingAskId, confirmOptimisticSend, markSendUnconfirmed, recordSendAttempt, resolveOptimisticSteer, selectSendAccepted, selectSendConfirmed, selectSlotRunEpoch, appendSlotMessage, pendingQuestionFor } from '../store/chatSlice'
import { warnDeliveryUnconfirmed } from '../utils/deliveryWarning'
import { forgetSendRecovery, markSendRecoveryResent } from '../utils/sendRecoveryStore'
import { announceIfRemovedSendDelivered, type RecoveredSends } from './useDeliveryWarningStrip'
import { expandAll as expandPasteTokens, carryPastes, type PasteBlock } from '../utils/pasteTokens'
import { prependQuote, readMessageQuote, type MessageQuote } from '../chat-core/composer/messageQuote'
import { mergeRecoveredDraft } from '../utils/chatDrafts'
import { sanitizePasteBlocks } from '../utils/chatPasteDrafts'
import { holdForStop, sendTurn, mintSendId, type SendReceiptStatus } from '../chat-core/transport/sendTurn'
import { applySteerReceipt } from '../chat-core/transport/steerReceipt'
import { useMessageQuote } from '../chat-core/composer/useMessageQuote'
import { buildOutgoingTurn, isEmptyTurn } from '../chat-core/composer/outgoingTurn'
import { storeSentPastes } from '../chat-core/composer/composerPastes'
import { PANE_DICTATION_SCOPE, clearDictated, markDictated, noteDictatedSend, takeDictated, wantsDictationNote } from '../chat-core/composer/dictationProvenance'
import { revealComposer } from '../pages/chat/composerFocus'
import { drainPendingChunks } from '../lib/pendingChunkDrain'
import { agentSwitchTarget, interceptSlashCommand, isInterceptedSlashCommand, isSideCommand } from '../pages/chat/ChatInput'
import { REFUSED_PRESS_TITLE_KEYS, slashRefusal } from '../pages/chat/refusedPressTitles'
import { extractKnowledgeQuery } from '../pages/chat/useKnowledgeFetch'
import { loadChatConfig } from '../pages/chat/ChatSettings'
import { resolveAskAfterSend } from '../lib/resolveAskAfterSend'
import type { ComposerHandle } from '../chat-core/composer/Composer'
import { isComposerSendHeld } from '../utils/composerSendHolds'
import { i18nT } from '../i18n/t'
import { usePaneOnline } from '../lib/offlineReading'
import type { useChatPaneDraft } from './useChatPaneDraft'

/**
 * What `ChatPane`'s composer sends, and how a send that did not land comes
 * back: the full send (`doSend`: optimistic bubble, sendId correlation, the
 * receipt rulings of `applySteerReceipt`), the mid-turn steer (`doSteer`), the
 * client-only slash commands the pane intercepts or refuses, the staged message
 * quote, the transcript error row for a failed send, and the pending-question
 * card's one-click answer. Every recovery is addressed to the slot the message
 * was typed into, through the draft's `restoreIntoComposer`.
 */

/** Client-only commands the pane never runs: it has no knowledge picker,
 *  `/fork` opens its fork in the main chat, a run `/workflow-run` starts shows
 *  its card only in the main chat's dock, which a pane does not draw, and
 *  `/workflow-status` opens the side panel, which shows the main chat's runs. */
const PANE_REFUSED_COMMANDS: readonly string[] = ['/kb', '/fork', '/workflow-run', '/workflow-status']

/** Delay before the post-send bottom pin, so the optimistic bubble's commit has
 *  landed in the tail window the pin mounts (ChatPage uses the same figure). */
const SCROLL_AFTER_RENDER_MS = 100

/** What a pane send consumed, in the shape the pane's `restoreIntoComposer` puts back. A crewmate
 *  pane raises none: its transcript draws messages only, so the notice that a removed send was
 *  delivered after all could never reach the user there. */
/** What an option send came to, in ChatPage.send's delivery classes. */
export type PaneSendOutcome = 'sent' | 'refused' | 'indeterminate'

/**
 * Classify one doSend receipt. `landed`: an echo or queue custody already
 * proved this send reached the server. A refusal did not go out. A lost answer
 * (the fetch failed, or the deadline passed) may still be running, so a retry
 * could start it twice. Anything accepted, `unknown` included (a 2xx whose body
 * did not parse), counts as sent, as ChatPage.send counts it.
 */
function paneSendOutcome(status: SendReceiptStatus, landed: boolean): PaneSendOutcome {
  if (landed) return 'sent'
  if (status === 'refused') return 'refused'
  if (status === 'transport-error' || status === 'response-late') return 'indeterminate'
  return 'sent'
}

export interface PaneSentRestore {
  text: string
  files: string[]
  pastes: PasteBlock[]
  quote: MessageQuote | null
  /** The text held dictated words (`dictationProvenance`), so the restore puts
   *  the mark back and the re-send adds the note once. */
  dictated?: boolean
}

/** A recovered hand-back keeps its quote in the text, which every park stores; a stage is not saved where a page holds the draft (Split View). */
export const paneRestoreText = (sent: PaneSentRestore, recoverInto: (t: string, q: MessageQuote | null, live?: boolean) => string, live: boolean, recovered?: RecoveredSends) => recoverInto(sent.text, sent.quote, live && !recovered?.ids.length)

/** Two pane sends' payloads as one, so a single restore puts both back. The stage holds one
 *  quote, so a second goes into its own text. */
export function mergePaneSends(earlier: PaneSentRestore, later: PaneSentRestore): PaneSentRestore {
  const laterText = earlier.quote && later.quote ? prependQuote(later.text, later.quote) : later.text
  const carried = carryPastes(laterText, later.pastes, earlier.pastes)
  return {
    text: mergeRecoveredDraft(earlier.text, carried.text),
    files: [...new Set([...earlier.files, ...later.files])],
    pastes: carried.pastes,
    quote: earlier.quote ?? later.quote,
    ...(earlier.dictated || later.dictated ? { dictated: true } : {}),
  }
}

/** A persisted pane payload, or `null` when `isEmptyTurn` would refuse it. The quote comes back
 *  inside the text, because a stage is not saved where a page holds the draft (Split View). */
export function parsePaneSent(v: unknown): PaneSentRestore | null {
  if (!v || typeof v !== 'object') return null
  const r = v as Record<string, unknown>
  if (typeof r.text !== 'string') return null
  const files = Array.isArray(r.files) ? r.files.filter((f): f is string => typeof f === 'string') : []
  const quote = readMessageQuote({ quote: r.quote })
  if (!r.text.trim() && !files.length && !quote) return null
  return { text: quote ? prependQuote(r.text, quote) : r.text, files, pastes: sanitizePasteBlocks(r.pastes) ?? [], quote: null, ...(r.dictated === true ? { dictated: true } : {}) }
}

export function useChatPaneSend({ slotKey, crewmate, dispatch, draft, composerRef, busy, running, paneSlot, scrollToBottom, openSideChat, agentLocked, paneAgentName, pendingQuestion, markCrewmateSent, announceSent }: {
  slotKey: string
  crewmate?: CrewmateIdentity
  dispatch: AppDispatch
  draft: ReturnType<typeof useChatPaneDraft>
  composerRef: RefObject<ComposerHandle>
  busy: boolean
  running: boolean
  paneSlot: RootState['dashboard']['slots'][number] | undefined
  scrollToBottom: () => void
  openSideChat?: (slot: string) => boolean | void | Promise<boolean | void>
  agentLocked?: boolean
  paneAgentName: string
  pendingQuestion: ReturnType<typeof pendingQuestionFor>
  markCrewmateSent: (sendId: string) => void
  /** Speaks the sent message through the transcript's live region (`useTranscriptAnnouncement`). */
  announceSent?: (markdown: string) => void
}) {
  const { input, setInput, pendingFiles, setPendingFiles, pasteBlocks, setPasteBlocks, readPastes, slotKeyRef, inputRef, mountedRef, restoreIntoComposer, takeRecovered, dropParked, quoteRef } = draft
  const project = paneSlot?.project
  // In-pane report of a client-only slash command that did not run, keyed by
  // the slot it was typed in so a rebind does not carry it to another thread.
  const [slashError, setSlashError] = useState<{ slot: string; message: string; title?: string; elsewhere?: boolean } | null>(null)
  // A whole message staged as the quote of the next send (one at a time, parked
  // with the slot's draft). Both send paths consume it; a failed send restages it.
  const paneOnline = usePaneOnline()
  const messageQuote = useMessageQuote({ slot: slotKey, revealComposer, assistantName: crewmate ? (crewmate.label || crewmate.name) : undefined, parked: quoteRef })
  const { consume: consumeQuote, recoverInto: recoverQuoteInto } = messageQuote
  /** Say, in the transcript that owns the message, that it never went out.
   *
   *  Addressed to the slot the message belongs to rather than the active one —
   *  the user can switch panes while a POST is in flight. `reason` is the
   *  server's own explanation when there is one (a 409 "slot agent mismatch" is
   *  actionable; "check your connection" is not); it is absent on the
   *  transport-reject path, where there is no body to quote.
   *
   *  Component-scoped so BOTH failure sites in this pane speak: the composer's
   *  own send, and the question-card fallback, whose answer is destroyed
   *  outright by a swallowed failure because the card is already gone. */
  const reportSendFailure = useCallback((reason?: string, status?: SendReceiptStatus, restored = true) => {
    dispatch(appendSlotMessage({
      slot: slotKey,
      message: {
        role: 'error',
        // A server reason is FRAMED, never shown bare: "slot agent mismatch"
        // on its own reads as the agent erroring mid-work, not as "your
        // message never went out" — and says nothing about what to do next.
        // The frame names both, and says the draft is back when it is
        // (`restored`; an option-chip send never consumed the composer, so
        // that variant keeps the plain frame). A reason-less transport
        // failure states its cause (the shared core copy ChatEmbed and
        // SideChat use); any other reason-less outcome keeps the generic line.
        content: reason
          ? i18nT(restored ? 'pages.chatPage.send_failed_with_error_restored' : 'pages.chatPage.send_failed_with_error', { error: reason })
          : i18nT(status === 'transport-error'
            ? 'pages.chatPage.send_failed_connection'
            : 'pages.chatPage.send_failed'),
        cls: '',
      },
    }))
  }, [dispatch, slotKey])

  // Client-only slash commands (`/side`, `/btw`, `/agent <name>`,
  // `/onboarding`) and the knowledge-fetch prefixes (`/kb`, `@kb`): the same
  // matchers and the same `interceptSlashCommand` ChatPage.send runs, so the
  // pane never posts them to the agent as text. The pane has no knowledge
  // picker, `/fork` opens its fork in the main chat, `/workflow-run` would start
  // a run whose card only the main chat's dock draws, `/workflow-status` would
  // open the main chat's runs, and a host may give it no Side Chat
  // (`openSideChat` omitted); those commands are refused here with the composer
  // kept. Returns true when
  // the composer text was a command (handled or refused), so the caller must
  // not send it.
  // Commands the pane refuses (see interceptPaneSlash), kept out of its menu
  // so the menu never offers what a send would turn down.
  const paneHiddenCommands = useMemo(
    () => (openSideChat ? PANE_REFUSED_COMMANDS : [...PANE_REFUSED_COMMANDS, '/side', '/btw']),
    [openSideChat],
  )
  const interceptPaneSlash = useCallback((): boolean => {
    // The next press retires the last refusal, whatever it carries.
    setSlashError(null)
    const raw = input.trim()
    const knowledge = extractKnowledgeQuery(raw) !== null
    if (!knowledge && !isInterceptedSlashCommand(raw)) return false
    // A command ends a STREAMING dictation like a send does (ChatPage disarms
    // before its intercept), or later speech would append to the command.
    composerRef.current?.voice()?.disarmForSend()
    const sentSlot = slotKey
    // An agent-locked pane (a crewmate DM) hides its agent picker, so a typed
    // `/agent <name>` is refused the same way.
    if (agentLocked && agentSwitchTarget(raw) !== null) {
      setSlashError({ slot: sentSlot, message: i18nT('pages.chatPage.agent_locked_command', { agent: paneAgentName }) })
      return true
    }
    const command = raw.split(/\s/, 1)[0]
    if (knowledge || PANE_REFUSED_COMMANDS.includes(command) || (isSideCommand(raw) && !openSideChat)) {
      setSlashError({ slot: sentSlot, message: i18nT('pages.chatPage.command_not_available_here', { command }), elsewhere: true })
      return true
    }
    const blocks = readPastes()
    const text = blocks.length ? expandPasteTokens(raw, blocks) : raw
    void interceptSlashCommand(text, sentSlot, dispatch, {
      ...(openSideChat ? { openSide: () => openSideChat(sentSlot) } : {}),
    }).then(res => {
      if (!res.intercepted) return
      const live = mountedRef.current && slotKeyRef.current === sentSlot
      // UNCONFIRMED: the turn may have run. Keep the command in the composer
      // (or the slot's parked draft) and report nothing here -- the side
      // panel's standing "not confirmed" notice is the report, and an error
      // would invite a retry that runs the question twice.
      if (res.unconfirmed) return
      if (res.failed) {
        const fallback = res.stage === 'agent' ? 'pages.chatPage.agent_command_not_run' : 'pages.chatPage.side_command_not_run'
        const message = res.error || i18nT(fallback)
        // A refused /workflow-* command carries the title the chat page's
        // notice gives it.
        const workflow = res.stage === 'workflow' || res.stage === 'workflow_control'
        const title = workflow ? i18nT(REFUSED_PRESS_TITLE_KEYS[slashRefusal(res).action]) : undefined
        // Off screen (the pane was rebound or is gone): the refusal goes to
        // the sending slot's transcript.
        if (live) setSlashError({ slot: sentSlot, message, title })
        else dispatch(appendSlotMessage({ slot: sentSlot, message: { role: 'error', content: message, cls: '' } }))
        return
      }
      // Clear only the command this send took: newer text typed during the
      // await is not the command and stays.
      if (live) {
        if (inputRef.current.trim() === raw && readPastes() === blocks) {
          setInput('')
          setPasteBlocks([])
          // The command took the composer's words, dictated or not, so the
          // next message starts unmarked.
          clearDictated(sentSlot, PANE_DICTATION_SCOPE)
        }
        return
      }
      // Re-bound or gone meanwhile: the command went with the sending slot's
      // draft. Drop it there, or coming back would offer to run it again.
      if (dropParked(sentSlot, raw)) clearDictated(sentSlot, PANE_DICTATION_SCOPE)
    })
    return true
  }, [input, slotKey, openSideChat, agentLocked, paneAgentName, readPastes, setPasteBlocks, dispatch, composerRef, mountedRef, slotKeyRef, inputRef, setInput, dropParked])

  const doSend = useCallback((optionText?: string, steerNow?: boolean | 'auto', onOutcome?: (outcome: PaneSendOutcome) => void, ownFiles: readonly string[] = [], queueOnly = false) => {
    // `optionText` mirrors ChatPage.send's first parameter: the follow-up
    // bar's direct-send gesture (double-click / split button) hands the option
    // label here so it bypasses the setInput race, superseding any composer
    // text exactly as ChatPage does with `optionText || inputRef.current`.
    //
    // `steerNow` mirrors ChatPage.send's third: "act on this now" for a slot
    // that is busy only because background sub-agents are still running (the
    // parent turn already ended, so there is no live turn to inject into). It
    // asks the server to skip the hold that parks a message behind them and
    // start a real turn instead of queueing. Same `/api/chat` flag as a steer.
    //
    // `onOutcome` hears once what an option send came to (a discussion card
    // shows it), in ChatPage.send's delivery classes: see `paneSendOutcome`.
    //
    // `ownFiles`: an option send's own uploaded files (a discussion card's
    // pictures). Only these go with it, never the composer's staged files.
    //
    // `queueOnly` (the MCP sign-in notice's button): the send must start its
    // own turn, so a crewmate chat leaves out `responsive`, which steers first.
    // An embedded pane offline sends nothing, whichever gesture asked (Enter,
    // Send, a follow-up chip's double-click): the draft stays in the composer.
    if (!paneOnline) { onOutcome?.('refused'); return }
    const typed = optionText ? undefined : composerRef.current?.ownText(input)
    const typedDraft = optionText ? undefined : composerRef.current?.typedText(input)
    const text = (optionText || input).trim()
    // A staged quote alone is a sendable message. An option pill's send is its
    // own text and leaves the stage untouched, as it leaves files and pastes.
    // An attachment for this composer is still on its way: a composer send now
    // would leave without it (see ChatInput's `holdSend`). Checked here as well
    // as in the view because voice auto-submit reaches doSend directly. Checked
    // before the quote is consumed, so a held send keeps the staged quote.
    if (!optionText && isComposerSendHeld(slotKey)) {
      // Voice auto-submit relies on this send to stop a streaming dictation
      // (see `useComposerVoice.onEndpoint`); nothing re-fires when the hold
      // clears, so end it here or later speech keeps appending to the draft.
      composerRef.current?.voice()?.disarmForSend()
      return
    }
    // An option answer is a payload for the agent, never a typed command.
    // Before the quote is consumed: a command is not a send, so a staged
    // quote stays staged for the real one.
    if (!optionText && interceptPaneSlash()) return
    const sentQuote = optionText ? null : consumeQuote('').quote
    if (isEmptyTurn({ text, files: pendingFiles, quote: sentQuote })) { onOutcome?.('refused'); return }
    // A send while STREAMING dictation is live ends the dictation, before the
    // composer is read and cleared (see useComposerVoice.disarmForSend).
    composerRef.current?.voice()?.disarmForSend()
    // Capture a pending BLOCKING card at ENTRY (before any state updates or
    // yields): this send consumes the answer channel of the card the user saw
    // when they hit send, and a blocking card is resolved over the network, not
    // in the store — an agent is parked on its request. A stateless card needs
    // no capture: the server retires it when this send's user row lands and
    // announces it with `question_card_resolved`.
    const askAtSend = capturePendingAskId(store.getState().chat.pendingQuestions, slotKey)
    // Staged text and files belong to the COMPOSER, so only a send that
    // consumes the composer may clear or carry them. An `optionText` send (the
    // follow-up bar's direct-send gesture) supplies its own text and leaves the
    // composer untouched — same invariant as ChatPage.send's `if (!optionText)`
    // gate: no send-without-clear (duplicate) and no clear-without-send (silent
    // loss). Consuming the draft or attachments here would wipe text the user
    // never sent and attach files to a message they never composed.
    const files = optionText ? [...ownFiles] : pendingFiles
    const blocks = optionText ? [] : pasteBlocks
    let recovered = optionText ? undefined : takeRecovered(), replaced = false
    if (!optionText) {
      setInput('')
      setPendingFiles([])
      setPasteBlocks([])
    }
    // The same turn ChatPage sends (`buildOutgoingTurn`, the one owner of the
    // order): every image a producer-form `![image](dest)` line on BOTH texts
    // and every other file an `[attached_file N] path` marker on the wire with
    // the ORDERED non-image list on `meta.files` (the agent's image extraction
    // matches absolute paths in the PROMPT TEXT, and the bubble renders images
    // only from their markdown); folder tokens as `[attached_dir N]`
    // markers with `meta.dirs`, a picked `@rel/` resolved against the slot's
    // project the way the picker inserted it; the live paste tokens expanded
    // on the wire while the bubble keeps them plus `meta.pastes`, and the side table
    // re-collapses the server's expanded echo to that chip on history load; the
    // quoted message opening both texts.
    // Whether the composer text held dictated words; only a composer send takes
    // it, and a restore below puts it back.
    const wasDictated = !optionText && takeDictated(slotKey, PANE_DICTATION_SCOPE)
    const turn = buildOutgoingTurn({ text, files, pastes: blocks, quote: sentQuote, project, dictationNote: wantsDictationNote(wasDictated) }, 'send')
    const { wire: llm, bubble: displayTxt, pastes: bubblePastes } = turn
    // sendId correlation (same contract as ChatPage): the wire text differs
    // from the bubble text whenever a folder token serialized, so the store's
    // content-equality fallback can never reconcile the server echo against
    // the optimistic bubble — without this id the echo appends a SECOND user
    // bubble carrying the raw marker.
    const sendId = mintSendId()
    if (wasDictated) noteDictatedSend(sendId)
    storeSentPastes(turn.storedPaste, sendId)
    // A crewmate send always appears immediately and stays one bubble: a real
    // queued receipt keeps it, and the queue entry takes its place in the
    // thread. Ordinary Sessions keep their busy-send bubble policy and
    // correlated server echo.
    const typedOnly = typedDraft?.trim() === llm
    const meta = { ...turn.meta, sendId, ...(typedOnly ? { typedOnly } : {}) }
    const bubbleMinted = (!!crewmate || !busy) && (text || files.length || sentQuote)
    if (bubbleMinted) {
      if (crewmate) {
        drainPendingChunks()
        markCrewmateSent(sendId)
      }
      dispatch(appendSlotMessage({
        slot: slotKey,
        message: { role: 'user', content: displayTxt, cls: 'msg msg-u', ts: new Date().toISOString(), meta: { ...meta, ...(crewmate ? { responsiveSend: true } : {}) } },
      }))
      // Same record as ChatPage's send: ↑ can recall it if the bubble is lost.
      dispatch(recordSendAttempt({ slot: slotKey, text: displayTxt, sendId, pastes: bubblePastes }))
    }
    // Spoken at the send, as on ChatPage: a user row at the tail is also what a
    // still-running session looks like on first load.
    announceSent?.(displayTxt)
    const sendEpoch = selectSlotRunEpoch(store.getState(), slotKey)
    // Sending is explicit intent to be at the end, so the pane force-pins the
    // transcript exactly as ChatPage does after its own optimistic append: the
    // reader lands on the bubble they just sent, and follow is re-armed for the
    // reply — including a reader who had scrolled up to read and sends from
    // there, whom no automatic pin may move (see evaluateAutoPin). Without this
    // a crewmate DM sent from mid-history streamed its answer below the fold.
    // Through the virtualizer's own handle, not a raw scrollTop write, so the
    // follow guard accounts for the move (followPolicy's write invariant).
    // Settings -> Chat can turn the send-time jump off (#25754).
    if (loadChatConfig().scrollOnSend) setTimeout(scrollToBottom, SCROLL_AFTER_RENDER_MS)
    // A failed send has to say so on the pane it was typed into. This path
    // reported nothing at all: the composer had already cleared and a rejected
    // fetch was swallowed by `.catch(() => undefined)`, so an undelivered
    // message stayed on screen looking sent. `ChatPage` has always appended an
    // error row and handed the text back; the pane now does the same, split
    // across the steer-receipt adapter's `reportFailure` (the error row) and
    // `restore` (handing the payload back) so a `refused` restores exactly once.
    // Receipt semantics live in the chat-core transport (sendTurn owns the
    // abort deadline and the shared readSendReceipt classification). This
    // pane only decides how to REACT
    // per status: failures report on the pane that owns the message and hand
    // the payload back. `unknown` proves a 2xx was received, while
    // `response-late` proves no refusal either; restoring either one here could
    // invite a retry that duplicates a turn already in flight, side effects
    // included, so the optimistic composer row stays pending.
    //
    // The returned verdict is what ChatInput's prompt stash reads: only
    // `dispatched` / `queued` or a correlated echo of this send prove the
    // server holds the message, so only they let a restored draft's stash
    // entry go. This pane's recovery lives in component state, so a refusal
    // or an unconfirmed send must leave that entry stored for a reload to find.
    if (recovered?.ids.length) markSendRecoveryResent(slotKey, recovered.ids, sendId)
    return sendTurn({ message: llm, slot: slotKey, meta, ...(typed ? { typed } : {}), ...(crewmate && !queueOnly ? { responsive: true } : steerNow ? { steer: steerNow } : {}), stopHold: !running && !paneSlot?.running ? holdForStop(slotKey) : undefined }).then((receipt) => {
      // Read before the rulings below settle the bubble: an echo that already
      // proved this send landed outranks a lost or refused answer.
      onOutcome?.(paneSendOutcome(receipt.status, selectSendConfirmed(store.getState(), slotKey, sendId) || (!!crewmate && selectSendAccepted(store.getState(), slotKey, sendId))))
      const delivered = receipt.status === 'dispatched' || receipt.status === 'queued'
        || selectSendConfirmed(store.getState(), slotKey, sendId)
      // Receipt policy, owned once in chat-core (issue #9457). This is the
      // PARTIAL copy: doSend is a full send, not only a steer, so the rulings
      // applySteerReceipt owns (echo short-circuit, refused/response-late/
      // unknown/steered/queued-demote/dispatched-row) run through the adapter,
      // while doSend's own send-machinery tail (queue-card stash gate, stateless
      // card + blocking-ask resolution) stays here, AFTER the rulings, because
      // it must run on every accepted receipt including a `steered` one.
      applySteerReceipt(receipt, {
        // Exact send identity proves custody through either queue or user echo.
        // Queue custody suppresses duplicate recovery, not the cancellable card;
        // only the drain/user echo proves execution.
        echoReconciled: () => selectSendConfirmed(store.getState(), slotKey, sendId),
        sendAccepted: () => !!crewmate && selectSendAccepted(store.getState(), slotKey, sendId),
        // A BUSY send minted no optimistic bubble (bubbleMinted false: the
        // server's queue/steer echo was to be the representation), so the text
        // exists nowhere on screen and must be handed back. The gate differs by
        // ruling, which is why restore takes the status: a `refused` send never
        // ran, so it restores whenever it consumed the composer (`!optionText`),
        // minted bubble or not -- matching the old reportFailedSend gate. A
        // `response-late` restores only when NO bubble was minted, because a
        // minted bubble stays pending to avoid a duplicate. This is the ONLY
        // restore now (reportFailure no longer restores), so `refused` restores
        // exactly once -- the double-restore GPT 5.6 flagged at :837.
        restore: (status) => {
          if (optionText) return
          if (status === 'response-late' && bubbleMinted) return
          if (wasDictated) markDictated(slotKey, PANE_DICTATION_SCOPE)
          // The quote: back on the stage when this pane is still live and the
          // stage is free, else in the restored text (a rebound pane parks it).
          restoreIntoComposer(recoverQuoteInto(text, sentQuote, mountedRef.current && slotKey === slotKeyRef.current), files, bubblePastes, slotKey, recovered); recovered = undefined
        },
        // Report ONLY -- the error row. The restore is `restore`'s job above;
        // handing the payload back here too would restore a `refused` twice.
        reportFailure: (reason, status) => reportSendFailure(reason, status, !optionText),
        // A bubble that stayed pending is marked (the mark draws its pending
        // line) and gets the pending notice under it, as ChatPage does. A
        // no-bubble composer send that restored gets the "text is back"
        // notice; an option send restored nothing to warn about. Both rows
        // are addressed to the SENDING slot.
        warnUnconfirmed: () => {
          if (bubbleMinted) {
            dispatch(markSendUnconfirmed({ slot: slotKey, sendId }))
            if (!crewmate) replaced = warnDeliveryUnconfirmed<PaneSentRestore>(slotKey, { sendId, surface: 'pane', epoch: sendEpoch, sent: { text, files, pastes: bubblePastes, quote: sentQuote, ...(wasDictated ? { dictated: true } : {}) } })
            dispatch(appendSlotMessage({ slot: slotKey, message: { role: 'notice', content: '\u26A0\uFE0F ' + i18nT(crewmate ? 'pages.chatPage.delivery_unconfirmed_resend_manually' : 'pages.chatPage.delivery_unconfirmed_pending'), cls: '', meta: { deliveryNoticeFor: sendId } } }))
          } else if (!optionText) {
            dispatch(appendSlotMessage({ slot: slotKey, message: { role: 'notice', content: '\u26A0\uFE0F ' + i18nT('pages.chatPage.delivery_unconfirmed'), cls: '' } }))
          }
        },
        // doSend mints no optimistic STEER bubble to drop, so the 'drop' arm
        // (refused/response-late/queued demotion) is a no-op here -- a non-busy
        // send's plain bubble and a busy send's absent bubble are both
        // reconciled by confirmOptimisticSend + the correlated echo, not by the
        // steer-bubble reducer. The 'turn' arm IS the `dispatched && !steered`
        // branch, so it carries doSend's dispatched-row confirm: the response is
        // the delivery receipt for this pane's optimistic bubble independently
        // of when the correlated echo arrives, and confirmOptimisticSend no-ops
        // when a busy send skipped the bubble.
        resolveBubble: (outcome) => {
          // A responsive send always has a bubble: a refusal replaces it, an
          // indeterminate response keeps it pending, and a real queue keeps
          // it too -- the queued entry takes the bubble's place and key
          // (appendCorrelatedQueue), so the person's message never leaves the
          // thread to be redrawn at the bottom.
          if (crewmate && outcome === 'drop' && receipt.status !== 'response-late' && receipt.status !== 'queued') {
            dispatch(resolveOptimisticSteer({ slot: slotKey, sendId, outcome: 'queued' }))
          }
          if (outcome !== 'turn') return
          dispatch(confirmOptimisticSend({
            slot: slotKey,
            sendId,
            mid: typeof receipt.body.mid === 'string' ? receipt.body.mid : undefined,
          }))
          announceIfRemovedSendDelivered(dispatch, slotKey, sendId)
        },
        // The receipt names the queue entry this send became: bind the pre-send
        // composer state to it so cancelling that card restores the TYPED text
        // and re-stages the files (#560). `!optionText` mirrors the
        // composer-consumption gate above -- an option send never consumed the
        // draft, so there is no pre-send state to bind.
        // `raw` is what a cancel of that card puts back in the composer. A
        // paste goes back EXPANDED: the stash carries no blocks (the same
        // conservative shape ChatPage's cancel restores through), so the token
        // string alone would be a dead chip that sends literally on retry —
        // the pasted text itself is the lossless form of what the user put in.
        stashDemoted: (queueId) => { if (!optionText) queuedSendStash.set(queueId, { raw: bubblePastes.length ? expandPasteTokens(text, bubblePastes) : text, files, sent: llm, ...(sentQuote ? { quote: sentQuote } : {}), ...(wasDictated ? { dictated: true } : {}) }) },
      })
      // The records this send carried away retire once the server is proved to hold the text, a replacement record is durably stored in their place, or an `unknown` answer accepted it with no restore and no new record (the page send retires there too): a refused write leaves them the only copy.
      if (delivered || replaced || receipt.status === 'unknown') for (const id of recovered?.ids ?? []) forgetSendRecovery(slotKey, id)
      // -- doSend's send-machinery tail (not steer-receipt policy) --
      // Blocking ask resolution, owned by doSend and run on every accepted
      // receipt. Guarded independently of the rulings above so a `steered` or
      // `queued` receipt still settles the ask correctly.
      if (!askAtSend) return delivered
      void resolveAskAfterSend(receipt.body, askAtSend, dispatch, slotKey)
      return delivered
    })
  }, [paneOnline, input, pendingFiles, pasteBlocks, setPasteBlocks, busy, running, paneSlot?.running, crewmate, slotKey, project, dispatch, restoreIntoComposer, reportSendFailure, scrollToBottom, consumeQuote, recoverQuoteInto, interceptPaneSlash, markCrewmateSent, announceSent, composerRef, mountedRef, slotKeyRef, setInput, setPendingFiles, takeRecovered])

  // Mid-turn steer: inject the composer content into the RUNNING turn instead
  // of queueing behind it. The pane's counterpart to ChatPage.steer, on the
  // same chat-core transport (`sendTurn` with the `steer` flag) — a steer is
  // the same POST as a send, and the receipt is read the same way: `sendTurn`
  // never rejects, so every outcome is a status, not an error callback.
  //
  // The optimistic bubble is minted `{ steer, optimistic, sendId }` and
  // addressed to THIS slot; the store already reconciles a `steer_push` echo
  // against a slot-scoped bubble by sendId (appendSlotMessage's steer branch),
  // so no store change is needed for a second steer host.
  //
  // kiro-cli's steer channel is TEXT-ONLY, so attachments ride as ChatPage's
  // steer sends them — inlined by prepareSendPayload (images as markdown, other
  // files as `[attached_file N]` tokens), the same wire shape doSend now uses.
  const doSteer = useCallback((opts?: { auto?: boolean }) => {
    // Nothing to inject into: busy purely because background sub-agents are
    // still running (the parent turn already ended). Same intent — act on
    // this now — so start a real turn through the normal send path with the
    // steer flag, leaving doSend owning the draft and bubble bookkeeping
    // (it inlines attachments as this path does below, so a send the server
    // demotes to the text-only queue still carries them).
    //
    // "No turn" is read from the slot's server flag too, not only this tab's
    // stream state: a background slot (a crewmate DM) turns busy here only on
    // a chunk or tool frame, so while its turn thinks, or was already running
    // when the pane mounted, the stream state still reads idle. Taking the
    // send path then minted no bubble (the slot is busy) and the message
    // showed only when the server echoed it. A stale flag
    // is safe: the server finds no turn, dispatches one, and the receipt's
    // `turn` ruling demotes the steer bubble to a plain row.
    if (!running && !paneSlot?.running) return doSend(undefined, true)
    // A command typed mid-turn is still a command, never steered in as text
    // (ChatPage's steer gates on the same matcher).
    if (interceptPaneSlash()) return
    const raw = input.trim()
    const askAtSteer = capturePendingAskId(store.getState().chat.pendingQuestions, slotKey)
    const files = pendingFiles
    const sentQuote = consumeQuote('').quote
    // A steer cannot restore what it cleared on an empty payload, so refuse a
    // payload of nothing (the same `isEmptyTurn` ChatPage's steer asks).
    // A staged quote alone is a payload.
    if (isEmptyTurn({ text: raw, files, quote: sentQuote })) return
    // A steer while STREAMING dictation is live ends the dictation, like
    // doSend: this path clears the composer below, and a partial landing after
    // the clear would rebuild the sent text (see useComposerVoice.disarmForSend).
    // AFTER the empty-payload check, like doSend: an Enter on an empty composer
    // before the first partial lands sends nothing and must not end the capture.
    composerRef.current?.voice()?.disarmForSend()
    // The text-only steer turn: files inlined, the live paste tokens expanded
    // (ChatPage's steer shows the expanded text in its bubble too, so this one
    // does), the quote opening the text.
    const wasDictated = takeDictated(slotKey, PANE_DICTATION_SCOPE)
    const turn = buildOutgoingTurn({ text: raw, files, pastes: pasteBlocks, quote: sentQuote, dictationNote: wantsDictationNote(wasDictated) }, 'steer')
    const { wire: txt, pastes: steerPastes } = turn
    const sendId = mintSendId()
    if (wasDictated) noteDictatedSend(sendId)
    // `meta.files` is the ORDERED non-image list the `[attached_file N]`
    // tokens index into: the transcript chip resolves marker N to
    // files[N-1]. Without it the renderer falls back to a whitespace-bounded
    // path capture, which truncates a filename containing spaces. The steer
    // channel itself is text-only, but the echo reconciles by merging meta
    // onto this bubble, so the index rides the row from here.
    const steerMeta = { sendId, ...turn.meta }
    // Drain the per-frame chunk buffer first, same as ChatPage's steer(): a
    // pre-steer chunk still pending in useWebSocket's buffer would otherwise
    // flush BELOW this card (see lib/pendingChunkDrain.ts).
    drainPendingChunks()
    dispatch(appendSlotMessage({
      slot: slotKey,
      message: { role: 'user', content: txt, cls: 'msg msg-u', ts: new Date().toISOString(), meta: { steer: true, optimistic: true, ...steerMeta } },
    }))
    announceSent?.(txt)
    // Cleared HERE (not in ChatInput) so text, attachments and paste blocks
    // clear atomically.
    let recovered: RecoveredSends | undefined = takeRecovered()
    setInput('')
    setPendingFiles([])
    setPasteBlocks([])
    // `auto` hands the steer-or-queue choice to the gateway for this message
    // (`decisions/points/message_steer.py`); the receipt policy below is unchanged,
    // because a decided send still comes back as a steer's `dispatched` or a
    // queue's `queued`.
    // The verdict is the prompt stash's delivery signal, as in doSend.
    if (recovered?.ids.length) markSendRecoveryResent(slotKey, recovered.ids, sendId)
    return sendTurn({ message: txt, slot: slotKey, steer: opts?.auto === true ? 'auto' : true, meta: steerMeta }).then((receipt) => {
      // Receipt policy, owned once in chat-core (issue #9457) -- the same
      // rulings as ChatPage's steerMutation. applySteerReceipt decides WHICH
      // ruling; the adapter below is this pane's HOW.
      applySteerReceipt(receipt, {
        // A confirmed echo (steer_push carrying this sendId) already reconciled
        // the bubble: the steer landed, so an indeterminate transport outcome
        // is ignored.
        echoReconciled: () => selectSendConfirmed(store.getState(), slotKey, sendId),
        sendAccepted: () => !!crewmate && selectSendAccepted(store.getState(), slotKey, sendId),
        // refused / response-late hand the payload back into this pane's
        // composer (raw text + files), addressed to the slot it was typed into.
        restore: () => {
          if (wasDictated) markDictated(slotKey, PANE_DICTATION_SCOPE)
          restoreIntoComposer(recoverQuoteInto(raw, sentQuote, mountedRef.current && slotKey === slotKeyRef.current), files, steerPastes, slotKey, recovered); recovered = undefined
        },
        reportFailure: (reason, status) => reportSendFailure(reason, status),
        // \u26A0 is NoticeCard's warn-tone selector (parseNotice).
        warnUnconfirmed: () => dispatch(appendSlotMessage({ slot: slotKey, message: { role: 'notice', content: '\u26A0\uFE0F ' + i18nT('pages.chatPage.delivery_unconfirmed'), cls: '' } })),
        // The reducer drops an optimistic bubble left standing (it would be a
        // false third copy next to the error row and the refilled composer) and
        // demotes it to a plain user row on 'turn'.
        resolveBubble: (outcome) => dispatch(resolveOptimisticSteer({ slot: slotKey, sendId, outcome: outcome === 'turn' ? 'turn' : 'queued' })),
        // A queued demotion binds the PRE-SEND composer state to its queue
        // entry, as doSend does: the card's content is the wire text with
        // inlined file markers, so cancelling it must restore the typed text
        // and re-stage the files, not hand back `[attached_file N]` with the
        // chip gone (#560).
        // Expanded for the same reason as doSend's stash: no blocks travel
        // with the card, so the token alone would restore as a dead chip.
        stashDemoted: (queueId) => queuedSendStash.set(queueId, { raw: steerPastes.length ? expandPasteTokens(raw, steerPastes) : raw, files, sent: txt, ...(sentQuote ? { quote: sentQuote } : {}), ...(wasDictated ? { dictated: true } : {}) }),
      })
      const landed = receipt.status === 'dispatched' || receipt.status === 'queued' || selectSendConfirmed(store.getState(), slotKey, sendId)
      // A steer parks no replacement record, so the records it carried away retire on proof the server holds the text, or on an `unknown` answer, which accepted it and restores nothing.
      if (landed || receipt.status === 'unknown') for (const id of recovered?.ids ?? []) forgetSendRecovery(slotKey, id)
      // Release a blocking card only once the gateway accepted the steer, so the agent is told to read a message that arrived.
      if (askAtSteer && (receipt.status === 'dispatched' || receipt.status === 'queued')) void resolveAskAfterSend(receipt.body, askAtSteer, dispatch, slotKey)
      return landed
    })
  }, [running, paneSlot?.running, doSend, input, pendingFiles, pasteBlocks, setPasteBlocks, slotKey, dispatch, reportSendFailure, restoreIntoComposer, consumeQuote, recoverQuoteInto, interceptPaneSlash, crewmate, composerRef, mountedRef, slotKeyRef, setInput, setPendingFiles, announceSent, takeRecovered])

  // The pending-question card's one-click answer (`PendingQuestionCard.onDirectSend`).
    /* No-ask_id card: the card IS the interaction, answered in one click.
       A native AskUserQuestion card is raised while its own turn is still
       running and waiting on the answer, so a plain send would queue
       behind that turn and the question would never be consumed (#10634).
       When the slot is busy the turn is live, so steer the answer INTO it
       (`steer: true`); when the turn has ended, `busy` is false and this
       starts an ordinary next turn, exactly as the non-blocking
       `ask_question` card does. `busy` is the shared `selectComposerBusy`
       rule (chatSlice) the main chat keys on too, so the two routes match.
       Steer ONLY the native card, which the server marks `native` on the
       `question_card` frame and the /pending row. The non-blocking
       `ask_question` card carries the same server `card_id` but no such
       mark: it can be answered while sub-agents keep the slot busy, and
       it must still start a next turn.

       Recovery differs by whether this is a live steer. A LIVE steer uses
       the receipt-aware policy owned by `applySteerReceipt` (issue #9457),
       exactly as the main chat's steer path: a `refused`/`transport-error`
       reports and restores; a `response-late` restores and warns
       delivery-unconfirmed -- UNLESS the `steer_push`/user echo carrying
       this send's `sendId` already reconciled the optimistic bubble, in
       which case the steer provably landed and the indeterminate HTTP
       outcome is ignored (no restore, no duplicate). That echo
       short-circuit is why a CONFIRMED steer is never handed back as if it
       failed. An IDLE answer is an ordinary send with no live turn to
       reconcile against, so it keeps the plain report-and-restore the card
       fallback has always used. `onFallbackSend` is left untouched as the
       expired-blocking-card (404) recovery path and is NOT reused here. */
  const onDirectQuestionSend = (text: string) => {
    // The card IS the interaction, answered in one click. A NATIVE
    // AskUserQuestion card (marked `native` by the server) is raised
    // while its own turn is still running and waiting on the answer, so
    // a plain send would queue behind that turn and the question would
    // never be consumed (#10634): when the slot is busy that turn is
    // live, so the answer STEERS into it. The non-blocking
    // `ask_question` card carries no such mark; it can be answered
    // while sub-agents keep the slot busy and must still start a next
    // turn, never steer.
    //
    // Both routes are otherwise ONE path: mint an optimistic user bubble
    // carrying the `sendId`, POST through `sendTurn`, and reconcile the
    // bubble through `applySteerReceipt` + `resolveOptimisticSteer`
    // exactly as `doSteer` does. `resolveOptimisticSteer` is what makes
    // every receipt cell correct without a bespoke ladder: a `turn`
    // outcome DEMOTES the bubble to a plain user row (so a dispatched
    // answer stays in the transcript and survives reload), and every
    // other outcome (`queued`/drop) REMOVES it (so a queued answer shows
    // only as its QueueStack card, never a duplicate, and a failed one
    // leaves no orphan; a crewmate chat, which draws no queue card,
    // keeps the queued answer's bubble instead). The card cleared on submit, so a genuine
    // non-delivery hands the answer back to the composer via `restore`,
    // UNLESS the `steer_push`/user echo carrying this `sendId` already
    // reconciled the bubble -- proof it landed, so no restore and no
    // duplicate. Only the `steer` POST flag and the pre-append chunk
    // drain differ between the two routes.
    const steerLive = (busy || (!!crewmate && (running || !!paneSlot?.running))) && pendingQuestion?.native === true
    const sendId = `s-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`
    // Drain the per-frame chunk buffer before the append, as `doSteer`
    // does: a pre-steer chunk still buffered means the finalize-on-steer
    // finds no streaming row, so the bubble would flush BELOW it and
    // post-steer chunks would corrupt transcript order (#6075 class).
    // Only a live steer injects into a streaming turn, so only it drains.
    if (steerLive || crewmate) drainPendingChunks()
    if (crewmate) markCrewmateSent(sendId)
    dispatch(appendSlotMessage({ slot: slotKey, message: { role: 'user', content: text, cls: 'msg msg-u', ts: new Date().toISOString(), meta: { ...(steerLive ? { steer: true } : {}), ...(crewmate ? { responsiveSend: true } : {}), optimistic: true, sendId } } }))
    announceSent?.(text)
    void sendTurn({ message: text, slot: slotKey, meta: { sendId }, ...(crewmate ? { responsive: true } : {}), ...(steerLive ? { steer: true } : {}) }).then((receipt) => {
      applySteerReceipt(receipt, {
        // A confirmed echo is stronger evidence than a missing/late HTTP
        // response: if it landed, do NOT restore (the fix for the
        // "confirmed steers restored as failed" finding).
        echoReconciled: () => selectSendConfirmed(store.getState(), slotKey, sendId),
        sendAccepted: () => !!crewmate && selectSendAccepted(store.getState(), slotKey, sendId),
        // The card cleared on submit, so the answer lives nowhere else:
        // hand it back on every non-delivered ruling. The bubble is
        // dropped by `resolveBubble` below, so this never leaves an
        // orphan row beside the restored text.
        restore: () => restoreIntoComposer(text, [], [], slotKey),
        reportFailure: (reason, status) => reportSendFailure(reason, status),
        // The leading char is NoticeCard's WARN tone selector (parseNotice
        // strips it and renders a lucide TriangleAlert -- it is never shown
        // as an emoji icon). Built from code points so the source carries
        // no emoji literal for the no-emoji-as-icons gate to match.
        warnUnconfirmed: () => dispatch(appendSlotMessage({ slot: slotKey, message: { role: 'notice', content: String.fromCodePoint(0x26A0, 0xFE0F) + ' ' + i18nT('pages.chatPage.delivery_unconfirmed'), cls: '' } })),
        // Demote the bubble to a plain user row when the answer landed on
        // a turn; drop it on every other outcome (queued/refused/late) so
        // a queued answer shows only as its QueueStack card and a failed
        // one leaves no orphan.
        resolveBubble: (outcome) => {
          // A crewmate chat keeps a queued answer's bubble: its queued
          // entry takes the bubble's place (appendCorrelatedQueue).
          if (crewmate && receipt.status === 'queued') return
          dispatch(resolveOptimisticSteer({ slot: slotKey, sendId, outcome: outcome === 'turn' ? 'turn' : 'queued' }))
        },
        // Text-only card answer: no queued-stash binding to carry.
        stashDemoted: () => undefined,
      })
    })
  }

  return { messageQuote, paneHiddenCommands, slashError, setSlashError, doSend, doSteer, onDirectQuestionSend }
}
