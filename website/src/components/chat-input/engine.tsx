import { Component, lazy, useCallback, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { textareaDropTargetAtPoint } from '../../utils/textareaPointOffset'
import type { ComposerControl, PlaceCaret } from '../composerControl'

/* The two editor engines behind one `ComposerControl`: the production
   textarea, and the opt-in Lexical editor loaded as a lazy chunk whose load
   failure falls back to the textarea with the draft intact. */
export const LexicalComposerInput = lazy(() => import('../LexicalComposerInput'))

export class ComposerLoadBoundary extends Component<
  { children: React.ReactNode; onError: () => void },
  { failed: boolean }
> {
  state = { failed: false }

  static getDerivedStateFromError() {
    return { failed: true }
  }

  componentDidCatch(error: Error, info: React.ErrorInfo) {
    // The fallback is deliberately seamless for the USER (the textarea composer
    // takes over with the draft intact), but the failure must never be silent
    // for the OPERATOR: a failing editor chunk after a deploy would otherwise
    // disable the opt-in path fleet-wide with nothing to diagnose. Same
    // convention as AppHost's boundary.
    // eslint-disable-next-line no-console -- surface composer chunk failures for debugging
    console.error('[ChatInput] Lexical composer failed to load; falling back to textarea:', error, info.componentStack)
    this.props.onError()
  }

  render() {
    return this.state.failed ? null : this.props.children
  }
}

interface HeldCaret {
  start: number
  end: number
  focus: boolean
  onPlaced?: () => void
}

export function useComposerEngine({ lexicalComposer, scopeKey }: {
  lexicalComposer: boolean
  /** The session whose draft this composer holds: a caret waiting for the
   *  editor is dropped when it changes. */
  scopeKey?: string | null
}) {
  const inputRef = useRef<HTMLTextAreaElement | null>(null)
  const composerAnchorRef = useRef<HTMLElement | null>(null)
  const lexicalControlRef = useRef<ComposerControl | null>(null)
  const [lexicalLoadFailed, setLexicalLoadFailed] = useState(false)
  const [lexicalFailedNoticeDismissed, setLexicalFailedNoticeDismissed] = useState(false)
  const [lexicalControlRevision, setLexicalControlRevision] = useState(0)
  // The rich editor is a lazy chunk, so a caret can be placed before it has
  // mounted. The newest such placement waits here and lands on whichever
  // editor mounts next: the rich editor, or the textarea when the chunk fails
  // or the composer switches engine. It is dropped when its caller cancels it,
  // and in the commit that changes the session or unmounts the composer, so a
  // switch away and back never revives it.
  const heldCaretRef = useRef<HeldCaret | null>(null)
  const composerControlRef = useRef<() => ComposerControl | null>(() => null)
  useLayoutEffect(() => () => { heldCaretRef.current = null }, [scopeKey])
  const landHeldCaret = useCallback((placement: HeldCaret) => {
    if (heldCaretRef.current !== placement) return
    const control = composerControlRef.current()
    if (!control) return
    heldCaretRef.current = null
    control.setSelection(placement.start, placement.end, placement.focus ? { focus: true } : undefined)
    placement.onPlaced?.()
  }, [])
  const placeCaret = useCallback<PlaceCaret>((start, end = start, options) => {
    const placement: HeldCaret = { start, end, focus: !!options?.focus, onPlaced: options?.onPlaced }
    heldCaretRef.current = placement
    const frame = requestAnimationFrame(() => landHeldCaret(placement))
    return () => {
      cancelAnimationFrame(frame)
      if (heldCaretRef.current === placement) heldCaretRef.current = null
    }
  }, [landHeldCaret])
  const landHeldCaretOnMountedEditor = useCallback(() => {
    const held = heldCaretRef.current
    if (held) requestAnimationFrame(() => landHeldCaret(held))
  }, [landHeldCaret])
  const markLexicalReady = useCallback(() => {
    composerAnchorRef.current = lexicalControlRef.current?.getRootElement() ?? null
    setLexicalControlRevision(value => value + 1)
    landHeldCaretOnMountedEditor()
  }, [landHeldCaretOnMountedEditor])
  const textareaControl = useMemo<ComposerControl>(() => ({
    focus: (options) => inputRef.current?.focus(options),
    getRootElement: () => inputRef.current,
    getSelection: () => {
      const textarea = inputRef.current
      if (!textarea) return null
      return {
        start: textarea.selectionStart ?? 0,
        end: textarea.selectionEnd ?? textarea.selectionStart ?? 0,
      }
    },
    setSelection: (start, end = start, options) => {
      const textarea = inputRef.current
      if (!textarea) return
      const boundedStart = Math.min(start, textarea.value.length)
      const boundedEnd = Math.min(end, textarea.value.length)
      textarea.setSelectionRange(boundedStart, boundedEnd)
      if (options?.focus) textarea.focus()
    },
    dropTargetAtPoint: (clientX, clientY, adjust) => {
      const textarea = inputRef.current
      return textarea ? textareaDropTargetAtPoint(textarea, clientX, clientY, adjust) : null
    },
  }), [])
  const composerControl = useCallback(
    () => lexicalComposer && !lexicalLoadFailed ? lexicalControlRef.current : textareaControl,
    [lexicalComposer, lexicalLoadFailed, textareaControl],
  )
  composerControlRef.current = composerControl
  const setTextareaRef = useCallback((textarea: HTMLTextAreaElement | null) => {
    inputRef.current = textarea
    if (textarea || !lexicalComposer || lexicalLoadFailed) composerAnchorRef.current = textarea
    if (textarea) landHeldCaretOnMountedEditor()
  }, [lexicalComposer, lexicalLoadFailed, landHeldCaretOnMountedEditor])

  return {
    inputRef, composerAnchorRef, lexicalControlRef, lexicalLoadFailed, setLexicalLoadFailed,
    lexicalFailedNoticeDismissed, setLexicalFailedNoticeDismissed, lexicalControlRevision, markLexicalReady,
    composerControl, placeCaret, setTextareaRef,
  }
}
