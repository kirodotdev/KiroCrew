import { sliceCodePoints } from '../../utils/codePoints'
import type { OwnDraft } from '../../chat-core/composer/ownDraft'
import { useCallback, useEffect, useRef, useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import type { useAppStore } from '../../store'
import { selectSlotMessages } from '../../store/chatSlice'
import { pruneBlocks, type PasteBlock } from '../../utils/pasteTokens'
import { parseDirTokens } from '../../utils/fileTokens'
import { i18nT } from '../../i18n/t'
import type { ComposerControl, PlaceCaret } from '../composerControl'
import { terminalCommand } from '../../hooks/useTerminalCommand'
import type { ChatInputProps } from './props'
import { useComposerOptimizeBeforeSend, useComposerShowOptimizePrompt } from '../../hooks/useComposerOptimizeBeforeSend'
import { apiTransport } from '../../api/apiTransport'
import { noteStaleOwnerResponse } from '../../api/staleOwnerSignal'

/* "Optimize prompt": the request, its slot binding, and the undoable
   write-back. The result is never sent; it lands in the draft of the slot
   that asked, or goes to `onOptimizeResult` when that slot is no longer the
   one on screen. */

/** Whether `rewrite` mentions exactly the folders `draft` does. A folder chip
 *  is derived from its `@rel/` token in the text in every composer, so a
 *  rewrite that rewords, drops or adds a folder token changes the folders the
 *  message attaches. */
function keepsFolderMentions(draft: string, rewrite: string): boolean {
  const before = new Set(parseDirTokens(draft).map(t => t.rel))
  const after = parseDirTokens(rewrite).map(t => t.rel)
  return after.length === before.size && after.every(rel => before.has(rel))
}

const busyNotice = () => i18nT('components.chatInput.optimizing_another_chat_please_wait')

/** Whether this composer offers "Optimize prompt": the host's own
 *  `promptOptimizer` flag AND Settings > Chat > Composer > Show Optimize
 *  Prompt. A host that opts out stays off whatever the preference says. */
export const usePromptOptimizerEnabled = (host: boolean) => useComposerShowOptimizePrompt() && host

export function usePromptOptimizer({ slotId, chatStore, valueRef, ownDraft, pasteBlocks, onChange, onOptimizeResult, lexicalComposer, lexicalLoadFailed, composerControl, placeCaret, inputRef, valueFromUserRef, optimizingRef, appendUndoBoundary, terminalCommands, optimizerMentionGuard, composerDisabled }: {
  slotId: string | null
  chatStore: ReturnType<typeof useAppStore>
  valueRef: React.MutableRefObject<string>
  ownDraft: OwnDraft
  pasteBlocks: PasteBlock[]
  onChange: (v: string) => void
  onOptimizeResult?: (slotId: string | null, optimized: string) => void
  lexicalComposer: boolean
  lexicalLoadFailed: boolean
  composerControl: () => ComposerControl | null
  placeCaret: PlaceCaret
  inputRef: React.RefObject<HTMLTextAreaElement>
  valueFromUserRef: React.MutableRefObject<boolean>
  /** Written here during render; the undo recorder and the keydown handler read it. */
  optimizingRef: React.MutableRefObject<boolean>
  appendUndoBoundary: (v: string) => void
  terminalCommands?: ChatInputProps['terminalCommands']
  optimizerMentionGuard?: ChatInputProps['optimizerMentionGuard']
  /** The host's `disabled`: the Lexical root stays non-editable on Cancel while it is set. */
  composerDisabled?: boolean
}) {
  // Tracks the prior render's raw pending state so the completion effect can
  // record a single undo boundary when an optimize actually finishes (as
  // opposed to the scoped `optimizing` flipping off because the user switched
  // sessions mid-flight).
  const wasOptimizingRef = useRef(false)
  // The slot that initiated the in-flight optimize. Overlay / readOnly / pending
  // state is scoped to this slot so navigating to another session mid-optimize
  // dismisses the overlay here and only reveals it again when we return to the
  // originating session. Null when no optimize is in flight.
  const optimizeSlotRef = useRef<string | null>(null)
  // In-composer report of a rejected optimize request (the restored prompt
  // alone says nothing about why the optimizer did not run).
  const [optimizeError, setOptimizeError] = useState('')
  // The in-flight request's abort handle, so the overlay's Cancel can end it.
  const abortRef = useRef<AbortController | null>(null)
  // A Send that found another chat's optimize running says so, as status and
  // not as an error, until that optimize settles (Optimize Before Sending).
  const [optimizeBusy, setOptimizeBusy] = useState('')
  const sayBusy = useCallback(() => setOptimizeBusy(busyNotice()), [])

  const setTextUndoable = useCallback((text: string) => {
    if (lexicalComposer && !lexicalLoadFailed) {
      valueFromUserRef.current = true
      onChange(text)
      placeCaret(text.length, text.length, { focus: true })
      return
    }
    const el = inputRef.current
    if (!el) { onChange(text); return }
    el.readOnly = false
    el.focus()
    el.select()
    // Same reconciliation handlePaste does, for the same reason: execCommand's
    // boolean is not evidence. It is absent entirely on some engines, and iOS
    // Safari reports success on a <textarea> while leaving the field untouched.
    // Here the whole field was just select()ed, so an unverified failure leaves
    // the ORIGINAL prompt on screen with the optimizer's result discarded and
    // no error — indistinguishable from "the optimizer changed nothing".
    let inserted = false
    try {
      inserted = typeof document.execCommand === 'function' && document.execCommand('insertText', false, text)
    } catch { inserted = false }
    // The browser reports this insert as typing.
    // A host that locked meanwhile keeps its lock: the rendered readOnly stays
    // true through the optimize, so React will not write it back.
    if (composerDisabled) el.readOnly = true
    // Reconcile through the controlled value either way, exactly as handlePaste
    // does: after a real insert this is the same string the textarea's own
    // onChange already pushed up (React bails), while an insert React never saw
    // would be reverted to the stale `value` prop on the next render — the same
    // silent vanish by a different route. Marked user-driven so the undo
    // recorder treats it as an edit (a new boundary) rather than a
    // parent-driven draft restore, which is what keeps this "undoable".
    const nativeOk = inserted && el.value === text
    valueFromUserRef.current = true
    onChange(text)
    ownDraft.drop() // the native insert read as typing
    if (nativeOk) return // the native insert placed the caret itself
    requestAnimationFrame(() => {
      if (el && document.activeElement === el) el.setSelectionRange(text.length, text.length)
    })
  }, [onChange, ownDraft, lexicalComposer, lexicalLoadFailed, placeCaret, valueFromUserRef, inputRef, composerDisabled])

  const optimizeMutation = useMutation({
    onMutate: () => { setOptimizeError('') },
    mutationFn: async (
      { prompt, context, pastes, signal }: {
        prompt: string
        context: string
        pastes?: Array<{ seq: number; content: string }>
        /** The mention check, taken with `prompt` (see onSuccess). */
        keepsMentions?: (rewrite: string) => boolean
        slotId: string | null
        /** Aborted by `cancelOptimize`; onError reads it to tell a cancel from a failure. */
        signal?: AbortSignal
      },
    ) => {
      const resp = await apiTransport.request('/api/optimizer/optimize', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'x-session-key': 'dashboard:ui' },
        credentials: 'same-origin',
        body: JSON.stringify({ prompt, context, pastes }),
        signal,
      })
      if (!resp.ok) {
        // An owner-gated direct request: a session made before the owner was
        // set is refused `401 stale_session_reauth`, which `j` would turn into
        // the sign-in-again prompt. Raise it here too. The body is read on the
        // side, so the failure below is thrown as soon as it was before.
        if (resp.status === 401) {
          try {
            void resp.text().then(body => noteStaleOwnerResponse(resp.status, body)).catch(() => {})
          } catch { /* a Response-like with no body reader: nothing to note */ }
        }
        throw new Error('optimizer failed')
      }
      return resp.json()
    },
    onSuccess: (data, variables) => {
      // Cancel landed after the body was read: the user already has the draft
      // back and may be typing, so the rewrite is dropped.
      if (variables.signal?.aborted) return
      // A rewrite that would change what the draft attaches is discarded, the
      // way the server discards one that breaks a paste placeholder: it
      // replaces the whole draft, so a picked file or folder mention it
      // dropped or reworded would remove that chip with no user edit and the
      // send would leave the file or folder out. The draft stays as the user
      // wrote it.
      const rewrite: string | null = data.changed && data.optimized && (variables.keepsMentions?.(data.optimized) ?? true)
        ? data.optimized
        : null
      // Originating session is still the one on screen: write the result here,
      // undoable. The textarea stayed readOnly for the whole optimize on this
      // session so the value can't have diverged from what we sent; the
      // trim-guard defends against a stray whitespace-only mismatch or any
      // unforeseen divergence (drop rather than clobber).
      if (variables.slotId === slotId) {
        if (valueRef.current.trim() !== variables.prompt.trim()) return
        setTextUndoable(rewrite ?? valueRef.current.trim())
        return
      }
      // The user navigated to a different session mid-optimize. Route the
      // result back to the session that started it instead of writing into the
      // session now on screen (wrong session) or dropping it (lost work). Fall
      // back to the original prompt when the optimizer returned no change.
      onOptimizeResult?.(variables.slotId, rewrite ?? variables.prompt)
    },
    onError: (err, variables) => {
      // A cancel is the user's own choice, not a failure: no notice, and the
      // draft needs no restore because it stayed read-only and untouched for
      // the whole request. Cancel is only reachable from the overlay, which
      // only renders on the originating session, so there is nothing to route.
      if (variables.signal?.aborted) return
      // eslint-disable-next-line no-console -- surface prompt-optimizer failures to the dev console
      console.warn('optimizer failed', err)
      // The user must learn the optimizer failed: restoring the prompt alone is
      // indistinguishable from "the optimizer changed nothing". Shown on
      // whichever session is on screen — this composer instance is the
      // always-mounted surface; a notice gated on the originating slot would
      // stay hidden for a user who navigated away mid-optimize. The copy names
      // where the restore happened, so it never claims a change to a composer
      // the user is looking at that did not visibly change.
      setOptimizeError(variables.slotId === slotId
        ? i18nT('components.chatInput.optimize_failed')
        : i18nT('components.chatInput.optimize_failed_elsewhere'))
      // Same slot-routing split as onSuccess. On the originating session,
      // restore the original prompt in place; otherwise hand it back to that
      // session's draft so a failed optimize on a backgrounded session doesn't
      // leave stale readOnly text or vanish.
      if (variables.slotId === slotId) {
        if (valueRef.current.trim() !== variables.prompt.trim()) return
        setTextUndoable(valueRef.current.trim())
        return
      }
      onOptimizeResult?.(variables.slotId, variables.prompt)
    },
  })
  // Raw request lifecycle — true whenever a request is in flight, regardless of
  // which session is currently displayed.
  const optimizePending = optimizeMutation.isPending
  // Scoped view of that state: only "optimizing" while we're still showing the
  // slot that initiated it. Navigating to a different session dismisses the
  // overlay / readOnly / disabled state here; returning restores it. In grid
  // mode each pane has its own ChatInput + mutation, so slotId always matches
  // and this reduces to the raw pending flag.
  const optimizing = optimizePending && optimizeSlotRef.current === slotId
  optimizingRef.current = optimizing
  // Re-entrancy guard reads the RAW lifecycle: only one optimize may be in
  // flight per ChatInput instance. Without this, the button on a *different*
  // session (where scoped `optimizing` is false) could fire a second request
  // that clobbers the single mutation's in-flight state.
  const optimizePendingRef = useRef(false)
  optimizePendingRef.current = optimizePending

  // When an optimize completes, ensure its result is a single undo boundary.
  // The recording effect skips writes while `optimizing` is true; a single-shot
  // optimize lands after `optimizing` clears and is already recorded, but a
  // streaming optimize would otherwise leave the final value unrecorded — so
  // push one boundary here if the tip doesn't already hold it. Idempotent: if
  // the recording effect already captured it, the value-equality guard no-ops.
  //
  // Keyed on the RAW pending lifecycle (not the slot-scoped `optimizing`) and
  // fenced to the originating slot: switching sessions mid-flight flips scoped
  // `optimizing` off without the request finishing, and we must NOT record a
  // boundary against the session we navigated to. We only record when the
  // request truly settles while the originating slot is still displayed; the
  // request-diverged case is dropped by onSuccess/onError anyway.
  useEffect(() => {
    if (wasOptimizingRef.current && !optimizePending) {
      const originating = optimizeSlotRef.current
      optimizeSlotRef.current = null
      if (originating === slotId) appendUndoBoundary(valueRef.current)
      setOptimizeBusy('')
    }
    wasOptimizingRef.current = optimizePending
  }, [optimizePending, slotId, appendUndoBoundary, valueRef])
  const { mutate: runOptimize } = optimizeMutation

  // The optimizer's context is the ONLY reader of this slot's message history,
  // and only when "Optimize prompt" is clicked. Subscribing here forced every
  // mounted composer to re-render on each streamed frame (Immer hands back a new
  // `state.messages` reference per flush, so the `===` selector always tripped),
  // which multiplied with N split panes. Read the slot's own messages at click
  // time instead — `selectSlotMessages` returns THIS pane's slot (falling back
  // to the active mirror when this pane IS active), which also fixes a bug where
  // a non-active pane sent the *active* pane's conversation as optimizer context.
  // Returns whether a request started.
  const optimizePrompt = useCallback((): boolean => {
    const txt = valueRef.current.trim()
    // Guard on the RAW lifecycle so a second optimize can't start while one is
    // in flight — even from a different session where scoped `optimizing` reads
    // false (a single mutation backs this instance).
    if (!txt || optimizePendingRef.current || (terminalCommands && terminalCommand(txt) !== null)) return false
    // Pin the slot that owns this optimize so the overlay and the completion
    // handler stay bound to it across session switches.
    optimizeSlotRef.current = slotId
    // Read THIS pane's slot messages at click time (not via a live subscription),
    // so a non-active pane optimizes against its own conversation, not the active
    // pane's. When slotId is null (no SlotProvider / global composer) read the
    // active mirror, which is exactly what the old `s.chat.messages` subscription
    // returned; selectSlotMessages also falls back to that mirror for the active
    // slot, so the focused composer's behavior is preserved.
    const rootState = chatStore.getState()
    const slotMessages = slotId
      ? selectSlotMessages(rootState, slotId)
      : rootState.chat.messages
    const context = slotMessages
      .filter(m => m.role === 'user' || m.role === 'assistant')
      .slice(-10)
      .map(m => sliceCodePoints(m.content || '', 0, 200))
      .join('\n')
    // Forward the full content behind each paste placeholder still present in
    // the draft, so the optimizer understands the paste without us expanding
    // the "[ Paste #N · M lines ]" token inline. The optimizer preserves the
    // tokens verbatim in its output, so pasteBlocks keeps mapping them back on
    // send. Only referenced blocks are sent (pruneBlocks drops stale ones).
    const referenced = pruneBlocks(txt, pasteBlocks)
    const pastes = referenced.map(b => ({ seq: b.seq, content: b.content }))
    // The mention checks, taken against THIS draft now, so the result is
    // judged against the attachments it was asked about even if it lands
    // after a session switch: the draft's folder tokens, and the host's
    // file-mention guard when it has one.
    const keepsFiles = optimizerMentionGuard?.(txt)
    const keepsMentions = (rewrite: string) => keepsFolderMentions(txt, rewrite) && (keepsFiles?.(rewrite) ?? true)
    const controller = new AbortController()
    abortRef.current = controller
    runOptimize({ prompt: txt, context, pastes, keepsMentions, slotId, signal: controller.signal })
    return true
  }, [runOptimize, pasteBlocks, slotId, chatStore, valueRef, terminalCommands, optimizerMentionGuard])

  // Abort the in-flight request. The draft is read-only while it runs, so
  // aborting is enough to hand it back: the rejection settles the mutation,
  // which clears `optimizing` (overlay, readOnly, disabled Send) on its own.
  // Focus goes back to the composer here, inside the tap, because the Cancel
  // button unmounts with the overlay and mobile browsers only raise the
  // keyboard for a focus() made during the user's gesture. readOnly is cleared
  // on the element first for the same reason setTextUndoable does it. The
  // Lexical root is still contenteditable="false" until React re-renders, and
  // a non-editable root takes no focus, so it is made editable here too; the
  // re-render's setEditable(!disabled && !readOnly) then agrees with it. A
  // disabled host keeps it non-editable: that render's setEditable(false) is a
  // no-op on an editor already non-editable, so it would not undo a DOM write.
  const cancelOptimize = useCallback(() => {
    abortRef.current?.abort()
    abortRef.current = null
    const end = valueRef.current.length
    if (lexicalComposer && !lexicalLoadFailed) {
      const control = composerControl()
      if (!control) {
        placeCaret(end, end, { focus: true })
        return
      }
      const root = control.getRootElement()
      if (root && !composerDisabled) root.contentEditable = 'true'
      control.setSelection(end, end)
      control.focus()
      return
    }
    const el = inputRef.current
    if (!el) return
    // Same rule as the Lexical root: a disabled host keeps the lock, because
    // readOnly={optimizing || disabled} stays true and React will not rewrite it.
    el.readOnly = !!composerDisabled
    el.focus()
    el.setSelectionRange(end, end)
  }, [valueRef, lexicalComposer, lexicalLoadFailed, composerControl, placeCaret, inputRef, composerDisabled])

  return { optimizeError, setOptimizeError, optimizePending, optimizing, optimizePrompt, cancelOptimize, optimizeBusy, sayBusy }
}

/** Settings > Chat > Composer > Optimize Before Sending. With it on, the first
 *  Send of a draft runs `optimize` instead of sending, so the rewrite (or, when
 *  the optimizer fails, the draft as typed) waits in the composer for review;
 *  the next Send sends whatever the composer then holds. Emptying the composer
 *  starts a new draft. A slash command is sent as typed: a rewrite would
 *  change the command. */
export function useOptimizeBeforeSend({ enabled, slotId, value, optimize, onBusy, send }: {
  /** The host offers the optimizer and this Send is an idle, connected agent send. */
  enabled: boolean
  slotId: string | null
  value: string
  /** Starts an optimize; false when it could not (another chat's is still running). */
  optimize: () => boolean
  /** Says why a Send started nothing. */
  onBusy: () => void
  send: (alternate?: unknown) => void
}) {
  const on = useComposerOptimizeBeforeSend()
  // Slots whose current draft has been through an optimize. Only a draft
  // emptied in its own slot (sent or cleared) starts over: the render that
  // switches slots still shows the previous slot's draft.
  const reviewedRef = useRef(new Set<string | null>())
  const shownSlotRef = useRef(slotId)
  useEffect(() => {
    if (!value.trim() && shownSlotRef.current === slotId) reviewedRef.current.delete(slotId)
    shownSlotRef.current = slotId
  }, [value, slotId])
  return useCallback((alternate?: unknown) => {
    const draft = value.trim()
    if (on && enabled && draft && !draft.startsWith('/') && !reviewedRef.current.has(slotId)) {
      if (optimize()) reviewedRef.current.add(slotId)
      else onBusy()
      return
    }
    send(alternate)
  }, [on, enabled, value, slotId, optimize, onBusy, send])
}
