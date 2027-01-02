import { useCallback, useEffect, useState, type RefObject } from 'react'
import type { PierreEditorHandle } from '../pierre'
import { codeRowSpans, topVisibleCodeLine, type CodeRowSpan } from '../utils/pierreShadow'
import { clampBlockFraction, elementSourceLines, sourceLineElement, topVisibleSourceBlock, type TopVisibleBlock } from './markdownPanelSourcePos'

/** Frames to wait for the preview to render the block holding the line; past
 *  them the preview stays where it opened. The preview mounts lazily and in
 *  blocks, so this covers a cold load, not just one commit. */
const PREVIEW_ALIGN_MAX_FRAMES = 60

/** Frames to wait for the editor to put the block's first line at its top
 *  (Pierre binds its editor a commit or more after the handle, then aligns over
 *  up to ten frames); past them the editor stays at the block's first line. */
const EDIT_OFFSET_MAX_FRAMES = 60

/** How near the top edge, in pixels, the first line's row must sit to count as aligned. */
const ALIGNED_PX = 1

/** The editor's line at the top of its view, and the built rows' extents from that edge, read before the editor goes. */
interface EditorPlace { line: number; rows: Map<number, CodeRowSpan> }

/** Rendered height of source lines `first`..`last` in the editor, first row's top to last row's bottom; undefined unless both rows are built. */
function linesHeight(rows: Map<number, CodeRowSpan>, first: number, last: number): number | undefined {
  const top = rows.get(first)?.top
  const bottom = rows.get(last)?.bottom
  return top !== undefined && bottom !== undefined && bottom > top ? bottom - top : undefined
}

/**
 * `MarkdownPanel`'s Edit/Preview toggle, keeping the reader's place both ways.
 *
 * Both views map a preview block to its source lines, and soft wrapping breaks
 * any finer match, so the place travels as a block plus how far into it the top
 * edge was, as a share of the block's rendered height in the view being left.
 *
 * Preview -> Edit reads the block at the top of the preview while it is still
 * mounted. Once the editor's handle arrives it opens at the block's first line,
 * aligned to the top of its view, and once that row sits at the top it scrolls
 * down the same share of the rendered height of the block's lines (of the first
 * row alone when the last row is not built).
 *
 * Edit -> Preview reads the editor's top visible line and the extents of the
 * rows Pierre has built before the editor goes. The preview block holding that
 * line is only known once the preview renders it, so the rows are kept to
 * measure that block's lines then. The preview scrolls so the block's top sits
 * that share of its height above the top edge (at the edge when the block's
 * first or last row was not built).
 *
 * Line 1 (the top of the document) needs no move either way, so the view opens as
 * it always has. A place read on one switch is dropped by the next switch, so it
 * never fires on a later, unrelated one.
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
  const [editAt, setEditAt] = useState<TopVisibleBlock | null>(null)
  const [editOffset, setEditOffset] = useState<TopVisibleBlock | null>(null)
  const [previewAt, setPreviewAt] = useState<EditorPlace | null>(null)
  const toggleEditing = useCallback(() => {
    void guardDraft(() => {
      const viewport = fullscreen ? fullscreenBodyRef.current : sidePanelScrollRef.current
      const keepPlace = isMarkdown && !diffMode && viewport
      let block: TopVisibleBlock | undefined
      let place: EditorPlace | undefined
      if (keepPlace && !editing) {
        const root = fullscreen ? fullscreenPreviewRef.current : previewRef.current
        block = root ? topVisibleSourceBlock(root, viewport) : undefined
      } else if (keepPlace) {
        // The editor scrolls in its own box inside the panel's: both can clip it.
        const surface = viewport.querySelector('.pierre-surface')
        const line = surface ? topVisibleCodeLine(surface, viewport, surface) : undefined
        if (surface && line !== undefined) place = { line, rows: codeRowSpans(surface, viewport, surface) }
      }
      setEditAt(!editing && block && block.line > 1 ? block : null)
      setEditOffset(null)
      setPreviewAt(editing && place && place.line > 1 ? place : null)
      setEditing(!editing)
    })
  }, [guardDraft, editing, setEditing, isMarkdown, diffMode, fullscreen, previewRef, fullscreenPreviewRef, sidePanelScrollRef, fullscreenBodyRef])
  useEffect(() => {
    if (!editing || editAt === null || !revealEditor) return
    revealEditor.jumpToLine(editAt.line, undefined, 'top')
    setEditAt(null)
    if (editAt.fraction > 0) setEditOffset(editAt)
  }, [editing, editAt, revealEditor])
  useEffect(() => {
    if (!editing || editOffset === null) return
    let frame = 0
    const step = (framesLeft: number) => {
      frame = requestAnimationFrame(() => {
        const viewport = fullscreen ? fullscreenBodyRef.current : sidePanelScrollRef.current
        const surface = viewport?.querySelector<HTMLElement>('.pierre-surface')
        const rows = surface ? codeRowSpans(surface, surface) : undefined
        const first = rows?.get(editOffset.line)
        if (surface && rows && first && Math.abs(first.top) <= ALIGNED_PX) {
          const height = linesHeight(rows, editOffset.line, editOffset.last) ?? first.bottom - first.top
          surface.scrollTop += editOffset.fraction * height
        } else if (framesLeft > 0) { step(framesLeft - 1); return }
        setEditOffset(null)
      })
    }
    step(EDIT_OFFSET_MAX_FRAMES)
    return () => cancelAnimationFrame(frame)
  }, [editing, editOffset, fullscreen, sidePanelScrollRef, fullscreenBodyRef])
  useEffect(() => {
    if (editing || previewAt === null) return
    let frame = 0
    const step = (framesLeft: number) => {
      frame = requestAnimationFrame(() => {
        const root = fullscreen ? fullscreenPreviewRef.current : previewRef.current
        const viewport = fullscreen ? fullscreenBodyRef.current : sidePanelScrollRef.current
        const el = root && viewport ? sourceLineElement(root, previewAt.line) : undefined
        if (el && root && viewport) {
          const lines = elementSourceLines(el, root)
          // The rows were measured from the editor's top edge, so the first row's top is minus the offset into the block.
          const top = lines ? previewAt.rows.get(lines[0])?.top : undefined
          const height = lines ? linesHeight(previewAt.rows, lines[0], lines[1]) : undefined
          const fraction = top !== undefined && height ? clampBlockFraction(-top / height) : 0
          const rect = el.getBoundingClientRect()
          viewport.scrollTop += rect.top - viewport.getBoundingClientRect().top + fraction * rect.height
        } else if (framesLeft > 0) { step(framesLeft - 1); return }
        setPreviewAt(null)
      })
    }
    step(PREVIEW_ALIGN_MAX_FRAMES)
    return () => cancelAnimationFrame(frame)
  }, [editing, previewAt, fullscreen, previewRef, fullscreenPreviewRef, sidePanelScrollRef, fullscreenBodyRef])
  return toggleEditing
}
