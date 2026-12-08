/**
 * An image shape in world space: a picture, a missing-address placeholder, or
 * a load error at the same size. The shape's `file` is never touched here, and
 * a changed address retries the picture.
 */
import { ImageOff } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'

import ErrorNotice from '../ErrorNotice'
import type { Shape } from './canvasModel'

/** The last path segment of a stored file path. */
const baseName = (file: string) => file.split('/').pop() || file

export default function CanvasImage({ shape: s, src }: { shape: Shape; src: string | undefined }) {
  const { t } = useTranslation()
  const [failed, setFailed] = useState(false)
  useEffect(() => { setFailed(false) }, [src])
  const box = { position: 'absolute' as const, left: s.x, top: s.y, width: s.w, height: s.h }
  const shown = !!src && !failed
  return (
    <div data-shape-id={s.id} data-testid="canvas-shape" data-kind="image" style={box}>
      {shown ? (
        // onError is a load-failure signal, not user interaction.
        // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions
        <img src={src} alt={s.alt ?? ''} draggable={false} onError={() => setFailed(true)}
          className="h-full w-full select-none rounded-md" style={{ objectFit: 'fill' }} />
      ) : src && failed ? (
        <div className="h-full w-full overflow-hidden rounded-md bg-bg-elevated p-2">
          {/* Text passes through to shape selection/drag; only notice controls
              receive pointers, and data-canvas-ui keeps them out of board gestures.
              Hand-off uses the editable host's navigation guard; the panel is read-only. */}
          <div data-canvas-ui className="pointer-events-none [&_button]:pointer-events-auto [&_a]:pointer-events-auto">
            <ErrorNotice variant="inline" message={`${t('components.canvas.image_load_failed')}\n${src}`} askAgent
              testId="canvas-image-load-error" className="max-w-full flex-wrap" messageClassName="whitespace-pre-wrap" />
          </div>
        </div>
      ) : (
        <div role="img" aria-label={s.alt || baseName(s.file ?? '')} data-testid="canvas-image-missing"
          className="flex h-full w-full flex-col items-center justify-center gap-1 overflow-hidden rounded-md border border-dashed border-border bg-bg-elevated p-2 text-center text-muted">
          <ImageOff size={20} aria-hidden />
          <span className="max-w-full truncate text-xs font-medium text-text">{baseName(s.file ?? '')}</span>
          <span className="text-xs">{t('components.canvas.image_missing')}</span>
        </div>
      )}
    </div>
  )
}
