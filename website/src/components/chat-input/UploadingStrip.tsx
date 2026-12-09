import { useEffect, useRef } from 'react'
import { AlertTriangle, Loader2 } from 'lucide-react'
import { FileTile, labelTailSplit, TileCornerButton, TileProgressBar, TILE_BOX } from './AttachmentTile'
import { IMG_EXT } from '../../utils/fileTokens'
import { i18nT } from '../../i18n/t'
import { fmtPercent } from '../../i18n/format'
import {
  cancelComposerUpload,
  useComposerUploads,
  useUploadStalled,
  type ComposerUpload,
} from '../../utils/composerSendHolds'

/** One running upload: status, the file name, and a cancel for this file only.
 *  The status span is mounted empty with the chip, so a stall is announced
 *  once when it is written; the percent is not announced on every step. */
function UploadingChip({ upload, onCancel }: { upload: ComposerUpload; onCancel: (button: HTMLButtonElement) => void }) {
  const { controller, name, ratio, loaded, sending } = upload
  const stalled = useUploadStalled(controller, sending, loaded)
  const stalledText = stalled ? i18nT('components.chatInput.upload_stalled') : ''
  const cancelLabel = i18nT('components.chatInput.cancel_uploading_name', { name })
  const tile = useRef<HTMLDivElement>(null)
  /* The chip mounts at the end of the tray row, which on a phone with files
     already staged is off to the right while it holds Send: bring it into
     view once, when it starts. Not on a progress step, and focus stays put. */
  useEffect(() => { revealTile(tile.current) }, [])
  /* A stalled upload is waiting, not working: a still warning glyph, not a spinner. */
  const isImage = IMG_EXT.test(name) || /\.(heic|heif)$/i.test(name)
  const glyphSize = isImage ? 14 : 18
  const glyph = stalled
    ? <AlertTriangle size={glyphSize} aria-hidden="true" className="text-warn-text" />
    : <Loader2 size={glyphSize} aria-hidden="true" className="animate-spin" />
  const status = (
    <span className="tabular-nums" data-testid="composer-upload-progress">
      {!stalled && ratio !== null && fmtPercent(ratio)}
      <span role="status" className="text-warn-text">{stalledText}</span>
    </span>
  )
  const corner = <TileCornerButton label={cancelLabel} onClick={e => { onCancel(e.currentTarget); cancelComposerUpload(controller) }} />
  const progress = stalled ? null : ratio
  /* An image lands as a 64×64 square, so its upload is drawn as that square:
     finishing swaps the content, not the size, and no later tile moves. Same
     IMG_EXT test FilePreviewStrip uses, plus HEIC/HEIF uploads that become JPEG. */
  if (isImage) {
    const split = labelTailSplit(name)
    return (
      <div
        ref={tile}
        role="group"
        data-attach-tile=""
        aria-label={name}
        title={name}
        data-testid="composer-upload-chip"
        className={`${TILE_BOX} w-16 flex flex-col items-center justify-center gap-0.5 px-1 text-[10px] leading-tight text-muted`}
      >
        {glyph}
        <span data-testid="attach-tile-label" className="flex max-w-full min-w-0 font-medium">
          {split ? <>
            <span className="min-w-0 truncate">{split[0]}</span>
            <span data-attach-tile-label-tail="" className="shrink-0 max-w-full overflow-hidden whitespace-pre">{split[1]}</span>
          </> : <span className="truncate">{name}</span>}
        </span>
        <span className="block max-w-full truncate">{status}</span>
        {progress != null && <TileProgressBar progress={progress} />}
        {corner}
      </div>
    )
  }
  return (
    <FileTile
      tileRef={tile}
      name={name}
      label={name}
      aria-label={name}
      title={name}
      data-testid="composer-upload-chip"
      glyph={glyph}
      progress={progress}
      meta={status}
      corner={corner}
    />
  )
}

/** The uploads still on their way for `slot`, one tile per file, at the end
 *  of the attachment tray in the same tile shape as the staged files. It subscribes
 *  here, in the leaf, so a progress step re-renders these chips and not the
 *  composer. */
export function UploadingStrip({ slot, focusAfterLast }: {
  slot?: string | null
  /** Where focus goes when the cancelled chip was the last one. */
  focusAfterLast: () => void
}) {
  const uploads = useComposerUploads(slot)
  /* The cancelled chip unmounts once its request ends, which would drop a
     keyboard user's focus to <body>: it moves to a neighbouring chip's
     cancel first, or to `focusAfterLast` when no chip is left. */
  const onCancel = (button: HTMLButtonElement) => {
    if (document.activeElement !== button) return
    const all = Array.from(button.closest('[data-testid="composer-upload-strip"]')?.querySelectorAll<HTMLButtonElement>('button') ?? [])
    const at = all.indexOf(button)
    const next = all[at + 1] ?? all[at - 1]
    if (next) next.focus()
    else focusAfterLast()
  }
  if (!uploads.length) return null
  /* `contents`: the chips sit in the attachment tray's one row, after the
     staged files, so a finished upload takes the place it already had. */
  return (
    <div data-testid="composer-upload-strip" className="contents">
      {uploads.map(upload => <UploadingChip key={uploadKey(upload.controller)} upload={upload} onCancel={onCancel} />)}
    </div>
  )
}

/** Scroll `el` into view by the least distance on both axes; smooth unless the
 *  user asked for reduced motion. Total where `scrollIntoView` or `matchMedia`
 *  is missing (jsdom). */
function revealTile(el: HTMLElement | null) {
  if (!el || typeof el.scrollIntoView !== 'function') return
  const reduce = typeof window.matchMedia === 'function'
    && window.matchMedia('(prefers-reduced-motion: reduce)')?.matches
  el.scrollIntoView({ block: 'nearest', inline: 'nearest', ...(reduce ? {} : { behavior: 'smooth' }) })
}

/** A stable React key per controller (an object has no string form of its own). */
const keys = new WeakMap<AbortController, string>()
let nextKey = 0
function uploadKey(controller: AbortController): string {
  let key = keys.get(controller)
  if (!key) { key = `upload-${++nextKey}`; keys.set(controller, key) }
  return key
}
