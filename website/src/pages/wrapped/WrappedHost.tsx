import { useCallback, useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useQuery } from '@tanstack/react-query'
import { Check, ChevronLeft, ChevronRight, Share, Share2, X } from 'lucide-react'
import pose2 from '../../assets/ghost-poses/pose-2.svg'
import { fetchDashboardConfig } from '../../api/dashboardConfigQuery'
import { OverlayPortal } from '../../components/overlayRoot'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { SHARE_REPO_URL, SHARE_SITES, type ShareSite } from '../chat/share/shareSupport'
import { STAT_IDS, WrappedCard, WrappedSummary, type StatId } from './WrappedCards'
import {
  bannerSeen, CARD_COUNT, markBannerSeen, OPEN_EVENT, openWrapped, wrappedQuery,
  type WrappedData, type WrappedOpen,
} from './wrappedData'

/** Static keys, so the key-reference gate can see each one. */
const STAT_LABEL_KEYS: Record<StatId, string> = {
  hours: 'pages.wrapped.stat_hours',
  solo: 'pages.wrapped.stat_solo',
  model: 'pages.wrapped.stat_model',
  busy: 'pages.wrapped.stat_busy',
}

type Mode = 'one' | 'all'
type Pick = 'summary' | 'card'
interface SheetState { mode: Mode; pick: Pick; card: number }

/** The places the Share menu offers when the device has no share panel. Their
 *  names are proper names, shown as written in every language. */
const SITES = [
  { id: 'x', name: 'X', url: (text: string) => `https://x.com/intent/post?text=${encodeURIComponent(text)}`, paste: true },
  { id: 'linkedin', name: 'LinkedIn', url: (text: string) => `https://www.linkedin.com/feed/?shareActive=true&text=${encodeURIComponent(text)}`, paste: true },
  // Instagram takes posts only from its app or its own composer, so the image
  // is saved and the person picks it there.
  { id: 'instagram', name: 'Instagram', url: () => 'https://www.instagram.com/', paste: false },
] as const

/** The `capabilities.social_share` answer from `/api/dashboard/config`, read the
 *  way "Share as image" reads it. Fails CLOSED: until the config says sharing
 *  is on, no share control is drawn, and X / LinkedIn are offered only when the
 *  policy's site list names them (their links carry text out in the URL).
 *  Instagram's link carries nothing, so it follows the on/off switch alone. */
function useShareGovernance(): { enabled: boolean; sites: readonly ShareSite[] } {
  const { data } = useQuery<{ social_share_enabled?: boolean; social_share_sites?: unknown }>({
    queryKey: ['dashboardConfig'], queryFn: fetchDashboardConfig, staleTime: 30_000,
  })
  const enabled = data?.social_share_enabled === true
  const raw = data?.social_share_sites
  const sites = enabled && Array.isArray(raw) ? SHARE_SITES.filter(s => raw.includes(s)) : []
  return { enabled, sites }
}

async function nodeToBlob(node: HTMLElement): Promise<Blob> {
  const { toBlob } = await import('html-to-image')
  const blob = await toBlob(node, { pixelRatio: 2, cacheBust: true })
  if (!blob) throw new Error('export failed')
  return blob
}

function download(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = name
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 2000)
}

const canCopyImage = () => typeof ClipboardItem !== 'undefined' && Boolean(navigator.clipboard?.write)

/** One mount point for the whole Wrapped flow: the story overlay and the share
 *  sheet, opened from anywhere through `openWrapped()`. */
export default function WrappedHost() {
  const { data } = useQuery(wrappedQuery)
  const share = useShareGovernance()
  const [storyOn, setStoryOn] = useState(false)
  const [sheet, setSheet] = useState<SheetState | null>(null)
  useEffect(() => {
    const onOpen = (e: Event) => {
      const detail = (e as CustomEvent<WrappedOpen>).detail
      if (detail.view === 'story') { markBannerSeen(); setStoryOn(true) }
      else setSheet({ mode: detail.mode, pick: detail.card != null ? 'card' : 'summary', card: detail.card ?? 0 })
    }
    window.addEventListener(OPEN_EVENT, onOpen)
    return () => window.removeEventListener(OPEN_EVENT, onOpen)
  }, [])
  if (!data) return null
  return (
    <OverlayPortal>
      {storyOn && (
        <Story
          d={data}
          onClose={() => setStoryOn(false)}
          onShare={(mode, card) => setSheet({ mode, pick: card != null ? 'card' : 'summary', card: card ?? 0 })}
          sheetOpen={sheet != null}
          shareEnabled={share.enabled}
        />
      )}
      {sheet && share.enabled && <ShareSheet d={data} init={sheet} sites={share.sites} onClose={() => setSheet(null)} />}
    </OverlayPortal>
  )
}

function Story({ d, onClose, onShare, sheetOpen, shareEnabled }: { d: WrappedData; onClose: () => void; onShare: (mode: Mode, card?: number) => void; sheetOpen: boolean; shareEnabled: boolean }) {
  const { t } = useTranslation()
  const [cur, setCur] = useState(0)
  const go = useCallback((n: number) => setCur(c => Math.max(0, Math.min(CARD_COUNT - 1, c + n))), [])
  useEffect(() => {
    if (sheetOpen) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'ArrowRight') go(1)
      else if (e.key === 'ArrowLeft') go(-1)
      else if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [go, onClose, sheetOpen])
  const last = cur === CARD_COUNT - 1
  return (
    <div className="kw-overlay" role="dialog" aria-modal="true" aria-label={t('pages.wrapped.wordmark')}>
      <div className="kw-stage">
        <WrappedCard key={cur} i={cur} d={d} anim />
        {shareEnabled && <button type="button" className={cur === 2 ? 'kw-card-share kw-on-light' : 'kw-card-share'} aria-label={t('pages.wrapped.share_card')} data-testid="wrapped-card-share" onClick={() => onShare('one', cur)}>
          <Share size={16} />
        </button>}
        {cur > 0 && <button type="button" className="kw-nav kw-prev" aria-label={t('pages.wrapped.previous')} onClick={() => go(-1)}><ChevronLeft size={22} /></button>}
        {!last && <button type="button" className="kw-nav kw-next" aria-label={t('pages.wrapped.next')} data-testid="wrapped-next" onClick={() => go(1)}><ChevronRight size={22} /></button>}
        {last && shareEnabled && <button type="button" className="kw-big" data-testid="wrapped-share-all" onClick={() => onShare('all')}>{t('pages.wrapped.share_year', { year: d.year })}</button>}
      </div>
      <button type="button" className="kw-close" aria-label={t('pages.wrapped.close')} data-testid="wrapped-close" onClick={onClose}><X size={18} /></button>
    </div>
  )
}

function ShareSheet({ d, init, sites, onClose }: { d: WrappedData; init: SheetState; sites: readonly ShareSite[]; onClose: () => void }) {
  const { t } = useTranslation()
  const [mode, setMode] = useState<Mode>(init.mode)
  const [pick, setPick] = useState<Pick>(init.pick)
  const [on, setOn] = useState<Record<StatId, boolean>>({ hours: true, solo: true, model: true, busy: true })
  const [busy, setBusy] = useState(false)
  const [menu, setMenu] = useState(false)
  const [toast, setToast] = useState('')
  const exportOne = useRef<HTMLDivElement>(null)
  const exportAll = useRef<HTMLDivElement>(null)
  useEffect(() => { if (!toast) return; const id = setTimeout(() => setToast(''), 2400); return () => clearTimeout(id) }, [toast])
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') { if (menu) setMenu(false); else onClose() } }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [menu, onClose])

  const isSum = pick === 'summary'
  const oneName = isSum ? `kiro-crew-wrapped-${d.year}.png` : `kiro-crew-wrapped-${d.year}-${init.card + 1}.png`
  const allName = (i: number) => `kiro-crew-wrapped-${d.year}-${i + 1}.png`
  const oneBlob = () => nodeToBlob(exportOne.current!.firstElementChild as HTMLElement)
  const allBlobs = () => Promise.all(Array.from(exportAll.current!.children).map(n => nodeToBlob(n as HTMLElement)))
  const shareFiles = async (): Promise<File[]> => mode === 'one'
    ? [new File([await oneBlob()], oneName, { type: 'image/png' })]
    : (await allBlobs()).map((b, i) => new File([b], allName(i), { type: 'image/png' }))

  const run = async (f: () => Promise<string>) => {
    setBusy(true)
    try { setToast(await f()) } catch (e) { setToast(i18nT('pages.wrapped.toast_failed', { reason: e instanceof Error ? e.message : String(e) })) } finally { setBusy(false) }
  }
  const saveAll = async () => {
    const blobs = await allBlobs()
    for (let i = 0; i < blobs.length; i++) {
      download(blobs[i], allName(i))
      // A browser drops back-to-back downloads it has not been asked about.
      await new Promise(r => setTimeout(r, 250))
    }
    return blobs.length
  }
  const copyOne = async () => {
    if (!canCopyImage()) { download(await oneBlob(), oneName); return i18nT('pages.wrapped.toast_copy_unsupported') }
    await navigator.clipboard.write([new ClipboardItem({ 'image/png': oneBlob() })])
    return i18nT('pages.wrapped.toast_copied')
  }
  const onDownload = () => run(async () => { download(await oneBlob(), oneName); return i18nT('pages.wrapped.toast_saved', { name: oneName }) })
  const onCopy = () => run(copyOne)
  const onSaveAll = () => run(async () => { const n = await saveAll(); return i18nT('pages.wrapped.toast_saved_all', { count: n }) })

  // One Share button. Where the device has a share panel (phones, Safari, Edge
  // on Windows) it hands the image files to it, which reaches every app the
  // person has. Safari opens that panel only when share() runs inside the tap,
  // so the files are made ahead of time whenever the choice changes and the tap
  // hands over the ready ones. Elsewhere Share opens a menu of common places.
  const ready = useRef<File[] | null>(null)
  useEffect(() => {
    ready.current = null
    if (!navigator.canShare) return
    let live = true
    const id = setTimeout(() => { shareFiles().then(f => { if (live) ready.current = f }).catch(() => { /* made again on the tap */ }) }, 300)
    return () => { live = false; clearTimeout(id) }
    // shareFiles reads the same three choices listed here.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mode, pick, on])
  const shareText = i18nT('pages.wrapped.share_text', { year: d.year, count: Math.round(d.hours), hours: fmtNumber(Math.round(d.hours)), url: SHARE_REPO_URL })
  const onShare = () => run(async () => {
    const files = ready.current ?? await shareFiles()
    if (navigator.canShare?.({ files })) {
      try {
        await navigator.share({ files, text: shareText })
        return i18nT('pages.wrapped.toast_shared')
      } catch (e) {
        if (e instanceof Error && e.name === 'AbortError') return ''
        throw e
      }
    }
    setMenu(true)
    return ''
  })
  // A web page cannot attach an image to another site's post box, so the image
  // goes onto the clipboard (one image) or to disk (5 cards, or Instagram) first.
  const toSite = (site: (typeof SITES)[number]) => run(async () => {
    setMenu(false)
    let copied = false
    if (site.paste && mode === 'one' && canCopyImage()) {
      await navigator.clipboard.write([new ClipboardItem({ 'image/png': oneBlob() })])
      copied = true
    } else if (mode === 'one') download(await oneBlob(), oneName)
    else await saveAll()
    window.open(site.url(shareText), '_blank', 'noopener')
    const count = mode === 'one' ? 1 : CARD_COUNT
    return copied
      ? i18nT('pages.wrapped.toast_site_paste', { site: site.name })
      : i18nT('pages.wrapped.toast_site_saved', { site: site.name, count })
  })

  const shareBtn = (
    <div className="kw-share-wrap">
      <button type="button" className="kw-act" disabled={busy} aria-haspopup="menu" aria-expanded={menu} data-testid="wrapped-share" onClick={() => (menu ? setMenu(false) : onShare())}>
        <Share2 size={15} className="lucide-inline" />{t('pages.wrapped.share')}
      </button>
      {menu && (
        <div className="kw-menu" role="menu" data-testid="wrapped-share-menu">
          {SITES.filter(site => site.id === 'instagram' || sites.includes(site.id)).map(site => (
            <button key={site.id} type="button" role="menuitem" className="kw-menu-item" data-site={site.id} onClick={() => toSite(site)}>{site.name}</button>
          ))}
          <button type="button" role="menuitem" className="kw-menu-item" onClick={() => { setMenu(false); if (mode === 'one') onCopy(); else onSaveAll() }}>
            {mode === 'one' ? t('pages.wrapped.copy') : t('pages.wrapped.save_all', { count: CARD_COUNT })}
          </button>
        </div>
      )}
    </div>
  )

  return (
    <div className="kw-sheet">
      <div className="kw-dlg" role="dialog" aria-modal="true" aria-label={t('pages.wrapped.sheet_title', { year: d.year })}>
        <div className="kw-dlg-top">
          <h3 className="kw-dlg-title">{t('pages.wrapped.sheet_title', { year: d.year })}</h3>
          <div className="kw-seg">
            <button type="button" className={mode === 'one' ? 'kw-seg-btn kw-on' : 'kw-seg-btn'} aria-pressed={mode === 'one'} onClick={() => { setMode('one'); setMenu(false) }}>{t('pages.wrapped.mode_single')}</button>
            <button type="button" className={mode === 'all' ? 'kw-seg-btn kw-on' : 'kw-seg-btn'} aria-pressed={mode === 'all'} onClick={() => { setMode('all'); setMenu(false) }}>{t('pages.wrapped.mode_all', { count: CARD_COUNT })}</button>
          </div>
          <button type="button" className="kw-x" aria-label={t('pages.wrapped.close')} data-testid="wrapped-sheet-close" onClick={onClose}><X size={16} /></button>
        </div>
        {mode === 'one' ? (
          <div className="kw-body">
            <div className="kw-pv">
              {isSum
                ? <div className="kw-pv-sq"><div className="kw-scale-sq"><WrappedSummary d={d} on={on} /></div></div>
                : <div className="kw-pv-card"><div className="kw-scale-card"><WrappedCard i={init.card} d={d} /></div></div>}
            </div>
            <div className="kw-side">
              <div className="kw-seg">
                <button type="button" data-pick="summary" className={isSum ? 'kw-seg-btn kw-on' : 'kw-seg-btn'} aria-pressed={isSum} onClick={() => setPick('summary')}>{t('pages.wrapped.pick_summary')}</button>
                <button type="button" data-pick="card" className={isSum ? 'kw-seg-btn' : 'kw-seg-btn kw-on'} aria-pressed={!isSum} onClick={() => setPick('card')}>{t('pages.wrapped.pick_card', { n: init.card + 1, total: CARD_COUNT })}</button>
              </div>
              {STAT_IDS.map(id => (
                <button type="button" key={id} data-stat={id} role="checkbox" aria-checked={on[id]} disabled={!isSum} className={on[id] ? 'kw-chk' : 'kw-chk kw-off'} onClick={() => setOn(o => ({ ...o, [id]: !o[id] }))}>
                  <span className="kw-box" />{t(STAT_LABEL_KEYS[id])}
                </button>
              ))}
              <div className="kw-note">{isSum ? t('pages.wrapped.note_summary') : t('pages.wrapped.note_card')}</div>
              <div className="kw-acts kw-acts-end">
                <button type="button" className="kw-act kw-primary" disabled={busy} data-testid="wrapped-download" onClick={onDownload}>{t('pages.wrapped.download')}</button>
                <button type="button" className="kw-act" disabled={busy} data-testid="wrapped-copy" onClick={onCopy}>{t('pages.wrapped.copy')}</button>
                {shareBtn}
              </div>
            </div>
          </div>
        ) : (
          <>
            <div className="kw-strip">
              {Array.from({ length: CARD_COUNT }, (_, i) => (
                <div className="kw-thumb" key={i}><div className="kw-thumb-scale"><WrappedCard i={i} d={d} /></div><span className="kw-nb">{i + 1}</span></div>
              ))}
            </div>
            <div className="kw-note">{t('pages.wrapped.note_all', { count: CARD_COUNT })}</div>
            <div className="kw-acts">
              <button type="button" className="kw-act kw-primary" disabled={busy} data-testid="wrapped-save-all" onClick={onSaveAll}>{t('pages.wrapped.save_all', { count: CARD_COUNT })}</button>
              {shareBtn}
            </div>
          </>
        )}
      </div>
      {/* Full-size copies for the PNG export: the previews above are scaled. */}
      <div className="kw-offscreen" aria-hidden="true">
        <div ref={exportOne}>{isSum ? <WrappedSummary d={d} on={on} /> : <WrappedCard i={init.card} d={d} flat />}</div>
        {mode === 'all' && <div ref={exportAll}>{Array.from({ length: CARD_COUNT }, (_, i) => <WrappedCard key={i} i={i} d={d} flat />)}</div>}
      </div>
      {toast && <div className="kw-toast" role="status"><Check size={16} className="kw-toast-icon" />{toast}</div>}
    </div>
  )
}

/** The one-time banner. It shows until the person opens or closes it. */
export function WrappedBanner() {
  const { t } = useTranslation()
  const { data } = useQuery(wrappedQuery)
  const [hidden, setHidden] = useState(bannerSeen())
  useEffect(() => {
    const hide = () => setHidden(true)
    window.addEventListener(OPEN_EVENT, hide)
    return () => window.removeEventListener(OPEN_EVENT, hide)
  }, [])
  if (hidden || !data || data.turns === 0) return null
  return (
    <OverlayPortal>
      <div className="kw-banner" role="region" aria-label={t('pages.wrapped.wordmark')}>
        <img className="kw-banner-ghost" src={pose2} alt="" />
        <div>
          <div className="kw-banner-title">{t('pages.wrapped.banner_title', { year: data.year })}</div>
          <div className="kw-banner-body">{t('pages.wrapped.banner_body')}</div>
        </div>
        <button type="button" className="kw-banner-open" data-testid="wrapped-open" onClick={() => openWrapped({ view: 'story' })}>{t('pages.wrapped.banner_open')}</button>
        <button type="button" className="kw-banner-x" aria-label={t('pages.wrapped.banner_dismiss')} onClick={() => { markBannerSeen(); setHidden(true) }}><X size={18} /></button>
      </div>
    </OverlayPortal>
  )
}

/** The lasting way back in, at the top of Settings -> Usage. */
export function WrappedUsageCard() {
  const { t } = useTranslation()
  const { data } = useQuery(wrappedQuery)
  const share = useShareGovernance()
  if (!data || data.turns === 0) return null
  return (
    <div className="kw-ucard">
      <img className="kw-ucard-logo" src="/logo.png" alt="" />
      <div>
        <div className="kw-ucard-title">{t('pages.wrapped.usage_title', { year: data.year })}</div>
        <div className="kw-ucard-body">{t('pages.wrapped.usage_body')}</div>
      </div>
      <div className="kw-ucard-acts">
        <button type="button" className="kw-ucard-btn kw-ghost" onClick={() => openWrapped({ view: 'story' })}>{t('pages.wrapped.usage_open')}</button>
        {share.enabled && <button type="button" className="kw-ucard-btn" data-testid="wrapped-usage-share" onClick={() => openWrapped({ view: 'share', mode: 'one' })}>{t('pages.wrapped.share')}</button>}
      </div>
    </div>
  )
}
