/**
 * A Settings row that edits the instructions part of a model prompt.
 *
 * The text box shows the saved instructions, or the built-in ones while none are
 * saved, so the user always edits real text. Saving stores the text trimmed, and
 * `''` when it is the built-in one or blank, so an unedited setting keeps
 * following the built-in text as it changes. Fill with default text only puts the built-in
 * text in the box; Save commits it like any other edit, and "Saved" confirms a save for a
 * few seconds, or until the next edit if that comes first. "See the full prompt" shows the
 * whole prompt with the text box's instructions in place, the fixed parts included.
 */
import { Check } from 'lucide-react'
import { useEffect, useId, useRef, useState } from 'react'
import { SettingsField } from '../../components/settings'
import { useConfirm } from '../../components/ConfirmDialog'
import { useSidePanelLeaveGuard } from '../../components/SidePanelLayout'
import { Btn } from '../../components/ui'
import { i18nT } from '../../i18n/t'

export interface PromptInstructionsEditorProps {
  label: string
  hint?: string
  /** One visible line under the label, for a rule the reader needs while writing. */
  description?: string
  /** The saved instructions; `''` means the built-in ones. */
  value: string
  /** The built-in instructions. */
  defaultText: string
  /** The whole prompt with `instructions` in place, for the read-only view. */
  buildPreview: (instructions: string) => string
  /** Stores the instructions (`''` restores the built-in ones); settles when the save does. */
  onSave: (value: string) => Promise<unknown>
  maxLength: number
  disabled?: boolean
  /** A save is in flight. */
  busy?: boolean
  /** Backend config key this row writes. */
  configKey?: string
}

/** How long "Saved" stays up after a save, so a visit to the page later does not read
 *  it as a save just made. Matches the explicit-save channel panels in Settings. */
const SAVED_MS = 6000

/** What to store for `text`: trimmed, and `''` when it says nothing the built-in text does not. */
function storedValue(text: string, defaultText: string): string {
  const trimmed = text.trim()
  return !trimmed || trimmed === defaultText.trim() ? '' : trimmed
}

export function PromptInstructionsEditor({
  label, hint, description, value, defaultText, buildPreview, onSave, maxLength, disabled, busy, configKey,
}: PromptInstructionsEditorProps) {
  const controlId = useId()
  const shown = value || defaultText
  // The leave-guard's Discard runs after an await, so it reads the saved text
  // through this ref to use the latest one: a save that settles while the dialog
  // is open publishes a new saved value, and Discard must restore that, not the
  // value captured when the guard opened.
  const shownRef = useRef(shown)
  shownRef.current = shown
  // Read when Discard is pressed, for the same reason: a save still in flight
  // then stores the draft, so there is nothing left to discard.
  const busyRef = useRef(busy)
  busyRef.current = busy
  const [draft, setDraft] = useState(shown)
  const [syncedShown, setSyncedShown] = useState(shown)
  // True once the user changes the box, until a save they started succeeds. A
  // new saved value (another window's save, a refresh) replaces the box only
  // while it is false, so it never overwrites what the user typed. The box is
  // read-only while a save is in flight, so nothing is typed between a save and
  // the saved value it brings.
  const [edited, setEdited] = useState(false)
  const [saved, setSaved] = useState(false)
  const savedTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  useEffect(() => () => clearTimeout(savedTimer.current), [])
  if (shown !== syncedShown) {
    setSyncedShown(shown)
    if (!edited) setDraft(shown)
  }

  const stored = storedValue(draft, defaultText)
  const edit = (text: string) => {
    setDraft(text)
    setEdited(true)
    clearTimeout(savedTimer.current)
    setSaved(false)
  }
  // Ask before a tab switch or navigation drops the draft. The guard must
  // answer at once and the themed dialog cannot, so it refuses while the dialog
  // asks; Discard puts the box back to the saved text and finishes the leave
  // through `proceed` when the layout can replay it, otherwise the person
  // repeats the click. The second argument arms the browser Back guard.
  const { confirm, confirmDialog } = useConfirm()
  const dirty = edited && stored !== value
  useSidePanelLeaveGuard(proceed => {
    if (!dirty) return true
    void confirm({
      title: i18nT('pages.artifactDetailPage.discard_unsaved_changes'),
      confirmLabel: i18nT('pages.artifactDetailPage.discard_changes_button'),
    }).then(discard => {
      if (!discard || busyRef.current) return
      setDraft(shownRef.current)
      setEdited(false)
      proceed?.()
    })
    return false
  }, dirty)
  // A failed save keeps `edited`, so the draft stays the box's until it is saved.
  const save = () => onSave(stored).then(() => {
    setEdited(false)
    clearTimeout(savedTimer.current)
    setSaved(true)
    savedTimer.current = setTimeout(() => setSaved(false), SAVED_MS)
  }, () => {})

  return (
    <SettingsField label={label} hint={hint} description={description} configKey={configKey} controlId={controlId}>
      {confirmDialog}
      <textarea
        id={controlId}
        value={draft}
        onChange={e => edit(e.target.value)}
        maxLength={maxLength}
        aria-label={label}
        disabled={disabled}
        readOnly={busy}
        rows={12}
        spellCheck={false}
        className="w-full rounded border border-border bg-bg px-2 py-1 font-mono text-[12px] text-text focus-visible:border-accent focus:outline-hidden resize-y flex-none"
      />
      <div className="flex items-center gap-2">
        <Btn primary onClick={save} disabled={disabled || stored === value} busy={busy}>
          {i18nT('pages.settings.promptInstructionsEditor.save')}
        </Btn>
        <Btn onClick={() => edit(defaultText)} disabled={disabled || busy || draft === defaultText}>
          {i18nT('pages.settings.promptInstructionsEditor.fill_with_default')}
        </Btn>
        <span role="status" className="text-[12px] text-ok">
          {saved && <><Check className="lucide-inline" /> {i18nT('pages.settings.promptInstructionsEditor.saved')}</>}
        </span>
      </div>
      <details className="text-[12px]">
        <summary className="cursor-pointer text-accent hover:underline w-fit">
          {i18nT('pages.settings.promptInstructionsEditor.see_the_full_prompt')}
        </summary>
        <pre className="mt-2 p-2.5 bg-card rounded-md border border-border max-h-80 overflow-y-auto whitespace-pre-wrap break-words font-mono text-text">
          {buildPreview(stored ? draft : defaultText)}
        </pre>
      </details>
    </SettingsField>
  )
}
