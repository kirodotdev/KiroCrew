/**
 * The right-click item that marks a section as a pattern, and the dialog that names it.
 * A pattern's contents are the shapes inside the section; the board's agents list the
 * board's patterns and follow one when it fits what they are asked to make.
 */

import { useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import type { ExtraMenuItem } from './CanvasContextMenu'
import type { Canvas, Pt, SectionPattern } from './canvasModel'
import PatternDialog from './PatternDialog'
import { sectionAt } from './surface/surfaceModel'

export function usePatternMenu(canvas: Canvas | null, onChange: (next: Canvas) => void) {
  const { t } = useTranslation()
  const [editing, setEditing] = useState<string | null>(null)

  const set = (id: string, pattern: SectionPattern | undefined) => {
    if (!canvas) return
    onChange({
      ...canvas,
      shapes: canvas.shapes.map(s => {
        if (s.id !== id) return s
        const { pattern: _old, ...rest } = s
        return pattern ? { ...rest, pattern } : rest
      }),
    })
    setEditing(null)
  }

  const menuItems = (at: Pt, ids: string[]): ExtraMenuItem[] => {
    const shapes = canvas?.shapes ?? []
    const picked = shapes.find(s => ids.includes(s.id) && s.kind === 'section') ?? sectionAt(shapes, at)
    if (!picked) return []
    return [{
      id: 'canvas-pattern',
      label: picked.pattern ? t('components.canvasSurface.pattern_edit') : t('components.canvasSurface.pattern_make'),
      onSelect: () => setEditing(picked.id),
    }]
  }

  const section = editing ? canvas?.shapes.find(s => s.id === editing) : undefined
  const taken = new Set((canvas?.shapes ?? []).filter(s => s.pattern && s.id !== editing).map(s => s.pattern!.name))
  const dialog: ReactNode = section ? (
    <PatternDialog title={section.text} initial={section.pattern} taken={taken}
      onSave={p => set(section.id, p)} onRemove={() => set(section.id, undefined)} onClose={() => setEditing(null)} />
  ) : null

  return { menuItems, dialog }
}
