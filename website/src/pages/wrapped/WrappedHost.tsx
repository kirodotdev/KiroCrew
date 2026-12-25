import { useCallback, useEffect, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { useQuery } from '@tanstack/react-query'
import { Check, ChevronLeft, ChevronRight, Share, Share2, X } from 'lucide-react'
import { Btn } from '../../components/ui'
import { fetchDashboardConfig } from '../../api/dashboardConfigQuery'
import { api } from '../../api/client'
import { reportsCredits, type AcpBackendConfig } from '../../api/acpBackend'
import { OverlayPortal } from '../../components/overlayRoot'
import { useDialogFocusTrap } from '../../hooks/useDialogFocusTrap'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import ErrorNotice from '../../components/ErrorNotice'
import { isElectron } from '../../lib/electron'
import { isAndroidWebView, saveBlob } from '../../utils/download'
import { zipStore } from '../../utils/zipStore'
import { buildIntentUrl, copyImageWithText, permittedShareSites, readShareSites, SHARE_REPO_URL, SHARE_SITES } from '../chat/share/shareSupport'
import { STAT_IDS, WrappedCard, WrappedSummary, type StatId } from './WrappedCards'
import { KwBtn } from './kwBtn'
import {
  CARD_COUNT, markBannerSeen, OPEN_EVENT, openWrapped, wrappedQuery,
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
  { id: 'x', name: 'X' },
  { id: 'linkedin', name: 'LinkedIn' },
  { id: 'instagram', name: 'Instagram' },
] as const

/** The answer of the last settled policy read; null before the first one settles. */
type ShareState = 'allowed' | 'denied' | 'failed' | null

/** The live share policy: the governance WebSocket invalidates this query.
 *  A read in flight does not change the answer: the query keeps its last data
 *  while refetching, and `isRefetchError` turns true only once a refetch fails.
 *  `settling` says a read is in flight, so nothing may rely on the answer alone. */
function useSharePolicy() {
  const query = useQuery({
    queryKey: ['dashboardConfig'], queryFn: fetchDashboardConfig, staleTime: 30_000,
  })
  const state: ShareState = query.status === 'error' || query.isRefetchError ? 'failed'
    : query.status === 'success' ? (query.data.social_share_enabled === true ? 'allowed' : 'denied')
      : null
  return {
    state,
    error: state === 'failed' ? query.error : null,
    settling: query.fetchStatus === 'fetching',
    sites: permittedShareSites(query.data?.social_share_sites),
  }
}

/** Whether the hours card names Kiro credits, read once here for every card
 *  the host renders (story, previews, export). `credits` is true or false once
 *  a config read has answered, and null while none has: pending, or failed with
 *  no cached answer. A failed refetch over a cached answer keeps that answer.
 *  It reads only while Wrapped is open, so the host adds no read to shell boot. */
function useCreditsFlag(open: boolean) {
  const query = useQuery<AcpBackendConfig>({ queryKey: ['kirocrewConfig'], queryFn: () => api.kirocrewConfig(), enabled: open })
  const credits = query.data !== undefined ? reportsCredits(query.data) : null
  return {
    credits,
    error: credits === null && query.status === 'error' ? query.error : null,
    retry: () => { void query.refetch() },
  }
}

/** A failed read (the billing config, or a refresh of the year's totals that
 *  left older totals on screen), visible inside Wrapped's own overlay (the
 *  shell's notice sits behind it), with a retry. */
function ReadError({ error, onRetry, onHandoff }: { error: Error | null; onRetry: () => void; onHandoff: () => void }) {
  if (!error) return null
  return (
    <ErrorNotice
      message={error.message}
      askAgent
      onHandoff={onHandoff}
      actions={<Btn onClick={onRetry}>{i18nT('components.startupModules.retry')}</Btn>}
    />
  )
}

function sheetFor(open: Extract<WrappedOpen, { view: 'share' }>): SheetState {
  return { mode: open.mode, pick: open.card != null ? 'card' : 'summary', card: open.card ?? 0 }
}

async function nodeToBlob(node: HTMLElement): Promise<Blob> {
  const { toBlob } = await import('html-to-image')
  const blob = await toBlob(node, { pixelRatio: 2, cacheBust: true })
  if (!blob) throw new Error('export failed')
  return blob
}

/** One mount point for the whole Wrapped flow: the story overlay and the share
 *  sheet, opened from anywhere through `openWrapped()`. *initial* is the open
 *  that mounted it (`LazyWrappedHost` loads it on the first one). */
export default function WrappedHost({ initial }: { initial?: WrappedOpen }) {
  const [storyOn, setStoryOn] = useState(initial?.view === 'story')
  const [sheet, setSheet] = useState<SheetState | null>(() => (initial?.view === 'share' ? sheetFor(initial) : null))
  // The year's totals are read only while Wrapped is open: a closed overlay
  // needs nothing.
  const totalsQuery = useQuery({ ...wrappedQuery, enabled: storyOn || sheet != null })
  const data = totalsQuery.data
  // A failed refresh keeps the cached totals; the overlays say so instead of
  // showing and exporting them as current.
  const totals: ReadState = { error: totalsQuery.isError ? totalsQuery.error : null, retry: () => { void totalsQuery.refetch() } }
  const { state: shareState, error: shareError } = useSharePolicy()
  const shareEnabled = shareState === 'allowed'
  const billing = useCreditsFlag(storyOn || sheet != null)
  // The open that mounted the host is marked seen only now that the story can show.
  useEffect(() => { if (initial?.view === 'story') markBannerSeen() }, [initial])
  useEffect(() => {
    const onOpen = (e: Event) => {
      const detail = (e as CustomEvent<WrappedOpen>).detail
      if (detail.view === 'story') { markBannerSeen(); setStoryOn(true) }
      else setSheet(sheetFor(detail))
    }
    window.addEventListener(OPEN_EVENT, onOpen)
    return () => window.removeEventListener(OPEN_EVENT, onOpen)
  }, [])
  // Sharing withdrawn by policy, or a policy read that failed, closes the sheet
  // for good, so turning it back on does not reopen a sheet nobody asked for.
  // A read still in flight keeps it open with its choices.
  useEffect(() => { if (shareState === 'denied' || shareState === 'failed') setSheet(null) }, [shareState])
  const closeWrapped = () => { setSheet(null); setStoryOn(false) }
  if (!data) return null
  return (
    <OverlayPortal>
      {storyOn && (
        <Story
          d={data}
          billing={billing}
          totals={totals}
          onClose={closeWrapped}
          shareError={shareError}
          onShare={(mode, card) => setSheet({ mode, pick: card != null ? 'card' : 'summary', card: card ?? 0 })}
          sheetOpen={sheet != null && shareEnabled}
          shareEnabled={shareEnabled}
        />
      )}
      {/* A hand-off to the agent navigates to /chat: nothing of Wrapped may stay over it. */}
      {sheet && shareEnabled && <ShareSheet d={data} billing={billing} totals={totals} init={sheet} onClose={() => setSheet(null)} onHandoff={closeWrapped} />}
    </OverlayPortal>
  )
}

type Billing = ReturnType<typeof useCreditsFlag>
type ReadState = { error: Error | null; retry: () => void }

function Story({ d, billing, totals, onClose, onShare, sheetOpen, shareEnabled, shareError }: { d: WrappedData; billing: Billing; totals: ReadState; onClose: () => void; onShare: (mode: Mode, card?: number) => void; sheetOpen: boolean; shareEnabled: boolean; shareError: Error | null }) {
  const { t } = useTranslation()
  const [cur, setCur] = useState(0)
  const go = useCallback((n: number) => setCur(c => Math.max(0, Math.min(CARD_COUNT - 1, c + n))), [])
  const ref = useRef<HTMLDivElement>(null)
  // The share sheet above owns Tab and Escape while it is open.
  useDialogFocusTrap(ref, onClose, { enabled: !sheetOpen })
  // The arrows page the story; every other key but Escape stays in the dialog,
  // so the page's own shortcuts do not fire behind it.
  const onKeyDown = (e: ReactKeyboardEvent) => {
    if (e.key === 'Escape') return
    e.stopPropagation()
    if (e.key === 'ArrowRight') go(1)
    else if (e.key === 'ArrowLeft') go(-1)
  }
  const last = cur === CARD_COUNT - 1
  return (
    // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- `dialog` is a structural role; this onKeyDown is the dialog's keyboard boundary and its arrow paging, and the buttons inside are the operable controls.
    <div ref={ref} className="kw-overlay flex-col overflow-y-auto" role="dialog" aria-modal="true" aria-label={t('pages.wrapped.wordmark')} onKeyDown={onKeyDown}>
      <div className="kw-stage shrink-0">
        <WrappedCard key={cur} i={cur} d={d} credits={billing.credits} anim />
        {shareEnabled && <KwBtn className={cur === 2 ? 'kw-card-share kw-on-light' : 'kw-card-share'} aria-label={t('pages.wrapped.share_card')} data-testid="wrapped-card-share" onClick={() => onShare('one', cur)}>
          <Share size={16} />
        </KwBtn>}
        {cur > 0 && <KwBtn className="kw-nav kw-prev" aria-label={t('pages.wrapped.previous')} onClick={() => go(-1)}><ChevronLeft size={22} /></KwBtn>}
        {!last && <KwBtn className="kw-nav kw-next" aria-label={t('pages.wrapped.next')} data-testid="wrapped-next" onClick={() => go(1)}><ChevronRight size={22} /></KwBtn>}
        {last && shareEnabled && <KwBtn className="kw-big" data-testid="wrapped-share-all" onClick={() => onShare('all')}>{t('pages.wrapped.share_year', { year: d.year })}</KwBtn>}
      </div>
      {shareError && <ErrorNotice message={shareError.message} askAgent onHandoff={onClose} />}
      <ReadError error={billing.error} onRetry={billing.retry} onHandoff={onClose} />
      <ReadError error={totals.error} onRetry={totals.retry} onHandoff={onClose} />
      <KwBtn className="kw-close" aria-label={t('pages.wrapped.close')} data-testid="wrapped-close" onClick={onClose}><X size={18} /></KwBtn>
    </div>
  )
}

class SitesUnavailable extends Error {}

/** The site-list line, or null. Hidden while a read is in flight: its result decides. Held, Share is off, so no step is named. */
function siteListNoticeKey({ sitesFailed, reading, held, menuOpen }: { sitesFailed: boolean; reading: boolean; held: boolean; menuOpen: boolean }): string | null {
  if (!sitesFailed || reading) return null
  if (held) return 'pages.wrapped.share_sites_unavailable_held'
  // On "All 5 cards" a failed read opens no menu (see menuOpen), so there is none to close.
  return menuOpen ? 'pages.wrapped.share_sites_unavailable' : 'pages.wrapped.share_sites_unavailable_all'
}

function ShareSheet({ d, billing, totals, init, onClose, onHandoff }: { d: WrappedData; billing: Billing; totals: ReadState; init: SheetState; onClose: () => void; onHandoff: () => void }) {
  const { t } = useTranslation()
  const [mode, setMode] = useState<Mode>(init.mode)
  const [pick, setPick] = useState<Pick>(init.pick)
  const [on, setOn] = useState<Record<StatId, boolean>>({ hours: true, solo: true, model: true, busy: true })
  const [busy, setBusy] = useState(false)
  const [menu, setMenu] = useState(false)
  const [toast, setToast] = useState('')
  const [error, setError] = useState('')
  // A failed site read is kept apart from `error`: its line depends on whether the menu is open.
  const [sitesFailed, setSitesFailed] = useState(false)
  // Closed by the person; every new read reopens the question, so the next failure shows the line again.
  const [sitesDismissed, setSitesDismissed] = useState(false)
  // A Share or site tap's own read is in flight.
  const [tapReading, setTapReading] = useState(false)
  const [policy, setPolicy] = useState<Awaited<ReturnType<typeof readShareSites>> | null>(null)
  const livePolicy = useSharePolicy()
  const liveSites = livePolicy.sites?.join(',')
  // Read when the sheet opens, on every choice change and when the live policy
  // lists other sites, never inside the Share tap: a network wait there
  // outlasts the tap's user activation.
  useEffect(() => {
    let live = true
    setPolicy(null)
    void readShareSites().then(read => {
      if (!live) return
      setPolicy(read)
      // A failed read shows the line too; one that worked clears it, even when it allows no site.
      setSitesFailed(read.failed)
      setSitesDismissed(false)
    })
    return () => { live = false }
  }, [mode, pick, liveSites])
  const currentPolicy = async () => {
    setTapReading(true)
    let read: Awaited<ReturnType<typeof readShareSites>>
    try { read = await readShareSites() } finally { setTapReading(false) }
    setPolicy(read)
    setSitesDismissed(false)
    if (read.failed) {
      setSitesFailed(true)
      setMenu(true)
      throw new SitesUnavailable()
    }
    // A tap's good read also clears a line the effect's failed reread left.
    setSitesFailed(false)
    return read.sites
  }
  const exportOne = useRef<HTMLDivElement>(null)
  const exportAll = useRef<HTMLDivElement>(null)
  const exportRow = useRef<HTMLDivElement>(null)
  useEffect(() => { if (!toast) return; const id = setTimeout(() => setToast(''), 2400); return () => clearTimeout(id) }, [toast])
  // On "All 5 cards" the menu holds only the sites: both saves are in the row.
  // With no site to list (none allowed, or the read failed) the menu is not open.
  const menuSites = policy && !policy.failed ? SITES.filter(({ id }) => policy.sites.includes(id)) : []
  const menuOpen = menu && !(mode === 'all' && menuSites.length === 0)
  const dlg = useRef<HTMLDivElement>(null)
  const onEscape = useCallback(() => { if (menuOpen) setMenu(false); else onClose() }, [menuOpen, onClose])
  useDialogFocusTrap(dlg, onEscape)
  // Keys stay in the dialog, so the page's own shortcuts do not fire behind it.
  const isolateKeys = (e: ReactKeyboardEvent) => { if (e.key !== 'Escape') e.stopPropagation() }

  const isSum = pick === 'summary'
  const credits = billing.credits
  // An export that carries the hours card waits for the credits answer, so a
  // pending or failed config read never ships a card that silently drops them.
  const held = credits === null && (mode === 'all' || (!isSum && init.card === 1))
  const siteNotice = siteListNoticeKey({ sitesFailed: sitesFailed && !sitesDismissed, reading: policy === null || tapReading, held, menuOpen })
  const oneName = isSum ? `kiro-crew-wrapped-${d.year}.png` : `kiro-crew-wrapped-${d.year}-${init.card + 1}.png`
  const allName = (i: number) => `kiro-crew-wrapped-${d.year}-${i + 1}.png`
  const oneBlob = () => nodeToBlob(exportOne.current!.firstElementChild as HTMLElement)
  const allBlobs = () => Promise.all(Array.from(exportAll.current!.children).map(n => nodeToBlob(n as HTMLElement)))
  const shareFiles = async (): Promise<File[]> => mode === 'one'
    ? [new File([await oneBlob()], oneName, { type: 'image/png' })]
    : (await allBlobs()).map((b, i) => new File([b], allName(i), { type: 'image/png' }))

  const run = async (f: () => Promise<string>) => {
    setBusy(true)
    setError('')
    // Only a site-list read clears the site-list line: Download or Copy leaves it standing.
    setToast('')
    try { setToast(await f()) } catch (e) { if (e instanceof SitesUnavailable) setSitesFailed(true); else setError(i18nT('pages.wrapped.toast_failed', { reason: e instanceof Error ? e.message : String(e) })) } finally { setBusy(false) }
  }
  const rowName = `kiro-crew-wrapped-${d.year}-row.png`
  const zipName = `kiro-crew-wrapped-${d.year}.zip`
  const rowBlob = () => nodeToBlob(exportRow.current!.firstElementChild as HTMLElement)
  const saveRow = async () => {
    await saveBlob(await rowBlob(), rowName)
    return i18nT('pages.wrapped.toast_saved', { name: rowName })
  }
  // The cards leave as ONE zip: a browser asks before a second download, and
  // a Crew opened inside the desktop app gets a Save dialog per download that
  // takes only the first. An Android in-app browser can hand off only a PNG
  // (saveBlob), so it still saves the cards one by one.
  const saveAll = async () => {
    const blobs = await allBlobs()
    if (isAndroidWebView()) {
      for (let i = 0; i < blobs.length; i++) {
        await saveBlob(blobs[i], allName(i))
        await new Promise(r => setTimeout(r, 250))
      }
      return i18nT('pages.wrapped.toast_saved_all', { count: blobs.length })
    }
    const files = await Promise.all(blobs.map(async (b, i) => ({ name: allName(i), bytes: new Uint8Array(await b.arrayBuffer()) })))
    await saveBlob(zipStore(files), zipName)
    return i18nT('pages.wrapped.toast_saved_zip', { count: files.length, name: zipName })
  }
  const shareText = mode === 'all' || (isSum ? on.hours : init.card === 1)
    ? i18nT('pages.wrapped.share_text', { year: d.year, count: Math.round(d.hours), hours: fmtNumber(Math.round(d.hours)), url: SHARE_REPO_URL })
    : i18nT('pages.wrapped.share_text_plain', { year: d.year, url: SHARE_REPO_URL })
  const copyOne = async () => {
    const blob = await oneBlob()
    if (await copyImageWithText(blob, shareText)) return i18nT('pages.wrapped.toast_copied')
    await saveBlob(blob, oneName)
    return i18nT('pages.wrapped.toast_copy_unsupported')
  }
  const onDownload = () => run(async () => { await saveBlob(await oneBlob(), oneName); return i18nT('pages.wrapped.toast_saved', { name: oneName }) })
  const onCopy = () => run(copyOne)
  const onSaveAll = () => run(saveAll)
  const onSaveRow = () => run(saveRow)

  // Prepare files ahead of the tap where the device can share them, so the tap
  // reaches navigator.share with no wait in between (user activation is short).
  // The device panel (`native`) can reach every app, so it needs every share id
  // in the live policy, and no answer while that policy is being re-read (a tap
  // then opens the site menu). The sheet's own read on a choice change must
  // permit them all too, so neither copy can widen it.
  const hasPanel = !!navigator.share && !!navigator.canShare
  const mayShareNatively = !held && hasPanel && livePolicy.state === 'allowed' && !livePolicy.settling
    && SHARE_SITES.every(s => !!livePolicy.sites?.includes(s))
    && !!policy && !policy.failed && SHARE_SITES.every(s => policy.sites.includes(s))
  const [ready, setReady] = useState<File[] | null>(null)
  const [prepFailed, setPrepFailed] = useState(false)
  const [prepTry, setPrepTry] = useState(0)
  useEffect(() => {
    setReady(null)
    if (!mayShareNatively) return
    let current = true
    // A failure keeps Share enabled (it opens the menu) until a retry succeeds.
    const id = setTimeout(() => {
      shareFiles().then(f => { if (current) { setReady(f); setPrepFailed(false) } }).catch((e: unknown) => {
        if (!current) return
        setPrepFailed(true)
        setError(i18nT('pages.wrapped.toast_failed', { reason: e instanceof Error ? e.message : String(e) }))
      })
    }, 300)
    return () => { current = false; clearTimeout(id) }
    // shareFiles reads the same three choices listed here.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mode, pick, on, d, init.card, mayShareNatively, prepTry])
  const onShare = () => {
    if (!mayShareNatively || !ready || !navigator.canShare({ files: ready })) {
      // Files that failed to prepare are tried again while the menu is open.
      if (mayShareNatively && !ready) setPrepTry(n => n + 1)
      void run(async () => { setMenu(true); await currentPolicy(); return '' })
      return
    }
    // No await before this call: it must run inside the tap.
    const shared = navigator.share({ files: ready, text: shareText })
    void run(async () => {
      try {
        await shared
        return i18nT('pages.wrapped.toast_shared')
      } catch (e) {
        if (e instanceof Error && e.name === 'AbortError') return ''
        throw e
      }
    })
  }
  // A web page cannot attach an image to another site's post box, so the image
  // goes onto the clipboard (one image) or to disk (all 5 cards the way "Save
  // all 5" saves them, or Instagram) first.
  // In a browser the tab is reserved inside the tap, since a later window.open
  // is blocked. The desktop shell reserves none: its main process denies a blank
  // target (not same-origin, not http(s), not on its allowlist), so
  // window.open('about:blank') returns null there although no pop-up blocker
  // exists. The shell has no user-activation rule either, so the post box URL
  // is handed to it once known; it opens that in the OS browser and denies the
  // in-app window, so its null is the success shape.
  const toSite = ({ id: site, name }: (typeof SITES)[number]) => {
    setMenu(false)
    const tab = isElectron ? null : window.open('about:blank', '_blank')
    if (!isElectron && !tab) {
      setToast('')
      setError(i18nT('components.relayCrews.refusal_popup_blocked'))
      return
    }
    void run(async () => {
      let copied = false
      try {
        if (mode === 'one') {
          const blob = await oneBlob()
          copied = site !== 'instagram' && await copyImageWithText(blob, shareText)
          if (!copied) await saveBlob(blob, oneName)
        } else await saveAll()
        // Every site, Instagram included, needs its own id in a fresh read.
        const allowed = await currentPolicy()
        if (!allowed.includes(site)) throw new Error(i18nT('components.approvalModePicker.mode_disabled_by_policy'))
      } catch (e) {
        tab?.close()
        throw e
      }
      const url = site === 'instagram' ? 'https://www.instagram.com/' : buildIntentUrl(site, shareText)
      if (tab) {
        tab.opener = null
        tab.location.href = url
      } else window.open(url, '_blank', 'noopener,noreferrer')
      return copied
        ? i18nT('pages.wrapped.toast_site_paste', { site: name })
        : i18nT('pages.wrapped.toast_site_saved', { site: name, count: mode === 'one' ? 1 : CARD_COUNT })
    })
  }

  // No site is allowed: Share has nothing to offer on "All 5 cards", so it is
  // not shown. A failed read keeps it: the tap reads again and shows why it failed.
  const shareBtn = mode === 'all' && policy && !policy.failed && menuSites.length === 0 ? null : (
    <div className="kw-share-wrap">
      <KwBtn className="kw-act" disabled={busy || held || !policy || (mayShareNatively && !ready && !prepFailed)} aria-haspopup="menu" aria-expanded={menuOpen} data-testid="wrapped-share" onClick={() => (menuOpen ? setMenu(false) : onShare())}>
        <Share2 size={15} className="lucide-inline" />{t('pages.wrapped.share')}
      </KwBtn>
      {menuOpen && (
        <div className="kw-menu" role="menu" data-testid="wrapped-share-menu">
          {menuSites.map(site => (
            <KwBtn key={site.id} role="menuitem" disabled={busy || held} className="kw-menu-item" data-site={site.id} onClick={() => toSite(site)}>{site.name}</KwBtn>
          ))}
          {mode === 'one' && (
            <KwBtn role="menuitem" disabled={busy || held} data-testid="wrapped-copy" className="kw-menu-item" onClick={() => { setMenu(false); onCopy() }}>{t('pages.wrapped.copy')}</KwBtn>
          )}
        </div>
      )}
    </div>
  )

  return (
    <div className="kw-sheet">
      {/* eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- `dialog` is a structural role; this onKeyDown only keeps keys from reaching the page's shortcuts, and the buttons inside are the operable controls. */}
      <div ref={dlg} className="kw-dlg" role="dialog" aria-modal="true" aria-label={t('pages.wrapped.sheet_title', { year: d.year })} onKeyDown={isolateKeys}>
        <div className="kw-dlg-top">
          <h3 className="kw-dlg-title">{t('pages.wrapped.sheet_title', { year: d.year })}</h3>
          <div className="kw-seg">
            <KwBtn className={mode === 'one' ? 'kw-seg-btn kw-on' : 'kw-seg-btn'} disabled={busy} aria-pressed={mode === 'one'} onClick={() => { setMode('one'); setMenu(false) }}>{t('pages.wrapped.mode_single')}</KwBtn>
            <KwBtn className={mode === 'all' ? 'kw-seg-btn kw-on' : 'kw-seg-btn'} disabled={busy} aria-pressed={mode === 'all'} onClick={() => { setMode('all'); setMenu(false) }}>{t('pages.wrapped.mode_all', { count: CARD_COUNT })}</KwBtn>
          </div>
          <KwBtn className="kw-x" aria-label={t('pages.wrapped.close')} data-testid="wrapped-sheet-close" onClick={onClose}><X size={16} /></KwBtn>
        </div>
        {mode === 'one' ? (
          <div className="kw-body">
            <div className="kw-pv">
              {isSum
                ? <div className="kw-pv-sq"><div className="kw-scale-sq"><WrappedSummary d={d} on={on} /></div></div>
                : <div className="kw-pv-card"><div className="kw-scale-card"><WrappedCard i={init.card} d={d} credits={credits} /></div></div>}
            </div>
            <div className="kw-side">
              <div className="kw-seg">
                <KwBtn data-pick="summary" className={isSum ? 'kw-seg-btn kw-on' : 'kw-seg-btn'} disabled={busy} aria-pressed={isSum} onClick={() => setPick('summary')}>{t('pages.wrapped.pick_summary')}</KwBtn>
                <KwBtn data-pick="card" className={isSum ? 'kw-seg-btn' : 'kw-seg-btn kw-on'} disabled={busy} aria-pressed={!isSum} onClick={() => setPick('card')}>{t('pages.wrapped.pick_card', { n: init.card + 1, total: CARD_COUNT })}</KwBtn>
              </div>
              {STAT_IDS.map(id => (
                <KwBtn key={id} data-stat={id} role="checkbox" aria-checked={on[id]} disabled={busy || !isSum} className={on[id] ? 'kw-chk' : 'kw-chk kw-off'} onClick={() => setOn(o => ({ ...o, [id]: !o[id] }))}>
                  <span className="kw-box" />{t(STAT_LABEL_KEYS[id])}
                </KwBtn>
              ))}
              <div className="kw-note">{isSum ? t('pages.wrapped.note_summary') : t('pages.wrapped.note_card')}</div>
              <div className="kw-acts kw-acts-end">
                <KwBtn className="kw-act kw-primary" disabled={busy || held} data-testid="wrapped-download" onClick={onDownload}>{t('pages.wrapped.download')}</KwBtn>
                {shareBtn}
              </div>
            </div>
          </div>
        ) : (
          <>
            <div className="kw-strip">
              {Array.from({ length: CARD_COUNT }, (_, i) => (
                <div className="kw-thumb" key={i}><div className="kw-thumb-scale"><WrappedCard i={i} d={d} credits={credits} /></div><span className="kw-nb">{i + 1}</span></div>
              ))}
            </div>
            <div className="kw-acts">
              <KwBtn className="kw-act kw-primary" disabled={busy || held} data-testid="wrapped-save-all" onClick={onSaveAll}>{t('pages.wrapped.save_all', { count: CARD_COUNT })}</KwBtn>
              {shareBtn}
            </div>
            {/* Its own line, outside the row, so the primary save stays the clear first choice. */}
            <div className="kw-acts-more">
              <KwBtn className="kw-text-btn" disabled={busy || held} data-testid="wrapped-save-row" onClick={onSaveRow}>{t('pages.wrapped.save_row')}</KwBtn>
            </div>
          </>
        )}
        <ErrorNotice message={error} askAgent onHandoff={onHandoff} />
        <ErrorNotice message={siteNotice && i18nT(siteNotice)} onDismiss={() => setSitesDismissed(true)} askAgent onHandoff={onHandoff} />
        {held && <ReadError error={billing.error} onRetry={billing.retry} onHandoff={onHandoff} />}
        <ReadError error={totals.error} onRetry={totals.retry} onHandoff={onHandoff} />
      </div>
      {/* Full-size copies for the PNG export: the previews above are scaled. */}
      <div className="kw-offscreen" aria-hidden="true">
        <div ref={exportOne}>{isSum ? <WrappedSummary d={d} on={on} /> : <WrappedCard i={init.card} d={d} credits={credits} flat />}</div>
        {mode === 'all' && <div ref={exportAll}>{Array.from({ length: CARD_COUNT }, (_, i) => <WrappedCard key={i} i={i} d={d} credits={credits} flat />)}</div>}
        {mode === 'all' && <div ref={exportRow}><div className="kw-row" data-testid="wrapped-row">{Array.from({ length: CARD_COUNT }, (_, i) => <WrappedCard key={i} i={i} d={d} credits={credits} />)}</div></div>}
      </div>
      {toast && <div className="kw-toast" role="status"><Check size={16} className="kw-toast-icon" />{toast}</div>}
    </div>
  )
}

/** The lasting way back in, at the top of Settings -> Usage. */
export function WrappedUsageCard() {
  const { t } = useTranslation()
  const { data, error } = useQuery(wrappedQuery)
  const { state: shareState, error: shareError } = useSharePolicy()
  if (error) return <ErrorNotice message={error.message} askAgent />
  if (!data || data.turns === 0) return null
  return (
    <div className="kw-ucard">
      <img className="kw-ucard-logo" src="/logo.png" alt="" />
      <div className="kw-ucard-title">{t('pages.wrapped.usage_title', { year: data.year })}</div>
      <div className="kw-ucard-acts">
        <KwBtn className="kw-ucard-btn kw-ghost" onClick={() => openWrapped({ view: 'story' })}>{t('pages.wrapped.usage_open')}</KwBtn>
        {shareError && <ErrorNotice message={shareError.message} variant="inline" askAgent />}
        {shareState === 'allowed' && <KwBtn className="kw-ucard-btn" data-testid="wrapped-usage-share" onClick={() => openWrapped({ view: 'share', mode: 'one' })}>{t('pages.wrapped.share')}</KwBtn>}
      </div>
    </div>
  )
}
