/**
 * What of Wrapped the dashboard's first load carries: the one-time banner, and
 * the host's loader. The story and the share sheet (`WrappedHost`) load on the
 * first `openWrapped()`, which only a click sends.
 */
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useQuery } from '@tanstack/react-query'
import { motion } from 'framer-motion'
import { X } from 'lucide-react'
import pose2 from '../../assets/ghost-poses/pose-2.svg'
import { lazyRetry } from '../../components/lazyRetry'
import { OverlayPortal } from '../../components/overlayRoot'
import { i18nT } from '../../i18n/t'
import { KwBtn } from './kwBtn'
import { bannerSeen, markBannerSeen, OPEN_EVENT, openWrapped, wrappedQuery, type WrappedOpen } from './wrappedData'

// A chunk that fails to load shows one line with Try Again, floating where the
// banner floats, so nothing on the page moves; the rest of the dashboard stays up.
const WrappedHost = lazyRetry(() => import('./WrappedHost'), {
  layout: 'inline',
  title: () => i18nT('pages.wrapped.load_failed'),
  scope: 'wrapped',
})

/** Mounts `WrappedHost` on the first open, handing it that open; from then on
 *  the host hears every later one itself. */
export function LazyWrappedHost() {
  const [initial, setInitial] = useState<WrappedOpen | null>(null)
  const opened = initial !== null
  useEffect(() => {
    if (opened) return
    const onOpen = (e: Event) => {
      // Not marked seen here: the host marks it once it mounts with the story,
      // so a story that fails to load keeps the one-time banner for next time.
      setInitial((e as CustomEvent<WrappedOpen>).detail)
    }
    window.addEventListener(OPEN_EVENT, onOpen)
    return () => window.removeEventListener(OPEN_EVENT, onOpen)
  }, [opened])
  if (!initial) return null
  // The host draws in its own overlay; this frame holds only a failure notice.
  return (
    <OverlayPortal>
      <div className="fixed left-1/2 top-safe-offset-[56px] z-[60] -translate-x-1/2 max-w-[90vw] rounded-md bg-card shadow-lg empty:hidden">
        <WrappedHost initial={initial} />
      </div>
    </OverlayPortal>
  )
}

/** The one-time banner. It shows until the person opens or closes it. `held`:
 *  first run is on the screen or still owed, or this is the small preview frame
 *  inside it, so the banner waits and stays unseen. */
export function WrappedBanner({ held = false }: { held?: boolean }) {
  const { t } = useTranslation()
  const [hidden, setHidden] = useState(bannerSeen())
  // A banner already seen asks for no totals.
  const { data } = useQuery({ ...wrappedQuery, enabled: !hidden && !held })
  useEffect(() => {
    const hide = () => setHidden(true)
    window.addEventListener(OPEN_EVENT, hide)
    return () => window.removeEventListener(OPEN_EVENT, hide)
  }, [])
  if (hidden || held || !data || data.turns === 0) return null
  return (
    <OverlayPortal>
      <motion.div
        className="kw-banner" role="region" aria-label={t('pages.wrapped.wordmark')}
        initial={{ opacity: 0, x: '-50%', y: -10 }} animate={{ opacity: 1, x: '-50%', y: 0 }} transition={{ duration: 0.4, ease: 'easeOut' }}
      >
        <img className="kw-banner-ghost" src={pose2} alt="" />
        <div>
          <div className="kw-banner-title">{t('pages.wrapped.banner_title', { year: data.year })}</div>
          <div className="kw-banner-body">{t('pages.wrapped.banner_body')}</div>
        </div>
        <KwBtn className="kw-banner-open" data-testid="wrapped-open" onClick={() => openWrapped({ view: 'story' })}>{t('pages.wrapped.banner_open')}</KwBtn>
        <KwBtn className="kw-banner-x" aria-label={t('pages.wrapped.banner_dismiss')} onClick={() => { markBannerSeen(); setHidden(true) }}><X size={18} /></KwBtn>
      </motion.div>
    </OverlayPortal>
  )
}
