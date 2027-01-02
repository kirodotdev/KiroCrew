import { useState, useCallback, useEffect, type Dispatch, type MutableRefObject, type SetStateAction } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useChatFileDrop } from './ChatDropOverlay'
import { api } from '../api/client'
import { classifyDrop } from '../utils/dropClassify'
import { spliceDirTokens, servedUploadMb } from '../utils/fileTokens'
import { loadUploadLimits, oversizeHint, oversizeRefusal, type ServedUploadLimits } from '../utils/uploadLimits'
import type { UploadAnywayOffer } from './UploadAnyway'
import {
  holdComposerSend,
  registerComposerUpload,
  composerUploadSlot,
  finishComposerAttachment,
  reportComposerUploadProgress,
  unregisterComposerUpload,
  useComposerSendHeld,
} from '../utils/composerSendHolds'
import { holdSlotUploadFailure, onSlotUploadFailureHeld, takeSlotUploadFailure } from '../utils/slotUploadFailures'
import { holdSlotUploadHint, onSlotUploadHintHeld, takeSlotUploadHint, type HeldUploadHint } from '../utils/slotUploadHints'
import { runQueuedUpload } from '../utils/uploadQueue'
import { i18nT } from '../i18n/t'
import { offlineUploadHint, usePaneOnline } from '../lib/offlineReading'

/**
 * `ChatPane`'s attachment uploads: the upload mutation, one request per file
 * (its result follows the slot the file was picked in, not the screen), the count and size
 * pre-checks, folder drops, and the per-slot upload notices: a refusal hint and
 * a failure banner keyed by slot. A failure for a slot not on screen is held
 * for it (`slotUploadFailures`) and enters its banner when it is shown.
 */

/** Variables of the composer upload mutation: one file (as a one-file set),
 *  the slot it was picked in, the AbortController that can end its request,
 *  and whether it is an "Upload anyway" past the configured limits. */
type UploadVars = { files: File[]; forSlot: string; controller: AbortController; overLimit: boolean }

export function useChatPaneUploads({ slotKey, slotKeyRef, mountedRef, setInput, dashCfg, dashCfgError }: {
  slotKey: string
  slotKeyRef: MutableRefObject<string>
  mountedRef: MutableRefObject<boolean>
  setInput: Dispatch<SetStateAction<string>>
  dashCfg: ServedUploadLimits | undefined
  dashCfgError: unknown
}) {
  // Upload failures shown as a banner, keyed by the slot they were shown for.
  // A banner belongs to the conversation it happened in: rebinding the pane to
  // another slot must not carry A's banner over B's thread, and coming back to
  // A shows it again until dismissed. Dismiss clears only the shown slot's
  // entry. A failure for a slot NOT on screen is held outside this pane (see
  // reportUploadFailure) and enters the map when the pane shows that slot.
  const [uploadErrors, setUploadErrors] = useState<Record<string, string>>({})
  const uploadError = uploadErrors[slotKey] ?? ''
  // Client-side pre-check refusals (too many files, over the size limit) are
  // validation hints, not failures: nothing was sent. They render through
  // StatusNotice, keyed per slot exactly like the banner below.
  const [uploadHints, setUploadHints] = useState<Record<string, string>>({})
  const uploadHint = uploadHints[slotKey] ?? ''
  // The "Upload anyway" a too-large hint offers, keyed and cleared with the
  // hint: any other hint, or none, withdraws it.
  const [uploadOffers, setUploadOffers] = useState<Record<string, UploadAnywayOffer>>({})
  const uploadOffer = uploadHint ? uploadOffers[slotKey] ?? null : null
  const setUploadHintFor = useCallback((forSlot: string, message: string, offer: UploadAnywayOffer | null = null) => {
    setUploadHints(prev => {
      if (!message) { if (!(forSlot in prev)) return prev; const next = { ...prev }; delete next[forSlot]; return next }
      return { ...prev, [forSlot]: message }
    })
    setUploadOffers(prev => {
      if (!offer || !message) { if (!(forSlot in prev)) return prev; const next = { ...prev }; delete next[forSlot]; return next }
      return { ...prev, [forSlot]: offer }
    })
  }, [])
  const setUploadHint = useCallback((message: string) => {
    setUploadHintFor(slotKey, message)
  }, [slotKey, setUploadHintFor])
  const setUploadError = useCallback((message: string, forSlot: string = slotKey) => {
    setUploadErrors(prev => {
      if (!message) { if (!(forSlot in prev)) return prev; const next = { ...prev }; delete next[forSlot]; return next }
      return { ...prev, [forSlot]: message }
    })
  }, [slotKey])
  /** Report an upload failure to the slot whose files failed. On screen it is
   *  the banner. Anywhere else — the pane rebound to another slot, or gone —
   *  it is held for that slot outside the transcript, where no history rebuild
   *  can drop it or read it as a turn error, and the first pane or chat page
   *  that shows the slot takes it into its banner. */
  const reportUploadFailure = useCallback((message: string, forSlot: string) => {
    if (mountedRef.current && forSlot === slotKeyRef.current) { setUploadError(message, forSlot); return }
    holdSlotUploadFailure(forSlot, message)
  }, [setUploadError, mountedRef, slotKeyRef])
  // Showing a slot takes the failure held for it into the banner, and one held
  // while the slot is already shown (a request an earlier pane started) enters
  // at once. Only a non-empty take sets it, so an effect replay that finds the
  // failure already taken leaves the banner alone.
  useEffect(() => {
    const show = (message: string) => { if (message) setUploadError(message, slotKey) }
    show(takeSlotUploadFailure(slotKey))
    return onSlotUploadFailureHeld(slot => { if (slot === slotKey) show(takeSlotUploadFailure(slot)) })
  }, [slotKey, setUploadError])
  // The same for a size-check refusal a pane decided after it unmounted (see
  // showUploadHint): showing its chat takes the hint and its Upload anyway.
  useEffect(() => {
    const show = (held: HeldUploadHint | undefined) => { if (held) setUploadHintFor(slotKey, held.message, held.offer) }
    show(takeSlotUploadHint(slotKey))
    return onSlotUploadHintHeld(slot => { if (slot === slotKey) show(takeSlotUploadHint(slot)) })
  }, [slotKey, setUploadHintFor])
  // A size-check refusal for `forSlot`. Decided after the limits loaded, it can
  // outlive this pane: a memory-mode switch in Split View mounts a new pane for
  // the replacement chat. Then it is held for that chat, whose pane takes it.
  const showUploadHint = useCallback((forSlot: string, message: string, offer: UploadAnywayOffer | null) => {
    if (mountedRef.current) { setUploadHintFor(forSlot, message, offer); return }
    holdSlotUploadHint(forSlot, { message, offer })
  }, [mountedRef, setUploadHintFor])

  // File upload as a mutation (isPending replaces a manual `uploading` flag).
  //
  // The variables carry the slot the files were picked in: the pane can be
  // rebound to another slot while the upload is in flight, and the result
  // must follow the files' slot, not the screen: completed paths enter that
  // slot's arrivals inbox, while failures reach its banner, held for it when off screen.
  //
  // A set of files is sent as one request per file, each its own mutation
  // run with its own AbortController, Send hold and progress. The controller
  // is registered per slot, with the file's name, in the shared
  // composerSendHolds registry, not kept on this pane: the hold outlives the
  // pane, so a remounted pane still shows the upload's chip and its cancel, or
  // a hung request would leave its Send dead. The callbacks below are the
  // mutation's own options, so they run for every request, not only the last.
  //
  // Shared per-slot holds survive a pane remount. Mutation callbacks still
  // release their hold after the pane that started the upload unmounts.
  const sendHeld = useComposerSendHeld(slotKey)
  const paneOnline = usePaneOnline()
  // The offline refusal ends with the outage: back online, it goes, and any
  // other hint stays.
  useEffect(() => {
    if (!paneOnline) return
    setUploadHints(prev => {
      const hint = offlineUploadHint()
      if (!Object.values(prev).includes(hint)) return prev
      return Object.fromEntries(Object.entries(prev).filter(([, v]) => v !== hint))
    })
  }, [paneOnline])
  const queryClient = useQueryClient()
  const uploadMutation = useMutation({
    // 'always', not the default 'online': an offline browser would PAUSE the
    // mutation before mutationFn, so onSettled (the only release of the shared
    // hold below) would never run and the slot's Send would stay dead. Running
    // it lets the fetch fail fast and the hold clear through the usual path.
    networkMode: 'always',
    // Through the shared in-flight limit: a file waiting its turn has sent
    // nothing, and a cancel while it waits drops it unsent (an AbortError).
    mutationFn: ({ files, controller, overLimit }: UploadVars) => runQueuedUpload(controller.signal, () => api.uploadFiles(files, controller.signal,
      (loaded, total) => reportComposerUploadProgress(controller, loaded, total), { overLimit })),
    // api.uploadFiles does NOT throw on a server refusal (unsupported type,
    // signature mismatch, over-cap): it resolves with { paths: [], error }.
    // So a refusal lands here in onSuccess, not onError — surface res.error
    // (matching ChatPage) instead of silently doing nothing.
    // A failure goes where the upload lives now, as its result does (onSettled).
    onSuccess: (res, { controller, forSlot }) => {
      if (res.error) reportUploadFailure(i18nT('pages.chatPage.upload_failed_error', { error: res.error }), composerUploadSlot(controller) ?? forSlot)
    },
    // api.uploadFiles throws for three distinct reasons: a client-side image
    // resize failure, a session expiry, and a transport reject. The first two
    // carry a message worth showing. A fetch reject arrives as a TypeError
    // reading "Failed to fetch", which is not user-facing copy, so that case
    // gets the pane's shared connectivity string instead.
    onError: (err: unknown, { controller, forSlot }) => {
      // A cancel the user asked for is not a failure: it raises no banner.
      if ((err as Error | undefined)?.name === 'AbortError') return
      const message = (err as Error)?.message
      const reason = (!message || err instanceof TypeError)
        ? i18nT('pages.chatPage.connection_error')
        : message
      reportUploadFailure(i18nT('pages.chatPage.upload_failed_error', { error: reason }), composerUploadSlot(controller) ?? forSlot)
    },
    onSettled: (data, _err, { controller, forSlot }: UploadVars) => {
      // Where the upload lives now: a memory-mode switch may have handed it,
      // with its hold, to the replacement session while it ran.
      const landing = composerUploadSlot(controller) ?? forSlot
      unregisterComposerUpload(landing, controller)
      finishComposerAttachment(landing, data && !data.error ? data.paths ?? [] : [])
    },
  })
  // One request per file, each with its own Send hold and chip, all taken
  // before any request starts, so Send stays held until the last file settles.
  const registerUploads = useCallback((files: File[], forSlot: string, overLimit: boolean): UploadVars[] => files.map(file => {
    const controller = new AbortController()
    holdComposerSend(forSlot)
    registerComposerUpload(forSlot, controller, file.name)
    return { files: [file], forSlot, controller, overLimit }
  }), [])
  // The size check before any byte is sent: a file over its limit would
  // otherwise upload in full, a long wait for a large video, only for the
  // server to refuse it. A video is held to the video limit, anything else to
  // `dashboard.upload_max_mb`. True when it refused the set and set its hint,
  // which offers "Upload anyway" when every file over its limit fits that.
  const sizeRefused = useCallback((files: File[], forSlot: string, limits: ServedUploadLimits | undefined): boolean => {
    const refusal = oversizeRefusal(files, limits)
    if (refusal) {
      showUploadHint(forSlot, oversizeHint(refusal), refusal.anyway ? { files, target: forSlot } : null)
      return true
    }
    // No limit could be read, so the server checks each file alone. Said
    // beside the attempt it affects, not in every pane; the server's 413
    // replaces it if a file is refused. No hand-off: same unsaved draft.
    // Held for its chat when this pane is gone, as a failure would be.
    if (servedUploadMb(limits?.upload_max_mb) === null && (dashCfgError || limits === undefined)) {
      const message = i18nT('pages.chatPage.upload_limit_unavailable')
      if (mountedRef.current) setUploadError(message, forSlot)
      else holdSlotUploadFailure(forSlot, message)
    }
    return false
  }, [showUploadHint, setUploadError, dashCfgError, mountedRef])
  // Returns true when a client-side pre-check refused the files and set its own
  // hint (too many, or one over the cap), so a caller that also wants to show a
  // hint (a mixed drop carrying a refused folder) does not overwrite it. A set
  // that waits for the limits returns false; its refusal, if any, then replaces
  // the caller's hint, which is the precedence the caller wants (#30416).
  const uploadFiles = useCallback((files: File[]): boolean => {
    if (!files.length) return false
    const forSlot = slotKeyRef.current
    // Clear FIRST, so a refusal from the previous attempt cannot stay on
    // screen and read as the reason this one failed.
    setUploadError('', forSlot)
    setUploadHintFor(forSlot, '')
    // An embedded pane offline declines a drop or paste here, before an upload
    // that can only fail; its text and draft stay editable.
    if (!paneOnline) { setUploadHintFor(forSlot, offlineUploadHint()); return true }
    if (files.length > 20) { setUploadHintFor(forSlot, i18nT('pages.chatPage.too_many_files_max_20')); return true }
    if (dashCfg !== undefined) {
      if (sizeRefused(files, forSlot, dashCfg)) return true
      for (const vars of registerUploads(files, forSlot, false)) uploadMutation.mutate(vars)
      return false
    }
    // The limits have not been read yet (a page just loaded) or the read
    // failed: wait for them instead of sending the files unchecked. The files'
    // chips and Send holds are taken now, so Send stays held meanwhile; a
    // refusal releases them where they live then, as a finished upload would.
    const runs = registerUploads(files, forSlot, false)
    void loadUploadLimits(queryClient).then(limits => {
      // A file cancelled from its chip during the wait is neither checked nor
      // offered again: "Upload anyway" must never send it.
      const kept = runs.filter(vars => !vars.controller.signal.aborted).flatMap(vars => vars.files)
      // Where the set lives now, read before any file is unregistered: a
      // memory-mode switch during the wait hands every upload of forSlot, with
      // its hold, to the replacement chat, and deletes forSlot's chat.
      const at = composerUploadSlot(runs[0].controller) ?? forSlot
      const refused = kept.length > 0 && sizeRefused(kept, at, limits)
      for (const vars of runs) {
        if (!refused) { uploadMutation.mutate(vars); continue }
        const landing = composerUploadSlot(vars.controller) ?? forSlot
        unregisterComposerUpload(landing, vars.controller)
        finishComposerAttachment(landing, [])
      }
    })
    return false
  }, [sizeRefused, registerUploads, uploadMutation, setUploadError, setUploadHintFor, dashCfg, slotKeyRef, queryClient, paneOnline])
  // The too-large hint's "Upload anyway": the same files, to the slot they were
  // picked in, once, past the configured limits. No setting changes.
  const uploadAnyway = useCallback((offer: UploadAnywayOffer) => {
    setUploadError('', offer.target)
    setUploadHintFor(offer.target, '')
    for (const vars of registerUploads(offer.files, offer.target, true)) uploadMutation.mutate(vars)
  }, [registerUploads, uploadMutation, setUploadError, setUploadHintFor])

  // Classify BEFORE acting (issue #743): a dropped folder inserts its path
  // into the composer as an `@path/` token instead of taking the upload
  // route, which cannot ingest a directory. Files keep uploading; a mixed
  // drop takes both routes. The pane has no project context, so the token
  // keeps the absolute path (the picker's own out-of-root fallback form),
  // appended — the pane does not track a live composer caret. In a plain
  // browser no real path is visible, so classifyDrop leaves folders on the
  // upload route there (today's behaviour).
  const handleDrop = useCallback((dataTransfer: DataTransfer) => {
    const { files, dirPaths, refusedDirs } = classifyDrop(dataTransfer)
    if (dirPaths.length) setInput((prev) => spliceDirTokens(prev, null, dirPaths).value)
    // uploadFiles clears the hint synchronously and returns whether it refused
    // the files locally (too many, or one over the cap).
    const refusedLocally = files.length ? uploadFiles(files) : false
    // A folder whose resolved path can't be written as a composer folder token
    // (a space or `@`, or a filesystem root) is refused — nothing is uploaded
    // or inserted. Show it through the upload HINT (the same validation-refusal
    // surface the too-many-files / file-too-large pre-checks use — nothing was
    // sent), not the danger error banner. Set it AFTER uploadFiles' synchronous
    // clear, and only when uploadFiles did NOT itself set a refusal hint: when
    // the files were refused too, their hint is the one the user must see
    // (#30416).
    if (refusedDirs.length && !refusedLocally) {
      // A refused-folder-only drop skips uploadFiles, so clear any stale upload-
      // error banner from a previous failed upload here (uploadFiles is what
      // clears it otherwise). A mixed drop already cleared it synchronously in
      // uploadFiles, so this does not wipe a failure from this drop.
      if (!files.length) setUploadError('')
      setUploadHint(i18nT('components.chatInput.tree_drop_folder_refused'))
    }
  }, [uploadFiles, setInput, setUploadError, setUploadHint])
  const { active: dragOver, dropTargetProps } = useChatFileDrop(handleDrop)

  return {
    uploadError, setUploadError, uploadHint, setUploadHint, sendHeld, uploadMutation,
    uploadFiles, dragOver, dropTargetProps,
    uploadOffer, uploadAnyway,
  }
}
