import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Check, MessageCircleQuestionMark, RotateCcw, CornerUpRight } from 'lucide-react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { api } from '../../api/client'
import { sendTurn, SEND_ABORT_MS, type SendReceipt } from '../../chat-core/transport/sendTurn'
import { sendFailureCopy, deliveryUnconfirmedCopy } from '../../chat-core/transport/receiptCopy'
import { sideTurnWire } from './sideTurnWire'
import { useAppSelector, useAppDispatch, useAppStore } from '../../store'
import { beginSideQueueEdit, finishSideQueueEdit, forgetSideSteerSubmittedText, noteSideQueueCancelWaiting, readSideSteerSubmittedText, recordSideSteerSubmittedText, setSideQueueEditDraft, sideClose, sideOptimisticAccepted, sideOptimisticAppend, sideOptimisticRollback, restoreSideConversation, resyncWaitingSideConversations, awaitSideRestore, sseSideQueue, sideReleaseConsumed, sideSendStatus, queueEditBroadcastAt, stageToMainComposer, takeSideQueueDroppedByClose, takeSideQueueDroppedByResyncThenClose, takeSideSteerDroppedByClose, transcriptTsMs, type SideStandingNotice } from '../../store/chatSlice'
import QueueStack from '../../components/QueueStack'
import ChatMessageList from '../../app-sdk/ChatMessageList'
import { renderAssistantBubble, type MessageRenderer } from '../../app-sdk/messageRenderers'
import FollowUpBar from '../../components/FollowUpBar'
import { deriveFollowUpOptions } from '../../app-sdk/protocol'
import { useComposerDraft, draftByteSize } from '../../app-sdk/useComposerDraft'
import ChatInput from '../../components/ChatInput'
import ErrorNotice from '../../components/ErrorNotice'
import { GUIDE_KEEP_CLEAR } from '../../guide/trustRoot'
import StatusNotice from '../../components/StatusNotice'
import { UploadAnywayButton } from '../../components/UploadAnyway'
import InfoTip from '../../components/InfoTip'
import { SlotProvider } from '../../providers/SlotContext'
import { useConnected } from '../../hooks/useConnected'
import { consumeSideChatSeed, readSideChatDraft, restoreSideChatDraft, writeSideChatDraft, writeSideChatFiles, writeSideChatPastes, useSideChatDraft } from '../../chat-core/composer/sideChatDrafts'
import { useSelectionQuoteAsk } from '../../chat-core/composer/selectionActions'
import FlyingQuote from '../../components/FlyingQuote'
import { focusComposerElement } from './composerFocus'
import { isTouchDevice } from '../../utils/isTouchDevice'
import { useSideChatUploads } from './useSideChatUploads'
import type { PasteBlock } from '../../utils/pasteTokens'
import { buildOutgoingTurn, isEmptyTurn } from '../../chat-core/composer/outgoingTurn'
import { mergeIntoDraft as appendToDraft } from '../../utils/chatDrafts'
import { activeElementIsEditable } from '../../utils/editableTarget'
import type { SideMessage, SideQueueEntry } from '../../store/chatSlice'
import type { ChatMessage } from '../../types'
import { searchableText } from '../../utils/searchableText'
import { registerModuleStateReset } from '../../lib/moduleStateReset'

import { i18nT } from '../../i18n/t'
import { announcementTail, pendingApprovalsOf, useTranscriptAnnouncement } from '../../hooks/useTranscriptAnnouncement'
import { useUserRowSpeaker } from './shared-crew/MessageByline'
import { fmtNumber } from '../../i18n/format'
const MAX_QUESTION_BYTES = 32_768
// Max auto-grow height (px) for the side-question input before it scrolls.
const MAX_INPUT_H = 240
// How long the transient "queued instead" notice stays up. It describes a moment,
// not a state, so leaving it until the next submit would let it sit beside a later
// turn it has nothing to do with.
const NOTICE_TTL_MS = 8_000
const SEND_TO_MAIN_ACK_MS = 2_000
// Stable fallbacks for a slot with no side buffer yet. An inline `?? []` allocates
// a fresh array every render, so the transcript map, the queue cards and the
// blocked-id set would all recompute on every render of an EMPTY panel — the one
// case where there is provably nothing to recompute. Never mutated: both are read
// only through `.length`, indexing and `.map`.
const EMPTY_SIDE_MESSAGES: SideMessage[] = []
const EMPTY_SIDE_QUEUE: SideQueueEntry[] = []

/** One composer submit. `steer` and `optimistic` are decided at submit time and
 *  carried along, so a mutation callback that runs later never re-derives them
 *  from state its own optimistic update already changed. */
/** `slot` is captured at submit time: the panel's prop can change under an in-flight
 *  request, and a response must land where the question was asked. */
/** The `/side/turn` acceptance body, as `api.sideTurn` types it. Read off the
 *  transport receipt's `body` passthrough on `dispatched` / `queued`. */
type SideTurnBody = Awaited<ReturnType<typeof api.sideTurn>>

type SideSubmit = { q: string; steer: boolean; optimistic: boolean; slot: string;
  /** True when `q` came from a follow-up chip rather than the composer, so the draft the
   *  user is still writing must survive the send. */
  override?: boolean
  /** The composer's TOKEN text, the blocks behind it and the staged attachments, when
   *  `q` was expanded from a collapsed paste or carries staged attachments — what a
   *  failed submit hands back, so the pill returns as a pill and a file as its chip. */
  display?: string; pastes?: PasteBlock[]; files?: string[] }

/** Per chat, the question that would start a turn and has no answer yet: Stop ends it,
 *  asking again included, as the main composer's Stop does (`holdForStop`). Kept outside
 *  the panel, which can be closed and opened again meanwhile. */
const unansweredQuestions = new Map<string, AbortController>()
/** Why Stop aborts one. The send's own deadline gives no such reason. */
const STOPPED = Symbol('stopped')
registerModuleStateReset(() => unansweredQuestions.clear())

/** Put `released` text back in the composer without discarding what is there.
 *
 *  Both texts are typed work: choosing either one destroys the other, and the
 *  released text has no other home (its card or its request is already gone), so
 *  it cannot be the one dropped. Appending keeps both and leaves the user to
 *  edit — visible, undoable by hand, and never a silent loss. */
/** Raw queued texts retained for restore-on-cancel. Only the recent past can
 *  still be cancelled, so a small window is enough. */
const MAX_SUBMITTED_RAW = 50

function relativeTime(iso: string): string | null {  const diff = Date.now() - new Date(iso).getTime()
  if (diff < 30 * 60_000) return null
  if (diff < 60 * 60_000) return `${Math.floor(diff / 60_000)}m`
  if (diff < 24 * 3600_000) return `${Math.floor(diff / 3600_000)}h`
  return `${Math.floor(diff / (24 * 3600_000))}d`
}
type SendRecovery = { text?: string; pastes?: PasteBlock[]; files?: string[]; error?: string; notice?: SideStandingNotice }
/** What a send that was not accepted hands back to the composer: the payload as
 *  the user SAW it (collapsed paste tokens plus their blocks, and its staged
 *  files) when the submit carried one, else the text that went on the wire. */
function handBack(vars: SideSubmit): Pick<SendRecovery, 'text' | 'pastes' | 'files'> {
  return vars.display !== undefined ? { text: vars.display, pastes: vars.pastes, files: vars.files } : { text: vars.q }
}


/** How long the Select-to-Ask caret nudge waits for a composer that is still
 *  lazy-loading (the Lexical editor) before it gives up on placing the caret. */
const SEED_FOCUS_WAIT_MS = 5000

export default function SideChat({ slot, onFileOpen, onFolderOpen, onArtifactOpen }: {
  slot: string
  /** Open a path named in a side reply as a Files tab of the panel this chat
   *  sits in — the same opener the host hands the main transcript. Capability
   *  by omission: absent, a path chip falls back to `MarkdownRenderer`'s own
   *  OS reveal (a clipboard copy on a remote dashboard), a path link stays a
   *  plain link. */
  onFileOpen?: (path: string, opts?: { line?: number; endLine?: number }) => void
  /** Open a folder named in a side reply as a folder tab of the same panel;
   *  absent, the folder chip takes the same OS-reveal fallback. */
  onFolderOpen?: (path: string) => void
  /** Open an artifact link as an artifact tab of the same panel; absent, the
   *  link navigates away from the chat. */
  onArtifactOpen?: (slug: string) => void
}) {
  const connected = useConnected()
  const dispatch = useAppDispatch()
  const chatStore = useAppStore()
  // The footer describes what the backend enforces, so it asks the gateway the
  // question the side turn asks itself: the selected harness, and on claude
  // whether the installed adapter honours the read-only session options. Keyed
  // under `kirocrewConfig` so a config change, which invalidates that prefix,
  // asks again. The footer claims nothing until the answer arrives. Each failure
  // is said in its own words: a config that did not load means the turn runs
  // with no tools, while a failed request only means this panel cannot say
  // which tools work.
  const sideToolsQ = useQuery({
    queryKey: ['kirocrewConfig', 'sideTools'],
    queryFn: () => api.sideTools(),
  })
  const postureError = sideToolsQ.data?.config_unavailable === true
  const readOnlyToolsAvailable = sideToolsQ.data?.read_only_tools === true
  // A page reload empties this panel, but the gateway keeps the side
  // conversation, and the next question joins it. So the panel reads the
  // gateway's copy once per page and merges it in (`restoreSideConversation`),
  // and shows the conversation the model is in. Every send waits for that read
  // (`sendMutation` below), so no question joins a conversation this panel has
  // not drawn; while the read has failed, a send hands its text back.
  const sideRestored = useAppSelector(s => s.chat.slotSideRestored?.[slot] === true)
  const restoreQ = useQuery({
    queryKey: ['sideRestore', slot],
    queryFn: async () => {
      await dispatch(restoreSideConversation(slot)).unwrap()
      return true
    },
    enabled: !!slot && !sideRestored,
    staleTime: 0,
    gcTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })
  const restoreFailed = restoreQ.isError && !sideRestored
  const reduxSide = useAppSelector(s => s.chat.slotSide[slot])
  const parentTurnCount = useAppSelector(s =>
    s.chat.messages.filter(m => m.role === 'user' || m.role === 'assistant').length
  )
  const [localError, setLocalError] = useState<string | null>(null)
  // Transient, non-error feedback (e.g. a steer the server had to demote to a
  // queue entry). Kept apart from localError so it renders as a notice, not red.
  const [localNotice, setLocalNotice] = useState<string | null>(null)
  // Length validation for the draft: nothing failed, the question simply has
  // not been sent yet, so it is a hint beside the composer — not an
  // ErrorNotice, which is for an operation that went wrong. It stays until the
  // draft changes (the user is acting on it) or a send goes out.
  const [lengthHint, setLengthHint] = useState<string | null>(null)
  // A notice that describes a STANDING state (an unconfirmed send whose text is
  // back in the composer) rather than a moment. It holds until the next submit
  // clears it: auto-dismissing it would leave restored text with no explanation
  // for a user who looks back after the TTL, and the text would be resent.
  // Lives in the store, per slot, beside the text it explains (see SideState.sendStatus).
  const sendStatus = reduxSide?.sendStatus
  // Another tab's Refresh context closed this conversation while this tab showed it.
  // Kept outside the slot's side state, which `sideClose` dropped.
  const closedElsewhere = useAppSelector(s => s.chat.slotSideClosedElsewhere?.[slot] === true)

  // The error of a failed cancel, edit or Stop belongs to the conversation another
  // tab closed. Left in place it outranks the status strip and would hide the
  // closed-in-another-tab line for as long as that line lasts.
  useEffect(() => {
    if (closedElsewhere) setLocalError(null)
  }, [closedElsewhere])

  // Retire the transient notice on its own so it cannot outlive the moment it
  // describes.
  useEffect(() => {
    if (!localNotice) return
    const t = setTimeout(() => setLocalNotice(null), NOTICE_TTL_MS)
    return () => clearTimeout(t)
  }, [localNotice])
  // The transcript is ChatMessageList's virtualized mount (chat-core P5-e):
  // it owns the scroller and the stick-to-bottom follow, so a long side
  // thread costs the DOM of its viewport, not of its history.

  const messages = reduxSide?.messages ?? EMPTY_SIDE_MESSAGES
  const isPending = reduxSide?.pending ?? false
  const queue = reduxSide?.queue ?? EMPTY_SIDE_QUEUE
  // Steer-vs-queue mode lives inside ChatInput's own split button, keyed by the
  // same slot as the main composer — the side panel and the main chat of ONE
  // session share the mode while other sessions keep their own.
  // A turn is in flight, so a submit can no longer just start one. Derived from
  // the same signal the thinking indicator uses, so the composer's affordance and
  // what the server will actually do can't disagree.
  const isBusy = isPending || (reduxSide?.streaming ?? false)

  const lastIdx = messages.length - 1
  const lastMsg = messages[lastIdx]
  const isStreaming = reduxSide?.streaming ?? false
  const isStreamingLast = lastMsg?.role === 'assistant' && isStreaming

  /** The side buffer carries only `user` / `assistant` plus an `is_error` flag, so the
   *  roles the shared transcript understands are derived here rather than stored. The last
   *  assistant message becomes `streaming` while the turn runs, which is what drives the
   *  cursor and holds the footer back until the answer settles. */
  const transcript = useMemo<ChatMessage[]>(
    () => messages.map((m, i) => {
      const streaming = i === lastIdx && isStreamingLast
      const role = m.role === 'user' ? 'user' : m.is_error ? 'error' : streaming ? 'streaming' : 'assistant'
      // A finished answer's records ride in `meta`, where the shared bubble reads
      // a main chat row's, so a flagged link draws as its chip and a removed
      // credential as its lock tag.
      const records = role === 'assistant' && (m.link_blocks !== undefined || m.redactions !== undefined)
        ? { meta: { link_blocks: m.link_blocks, redactions: m.redactions } }
        : {}
      return { role, content: m.content, cls: `msg msg-${role}`, ts: m.ts, ...records }
    }),
    [messages, lastIdx, isStreamingLast]
  )

  /** The side routes always serve this gateway's own slot, so a reply draws its
   *  lock tags and its Blocked link card's Allow on the chat page's local-slot
   *  rule. A streaming row passes no `messageTs`: its `ts` moves with each delta
   *  and would re-version its local image URLs. */
  const renderers = useMemo<readonly MessageRenderer[]>(() => [{
    id: 'assistant',
    roles: ['assistant', 'streaming'],
    render: (m, ctx) => {
      const bubble = renderAssistantBubble(m, ctx, undefined, {
        redactionSlot: slot,
        messageTs: m.role === 'streaming' ? undefined : m.ts,
        quoteHint: i18nT('components.selectionToolbar.quote_hint_side'),
      })
      return bubble === null ? null : ctx.wrapper(bubble)
    },
  }], [slot])

  // A Blocked link card's Allow or Undo on this slot changes how the gateway
  // serves its answers, so read them again.
  useEffect(() => {
    const handler = (e: Event) => {
      if ((e as CustomEvent).detail?.slot === slot) void dispatch(resyncWaitingSideConversations(slot))
    }
    window.addEventListener('mc:redaction-hosts-changed', handler)
    return () => window.removeEventListener('mc:redaction-hosts-changed', handler)
  }, [dispatch, slot])

  // Stage exactly what the transcript renders: hidden widget bodies and protocol
  // markers stay out of the composer, trailing whitespace is removed, and leading
  // indentation remains intact for whitespace-sensitive Markdown.
  // The transcript's one live region, the same decision the main chat makes:
  // a side answer is spoken once when it lands, and the side question when it
  // is sent. The shared scroller is not a live region, so without this a side
  // answer would arrive in silence. Only the reader and the agent write a side
  // conversation, so its first rows are its baseline.
  const sideApprovals = useMemo(() => pendingApprovalsOf(transcript), [transcript])
  const sideUserSpeaker = useUserRowSpeaker(transcript[transcript.length - 1]?.meta ?? undefined, slot, transcript[transcript.length - 1]?.content)
  const { announcement, announceSent } = useTranscriptAnnouncement(
    announcementTail(transcript), isBusy, undefined, `side:${slot}`, sideApprovals, transcript.length, sideUserSpeaker, transcript.length > 0,
  )
  const renderedLastAnswer = transcript[lastIdx]?.role === 'assistant'
    ? searchableText(transcript[lastIdx])
    : ''
  const settledAnswer = renderedLastAnswer.trim() ? renderedLastAnswer : ''
  const settledAnswerKey = settledAnswer
    ? [slot, lastMsg?.run_id ?? '', lastMsg?.ts ?? '', lastIdx].join(' ')
    : null
  const [addedAnswerKey, setAddedAnswerKey] = useState<string | null>(null)
  const sendToMainTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const sendToMainDone = settledAnswerKey !== null && addedAnswerKey === settledAnswerKey

  useEffect(() => () => {
    if (sendToMainTimer.current !== null) clearTimeout(sendToMainTimer.current)
  }, [])

  // Stage the settled answer for the composer of THIS slot (append, never
  // send). Keyed by `slot` because a Side Chat lives on more than one host —
  // the dashboard ChatPage and a Crew Member's ChatPane — and only the host
  // showing this slot must pick it up. The consuming host merges it against
  // that slot's live draft; the user commits it there.
  const sendToMain = useCallback(() => {
    if (!settledAnswer || !settledAnswerKey || addedAnswerKey === settledAnswerKey) return
    dispatch(stageToMainComposer({ slot, text: settledAnswer }))
    if (sendToMainTimer.current !== null) clearTimeout(sendToMainTimer.current)
    setAddedAnswerKey(settledAnswerKey)
    sendToMainTimer.current = setTimeout(() => {
      setAddedAnswerKey(current => current === settledAnswerKey ? null : current)
      sendToMainTimer.current = null
    }, SEND_TO_MAIN_ACK_MS)
  }, [settledAnswer, settledAnswerKey, addedAnswerKey, slot, dispatch])

  /** Derived from the same helper the main chat uses, so "options only after the answer
   *  settles" and "a later user message clears them" behave identically. */
  const { followUpOptions, followUpMulti, followUpSourceKey } = useMemo(
    () => deriveFollowUpOptions(transcript, isStreaming),
    [transcript, isStreaming]
  )

  /** The composer's draft behaviour, owned by the chat SDK rather than by this file: what a
   *  follow-up pick does to the text, where a handed-back submit goes, when Enter is a send
   *  and when it is an IME committing a candidate, and how tall the box may grow. Derived
   *  here from `followUpOptions`, so the hook has to be called after that. */
  // The draft lives OUTSIDE this component (chat-core's sideChatDrafts, per
  // slot): every host unmounts the panel through a control that sits right
  // beside the composer — another activity tab, the Members drawer's
  // "Details", closing it, switching members — and an uncontrolled draft died
  // with each of those. The store is the ONLY source of truth and this is a
  // subscription to it: typing, a failed request handing its text back, and
  // the selection toolbar's Ask seeding a quote all write the store, and the
  // panel re-renders from it. Controlled mode hands the hook the stored text
  // and takes every change back; `send`'s `setDraft('')` therefore clears the
  // store too. A cached copy in state was tried and rejected — a failed submit
  // restores text into the store while the panel may be bound elsewhere, and
  // a cache then hid that restored text (and the next keystroke overwrote it)
  // when the panel came back.
  const { text: storedDraft, seedTick, pastes: pasteBlocks, files: stagedFiles } = useSideChatDraft(slot)
  // Attachments: the main composer's upload flow under this panel's own side
  // key, so a side upload holds only the side Send. Finished paths are staged
  // on the slot's side draft beside the text (`stagedFiles`).
  const {
    uploadError, setUploadError, uploadHint, setUploadHint, sendHeld, uploadMutation,
    uploadFiles, dropTargetProps, uploadKey, uploadOffer, uploadAnyway,
  } = useSideChatUploads(slot)
  const onDraftChange = useCallback((next: string) => { writeSideChatDraft(slot, next); setLengthHint(null) }, [slot])
  // The collapsed paste blocks behind the `[ Paste #N · M lines ]` tokens in
  // the draft — the sidecar ChatInput needs before it collapses a large paste
  // into a chip at all. They live in the same store entry as the text (so a
  // remount restores both, and neither outlives the page), are expanded at
  // send, and clear with the text.
  const onPasteBlocksChange = useCallback((next: PasteBlock[]) => { writeSideChatPastes(slot, next) }, [slot])
  const composer = useComposerDraft({ followUpOptions, multi: followUpMulti, sourceKey: followUpSourceKey, maxBytes: MAX_QUESTION_BYTES, maxHeight: MAX_INPUT_H, draft: storedDraft, onDraftChange })
  const {
    draft, setDraft,
    picked: pickedOptions, toggleOption, mergeIntoDraft, exceedsByteLimit,
  } = composer
  // The standing notice asserts "your text is back in the composer"; once the
  // user empties the composer (they checked the transcript and the send did
  // land, so they deleted the restored copy) it would be asserting text that
  // is no longer there. Retire it with the draft.
  // Only a draft the user EMPTIED counts: the notice lands in the store in the
  // same tick the restored text is merged into React state, and the store's
  // re-render can run before that state flushes -- an "empty draft" seen then
  // is the pre-restore composer, not a user action.
  const restoredDraftSeen = useRef(false)
  useEffect(() => {
    if (!sendStatus?.notice?.restoredDraft) { restoredDraftSeen.current = false; return }
    if (draft.trim()) { restoredDraftSeen.current = true; return }
    if (restoredDraftSeen.current) {
      restoredDraftSeen.current = false
      dispatch(sideSendStatus({ slot, notice: null }))
    }
  }, [draft, sendStatus, slot, dispatch])

  /** Hand text back to the draft of the slot it belongs to — ALWAYS through the
   *  store, never through the composer's `mergeIntoDraft`: in controlled mode
   *  that resolves its updater against the render-time draft, so two failures
   *  landing in one tick (two queued edits rejected together) would both build
   *  on the same stale base and the second would erase the first's restore.
   *  `readSideChatDraft` is synchronous and current, so successive restores
   *  compose; the shown composer re-renders from the store like every other
   *  write. Restoring to a slot the panel is not showing is the same write —
   *  the store entry waits for that slot's panel.
   *
   *  This is the ONLY way an async callback may write a draft. Every writer
   *  of the draft, and why each lands on the right slot:
   *  - typing / follow-up chips / a selection Quote / `send`'s clear →
   *    `setDraft` → the slot the panel shows at that moment, which is the slot
   *    the user is acting on;
   *  - the Select-to-Ask seed → `seedSideChatDraft(slot, …)` writes the store
   *    entry of the slot that was asked about, mounted panel or not;
   *  - a cancelled queue card's release → read from `slotSide[slot]` for the
   *    slot shown; a release for a hidden slot waits in the store until that
   *    slot's panel is on screen;
   *  - a failed submit (`sendMutation.onError`) and a failed queue edit
   *    (`editQueued.onError`) → `restoreDraftTo(vars.slot, …)`: the slot
   *    captured at request time, because the panel may have been re-bound
   *    (split view's Ask, a member switch) while the request was in flight.
   *  A `mergeIntoDraft` inside a mutation callback would be the wrong-slot bug
   *  again — reach for this instead. */
  const restoreDraftTo = useCallback((target: string, text: string) => {
    writeSideChatDraft(target, appendToDraft(readSideChatDraft(target), text))
  }, [])

  // A send's failure or unconfirmed receipt hands text back to the composer of
  // the slot the send was FOR. The panel is one instance across slots
  // (ActivityViewer re-props it rather than re-keying) and may be unmounted
  // before the receipt lands, so the text goes through `restoreDraftTo` -- the
  // per-slot draft store -- never the mounted composer: a receipt for slot A
  // then lands in A's draft whether the panel shows A, shows B, or is gone,
  // and it is there when A's panel is next on screen. The status that explains
  // it (error line / standing notice) lives in the store per slot for the same
  // reason, so it reappears with the text and never shows under another slot.
  // A paste that was collapsed goes back collapsed -- the TOKEN text with its
  // blocks (`restoreSideChatDraft` carries them in) -- never as the expanded
  // lines, which would lose the tokens' identity on the retry.
  const recoverFor = useCallback((forSlot: string, r: SendRecovery) => {
    if (r.pastes?.length || r.files?.length) restoreSideChatDraft(forSlot, r.text ?? '', r.pastes, r.files)
    else if (r.text) restoreDraftTo(forSlot, r.text)
    if (r.error || r.notice) dispatch(sideSendStatus({ slot: forSlot, error: r.error, notice: r.notice }))
  }, [restoreDraftTo, dispatch])

  /** Wrapper around the native composer; the Select-to-Ask seed resolves the
   *  composer through it (`[data-composer-input]`, textarea or Lexical div) instead of a
   *  dedicated ref prop on ChatInput. */
  const composerWrapRef = useRef<HTMLDivElement | null>(null)

  // Quote on selected side-reply text: the main chat's seam
  // (chat-core/composer/selectionActions) bound to THIS composer, so the quote
  // lands here, unsent, with the same blockquote and flight. No Ask: it would
  // seed the panel the reader is already in.
  const revealSideComposer = useCallback(() => {
    requestAnimationFrame(() => {
      const el = composerWrapRef.current?.querySelector<HTMLElement>('[data-composer-input]')
      if (!el) return
      if (isTouchDevice()) el.scrollIntoView?.({ block: 'nearest' })
      else focusComposerElement(el)
    })
  }, [])
  const { onQuote, quoteFlight, endQuoteFlight } = useSelectionQuoteAsk({ setInput: setDraft, revealComposer: revealSideComposer })

  // Drain any text a cancel released, from EITHER convergence path. Merged, not
  // replaced: the released text has no other home once the server let it go, and
  // an in-progress draft is typed work too — so neither may be discarded.
  // queue_id -> the RAW text this client submitted for it. Broadcast payloads
  // are redacted on the wire, so for a credential-bearing queued question the
  // submission itself is the only honest restore source. A ref, not state: it
  // feeds event handlers and must never trigger a render. Requeued steer text
  // lives in the per-slot module record because this panel may be unmounted.
  const submittedRaw = useRef<Map<string, string>>(new Map())
  const releasedText = reduxSide?.releasedText
  // The release this component has already merged, so draining is idempotent.
  // Appending to the draft is not a safe thing to repeat, and the dispatch below
  // cannot be relied on to prevent a repeat: StrictMode runs an effect, its cleanup,
  // then the effect AGAIN against the same render's closure, so the store has not
  // changed in between and the question would land in the composer twice.
  //
  // Keyed by slot + text and cleared as soon as the store holds no release, so this
  // can only ever suppress a re-run for a release still in flight — never a genuine
  // second release of the same text. Skipping that would swap a visible duplicate for
  // a silent loss, and losing a submit is the one outcome this feature must not have.
  const mergedRelease = useRef<string | null>(null)
  useEffect(() => {
    if (!releasedText) {
      mergedRelease.current = null
      return
    }
    // Joined rather than a template literal: the i18n gate treats an interpolated
    // literal in a .tsx as user-visible copy, and this is an internal key.
    const key = [slot, releasedText].join('\u0000')
    if (mergedRelease.current === key) return
    mergedRelease.current = key
    mergeIntoDraft(releasedText)
    // Report WHAT was drained, so a cancel that appended after this render keeps
    // its text instead of being cleared along with it.
    dispatch(sideReleaseConsumed({ slot, consumed: releasedText }))
  }, [releasedText, slot, dispatch, mergeIntoDraft])

  // A requeued steer's card can arrive from the socket with its content redacted or
  // identical to the submitted text, but without the `raw` ownership marker. Rewrite
  // the card as soon as both halves are known, and only while it lacks the marker: a
  // marked card already holds this tab's latest wording, a saved edit included. The
  // module record survives a slot switch or unmount so the socket close path can apply
  // the same ownership repair when this effect cannot see the card.
  const sideQueue = reduxSide?.queue
  useEffect(() => {
    if (!sideQueue?.length) return
    for (const entry of sideQueue) {
      if (!entry.steerId) continue
      const raw = readSideSteerSubmittedText(slot, entry.steerId)
      if (raw && !entry.raw) {
        dispatch(sseSideQueue({ slot, action: 'edit', queue_id: entry.id, content: raw, raw: true }))
      }
    }
  }, [sideQueue, slot, dispatch])

  // The send goes through the chat-core transport over the side wire, so the
  // receipt is classified by the shared rule (deadline, refused vs unreadable
  // vs transport failure) and this panel only decides how to REACT per status.
  // `sendTurn` never rejects; the mutation's error slot is kept for the truly
  // unexpected throw only.
  const sendMutation = useMutation({
    // The restore read lands before the turn is asked, the way `/side` waits for
    // it: a question sent ahead of it would join the gateway's conversation before
    // this panel shows it. A read in flight is shared, so this usually waits
    // milliseconds, and never longer than the send's own deadline. A read that
    // fails or overruns sends nothing, and one that overruns stops being shared,
    // so the next send asks the gateway again (`awaitSideRestore`). Its receipt is
    // `refused`, the status for a send that definitely did not go out, so the text
    // is handed back. Its `reason` says the conversation has not loaded, which is
    // true in both cases: after a failed read, the restore notice and its Retry sit
    // beside it; while the read is still in flight past the deadline, nothing else
    // says why the text came back.
    mutationFn: async ({ q, steer, optimistic, slot: target }: SideSubmit): Promise<SendReceipt> => {
      const stopHold = optimistic ? new AbortController() : undefined
      if (stopHold) unansweredQuestions.set(target, stopHold)
      try {
        const restored = await dispatch(awaitSideRestore({ slot: target, ms: SEND_ABORT_MS })).unwrap()
        if (restored !== 'restored') return { status: 'refused', body: {}, reason: i18nT('pages.chat.sideChat.send_blocked_not_loaded') }
        const receipt = await sendTurn({ message: q, slot: target, wire: sideTurnWire(target, steer), stopHold })
        // Ended before `/side/turn` was sent, which the wire reports as it does a stalled `/side/open`.
        return receipt.status === 'transport-error' && stopHold?.signal.reason === STOPPED ? { ...receipt, status: 'response-late', unsent: true } : receipt
      } finally {
        if (stopHold && unansweredQuestions.get(target) === stopHold) unansweredQuestions.delete(target)
      }
    },
    onMutate: ({ q, optimistic, slot: target, override }: SideSubmit) => {
      setLocalError(null)
      setLocalNotice(null)
      setLengthHint(null)
      dispatch(sideSendStatus({ slot: target, error: null, notice: null }))
      if (optimistic) {
        const message: SideMessage = { role: 'user', content: q, ts: new Date().toISOString() }
        dispatch(sideOptimisticAppend({ slot: target, message }))
      }
      // Only a composer submit owns the composer's text. An override send carries its own
      // text, so clearing here would throw away a draft the user has not sent yet.
      // The blocks go with the text: `writeSideChatDraft('')` prunes every block
      // whose token left the text, which for an empty text is all of them.
      // Staged attachments are part of that composer submit and clear with it.
      if (!override) { setDraft(''); writeSideChatFiles(target, []) }
    },
    onSuccess: (receipt, vars) => {
      // Receipt policy for the side panel:
      // - `refused` / `transport-error`: nothing was accepted -- the same path
      //   the mutation's onError took before the transport: roll the optimistic
      //   bubble back and hand the text back, merged, not chosen (the user may
      //   have started a new draft while the request was in flight). The
      //   server's own reason shows when there is one (a 429 "side queue is
      //   full" is actionable), FRAMED as a send failure -- a raw reason reads
      //   as the agent erroring mid-work; otherwise the transport copy.
      // - `response-late`: the deadline fired with no answer. The text is
      //   handed back under a STANDING "unconfirmed" notice (the ChatEmbed
      //   policy; held until the next submit, not auto-dismissed): a late turn
      //   the server does honour will show up in the transcript (its SSE frame
      //   appends the user row), and the user is told to look before resending.
      //   An idle send's optimistic bubble is rolled back too: unlike ChatPane,
      //   this panel has no slot poll that could ever clear `pending`, so a
      //   bubble kept "pending" for a turn the server may never have received
      //   would strand the panel busy for good -- refresh disabled, a thinking
      //   indicator that never ends, the next send demoted to a queue entry
      //   behind a phantom turn. A chip send (`override`) never consumed the
      //   draft, so its notice says "tap the suggestion again" rather than claiming
      //   a restore -- and nothing is merged into a draft the user may be
      //   mid-writing.
      // - `unknown`: a 2xx was received, only the body was unreadable -- a
      //   stream cut mid-body. The server probably has the question, but the
      //   same outage can swallow the terminal SSE frame that is the ONLY
      //   thing (besides an explicit rollback) that ever clears this panel's
      //   `pending`, and reconnect refetches slots, not side state. Left
      //   alone, the bubble would sit "thinking" for good with refresh
      //   disabled. So it takes the `response-late` recovery: roll the bubble
      //   back and hand the text back under the standing notice, which tells
      //   the user to look before resending -- a turn the server did take
      //   shows up in the transcript through its SSE frames.
      // - `dispatched` / `queued`: the acceptance body below is the one
      //   `api.sideTurn` always returned; its handling is unchanged.
      if (receipt.status === 'refused' || receipt.status === 'transport-error') {
        if (vars.optimistic) dispatch(sideOptimisticRollback(vars.slot))
        // Copy is the core's (`receiptCopy.ts`, shared with ChatEmbed): a
        // composer submit hands the draft back, so its row says so; a chip
        // send never consumed the draft and keeps the bare framing.
        recoverFor(vars.slot, {
          ...(vars.override ? {} : handBack(vars)),
          error: sendFailureCopy(receipt.reason, !vars.override),
        })
        return
      }
      if (receipt.status === 'response-late' || receipt.status === 'unknown') {
        if (vars.optimistic) dispatch(sideOptimisticRollback(vars.slot))
        // The Stop came before the question went out, so nothing is left to confirm.
        if (receipt.unsent) {
          if (!vars.override) recoverFor(vars.slot, handBack(vars))
          return
        }
        recoverFor(vars.slot, vars.override
          ? { notice: { text: deliveryUnconfirmedCopy(false), restoredDraft: false } }
          : { ...handBack(vars), notice: { text: deliveryUnconfirmedCopy(true), restoredDraft: true } })
        return
      }
      const res = receipt.body as SideTurnBody
      // Same two-path convergence as cancel/edit: a queued submit's card comes
      // from whichever of the HTTP response and the WS frame lands first, so a
      // dropped socket cannot leave the queue invisible. `front` is deliberately
      // NOT set — an ordinary submit goes to the tail, and only the backend's own
      // head-inserts (requeued steers, failed drains) carry it.
      // `still_queued` is the server's answer to "does this entry exist right
      // now": a turn that ended during the request may already have drained it,
      // and synthesising a card for a drained entry shows one that 404s on
      // cancel. An older backend omits the field, so treat absent as true and
      // keep the round-4 behaviour rather than silently dropping the card.
      const stillQueued = res.still_queued ?? true
      // A pending steer stays in the running turn unless that turn requeued it and
      // the close dropped its card. A dropped-card record for its steer id is the
      // proof that the text is owned by neither the running turn nor the queue.
      if (res.steer_id && !res.queued && takeSideSteerDroppedByClose(vars.slot, res.steer_id)) {
        recoverFor(vars.slot, handBack(vars))
        return
      }
      if (vars.optimistic && res.run_id && !res.queued) {
        dispatch(sideOptimisticAccepted({ slot: vars.slot, content: vars.q, runId: res.run_id }))
      }
      // Another tab closed the conversation while this question was on its way, and
      // the gateway dropped the queue with it. The close records each dropped card's
      // queue id and, for a requeued steer, its steer id because a demoted receipt has
      // no queue id. That record survives a replacement conversation that reopens the
      // slot before this receipt arrives. The slot's closed flag covers a close whose
      // card never reached this tab. A chip's question comes back too because the close
      // took the suggestion with the transcript.
      const droppedByClose = res.queued && stillQueued && (
        (!!res.queue_id && takeSideQueueDroppedByClose(vars.slot, res.queue_id))
        || (!!res.steer_id && takeSideSteerDroppedByClose(vars.slot, res.steer_id))
      )
      if (res.queued && stillQueued && (droppedByClose || chatStore.getState().chat.slotSideClosed[vars.slot])) {
        recoverFor(vars.slot, handBack(vars))
        return
      }
      if (res.queued && res.queue_id) {
        // Record the raw text even when the entry has already drained: a cancel
        // racing the response still needs somewhere honest to restore from.
        submittedRaw.current.set(res.queue_id, vars.q)
        // Bounded by SIZE, not by whether the entry is still queued. Pruning on
        // departure would race the very thing this map exists to survive: the WS
        // frame removes the entry, the prune runs, and the HTTP handler then
        // finds nothing. Insertion order is preserved, so the oldest goes first.
        while (submittedRaw.current.size > MAX_SUBMITTED_RAW) {
          const oldest = submittedRaw.current.keys().next().value
          if (oldest === undefined) break
          submittedRaw.current.delete(oldest)
        }
      }
      // A steer whose consumption is unproven may still become a queue card, at the
      // turn's end or on an auth hold. That card gets a brand-new id and REDACTED
      // content, so record the raw text under the steer's own ledger id now — it is
      // the only handle that survives into the card.
      // Keyed on HAVING a handle, not on the outcome still being open. A steer whose
      // card the turn already made comes back `demoted`, not `pending`, and that reply
      // is the only place its ledger id is ever offered.
      if (res.steer_id) {
        recordSideSteerSubmittedText(vars.slot, res.steer_id, vars.q)
        const correlated = res.steer_id
        setCorrelatedSteerIds(prev => {
          const next = new Set(prev)
          next.add(correlated)
          // Bounded like the submitted-text record, oldest first.
          while (next.size > MAX_SUBMITTED_RAW) {
            const oldest = next.values().next().value
            if (oldest === undefined) break
            next.delete(oldest)
          }
          return next
        })
      }
      // If the requeued card already arrived on the socket, its content can be
      // redacted or identical while still lacking the `raw` ownership marker. The
      // reducer's cancel path reads the card, not this map, so mark and repair it.
      if (res.steer_id) {
        const existing = reduxSide?.queue?.find(e => e.steerId === res.steer_id)
        if (existing && !existing.raw) {
          dispatch(sseSideQueue({ slot: vars.slot, action: 'edit', queue_id: existing.id, content: vars.q, raw: true }))
          setCorrelatedQueueIds(prev => new Set(prev).add(existing.id))
        }
      }
      // The client guessed idle (`optimistic: !isBusy`) but the SERVER is
      // authoritative and says it queued this. They disagree after a reload, while
      // a restored turn's deltas wait for its final frame. Retract the bubble:
      // while queued, the question belongs to its queue card, and claiming a
      // transcript row would say it had already been asked.
      if (res.queued && vars.optimistic) dispatch(sideOptimisticRollback(vars.slot))
      if (res.queued && res.queue_id && stillQueued) {
        dispatch(sseSideQueue({ slot: vars.slot, action: 'push', queue_id: res.queue_id, content: vars.q, raw: true }))
        // Then repair the content to the RAW text. If the redacted WS frame created
        // this card first, the push above was ignored as a duplicate (it must be, or
        // a late redacted push would clobber raw text) and the card would still hold
        // the scrubbed rendering — which a cancel would hand back to the composer.
        // `edit` is the one action allowed to change content, so this lands the raw
        // copy whichever channel won the race.
        dispatch(sseSideQueue({ slot: vars.slot, action: 'edit', queue_id: res.queue_id, content: vars.q, raw: true }))
        if (res.queue_id) setCorrelatedQueueIds(prev => new Set(prev).add(res.queue_id as string))
      }
      // A steer the server could not deliver becomes a queue entry. Say so:
      // otherwise the only signal that Steer turned into Queue is a card the user
      // has to notice on their own.
      if (res.demoted) setLocalNotice(i18nT('pages.chat.sideChat.steer_demoted_to_queue'))
    },
    onError: (_err, vars) => {
      // `sendTurn` never rejects, so this is the unexpected-throw fallback only
      // (a bug in the wire, not a send outcome). Same recovery as a refusal.
      // `optimistic` rides along in the vars rather than being recomputed here:
      // dispatching the bubble flips the side to busy, so re-deriving it in this
      // callback would read the post-submit state and skip the rollback.
      if (vars.optimistic) dispatch(sideOptimisticRollback(vars.slot))
      // Nothing was accepted, so the text goes back exactly as a refusal's does:
      // merged into the draft of the slot it was SUBMITTED for, a collapsed paste
      // still collapsed, with a row saying it was not sent (`recoverFor`). A chip
      // send never took the composer's text, so none goes back.
      recoverFor(vars.slot, {
        ...(vars.override ? {} : handBack(vars)),
        error: sendFailureCopy(undefined, !vars.override),
      })
    },
  })

  // Queue ids whose cancel/edit is in flight. The card is only retired when the
  // server's frame lands, so without this a second click fires a duplicate that
  // races the first and returns 404 — reporting a failure for an action that
  // worked. Tracked per id rather than as one flag so two cards stay independent.
  const [pendingQueueIds, setPendingQueueIds] = useState<ReadonlySet<string>>(() => new Set())
  // Steer ids whose raw text this client has cached in the per-slot module record.
  // The record is not state, so this set re-renders the card when the text arrives.
  const [correlatedSteerIds, setCorrelatedSteerIds] = useState<ReadonlySet<string>>(() => new Set())
  // Queue ids whose raw text this client has cached. `submittedRaw` is a ref and
  // cannot re-render a card when it fills, so this set carries that correlation.
  const [correlatedQueueIds, setCorrelatedQueueIds] = useState<ReadonlySet<string>>(() => new Set())
  const markQueuePending = useCallback((queueId: string, pending: boolean) => {
    setPendingQueueIds(prev => {
      if (pending === prev.has(queueId)) return prev
      const next = new Set(prev)
      if (pending) next.add(queueId)
      else next.delete(queueId)
      return next
    })
  }, [])

  // Cancel and edit are SERVER-AUTHORITATIVE: the card changes only once the
  // server has confirmed. A drain can dequeue the entry between render and click,
  // so an optimistic update would claim the text was cancelled while the turn it
  // started is already running — the one divergence a queue card must never show.
  //
  // Confirmation arrives by TWO independent paths: the HTTP response here and the
  // `chat.side_queue` frame. Both dispatch the same replay-safe reducer action, so
  // whichever lands first wins and the other is a no-op — a dropped WebSocket can
  // no longer leave a card stale forever.
  const cancelQueued = useMutation({
    mutationFn: ({ queueId, slot: target }: { queueId: string; slot: string }) =>
      api.sideQueueCancel(target, queueId),
    onMutate: ({ queueId, slot: target }: { queueId: string; slot: string }) => {
      markQueuePending(queueId, true)
      noteSideQueueCancelWaiting(target, queueId, true)
    },
    onSuccess: (res, { queueId, slot: target }) => {
      // The reducer stashes the released text and the effect above drains it, so
      // on an open slot this path and the WS frame share ONE release — restoring
      // the draft here as well would double-append it. A card from a closed
      // conversation is the exception handled below: the reducer would not
      // release it, so that branch is the only release.
      // Prefer the raw text THIS client submitted. Both the card and the frame can
      // hold a redacted rendering (broadcasts are scrubbed on the wire), and for a
      // credential-bearing question that is a permanently corrupted restore. The
      // submission is the only place the raw text still exists here.
      // A requeued steer's card was never submitted AS a queue entry, so nothing is
      // stored under its id. Its steer id reaches the per-slot record that survives
      // a slot switch or unmount.
      const entry = reduxSide?.queue?.find(e => e.id === queueId)
      const raw = submittedRaw.current.get(queueId)
        ?? (entry?.steerId ? readSideSteerSubmittedText(target, entry.steerId) : undefined)
      submittedRaw.current.delete(queueId)
      if (entry?.steerId) forgetSideSteerSubmittedText(target, entry.steerId)
      // A re-read dropped this card and the conversation then closed. The reducer
      // ignores a closed slot, and a conversation opened since then has no card
      // with this id, so the cancel's text goes back to the composer from the
      // record the close kept, once, and the cancel is not applied to the newer
      // conversation.
      const now = chatStore.getState().chat
      const closed = !!now.slotSideClosed[target]
      const shown = !!now.slotSide[target]?.queue?.some(e => e.id === queueId)
      const dropped = shown ? undefined : takeSideQueueDroppedByResyncThenClose(target, queueId)
      if (closed || dropped) {
        const released = dropped ? raw ?? (dropped.content || res.content || '') : ''
        if (released) restoreDraftTo(target, released)
        return
      }
      dispatch(sseSideQueue({
        slot: target,
        action: 'cancel',
        queue_id: queueId,
        content: raw ?? res.content,
        // Vouch ONLY for a copy this client actually holds. `res.content` comes from the
        // server and is scrubbed, so marking that raw would defeat the preference.
        ...(raw !== undefined ? { raw: true } : {}),
      }))
    },
    onError: () => {
      setLocalError(i18nT('pages.chat.sideChat.queue_cancel_failed'))
    },
    onSettled: (_d, _e, { queueId, slot: target }) => {
      markQueuePending(queueId, false)
      noteSideQueueCancelWaiting(target, queueId, false)
    },
  })

  const editQueued = useMutation({
    mutationFn: ({ queueId, content, slot: target }: { queueId: string; content: string; slot: string }) =>
      api.sideQueueEdit(target, queueId, content),
    onMutate: ({ queueId, content, slot: target }: { queueId: string; content: string; slot: string }) => {
      markQueuePending(queueId, true)
      beginSideQueueEdit(target, queueId, content)
      return { broadcastAt: queueEditBroadcastAt(target, queueId) }
    },
    onSuccess: (_res, vars) => {
      finishSideQueueEdit(vars.slot, vars.queueId)
      // The edit supersedes what this client had cached for the card. A cancel PREFERS
      // the cached copy over the card's content, so leaving it stale would restore the
      // pre-edit text and throw the user's newer wording away.
      //
      // The submitted-steer fallback for the same card remains until the card is
      // handled. If this queue-id copy is evicted first, the unredacted question is
      // still safer to restore than the card's scrubbed rendering.
      submittedRaw.current.set(vars.queueId, vars.content)
      dispatch(sseSideQueue({ slot: vars.slot, action: 'edit', queue_id: vars.queueId, content: vars.content, raw: true }))
    },
    onError: (_err, vars, ctx) => {
      // A close already returned this submitted edit while removing its card. The
      // request result cannot return it again, whichever path settled the edit.
      if (finishSideQueueEdit(vars.slot, vars.queueId)) return
      // The server broadcast an edit for this card after the request went out, so the edit DID
      // land and only its response was lost. Restoring here would leave the question both
      // queued and in the composer, and it would be asked twice. Refresh both the cache
      // and the card because a later cancel or close must use the wording the server holds.
      if (queueEditBroadcastAt(vars.slot, vars.queueId) > (ctx?.broadcastAt ?? 0)) {
        submittedRaw.current.set(vars.queueId, vars.content)
        dispatch(sseSideQueue({ slot: vars.slot, action: 'edit', queue_id: vars.queueId, content: vars.content, raw: true }))
        return
      }
      setLocalError(i18nT('pages.chat.sideChat.queue_edit_failed'))
      // The editor is already closed (it closes on save, before the request resolves), so
      // this text has nowhere else to live: a 404 means the entry drained and its card is
      // gone, and a surviving card still shows the pre-edit content. Merge, never assign —
      // the composer may hold a question the user has since started typing — and into
      // the draft of the slot the edit was FOR (`vars.slot`), not whichever slot the
      // panel shows now; see `restoreDraftTo`.
      restoreDraftTo(vars.slot, vars.content)
    },
    onSettled: (_d, _e, vars) => { markQueuePending(vars.queueId, false) },
  })

  /** Queue entries in the shape QueueStack renders, so the side panel and the
   *  main composer show one card design rather than two. */
  /** Cards whose actions must not fire: a request is in flight, or the card came from a
   *  steer whose raw text this client cannot name yet, so cancelling would release the
   *  scrubbed broadcast copy instead of the question. */
  const blockedQueueIds = useMemo<ReadonlySet<string>>(() => {
    const blocked = new Set(pendingQueueIds)
    for (const entry of queue) {
      if (entry.steerId && !correlatedSteerIds.has(entry.steerId)) blocked.add(entry.id)
      // A submit in flight may already have produced this card via the scrubbed push, with its
      // raw text still travelling in the response. Bounded by the request rather than by
      // "uncorrelated", which would permanently freeze another tab's cards and anything
      // predating a refresh.
      if (sendMutation.isPending && !correlatedQueueIds.has(entry.id)) blocked.add(entry.id)
      // Text this client never held. Editing it would save the scrubbed rendering over the
      // real question, and CANCELLING it deletes the raw entry server-side while the response
      // hands back only `redact(content)` — so once the tab that typed it has closed, the
      // question would survive nowhere. The entry still drains on the next turn.
      if (entry.raw !== true) blocked.add(entry.id)
    }
    return blocked
  }, [pendingQueueIds, queue, correlatedSteerIds, correlatedQueueIds, sendMutation.isPending])

  const queueCards = useMemo<ChatMessage[]>(
    () => queue.map(e => ({ role: 'queued', content: e.content, cls: 'msg msg-q', ts: e.ts, meta: { queueId: e.id } })),
    [queue]
  )

  const refreshMutation = useMutation({
    // local close is the source of truth — backend close errors are
    // intentionally not surfaced (the side state is gone locally either way).
    mutationFn: ({ slot: target }: { slot: string }) => api.sideClose(target),
    onMutate: ({ slot: target }: { slot: string }) => {
      dispatch(sideClose(target))
    },
  })

  // Stop the in-flight side turn. ``/interrupt`` targets the slot's MAIN run, so
  // a side turn — a separate background task — needs its own cancel. The
  // backend broadcasts a terminal frame that clears streaming/pending, so the
  // composer is wired to this rather than to an optimistic local flip: the
  // server stays authoritative over run state exactly as it is for queue cards.
  // No onError copy for the idempotent case: a stop that races the turn's own
  // completion returns ``{ok: true}`` (not an error), and the terminal frame —
  // or the turn ending on its own — is the real feedback either way.
  const stopMutation = useMutation({
    mutationFn: ({ slot: target }: { slot: string; endedQuestion: boolean }) => api.sideStop(target),
    // A rejected stop (transport failure, or the handler's own 404/409) must not
    // be a silent dead end: the hung turn is still busy and this is its only
    // escape hatch, so surface the failure through the file's ErrorNotice. A press
    // that ended a question on its way out leaves that question's receipt to speak.
    onError: (_error, { endedQuestion }) => { if (!endedQuestion) setLocalError(i18nT('pages.chat.sideChat.stop_failed')) },
  })

  // Scroll follow lives in the virtualizer behind ChatMessageList; no
  // tail-keyed effect — its measurement sees every height change.

  // Select-to-Ask seed: when the user clicks "Ask" in the selection toolbar,
  // the host opens this panel and `seedSideChatDraft` (chat-core) writes the
  // selection into THIS slot's draft as a grounding blockquote — the draft
  // subscription above renders it, whether the panel was already mounted or
  // came up afterwards. What is left to do here is the focus nudge: put the
  // caret after the quote so the user immediately types the question (which
  // then fires sideOpen → sideTurn as usual). `seedTick` marks a seed still
  // WAITING for the caret (a panel mounting onto an already-seeded slot nudges
  // once on mount, which is exactly the late-mount case); the nudge consumes
  // it, so a later remount of a once-seeded slot — reopening the Side tab, a
  // member switch and back — leaves focus where the user has it.
  useEffect(() => {
    if (!seedTick) return
    const place = (el: HTMLElement) => {
      el.focus()
      if (el instanceof HTMLTextAreaElement) {
        const len = el.value.length
        el.setSelectionRange(len, len)
      } else {
        // The Lexical composer (Style Markdown While Typing) is a
        // contenteditable div; it follows the DOM selection.
        const sel = window.getSelection()
        sel?.selectAllChildren(el)
        sel?.collapseToEnd()
      }
      // Scroll to the top so the START of a long quote is visible (focusing
      // + caret-at-end scrolls to the bottom otherwise, hiding the quote).
      el.scrollTop = 0
    }
    const find = () => composerWrapRef.current?.querySelector<HTMLElement>('[data-composer-input]') ?? null
    let observer: MutationObserver | null = null
    let timer = 0
    const finish = (el: HTMLElement | null, late = false) => {
      observer?.disconnect()
      observer = null
      window.clearTimeout(timer)
      // A late mount (the lazy editor chunk resolved after the first frame)
      // must not pull focus out of a field the user moved to in the meantime;
      // the same guard `focusComposerNow` applies. The seed is still consumed.
      if (el && !(late && activeElementIsEditable())) place(el)
      consumeSideChatSeed(slot)
    }
    const frame = requestAnimationFrame(() => {
      const el = find()
      const wrap = composerWrapRef.current
      if (el || !wrap) { finish(el); return }
      // The Lexical composer is lazy-loaded, so it can be missing for a
      // while. Wait for it to mount, up to a cap, instead of consuming the
      // seed against an empty wrapper and leaving the quote unfocused.
      observer = new MutationObserver(() => { const found = find(); if (found) finish(found, true) })
      observer.observe(wrap, { childList: true, subtree: true })
      timer = window.setTimeout(() => finish(find(), true), SEED_FOCUS_WAIT_MS)
    })
    return () => {
      cancelAnimationFrame(frame)
      observer?.disconnect()
      window.clearTimeout(timer)
    }
  }, [seedTick, slot])

  // Auto-grow of the input is the SDK hook's job — the `min-h-[52px]` class below
  // still floors an empty box at ~2 rows, so this surface keeps its own resting size.

  /** `override` carries the text a follow-up chip's send arrow supplies; without it the draft
   *  is the source of truth. Every call site wraps this in an arrow, so a click event can never
   *  arrive here as the override. */
  const send = useCallback((override?: string, steerRequested = false) => {
    const typed = (override ?? draft).trim()
    // Staged attachments belong to the composer submit, never to a chip's override.
    const files = override != null ? [] : stagedFiles
    if (isEmptyTurn({ text: typed, files }) || sendMutation.isPending || !slot) return
    // Collapsed pastes expand for the model here, on both the send and the
    // steer branch (one path): the side chat is the text-only channel of
    // `buildOutgoingTurn`. The side transcript carries no per-message meta, so
    // the bubble shows the expanded text as well — what the server stores and
    // re-serves. Only a composer submit owns the composer's blocks: an
    // override (a follow-up chip) supplies its own text and has none.
    // Staged images become leading `![image](path)` lines of the question, which
    // the side turn's prompt builder attaches as image blocks.
    const { wire: q, pastes: blocks } = buildOutgoingTurn({ text: typed, files, pastes: override != null ? [] : pasteBlocks }, 'steer')
    if (exceedsByteLimit(q)) {
      // The limit is enforced in UTF-8 bytes (server contract), but a byte count is
      // not actionable to the user — report a character target instead, derived
      // from THIS text's own byte density rather than a fixed worst-case (4
      // bytes/char) floor. The fixed floor over-instructed deletion for every
      // script but all-emoji: an ASCII user was told to cut to ~8,192 chars when
      // trimming one character would do, and zh-CN (3 bytes/char) was told 8,192
      // when ~10,922 chars actually fit. Same accuracy the all-emoji case already
      // had (still 8,192 there, since emoji sit at the 4-byte floor) — just no
      // longer wrong for everything else.
      const chars = [...q].length
      const bytes = draftByteSize(q)
      const max = Math.floor((chars * MAX_QUESTION_BYTES) / bytes)
      // The count is of the EXPANDED text, so when a collapsed paste is part of
      // it the message says so: the composer visibly holds one line and a pill,
      // and a bare "yours: 12,000" against that would read as nonsense.
      setLengthHint(i18nT(blocks.length ? 'pages.chat.sideChat.question_too_long_with_paste' : 'pages.chat.sideChat.question_too_long', {
        max: fmtNumber(max),
        current: fmtNumber(chars),
      }))
      return
    }
    // While a turn runs, ChatInput's split button decides: steer injects into
    // it, queue defers. From idle both collapse to "start a turn", so the flag
    // is dropped. An optimistic bubble belongs only to a turn this submit
    // STARTS — a steer's bubble has to land above the streaming answer and a
    // queued one is a card, so the server frame places both.
    const steer = isBusy && steerRequested
    sendMutation.mutate({ q, steer, optimistic: !isBusy, slot, override: override != null, ...(blocks.length || files.length ? { display: typed, pastes: blocks, files } : {}) })
    announceSent(q)
  }, [draft, pasteBlocks, stagedFiles, slot, sendMutation, isBusy, exceedsByteLimit, announceSent])

  const displayError = sendStatus?.error ?? localError

  // A restored conversation opened before this page loaded, so its banner counts
  // the parent turns newer than its start, read when the panel renders: the parent
  // transcript can arrive after the restore.
  const openedAtMs = reduxSide?.countsTurnsSinceCreated ? transcriptTsMs(reduxSide.createdAt) : null
  const turnsSinceOpened = useAppSelector(s => openedAtMs === null ? null : s.chat.messages.filter(m =>
    (m.role === 'user' || m.role === 'assistant') && (transcriptTsMs(m.ts) ?? -Infinity) > openedAtMs
  ).length)
  const turnsBehind = reduxSide ? (turnsSinceOpened ?? parentTurnCount - reduxSide.openedAtTurnCount) : 0
  const age = reduxSide?.createdAt ? relativeTime(reduxSide.createdAt) : null
  const showBanner = !!reduxSide && messages.length > 0
  const isStale = turnsBehind >= 10 || (reduxSide?.createdAt && Date.now() - new Date(reduxSide.createdAt).getTime() >= 4 * 3600_000)

  // `slot` is read in the body, so it is declared. No stale capture is being fixed
  // here: `refreshMutation` is already a dep and `useMutation` hands back a fresh
  // object every render, so this callback is rebuilt every render either way and has
  // no stability worth protecting. `send` above declares it for the same reason.
  const handleRefresh = useCallback(() => {
    refreshMutation.mutate({ slot })
  }, [refreshMutation, slot])

  const handleQueueEditDraft = useCallback((queueId: string, content: string | undefined) => {
    setSideQueueEditDraft(slot, queueId, content)
  }, [slot])

  // Fire-and-forget: the terminal frame the backend broadcasts drives the UI
  // back to idle, so there is nothing to await here.
  const handleStop = useCallback(() => {
    const question = unansweredQuestions.get(slot)
    question?.abort(STOPPED)
    stopMutation.mutate({ slot, endedQuestion: question !== undefined })
  }, [stopMutation, slot])

  return (
    <div className="flex-1 flex flex-col min-h-0">
      {showBanner && (
        <div className={`flex items-center justify-between px-3 py-1.5 text-[12px] border-b border-border shrink-0 ${isStale ? 'bg-warn/10 text-warn-text' : 'bg-bg-hover/50 text-muted'}`}>
          <span className="italic">
            {i18nT('pages.chat.sideChat.context_from_turns_ago', { count: turnsBehind })}{age ? ` · ${age}` : ''}
          </span>
          <span className="flex items-center gap-1 shrink-0">
            <button
              onClick={() => void handleRefresh()}
              title={
                queue.length > 0
                  ? i18nT('pages.chat.sideChat.refresh_blocked_queued')
                  : isBusy
                    ? i18nT('pages.chat.sideChat.refresh_blocked_busy')
                    : undefined
              }
              // Disabled WHILE a turn runs: a running turn can hold an accepted
              // but unconsumed steer that has no queue card, so the empty-queue
              // check cannot see it and a mid-turn Refresh would silently drop
              // it. The hung-turn escape is the Stop control, which cancels the
              // turn and settles the panel; once that clears (`is_complete` flips,
              // `isBusy` falls), Refresh becomes reachable the ordinary way. So
              // the steer-loss collateral never exists and Stop is the single
              // in-flight escape.
              disabled={isBusy || refreshMutation.isPending || queue.length > 0}
              className="flex items-center gap-1 text-[11px] font-medium text-accent hover:text-accent-hover disabled:opacity-50 bg-transparent border-none cursor-pointer disabled:cursor-not-allowed"
            >
              <RotateCcw size={11} className={refreshMutation.isPending ? 'animate-spin' : ''} />
              {i18nT('pages.chat.sideChat.refresh_context')}
            </button>
            <InfoTip text={i18nT('pages.chat.sideChat.refresh_context_hint')} />
          </span>
        </div>
      )}
      <ChatMessageList
        messages={transcript}
        running={isBusy}
        renderers={renderers}
        // The host's own openers, so a path or artifact named in a side reply
        // opens where the main transcript opens it: a tab of this panel.
        onFileOpen={onFileOpen}
        onFolderOpen={onFolderOpen}
        onArtifactOpen={onArtifactOpen}
        onQuote={onQuote}
        transcript={{
          sessionId: `side:${slot}`,
          announcement,
          scrollerStyle: { paddingLeft: 12, paddingRight: 12, paddingTop: 8, paddingBottom: 8 },
          aboveRows: messages.length === 0 ? (
            <div className="flex flex-col items-center justify-center h-full text-muted gap-2 py-8">
              {/* The icon is decoration and stays faint; the sentence is the only
                  place the UI states that this transcript is discarded, so it reads
                  at full muted contrast rather than inheriting the icon's /30. */}
              <span className="text-[24px] text-muted/30"><MessageCircleQuestionMark className="lucide-inline" /></span>
              <span className="text-[13px]">{i18nT('pages.chat.sideChat.ask_a_side_question_main_agent_keeps_working')}</span>
            </div>
          ) : undefined,
          belowRows: isPending && lastMsg?.role === 'user' ? (
            <div className="flex items-center gap-1.5 px-2.5 py-2 text-muted">
              <span className="flex gap-0.5">
                <span className="w-1.5 h-1.5 rounded-full bg-current animate-pulse" style={{ animationDelay: '0ms' }} />
                <span className="w-1.5 h-1.5 rounded-full bg-current animate-pulse" style={{ animationDelay: '150ms' }} />
                <span className="w-1.5 h-1.5 rounded-full bg-current animate-pulse" style={{ animationDelay: '300ms' }} />
              </span>
              <span className="text-[12px]">{i18nT('pages.chat.sideChat.thinking')}</span>
            </div>
          ) : undefined,
        }}
      />
      {restoreFailed && (
        <div className="px-3 py-1 border-t border-border">
          {/* No hand-off: the unsent side-question draft in this panel's
              composer is unsaved local state, and a navigation would discard it.
              Retry is the recovery; until it lands, a send hands its text back. */}
          <ErrorNotice
            message={i18nT('pages.chat.sideChat.restore_failed')}
            testId="side-chat-restore-failed"
            footer={
              <button
                type="button"
                onClick={() => { void restoreQ.refetch() }}
                disabled={restoreQ.isFetching}
                className="text-[12px] font-medium text-accent hover:text-accent-hover bg-transparent border-none cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed px-0"
              >
                {i18nT('pages.chat.sideChat.restore_retry')}
              </button>
            }
          />
        </div>
      )}
      {displayError && (
        <div className="px-3 py-1 border-t border-border">
          {/* No hand-off: the side-chat composer draft (the failed question is
              merged back into it by the send's receipt handling) is unsaved
              local state — a navigation would discard it. */}
          <ErrorNotice variant="inline" message={displayError} />
        </div>
      )}
      {!displayError && lengthHint && (
        <div className="px-3 py-1 text-[12px] text-warn border-t border-border" role="status" data-testid="side-chat-length-hint">{lengthHint}</div>
      )}
      {!displayError && !lengthHint && (sendStatus?.notice || localNotice || closedElsewhere) && (
        // The standing unconfirmed notice carries a decision ("check the
        // conversation above before sending it again"), so it reads at body
        // weight; the transient demote notice and the note that another tab
        // cleared the conversation keep the muted strip.
        <div className={`px-3 py-1 text-[12px] border-t border-border ${sendStatus?.notice ? 'text-text' : 'text-muted'}`} role="status">{sendStatus?.notice?.text ?? localNotice ?? i18nT('pages.chat.sideChat.closed_in_another_tab')}</div>
      )}
      {queueCards.length > 0 && (
        <div className="shrink-0 pt-1">
          <QueueStack
            messages={queueCards}
            fuseBelow={false}
            pendingIds={blockedQueueIds}
            onCancel={qid => { if (!blockedQueueIds.has(qid)) cancelQueued.mutate({ queueId: qid, slot }) }}
            onEdit={(qid, content) => { if (!blockedQueueIds.has(qid)) editQueued.mutate({ queueId: qid, content, slot }) }}
            onEditDraft={handleQueueEditDraft}
          />
        </div>
      )}
      {settledAnswer && (
        <div className="shrink-0 px-2 pb-1">
          {/* The read-only side chat can only PROPOSE; this hands the settled
              answer to the main chat, where it can be acted on. */}
          <button
            type="button"
            onClick={sendToMain}
            aria-disabled={sendToMainDone}
            title={i18nT('pages.chat.sideChat.send_to_main_tip')}
            data-testid="side-chat-send-to-main"
            className="flex items-center gap-1.5 text-[12px] font-medium text-accent hover:text-accent-hover bg-transparent border-none cursor-pointer px-1 py-0.5"
          >
            {sendToMainDone
              ? <Check size={13} aria-hidden />
              : <CornerUpRight size={13} aria-hidden />}
            {sendToMainDone
              ? i18nT('pages.chat.sideChat.send_to_main_done')
              : i18nT('pages.chat.sideChat.send_to_main')}
          </button>
        </div>
      )}
      {followUpOptions.length > 0 && (
        <div className="shrink-0 px-2 pb-1">
          <FollowUpBar
            options={followUpOptions}
            picked={pickedOptions}
            onSelect={toggleOption}
            onSend={text => { void send(text) }}
          />
        </div>
      )}
      {/* Quote transit: the selection flies into this composer (the main chat's flight). */}
      {quoteFlight && <FlyingQuote text={quoteFlight.text} from={quoteFlight.from} targetRef={composerWrapRef} onComplete={endQuoteFlight} />}
      {/* The REAL native composer, scoped to this session's slot. The wrapper
          carries the Select-to-Ask mount signal (an attribute, not the
          aria-label: the label is translated, so a selector built from its
          English text matches in one language out of twelve); the seed handler
          resolves the textarea through a wrapper query. Capability shaping is by
          omission: no voice/agent/model props, so the slim surface renders none
          of that chrome — same component, fewer capabilities. Attachments are
          wired (`useSideChatUploads`), so a question can carry an image. */}
      {/* Tinted band: two composers can share one screen (the thread's and this
          one — on the Members page they sit side by side, same send arrow). One
          is off the record, the other steers a live run, so the off-record one
          must read differently at a glance, not only from the panel header. */}
      {/* `data-side-chat-slot` is a test / capture-harness hook naming the slot
          this composer belongs to (nothing in production reads it). */}
      {/* The band owns the file drag, as the main pane's root does: the hook
          counts each dragenter here against the composer's dragleaves, so
          crossing the composer's children neither ends the drag nor forgets
          an Escape that cancelled it. */}
      <div ref={composerWrapRef} data-side-chat-input="" data-side-chat-slot={slot} className="border-t border-accent/30 bg-accent/5 p-2 shrink-0" {...dropTargetProps}>
        {/* The band says what it is IN WORDS: the blind read of the tint alone
            was "two filled-in boxes that look almost identical". Same icon as
            the toolbar's Ask, so the seeded composer is recognisably where
            that button led. */}
        <div className="flex items-center gap-1.5 px-1 pb-1.5 text-[11px] font-medium text-accent" data-testid="side-chat-off-record">
          <MessageCircleQuestionMark size={12} aria-hidden />
          {i18nT('pages.chat.sideChat.off_record_marker')}
        </div>
        <SlotProvider slotId={slot}>
          <ChatInput
            value={draft}
            onChange={setDraft}
            pasteBlocks={pasteBlocks}
            onPasteBlocksChange={onPasteBlocksChange}
            onSend={() => { void send() }}
            canSteer
            onSteer={() => { void send(undefined, true) }}
            onStop={handleStop}
            isRunning={isBusy}
            placeholder={i18nT('pages.chat.sideChat.ask_a_side_question_2')}
            inputAriaLabel={i18nT('pages.chat.sideChat.ask_a_side_question')}
            typedCommandMenus={false}
            slotApprovalChrome={false}
            promptOptimizer={false}
            promptStash={false}
            connected={connected}
            onUploadFiles={uploadFiles}
            uploadSlot={uploadKey}
            pendingFiles={stagedFiles}
            onRemoveFile={path => { writeSideChatFiles(slot, stagedFiles.filter(f => f !== path)) }}
            uploading={uploadMutation.isPending || sendHeld}
            holdSend={sendHeld}
            onDrop={dropTargetProps.onDrop}
            onDragOver={dropTargetProps.onDragOver}
            onDragLeave={dropTargetProps.onDragLeave}
          />
          {/* The composer's notices are kept clear like the composer itself. */}
          <div data-testid="side-chat-composer-notices" {...GUIDE_KEEP_CLEAR}>
          <StatusNotice
            className="mx-1 mt-1.5 mb-0"
            testId="side-chat-upload-hint"
            message={uploadHint}
            onDismiss={() => setUploadHint('')}
            footer={uploadOffer ? <UploadAnywayButton onClick={() => uploadAnyway(uploadOffer)} testId="side-chat-upload-anyway" /> : undefined}
          />
          {/* No hand-off: the side question's draft in this composer is unsaved. */}
          <ErrorNotice
            className="mx-1 mt-1.5 mb-0"
            testId="side-chat-upload-error"
            message={uploadError}
            onDismiss={() => setUploadError('')}
          />
          {postureError ? (
            // No hand-off: navigating to the main chat would unmount Side Chat and
            // discard the unsent side-question draft in its composer, which still
            // works (the turn runs without tools).
            <ErrorNotice
              variant="inline"
              className="px-1 pt-1.5 text-[11px] leading-4"
              message={i18nT('pages.chat.sideChat.context_only_config_unavailable')}
              testId="side-chat-config-error"
            />
          ) : sideToolsQ.isError ? (
            // No hand-off: navigating to the main chat would unmount Side Chat and
            // discard the unsent side-question draft in its composer. The turn's own
            // posture does not depend on this answer.
            <ErrorNotice
              variant="inline"
              className="px-1 pt-1.5 text-[11px] leading-4"
              message={i18nT('pages.chat.sideChat.context_only_tools_unknown')}
              testId="side-chat-tools-unknown"
            />
          ) : sideToolsQ.isSuccess ? (
            <div role="note" className="px-1 pt-1.5 text-[11px] leading-4 text-muted">
              {readOnlyToolsAvailable
                ? i18nT('pages.chat.sideChat.context_only_tools_unavailable')
                : sideToolsQ.data?.claude_adapter_outdated === true
                  ? i18nT('pages.chat.sideChat.context_only_claude_adapter_outdated', {
                      version: sideToolsQ.data.claude_adapter_min_version,
                      command: sideToolsQ.data.claude_adapter_update_command,
                    })
                  : i18nT('pages.chat.sideChat.context_only_tools_unavailable_backend')}
            </div>
          ) : null}
          </div>
        </SlotProvider>
      </div>
    </div>
  )
}
