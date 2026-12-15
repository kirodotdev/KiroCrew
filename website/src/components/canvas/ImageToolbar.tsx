/** The floating toolbar over a selected image: its alt text and delete. */

import { Trash2 } from 'lucide-react'
import { useTranslation } from 'react-i18next'

import type { Shape } from './canvasModel'
import { FLOAT_SHADOW } from './canvasPaint'

interface Props {
  shape: Shape
  onAlt: (alt: string) => void
  /** Leaving the field ends the alt edit: text typed after it is a new undo step. */
  onAltDone: () => void
  onDelete: () => void
}

export default function ImageToolbar({ shape, onAlt, onAltDone, onDelete }: Props) {
  const { t } = useTranslation()
  return (
    <div className="flex items-center gap-1 rounded-2xl bg-bg-elevated px-2 py-1 text-text" data-testid="canvas-image-toolbar" style={{ boxShadow: FLOAT_SHADOW }}>
      <input
        type="text"
        value={shape.alt ?? ''}
        onChange={e => onAlt(e.target.value)}
        onBlur={onAltDone}
        onKeyDown={e => e.stopPropagation()}
        placeholder={t('components.canvas.image_alt_placeholder')}
        aria-label={t('components.canvas.image_alt')}
        data-testid="canvas-image-alt"
        className="w-48 rounded-lg bg-transparent px-2 py-1 text-sm outline-none focus:ring-1 focus:ring-accent"
      />
      <button type="button" aria-label={t('components.canvas.delete')} title={t('components.canvas.delete')} onClick={onDelete} className="rounded-lg p-1.5 text-muted hover:bg-bg-hover hover:text-text">
        <Trash2 size={14} />
      </button>
    </div>
  )
}
