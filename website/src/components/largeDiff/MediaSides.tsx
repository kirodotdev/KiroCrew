/**
 * The two versions of an image, SVG, PDF, video or audio file side by side, for
 * the `media` view. Each side is the raw bytes the summary's cache entry holds
 * (`/api/file-diff/blob`); a side that does not exist, or is empty, is left out.
 * SVG loads through `<img>`, which runs none of its scripts; a PDF uses the
 * browser's own renderer, as the Files view's PDF preview does. A side that
 * fails to load (its cache entry was evicted, so the read answered 404
 * `diff_expired`, or the browser cannot decode it) says so in its place; the
 * first failure per `diff_id` recomputes the summary, and Try again does too.
 */
import { useContext, useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { FileDiffSummary } from '../../api/fileDiffTypes'
import { fileDiffBlobUrl } from '../../api/fileDiff'
import { Btn } from '../ui'
import ErrorNotice from '../ErrorNotice'
import { DiffRecoveryContext } from './diffRecovery'

type Side = 'old' | 'new'

/**
 * A frame's load event fires for an error answer too, so the frame reads what
 * it loaded: the gateway answers every refusal (`diff_expired` included) as
 * JSON, never a PDF. A document the browser's PDF viewer owns may be
 * unreadable from here; that one loaded.
 */
export function frameLoadedError(frame: HTMLIFrameElement): boolean {
  try {
    return frame.contentDocument?.contentType === 'application/json'
  } catch {
    return false
  }
}

/** One PDF side. Its load and error listeners go on through the element: they
 *  are no user interaction, so they do not belong in JSX handler props. */
function PdfFrame({ url, title, onFail }: { url: string; title: string; onFail: () => void }) {
  const ref = useRef<HTMLIFrameElement>(null)
  const failRef = useRef(onFail)
  useEffect(() => { failRef.current = onFail })
  useEffect(() => {
    const frame = ref.current
    if (!frame) return
    const onLoad = () => { if (frameLoadedError(frame)) failRef.current() }
    const onError = () => failRef.current()
    frame.addEventListener('load', onLoad)
    frame.addEventListener('error', onError)
    return () => {
      frame.removeEventListener('load', onLoad)
      frame.removeEventListener('error', onError)
    }
  }, [])
  return <iframe ref={ref} src={url} title={title} className="h-[70vh] w-full rounded-md border border-border bg-bg-elevated" />
}

function MediaSide({ summary, side, label }: { summary: FileDiffSummary; side: Side; label: string }) {
  const { t } = useTranslation()
  const url = fileDiffBlobUrl(summary.diff_id, side)
  // Held per URL: a recomputed summary names a new `diff_id` and loads again.
  const [failedUrl, setFailedUrl] = useState<string | null>(null)
  const [attempt, setAttempt] = useState(0)
  const recovery = useContext(DiffRecoveryContext)
  // A recovery that finished mounts both sides again; an error that arrives from a side
  // of an earlier generation (a load that was already failing) is ignored.
  const generation = recovery?.generation ?? 0
  const generationRef = useRef(generation)
  useEffect(() => {
    generationRef.current = generation
    setFailedUrl(null)
  }, [generation])
  const fail = () => {
    if (generation !== generationRef.current) return
    setFailedUrl(url)
    void recovery?.recoverOnce()
  }
  const retry = async () => {
    try {
      if (recovery) await recovery.recover()
    } finally {
      setFailedUrl(null)
      setAttempt(a => a + 1)
    }
  }
  let media
  if (failedUrl === url) {
    media = (
      <div data-testid={`media-side-failed-${side}`}>
        {/* No hand-off: the composer and the file panel beside this view may hold unsaved drafts. */}
        <ErrorNotice
          impact="partial"
          message={t('components.largeDiff.media_side_failed')}
          testId={`media-side-failed-notice-${side}`}
          actions={<Btn onClick={() => { void retry() }} data-testid={`media-side-retry-${side}`}>{t('components.largeDiff.retry')}</Btn>}
        />
      </div>
    )
  } else if (summary.kind === 'video') {
    // eslint-disable-next-line jsx-a11y/media-has-caption -- the user's own files carry no caption track
    media = <video key={`${attempt}-${generation}`} src={url} controls preload="metadata" aria-label={label} onError={fail} className="max-h-[calc(60*var(--rest-vh,1vh))] w-full rounded-md border border-border bg-bg-elevated" />
  } else if (summary.kind === 'audio') {
    // eslint-disable-next-line jsx-a11y/media-has-caption -- the user's own files carry no caption track
    media = <audio key={`${attempt}-${generation}`} src={url} controls preload="metadata" aria-label={label} onError={fail} className="w-full" />
  } else if (summary.kind === 'pdf') {
    media = <PdfFrame key={`${attempt}-${generation}`} url={url} title={label} onFail={fail} />
  } else {
    // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- onError is a load event, not a user interaction
    media = <img key={`${attempt}-${generation}`} src={url} alt={label} onError={fail} className="max-h-[calc(60*var(--rest-vh,1vh))] max-w-full object-contain rounded-md border border-border bg-bg-elevated" />
  }
  return (
    <figure className="flex-1 min-w-0 flex flex-col gap-1.5 m-0" data-testid={`media-side-${side}`}>
      <figcaption className="text-[11.5px] font-medium text-muted">{label}</figcaption>
      {media}
    </figure>
  )
}

export default function MediaSides({ summary }: { summary: FileDiffSummary }) {
  const { t } = useTranslation()
  // An empty side has nothing to decode, so only the other side is shown.
  const shown = (side: Side) => summary[side].exists && summary[side].size > 0
  return (
    <div className="flex flex-wrap gap-4 p-3" data-testid="media-sides">
      {shown('old') && <MediaSide summary={summary} side="old" label={t('components.largeDiff.media_before')} />}
      {shown('new') && <MediaSide summary={summary} side="new" label={t('components.largeDiff.media_after')} />}
    </div>
  )
}
