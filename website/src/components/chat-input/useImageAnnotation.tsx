import { useCallback, useEffect, useRef, useState, type ReactNode, type RefObject } from 'react'
import SketchDialog, { type SketchBackground } from '../SketchDialog'
import { displayBasename } from '../../utils/pathBasename'
import { loadAnnotationImage, stagedImageSrc } from './annotationImage'

/** One open of the annotator: which staged image, and what reading it gave. */
type Annotation = { id: number; path: string; background: SketchBackground | null; failed: boolean }

/** The composer's "Annotate" on a staged image: read the image the tile
 *  shows, open the Sketch pad on it, and stage the annotated PNG through the
 *  composer's own upload path.
 *
 *  Replacing the original waits for the annotated copy to land in the staged
 *  list: the upload can still fail or be cancelled, and dropping the original
 *  up front would leave the person with neither picture. "Attach original
 *  too" keeps both.
 *
 *  Offered only where the composer can upload and remove staged files. */
export function useImageAnnotation({ files, onUploadFiles, removeFile, returnFocusRef }: {
  files: string[]
  onUploadFiles?: (files: File[]) => void
  /** Drops a staged file the way the tile's ✕ does. */
  removeFile?: (path: string) => void
  returnFocusRef?: RefObject<HTMLElement | null>
}): { onAnnotate?: (path: string) => void; dialog: ReactNode } {
  const [annotation, setAnnotation] = useState<Annotation | null>(null)
  const [open, setOpen] = useState(false)
  const [pendingReplace, setPendingReplace] = useState<{ original: string; name: string } | null>(null)
  const opens = useRef(0)

  const onAnnotate = useCallback((path: string) => {
    const id = ++opens.current
    const show = (background: SketchBackground | null) => {
      // A later click won: drop this read rather than reopen on a stale image.
      if (id !== opens.current) return
      setAnnotation({ id, path, background, failed: !background })
      setOpen(true)
    }
    void loadAnnotationImage(stagedImageSrc(path)).then(show, () => show(null))
  }, [])

  const onInsert = useCallback((inserted: File[], opts?: { keepOriginal: boolean }) => {
    if (!annotation || !onUploadFiles || !inserted.length) return
    onUploadFiles(inserted)
    if (!opts?.keepOriginal) setPendingReplace({ original: annotation.path, name: inserted[0].name })
  }, [annotation, onUploadFiles])

  useEffect(() => {
    if (!pendingReplace) return
    // The person removed the original themselves (or switched chats): nothing left to replace.
    if (!files.includes(pendingReplace.original)) {
      setPendingReplace(null)
      return
    }
    if (files.some(p => displayBasename(p) === pendingReplace.name)) {
      removeFile?.(pendingReplace.original)
      setPendingReplace(null)
    }
  }, [files, pendingReplace, removeFile])

  if (!onUploadFiles || !removeFile) return { dialog: null }
  return {
    onAnnotate,
    dialog: annotation && (
      <SketchDialog
        // A fresh pad per open: no state from the previous image carries over.
        key={annotation.id}
        open={open}
        onOpenChange={setOpen}
        onInsert={onInsert}
        background={annotation.background}
        backgroundFailed={annotation.failed}
        returnFocusRef={returnFocusRef}
      />
    ),
  }
}
