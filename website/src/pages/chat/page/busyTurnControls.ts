import { passExternalPrefillReview } from '../../../utils/externalPrefill'
import { useCallback, useMemo, type MutableRefObject, type RefObject } from 'react'

import type { ComposerHandle } from '../../../chat-core/composer/Composer'
import type { ComposerDraftStore } from '../../../chat-core/composer/draftStore'
import type { MessageQuote } from '../../../chat-core/composer/messageQuote'
import { buildOutgoingTurn, isEmptyTurn } from '../../../chat-core/composer/outgoingTurn'
import { noteDictatedSend, takeDictated, wantsDictationNote } from '../../../chat-core/composer/dictationProvenance'
import { mintSendId, type SendReceipt } from '../../../chat-core/transport/sendTurn'
import type { UseMessageQuote } from '../../../chat-core/composer/useMessageQuote'
import { isNonInteractiveQueued, isSystemDelivery } from '../../../components/QueueStack'
import { useQueuedMessageActions } from '../../../hooks/useQueuedMessageActions'
import { useSteerRetract } from '../../../hooks/useSteerRetract'
import { drainPendingChunks } from '../../../lib/pendingChunkDrain'
import { store, type AppDispatch } from '../../../store'
import { appendMessage, appendSlotMessage, capturePendingAskId, requestStop, selectComposerBusy, selectNewChatOpening, selectSendConfirmed, type pendingQuestionFor } from '../../../store/chatSlice'
import type { ChatMessage, ChatSlot } from '../../../types'
import { mergeIntoDraft, mergeRecoveredDraft, setDraft, takeDraftApplied } from '../../../utils/chatDrafts'
import { forgetSendRecovery, markSendRecoveryResent } from '../../../utils/sendRecoveryStore'
import { setFileDraft } from '../../../utils/chatFileDrafts'
import { restoreToComposer } from '../../../utils/composerRestore'
import { expandAll as expandPasteTokens } from '../../../utils/pasteTokens'
import { handleStopPress, isEscalationState } from '../../../utils/stopDebounce'
import { stopRefusalCopy } from '../../../chat-core/stop/useStopPress'
import { i18nT } from '../../../i18n/t'
import { answerRejectedMessage } from '../../../utils/questionAnswers'
import { interceptSlashCommand, isInterceptedSlashCommand, type SlashStage } from '../ChatInput'
import { isKasWorkflowCommand } from '../../../components/chat-input/kasSlashCommands'
import { baseRevisionFor } from '../../../api/sendRace'
import { noteComposerSent } from '../shared-crew/typingSignal'
import { parkRefusal, slashRefusal } from '../refusedPressTitles'
import type { SteerVars } from './turnActions'
import type { ComposerDraftStores } from './composerDrafts'
import type { ComposerStaging } from './composerStaging'


interface BusyTurnControlsOptions {
  activeSlot: string | null
  currentSlot: ChatSlot | undefined
  connected: boolean
  activeSlotRef: MutableRefObject<string | null>
  slotRunning: boolean
  messages: ChatMessage[]
  transcriptAuthoritative: boolean
  /** The page's send, for the busy-but-not-running case and a `/fork` prompt. */
  send: (optionText?: string, targetSlot?: string, steerNow?: boolean, isolated?: boolean, sendNow?: boolean, onUndelivered?: (kind: 'refused' | 'indeterminate', reason?: string) => void, reportConfirmed?: (confirmed: boolean) => void) => Promise<boolean>
  /** The receipt-aware steer POST (turnActions.ts's `applySteerReceipt` adapter). */
  steerMutation: {
    mutate: (vars: SteerVars) => void
    /** Same POST. Settles for every call, where `mutate`'s per-call callbacks
     *  fire only for the latest one, so the composer steer reads its verdict here. */
    mutateAsync: (vars: SteerVars) => Promise<SendReceipt>
  }
  /** The whole-message quote stage (`useMessageQuote`): a steer consumes it
   *  like a send does, and a cancelled queued send hands its quote back here. */
  messageQuote: UseMessageQuote
  composerRef: RefObject<ComposerHandle | null>
  composerSlotRef: MutableRefObject<string | null>
  /** False once the page is gone: a `/fork` landing then sends nothing, and a
   *  refused command goes back to the stored draft. */
  composerMountedRef: MutableRefObject<boolean>
  /** An embedded page (not a popout) refuses `/fork`, as its transcript hides Fork. */
  forkUnavailable: boolean
  inputRef: MutableRefObject<string>
  setInput: ComposerDraftStore['set']
  stores: ComposerDraftStores
  staging: ComposerStaging
  /** The question card on screen for the active slot, if any. */
  pendingQuestion: ReturnType<typeof pendingQuestionFor>
  /** Per-slot time of the last soft-stop press (the force-stop arming window). */
  softStopAtMapRef: MutableRefObject<Map<string, number>>
  dispatch: AppDispatch
  /** Reports a refused slash command on the composer's notice, while its
   *  origin chat is still on screen (the restored text is then right below).
   *  `null` takes the notice down: a /workflow-* command went through, so no
   *  earlier refusal stands over it. */
  onSlashRefused?: (res: { stage?: SlashStage; error?: string } | null) => void
  /** Reports a Stop the server refused (a cron run this caller may not cancel)
   *  or could not reach, on the page's action-error notice. */
  showActionError?: (message: string, title?: string) => void
  /** Speak a steered message through the transcript's live region, as a plain send is. */
  announceSent?: (markdown: string) => void
}

/**
 * The composer's controls for a turn that is already busy: steering the text
 * into the running turn (or starting a real turn when only sub-agents are
 * running), taking back a steer that turn has not read yet, answering a question
 * card raised by that turn, stopping it, and the queued-message cards' cancel /
 * interrupt / edit / reorder actions.
 */
export function useBusyTurnControls({
  activeSlot,
  currentSlot,
  connected,
  activeSlotRef,
  slotRunning,
  messages,
  transcriptAuthoritative,
  send,
  steerMutation,
  messageQuote,
  composerRef,
  composerSlotRef,
  composerMountedRef,
  forkUnavailable,
  inputRef,
  setInput,
  stores,
  staging,
  pendingQuestion,
  softStopAtMapRef,
  dispatch,
  onSlashRefused,
  showActionError,
  announceSent,
}: BusyTurnControlsOptions) {
  const { drafts, fileDrafts, pasteDrafts, sessionRefDrafts, saveDrafts } = stores
  const { pendingFilesRef, pasteBlocksRef, setPasteBlocks, setPendingFiles, pendingSessionsRef, setPendingSessions, pickedFileTokens, mergeSlotTokens } = staging
  const allQueuedMessages = useMemo(() => messages.filter(m => m.role === 'queued'), [messages])
  // Only user-typed queued messages get the interactive (edit/cancel) card
  // stack. System injections are excluded (isNonInteractiveQueued): sub-agent
  // deliveries collapse into one progress line, and synthetic turn-recovery
  // continuations (tool refusal / stalled turn / stalled tool / interrupted /
  // empty response) are machine-facing orchestration — they drain
  // automatically and must never render as an editable/cancellable "user" card
  // (editing or cancelling one corrupts the recovery). They surface as a
  // compact RecoveryCard in the transcript once dequeued instead.
  const queuedMessages = useMemo(
    () => allQueuedMessages.filter(m => !isNonInteractiveQueued(m)),
    [allQueuedMessages],
  )
  // Count sub-agent deliveries directly (not by subtraction): recovery
  // injections are also excluded from queuedMessages, but they are NOT
  // sub-agent results and must not inflate the delivery progress line.
  const systemDeliveryCount = useMemo(
    () => allQueuedMessages.filter(m => isSystemDelivery(m)).length,
    [allQueuedMessages],
  )

  // A text steer outside the composer (a chip's text, a question card's answer):
  // an optimistic steer bubble the echo reconciles by sendId, then the
  // receipt-aware steer POST, which hands the text back on a refused or
  // unconfirmed steer.
  const steerText = useCallback((text: string, slot: string, auto = false) => {
    const steerSendId = mintSendId()
    drainPendingChunks()
    dispatch(appendMessage({ role: 'user', content: text, cls: 'msg msg-u', ts: new Date().toISOString(), meta: { steer: true, optimistic: true, sendId: steerSendId } }))
    announceSent?.(text)
    steerMutation.mutate({ text, sendId: steerSendId, slot, auto, baseAtPress: baseRevisionFor(slot) })
  }, [steerMutation, dispatch, announceSent])

  // Mid-turn steer: inject the composer content into the RUNNING turn instead
  // of queueing for the next one. Mirrors send()'s payload prep so pending
  // files ride along — images become `![image](path)` markdown and other
  // files `[attached_file N]` tokens. kiro-cli's `_session/steer` is a
  // text-only channel, so unlike a queued send the image travels as its
  // absolute path for the agent to open with a tool, not as an inline
  // content block. Paste tokens are expanded for the LLM the same way
  // send() does. The POST goes through turnActions.ts's steerMutation; fire-and-forget
  // — the backend falls back to the queue if steer is unavailable, and echoes
  // the text inline via the 'steer_push' WS event. Composer, pending files,
  // paste blocks, and the per-slot drafts are all cleared HERE (not in
  // ChatInput) so text and attachments clear atomically.
  //
  // Resolves true only when the server provably holds the composer's text (a
  // `dispatched` or `queued` receipt, or a correlated echo), the verdict
  // `composerSend` gives a send. The composer's prompt stash deletes a
  // restored draft's stored copy on it, so every other path resolves false.
  const steer = useCallback(async (opts?: { auto?: boolean; text?: string }): Promise<boolean> => {
    if (!activeSlot) return false
    // A follow-up chip's own text, steered as-is: like an option send, it
    // leaves the composer draft, attachments and staged quote alone.
    const optionText = opts?.text
    // As in send(): while a new chat is being made, the typed text is on its way there.
    if (!optionText && selectNewChatOpening(store.getState())) {
      composerRef.current?.voice()?.disarmForSend()
      return false
    }
    // Text an external link put in the composer goes out only through the review dialog.
    if (!optionText && !passExternalPrefillReview([activeSlot], () => steer(opts), inputRef.current)) {
      // As in send(): dictation stops, so the held text stays the text the dialog shows.
      composerRef.current?.voice()?.disarmForSend()
      return false
    }
    // Nothing to inject into: the composer is busy purely because background
    // sub-agents are still running for this slot (spawn_run is fire-and-forget,
    // so the parent turn already ended). The intent is the same — act on this
    // text now, don't park it — so start a real turn through the normal send
    // path, which carries `ws=1` and so streams, and flag it to skip the
    // server-side hold that keeps a user message behind running sub-agents.
    // Delegating here, BEFORE the composer is read and cleared below, leaves
    // send() owning the draft, attachment and optimistic-bubble bookkeeping.
    if (!slotRunning) {
      let confirmed = false
      const delivered = await send(optionText, undefined, true, false, false, undefined, (ok) => { confirmed = ok })
      return delivered && confirmed
    }
    if (optionText) {
      // Offline, a chip send is a no-op, as send() makes it: the chip stays.
      if (!connected) return false
      composerRef.current?.voice()?.disarmForSend()
      steerText(optionText, activeSlot, opts?.auto === true)
      return false
    }
    const askAtSteer = capturePendingAskId(store.getState().chat.pendingQuestions, activeSlot)
    const raw = inputRef.current.trim()
    const files = pendingFilesRef.current
    // Dropped session references ride the steer as links, exactly as on a
    // send. They are not a steer payload on their own: the busy send button
    // is not offered for a refs-only composer (busySend.tsx), so a bare ref
    // waits for the turn to end and rides the idle send.
    const sessionRefs = pendingSessionsRef.current
    // A staged quote alone is a payload; a slash command is not a send, so the
    // quote stays staged through it.
    const steerQuote = isInterceptedSlashCommand(raw) ? null : messageQuote.consume('').quote
    if (isEmptyTurn({ text: raw, files, quote: steerQuote })) return false
    // Same rule as send(): a steer while STREAMING dictation is live ends the
    // dictation before the composer is cleared below. AFTER the empty-payload
    // check, like send(): an Enter on an empty composer before the first
    // partial has landed sends nothing, so it must not end the capture — that
    // would drop the utterance in flight with nothing to show for it.
    composerRef.current?.voice()?.disarmForSend()
    // Client-side slash commands (/side, /onboarding) are UI commands, not
    // turn content: they must work identically whether the agent is mid-turn
    // or idle. Without this guard the command text is steered into the
    // running turn as a literal message and the command never runs (#1857).
    // interceptSlashCommand is async, so gate on the sync matcher first and
    // fire-and-forget the handler — same contract as send()'s intercepted
    // branch, which also doesn't await side-open before clearing the composer.
    if (isInterceptedSlashCommand(raw)) {
      // Expand paste tokens first: a large paste after "/side " sits in the
      // composer as a `[ Paste #N ]` token whose backing block is cleared
      // below — without expansion the side chat would receive the literal
      // token instead of the pasted content.
      const pastes = pasteBlocksRef.current
      const cmdTxt = pastes.length ? expandPasteTokens(raw, pastes) : raw
      // Fire-and-forget, but recoverable: on failure (409 side turn in
      // flight, 400 question too long, side-open rejected) the question is
      // merged back so it is never silently lost. The restore is bound to
      // the ORIGINATING slot, captured here — the user may switch slots
      // before the rejection lands. On-screen and settled (same dance as
      // ChatPage's voice-transcript delivery): merge into the live composer.
      // Otherwise: merge into the origin slot's persisted draft.
      // mergeIntoDraft appends after a paragraph break instead of replacing,
      // so text the user typed in the meantime survives alongside the
      // recovered question (same contract as the hand-off paths).
      const originSlot = activeSlotRef.current
      void interceptSlashCommand(cmdTxt, originSlot, dispatch, { sendToFork: (key, prompt) => { if (!connected || !composerMountedRef.current) return false; void send(prompt, key); return true }, forkUnavailable }).then(res => {
        if (!res.intercepted || !originSlot) return
        if (!res.failed) {
          if (isKasWorkflowCommand(cmdTxt) && originSlot === activeSlotRef.current) onSlashRefused?.(null)
          return
        }
        // A page left meanwhile has no composer and a stale draft map.
        if (!composerMountedRef.current) { restoreToComposer(originSlot, cmdTxt); if (!res.unconfirmed) parkRefusal(originSlot, slashRefusal(res)); return }
        const onScreen = originSlot === activeSlotRef.current && composerSlotRef.current === originSlot
        if (onScreen) {
          setInput(mergeIntoDraft(inputRef.current, cmdTxt))
          // UNCONFIRMED is not a refusal: the text comes back, and the side
          // panel's own standing notice is the report.
          if (!res.unconfirmed) onSlashRefused?.(res)
        } else {
          const merged = mergeIntoDraft(drafts.current[originSlot], cmdTxt)
          setDraft(drafts.current, originSlot, merged)
          // Mid-switch guard (same as the voice-transcript delivery): if the
          // composer still belongs to originSlot — activeSlot advanced in
          // render but the outgoing-slot persist effect hasn't run yet — that
          // effect will flush inputRef.current into drafts[originSlot] and
          // overwrite the merge. Carry the merged value into inputRef too so
          // the flush preserves it.
          if (composerSlotRef.current === originSlot) inputRef.current = merged
          saveDrafts()
          if (!res.unconfirmed) parkRefusal(originSlot, slashRefusal(res))
        }
      })
      // The composer's draft is consumed, so its typing lease ends now.
      noteComposerSent(originSlot)
      setInput(''); setPasteBlocks([])
      return false
    }
    // The text-only steer turn (`buildOutgoingTurn`): files inlined, folder
    // tokens kept in their `@rel/` form (a marker with no `meta.dirs` to
    // replay against would truncate a spaced path), staged session references
    // appended as links, the live paste tokens expanded, the quote opening
    // the text.
    // The note ends the steered text too. The note-free text and the
    // provenance ride the mutation, so a steer that is handed back restores
    // exactly what was typed and puts the provenance back (turnActions' `handBack`).
    const wasDictated = takeDictated(activeSlot)
    const steerInput = { text: raw, files, pastes: pasteBlocksRef.current, sessionRefs, quote: steerQuote }
    const turn = buildOutgoingTurn(steerInput, 'steer')
    const typedTxt = turn.wire
    const llmTxt = wantsDictationNote(wasDictated) ? buildOutgoingTurn({ ...steerInput, dictationNote: true }, 'steer').wire : typedTxt
    // `meta.files` is the ordered non-image list the `[attached_file N]`
    // markers index into: the transcript chip resolves marker N to
    // files[N-1]. Without it the renderer falls back to a whitespace-bounded
    // path capture, which truncates a filename containing spaces. It rides
    // both the optimistic bubble and the POST, so the echo that reconciles
    // the bubble and the persisted row both carry it.
    const steerFiles = turn.meta.files
    // Optimistically show the steered text immediately. Steer is the default
    // mid-turn action (split send button), so pressing Enter while a turn is
    // running routes here; without an optimistic bubble the message only appears
    // once the backend echoes it via the 'steer_push' WS event, making it look
    // like nothing happened until the response resumes.
    // Tagged meta.optimistic so the echo reconciles this bubble in place
    // (appendSlotMessage) instead of rendering a duplicate. The sendId is the
    // reconciliation key: it travels in the POST's meta, which both backend
    // paths persist — the accepted-steer row and the new-turn row a steer that
    // races chat_done falls onto — so the bubble is resolvable by id identity
    // whichever path the server took (#6075).
    const steerSendId = mintSendId()
    if (wasDictated) noteDictatedSend(steerSendId)
    // Drain the per-frame chunk buffer first: a pre-steer chunk still pending
    // in useWebSocket's buffer means appendMessage's finalize-on-steer finds
    // no streaming row to freeze, so that text would flush BELOW this card
    // and post-steer chunks would append to it (see lib/pendingChunkDrain.ts).
    drainPendingChunks()
    dispatch(appendMessage({ role: 'user', content: llmTxt, cls: 'msg msg-u', ts: new Date().toISOString(), meta: { steer: true, optimistic: true, sendId: steerSendId, ...(steerFiles ? { files: steerFiles } : {}), ...(steerQuote ? { quote: steerQuote } : {}) } }))
    announceSent?.(llmTxt)
    // The optimistic bubble above stays a STEER bubble for an `auto` send: steer
    // is the answer every refusal keeps, so it is the honest guess while the POST
    // is in flight, and a queue answer replaces this row through the same
    // `queue_push` reconcile a manual queue uses.
    const steerSlot = activeSlot
    const recovered = takeDraftApplied(steerSlot, drafts.current[steerSlot] ?? '')
    markSendRecoveryResent(steerSlot, recovered, steerSendId)
    const verdict = steerMutation.mutateAsync({ text: llmTxt, sendId: steerSendId, slot: steerSlot, auto: opts?.auto === true, quote: steerQuote, askId: askAtSteer, files: steerFiles, baseAtPress: baseRevisionFor(steerSlot), typedText: typedTxt, dictated: wasDictated, recovered })
      .then(
        receipt => {
          const landed = receipt.status === 'dispatched' || receipt.status === 'queued' || selectSendConfirmed(store.getState(), steerSlot, steerSendId)
          // An `unknown` answer accepted the steer and restores nothing, so it retires the records too.
          if (landed || receipt.status === 'unknown') for (const id of recovered) forgetSendRecovery(steerSlot, id)
          return landed
        },
        () => false,
      )
    // Staged session references were appended to `llmTxt` as links, so they
    // are consumed with the rest of the composer. Nothing is lost on a
    // refused, failed or unconfirmed steer: steerMutation hands the whole
    // text back, links included, and a retry carries each link once.
    // Drops only this slot's own token sub-map -- see the same-shaped
    // comment at send()'s send-clear site in composerSend.ts.
    // The steer consumes the composer's draft, so its typing lease ends now.
    noteComposerSent(activeSlot)
    setInput(''); setPendingFiles([]); delete pickedFileTokens.current[activeSlot]; setPasteBlocks([]); setPendingSessions([])
    delete drafts.current[activeSlot]; delete fileDrafts.current[activeSlot]; delete pasteDrafts.current[activeSlot]; delete sessionRefDrafts.current[activeSlot]
    saveDrafts()
    return verdict
  }, [activeSlot, slotRunning, connected, forkUnavailable, send, steerText, steerMutation, messageQuote, saveDrafts, dispatch, setInput, onSlashRefused, announceSent,
    // Refs and state setters: stable, so none of these re-creates the callback.
    activeSlotRef, composerRef, composerSlotRef, composerMountedRef, inputRef, drafts, fileDrafts, pasteDrafts, sessionRefDrafts,
    pendingFilesRef, pasteBlocksRef, pendingSessionsRef, setPasteBlocks, setPendingFiles, setPendingSessions, pickedFileTokens])

  // The queue-card recipe is shared with every other host that draws a
  // QueueStack over this slot queue (#5891) — see useQueuedMessageActions for
  // why cancel/edit stay optimistic and what is deliberately left to item 1.
  //
  // Restore MERGES, via the same helper every other recovery site on this page
  // uses (send()'s failed create and failed send). Assigning was this surface's older
  // spelling and it destroyed text: cancelling two cards in a row overwrote the
  // first card's restored draft with the second's, and by then the first card had
  // already been optimistically retired, so that text existed nowhere else.
  // Update the refs and persisted slot stores before returning: useSteerRetract
  // removes its recovery record after this callback, so a reload between this
  // effect and the composer's next commit must still find the restored draft.
  const restoreQueuedDraft = useCallback(
    (text: string, files: string[], aliases?: Record<string, string[]>, quote?: MessageQuote) => {
      // The stash carries the quote the send consumed: back as a staged card
      // when the stage is free, else in the restored text.
      const recoveredText = messageQuote.recoverInto(text, quote ?? null)
      const slot = composerSlotRef.current
      if (!slot) {
        setInput(prev => mergeRecoveredDraft(prev, recoveredText))
        return false
      }
      // During a slot-switch commit the composer store already holds the
      // incoming draft, but its refs still hold the outgoing one. Persist from
      // the incoming slot stores, and merge the visible value through the
      // composer store's pure updater so neither path can copy the old chat.
      const restoredText = mergeRecoveredDraft(drafts.current[slot], recoveredText)
      const slotFiles = fileDrafts.current[slot] ?? []
      const restoredFiles = files.length
        ? [...new Set([...slotFiles, ...files])]
        : slotFiles
      setDraft(drafts.current, slot, restoredText)
      if (files.length) setFileDraft(fileDrafts.current, slot, restoredFiles)
      // The stash's alias snapshot comes back with them (fork GPT review), so
      // the restored mentions are reconciled again -- without it a
      // hand-deleted mention left a stale chip the next send re-attached.
      if (aliases) mergeSlotTokens(slot, aliases)
      const stored = saveDrafts()
      setInput(prev => mergeRecoveredDraft(prev, recoveredText))
      // Chips MERGE like the text does: paths join whatever is already staged,
      // deduped, so a re-send serializes each attachment exactly once.
      if (files.length) {
        pendingFilesRef.current = restoredFiles
        setPendingFiles(restoredFiles)
      }
      return stored
    },
    [mergeSlotTokens, setInput, setPendingFiles, composerSlotRef, messageQuote,
      pendingFilesRef, drafts, fileDrafts, saveDrafts],
  )
  const {
    onCancel: handleCancelQueued,
    onCancelAll: handleCancelAllQueued,
    onInterrupt: handleInterruptQueued,
    onEdit: handleEditQueued,
    onEditOpen: handleEditOpenQueued,
    onReorder: handleReorderQueued,
    pendingIds: queuePendingIds,
  } = useQueuedMessageActions({
    slot: activeSlot,
    allQueued: allQueuedMessages,
    visibleQueued: queuedMessages,
    restoreDraft: restoreQueuedDraft,
    // The restore merges into this composer, so a mention it writes back is
    // spelled so it cannot collide with a file already staged here.
    stagedFiles: () => pendingFilesRef.current,
    // A mention written back for a project file is spelled relative to this
    // slot's project, the spelling the composer revives a chip for on undo.
    project: () => currentSlot?.project,
  })
  // Unsend, Edit and Queue instead on a pending steer. An Edit's text comes back
  // through the same merge a cancelled queue card's does.
  const {
    onSteerAction: handleSteerAction,
    pending: steerActionPending,
    refusals: steerActionRefusals,
    requestFailures: steerActionRequestFailures,
  } = useSteerRetract({
    slot: activeSlot,
    messages,
    transcriptAuthoritative,
    slotRunning,
    restoreDraft: restoreQueuedDraft,
    stagedFiles: () => pendingFilesRef.current,
    project: () => currentSlot?.project,
  })
  /** The composer's Stop press: soft stop, then an armed force stop. */
  const stopTurn = () => {
    const slot = activeSlot
    if (!slot) return
    const isEscalation = isEscalationState(currentSlot?.stop_state)
    // Per-slot view over the map, satisfying SoftStopRef so the
    // arming window is measured against THIS slot's soft press.
    const map = softStopAtMapRef.current
    const slotRef = {
      get current() { return map.get(slot) ?? 0 },
      set current(v: number) { map.set(slot, v) },
    }
    // A failed press is reported as ChatPane reports it (useStopPress), and only
    // while the slot it was pressed on is still the one on screen. A refusal also
    // disarms the force window: the next press is a fresh soft stop.
    const press = (force: boolean) => {
      void dispatch(requestStop({ slotId: slot, force, rejectPending: true })).then((res) => {
        const failure = requestStop.fulfilled.match(res) ? res.payload : null
        if (!failure || activeSlotRef.current !== slot) return
        if (/fetch|network|load failed/i.test(failure.error)) {
          showActionError?.(i18nT('components.chatPane.stop_failed_network'))
          return
        }
        map.set(slot, 0)
        const copy = stopRefusalCopy(failure)
        showActionError?.(copy.detail || copy.message, copy.detail ? copy.message : undefined)
      })
    }
    // An 'ignore' (a rapid double-tap in the arming window) sends nothing.
    handleStopPress(
      isEscalation,
      Date.now(),
      slotRef,
      () => press(false),
      () => press(true),
    )
  }
  /** A question card's answer that could not be delivered (a 404): kept for an explicit retry. */
  const keepQuestionAnswer = (text: string, questions?: { question: string }[]) => {
    // A 404 means the blocked wait is gone and the card has
    // already cleared. Keep the user's answer in the composer
    // for an explicit retry instead of auto-sending: even with
    // a live WS, /api/chat can resolve with an HTTP error (for
    // example Kiro becoming unavailable), which would otherwise
    // leave the answer only in a non-persisted optimistic bubble.
    //
    // This runs when the POST settles, from the render the card was answered
    // in: when another chat's composer is on screen by then, the answer goes
    // to the draft of the chat it was given in, as a retired card's does.
    if (activeSlot && composerSlotRef.current !== activeSlot) restoreToComposer(activeSlot, text)
    else setInput((prev) => (prev.trim() ? `${prev}\n${text}` : text))
    // The submit was rejected, so this is an error row (ErrorNotice), not a warn notice.
    if (activeSlot) dispatch(appendSlotMessage({ slot: activeSlot, message: answerRejectedMessage(questions) }))
  }
  /** A question card's one-click answer. */
  const answerQuestionCard = (text: string) => {
    // No-ask_id card: the card IS the interaction, so answer
    // and send in one click.
    //
    // Offline, both paths below would clear the card and drop
    // the answer, so keep it in the composer for retry — the
    // same recovery the 404 path uses.
    if (!connected) {
      setInput((prev) => (prev.trim() ? `${prev}\n${text}` : text))
      return
    }
    // A native AskUserQuestion card is raised WHILE its own
    // turn is still running and waiting on the answer, so a
    // plain send would queue behind that turn and the question
    // would never be consumed (#10634). When the slot's turn
    // is live, inject the answer INTO it through the same
    // receipt-aware steer path `steer()` uses:
    // `steerMutation` hands the text back and shows the
    // delivery-unconfirmed notice on a `response-late`, so a
    // busy steer whose bubble is suppressed can never silently
    // lose the answer (the loss a raw `send(…, steerNow)`
    // through send()'s bare `response-late` return would risk).
    // `selectComposerBusy` is the shared "turn is live for this
    // slot" rule (chatSlice) both surfaces key on, so the two
    // routes cannot drift.
    //
    // When the turn has already ended (the card outlived it),
    // there is nothing to steer into: fall back to an ordinary
    // next-turn send, exactly as the non-blocking `ask_question`
    // card always does.
    //
    // Steer ONLY the native card, which the server marks
    // `native` on the `question_card` frame and the /pending
    // row. The non-blocking `ask_question` MCP card carries
    // the same server `card_id` but no such mark: it can be
    // answered while sub-agents keep the slot busy, and it
    // must still start a next turn.
    const slot = activeSlot || undefined
    const isNativeCard = pendingQuestion?.native === true
    if (slot && isNativeCard && selectComposerBusy(store.getState(), slot)) {
      steerText(text, slot)
      return
    }
    void send(text, slot)
  }
  return {
    queuedMessages, systemDeliveryCount, steer, stopTurn, keepQuestionAnswer, answerQuestionCard,
    handleCancelQueued, handleCancelAllQueued, handleInterruptQueued, handleEditQueued, handleEditOpenQueued, handleReorderQueued, queuePendingIds,
    handleSteerAction, steerActionPending, steerActionRefusals, steerActionRequestFailures,
  }
}
