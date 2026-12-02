/**
 * Names a section as a pattern: an example on the board that its agents follow.
 * The name is how an agent asks for it; the description is how it decides when.
 */

import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import Modal from '../Modal'
import { Btn, Input } from '../ui'
import { PATTERN_NAME, patternName, type PatternMode, type SectionPattern } from './canvasModel'

interface Props {
  /** The section's own title, to suggest a name from when it has no pattern yet. */
  title: string
  initial: SectionPattern | undefined
  /** Names other patterns on the board already use. */
  taken: ReadonlySet<string>
  onSave: (p: SectionPattern) => void
  onRemove: () => void
  onClose: () => void
}

export default function PatternDialog({ title, initial, taken, onSave, onRemove, onClose }: Props) {
  const { t } = useTranslation()
  const [name, setName] = useState(initial?.name ?? patternName(title))
  const [description, setDescription] = useState(initial?.description ?? '')
  const [mode, setMode] = useState<PatternMode>(initial?.mode ?? 'follow')
  const clash = taken.has(name)
  const ok = PATTERN_NAME.test(name) && !clash
  const save = () => { if (ok) onSave({ name, description: description.trim(), ...(mode === 'copy' ? { mode } : {}) }) }
  const modes: { value: PatternMode; label: string; hint: string }[] = [
    { value: 'follow', label: t('components.canvasSurface.pattern_mode_follow'), hint: t('components.canvasSurface.pattern_mode_follow_hint') },
    { value: 'copy', label: t('components.canvasSurface.pattern_mode_copy'), hint: t('components.canvasSurface.pattern_mode_copy_hint') },
  ]
  return (
    <Modal open onClose={onClose} title={t('components.canvasSurface.pattern_dialog_title')} maxWidth={440} guardAccidentalDismiss
      footer={(
        <div className="flex items-center gap-2">
          {initial && <Btn danger onClick={onRemove} data-testid="pattern-remove">{t('components.canvasSurface.pattern_remove')}</Btn>}
          <div className="flex-1" />
          <Btn onClick={onClose}>{t('components.canvasSurface.pattern_cancel')}</Btn>
          <Btn primary disabled={!ok} onClick={save} data-testid="pattern-save">{t('components.canvasSurface.pattern_save')}</Btn>
        </div>
      )}>
      <form className="flex flex-col gap-3" onSubmit={e => { e.preventDefault(); save() }}>
        <label className="flex flex-col gap-1 text-sm">
          <span className="font-medium">{t('components.canvasSurface.pattern_name')}</span>
          <Input autoFocus value={name} data-testid="pattern-name" aria-invalid={!ok}
            onChange={e => setName(e.target.value.toLowerCase().replace(/[^a-z0-9-]+/g, '-').slice(0, 40))} />
          <span className={`text-[11px] ${clash ? 'text-danger' : 'text-muted'}`}>
            {clash ? t('components.canvasSurface.pattern_name_taken') : t('components.canvasSurface.pattern_name_hint')}
          </span>
        </label>
        <label className="flex flex-col gap-1 text-sm">
          <span className="font-medium">{t('components.canvasSurface.pattern_description')}</span>
          <textarea aria-label={t('components.canvasSurface.pattern_description')} value={description} rows={3} maxLength={200} data-testid="pattern-description"
            onChange={e => setDescription(e.target.value)}
            className="resize-none rounded-md border border-border bg-bg px-2.5 py-2 text-sm text-text outline-none focus:border-accent" />
          <span className="text-[11px] text-muted">{t('components.canvasSurface.pattern_description_hint')}</span>
        </label>
        <fieldset className="flex flex-col gap-1.5 text-sm">
          <legend className="mb-1 font-medium">{t('components.canvasSurface.pattern_mode')}</legend>
          {modes.map(m => (
            <label key={m.value} aria-label={m.label} className="flex cursor-pointer items-start gap-2 rounded-md border border-border px-2.5 py-2 has-[:checked]:border-accent">
              <input type="radio" name="pattern-mode" aria-label={m.label} value={m.value} checked={mode === m.value} data-testid={`pattern-mode-${m.value}`}
                onChange={() => setMode(m.value)} className="mt-0.5 accent-[var(--accent)]" />
              <span className="flex flex-col">
                <span className="font-medium">{m.label}</span>
                <span className="text-[11px] text-muted">{m.hint}</span>
              </span>
            </label>
          ))}
        </fieldset>
      </form>
    </Modal>
  )
}
