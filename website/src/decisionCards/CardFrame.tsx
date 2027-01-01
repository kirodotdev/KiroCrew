/**
 * What a Bot drew on its decision card, in a locked frame.
 *
 * SECURITY. The frame is the one chat widgets and Dashboard pages use (`buildSrcdoc`, the
 * gateway's sandbox-doc address): its own opaque origin, no form, no popup, no move of the
 * dashboard. Its policy admits only the dashboard's own scripts, by a nonce made for this one
 * document, and `data:` images, so no script of the page runs and nothing is asked of the network.
 * It takes no press and no focus: a finger or a wheel over it is the card's. The gateway refused
 * a script, a link, a form or an address as the card opened (`decision_card_page`); this holds
 * without that check too.
 *
 * It stays one element for as long as the card's open face stands. Until its page is drawn it is
 * see-through, so the card's own ground shows, and then its holder says `data-art-ready`.
 *
 * Its address answers once (`serve_sandbox_doc`). A card that changes its place in the row takes its
 * frame out of the document and back in, and the browser then loads that address again and gets a 404.
 * So only the page's own word shows the frame, never a load, and a second load of one address hides it
 * and asks for a new one at once.
 */
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { RemountOnHostMove } from '../components/AdoptPaneHost'
import ErrorNotice from '../components/ErrorNotice'
import type { CardLook } from '../api/decisionCards'
import { useFrameAliveRecovery } from '../hooks/useFrameAliveRecovery'
import { useFrameSrc } from '../hooks/useFrameSrc'
import { useSandboxDoc } from '../hooks/useSandboxDoc'
import { useOptionalTheme } from '../hooks/useTheme'
import { AGENT_PAGE_SANDBOX, FRAME_ALIVE_MESSAGE_TYPE, buildSrcdoc, readThemeVars } from '../lib/widgetSrcdoc'
import { estimateWidgetHeight, getWidgetHeight, setWidgetHeight, widgetHeightKey } from '../utils/widgetHeights'
import { RIM, cappedSvg, pageCss, themeColours } from './cardPaint'

/** The least and the most a page may be tall. One that follows its own frame's height stops here. */
const HEIGHT_MIN = 8
const HEIGHT_MAX = 2000
/** A page not measured yet is taken for this tall. */
const HEIGHT_FIRST = 160
const TALLEST = { height: HEIGHT_MAX }
/** A drawing that grows with the card, its text too: an open card may draw it a little smaller (`CardScroll`). */
const SCALES = /<svg\b[^>]*\sviewBox\s*=/i

/** What the page says in words: what it shows, and the words that name its pictures. */
export function pageWords(html: string): string {
  const doc = new DOMParser().parseFromString(html, 'text/html')
  doc.querySelectorAll('style, title, desc').forEach(e => e.remove())
  const named = [...doc.querySelectorAll('[aria-label], [alt]')].map(e => e.getAttribute('aria-label') ?? e.getAttribute('alt') ?? '')
  const shown = document.createTreeWalker(doc.body, NodeFilter.SHOW_TEXT)
  const words: string[] = []
  while (shown.nextNode()) words.push(shown.currentNode.textContent ?? '')
  return [...named, words.join(' ')].map(s => s.replace(/\s+/g, ' ').trim()).filter(Boolean).join('. ')
}

interface CardFrameProps {
  html: string
  /** The card's own colours; without them the page takes the dashboard's. */
  look: CardLook | null
  /** What a screen reader calls the frame: the card's question. */
  title: string
  /** An answered card in its chat, not an open one in the tray. */
  inPage?: boolean
}

/** A side panel that moves to another place starts its frame over with a new document (`RemountOnHostMove`). */
export function CardFrame(props: CardFrameProps) {
  return <RemountOnHostMove><CardDocumentFrame {...props} /></RemountOnHostMove>
}

function CardDocumentFrame({ html, look, title, inPage }: CardFrameProps) {
  const { t } = useTranslation()
  const themed = useOptionalTheme()
  const css = useMemo(() => {
    return pageCss(look ?? themeColours(readThemeVars()))
    // A card without its own colours follows the dashboard's theme.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [look, look ? '' : `${themed?.theme} ${themed?.colorTheme} ${themed?.themeVersion}`])
  const srcdoc = useMemo(() => buildSrcdoc({
    html, themeVars: {}, mode: 'light', bareCss: css, includeHeightReporter: true,
    pageScripts: false, offlineScripts: true, rewriteBareLinks: false, aliveReply: 'height',
  }), [html, css])
  const { url, failed, stalled, retry, retryIfIdle } = useSandboxDoc(srcdoc)
  const holder = useRef<HTMLDivElement>(null)
  const frame = useRef<HTMLIFrameElement>(null)
  const frameSrc = useFrameSrc(frame, url)
  useFrameAliveRecovery(frame, url, true, retry)
  /** What the frame holds now has said its height or answered the ping: it is the page, and nothing else does. */
  const [spoke, setSpoke] = useState(false)
  // A first address that never comes fails nothing: the words stand in until it does.
  const inWords = (failed || (stalled && !url)) && !spoke
  useEffect(() => {
    const el = frame.current
    if (!el || !url) return
    let loads = 0
    const onLoad = () => {
      if (++loads < 2) return
      setSpoke(false)
      retryIfIdle()
    }
    el.addEventListener('load', onLoad)
    return () => el.removeEventListener('load', onLoad)
  }, [url, retryIfIdle])

  // The height is written on the element, in the commit that lays the card out: the tray reads the card then.
  useLayoutEffect(() => {
    const el = holder.current
    if (!el) return
    const space = () => `card${el.clientWidth}`
    const key = () => widgetHeightKey(html, space())
    const reserve = () => { el.style.height = `${getWidgetHeight(key()) ?? estimateWidgetHeight(space(), HEIGHT_FIRST)}px` }
    reserve()
    const onMessage = (e: MessageEvent) => {
      if (!frame.current || e.source !== frame.current.contentWindow) return
      const d = e.data as { type?: unknown; height?: unknown } | null
      // Its answer to the ping on its load says its height also off the screen, where WebKit holds the reporter
      // back until the frame is seen: measured only then, a card would change its height in the middle of a switch.
      if (d?.type !== 'mc-widget-height' && d?.type !== FRAME_ALIVE_MESSAGE_TYPE) return
      if (typeof d.height !== 'number' || !Number.isFinite(d.height)) return
      const h = Math.min(HEIGHT_MAX, Math.max(HEIGHT_MIN, Math.ceil(d.height)))
      setWidgetHeight(key(), h)
      el.style.height = `${h}px`
      el.dataset.artReady = ''
      setSpoke(true)
    }
    window.addEventListener('message', onMessage)
    return () => window.removeEventListener('message', onMessage)
  }, [html, inWords])

  if (inWords) {
    return (
      <div data-testid="decision-card-drawing-words" className="px-4">
        {/* No hand-off: the composer draft under the tray is unsaved local state. */}
        {failed && <ErrorNotice message={t('decisionCards.page_unavailable')} variant="inline" />}
        <p className="mt-1 text-[13px] text-text break-words">{pageWords(html)}</p>
      </div>
    )
  }
  return (
    // In a chat, tallest until the effect above gives its height, before anything is painted. With none, a layout read
    // in that commit would cut a chat that stands at its end shorter, and leave it above its end. Not in the tray: there
    // it would bring a scrollbar, and the effect would read a width that is not the card's.
    <div ref={holder} data-testid="decision-card-drawing" data-scales={SCALES.test(html) ? '' : undefined} className="w-full overflow-hidden" style={inPage ? TALLEST : undefined}>
      {url && (
        <iframe
          ref={frame}
          src={frameSrc}
          sandbox={AGENT_PAGE_SANDBOX}
          title={title}
          tabIndex={-1}
          className="block w-full h-full border-none bg-transparent pointer-events-none"
          // Unseen until its page has spoken: an empty frame may paint a white ground of its own, and what is not the page is not for the person.
          style={{ colorScheme: 'light', opacity: spoke ? 1 : 0, transform: 'translateZ(0)' }}
        />
      )}
    </div>
  )
}

const ART_CLASS = 'absolute inset-0 w-full h-full rounded-[inherit] object-cover object-right-top pointer-events-none select-none -z-10 forced-colors:hidden'

const svgUrl = (svg: string) => `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`

/** How tall *art* is for a width of 1000: as a browser sizes an image of it. */
function tallness(art: string): number {
  const root = new DOMParser().parseFromString(art, 'image/svg+xml').documentElement
  const box = (root.getAttribute('viewBox') ?? '').trim().split(/[\s,]+/).slice(2)
  const [w, h] = [['width', 'height'].map(name => root.getAttribute(name) ?? ''), box, ['300', '150']]
    .map(size => size.map(Number))
    .find(size => size.length === 2 && size.every(n => n > 0 && Number.isFinite(n)))!
  return (1000 * h) / w
}

/** *art* held to `ART_SHOWS`, as a picture of its own. The filter is inside it: a chat message can
 *  hold any id, so one in the dashboard's own document could be taken for another, and a filter
 *  that is not found draws the picture at full strength. If this one cannot be drawn, nothing is. */
const capped = (art: string) => svgUrl(cappedSvg(svgUrl(art), tallness(art)))

/** A card's backdrop, behind all of it. An image: nothing in it runs or loads. Inside the rim a
 *  faint mark shows as it was drawn and a strong one is held to `ART_SHOWS`, so it can neither hide
 *  who asks and what, nor write words of its own there that read as the card's. */
export function CardArt({ art }: { art?: string }) {
  const [behind, src] = useMemo(() => (art ? [capped(art), svgUrl(art)] : []), [art])
  if (!src) return null
  return (
    <>
      <img data-testid="decision-card-art" src={behind} alt="" aria-hidden draggable={false} className={ART_CLASS} style={{ clipPath: 'inset(6px)' }} />
      <img src={src} alt="" aria-hidden draggable={false} className={ART_CLASS} style={{ clipPath: RIM }} />
    </>
  )
}
