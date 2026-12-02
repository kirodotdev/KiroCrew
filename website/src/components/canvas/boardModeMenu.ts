/**
 * The right-click item that switches a board between its modes: Whiteboard, the
 * default, and Diagram, for software diagrams and docs. The mode decides which rules
 * the board's agents draw by; it changes nothing already on the board.
 */

import type { TFunction } from 'i18next'
import type { ExtraMenuItem } from './CanvasContextMenu'
import type { Canvas } from './canvasModel'

export function boardModeMenu(canvas: Canvas | null, onChange: (next: Canvas) => void, t: TFunction): ExtraMenuItem[] {
  if (!canvas) return []
  const diagram = canvas.mode === 'diagram'
  return [{
    id: 'canvas-board-mode',
    label: diagram ? t('components.canvasSurface.mode_to_whiteboard') : t('components.canvasSurface.mode_to_diagram'),
    onSelect: () => {
      const { mode: _old, ...rest } = canvas
      void _old
      onChange(diagram ? rest : { ...rest, mode: 'diagram' })
    },
  }]
}
