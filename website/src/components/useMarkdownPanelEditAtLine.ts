import { useCallback, useEffect, useState, type RefObject } from 'react'
import type { PierreEditorHandle } from '../pierre'
import { topVisibleSourceLine } from './markdownPanelSourcePos'

/**
 * `MarkdownPanel`'s Edit/Preview toggle, keeping the reader's place.
 *
 * Preview -> Edit opens the editor at the block the reader was looking at, not at
 * line 1: the line is read from the preview while it is still mounted, and handed
 * to the editor, aligned to the top of its view, once its handle arrives. Line 1
 * (the top of the document) needs no jump, so the editor opens as it always has.
 */
export function useMarkdownPanelEditAtLine({ editing, setEditing, guardDraft, isMarkdown, diffMode, fullscreen, previewRef, fullscreenPreviewRef, sidePanelScrollRef, fullscreenBodyRef, revealEditor }: {
  editing: boolean
  setEditing: (editing: boolean) => void
  guardDraft: (proceed: () => void) => Promise<void>
  isMarkdown: boolean
  diffMode: boolean
  fullscreen: boolean
  previewRef: RefObject<HTMLDivElement>
  fullscreenPreviewRef: RefObject<HTMLDivElement>
  sidePanelScrollRef: RefObject<HTMLDivElement>
  fullscreenBodyRef: RefObject<HTMLDivElement>
  revealEditor: PierreEditorHandle | null
}): () => void {
  const [editAtLine, setEditAtLine] = useState<number | null>(null)
  const toggleEditing = useCallback(() => {
    void guardDraft(() => {
      if (!editing && isMarkdown && !diffMode) {
        const root = fullscreen ? fullscreenPreviewRef.current : previewRef.current
        const viewport = fullscreen ? fullscreenBodyRef.current : sidePanelScrollRef.current
        const line = root && viewport ? topVisibleSourceLine(root, viewport) : undefined
        setEditAtLine(line !== undefined && line > 1 ? line : null)
      } else {
        // A line read on an earlier switch whose editor never attached must not
        // fire on a later, unrelated entry into the editor.
        setEditAtLine(null)
      }
      setEditing(!editing)
    })
  }, [guardDraft, editing, setEditing, isMarkdown, diffMode, fullscreen, previewRef, fullscreenPreviewRef, sidePanelScrollRef, fullscreenBodyRef])
  useEffect(() => {
    if (!editing || editAtLine === null || !revealEditor) return
    revealEditor.jumpToLine(editAtLine, undefined, 'top')
    setEditAtLine(null)
  }, [editing, editAtLine, revealEditor])
  return toggleEditing
}
