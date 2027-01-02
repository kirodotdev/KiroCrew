import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from 'react'
import SketchDialog, { type SketchBackground } from '../SketchDialog'
import { displayBasename } from '../../utils/pathBasename'
import type { ResizeInfo } from '../../utils/resizeImage'
import { loadAnnotationImage, stagedImageSrc } from './annotationImage'

/** One open of the annotator: which staged image, and what reading it gave. */
type Annotation = { id: number; path: string; background: SketchBackground | null; failed: boolean; loading: boolean }

/** An attached annotation waiting for its copy to land, so the original can go. */
type PendingReplace = {
  original: string
  /** The name the annotated file was handed to the upload with. */
  name: string
  /** What was staged at the moment of the attach: none of these is the copy. */
  before: readonly string[]
  /** An upload was seen running since the attach, so its end means it is over. */
  sawUpload: boolean
}

/** How long the annotator (and the image it holds) outlives its close: past
 *  the dialog's exit animation, which a sooner unmount would cut short. */
const RELEASE_AFTER_CLOSE_MS = 1000

const stem = (name: string) => name.replace(/\.[^./\\]+$/, '')

/** Whether staged `path` is the upload of `name`. The upload may downscale it
 *  and re-encode a PNG still over the byte cap as JPEG (resizeImage.ts), which
 *  keeps the stem and changes the extension. The upload result's resize record
 *  names the file it was handed; a surface that keeps no such record still
 *  has the stem. */
function isUploadOf(path: string, name: string, resizedInfo?: Record<string, ResizeInfo>): boolean {
  return resizedInfo?.[path]?.name === name || stem(displayBasename(path)) === stem(name)
}

/** The composer's "Annotate" on a staged image: read the image the tile
 *  shows, open the Sketch pad on it, and stage the annotated PNG through the
 *  composer's own upload path.
 *
 *  Replacing the original waits for the annotated copy to land in the staged
 *  list: the upload can still fail or be cancelled, and dropping the original
 *  up front would leave the person with neither picture. An upload that ends
 *  with nothing landed keeps the original (the host reports the failure) and
 *  the replace is forgotten. "Attach original too" keeps both.
 *
 *  Offered only where the composer can upload and remove staged files. */
export function useImageAnnotation({ files, resizedInfo, uploading = false, onUploadFiles, removeFile, returnFocusRef }: {
  files: string[]
  /** The upload results' resize records, by staged path. */
  resizedInfo?: Record<string, ResizeInfo>
  /** Whether an upload of this composer is running. */
  uploading?: boolean
  onUploadFiles?: (files: File[]) => void
  /** Drops a staged file the way the tile's ✕ does. */
  removeFile?: (path: string) => void
  returnFocusRef?: RefObject<HTMLElement | null>
}): { onAnnotate?: (path: string) => void; dialog: ReactNode } {
  const [annotation, setAnnotation] = useState<Annotation | null>(null)
  const [open, setOpen] = useState(false)
  const [pending, setPending] = useState<PendingReplace[]>([])
  /** Staged paths already taken as some annotation's copy: one copy replaces one original. */
  const claimed = useRef(new Set<string>())
  const opens = useRef(0)
  /** The pencil that opened the annotator, while focus should go back to it. */
  const trigger = useRef<HTMLElement | null>(null)

  const onAnnotate = useCallback((path: string) => {
    const id = ++opens.current
    // A keyboard user activates the focused pencil; a mouse click in Safari
    // focuses nothing, and focus then goes back to the composer.
    const active = document.activeElement
    trigger.current = active instanceof HTMLElement && active !== document.body ? active : null
    // Open at once on a loading state: reading a large image over a slow link
    // takes seconds, and a click with no answer gets clicked again.
    setAnnotation({ id, path, background: null, failed: false, loading: true })
    setOpen(true)
    const show = (background: SketchBackground | null) => {
      // A later click won: drop this read rather than reopen on a stale image.
      if (id !== opens.current) return
      setAnnotation({ id, path, background, failed: !background, loading: false })
    }
    void loadAnnotationImage(stagedImageSrc(path)).then(show, () => show(null))
  }, [])

  const onInsert = useCallback((inserted: File[], opts?: { keepOriginal: boolean }) => {
    if (!annotation || !onUploadFiles || !inserted.length) return
    onUploadFiles(inserted)
    if (opts?.keepOriginal) return
    // The pencil's tile is about to go: focus goes back to the composer.
    trigger.current = null
    setPending(prev => [...prev, { original: annotation.path, name: inserted[0].name, before: files, sawUpload: false }])
  }, [annotation, onUploadFiles, files])

  useEffect(() => {
    if (!pending.length) return
    const next: PendingReplace[] = []
    const replaced: string[] = []
    for (const p of pending) {
      // The person removed the original themselves (or switched chats): nothing left to replace.
      if (!files.includes(p.original)) continue
      const copy = files.find(f => !p.before.includes(f) && !claimed.current.has(f) && isUploadOf(f, p.name, resizedInfo))
      if (copy) {
        claimed.current.add(copy)
        replaced.push(p.original)
        continue
      }
      // The upload ended and the copy is not here: it failed or was cancelled.
      if (!uploading && p.sawUpload) continue
      next.push(uploading && !p.sawUpload ? { ...p, sawUpload: true } : p)
    }
    if (next.length !== pending.length || next.some((p, i) => p !== pending[i])) setPending(next)
    replaced.forEach(path => removeFile?.(path))
  }, [files, resizedInfo, uploading, pending, removeFile])

  // Let go of the image (a data URL of several MB) once the dialog has closed.
  useEffect(() => {
    if (open || !annotation) return
    const timer = setTimeout(() => setAnnotation(null), RELEASE_AFTER_CLOSE_MS)
    return () => clearTimeout(timer)
  }, [open, annotation])

  /** Where focus goes when the annotator closes: the pencil that opened it
   *  while its tile is still there, else the composer. */
  const focusTarget = useMemo<RefObject<HTMLElement | null>>(() => ({
    get current() {
      const pencil = trigger.current
      return pencil?.isConnected ? pencil : returnFocusRef?.current ?? null
    },
  }), [returnFocusRef])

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
        backgroundLoading={annotation.loading}
        returnFocusRef={focusTarget}
      />
    ),
  }
}
