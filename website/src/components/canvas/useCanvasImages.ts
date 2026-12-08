/**
 * Getting pictures onto the canvas: a drop, a paste or the dock's upload button.
 * Each picture is uploaded first and added as one undoable step once the server has
 * stored it, so a failed upload leaves the board as it was.
 */
import { useCallback, useRef, useState, type ClipboardEvent, type DragEvent, type MutableRefObject } from 'react'

import { carriesFiles } from '../../lib/fileDrag'
import { CANVAS_CLIPBOARD_TYPE, pasteClip, type CanvasClip } from './canvasEditing'
import { DEFAULT_SIZE, newId, type Canvas, type Pt, type Shape } from './canvasModel'
import { checkImage, decodedImageSize, fitImage, imageFilesOf, storedImageSrc, type ImageProblem } from './canvasImages'

/** What the server answers for a stored picture. */
export interface UploadedImage {
  /** The path a canvas document names it by. */
  file: string
  width: number | null
  height: number | null
}

export type UploadImage = (file: File) => Promise<UploadedImage>

/** Offset between pictures added together, in canvas units, so they do not hide one another. */
const STAGGER = 24

interface Options {
  uploadImage: UploadImage | undefined
  readOnly: boolean
  canvasRef: MutableRefObject<Canvas>
  commit: (next: Canvas) => void
  /** The canvas point at the middle of what is on screen. */
  viewCentre: () => Pt
  toWorld: (clientX: number, clientY: number) => Pt
  select: (ids: string[]) => void
}

export function useCanvasImages({ uploadImage, readOnly, canvasRef, commit, viewCentre, toWorld, select }: Options) {
  // A refused file is a hint about the file; a failed upload is an error, kept with the server's message.
  const [note, setNote] = useState<ImageProblem | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  const [busy, setBusy] = useState(0)
  const picker = useRef<HTMLInputElement>(null)
  const enabled = !readOnly && !!uploadImage

  const addImages = useCallback(async (files: File[], at: Pt) => {
    if (!uploadImage) return
    const added: string[] = []
    let n = 0
    for (const file of files) {
      const problem = checkImage(file)
      if (problem) { setNote(problem); continue }
      setBusy(b => b + 1)
      try {
        const stored = await uploadImage(file)
        // The browser's own size first: it applies EXIF rotation, which the server's header read does not.
        const seen = (await decodedImageSize(file)) ?? (stored.width && stored.height ? { w: stored.width, h: stored.height } : null)
        const size = seen ? fitImage(seen.w, seen.h) : DEFAULT_SIZE.image
        const shape: Shape = {
          id: newId(), kind: 'image', text: '', color: 'white', file: stored.file,
          x: Math.round(at.x - size.w / 2 + n * STAGGER), y: Math.round(at.y - size.h / 2 + n * STAGGER), w: size.w, h: size.h,
        }
        n += 1
        commit({ ...canvasRef.current, shapes: [...canvasRef.current.shapes, shape] })
        added.push(shape.id)
        setNote(null)
        setFailed(null)
      } catch (err) {
        setFailed(err instanceof Error ? err.message : String(err))
      } finally {
        setBusy(b => b - 1)
      }
    }
    if (added.length) select(added)
  }, [uploadImage, canvasRef, commit, select])

  /** Store a cross-canvas selection's pictures before committing the whole paste. */
  const transferClip = async (clip: CanvasClip, from: string, at?: Pt) => {
    if (!enabled || !uploadImage) return
    setBusy(b => b + 1)
    try {
      const shapes: Shape[] = []
      for (const shape of clip.shapes) {
        if (shape.kind !== 'image') { shapes.push(shape); continue }
        const src = storedImageSrc(from, shape.file ?? '')
        if (!src) throw new Error(shape.file)
        const response = await fetch(src)
        if (!response.ok) throw new Error(response.statusText || String(response.status))
        const blob = await response.blob()
        const file = new File([blob], shape.file!.slice('assets/'.length), { type: blob.type })
        const stored = await uploadImage(file)
        shapes.push({ ...shape, file: stored.file })
      }
      const pasted = pasteClip(canvasRef.current, { ...clip, shapes }, at)
      commit(pasted.canvas)
      select(pasted.ids)
      setNote(null)
      setFailed(null)
    } catch (err) {
      // No partial paste, and never rewrite the clipboard: a cut can be restored at its source.
      setFailed(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(b => b - 1)
    }
  }

  const onDragOver = (e: DragEvent) => {
    if (enabled && carriesFiles(e.dataTransfer)) e.preventDefault()
  }

  const onDrop = (e: DragEvent) => {
    if (!enabled || !e.dataTransfer.files.length) return
    e.preventDefault()
    const files = Array.from(e.dataTransfer.files)
    const images = imageFilesOf(files)
    if (!images.length) { setNote('type'); return }
    void addImages(images, toWorld(e.clientX, e.clientY))
  }

  /** True when the paste carried pictures and they are on their way in. */
  const onPaste = (e: ClipboardEvent): boolean => {
    if (!enabled || e.clipboardData.types.includes(CANVAS_CLIPBOARD_TYPE)) return false
    const images = imageFilesOf(Array.from(e.clipboardData.files))
    if (!images.length) return false
    e.preventDefault()
    void addImages(images, viewCentre())
    return true
  }

  const onPicked = (files: FileList | null) => {
    if (files?.length) void addImages(Array.from(files), viewCentre())
    if (picker.current) picker.current.value = ''
  }

  return {
    enabled, note, failed, busy, picker,
    dismissNote: () => setNote(null),
    dismissFailed: () => setFailed(null),
    openPicker: () => picker.current?.click(),
    onDragOver, onDrop, onPaste, onPicked, transferClip,
  }
}
