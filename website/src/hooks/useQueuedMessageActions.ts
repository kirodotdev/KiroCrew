import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../api/client'
import { useAppDispatch } from '../store'
import { cancelQueuedMessage, editQueuedMessage, queueEntryAttachments } from '../store/chatSlice'
import { restoreQueuedContent } from '../utils/fileTokens'
import { quoteBlock, readMessageQuote, stripQuoteBlock, type MessageQuote } from '../chat-core/composer/messageQuote'
import { markDictated } from '../chat-core/composer/dictationProvenance'
import { isServerWrittenQueued } from '../components/QueueStack'
import type { ChatMessage } from '../types'
import type { PasteBlock } from '../utils/pasteTokens'
import { secureRandomId } from '../utils/secureId'
import { registerModuleStateReset } from '../lib/moduleStateReset'
import { usePaneOnline } from '../lib/offlineReading'
import { i18nT } from '../i18n/t'

/** Pre-serialization composer state of a send the server QUEUED, written by the
 *  host's send path when the `queued: true` receipt names the entry. */
export interface QueuedSendRecord {
  /** The text exactly as the user typed it. */
  raw: string
  /** The staged file paths at send time. */
  files: string[]
  /** The exact POSTed LLM-facing text — the edit guard: an entry edited after
   *  send keeps its queue id but fails this equality, so an edited card falls
   *  to the parser instead of clobbering the edit with pre-edit state. */
  sent: string
  /** The slot's recorded `@rel` alias map for the sent files, captured before
   *  the send-clear dropped it (fork GPT review): restoring text + files
   *  WITHOUT the aliases re-created the pre-fix stuck chip — the restored
   *  mention was invisible to reconciliation, so hand-deleting it left a
   *  stale chip that the next send silently re-attached. */
  aliases?: Record<string, string[]>
  /** The whole-message quote the send consumed (`chat-core/composer/messageQuote`),
   *  so a cancel puts it back as a staged card rather than leaving its `>` block
   *  in the restored text -- or, without a stash hit, losing it (fork GPT review). */
  quote?: MessageQuote
  /** The composer text held dictated words (`dictationProvenance`), so a cancel
   *  that restores `raw` puts the record back with it. */
  dictated?: boolean
}

/** Queued-send stash, keyed by the `queue_id` the send receipt returns (the
 *  same id `queue_push` broadcasts and the card's cancel button carries).
 *  Queue identity is the ONLY sound key: the serialization is not injective
 *  (image @-tokens are erased from the LLM-facing text), so content-keyed
 *  records can collide across different captions, duplicate sends, and other
 *  tabs. Module-level so every host's send path (ChatPage, ChatPane) writes
 *  the one store this hook's cancel consumes — the same one-owner reasoning
 *  as the hook itself (#5891). Deliberately unevicted: an entry dies on the
 *  cancel that consumes it, and evicting a live entry would degrade that
 *  card's cancel to the parser fallback; orphans from normal delivery are
 *  three small strings bounded by queued sends per tab session. */
export const queuedSendStash = new Map<string, QueuedSendRecord>()
registerModuleStateReset(() => queuedSendStash.clear())

/** One cancel of `onCancelAll` that did not go through. */
export interface QueuedCancelFailure {
  queueId: string
  reason: unknown
}

/** The queue-card callbacks `QueueStack` takes, plus the in-flight set it
 *  disables its controls from. */
export interface QueuedMessageActions {
  onCancel: (queueId: string) => void
  /** Cancel several cards at once (`QueueStack`'s Discard all). Each id goes
   *  through the same per-entry cancel request as `onCancel`, so the server
   *  sends each one's notice and releases each one's hold. Unlike `onCancel`
   *  it restores nothing into the composer, and it removes a card only once
   *  the server accepted its cancel: several messages merged into one draft
   *  is not a draft anyone wrote, and with no draft to show at once there is
   *  no reason to hide a card the server may still run. Ids that are no longer
   *  a visible card, whose row is written and not held (`meta.written`, which
   *  the server refuses to cancel), or whose action is already in flight, are
   *  skipped. Resolves once every request has answered, to each refused or
   *  lost one's id and reason (empty when all went through), so the stack can
   *  say which messages are still queued. */
  onCancelAll: (queueIds: readonly string[]) => Promise<QueuedCancelFailure[]>
  onInterrupt: (queueId: string) => void
  /** `pastes`: the paste blocks the edit kept, when the card carried any
   *  (`QueueStack`'s `onEdit`); the optimistic row takes exactly that set. */
  onEdit: (queueId: string, content: string, pastes?: PasteBlock[]) => void
  /** The card's editor opened (`true`) or closed without a save (`false`). The
   *  server holds the entry while it is open, so a turn that ends meanwhile
   *  does not send the words being changed; a save releases it on its own. */
  onEditOpen: (queueId: string, open: boolean) => void
  onReorder: (queueId: string, direction: 'next' | 'later') => void
  /** Feed straight to `QueueStack`'s `pendingIds`. */
  pendingIds: ReadonlySet<string>
}

export interface QueuedMessageActionsOptions {
  /** Slot the cards belong to. Null/empty disables every action, which is what
   *  a host with no active slot needs. */
  slot: string | null | undefined
  /** EVERY `role: 'queued'` row in the slot, including the ones no card is drawn
   *  for (hidden system deliveries, recovery continuations). Reorder submits the
   *  full sequence, so omitting them would let the backend re-append them at the
   *  tail and silently demote automation. */
  allQueued: ChatMessage[]
  /** Just the interactive cards `QueueStack` renders, in render order. A reorder
   *  swaps two ADJACENT VISIBLE cards, so the neighbour is chosen here and then
   *  expressed inside `allQueued`'s full sequence. */
  visibleQueued: ChatMessage[]
  /** Hand a cancelled card's recovered composer state back to the host. Each
   *  host owns its own composer — ChatPage's `input` is draft-persisted per
   *  slot, a pane's is local state that merges a recovered draft — so the
   *  plumbing is injected rather than decided here. `text` is the TYPED text
   *  (from the send-time stash when this tab made the send, else inverted
   *  from the wire serialization by `restoreQueuedContent`), never the raw
   *  card content — the card holds `prepareSendPayload`'s LLM-facing form
   *  (`[attached_file N]` markers, image markdown), and restoring it verbatim
   *  is the marker-in-composer data loss of #560. `files` are the attachment
   *  paths to re-stage; a host MUST merge them into its pending-files state
   *  or the recovered text refers to attachments the re-send will not carry.
   *  Omitted, the recovered state is dropped, which is what cancelling in a
   *  split pane did before #5891 and what no host should do.
   */
  restoreDraft?: (text: string, files: string[], aliases?: Record<string, string[]>, quote?: MessageQuote) => void
  /** The paths the host composer has staged right now. A cancelled card's
   *  restore MERGES into that composer, so a mention the parser writes back
   *  must not use a suffix one of those files also has: two cards naming
   *  `x/a.txt` and `y/a.txt`, cancelled in turn, would otherwise both come
   *  back as `@a.txt` and the next send would bind both to one file. Read at
   *  cancel time; omitted, the parser only checks the card's own files. */
  stagedFiles?: () => readonly string[]
  /** The host composer's project root, read at cancel time. A mention the
   *  parser writes back for a file under it is spelled relative to it, the
   *  way the picker inserts it, because that is the only spelling the
   *  composer revives a chip for when the mention is deleted and undone.
   *  Omitted, the parser uses the shortest unambiguous suffix. */
  project?: () => string | undefined
  /** The host composer's dictation scope (`dictationProvenance`), so a
   *  cancelled dictated card marks the composer it goes back into. */
  dictationScope?: string
}

const queueIdOf = (m: ChatMessage): string | undefined => m.meta?.queueId as string | undefined

/**
 * The queue-card action recipe, owned once and consumed by every host that draws
 * a `QueueStack` over the MAIN slot queue (`ChatPage` and `ChatPane` today).
 *
 * Issue #5891: the four callbacks were copy-mirrored across those hosts, and the
 * copies had drifted — cancel restored the composer in `ChatPage` only, so
 * cancelling from a split pane silently destroyed the draft, and neither host
 * threaded the `pendingIds` latch `QueueStack` has always accepted. Both are
 * behaviours per surface, which is exactly why they must not live in the hosts:
 * fixing one fork does not fix the other, and #2240 was that failure mode.
 *
 * NOT a home for `SideChat`'s queue. That surface talks to a different endpoint
 * family (`/side/queue/…`), stores its cards as `SideQueueEntry[]` under
 * `slotSide[slot]` rather than as `role: 'queued'` transcript rows, and is
 * deliberately SERVER-AUTHORITATIVE where this one is optimistic — the inverse
 * contract, for a documented reason. See that file, and the PR for #5891.
 *
 * Cancel and edit stay optimistic and still swallow a failed mutation, matching
 * what both hosts did before this hook existed. Item 1 of #5891 — rollback or
 * dispatch-after-success, plus an error surface — is a contract change with two
 * viable answers, and lands here, once, when someone picks one. `onCancelAll`
 * is the one exception: it restores nothing, so it waits for the server and
 * reports what failed.
 */
export function useQueuedMessageActions({
  slot,
  allQueued,
  visibleQueued,
  restoreDraft,
  stagedFiles,
  project,
  dictationScope,
}: QueuedMessageActionsOptions): QueuedMessageActions {
  const dispatch = useAppDispatch()
  const [pendingIds, setPendingIds] = useState<ReadonlySet<string>>(() => new Set())
  const pendingIdsRef = useRef(pendingIds)
  pendingIdsRef.current = pendingIds

  // Reads happen inside callbacks that must NOT be re-created when the queue
  // changes: `QueueStack` is memo-compared on callback identity, so a new
  // `onCancel` on every queue mutation would repaint the whole stack mid-animation.
  const allQueuedRef = useRef(allQueued)
  allQueuedRef.current = allQueued
  const visibleQueuedRef = useRef(visibleQueued)
  visibleQueuedRef.current = visibleQueued
  const restoreDraftRef = useRef(restoreDraft)
  restoreDraftRef.current = restoreDraft
  const stagedFilesRef = useRef(stagedFiles)
  stagedFilesRef.current = stagedFiles
  const projectRef = useRef(project)
  projectRef.current = project
  const dictationScopeRef = useRef(dictationScope)
  dictationScopeRef.current = dictationScope
  // Every action below writes to the gateway. In an embedded pane that is
  // offline each one returns before it touches the draft or the queue, so a
  // cancel cannot restore the draft and drop the card while the entry stays
  // queued on the server. A ref keeps the callbacks stable (see above).
  const paneOnline = usePaneOnline()
  const onlineRef = useRef(paneOnline)
  onlineRef.current = paneOnline

  const markPending = useCallback((queueId: string, pending: boolean) => {
    setPendingIds(prev => {
      if (pending === prev.has(queueId)) return prev
      const next = new Set(prev)
      if (pending) next.add(queueId)
      else next.delete(queueId)
      return next
    })
  }, [])

  // Ids whose interrupt the server ACCEPTED and whose card has not yet been
  // retired. The HTTP 200 is not the end of an interrupt: the entry is dequeued
  // and started, and the card only goes away when the `queue_pop` frame lands.
  // Releasing on the response would re-enable the button inside that gap, and
  // the next click would interrupt the very turn the first click just promoted.
  // So a successful interrupt stays latched until its row is gone.
  const [heldUntilRetired, setHeldUntilRetired] = useState<ReadonlySet<string>>(() => new Set())
  const queuedIdSet = useMemo(
    () => new Set(allQueued.map(queueIdOf).filter((id): id is string => !!id)),
    [allQueued],
  )
  useEffect(() => {
    // Residual, deliberately: if that frame never arrives the control stays
    // disabled. That is the safe direction - it withholds a click that would
    // interrupt a turn the user did not aim at - and it clears on the next
    // hydration of the slot, which rebuilds the queued rows from the server.
    const gone = [...heldUntilRetired].filter(id => !queuedIdSet.has(id))
    if (!gone.length) return
    setHeldUntilRetired(prev => {
      const next = new Set(prev)
      for (const id of gone) next.delete(id)
      return next
    })
    setPendingIds(prev => {
      if (!gone.some(id => prev.has(id))) return prev
      const next = new Set(prev)
      for (const id of gone) next.delete(id)
      return next
    })
  }, [queuedIdSet, heldUntilRetired])

  // No mounted-ref guard around the releases below, deliberately. React 18.3
  // dropped the setState-after-unmount warning, so a request that outlives its
  // host (closing a split pane mid-flight) costs one dropped state write and
  // nothing else — while the obvious guard is actively wrong here: this app
  // renders under StrictMode, whose mount/unmount/remount of effects would
  // latch a `mounted` ref to false for the rest of the session and leave every
  // card's controls disabled after their first click. The StrictMode test in
  // useQueuedMessageActions.test.tsx pins that release survives the remount.
  /** Latch the card for the life of the request so a second click cannot fire a
   *  duplicate, releasing on either outcome. Used by the two actions whose
   *  optimistic dispatch settles the card itself: cancel retires it and edit
   *  rewrites it, so the response is the whole story and there is nothing left
   *  to wait for.
   *
   *  The failure path stays silent, matching what both hosts did before this
   *  hook existed and leaving item 1 of #5891 to decide otherwise. It must still
   *  release, or one lost request freezes a card until the queue drains.
   *  `onCancelAll` latches through it too, and reports its own failures. */
  const run = useCallback((queueId: string, call: Promise<unknown>) => {
    markPending(queueId, true)
    const release = () => markPending(queueId, false)
    call.then(release, release)
  }, [markPending])

  const onCancel = useCallback((queueId: string) => {
    if (!slot || !onlineRef.current) return
    const msg = allQueuedRef.current.find(m => queueIdOf(m) === queueId)
    // A server-written entry (an MCP-App message, a resource wake) is
    // cancellable (that is the user's undo for an unwanted one) but never
    // draft-restored: merging its envelope into the human composer would
    // corrupt the draft AND launder server text into user authorship on the
    // next send.
    if (msg?.content && !isServerWrittenQueued(msg) && msg.meta?.withdrawable !== true) {
      // Restore by QUEUE IDENTITY: the record was stored under the queue id
      // the send receipt returned, which is the id this cancel carries — so a
      // hit is this card's own pre-send state by construction, whatever its
      // content collides with (duplicate texts, erased-image-token captions,
      // other tabs). The record is consumed either way; `sent` guards the one
      // same-id hazard (see QueuedSendRecord). No stash hit — a reload,
      // another tab's card, an edited entry — falls to the strict parser,
      // handed the entry's own attachment list when the server echoed one
      // on the row (`meta.files`, the same list a user row carries): with
      // it the parser matches each marker by exact text, so a spaced path
      // restores whole and an inline marker comes back as an `@` mention;
      // without it the parser claims only byte-exact round-trippable shapes
      // and is never worse than the verbatim restore this replaced.
      const stashed = queuedSendStash.get(queueId)
      if (stashed) queuedSendStash.delete(queueId)
      const hit = stashed && stashed.sent === msg.content
      // A stash hit restores `raw`, which never carried the dictation note, and
      // says whether its words were dictated, so the provenance goes back with
      // it. Without a stash nothing records that, and the card's text is
      // restored as it stands: a dictation note in it stays visible rather than
      // being guessed at, since the same words could be ones the user typed.
      if (hit && stashed.dictated) markDictated(slot, dictationScopeRef.current)
      const content = msg.content
      // Without a stash hit the row's own `meta.quote` (the gateway carries
      // it on the entry) is the quote, and its block comes off the head of
      // the parsed text so the host restages a card, not raw `>` lines.
      // Accepted only while its block still opens the text: a record the
      // row kept past an edit that deleted the block is not restaged.
      const rowMetaQuote = hit ? null : readMessageQuote(msg.meta as Record<string, unknown> | undefined)
      const rowQuote = rowMetaQuote && content.startsWith(quoteBlock(rowMetaQuote)) ? rowMetaQuote : undefined
      // The block comes off BEFORE the parse: the parser's producer-block
      // patterns are anchored at offset 0, so a quote on the head would hide
      // an image block behind it and the file would restore as literal text.
      const parsed = hit
        ? { text: stashed.raw, files: stashed.files, aliases: stashed.aliases }
        : restoreQueuedContent(
          rowQuote ? stripQuoteBlock(content, rowQuote) : content,
          queueEntryAttachments(msg.meta).files,
          stagedFilesRef.current?.(),
          projectRef.current?.(),
        )
      const { files, text, aliases } = parsed
      // The stash carries the alias map the send-clear dropped. The parser
      // carries one only for a mention it wrote back from an inline marker
      // (the entry's list proved the path), so that chip and mention stay
      // reconciled too; any other parser restore has none, which falls into
      // the documented reload-limitation class rather than corrupting.
      const quote = hit ? stashed.quote : rowQuote
      if (quote) restoreDraftRef.current?.(text, files, aliases, quote)
      else restoreDraftRef.current?.(text, files, aliases)
    }
    // Optimistically remove the card; the WS echo is a no-op if already gone.
    dispatch(cancelQueuedMessage({ slot, queue_id: queueId }))
    run(queueId, api.cancelQueuedMessage(slot, queueId))
  }, [slot, dispatch, run])

  const onCancelAll = useCallback((queueIds: readonly string[]): Promise<QueuedCancelFailure[]> => {
    if (!slot) return Promise.resolve([])
    if (!onlineRef.current) {
      const reason = new Error(i18nT('utils.offline.gateway_offline_reconnect', { action: i18nT('utils.offline.stop_or_steer_replies') }))
      return Promise.resolve([...new Set(queueIds)].map(queueId => ({ queueId, reason })))
    }
    // Re-read now: the dialog stayed open after the ids were read (see the interface doc).
    const visible = new Set(visibleQueuedRef.current
      .filter(m => m.meta?.written !== true || m.meta?.withdrawable === true)
      .map(queueIdOf)
      .filter((id): id is string => !!id))
    const pending = pendingIdsRef.current
    const sent: string[] = []
    const calls: Promise<unknown>[] = []
    for (const queueId of new Set(queueIds)) {
      if (!visible.has(queueId) || pending.has(queueId)) continue
      // Not optimistic: the card leaves only once the server dropped its entry.
      const call = api.cancelQueuedMessage(slot, queueId).then(() => {
        // Nothing is restored, so the send-time record has no reader left.
        queuedSendStash.delete(queueId)
        dispatch(cancelQueuedMessage({ slot, queue_id: queueId }))
      })
      run(queueId, call)
      sent.push(queueId)
      calls.push(call)
    }
    return Promise.allSettled(calls).then(results =>
      results.flatMap((r, i) => (r.status === 'rejected' ? [{ queueId: sent[i], reason: r.reason }] : [])))
  }, [slot, dispatch, run])

  const onInterrupt = useCallback((queueId: string) => {
    if (!slot || !onlineRef.current) return
    markPending(queueId, true)
    api.interruptSlot(slot, queueId).then(
      (receipt: { queue_selected?: boolean } | undefined) => {
        // Declined: the server answered without promoting this card (another
        // stop owns the slot), so it stays queued and must stay usable.
        if (receipt?.queue_selected === false) {
          markPending(queueId, false)
          return
        }
        // Accepted: the entry is being promoted, so stay latched until the row
        // is gone rather than until this response landed.
        setHeldUntilRetired(prev => (prev.has(queueId) ? prev : new Set(prev).add(queueId)))
      },
      // Rejected: nothing was promoted and the card is still the same card, so
      // release at once and let the user try again.
      () => markPending(queueId, false),
    )
  }, [slot, markPending])

  // This editor's id on the server: closing here releases only its own hold.
  const [holder] = useState(secureRandomId)
  // A slot's holds, saves and releases go out one after another: sent side by
  // side, a close could reach the server before its own open and leave a hold
  // that no editor owns, and moving from card A's editor to card B's could
  // land A's release before B's hold and let the queue run B's old words.
  const editChains = useRef(new Map<string, Promise<unknown>>())
  const inOrder = useCallback(<T,>(slotKey: string, send: () => Promise<T>): Promise<T> => {
    const chains = editChains.current
    const prev = chains.get(slotKey)
    const next = prev ? prev.then(send, send) : send()
    const tail = next.catch(() => undefined)
    chains.set(slotKey, tail)
    tail.then(() => { if (chains.get(slotKey) === tail) chains.delete(slotKey) })
    return next
  }, [])

  const onEdit = useCallback((queueId: string, content: string, pastes?: PasteBlock[]) => {
    if (!slot || !onlineRef.current) return
    const trimmed = content.trim()
    if (!trimmed) return
    // Optimistically update the card; the WS event reconciles other clients.
    dispatch(editQueuedMessage({ slot, queue_id: queueId, content: trimmed, ...(pastes ? { pastes } : {}) }))
    const save = inOrder(slot, () => api.editQueuedMessage(slot, queueId, trimmed, holder))
    // A refused or lost save never reaches the server's release, so the hold
    // its open editor placed is released here instead of waiting out the deadline.
    save.catch(() => inOrder(slot, () => api.holdQueuedMessageEdit(slot, queueId, false, holder)).catch(() => undefined))
    run(queueId, save)
  }, [slot, dispatch, run, inOrder, holder])

  // Fire-and-forget like the rest: a failed hold leaves the drain as it was
  // before holds existed, and a 404 means the entry already left the queue.
  const onEditOpen = useCallback((queueId: string, open: boolean) => {
    if (!slot) return
    inOrder(slot, () => api.holdQueuedMessageEdit(slot, queueId, open, holder)).catch(() => undefined)
  }, [slot, inOrder, holder])

  const onReorder = useCallback((queueId: string, direction: 'next' | 'later') => {
    if (!slot || !onlineRef.current) return
    const fullIds = allQueuedRef.current.map(queueIdOf).filter((id): id is string => !!id)
    const visibleIds = visibleQueuedRef.current.map(queueIdOf).filter((id): id is string => !!id)
    const vFrom = visibleIds.indexOf(queueId)
    const vTo = direction === 'next' ? vFrom - 1 : vFrom + 1
    if (vFrom < 0 || vTo < 0 || vTo >= visibleIds.length) return
    const a = fullIds.indexOf(visibleIds[vFrom])
    const b = fullIds.indexOf(visibleIds[vTo])
    if (a < 0 || b < 0) return
    const next = [...fullIds]
    ;[next[a], next[b]] = [next[b], next[a]]
    // No optimistic dispatch: the server commits and broadcasts queue_reorder to
    // every client including this one, and that WS event is the authoritative
    // store update. A local dispatch with rollback-on-failure could restore a
    // stale order when the server committed but the HTTP response was lost,
    // leaving this client in conflict with execution order.
    //
    // Unlatched for the same reason the arrows are not gated on `pendingIds`
    // inside QueueStack: with no optimistic move, a latch would freeze the arrows
    // on a card that has not visibly moved yet, and the repeat it would block is
    // an identical full-order PUT the server can absorb.
    api.reorderQueuedMessages(slot, next).catch(() => undefined)
  }, [slot])

  return useMemo(
    () => ({ onCancel, onCancelAll, onInterrupt, onEdit, onEditOpen, onReorder, pendingIds }),
    [onCancel, onCancelAll, onInterrupt, onEdit, onEditOpen, onReorder, pendingIds],
  )
}
