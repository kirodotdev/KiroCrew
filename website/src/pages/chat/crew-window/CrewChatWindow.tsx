/** The crew chat window: a session that lives on a connected crew, shown and
 *  driven through the hub's proxy onto the PEER's own chat API.
 *
 *  Nothing here is stored on the hub. The transcript, the running flag and the
 *  pending approval are the peer's, read through `/api/instances/{id}/proxy/`,
 *  and every action (send, steer, stop, approve, continue, regenerate, rewind) calls
 *  the peer's own route for its own slot. The hub's proxy redacts every reply
 *  before it reaches this component, so peer text renders as delivered.
 *
 *  The rows and the composer are the dashboard's shared ones (the transcript
 *  list and row set a split pane draws, the composer the side panel mounts),
 *  fed with the peer's slot data, so tool lines, attachments and new row types
 *  reach a crew session without a copy here. What stays here is what only a
 *  peer has: the proxied reads, the peer's event feed, and the peer routes
 *  every action posts to (see `crewWindowRenderers.tsx` for the rows a hub
 *  must not draw from its own state). */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode, type SetStateAction } from 'react'
import { useIsMutating, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { Server, X } from 'lucide-react'
import { api, ApiError } from '../../../api/client'
import { crewPeerUrl } from '../../../api/client/instances'
import { refreshDashboardReads } from '../../../api/dashboardRefresh'
import { useAppSelector } from '../../../store'
import { useSelectInstance } from '../../../hooks/useSelectInstance'
import { Btn } from '../../../components/ui'
import ErrorNotice from '../../../components/ErrorNotice'
import { GUIDE_KEEP_CLEAR } from '../../../guide/trustRoot'
import RemoteBehindBadge from '../../../components/RemoteBehindBadge'
import Glass from '../../../components/Glass'
import ChatInput from '../../../components/ChatInput'
import KeyboardChatViewport, { KeyboardGround, KeyboardSlide } from '../../../components/chat-input/KeyboardChatViewport'
import { Composer, type ComposerHandle, type ComposerVoiceOptions } from '../../../chat-core/composer/Composer'
import { busySteerFlag } from '../../../components/chat-input/busySend'
import ChatMessageList from '../../../app-sdk/ChatMessageList'
import StatusNotice from '../../../components/StatusNotice'
import { useChatFileDrop } from '../../../components/ChatDropOverlay'
import { useQuoteJump } from '../useQuoteJump'
import EarlierMessagesBar from '../EarlierMessagesBar'
import { EMBED_PAGE_LIMIT } from '../../../app-sdk/ChatEmbed'
import { findTranscriptRow } from '../usePinnedPrompt'
import { msgIdentityKey, rowOfMessage, tailMessage } from '../../../chat-core/transcript/rowKeys'
import type { DisplayItem } from '../types'
import ChatFooter from '../ChatFooter'
import QueueStack, { SubagentDeliveryProgress, splitPaneMessages } from '../../../components/QueueStack'
import { deduplicateByMid, hydrateQueuedBubbles, normalizeQueueEntries } from '../../../store/chatSlice'
import { DOCK_CLEARANCE_PX, useComposerDockMetrics } from '../composerDockMetrics'
import { ReadOnlyCodeCtx } from '../../../components/markdown/contexts'
import { SlotProvider } from '../../../providers/SlotContext'
import { i18nT } from '../../../i18n/t'
import { errMessage } from '../../../utils/thunkError'
import { visibleHeight } from '../../../utils/keyboardCover'
import type { ChatMessage, ChatSlot } from '../../../types'
import { capsRetryInterval, closeCrewWindow, crewVersionMismatchText, markCrewWindowShown, readCrewDraft, subscribeCrewDraft, writeCrewDraft, type CrewWindowTarget } from './crewWindowStore'
import { coverSiblings } from '../../../utils/coverSiblings'
import { createCrewWindowRenderers, crewWindowSlot } from './crewWindowRenderers'
import { authRequiredIsNewest } from '../transcriptRenderers'
import { useChatSetting } from '../../../hooks/useChatSetting'
import JumpRevealContext from '../../../hooks/JumpRevealContext'
import { useCrewWindowModelPicker, type PeerModelFields } from './crewWindowModelPicker'
import { useCrewWindowAgentMode, type PeerAgentModeFields } from './crewWindowAgentMode'
import { mergeRecoveredDraft } from '../../../utils/chatDrafts'
import { sessionDisplayTitle } from '../../../utils/sessionDisplayTitle'
import { isRetractedSteerRow } from '../../../utils/invisibleText'
import { isHiddenReplyAt } from '../../../app-sdk/turnPolicyBlock'
import { isSystemNoticeRow } from '../../../lib/systemNotice'
import { injectOpensTurn } from '../RecoveryCard'
import { useStopPress } from '../../../chat-core/stop/useStopPress'
import { sendEmbedStop } from '../../../app-sdk/embedStopTransport'
import { apiErrorCode, isCrewUnreachable } from '../../../api/apiError'
import { useMessageQuote } from '../../../chat-core/composer/useMessageQuote'
import { useSelectionQuoteAsk } from '../../../chat-core/composer/selectionActions'
import FlyingQuote from '../../../components/FlyingQuote'
import { revealComposerIn } from '../composerFocus'
import type { MessageQuote } from '../../../chat-core/composer/messageQuote'
import { clearDictated, isDictated, markDictated, noteComposerEdit, takeDictated, wantsDictationNote, withDictationNote } from '../../../chat-core/composer/dictationProvenance'
import { announcementTail, pendingApprovalsOf, useTranscriptAnnouncement, type AnnouncementTail } from '../../../hooks/useTranscriptAnnouncement'
import { useUserRowSpeaker } from '../shared-crew/MessageByline'
import { TranscriptLiveRegion } from '../TranscriptLiveRegion'
import { answersDecisionCard } from '../../../utils/decisionCardAnswer'

interface PeerApproval { origin?: string; request_id?: string; request_mid?: string; request_instance?: string; tool?: string; tool_purpose?: string; more?: PeerApproval[] }
interface PeerSlot extends PeerModelFields, PeerAgentModeFields {
  /** Shared Crew: the running turn still waits in fair admission and has not started. */
  admission_queued?: boolean
  key?: string; title?: string; running?: boolean; interrupted?: boolean; agent?: string; pending_approval_info?: PeerApproval | null
  // The peer's own turn state, drawn by the composer as it draws a local one.
  stopping?: boolean; stop_state?: ChatSlot['stop_state']; stop_declined?: boolean; compacting?: boolean; project?: string
  turn?: number; turn_gen?: string
}
/** The slot detail, with the peer's own context meter reading. `next_before`
 *  is the peer's index of the first row sent, and the cursor for older rows. */
interface PeerDetail { title?: string; running?: boolean; messages?: ChatMessage[]; queue?: unknown[]; context_pct?: number; context_used_tokens?: number; context_window_tokens?: number; has_more?: boolean; next_before?: number }
/** The cached detail. `paged`, never sent by the peer, marks held rows a
 *  refresh joins rather than replaces: a press sets it, and only a join keeps it. */
type WindowDetail = PeerDetail & { paged?: true }

/** How long a burst of peer frames waits before one transcript re-read. */
const REFETCH_THROTTLE_MS = 300
/** How often an unmatched (or unreachable) crew's version is re-read. */
const CAPS_RETRY_MS = 5000
/** How far above the bottom a reader can be and still count as at the bottom. */
const FOLLOW_BOTTOM_SLACK_PX = 48
const NO_MESSAGES: ChatMessage[] = []
/** A refreshed newest page over a window holding older pages: the held rows
 *  that sit above the page's first row, then the page. Positional, by the
 *  peer's row index; a page that does not meet the held rows (on the same
 *  message at the same row), or that has nothing older (a display floor),
 *  replaces them. */
function joinNewestPage(held: WindowDetail | undefined, page: PeerDetail): WindowDetail {
  const from = held?.next_before
  const rows = held?.messages
  const at = page.next_before
  if (!held?.paged || page.has_more === false || typeof from !== 'number' || !rows || typeof at !== 'number' || at < from || at > from + rows.length) return page
  const met: ChatMessage | undefined = rows[at - from]
  const first = page.messages?.[0]
  if (!met || !first || !readingRowKey(met) || readingRowKey(met) !== readingRowKey(first)) return page
  return { ...page, messages: [...rows.slice(0, at - from), ...(page.messages ?? NO_MESSAGES)], next_before: from, has_more: held.has_more, paged: true }
}
/** A message's own timestamp identity, or '' for a row that has none. */
const explicitMessageKey = (m: ChatMessage): string => (m.meta?.clientTs as string | undefined) || m.ts || ''
/** The held reading row's message identity, told apart by `mid` on a shared timestamp. */
const readingRowKey = (m: ChatMessage): string => (explicitMessageKey(m) ? msgIdentityKey(m, explicitMessageKey) : '')
/** The tail a loaded empty transcript gives the announcement hook, so an
 *  approval that lands with a session's first row is still spoken. */
const LOADED_EMPTY_TAIL: AnnouncementTail = { ts: 'crew-window:loaded-empty' }
const NO_INSTANCES: never[] = []

/** Whether the hub redacted part of this text (its proxy marker). */
function hasRedaction(text?: string): boolean {
  return !!text?.includes('[REDACTED')
}

/** A peer row without the records that act on THIS gateway: the decision
 *  strip's verdict thumbs (on a reply, a steered user row, a compaction
 *  notice) write its decision records, and file-change chips open its
 *  files. So no peer row may draw either. */
function withoutHubRecords(m: ChatMessage): ChatMessage {
  const meta = m.meta
  if (m.decisions_strip === undefined && meta?.decisions_strip === undefined && meta?.file_changes === undefined && meta?.file_changes_omitted_files === undefined) return m
  const { decisions_strip: _row, ...rest } = m
  if (!meta) return rest
  const { decisions_strip: _strip, file_changes: _files, file_changes_omitted_files: _omitted, ...kept } = meta
  return { ...rest, meta: kept }
}

/** The peer's rewind call. `mid` is the row's own id, the only way a chat with archived rows can place it; a refusal hands it back with the edit. */
function rewindRequest(slotPath: string, ts: string, content: string, mid: string | undefined) {
  return { path: slotPath + '/rewind', body: { ts, content, ...(mid ? { at_message_id: mid } : {}) }, rewindMid: mid }
}

export default function CrewChatWindow({ target, onClose = closeCrewWindow }: { target: CrewWindowTarget; onClose?: () => void }) {
  const { instanceId, key } = target
  const queryClient = useQueryClient()
  // `?crew=all` keeps a Crew Mode root's crew members in the peer's answer, the
  // same way the local slot list asks for them.
  const slotsPath = 'api/chat/slots'
  const slotPath = slotsPath + '/' + encodeURIComponent(key)
  const slotKeyQ = useMemo(() => ['crew-window', instanceId, key, 'slot'] as const, [instanceId, key])
  const detailKeyQ = useMemo(() => ['crew-window', instanceId, key, 'detail'] as const, [instanceId, key])
  const instancesQ = useQuery({ queryKey: ['instances'], queryFn: () => api.listInstances() })
  const name = instancesQ.data?.instances.find(i => i.id === instanceId)?.name || instanceId
  const { selectInstance } = useSelectInstance(instancesQ.data?.instances ?? NO_INSTANCES)
  // A tunnel that is down answers `version: ""`, which reads as a mismatch;
  // re-ask until the versions match so a reconnect unlocks the window.
  const capsQ = useQuery({
    queryKey: ['instance-caps', instanceId], queryFn: () => api.instancesCapabilities(instanceId),
    refetchInterval: q => capsRetryInterval(q.state.data, CAPS_RETRY_MS),
  })
  const versionOk = capsQ.data?.version_match === true
  // The tunnel's own state, not the warm map: `warm` tracks only crews whose
  // dashboard pane is kept loaded, and the viewport evicts past its cap while
  // the tunnel stays up.
  const warm = useAppSelector(s => !!s.instances?.warm?.[instanceId])
  const tunnelUp = instancesQ.data?.instances.find(i => i.id === instanceId)?.status?.state === 'connected'
  const connected = (warm || tunnelUp) && versionOk

  // The peer's slot row carries `running` and the pending approval; the
  // detail carries the transcript. Both are the peer's own answers.
  const slotQ = useQuery({
    queryKey: slotKeyQ,
    queryFn: async ({ signal }) => ((await api.crewPeerGet(instanceId, slotsPath + '?crew=all', signal)) as PeerSlot[]).find(s => s.key === key) ?? null,
    enabled: versionOk,
  })
  // The newest page, under the older pages the window already holds, so every
  // refresh (feed frame, settle, reopen) keeps them.
  const detailQ = useQuery({
    queryKey: detailKeyQ,
    queryFn: async ({ signal }): Promise<WindowDetail> => {
      const page = await api.crewPeerGet(instanceId, slotPath + '?limit=' + EMBED_PAGE_LIMIT, signal) as PeerDetail
      // Read after the await, so an older page that landed meanwhile is kept.
      return joinNewestPage(queryClient.getQueryData<WindowDetail>(detailKeyQ), page)
    },
    enabled: versionOk,
  })
  // "Load earlier messages": one older page per press from the window's
  // cursor, byte-bounded by the peer like any page, as the split pane pages
  // (loadOlderSlotMessages). The session key resets the bar on a switch and
  // keeps a press in flight on the session it was made for, its bar busy
  // through a close and reopen until the press settles.
  const olderPage = useMutation({
    mutationKey: detailKeyQ,
    // So a refresh landing while the press flies joins its rows, not replaces them.
    onMutate: () => { queryClient.setQueryData<WindowDetail>(detailKeyQ, d => (d ? { ...d, paged: true } : d)) },
    mutationFn: (before: number) => api.crewPeerGet(instanceId, `${slotPath}?limit=${EMBED_PAGE_LIMIT}&before=${before}`) as Promise<PeerDetail>,
    onSuccess: (page, before) => {
      queryClient.setQueryData<WindowDetail>(detailKeyQ, d => {
        // A refresh replaced the rows, or the cursor moved.
        if (!d?.paged || d.next_before !== before) return d
        const held = d.messages ?? NO_MESSAGES
        // A row read twice (same mid, role and ts) keeps its held copy.
        return { ...d, messages: deduplicateByMid([...(page.messages ?? NO_MESSAGES), ...held]), next_before: page.next_before ?? 0, has_more: page.has_more ?? false }
      })
    },
  })
  const hasOlder = !!detailQ.data?.has_more && (detailQ.data?.next_before ?? 0) > 0
  const olderPending = useIsMutating({ mutationKey: detailKeyQ }) > 0
  const mutateOlder = olderPage.mutate

  // Live updates from the peer's event feed, held ONLY while this window is
  // open: the feed carries the peer's whole broadcast, not just this session.
  const [feedLost, setFeedLost] = useState(false)
  const [feedGen, setFeedGen] = useState(0)
  useEffect(() => {
    if (!versionOk) return
    let timer: ReturnType<typeof setTimeout> | undefined
    const refetch = () => {
      if (timer) return
      timer = setTimeout(() => {
        timer = undefined
        // A read already in flight began before this frame's write, so the
        // helper owes one more read after it, however many frames ask.
        refreshDashboardReads(queryClient, detailKeyQ)
      }, REFETCH_THROTTLE_MS)
    }
    const es = new EventSource(crewPeerUrl(instanceId, 'api/stream'))
    // A feed that opens after a loss (any error, even one before its first open, or this
    // effect re-run by the Retry button) missed frames nobody replays, so it reads the
    // peer's slot and page again. A first open with no loss reads nothing extra.
    let lost = feedGen > 0
    es.onopen = () => {
      setFeedLost(false)
      if (lost) {
        refreshDashboardReads(queryClient, slotKeyQ)
        refreshDashboardReads(queryClient, detailKeyQ)
      }
    }
    // The proxy answers a down tunnel with JSON, which EventSource refuses
    // for good (CLOSED); a transient drop it retries by itself.
    es.onerror = () => {
      lost = true
      if (es.readyState === EventSource.CLOSED) setFeedLost(true)
    }
    es.addEventListener('slots', (e: MessageEvent) => {
      try {
        const rows = JSON.parse(e.data) as PeerSlot[]
        const row = Array.isArray(rows) ? rows.find(s => s.key === key) : undefined
        if (row) {
          queryClient.setQueryData(slotKeyQ, row)
          // A slot read in flight (a reopen's catch-up) began before this frame and
          // would land over it, so the helper owes one more read after that one.
          if (queryClient.isFetching({ queryKey: slotKeyQ, exact: true }) > 0) refreshDashboardReads(queryClient, slotKeyQ)
          refetch()
        }
      } catch { /* a malformed frame changes nothing */ }
    })
    es.addEventListener('chat_message', (e: MessageEvent) => {
      try {
        // Finished rows only: the peer never puts streamed `chunk` rows on
        // this feed, so a re-read per frame is one per finished message.
        if ((JSON.parse(e.data) as { slot?: string }).slot === key) refetch()
      } catch { /* a malformed frame changes nothing */ }
    })
    return () => {
      es.close()
      if (timer) clearTimeout(timer)
    }
  }, [instanceId, key, queryClient, slotKeyQ, detailKeyQ, feedGen, versionOk])

  const [draft, setDraftState] = useState(() => readCrewDraft(target))
  const setDraft = useCallback((value: string) => {
    writeCrewDraft(target, value)
    setDraftState(value)
  }, [target])
  const [rewindTs, setRewindTs] = useState<string | null>(null)
  // The id (`meta.mid`) of the row `rewindTs` names, when it has one. Set with it.
  const rewindMid = useRef<string | undefined>(undefined)
  // Quote, as in the local chat: a staged whole message rides the next send
  // as its block plus `meta.quote`. Text only, so it works on the peer.
  const rootRef = useRef<HTMLDivElement>(null)
  const revealCrewComposer = useCallback(() => revealComposerIn(rootRef.current), [])
  const messageQuote = useMessageQuote({ slot: crewWindowSlot(instanceId, key), revealComposer: revealCrewComposer })
  // A file dropped anywhere on the window, composer included, cannot attach:
  // an upload would land on this machine, not the crew's. Say so, as the
  // composer does for a pasted file, instead of swallowing the drop.
  const [dropRefused, setDropRefused] = useState(false)
  const refuseDroppedFiles = useCallback(() => setDropRefused(true), [])
  const { dropTargetProps: fileDrop } = useChatFileDrop(refuseDroppedFiles, { cancelOnEscape: false })
  // The two editors' voice keys, as the Composer below names them, so the
  // dictation record (`dictationProvenance`) follows the box it was spoken into.
  const draftVoiceKey = crewWindowSlot(instanceId, key)
  const rewindVoiceKey = draftVoiceKey + ':rewind'
  // A rewind's edit is held beside the draft, never in it, so the session's
  // own unsent text survives a close or a rejected rewind untouched.
  const [rewindText, setRewindText] = useState('')
  // The held rewind edit as of now: the latest render's, or one staged since
  // in the same tick. Read when a refusal lands or another edit arrives.
  const heldRewind = useRef({ ts: rewindTs, text: rewindText })
  heldRewind.current = { ts: rewindTs, text: rewindText }
  /** Fold text into the session's ordinary draft (persisted), beside what is there. */
  const recoverIntoDraft = useCallback((text: string) => {
    const next = mergeRecoveredDraft(readCrewDraft(target), text)
    writeCrewDraft(target, next)
    setDraftState(next)
  }, [target])
  // A failed send from an earlier mount of this session writes the store;
  // follow it so the reopened composer shows the recovered text.
  useEffect(() => subscribeCrewDraft(target, setDraftState), [target])
  useEffect(() => markCrewWindowShown(onClose), [onClose])
  // Whether this window is still on screen: a refusal that lands after it
  // closed has no quote stage to restore into.
  const mounted = useRef(true)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  // The dock's height, so the transcript's last row clears the glass, and the
  // scroller's scrollbar gutter, which the dock stops short of: the local
  // chat's own measurement.
  const scrollerRef = useRef<HTMLDivElement>(null)
  const contentRef = useRef<HTMLDivElement>(null)
  const { inputAreaRef, dockH, dockGutter, dockRef } = useComposerDockMetrics(scrollerRef)
  // The strip the dock covers: the scroller's bottom padding and scroll
  // padding, so a `scrollIntoView` centres a row in what stays visible.
  const dockInset = dockH + DOCK_CLEARANCE_PX
  // A sent quote card lands its row in this window's own transcript. The list
  // is not virtualized: reporting its display items turns on the
  // `data-display-index` rows the landing finds, never a copy forged in
  // message content (findTranscriptRow).
  const displayItemsRef = useRef<readonly DisplayItem[]>([])
  const onDisplayItems = useCallback((items: DisplayItem[]) => { displayItemsRef.current = items }, [])
  const settle = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: slotKeyQ })
    void queryClient.invalidateQueries({ queryKey: detailKeyQ })
  }, [queryClient, slotKeyQ, detailKeyQ])
  const action = useMutation({
    // `bare` is `message` before the dictation note went on, and `dictated` the
    // composer provenance the send took; a refusal restores the one and puts
    // the other back.
    mutationFn: ({ path, body }: { path: string; body?: object; message?: string; rewindTs?: string | null; rewindMid?: string; typed?: string; quote?: MessageQuote | null; bare?: string; dictated?: boolean }) =>
      api.crewPeerPost(instanceId, path, body),
    onSettled: settle,
    // Mutation-level, not per-call: it still runs when the window closed or
    // switched while the send was in flight, so the text is never lost.
    onError: (_err, vars) => {
      if (!vars.message) return
      // Back into the rewind edit (ts and text together), unless a newer
      // rewind edit is already held: then the refused text joins the ordinary
      // draft, so neither edit is lost and no ts is paired with another
      // row's text.
      // Only an open window can hold the rewind; after close the edit goes
      // to the saved draft below instead of into unmounted state.
      const handBack = vars.bare ?? vars.message
      if (vars.rewindTs && mounted.current && !heldRewind.current.ts) {
        heldRewind.current = { ts: vars.rewindTs, text: handBack }
        if (vars.dictated) markDictated(rewindVoiceKey)
        rewindMid.current = vars.rewindMid
        setRewindTs(vars.rewindTs)
        setRewindText(handBack)
        return
      }
      // A refused quoted send puts the quote back on the stage (or, when a
      // newer one is staged, its block into the draft), never a raw block alone.
      const text = vars.quote ? messageQuote.recoverInto(vars.typed ?? '', vars.quote, mounted.current) : handBack
      if (text.trim()) {
        if (vars.dictated) markDictated(draftVoiceKey)
        recoverIntoDraft(text)
      }
    },
  })
  const composerRef = useRef<ComposerHandle>(null)
  /** Send the draft. While the peer runs, the composer's busy choice picks:
   *  a plain send the peer queues, or `steer` into the running turn. */
  const send = (steer = false) => {
    const typed = (rewindTs ? rewindText : draft).trim()
    if ((!typed && (rewindTs || !messageQuote.pendingQuote)) || action.isPending || !connected) return
    // A held rewind waits for an idle peer: mid-turn the peer refuses it.
    if (rewindTs && running) return
    // A send ends live streaming dictation before the box is cleared, or the
    // next partial rebuilds the sent text (see useComposerVoice.disarmForSend).
    composerRef.current?.voice()?.disarmForSend()
    const { quote, text: bare } = rewindTs ? { quote: null, text: typed } : messageQuote.consume(typed)
    // The dictation note, decided by THIS machine's setting, as the dictation
    // itself is. `bare` is what a refusal hands back, so the note is never
    // left in the box as text the user did not write.
    const dictated = takeDictated(rewindTs ? rewindVoiceKey : draftVoiceKey)
    const message = wantsDictationNote(dictated, bare) ? withDictationNote(bare) : bare
    const req = rewindTs
      ? rewindRequest(slotPath, rewindTs, message, rewindMid.current)
      : { path: 'api/chat?ws=1', body: { message, slot: key, ...(steer ? { steer: true } : {}), ...(quote ? { meta: { quote } } : {}) } }
    // Cleared at dispatch so text typed while the send is in flight is never
    // wiped by its success; a failure restores it only into an empty box.
    if (rewindTs) setRewindText('')
    else setDraft('')
    setRewindTs(null)
    action.mutate({ ...req, message, rewindTs, typed, quote, bare, dictated })
    speakSent(message)
  }
  // Dictation runs on THIS machine (mic + STT); only the text goes to the
  // peer, through the same send as a typed message. An auto-submit (endpoint
  // or release) picks steer or queue the way Enter does, from this window's
  // busy-send choice. It reads the latest `send` and run state through a ref.
  const autoSubmitRef = useRef<() => void>(() => {})
  const voiceOptions = useMemo<ComposerVoiceOptions>(() => ({ onAutoSubmit: () => autoSubmitRef.current() }), [])
  // Each box's edits: an emptied box holds no dictated words, so its next
  // message starts unmarked.
  const editDraft = useCallback((value: string) => { noteComposerEdit(draftVoiceKey, value); setDraft(value) }, [draftVoiceKey, setDraft])
  const editRewind = useCallback((value: string) => { noteComposerEdit(rewindVoiceKey, value); setRewindText(value) }, [rewindVoiceKey])
  // Quote on selected reply text, as in the local chat: the words land as `>`
  // lines in the box on screen (the rewind edit while one is open). No Ask:
  // the Side Chat would run on this machine, not on the crew. Neither Quote is
  // offered offline: the composer is disabled then, so the words would land
  // in a box the person cannot edit.
  // Each box is read as of now, not as of the last render: the draft from its
  // store (a recovered send may have written it since), the rewind edit from
  // its held copy, which is updated here so a second quote in the same tick
  // and a refusal both see this one.
  const setShownBox = useCallback((next: SetStateAction<string>) => {
    const held = heldRewind.current
    const text = held.ts ? held.text : readCrewDraft(target)
    const value = typeof next === 'function' ? next(text) : next
    if (held.ts) {
      heldRewind.current = { ts: held.ts, text: value }
      editRewind(value)
    } else editDraft(value)
  }, [target, editDraft, editRewind])
  const { onQuote, quoteFlight, endQuoteFlight } = useSelectionQuoteAsk({ slot: crewWindowSlot(instanceId, key), setInput: setShownBox, revealComposer: revealCrewComposer })

  const running = slotQ.data?.running ?? detailQ.data?.running ?? false
  // When the crew cannot be reached, its last-known running state is stale:
  // stop the animation so the transcript does not contradict the notice.
  const displayRunning = running && !(action.error && isCrewUnreachable(action.error))
  // Stop runs the chat pane's and the embed's press protocol: the first press
  // is the soft stop, held as an optimistic `soft_pending`, so a double-click
  // inside the arming window stays one press. The peer hard-kills on any
  // second press and drops its queue. The press goes through the embed's
  // transport (same peer route, same reply mapping) over this window's action,
  // so a failed press still lands in `action.error` and draws the notices.
  const { mutateAsync: runAction } = action
  // Whether the last stop got a reply: only then is its refusal this window's
  // own notice to draw. A failed request already shows the action's notice.
  const [stopReplied, setStopReplied] = useState(false)
  const sendStop = useCallback((force: boolean) => sendEmbedStop({
    // The transport names the route from the root; the peer proxy takes it relative.
    post: <T,>(path: string, body?: unknown) => (runAction({ path: path.replace(/^\//, ''), body: body as object }) as Promise<T>)
      .then((reply) => { setStopReplied(true); return reply }, (err: unknown) => {
        setStopReplied(false)
        // The proxy's "the crew did not answer" may come after the press reached
        // the crew and armed its cancel: a press with no answer, so `lost`.
        if (err instanceof ApiError && apiErrorCode(err) === 'proxy_peer_unreachable') throw new Error(err.message)
        throw err
      }),
  }, key, force), [runAction, key])
  // Scoped to the peer's turn, as the pane scopes it: a slot frame can miss
  // the end of a stopped turn when the queue drain starts the next one.
  const peerTurn = slotQ.data?.turn
  const turnKey = typeof peerTurn === 'number' ? `${slotQ.data?.turn_gen ?? ''}:${peerTurn}` : undefined
  const { stopState, stopDeclined, onStop, stopError, stopErrorDetail, dismissStopError } = useStopPress({
    slotKey: crewWindowSlot(instanceId, key), busy: running, serverStopState: slotQ.data?.stop_state, sendStop,
    turnScoped: true, turnKey, serverStopDeclined: !!slotQ.data?.stop_declined,
  })
  autoSubmitRef.current = () => {
    const live = running && !rewindTs
    send(!!busySteerFlag({ slotKey: crewWindowSlot(instanceId, key), busy: live, turnRunning: live, stopState, jevAutoConsented: false }))
  }
  // Resume, as locally: only on a turn the peer itself calls interrupted,
  // and not while a refused rewind is held (Send retries that first).
  const continuable = connected && !running && !rewindTs && !slotQ.data?.stopping && !!slotQ.data?.interrupted
  const continuing = action.isPending && action.variables?.path === slotPath + '/continue'
  // Show Thinking Inline, as the Sessions chat reads it.
  const collapseAllSteps = useChatSetting('collapseAllSteps')
  const approval = slotQ.data?.pending_approval_info
  // Only a native approval names its transcript row, and the peer's strict
  // check needs that row's id so a stale card cannot decide a newer request.
  // The peer may wait on several; the transcript offers the newest one's row.
  const nativeApprovals = useMemo(() => (approval ? [approval, ...(approval.more ?? [])] : [])
    .filter(a => a.origin === 'native' && a.request_id && a.request_mid), [approval])
  const nativeApproval = nativeApprovals[nativeApprovals.length - 1] ?? null
  // The shared permission row answers by its `approval_id`. A peer reuses
  // request ids, so the id alone cannot say WHICH request a card showed: each
  // row's own `meta.mid` rides in the id it hands back, and only the row the
  // peer reports pending (same id AND same mid) is answered, with that mid. A
  // stale card for a reused id makes no peer call.
  const messages = useMemo(() => (detailQ.data?.messages ?? NO_MESSAGES).map(withoutHubRecords).map(m => {
    const aid = m.meta?.approval_id
    if (m.role !== 'permission' || typeof aid !== 'string') return m
    const mid = typeof m.meta?.mid === 'string' ? m.meta.mid : ''
    return { ...m, meta: { ...m.meta, approval_id: JSON.stringify([aid, mid]) } }
  }), [detailQ.data?.messages])
  // Whether the pending row is a security-rule override card: the row offers
  // only Reject, and the hint says where the command can be allowed.
  const overrideCard = !!nativeApproval && messages.some(m => m.role === 'permission' && !!m.meta?.deny_override_rule
    && m.meta?.approval_id === JSON.stringify([nativeApproval.request_id, nativeApproval.request_mid]))
  // Text for the window's one live region, the same decision the local chat
  // makes: a reply is spoken once when it settles, an approval once when it
  // is raised, and the user's own message when it is sent. The turn state is
  // the detail's own, read with these rows: the slot frame that ends a turn
  // lands before the re-read that carries its reply, and the previous row
  // would be spoken as the reply in between.
  const tail = messages[messages.length - 1]
  // A coordinator approval (a sub-agent's) writes no transcript row, so it
  // joins the rows' approvals from the slot record, keyed on that record
  // because its id can recur. The transcript is loaded once the rows and that
  // record have both answered, so what the window opens on, an approval
  // already pending included, is recorded without speaking.
  const transcriptLoaded = !slotQ.isPending && detailQ.data !== undefined
  const coordinatorId = approval?.origin === 'coordinator' && approval.request_id ? `coordinator:${approval.request_id}:${approval.request_instance ?? ''}` : ''
  const coordinatorLabel = approval?.tool_purpose || approval?.tool || ''
  const windowApprovals = useMemo(() => {
    const rows = pendingApprovalsOf(messages)
    return coordinatorId ? [...rows, { id: coordinatorId, label: coordinatorLabel }] : rows
  }, [messages, coordinatorId, coordinatorLabel])
  const tailUserSpeaker = useUserRowSpeaker(tail?.meta ?? undefined, undefined, tail?.content)
  const { announcement, announceSent } = useTranscriptAnnouncement(
    transcriptLoaded ? (announcementTail(messages) ?? LOADED_EMPTY_TAIL) : undefined, tail?.role === 'streaming' || (detailQ.data?.running ?? running), undefined, draftVoiceKey, windowApprovals, messages.length, tailUserSpeaker, transcriptLoaded,
  )
  // Before both first reads answer the hook holds no rows, so a send then
  // would take the reply on screen for a new one: it is spoken once they have.
  const readsOut = slotQ.isPending || detailQ.isPending
  const readsOutRef = useRef(readsOut)
  readsOutRef.current = readsOut
  const heldSentRef = useRef<string | null>(null)
  const speakSent = useCallback((message: string) => {
    if (readsOutRef.current) heldSentRef.current = message
    else announceSent(message)
  }, [announceSent])
  useEffect(() => {
    const held = heldSentRef.current
    if (readsOut || held === null) return
    heldSentRef.current = null
    announceSent(held)
  }, [readsOut, announceSent])
  useEffect(() => () => { heldSentRef.current = null }, [draftVoiceKey])
  // A sign-in error keeps Resume; the composer's hint names the sign-in first.
  // Memoised: the window re-renders per keystroke.
  const resumeAfterSignIn = useMemo(() => authRequiredIsNewest(messages), [messages])
  // Sends the peer holds behind its running turn, from the same slot detail,
  // through the hydration and split the local panes use (a sub-agent delivery
  // shows as the progress line, not a user card). Read-only: cancel and edit
  // would need peer queue routes this window does not call.
  const { queuedMessages, systemDeliveryCount } = useMemo(
    () => splitPaneMessages(hydrateQueuedBubbles([], normalizeQueueEntries(detailQ.data?.queue))),
    [detailQ.data?.queue],
  )
  // Open at the newest message and stay on it as rows land or the dock grows,
  // as the local chat does, unless the reader has scrolled up from the bottom.
  const followBottom = useRef(true)
  // "Load earlier messages" sits at the top of the scroller, where the browser
  // keeps no scroll anchor, so the rows a press adds would leave the reader a
  // page above where they were. Hold the first row they can see by its newest
  // message (older rows can join a turn's head, never its tail) and put that
  // row's bottom edge back once the older page lands.
  const readingRow = useRef<{ msg: ChatMessage; bottom: number } | null>(null)
  const olderPendingRef = useRef(olderPending)
  olderPendingRef.current = olderPending
  const holdReadingRow = useCallback(() => {
    const sc = scrollerRef.current
    readingRow.current = null
    if (!sc) return
    const top = sc.getBoundingClientRect().top
    const items = displayItemsRef.current
    for (let i = 0; i < items.length; i++) {
      const bottom = (findTranscriptRow(sc, i)?.getBoundingClientRect().bottom ?? top) - top
      if (bottom <= 0) continue
      // A row with no timestamp cannot be found again once the page lands.
      const msg = tailMessage(items[i])
      if (!msg || !explicitMessageKey(msg)) continue
      readingRow.current = { msg, bottom }
      return
    }
  }, [])
  const noteScroll = useCallback(() => {
    const el = scrollerRef.current
    if (el) followBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight <= FOLLOW_BOTTOM_SLACK_PX
    // Scrolled while the older page is on its way: hold the row they scrolled to.
    if (olderPendingRef.current) holdReadingRow()
  }, [holdReadingRow])
  useLayoutEffect(() => {
    const el = scrollerRef.current
    if (el && followBottom.current) el.scrollTop = el.scrollHeight
  }, [messages, displayRunning, approval?.request_id, dockH])
  useLayoutEffect(() => {
    const held = readingRow.current
    const sc = scrollerRef.current
    if (!held || olderPending || !sc) return
    readingRow.current = null
    // A reader who went back to the bottom meanwhile keeps following it.
    if (followBottom.current) return
    // Found anywhere in its row: a live turn can gain newer messages too.
    const i = rowOfMessage(displayItemsRef.current, held.msg, readingRowKey)
    const row = i >= 0 ? findTranscriptRow(sc, i) : null
    if (row) sc.scrollTop += row.getBoundingClientRect().bottom - sc.getBoundingClientRect().top - held.bottom
  }, [messages, olderPending])
  // Retry is the same press: it re-reads at the current cursor.
  const loadEarlier = useCallback(() => {
    holdReadingRow()
    mutateOlder(queryClient.getQueryData<WindowDetail>(detailKeyQ)?.next_before ?? 0)
  }, [holdReadingRow, mutateOlder, queryClient, detailKeyQ])
  useLayoutEffect(() => {
    const el = scrollerRef.current
    const content = contentRef.current
    if (!el || !content || typeof ResizeObserver === 'undefined') return
    // Images and diagrams can grow without a new transcript render. Observe
    // the content, not the fixed-height viewport; scrolling does not resize it.
    const ro = new ResizeObserver(() => {
      if (followBottom.current) el.scrollTop = el.scrollHeight
    })
    ro.observe(content)
    return () => ro.disconnect()
  }, [])
  // A jump that lands above the bottom stops following; one that ends there
  // keeps it. No `claimScroll`: a turn's own row scroll supersedes this one.
  const quoteJump = useQuoteJump({
    messages,
    getDisplayItems: () => displayItemsRef.current,
    land: (index) => {
      const sc = scrollerRef.current
      const row = sc ? findTranscriptRow(sc, index) : null
      if (!sc || !row) return
      const rowRect = row.getBoundingClientRect()
      // Centred above the dock, where the scroll padding makes the scroll land.
      const centred = sc.scrollTop + rowRect.top - sc.getBoundingClientRect().top - (visibleHeight(sc) - dockInset - rowRect.height) / 2
      const bottom = sc.scrollHeight - sc.clientHeight
      if (bottom - Math.min(Math.max(centred, 0), bottom) > FOLLOW_BOTTOM_SLACK_PX) followBottom.current = false
      row.scrollIntoView({ block: 'center', behavior: 'smooth' })
    },
    scrollerEl: () => scrollerRef.current,
  })
  const approve = useCallback((approvalId: string, decision: string) => {
    let row: unknown
    try { row = JSON.parse(approvalId) } catch { row = null }
    const [id, mid] = Array.isArray(row) ? row : []
    if (!mid || !nativeApprovals.some(a => a.request_id === id && a.request_mid === mid) || (decision !== 'approved' && decision !== 'rejected')) {
      return Promise.reject(new Error('approval not pending on ' + name))
    }
    return api.crewPeerPost(instanceId, slotPath + '/approve', {
      action: decision, request_id: id, request_mid: mid, origin: 'native',
    }).finally(settle)
  }, [nativeApprovals, instanceId, slotPath, settle, name])
  // The newest turn row: an opener the regenerate scan stops at (a user row, a
  // turn-opening inject) or a reply drawn as a bubble, which a system notice and
  // a say-nothing reply (`isHiddenReplyAt`) are not. A press re-runs that turn.
  const lastTurnIdx = messages.findLastIndex((m, i) =>
    !isRetractedSteerRow(m) && (
      m.role === 'user' || injectOpensTurn(m) ||
      (m.role === 'assistant' && !isSystemNoticeRow(m) && !isHiddenReplyAt(m, messages, i))
    ),
  )
  const lastTurn = lastTurnIdx >= 0 ? messages[lastTurnIdx] : undefined
  // An untitled session shows the shared "Untitled session" label, never the
  // internal slot key. The key still routes every request (crewWindowSlot,
  // slotPath); only the header text changes. The label is used ONLY once a
  // query has resolved with an empty title. While the slot/detail reads are
  // pending, errored, or gated off by a version mismatch (enabled: versionOk)
  // there is no title to trust, so the header shows the crew's own name (the
  // same identifier the load_failed / feed_lost notices use) and drops the
  // "On {{name}}" subtitle, which would only repeat it.
  const titleResolved = slotQ.data !== undefined || detailQ.data !== undefined
  const title = titleResolved
    ? sessionDisplayTitle({ key, title: slotQ.data?.title || detailQ.data?.title })
    : name
  const loadError = detailQ.error ?? slotQ.error ?? instancesQ.error ?? capsQ.error
  const versionMismatch = capsQ.data && !capsQ.data.version_match ? capsQ.data : null
  const actionPending = action.isPending
  const mutate = action.mutate
  // Regenerate sits on the newest reply's own hover row, as in the local chat.
  // Read at submit time, not render time: a row's editor can outlive the
  // render whose closure it holds (the list keeps finished rows).
  const rewindGate = useRef({ connected, running, actionPending })
  rewindGate.current = { connected, running, actionPending }
  const regenerateRow = !running && !slotQ.data?.interrupted && connected && !actionPending && lastTurn?.role === 'assistant' ? lastTurn : null
  const regenerateMid = typeof regenerateRow?.meta?.mid === 'string' && regenerateRow.meta.mid
    ? regenerateRow.meta.mid
    : undefined
  const renderers = useMemo(() => createCrewWindowRenderers({
    instanceId,
    key,
    name,
    // A rewind replaces the conversation from that row on, so none is offered
    // mid-turn or while another action is in flight, and none on a row the
    // hub redacted (its text is not the peer's, so resending it would rewrite
    // the session with the redaction).
    // The editor also restores the row's pastes, which the proxy redacts too.
    // A decision card's answer is the gateway's words (a peer too old to mark one shows Edit as before).
    canRewind: m => connected && !running && !actionPending && !!m.ts && !answersDecisionCard(m.meta) && !hasRedaction(m.content) && !hasRedaction(JSON.stringify(m.meta?.pastes ?? null)),
    // Edit & Resend posts the rewind at once; a refusal lands the edit in the
    // composer's rewind mode (see `onError`), so Send retries it. An earlier
    // refused rewind is cleared first, as `send()` does, so a second refusal
    // never pairs that row's ts with this row's text. Gated like `send()`: an
    // editor opened while idle can be submitted after a turn started.
    onRewind: (ts, content, mid) => {
      const message = content.trim()
      if (!message) return true
      const gate = rewindGate.current
      // Busy: refuse, and the bubble keeps its editor open with the text.
      if (!gate.connected || gate.running || gate.actionPending) return false
      // A refused edit this one replaces is kept in the ordinary draft.
      const held = heldRewind.current
      // Its dictation record moves with it: a refused dictated rewind is still
      // dictated once it lands in the draft.
      if (held.ts && held.text.trim()) {
        if (isDictated(crewWindowSlot(instanceId, key) + ':rewind')) markDictated(crewWindowSlot(instanceId, key))
        recoverIntoDraft(held.text)
      }
      heldRewind.current = { ts: null, text: '' }
      clearDictated(crewWindowSlot(instanceId, key) + ':rewind')
      setRewindTs(null)
      setRewindText('')
      mutate({ ...rewindRequest(slotPath, ts, message, mid), message, rewindTs: ts })
      speakSent(message)
      return true
    },
    regenerateRow,
    onRegenerate: (version) => mutate({ path: slotPath + '/regenerate', body: regenerateMid ? { mid: regenerateMid, variant_idx: version } : undefined }),
  }), [instanceId, key, name, running, actionPending, connected, slotPath, mutate, regenerateRow, regenerateMid, recoverIntoDraft, speakSent])
  const picker = useCrewWindowModelPicker({
    instanceId, slotKey: crewWindowSlot(instanceId, key), slotPath, slot: slotQ.data, caps: capsQ.data, enabled: versionOk, onWritten: settle,
  })
  const agentMode = useCrewWindowAgentMode({ instanceId, slotKey: key, slotPath, name, slot: slotQ.data, caps: capsQ.data, enabled: versionOk, onWritten: settle })
  useEffect(() => {
    const root = rootRef.current
    const cover = root?.closest('[data-crew-cover]')
    root?.focus()
    return cover ? coverSiblings(cover) : undefined
  }, [])
  const placeholder = i18nT('pages.chat.crewWindow.placeholder', { name })
  // The notices column's frameless lines, each with the condition it shows on.
  // This one list both mounts the glass chip behind them and fills it, so a
  // line added here is never missing from the chip's own condition, and a
  // quiet column stays empty.
  const noticeLines: Array<[boolean, ReactNode]> = [
    // No hand-off: the composer below may hold an unsent draft. The capability read retries in place.
    [picker.effortCapsFailed, <ErrorNotice key="effort" variant="inline" impact="partial" message={i18nT('pages.chatPage.effort_options_unavailable')} />],
    [agentMode.readFailed.agents, <ErrorNotice key="roster" variant="inline" message={i18nT('components.agentSelector.roster_load_failed')} />],
    [agentMode.readFailed.mode, <ErrorNotice key="mode" variant="inline" impact="partial" message={i18nT('pages.chat.crewWindow.mode_unknown', { name })} />],
    [!connected, <div key="offline" className="text-muted">{i18nT('pages.chat.crewWindow.offline', { name })}</div>],
    [!!rewindTs, (
      <div key="rewind" className="flex items-center gap-2 text-muted">
        {i18nT('pages.chat.crewWindow.rewinding')}
        <Btn onClick={() => { clearDictated(rewindVoiceKey); setRewindTs(null); setRewindText('') }}>{i18nT('pages.chat.crewWindow.cancel_rewind')}</Btn>
      </div>
    )],
  ]
  const shownNoticeLines = noticeLines.filter(([shown]) => shown).map(([, line]) => line)

  return (
    <KeyboardChatViewport ref={rootRef} tabIndex={-1} className="flex flex-col h-full min-h-0 outline-none" data-testid="crew-chat-window" {...fileDrop}>
      <div className="flex items-center gap-2 px-4 py-2 border-b border-border">
        <Server size={14} className="text-info shrink-0" aria-hidden="true" />
        <span className="truncate font-semibold min-w-0">{title}</span>
        {titleResolved && <span className="text-muted truncate">{i18nT('pages.chat.crewWindow.running_on_header', { name })}</span>}
        <span className="ml-auto text-muted truncate hidden sm:inline">{i18nT('pages.chat.crewWindow.close_hint', { name })}</span>
        <Btn className="shrink-0" onClick={onClose}><X size={14} aria-hidden="true" />{i18nT('pages.chat.crewWindow.close')}</Btn>
      </div>
      {/* Its own line under the title row, so a long version pair never
          competes with Close in a narrow pane. The incompatible case already
          has its own notice below; this covers the skew that still chats (a
          patch or pre-release behind). */}
      {capsQ.data?.version_match && capsQ.data.behind && (
        <div className="px-4 py-1.5 border-b border-border flex items-center gap-2 flex-wrap">
          <RemoteBehindBadge
            className="whitespace-normal"
            behind={capsQ.data.behind}
            remote={capsQ.data.version}
            local={capsQ.data.local_version}
          />
          {/* The update itself lives on the crew's Remote Crew row; the
              composer's draft is kept in session storage across the move. */}
          <Link to="/settings/instances" className="text-[12px] text-accent hover:underline">
            {i18nT('pages.chat.crewWindow.update_in_remote_crew', { name })}
          </Link>
        </div>
      )}
      <KeyboardSlide>
      {/* The transcript's only live region, outside the scroller: a live
          scroller re-reads a reply on every flush that re-renders it, and the
          offscreen speaker headings with it. */}
      <TranscriptLiveRegion announcement={announcement} />
      <div ref={scrollerRef} data-keyboard-messages="" onScroll={noteScroll} className="absolute inset-0 overflow-y-auto pt-3" style={{ paddingBottom: dockInset, scrollPaddingBottom: dockInset }}>
      <div ref={contentRef} className="flex flex-col gap-1">
        <div className="px-4 flex flex-col gap-3">
          {/* No hand-off: the composer below may hold an unsent draft. */}
          {loadError && <ErrorNotice title={i18nT('pages.chat.crewWindow.load_failed', { name })} message={errMessage(loadError)} />}
          {/* No hand-off: the composer below may hold an unsent draft. */}
          {versionMismatch && <ErrorNotice message={crewVersionMismatchText(versionMismatch)} />}
          {/* No hand-off: the composer below may hold an unsent draft. */}
          {feedLost && (
            <div className="flex items-start gap-2">
              <ErrorNotice title={i18nT('pages.chat.crewWindow.feed_lost', { name })} message={i18nT('pages.chat.crewWindow.feed_lost_hint')} />
              <Btn onClick={() => { setFeedLost(false); setFeedGen(g => g + 1) }}>{i18nT('pages.chat.crewWindow.retry')}</Btn>
            </div>
          )}
          {!loadError && !detailQ.isPending && messages.length === 0 && <div className="text-muted">{i18nT('pages.chat.crewWindow.empty')}</div>}
        </div>
        {/* Every code fence here is the peer's: copy only, never Run in THIS
            machine's terminal. */}
        {/* No hand-off: the composer below may hold an unsent draft. */}
        {/* Out of scroll anchoring, as TranscriptScrollShell keeps its own
            chrome; a press holds the reader's row itself (holdReadingRow). */}
        {hasOlder && (
          <div style={{ overflowAnchor: 'none' }}>
            <EarlierMessagesBar loading={olderPending} failed={olderPage.isError} onLoad={loadEarlier} onFocusRelease={revealCrewComposer} handOff={false} />
          </div>
        )}
        <ReadOnlyCodeCtx.Provider value={true}>
        <JumpRevealContext.Provider value={quoteJump.reveal}>
          <ChatMessageList messages={messages} running={displayRunning} renderers={renderers} onApprove={approve} onQuote={connected ? onQuote : undefined} onQuoteMessage={connected ? messageQuote.quoteMessage : undefined} collapseAllSteps={collapseAllSteps} onJumpToQuote={quoteJump.onJumpToQuote} onJumpToQuotedText={quoteJump.quoteJumpFor} onDisplayItems={onDisplayItems} />
        </JumpRevealContext.Provider>
        </ReadOnlyCodeCtx.Provider>
        {/* The footer reads the peer's turn phase from `state` and its stop
            from `stopState`, the same two fields the local chat passes. */}
        <ChatFooter admissionQueued={!!slotQ.data?.admission_queued} running={displayRunning && !approval?.request_id} stopping={!!slotQ.data?.stopping} state={slotQ.data?.compacting ? 'compacting' : ''} stopState={stopState} lastRole={messages[messages.length - 1]?.role ?? ''} />
        <div className="px-4 flex flex-col gap-3">
          {nativeApproval && <div className="text-muted mx-auto w-full" style={{ maxWidth: 'var(--mc-content-width, 900px)' }} data-testid="crew-window-approval-hint">{overrideCard ? i18nT('pages.chat.crewWindow.override_hint', { name }) : i18nT('pages.chat.crewWindow.approval_hint')}</div>}
          {approval?.request_id && !nativeApproval && (
            <div className="text-muted" data-testid="crew-window-approval-elsewhere">{i18nT('pages.chat.crewWindow.approval_elsewhere', { name })}</div>
          )}
        </div>
      </div>
      </div>
      {/* The composer dock, in the local page's shape (ComposerDockView): a bare
          box floating over the bottom of the scroller, so the transcript passes
          UNDER the composer's own glass at every scroll position
          (docs/decisions/2026-10-02-chat-transcript-scrolls-under-the-composer-glass.md)
          and the scroller pays for the covered strip with `paddingBottom: dockH +
          DOCK_CLEARANCE_PX`, measured from this box by `dockRef`. No band, border
          or padding of its own: the composer card is the only material here, as
          on the local page, so the window shows the same air around the box (a
          band with vertical padding of its own would sit the box in more empty
          strip than the box is tall, and unevenly, since the composer pads its
          top and bottom differently).
          `pointer-events-none` on the root, restored on the CHILDREN of the two
          `dock-inert` wrappers (liquid-glass.css): each child is its own 900px
          column, so the empty width either side lets wheel and touch reach the
          transcript underneath. No z-index on purpose, as on the local dock: the
          box paints over the scroller because it follows it in DOM order.
          `right: dockGutter` keeps the scroller's scrollbar column clear, so the
          composer's shelf fade, which spans this box, never paints over the
          thumb. */}
      <div ref={dockRef} className="absolute left-0 bottom-0 pointer-events-none" style={{ right: dockGutter }} data-testid="crew-window-dock" data-keyboard-dock="">
        <KeyboardGround />
        {/* The composer's own column, so a notice about a pick sits over the box
            and chip it is about. `empty:hidden` because the column is usually
            empty: left in flow it would still open its margin as a blank strip
            above the box. A card notice (`ErrorNotice`'s framed default) stands
            on its own, as the local dock's refused-press notice does: its border
            is its one frame. The frameless lines (`noticeLines`: an inline read
            failure, the offline readout, the rewind prompt) share one glass
            chip, because the column floats over the scrolling transcript and a
            bare text line there would paint straight onto the rows passing
            under it. */}
        <div className="dock-inert">
        <div className="px-4 mx-auto w-full flex flex-col gap-2 mb-2 empty:hidden" style={{ maxWidth: 'var(--mc-input-width, 900px)' }} data-testid="crew-window-notices" {...GUIDE_KEEP_CLEAR}>
          {/* No hand-off: the composer below may hold an unsent draft. */}
          {/* An unreachable crew did not say no: its own words, no raw error,
              and a way to the crew's own dashboard (which reconnects it). */}
          {action.error && isCrewUnreachable(action.error) && (
            <ErrorNotice
              testId="crew-window-unreachable"
              message={i18nT('pages.chat.crewWindow.unreachable', { name })}
              onDismiss={() => action.reset()}
              footer={<Btn onClick={() => selectInstance(instanceId)}>{i18nT('pages.chat.crewWindow.open_crew_dashboard', { name })}</Btn>}
            />
          )}
          {action.error && !isCrewUnreachable(action.error) && (
            <ErrorNotice
              title={i18nT('pages.chat.crewWindow.action_failed', { name })}
              message={errMessage(action.error)}
              onDismiss={() => action.reset()}
              footer={<Btn onClick={() => selectInstance(instanceId)}>{i18nT('pages.chat.crewWindow.open_crew_dashboard', { name })}</Btn>}
            />
          )}
          {/* No hand-off: the composer below may hold an unsent draft. A
              stop the crew answered with `ok: false` (no HTTP failure, so no
              `action.error`) says here that nothing was stopped. */}
          {stopError && stopReplied && (
            <ErrorNotice
              testId="crew-window-stop-error"
              title={stopErrorDetail ? stopError : undefined}
              message={stopErrorDetail || stopError}
              onDismiss={dismissStopError}
            />
          )}
          {/* No hand-off: the composer below may hold an unsent draft. */}
          {!!picker.error && (
            <ErrorNotice
              title={i18nT('pages.chat.crewWindow.action_failed', { name })}
              message={errMessage(picker.error)}
              onDismiss={picker.clearError}
              footer={<Btn onClick={() => selectInstance(instanceId)}>{i18nT('pages.chat.crewWindow.open_crew_dashboard', { name })}</Btn>}
            />
          )}
          {/* Opaque under the warn tint: the column floats over the transcript. */}
          {quoteJump.notice && (
            <div className="rounded-lg bg-bg-elevated">
              <StatusNotice testId="crew-window-quote-unavailable" message={quoteJump.notice} onDismiss={quoteJump.dismissNotice} />
            </div>
          )}
          {dropRefused && (
            <div className="rounded-lg bg-bg-elevated">
              <StatusNotice testId="crew-window-drop-refused" message={i18nT('pages.chat.crewWindow.drop_files_refused')} onDismiss={() => setDropRefused(false)} />
            </div>
          )}
          {/* No hand-off: same draft. The peer refused an agent or approval-mode change. */}
          {!!agentMode.error && <ErrorNotice title={i18nT('pages.chat.crewWindow.action_failed', { name })} message={agentMode.error} onDismiss={agentMode.clearError} />}
          {shownNoticeLines.length > 0 && (
            <Glass variant="chip" thickness="thick" radius={12} className="flex flex-col gap-2 px-3 py-2">
              {shownNoticeLines}
            </Glass>
          )}
          {/* fuseBelow off: the stack stands as whole cards over the composer.
              Beside the notices' chip, not inside it: each queue card is a
              glass pane of its own. */}
          {(queuedMessages.length > 0 || systemDeliveryCount > 0) && (
            <div data-testid="crew-window-queue">
              <SubagentDeliveryProgress count={systemDeliveryCount} />
              <QueueStack messages={queuedMessages} fuseBelow={false} />
            </div>
          )}
        </div>
        </div>
        {/* `relative z-10 dock-inert`, the same wrapper the local dock gives its
            input area: the composer's glass shelf fade (`.glass-shelf::before`,
            liquid-glass.css) is drawn in this stacking context, behind the pane.
            It is also where a selection quote's flight lands. */}
        {quoteFlight && <FlyingQuote text={quoteFlight.text} from={quoteFlight.from} targetRef={inputAreaRef} onComplete={endQuoteFlight} />}
        <div ref={inputAreaRef} className="relative z-10 dock-inert">
        {/* The shared composer, under a slot key no local session can carry:
            its store reads (approvals, tool log, busy mode) then find nothing
            of the hub's own sessions. Menus, the optimizer and the approval
            bar are off, as in the side panel: each acts on a LOCAL slot. (The
            approval-MODE picker is on, wired to the peer.)
            Offline, a disabled fieldset turns the whole composer off, as the
            RFC's "input disabled" says; the composer's own offline state would
            name the hub's gateway, not this crew. */}
        <fieldset disabled={!connected} className="contents">
        <SlotProvider slotId={crewWindowSlot(instanceId, key)}>
        {/* Voice is keyed per editor: a rewind edit and the saved draft are
            two boxes, so switching between them ends the other box's
            dictation instead of writing its words into this one. */}
        <Composer
          ref={composerRef}
          slotKey={rewindTs ? rewindVoiceKey : draftVoiceKey}
          value={rewindTs ? rewindText : draft}
          onChange={rewindTs ? editRewind : editDraft}
          voice={voiceOptions}
        >
          <ChatInput
            value={rewindTs ? rewindText : draft}
            onChange={rewindTs ? editRewind : editDraft}
            onSend={() => send()}
            onStop={onStop}
            isRunning={running}
            // Mid-turn the composer offers steer or queue, as locally.
            canSteer={running}
            onSteer={() => send(true)}
            // The prompt stash keeps a restored draft until the host confirms
            // delivery. This peer's send reports no receipt, so a delivered
            // draft would stay stashed and invite a duplicate send.
            promptStash={false}
            isQueued={!!slotQ.data?.stopping}
            stopState={stopState}
            stopDeclined={stopDeclined}
            compacting={!!slotQ.data?.compacting}
            continuable={continuable}
            continueIsRecovery
            resumeAfterSignIn={resumeAfterSignIn}
            continuing={continuing}
            onContinue={() => { if (continuable && !action.isPending) action.mutate({ path: slotPath + '/continue' }) }}
            contextPct={detailQ.data?.context_pct}
            contextUsedTokens={detailQ.data?.context_used_tokens}
            contextWindowTokens={detailQ.data?.context_window_tokens}
            // The PEER's folder, as a label: no picker, and nothing on this
            // machine is rooted at it (see `sessionOnPeer`).
            project={slotQ.data?.project || ''}
            sessionOnPeer
            autoFocusKey={rewindTs}
            placeholder={placeholder}
            inputAriaLabel={placeholder}
            typedCommandMenus={false}
            slotApprovalChrome={false}
            promptOptimizer={false}
            // Model, effort, agent and approval mode write the PEER's slot.
            // Attach is not passed, so the composer does not draw it: it
            // uploads to THIS gateway.
            {...picker.chipProps}
            {...agentMode.chipProps}
            pendingQuote={rewindTs ? null : messageQuote.pendingQuote}
            onRemoveQuote={messageQuote.clearQuote}
            // The composer stops a drop's bubbling, so it is handed the
            // window's file-drop handlers, as the local chat pane does.
            onDrop={fileDrop.onDrop}
            onDragOver={fileDrop.onDragOver}
            onDragLeave={fileDrop.onDragLeave}
          />
        </Composer>
        </SlotProvider>
        </fieldset>
        </div>
      </div>
      {picker.portal}
      {agentMode.portal}
      </KeyboardSlide>
    </KeyboardChatViewport>
  )
}
