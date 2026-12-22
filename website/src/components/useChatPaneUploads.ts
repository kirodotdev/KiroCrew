import { useState, useCallback, useEffect, type Dispatch, type MutableRefObject, type SetStateAction } from 'react'
import { useMutation } from '@tanstack/react-query'
import { useChatFileDrop } from './ChatDropOverlay'
import { api } from '../api/client'
import { classifyDrop } from '../utils/dropClassify'
import { spliceDirTokens, servedUploadMb, VIDEO_EXT } from '../utils/fileTokens'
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
import { runQueuedUpload } from '../utils/uploadQueue'
import { i18nT } from '../i18n/t'
import { usePaneOnline } from '../lib/offlineReading'

/** The line a drop or paste refused offline shows. */
export const offlineUploadHint = () => i18nT('utils.offline.gateway_offline_reconnect', { action: i18nT('utils.offline.add_files') })

/**
 * `ChatPane`'s attachment uploads: the upload mutation, one request per file
 * (its result follows the slot the file was picked in, not the screen), the count and size
 * pre-checks, folder drops, and the per-slot upload notices: a refusal hint and
 * a failure banner keyed by slot. A failure for a slot not on screen is held
 * for it (`slotUploadFailures`) and enters its banner when it is shown.
 */

/** Variables of the composer upload mutation: one file (as a one-file set),
 *  the slot it was picked in, and the AbortController that can end its request. */
type UploadVars = { files: File[]; forSlot: string; controller: AbortController }

export function useChatPaneUploads({ slotKey, slotKeyRef, mountedRef, setInput, dashCfg, dashCfgError }: {
  slotKey: string
  slotKeyRef: MutableRefObject<string>
  mountedRef: MutableRefObject<boolean>
  setInput: Dispatch<SetStateAction<string>>
  dashCfg: { upload_max_mb?: number } | undefined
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
  const setUploadHint = useCallback((message: string) => {
    setUploadHints(prev => {
      if (!message) { if (!(slotKey in prev)) return prev; const next = { ...prev }; delete next[slotKey]; return next }
      return { ...prev, [slotKey]: message }
    })
  }, [slotKey])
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
  const uploadMutation = useMutation({
    // 'always', not the default 'online': an offline browser would PAUSE the
    // mutation before mutationFn, so onSettled (the only release of the shared
    // hold below) would never run and the slot's Send would stay dead. Running
    // it lets the fetch fail fast and the hold clear through the usual path.
    networkMode: 'always',
    // Through the shared in-flight limit: a file waiting its turn has sent
    // nothing, and a cancel while it waits drops it unsent (an AbortError).
    mutationFn: ({ files, controller }: UploadVars) => runQueuedUpload(controller.signal, () => api.uploadFiles(files, controller.signal,
      (loaded, total) => reportComposerUploadProgress(controller, loaded, total))),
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
  // Returns true when a client-side pre-check refused the files and set its own
  // hint (too many, or one over the cap), so a caller that also wants to show a
  // hint (a mixed drop carrying a refused folder) does not overwrite it.
  const uploadFiles = useCallback((files: File[]): boolean => {
    if (!files.length) return false
    // Clear FIRST, so a refusal from the previous attempt cannot stay on
    // screen and read as the reason this one failed.
    setUploadError('')
    setUploadHint('')
    // An embedded pane offline declines a drop or paste here, before an upload
    // that can only fail; its text and draft stay editable.
    if (!paneOnline) { setUploadHint(offlineUploadHint()); return true }
    if (files.length > 20) { setUploadHint(i18nT('pages.chatPage.too_many_files_max_20')); return true }
    // Video is deliberately exempt from this pre-check, exactly as in
    // ChatPage: the server's video ceiling is far higher than the per-file
    // cap, so the figure this message states would be a lie for a recording.
    // An over-cap recording's own 413 carries the real cap and surfaces
    // through the res.error branch above -- the route every other server-side
    // refusal already takes. The cap is the gateway's `dashboard.upload_max_mb`;
    // until the config has served a usable figure there is nothing to check
    // against, so the server's own 413 is the only check.
    const maxMb = servedUploadMb(dashCfg?.upload_max_mb)
    const big = maxMb === null ? undefined : files.find((f) => !VIDEO_EXT.test(f.name) && f.size > maxMb * 1024 * 1024)
    if (big) { setUploadHint(i18nT('pages.chatPage.file_too_large', { name: big.name, max: maxMb })); return true }
    // A failed settings read is reported beside the attempt it affects, not in
    // every pane: the files still go to the server, whose 413 replaces this
    // banner if one is refused. The copy stays true once the upload finishes.
    // No hand-off: same unsaved composer draft.
    if (maxMb === null && dashCfgError) setUploadError(i18nT('pages.chatPage.upload_limit_unavailable'))
    // Every hold is taken here, before any request starts, so Send stays held
    // until the last file of the set settles.
    const forSlot = slotKeyRef.current
    const runs = files.map(file => {
      const controller = new AbortController()
      holdComposerSend(forSlot)
      registerComposerUpload(forSlot, controller, file.name)
      return { files: [file], forSlot, controller }
    })
    for (const vars of runs) uploadMutation.mutate(vars)
    // The files were sent (a server-side refusal surfaces through the mutation,
    // not a local pre-check hint), so no local-refusal hint was set.
    return false
  }, [uploadMutation, setUploadError, setUploadHint, dashCfg, dashCfgError, slotKeyRef, paneOnline])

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
  }
}
