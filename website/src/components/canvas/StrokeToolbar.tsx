/**
 * The floating toolbar over a selected pen stroke: colour, thickness, delete.
 */

import { Trash2 } from 'lucide-react'
import { useTranslation } from 'react-i18next'

import { Btn } from '../ui'
import { CONN_INK, type Stroke, type StrokeWeight } from './canvasModel'
import { FLOAT_SHADOW } from './canvasPaint'
import { STROKE_WIDTH } from './shapeLook'
import SwatchPicker from './SwatchPicker'

const sep = <span className="mx-1 h-5 w-px bg-border" />

export default function StrokeToolbar({ stroke, onChange, onDelete }: {
  stroke: Stroke
  onChange: (patch: Partial<Pick<Stroke, 'color' | 'weight'>>) => void
  onDelete: () => void
}) {
  const { t } = useTranslation()
  const current = stroke.weight ?? 'medium'
  const weights: { weight: StrokeWeight; label: string }[] = [
    { weight: 'thin', label: t('components.canvas.weight_thin') },
    { weight: 'medium', label: t('components.canvas.weight_medium') },
    { weight: 'thick', label: t('components.canvas.weight_thick') },
  ]
  return (
    <div className="flex items-center gap-1 rounded-2xl bg-bg-elevated px-1.5 py-1 text-text" data-testid="canvas-stroke-toolbar" style={{ boxShadow: FLOAT_SHADOW }}>
      <SwatchPicker label={t('components.canvas.colour')} value={stroke.color} fallback={CONN_INK} show="stroke"
        onPick={color => onChange({ color })} onReset={() => onChange({ color: undefined })} />
      {sep}
      <div role="radiogroup" aria-label={t('components.canvas.stroke_weight')} className="flex gap-1">
        {weights.map(w => (
          <Btn key={w.weight} type="button" role="radio" aria-checked={current === w.weight} aria-label={w.label} title={w.label}
            onClick={() => onChange({ weight: w.weight === 'medium' ? undefined : w.weight })}
            className={`h-7 w-7 justify-center rounded-lg border-transparent p-0 transition-colors hover:border-transparent ${current === w.weight ? 'bg-accent text-accent-fg hover:bg-accent' : 'text-text hover:bg-bg-hover'}`}>
            <span className="block w-4 rounded-full bg-current" style={{ height: STROKE_WIDTH[w.weight] }} />
          </Btn>
        ))}
      </div>
      {sep}
      <Btn type="button" aria-label={t('components.canvas.delete_stroke')} title={t('components.canvas.delete')} onClick={onDelete}
        className="rounded-lg border-transparent p-1.5 text-muted hover:border-transparent hover:bg-bg-hover hover:text-text">
        <Trash2 size={14} />
      </Btn>
    </div>
  )
}
