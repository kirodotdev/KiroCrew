import { memo, useId, useRef, useState } from 'react'
import { Download, Maximize2 } from 'lucide-react'

import ErrorNotice from './ErrorNotice'
import { dispatchLightbox } from './markdown/Lightbox'
import { i18nT } from '../i18n/t'
import { fmtBytes } from '../i18n/format'
import { useLanguageGeneration } from '../i18n/useLanguageGeneration'
import { fileTypeLabel } from '../lib/fileTypeIcon'
import { FileGlyphBox } from './chat-input/AttachmentTile'
import { Btn } from './ui'
import { getImageDims, rememberImageDims } from '../utils/imageDims'
export interface FileData {
  filename: string
  description?: string
  size?: number
  content_type?: string
  /** The outbox file's absolute path, as the gateway recorded it. A card with
   *  one opens it in the host's side panel; an older record without it stays a
   *  download card. */
  path?: string
}

const ACTION = 'inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md border border-border text-[12px] leading-[18px] no-underline text-text hover:border-border-strong hover:bg-bg-hover transition-colors shrink-0'

/**
 * The card's header row: [type glyph] [name / type · size / description]
 * [save]. The glyph is chosen per file family, while a long description keeps
 * its own wrapping line instead of disappearing behind the metadata.
 */
function FileHeader({ file, url, saveLink = true }: { file: FileData; url: string; saveLink?: boolean }) {
  const filenameId = useId()
  const saveLabelId = useId()
  const meta = [
    fileTypeLabel(file.filename),
    file.size != null && file.size > 0 ? fmtBytes(file.size) : '',
  ].filter(Boolean)
  const save = <><Download className="lucide-inline" aria-hidden /> <span id={saveLabelId}>{i18nT('components.fileCard.save')}</span></>
  const saveUrl = saveDownloadUrl(url)

  return (
    <div className="grid grid-cols-[40px_1fr_auto] items-center gap-x-3">
      <FileGlyphBox name={file.filename} contentType={file.content_type} testId="file-card-glyph" />
      <span className="flex flex-col min-w-0">
        <span id={filenameId} className="font-medium truncate">{file.filename}</span>
        {meta.length > 0 && (
          <span className="text-muted text-[12px] leading-5 truncate">{meta.join(' · ')}</span>
        )}
        {file.description && (
          <span className="text-muted text-[12px] leading-5 break-words">{file.description}</span>
        )}
      </span>
      {saveLink ? (
        // `relative` + `pointer-events-auto`: on an openable card this link sits
        // above the card-wide Open button and the header lets clicks through.
        <a href={saveUrl} aria-labelledby={`${saveLabelId} ${filenameId}`} download={file.filename} className={`${ACTION} relative pointer-events-auto`}>{save}</a>
      ) : (
        <span className={ACTION}>{save}</span>
      )}
    </div>
  )
}

/**
 * The URL Save points at. `?download=1` makes the server answer
 * `Content-Disposition: attachment`, so a browser that ignores the link's
 * `download` attribute still saves the file instead of opening a viewer for a
 * type it can render inline (a PDF).
 */
function saveDownloadUrl(url: string): string {
  return `${url}?download=1`
}

/**
 * The image under the header, as a button that opens the full-screen image
 * viewer at this image. Enter and Space come from the native button.
 *
 * The `<img>` carries `data-lightbox-image` + `data-lightbox-turn`, so the
 * viewer pages through it together with the reply's markdown images in the
 * same turn (see `dispatchLightbox`), and `data-lightbox-filename`, so the
 * viewer's Download saves under the file's real name rather than one guessed
 * from the alt text.
 *
 * A preview that fails to load is not a control: there is nothing to enlarge,
 * so the button gives way to an inline error and Save stays the way to the file.
 */
function ImagePreview({ file, url }: { file: FileData; url: string }) {
  const imgRef = useRef<HTMLImageElement>(null)
  const [failedUrl, setFailedUrl] = useState<string | null>(null)
  if (failedUrl === url) {
    return (
      <>
        {/* No hand-off: FileCard is store-free and renders in every chat host,
            ChatEmbed included, whose staged files live only in the view the
            hand-off would unmount. Save in the header stays the way to the
            file. */}
        <ErrorNotice variant="inline" message={i18nT('components.markdownRenderer.image_failed_to_load')} testId="file-card-image-error" />
      </>
    )
  }
  return (
    <button
      type="button"
      data-testid="file-card-image-open"
      aria-label={i18nT('components.chatInput.open_preview_of', { name: file.filename })}
      title={i18nT('components.chatInput.open_preview_of', { name: file.filename })}
      className="group/preview relative self-center max-w-full rounded ring-1 ring-transparent hover:ring-border-strong transition-shadow cursor-zoom-in focus-ring-accent"
      onClick={(e) => {
        // A transcript ancestor can bind a fold toggle on click; opening the
        // viewer must not also fold the row.
        e.stopPropagation()
        if (imgRef.current) dispatchLightbox(imgRef.current)
      }}
    >
      {/* onError is a load outcome, not an interaction; the button is the control. */}
      {/* eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions */}
      <img
        ref={imgRef}
        src={url}
        alt={file.description || file.filename}
        data-lightbox-image=""
        data-lightbox-turn=""
        data-lightbox-filename={file.filename}
        onError={() => setFailedUrl(url)}
        className="block max-w-full max-h-[400px] rounded object-contain transition-opacity group-hover/preview:opacity-90"
      />
      <span
        aria-hidden="true"
        className="pointer-events-none absolute top-2 end-2 grid place-items-center size-7 rounded-md bg-black/60 text-white opacity-0 transition-opacity group-hover/preview:opacity-100 group-focus-visible/preview:opacity-100 [@media(hover:none)]:opacity-100"
      >
        <Maximize2 className="lucide-inline" />
      </span>
    </button>
  )
}

const CARD = 'flex flex-col gap-2 bg-card ring-1 ring-inset forced-colors:border ring-border rounded-lg px-4 py-3 text-sm leading-5 animate-scale-in'

/** The card's inline player. It holds its final height from the first paint:
 *  until its metadata arrives a `<video>` is 150px tall whatever the clip, so
 *  the card grew by up to 150px under the reader, again on every mount of its
 *  virtualized row. The width is the card's, so a known aspect ratio is the
 *  whole box: the size learned on an earlier load (the transcript images'
 *  cache), else 16:9 until this load reports the clip's own. */
function VideoPreview({ file, url }: { file: FileData; url: string }) {
  // The url whose metadata this card has seen: the box then takes the clip's
  // own ratio, or its natural size when the metadata carries none (a
  // `video/*` file with no picture). A reused card handed another clip is
  // unsized again without an effect.
  const [sizedUrl, setSizedUrl] = useState<string | null>(null)
  const learned = getImageDims(url)
  return (
    // User-uploaded media: no caption track exists to associate.
    // eslint-disable-next-line jsx-a11y/media-has-caption
    <video
      controls
      preload="metadata"
      className={`w-full max-h-[300px] rounded${learned || sizedUrl === url ? '' : ' aspect-video'}`}
      style={learned ? { aspectRatio: learned.w / learned.h } : undefined}
      src={url}
      aria-label={i18nT('components.fileCard.video', { name: file.filename })}
      onLoadedMetadata={(e) => {
        const el = e.currentTarget
        rememberImageDims(url, el.videoWidth, el.videoHeight)
        setSizedUrl(url)
      }}
    />
  )
}

/**
 * Renders a file embed card: inline audio/video/image below the header, or,
 * for any other file, a card that opens it in the side panel.
 *
 * The open card does what a click on a file-path link in a reply does: it
 * hands the path to the host's `onFileOpen`, so the panel picks the viewer, and
 * shows its own "can't be previewed" page for a type it cannot draw. The card
 * never branches on the type. Save stays a separate link. A host with no side
 * panel (no `onFileOpen`), or a record from before the gateway kept `path`,
 * keeps the whole card as the download link.
 */
export const FileCard = memo(function FileCard({ file, onFileOpen }: { file: FileData; onFileOpen?: (path: string) => void }) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const url = `/api/outbox/${encodeURIComponent(file.filename)}`
  const mime = (file.content_type || '') as string

  if (mime.startsWith('audio/')) {
    return (
      <div className={CARD}>
        <FileHeader file={file} url={url} />
        {/* User-uploaded media: no caption track exists to associate. */}
        {/* eslint-disable-next-line jsx-a11y/media-has-caption */}
        <audio controls preload="metadata" className="w-full h-8" src={url} aria-label={i18nT('components.fileCard.audio', { name: file.filename })} />
      </div>
    )
  }

  if (mime.startsWith('video/')) {
    return (
      <div className={CARD}>
        <FileHeader file={file} url={url} />
        <VideoPreview file={file} url={url} />
      </div>
    )
  }

  if (mime.startsWith('image/') && mime !== 'image/svg+xml') {
    return (
      <div className={CARD}>
        <FileHeader file={file} url={url} />
        <ImagePreview file={file} url={url} />
      </div>
    )
  }

  const path = file.path
  if (onFileOpen && path) {
    const open = i18nT('components.chatInput.open_preview_of', { name: file.filename })
    return (
      <div className={`${CARD} relative hover:ring-accent transition-colors`}>
        {/* The card-wide control is a sibling under the header, not a wrapper:
            Save inside a button would be a control nested in a control. */}
        <Btn
          type="button"
          data-testid="file-card-open"
          aria-label={open}
          title={open}
          onClick={() => onFileOpen(path)}
          className="absolute inset-0 rounded-lg border-0 p-0 hover:bg-transparent transition-none active:scale-100 focus-ring-accent"
        />
        <div className="relative pointer-events-none">
          <FileHeader file={file} url={url} />
        </div>
      </div>
    )
  }

  return (
    <a href={saveDownloadUrl(url)} download={file.filename} className={`${CARD} no-underline text-text hover:ring-accent transition-colors cursor-pointer`}>
      <FileHeader file={file} url={url} saveLink={false} />
    </a>
  )
})
