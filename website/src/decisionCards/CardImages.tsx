/**
 * The real pictures a card's question is about, whole and at most 240px tall: one from edge to
 * edge of the card, more side by side. A press opens the dashboard's own picture viewer over the
 * card (`components/markdown/Lightbox`), and the card stands as it was once that closes.
 */
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import ErrorNotice from '../components/ErrorNotice'
import { dispatchLightbox } from '../components/markdown/Lightbox'
import { Btn } from '../components/ui'
import type { CardImage } from '../api/decisionCards'

/** The tallest a picture stands, by how many there are: the whole block stays under 300px. */
const TALLEST = [240, 240, 220, 104] as const
const GROUND = 'bg-[color-mix(in_srgb,var(--text)_7%,transparent)]'

export function CardImages({ images, src, title }: {
  images: readonly CardImage[]
  /** Where a picture is read from, by its file's name. None: this page cannot read the card's chat. */
  src?: (file: string) => string
  /** The card's question: it names a picture that has no words of its own. */
  title: string
}) {
  const one = images.length === 1
  return (
    <div data-testid="decision-card-images" data-image-scope="" className={`shrink-0 flex flex-col gap-1.5 ${one ? '-mx-4' : ''}`}>
      <div className={one ? '' : `grid gap-x-1.5 gap-y-2.5 ${images.length === 3 ? 'grid-cols-3' : 'grid-cols-2'}`}>
        {images.map((image, i) => (
          <figure key={`${image.file}-${i}`} className="m-0 flex flex-col gap-1 min-w-0">
            <Picture image={image} src={src?.(image.file)} name={image.caption || title} tallest={TALLEST[images.length - 1] ?? 104} round={!one} />
            {!one && image.caption && <figcaption className="text-center text-[13px] leading-[1.4] text-text break-words">{image.caption}</figcaption>}
          </figure>
        ))}
      </div>
      {one && images[0].caption && <div className="px-4 text-[13px] text-text break-words">{images[0].caption}</div>}
    </div>
  )
}

function Picture({ image, src, name, tallest, round }: { image: CardImage; src?: string; name: string; tallest: number; round: boolean }) {
  const { t } = useTranslation()
  const [gone, setGone] = useState(false)
  const box = `flex-1 flex items-center justify-center w-full p-0 border-0 overflow-hidden ${GROUND} ${round ? 'rounded-[8px]' : ''}`
  const said = `${box} !px-3 !py-4 text-[13px]`
  if (!src) return <p data-testid="decision-card-image-gone" className={`${said} text-muted text-center`}>{t('decisionCards.picture_elsewhere')}</p>
  if (gone) {
    return (
      <div data-testid="decision-card-image-gone" className={said}>
        {/* No hand-off: the composer draft under the tray is unsaved local state. */}
        <ErrorNotice message={t('decisionCards.picture_unavailable')} variant="inline" impact="partial" />
      </div>
    )
  }
  return (
    <Btn
      type="button"
      aria-label={t('decisionCards.enlarge_picture', { name })}
      className={`${box} ${round ? '' : 'rounded-none'} gap-0 hover:bg-[color-mix(in_srgb,var(--text)_7%,transparent)] transition-none active:scale-100 cursor-zoom-in outline-hidden focus-visible:shadow-[inset_0_0_0_2px_var(--accent)]`}
      onClick={e => { const img = e.currentTarget.querySelector('img'); if (img) dispatchLightbox(img) }}
    >
      {/* Its room stands before it is read, so the card opens at its full height. Never drawn larger than it is. */}
      {/* eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- onError is no press */}
      <img
        src={src}
        alt={name}
        data-lightbox-image=""
        data-lightbox-enlarge=""
        draggable={false}
        onError={() => setGone(true)}
        className="block h-auto select-none"
        style={{ aspectRatio: `${image.width} / ${image.height}`, width: `min(100%, ${image.width}px, ${(tallest * image.width / image.height).toFixed(1)}px)` }}
      />
    </Btn>
  )
}
