/**
 * The right-click items that switch a board between its modes: Whiteboard, the
 * default, for brainstorming and sorting things out; Thinking, a walk-through of
 * figures and docs that grows a section per question; and Diagram, one large
 * system diagram kept up to date in place. The mode decides which rules the board's
 * agents draw by; it changes nothing already on the board.
 */

import type { ExtraMenuItem } from './CanvasContextMenu'
import type { BoardMode, Canvas } from './canvasModel'

const MODES: ReadonlyArray<{ mode: BoardMode; label: string }> = [
  { mode: 'whiteboard', label: 'Use Whiteboard mode' },
  { mode: 'thinking', label: 'Use Thinking mode' },
  { mode: 'diagram', label: 'Use Diagram mode' },
]

export function boardModeMenu(canvas: Canvas | null, onChange: (next: Canvas) => void): ExtraMenuItem[] {
  if (!canvas) return []
  const current = canvas.mode ?? 'whiteboard'
  return MODES.filter(m => m.mode !== current).map(m => ({
    id: `canvas-board-mode-${m.mode}`,
    label: m.label,
    onSelect: () => {
      const { mode: _old, ...rest } = canvas
      void _old
      onChange(m.mode === 'whiteboard' ? rest : { ...rest, mode: m.mode })
    },
  }))
}
