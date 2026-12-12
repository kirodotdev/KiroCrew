import { forwardRef, memo, useCallback, useEffect, useId, useImperativeHandle, useMemo, useRef, useState, type KeyboardEvent, type ReactNode, type RefObject } from 'react'
import { WrapText } from 'lucide-react'
import { PierreEditor, type PierreEditorHandle } from '../../pierre'
import SegmentedControl from '../../components/SegmentedControl'
import ErrorNotice from '../../components/ErrorNotice'
import { useCodeBlockWrap } from '../../components/codeBlockProse'
import { HOVER_NONE_ACTION_BTN_CLS } from '../../utils/touchActions'
import { contentHash } from '../../lib/contentHash'
import { useImeGuard } from '../../hooks/useImeGuard'
import { i18nT } from '../../i18n/t'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import { joinDraft, splitDraft, type CodePart, type DraftPart } from './editDraftParts'

type View = 'code' | 'plain'

/** The draft's parts, which text parts get a box, and the part that takes
 *  focus on open. `gen` remounts the editors when Plain text hands back a
 *  draft to split again. */
interface Split {
  parts: DraftPart[]
  shown: boolean[]
  focus: number
  gen: number
}

function splitFor(draft: string, gen: number): Split {
  const parts = splitDraft(draft)
  // A text part of only blank lines sits between blocks; it joins back but
  // gets no box. Decided once per split, so a box never vanishes while typing.
  const shown = parts.map(p => p.kind === 'code' || /\S/.test(p.text))
  return { parts, shown, focus: gen > 0 ? -1 : shown.indexOf(true), gen }
}

const MODIFIER_KEYS = new Set(['Shift', 'Control', 'Alt', 'Meta'])

/** Module constant: the editor rebuilds its render options when this object's
 *  identity changes, so it must be the same one on every wrapped render. */
const WRAP_OPTIONS = { overflow: 'wrap' as const }

/**
 * Edit & resend for a draft that holds code: each top-level code fence is a
 * code editor between text boxes for the prose, and a Code view | Plain text
 * switch flips to the single text box and back. Every edit writes the joined
 * draft through `onDraftChange`, so the host's Send and Cancel work unchanged.
 *
 * Keys: text boxes keep the host field's keys (`renderTextField`). In code,
 * Enter and Tab are the editor's, Esc never cancels, and Esc then Tab moves
 * focus out. Cmd/Ctrl+Enter sends from anywhere in the bubble.
 *
 * Long lines: each code editor follows the chat's one wrap choice, the one the
 * code blocks in the transcript follow, and its header carries the same switch.
 */
export interface EditResendCodeViewHandle {
  /** Return focus to the field last focused in the code view. */
  focus: () => void
}

const EditResendCodeView = forwardRef<EditResendCodeViewHandle, {
  draft: string
  onDraftChange: (next: string) => void
  bubbleRef: RefObject<HTMLDivElement>
  renderTextField: (value: string, onValue: (next: string) => void, ref: RefObject<HTMLTextAreaElement>) => ReactNode
  /** The host's single text box, drawn in Plain text. */
  plainField: ReactNode
  onSubmit: () => void
  /** The host's row of edit actions, drawn after the switch. */
  actions: ReactNode
}>(function EditResendCodeView({ draft, onDraftChange, bubbleRef, renderTextField, plainField, onSubmit, actions }, ref) {
  const [view, setView] = useState<View>('code')
  const [split, setSplit] = useState(() => splitFor(draft, 0))
  const partsRef = useRef(split.parts)
  const switchId = useId()
  const ime = useImeGuard()
  // The innermost focused element, inside the editor's shadow root too.
  const lastFocusRef = useRef<HTMLElement | null>(null)
  useImperativeHandle(ref, () => ({
    focus: () => {
      const last = lastFocusRef.current
      if (last?.isConnected) last.focus()
      else bubbleRef.current?.querySelector('textarea')?.focus()
    },
  }), [bubbleRef])

  const editPart = useCallback((index: number, value: string) => {
    const next = partsRef.current.map((p, i) => (i !== index ? p : p.kind === 'text' ? { ...p, text: value } : { ...p, code: value }))
    partsRef.current = next
    setSplit(s => ({ ...s, parts: next }))
    onDraftChange(joinDraft(next))
  }, [onDraftChange])

  const switchView = (next: View) => {
    if (next === view) return
    if (next === 'code') {
      const s = splitFor(draft, split.gen + 1)
      partsRef.current = s.parts
      setSplit(s)
    }
    setView(next)
  }

  const onKeyDownCapture = (e: KeyboardEvent) => {
    if (e.key !== 'Enter' || !(e.metaKey || e.ctrlKey) || !ime.claimEnter(e)) return
    // Ahead of the editor's own Cmd/Ctrl+Enter (insert a blank line).
    e.stopPropagation()
    onSubmit()
  }

  return (
    <>
      {/* Full width while the draft holds code: the editor has no width of its
          own, so a fit-content bubble would squeeze it. The content column
          (Settings → Chat → Content Width) still caps it. */}
      <div
        ref={bubbleRef}
        {...ime.bindComposition<HTMLDivElement>()}
        onKeyDownCapture={onKeyDownCapture}
        onFocusCapture={e => {
          const inner = e.nativeEvent.composedPath()[0]
          if (inner instanceof HTMLElement) lastFocusRef.current = inner
        }}
        className="user-bubble flex flex-col gap-2 px-4 py-2 leading-relaxed rounded-xl bg-card text-card-fg overflow-hidden min-w-0 w-full max-w-full outline-solid outline-2 -outline-offset-2 outline-accent/60 focus-within:outline-accent"
        style={{ overflowWrap: 'anywhere', wordBreak: 'break-word', fontSize: 'var(--mc-message-font-size, 14px)' }}
      >
        {view === 'plain'
          ? <div className="edit-grow min-w-0 max-w-full" data-replicated-value={draft}>{plainField}</div>
          : split.parts.map((part, i) => {
            const key = `${split.gen}:${i}`
            if (part.kind === 'code') return <CodePartEditor key={key} part={part} index={i} onEdit={editPart} focus={i === split.focus} />
            return split.shown[i] ? <TextPartField key={key} index={i} text={part.text} onEdit={editPart} autoFocus={i === split.focus} render={renderTextField} /> : null
          })}
      </div>
      <div className="flex flex-wrap justify-end items-center gap-2 mt-1 w-full">
        <div className="mr-auto">
          <SegmentedControl<View>
            segments={[
              { key: 'code', label: i18nT('pages.chat.userMessage.code_view') },
              { key: 'plain', label: i18nT('pages.chat.userMessage.plain_text') },
            ]}
            value={view}
            onChange={switchView}
            ariaLabel={i18nT('pages.chat.userMessage.editor_view')}
            layoutId={`edit-view-${switchId}`}
            collapse={false}
          />
        </div>
        {actions}
      </div>
    </>
  )
})

export default EditResendCodeView

function TextPartField({ index, text, onEdit, autoFocus, render }: {
  index: number
  text: string
  onEdit: (index: number, value: string) => void
  autoFocus: boolean
  render: (value: string, onValue: (next: string) => void, ref: RefObject<HTMLTextAreaElement>) => ReactNode
}) {
  const ref = useRef<HTMLTextAreaElement>(null)
  useEffect(() => {
    const ta = ref.current
    if (!autoFocus || !ta) return
    ta.focus()
    ta.selectionStart = ta.selectionEnd = ta.value.length
  }, [autoFocus])
  const onValue = useCallback((value: string) => onEdit(index, value), [onEdit, index])
  return <div className="edit-grow min-w-0 max-w-full" data-replicated-value={text}>{render(text, onValue, ref)}</div>
}

const CodePartEditor = memo(function CodePartEditor({ part, index, onEdit, focus }: {
  part: CodePart
  index: number
  onEdit: (index: number, value: string) => void
  /** Put the caret on line 1 once the editor binds. */
  focus: boolean
}) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const escapedRef = useRef(false)
  const focusedRef = useRef(false)
  const wrap = useCodeBlockWrap(part.lang)

  // The seed is the split's text; later keystrokes stay in the editor and
  // reach the draft through `onChange`.
  const file = useMemo(() => ({
    name: `snippet.${part.lang || 'txt'}`,
    contents: part.original,
    cacheKey: `edit-resend:${part.lang}:${part.original.length}:${contentHash(part.original)}`,
  }), [part.lang, part.original])
  const onChange = useCallback((value: string) => onEdit(index, value), [onEdit, index])
  // The handle arrives when the editor's chunk has loaded; `jumpToLine` holds
  // the request until the editor binds.
  const handleRef = useCallback((handle: PierreEditorHandle | null) => {
    if (!handle || !focus || focusedRef.current) return
    focusedRef.current = true
    handle.jumpToLine(1)
  }, [focus])

  const onKeyDownCapture = (e: KeyboardEvent) => {
    const escaped = escapedRef.current
    if (!MODIFIER_KEYS.has(e.key)) escapedRef.current = e.key === 'Escape' && !e.metaKey && !e.ctrlKey && !e.altKey && !e.shiftKey
    // Esc then Tab: the editor never sees this Tab, so the browser moves focus
    // instead of indenting, and the code is never a keyboard trap.
    if (e.key === 'Tab' && escaped) e.stopPropagation()
  }

  return (
    <div dir="ltr" className="code-block rounded-xl border border-border bg-bg-elevated overflow-hidden" data-testid="edit-code-part">
      <div className="flex items-center gap-1.5 px-3 py-1 border-b border-border">
        <span className="text-muted text-[13px] font-mono">{part.lang || i18nT('components.codeBlock.code_label')}</span>
        <button
          type="button"
          data-testid="edit-code-wrap-toggle"
          className={`p-1 rounded cursor-pointer transition-colors ${HOVER_NONE_ACTION_BTN_CLS} ${
            wrap.isWrapped ? 'text-text bg-bg-hover' : 'text-muted hover:text-text hover:bg-bg-hover'
          }`}
          onClick={wrap.toggle}
          title={wrap.isWrapped ? i18nT('components.codeBlock.unwrap') : i18nT('components.codeBlock.wrap')}
          aria-label={i18nT('components.codeBlock.wrap')}
          aria-pressed={wrap.isWrapped}
        >
          <WrapText size={13} />
        </button>
      </div>
      {/* No hand-off: the editor below holds the unsent edit, which starting a
          turn with the agent could discard. Dismissable, as the code block's
          notice is. */}
      {wrap.saveFailed && (
        <ErrorNotice variant="inline" className="px-3 py-1" message={i18nT('components.codeBlock.wrap_not_saved')} onDismiss={wrap.dismissSaveFailed} />
      )}
      <div
        role="region"
        aria-label={part.lang ? i18nT('components.codeBlock.code_region', { lang: part.lang }) : i18nT('components.codeBlock.code_label')}
        onKeyDownCapture={onKeyDownCapture}
      >
        <PierreEditor ref={handleRef} file={file} langHint={part.lang} options={wrap.isWrapped ? WRAP_OPTIONS : undefined} onChange={onChange} className="max-h-[480px]" />
      </div>
    </div>
  )
})
