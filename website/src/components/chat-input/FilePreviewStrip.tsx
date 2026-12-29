import { useEffect, type ReactNode } from 'react'
import { Folder, PenLine } from 'lucide-react'
import { InstantTip, useInstantTip } from '../InstantTip'
import { dispatchLightbox } from '../MarkdownRenderer'
import { useScrollEdges } from '../../hooks/useScrollEdges'
import { IMG_EXT, buildFileLabels } from '../../utils/fileTokens'
import type { ResizeInfo } from '../../utils/resizeImage'
import { i18nT } from '../../i18n/t'
import { pathBasename, backslashIsSeparator, displayBasename, shownPath, uploadDisplayName } from '../../utils/pathBasename'
import { FileTile, TileCornerButton, TILE_BOX } from './AttachmentTile'
import { stagedImageSrc } from './annotationImage'

/** A word bar along the bottom edge of a downscaled image tile, overlaid so
 *  the tile stays 64×64 like every other tile in the row. It sits clear of the
 *  number badge (top-left) and the corner ✕ (top-right); where the Annotate
 *  pencil sits on its right end (`clearPencil`), the word keeps clear of that
 *  corner. A long locale's word
 *  ellipsizes inside the 64px; the aria-label and the tooltip carry the full
 *  text. Hover (or focus, or a tap) shows the resize details through the
 *  shared `InstantTip`, portal-rendered so the tray's overflow-x-auto can't
 *  clip it. */
function ResizeBadge({ resize, clearPencil = false }: { resize: ResizeInfo; clearPencil?: boolean }) {
  const { tip, tipHandlers, tipId } = useInstantTip({ openOnTap: true })
  return (
    <>
      <button
        type="button"
        aria-label={i18nT('components.chatInput.resized_to_fit_model_limits_2', { fromW: resize.fromW, fromH: resize.fromH, toW: resize.toW, toH: resize.toH })}
        className={`absolute inset-x-0 bottom-0 z-10 block ${clearPencil ? 'pl-1 pr-4' : 'px-1'} py-px rounded-b-lg bg-black/60 text-white text-[10px] font-semibold leading-tight text-center truncate cursor-default`}
        {...tipHandlers}
      >{i18nT('components.chatInput.resized')}</button>
      <InstantTip tip={tip} tipId={tipId} className="w-max max-w-[calc(100vw-1rem)]">
        <div className="text-text">{i18nT('components.chatInput.resized_to_fit_model_limits')}</div>
        <div className="text-muted">{resize.fromW}×{resize.fromH} → {resize.toW}×{resize.toH}</div>
      </InstantTip>
    </>
  )
}

/** Stable default so an omitted `dirs` prop does not re-run the remeasure
 *  effect on every render (a fresh [] literal changes deps each time). */
const NO_DIRS: string[] = []

/** The composer's attachment tray: staged files, folder references and, via
 *  `trailing`, uploads still on the wire, in ONE row in the order they were
 *  added. Every tile is 64px tall, so the row keeps its height while chips come
 *  and go.
 *
 *  Every tile is a `role="group"` named by its FULL path (`title` on hover,
 *  `aria-label` for assistive technology); its visible text is the short label
 *  from `buildFileLabels`, basename-first and widened by parent segments only
 *  until unique among the staged tiles, so two same-basename files stay
 *  tellable apart for every user. Per-tile controls carry bare verbs
 *  ("Remove"), announced inside their own file's group.
 */
export function FilePreviewStrip({ files, dirs = NO_DIRS, resizedInfo, onRemove, onAnnotate, onRemoveDir, rootRef, trailing }: {
  files: string[]
  dirs?: string[]
  resizedInfo?: Record<string, ResizeInfo>
  onRemove?: (path: string) => void
  /** Offered on image tiles only: open the image to draw on it. A host that
   *  does not pass it shows no Annotate control. */
  onAnnotate?: (path: string) => void
  onRemoveDir?: (path: string) => void
  rootRef?: (node: HTMLDivElement | null) => void
  /** Tiles rendered after the staged ones (uploads in flight). */
  trailing?: ReactNode
}) {
  const [attachScroller, edges, remeasure, attachContent] = useScrollEdges<HTMLDivElement>()
  // Tiles come and go while the scroller keeps its own box, so no observer of
  // the scroller fires: remeasure when the staged list changes, and observe the
  // content row so an upload tile arriving or leaving does the same.
  useEffect(() => { remeasure() }, [files, dirs, remeasure])
  // `\` is a separator only in a Windows-shaped path; on POSIX it is a legal
  // file-name character, so it is converted only where it splits.
  const normFile = (p: string) => (backslashIsSeparator(p) ? p.replace(/\\/g, '/') : p)
  const fileLabels = buildFileLabels(files.map(normFile))
  const labelOf = (p: string) => fileLabels.get(normFile(p)) || pathBasename(p)
  // An image tile shows a caption only when its name collides with another
  // staged file; a lone pasted screenshot stays caption-free.
  const isWidened = (p: string) => labelOf(p) !== displayBasename(p)
  const imgs = files.filter(p => IMG_EXT.test(p))
  // The number marks which image is "image 2" only when there is more than one.
  const imgIndex = new Map(imgs.map((p, i) => [p, i + 1]))
  const normDir = (d: string) => d.replace(/\\/g, '/').replace(/\/+$/, '')
  const dirLabels = buildFileLabels(dirs.map(normDir))
  if (!files.length && !dirs.length && !trailing) return null
  const removeLabel = i18nT('components.chatInput.remove')
  const annotateLabel = i18nT('components.chatInput.annotate')
  return (
    // The wrapper anchors the edge cues: children of the scroller itself would
    // travel with the scrolled content.
    <div className="relative" ref={rootRef}>
      {/* scroll-px-6 matches the w-6 edge cues: a control scrolled into view
          (a tile's cancel reached by Tab or scrollIntoView) stops clear of
          the cue instead of under its fade. */}
      <div ref={attachScroller} data-testid="preview-strip" className="px-4 pt-3 pb-2 border-t border-border bg-chrome/50 overflow-x-auto scroll-px-6" data-image-scope="">
      <div ref={attachContent} className="flex w-max gap-2.5 pr-1.5 items-start">
      {files.map(path => {
        const shown = shownPath(path, labelOf(path))
        if (!IMG_EXT.test(path)) {
          return (
            <FileTile
              key={path}
              name={displayBasename(path)}
              label={labelOf(path)}
              aria-label={shown}
              title={shown}
              corner={onRemove && <TileCornerButton label={removeLabel} onClick={() => onRemove(path)} />}
            />
          )
        }
        const src = stagedImageSrc(path)
        const resize = resizedInfo?.[path]
        return (
          <div key={path} role="group" data-attach-tile="" aria-label={shown} className="shrink-0 flex flex-col items-start gap-0.5" title={shown}>
            <div className={`${TILE_BOX} w-16`}>
            {imgs.length > 1 && (
              <span className="absolute top-1 left-1 z-10 grid place-items-center size-4 rounded bg-black/60 text-white text-[10px] font-semibold tabular-nums">{imgIndex.get(path)}</span>
            )}
            <button
              type="button"
              aria-label={i18nT('components.chatInput.open_preview_of', { name: uploadDisplayName(path) === null ? pathBasename(path) : labelOf(path) })}
              className="block size-full cursor-pointer rounded-lg overflow-hidden"
              onClick={(e) => { const img = e.currentTarget.querySelector('img'); if (img) dispatchLightbox(img) }}
            >
              {/* Fixed 64×64, center-cropped: the full image is one click away
                  in the lightbox, so the tile only has to be identifiable.
                  onLoad refreshes the scroll cue once the bytes arrive. */}
              {/* eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions */}
              <img src={src} alt={shown} className="size-full object-cover bg-bg-hover hover:opacity-80 transition-opacity"
                data-lightbox-image=""
                onLoad={remeasure} />
            </button>
            {/* The tile's ring, drawn over the picture: a light image otherwise
                covers the inset ring and its edge reads larger than the cards. */}
            <span aria-hidden="true" className="pointer-events-none absolute inset-0 rounded-lg ring-1 ring-inset ring-border" />
            {resize && <ResizeBadge resize={resize} clearPencil={!!onAnnotate} />}
            {onRemove && <TileCornerButton label={removeLabel} onClick={() => onRemove(path)} />}
            {onAnnotate && <TileCornerButton label={annotateLabel} icon={PenLine} corner="bottom" onClick={() => onAnnotate(path)} />}
            </div>
            {isWidened(path) && (
              <span className="w-16 text-[10px] leading-tight text-muted truncate" title={shown}>{labelOf(path)}</span>
            )}
          </div>
        )
      })}
      {/* Folder references: a path handed to the agent, not an upload, so no
          thumbnail is fetched. */}
      {dirs.map(path => (
        <FileTile
          key={path}
          data-dir-chip=""
          name={path}
          label={(dirLabels.get(normDir(path)) || path) + '/'}
          aria-label={path}
          title={path}
          meta={i18nT('components.filePickerMenu.folder')}
          glyph={<Folder size={18} aria-hidden="true" />}
          corner={onRemoveDir && <TileCornerButton label={i18nT('components.filePickerMenu.remove_folder')} onClick={() => onRemoveDir(path)} />}
        />
      ))}
      {trailing}
      </div>
      </div>
      {edges.left && (
        <div aria-hidden="true" data-testid="preview-strip-cue-left" className="pointer-events-none absolute left-0 top-px bottom-0 w-6 z-20 bg-gradient-to-r from-bg-elevated to-transparent" />
      )}
      {edges.right && (
        <div aria-hidden="true" data-testid="preview-strip-cue-right" className="pointer-events-none absolute right-0 top-px bottom-0 w-6 z-20 bg-gradient-to-l from-bg-elevated to-transparent" />
      )}
    </div>
  )
}
