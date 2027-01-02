import { useCallback, useEffect, useRef, useState } from 'react'
import { MessageSquarePlus, Send } from 'lucide-react'
import { SendBtn } from './ui'
import ErrorNotice from './ErrorNotice'
import { useSubmitCommentsChord } from './submitCommentsShortcut'
import { offlineProps } from '../utils/offline'
import { i18nT } from '../i18n/t'

/** What a host's send answers. `false` means nothing was sent (refused, or
 *  not attempted), and a non-empty string means refused for that server
 *  reason. Anything else (`true`, nothing) means delivered. A throw or a
 *  rejection counts as `false`. */
export type SubmitVerdict = void | boolean | string

/** Submit-to-chat bar with an optional "Add overall instruction" affordance. The
 *  free-form note is threaded through as the `extraPrompt` arg only when the
 *  toggle is open, and cleared once sent; a collapsed box keeps its text.
 *
 *  A refused send answers HERE, beside the button, not in a page-level notice
 *  that a scrolled artifact puts off screen (unless `hostReportsRefusal`). It
 *  also hands back the instruction the user typed, so a retry does not mean
 *  typing it again.
 *
 *  Its own module so the chat side panel (`ArtifactPanel`) and the standalone
 *  artifact page's comments sidebar render the SAME bar, rather than growing a
 *  second one that drifts. */
export function SubmitBar({ count, submitting, onSubmit, bleed = false, connected = true, connecting = false, stacked = false, hostReportsRefusal = false, shortcut = false, onDraftDirtyChange, discardSignal }: {
  count: number; submitting: boolean
  /** This bar is the one on screen, so the submit chord is its to answer
   *  (`useSubmitCommentsChord`). Off for a bar in a background tab or a
   *  hidden column. */
  shortcut?: boolean
  onSubmit: (extraPrompt?: string) => SubmitVerdict | Promise<SubmitVerdict>
  /** Bleed to the panel edges (non-fullscreen, inside the negative-margin
   *  content wrapper). Fullscreen uses its own padding, so omit it there. */
  bleed?: boolean
  /** Gateway connection flag — disables Submit while offline. */
  connected?: boolean
  /** With `connected` false: the page's first socket is still opening (`useGatewayConnecting()`). */
  connecting?: boolean
  /** Put the label on its own line, above the controls. For narrow hosts (the
   *  340px comments sidebar), where one line cuts the label off before it
   *  names where the comments go. */
  stacked?: boolean
  /** The host already tells the user about a refused send (the chat page's
   *  own send-failure banner), so the bar only hands the instruction back. A
   *  second notice would disagree with the host's and invite a duplicate send. */
  hostReportsRefusal?: boolean
  /** Told whether the bar holds an unsent instruction, so a host that closes
   *  the bar's document can ask first: typed text, with its box shown or
   *  collapsed, or a sent one still waiting for its verdict (a refusal hands
   *  it back). */
  onDraftDirtyChange?: (dirty: boolean) => void
  /** Bump to discard that instruction (the host's discard was confirmed),
   *  including one still waiting for its verdict. The initial value discards
   *  nothing. */
  discardSignal?: number
}) {
  const [extraPrompt, setExtraPrompt] = useState('')
  const [showExtraPrompt, setShowExtraPrompt] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const extraPromptRef = useRef<HTMLTextAreaElement>(null)
  const rootRef = useRef<HTMLDivElement>(null)
  const submitRef = useRef<HTMLButtonElement>(null)
  const chord = useSubmitCommentsChord(shortcut && count > 0, { root: rootRef, submit: submitRef, instruction: extraPromptRef }, connected && !submitting)
  // Instructions sent and not yet answered. A discard bumps the generation,
  // so a verdict that arrives after it neither counts down nor hands back.
  const [notesInFlight, setNotesInFlight] = useState(0)
  const discardGeneration = useRef(0)
  const draftDirty = extraPrompt.trim() !== '' || notesInFlight > 0
  useEffect(() => { onDraftDirtyChange?.(draftDirty) }, [draftDirty, onDraftDirtyChange])
  useEffect(() => () => onDraftDirtyChange?.(false), [onDraftDirtyChange])
  const seenDiscardRef = useRef(discardSignal)
  useEffect(() => {
    if (discardSignal === seenDiscardRef.current) return
    seenDiscardRef.current = discardSignal
    discardGeneration.current += 1
    setNotesInFlight(0)
    setExtraPrompt('')
    setShowExtraPrompt(false)
  }, [discardSignal])
  // A send error belongs to its batch: it clears once nothing is pending, and a
  // verdict that lands after that sets none.
  const countRef = useRef(count)
  useEffect(() => {
    countRef.current = count
    if (count === 0) setError(null)
  }, [count])
  const mounted = useRef(true)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  // Focus the textarea when the toggle reveals it. A handed-back instruction
  // opens without taking the focus, so Enter on Submit still retries.
  const handedBack = useRef(false)
  useEffect(() => {
    if (!showExtraPrompt) return
    if (handedBack.current) handedBack.current = false
    else extraPromptRef.current?.focus()
  }, [showExtraPrompt])
  const submit = useCallback(() => {
    const note = showExtraPrompt ? extraPrompt : undefined
    const generation = discardGeneration.current
    const counted = !!note?.trim()
    if (counted) setNotesInFlight(n => n + 1)
    setError(null)
    // A collapsed box sends nothing, so its text stays for the next submit.
    if (showExtraPrompt) {
      setExtraPrompt('')
      setShowExtraPrompt(false)
    }
    let verdict: SubmitVerdict | Promise<SubmitVerdict>
    try {
      verdict = onSubmit(note)
    } catch {
      verdict = false
    }
    void Promise.resolve(verdict).catch((): SubmitVerdict => false).then(v => {
      if (!mounted.current) return
      const discarded = generation !== discardGeneration.current
      if (counted && !discarded) setNotesInFlight(n => n - 1)
      if (v !== false && typeof v !== 'string') return
      // A server reason is framed, never shown bare: on its own ("slot agent
      // mismatch") it says neither what failed nor that the comments are safe.
      if (!hostReportsRefusal && countRef.current > 0) {
        setError(v
          ? i18nT('components.artifactPanel.couldn_t_send_your_comments_are_still_pending_reason', { error: v })
          : i18nT('components.artifactPanel.couldn_t_send_your_comments_are_still_pending'))
      }
      // Hand the instruction back, unless the user has typed a new one since
      // or the host discarded it.
      if (note && !discarded) {
        handedBack.current = true
        setExtraPrompt(cur => cur || note)
        setShowExtraPrompt(true)
      }
    })
  }, [onSubmit, showExtraPrompt, extraPrompt, hostReportsRefusal])
  // After the hooks: a host that keeps the bar mounted keeps the typed instruction.
  if (count === 0) return null
  const label = (
    <span className={`text-[13px] text-text ${stacked ? 'block break-words' : 'truncate'}`}>
      {i18nT('components.artifactPanel.comments_to_send', { count })}
    </span>
  )
  // Under the label in both layouts. On one line it is a second grid row
  // across the label and the toggle; `w-0 min-w-full` keeps it out of the
  // columns' widths, so the label truncates and the toggle stays on one line
  // exactly as they do without it, in every language.
  const hint = chord.hint
    ? <span className={`truncate text-[11px] leading-[14px] text-muted ${stacked ? 'block' : 'col-span-2 w-0 min-w-full'}`}>{chord.hint}</span>
    : null
  const hintRow = !stacked && !!hint
  const toggle = (
    <button
      type="button"
      aria-label={i18nT('components.artifactPanel.toggle_additional_instruction')}
      title={i18nT('components.artifactPanel.overall_instruction_hint')}
      aria-pressed={showExtraPrompt}
      onClick={() => { handedBack.current = false; setShowExtraPrompt(v => !v) }}
      className={`flex items-center gap-1 px-1.5 py-0.5 rounded-md text-[11px] font-medium border cursor-pointer transition-all shrink-0 ${showExtraPrompt ? 'border-accent text-accent bg-accent-subtle' : 'border-border text-muted hover:text-text hover:border-border-strong'}`}
    ><MessageSquarePlus className="lucide-inline" /> {i18nT('components.artifactPanel.add_instruction')}</button>
  )
  return (
    <div ref={rootRef} className={`border-t border-border bg-chrome px-3 py-2 ${bleed ? '-mb-4 -ml-4' : 'rounded-md border-x border-b'}`}>
      {stacked && label}
      {stacked && hint}
      <div className={`flex items-center justify-between gap-2 ${stacked ? 'mt-1.5' : ''}`}>
        <div className={hintRow ? 'grid grid-cols-[minmax(0,auto)_max-content] items-center gap-x-2 min-w-0' : 'flex items-center gap-2 min-w-0'}>
          {!stacked && label}
          {toggle}
          {hintRow && hint}
        </div>
        {/* `shrink-0`: the label gives way (it truncates); the button keeps its one line. */}
        {/* `aria-disabled` after the offline props: online they report it false, which would hide the busy state. */}
        <SendBtn ref={submitRef} className="shrink-0" onClick={submit} disabled={!connected} busy={submitting} aria-keyshortcuts={chord.ariaKeyshortcuts} {...offlineProps(connected, i18nT('utils.offline.submit_comments'), i18nT('components.artifactPanel.submit'), connecting)} aria-disabled={!connected || submitting}>
          {i18nT('components.artifactPanel.submit')} <Send className="lucide-inline" />
        </SendBtn>
      </div>
      {showExtraPrompt && (
        <textarea
          ref={extraPromptRef}
          aria-label={i18nT('components.artifactPanel.additional_instruction')}
          placeholder={i18nT('components.artifactPanel.optional_overall_feedback_or_an_extra_instructio')}
          value={extraPrompt}
          onChange={e => setExtraPrompt(e.target.value)}
          rows={2}
          className="mt-2 w-full bg-bg-elevated border border-border rounded-md px-2.5 py-1.5 text-text text-[13px] font-body outline-hidden resize-none focus-ring leading-[18px]"
        />
      )}
      {/* Under the instruction box, so the toggle and its text stay together.
          No hand-off: the overall-instruction draft handed back into this bar is not saved anywhere. */}
      {error && (
        <ErrorNotice message={error} variant="inline" onDismiss={() => setError(null)} className="mt-1.5" />
      )}
    </div>
  )
}
