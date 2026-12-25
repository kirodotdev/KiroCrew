/**
 * LinkPreviewLayer — runs app-contributed link previews (`contributes.linkPreviews`).
 *
 * The host owns detection: which links (the provider's declared hosts, https
 * only), the hover delay, a tap on a touch screen, leave and dismissal. No app
 * code runs until a matching link or text match is hovered, a text match is
 * tapped or a finger is held on a matching link. Then the provider's card frame is created: an iframe that is
 * `sandbox="allow-scripts"` with no `allow-same-origin`, loading the gateway's
 * frame document, which imports the app's ESM `entry` and calls its
 * `activate(ctx)`. The card never runs in this document: it gets the hovered URL
 * or text, the anchor's rect and the theme over `postMessage`, and nothing else.
 * The dashboard positions and sizes the frame (`linkPreviewFrames.ts`); the
 * messages are in `linkPreviewProtocol.ts` and the module contract in
 * docs/app-kit/manifest-reference.md.
 *
 * @module linkPreview/LinkPreviewLayer
 */
import { useEffect, useRef, useState, type RefObject } from 'react'
import { useQuery } from '@tanstack/react-query'
import { RotateCw } from 'lucide-react'
import { api } from '../api/client'
import ErrorNotice from '../components/ErrorNotice'
import { Btn } from '../components/ui'
import { activeElementIsEditable, isEditableTarget } from '../utils/editableTarget'
import { useFrameLinkBridge } from '../hooks/useFrameLinkBridge'
import { claimChatLink } from '../app-sdk/chatLinkClaims'
import { i18nT } from '../i18n/t'
import { resolveLinkPreviews, providerFor, setServedLinkPreviews, type ResolvedLinkPreview } from './linkPreviewRegistry'
import { withoutQuery } from '../appFrame/hosts'
import { currentTheme } from '../appFrame/sandboxFrame'
import { FrameHost, mintFrame, type FailureCause, type FrameHostOptions } from './linkPreviewFrames'
import type { Modifiers } from './linkPreviewProtocol'
import { resolveTextPreview, setLinkPreviewTextPatterns, setTextPatternsOff } from './textPatterns'
import { registerModuleStateReset } from '../lib/moduleStateReset'

const HOVER_DELAY_MS = 300
const TAP_MODIFIERS: Modifiers = { alt: false, shift: false, ctrl: false, meta: false }
/** A touch press is a tap only when it lifts this soon and this near where it
 *  began, with no scroll of what holds it from this long before: a longer press is
 *  the system's long press, a farther one a drag, and one in a scroll stops a fling. */
const TAP_MAX_MS = 500
const TAP_SLOP_PX = 10
const TAP_AFTER_SCROLL_MS = 100
/** How long after a held finger's lift its click is still that lift's own. */
const HELD_CLICK_MS = 300
/** A provider whose frame failed to load or activate is tried again on a hover this long after. */
export const RETRY_AFTER_MS = 30_000
/** The failure card's height, for placing it above the link when it does not fit below. */
const FAILED_CARD_HEIGHT = 96
/** The failure card sits a few pixels from its link: leaving one for the other
 *  crosses that gap, so the card closes only this long after the pointer left both. */
export const LEAVE_GRACE_MS = 300
/** Set on `<html>` while the layer listens for hovers with at least one provider:
 *  the app list has resolved and the pointer listeners are attached. */
export const LISTENING_ATTR = 'data-link-preview-listening'

/** What the failure card says, by cause. */
const FAILED_LINE: Record<FailureCause, string> = {
  timeout: 'components.linkPreview.failed_timeout',
  app: 'components.linkPreview.failed_app',
  unavailable: 'components.linkPreview.failed_unavailable',
}

interface FailedNotice {
  /** The provider key, or '' when the app list itself could not be read. */
  key: string
  cause: FailureCause
  left: number
  top: number
  width: number
  retrying: boolean
}

type Timer = { current: number | undefined }
function cancelGraceOf(t: Timer): void {
  window.clearTimeout(t.current)
  t.current = undefined
}
function closeAfterGraceOf(t: Timer, close: () => void): void {
  cancelGraceOf(t)
  t.current = window.setTimeout(() => { t.current = undefined; close() }, LEAVE_GRACE_MS)
}

/** Where the failure card goes for the element `el`: where the app's card would. */
function spotFor(el: HTMLElement): { left: number; top: number; width: number } {
  const r = el.getBoundingClientRect()
  return FrameHost.cardSpot({ left: r.left, top: r.top, width: r.width, height: r.height }, FAILED_CARD_HEIGHT)
}

// The URL a provider is shown by default (`fullUrl` opts out); shared with every
// point that hands an app a link.
export { withoutQuery } from '../appFrame/hosts'

function selectProviders(d: unknown): ResolvedLinkPreview[] {
  const apps = Array.isArray(d) ? d : (d as { apps?: unknown[] })?.apps
  return resolveLinkPreviews((apps as never[]) || [])
}
const NONE: ResolvedLinkPreview[] = []

/** Overridable in tests: how a frame's URL and capability are minted. */
let mintForFrames: FrameHostOptions['mint'] = mintFrame
export function setLinkPreviewMintForTest(mint?: FrameHostOptions['mint']): void {
  mintForFrames = mint ?? mintFrame
}
registerModuleStateReset(() => setLinkPreviewMintForTest())

export default function LinkPreviewLayer() {
  const { data, isError, errorUpdateCount, refetch } = useQuery({
    queryKey: ['apps'],
    queryFn: () => (typeof api?.listApps === 'function' ? api.listApps() : []),
    select: selectProviders,
  })
  const providers = data ?? NONE
  // The list could not be read. A re-read in flight drops `isError`, so the count
  // of failed reads says the list is still unread until some read succeeds.
  const unreadable = !providers.length && (isError || (errorUpdateCount > 0 && data === undefined))
  const providersRef = useRef(providers)
  providersRef.current = providers
  // In an effect, not render: a change notifies every rendered message, and
  // notifying other components during this one's render is a React error.
  useEffect(() => { setLinkPreviewTextPatterns(providers) }, [providers])
  // What this layer will open a card for, so a link's own hover bubble can step
  // aside; nothing once the layer is gone, since no card opens then.
  useEffect(() => {
    setServedLinkPreviews(providers)
    return () => setServedLinkPreviews(NONE)
  }, [providers])
  // key -> when its frame last failed, and why
  const failedAt = useRef(new Map<string, { at: number; cause: FailureCause }>())
  // The hover whose card could not be shown: the frame failed to load or the
  // module threw. Drawn as a card where the app's card would be, until the
  // pointer leaves the link and the card, or the card is closed.
  const [notice, setNotice] = useState<FailedNotice | null>(null)
  const cardRef = useRef<HTMLDivElement | null>(null)
  const noticeRef = useRef(notice)
  noticeRef.current = notice
  // A pending close of the failure card: the pointer left its link or the card.
  const graceRef = useRef<number | undefined>(undefined)
  // Set by the hover effect: the pointer left the failure card for somewhere
  // other than its link, which ends the hover like leaving the link does.
  const leaveCardRef = useRef<(to: EventTarget | null) => void>(() => setNotice(null))
  // Set by the hover effect: the card's ✕ or a successful Retry ends the hover
  // the card belongs to, so a pending show is dropped and the app is told `leave`.
  const closeCardRef = useRef<() => void>(() => setNotice(null))
  // The live frames, for the link bridge: a card's links open through it.
  const [frameRefs, setFrameRefs] = useState<RefObject<HTMLIFrameElement | null>[]>([])
  const hostRef = useRef<FrameHost | null>(null)
  const hideAllRef = useRef<(reason: string) => void>(() => {})
  // The hover in progress and its provider: a frame's failure is shown only under
  // its own hover, and nothing is shown once the user has left it.
  const anchorRef = useRef<{ el: HTMLElement; key: string; appName: string; link: { url?: string; text?: string }; tap: boolean } | null>(null)

  // A routed app page on screen may show a card's chat link itself (`useClaimChatLinks`).
  const chip = useFrameLinkBridge(frameRefs, undefined, undefined, undefined, undefined, undefined, claimChatLink)

  useEffect(() => {
    const host = new FrameHost({
      mint: (app, frameId, providerId) => mintForFrames(app, frameId, providerId),
      theme: currentTheme,
      onFailed: (frame, why, cause) => {
        // eslint-disable-next-line no-console -- an app's link preview failing to load is otherwise silent
        console.error(`[link-preview] ${frame.key} failed to load: ${why}`)
        failedAt.current.set(frame.key, { at: Date.now(), cause })
        const a = anchorRef.current
        if (a && a.key === frame.key && a.el.isConnected) {
          setNotice({ key: frame.key, cause, ...spotFor(a.el), retrying: false })
        }
      },
      onTextPatternsOff: (app, ids) => setTextPatternsOff(app, ids),
      onEscape: () => hideAllRef.current('escape'),
      onFramesChanged: (els) => setFrameRefs(els.map((el) => ({ current: el }))),
    })
    hostRef.current = host
    const themeWatch = new MutationObserver(() => host.setTheme(currentTheme()))
    themeWatch.observe(document.documentElement, { attributes: true, attributeFilter: ['class', 'data-theme'] })
    return () => {
      themeWatch.disconnect()
      host.disposeAll()
      hostRef.current = null
    }
  }, [])

  // Dispose the frames of providers whose app went away (disabled / uninstalled),
  // and of those whose app was updated: a frame keeps the module it loaded, so the
  // next hover must get a fresh one that loads the current entry.
  const revisionsRef = useRef(new Map<string, string>())
  useEffect(() => {
    const host = hostRef.current
    if (!host) return
    const live = new Map(providers.map((p) => [p.key, p.revision]))
    const seen = revisionsRef.current
    for (const f of host.frames()) {
      const revision = live.get(f.key)
      if (revision === undefined || (seen.has(f.key) && seen.get(f.key) !== revision)) host.disposeKey(f.key)
    }
    revisionsRef.current = live
  }, [providers])

  useEffect(() => {
    if (!providers.length) return
    const host = hostRef.current
    if (!host) return
    const doc = document
    let current: { a: HTMLElement; key: string; tap: boolean } | null = null
    let timer: number | undefined
    // The link the latest card belongs to and where it was when the hover began.
    // Kept after the pointer moves on into the card: a scroll only dismisses the
    // card when it moved this link.
    let watched: { el: HTMLElement; key: string; left: number; top: number; tap: boolean } | null = null
    const watch = (el: HTMLElement, key: string, tap: boolean) => {
      const r = el.getBoundingClientRect()
      watched = { el, key, left: r.left, top: r.top, tap }
    }
    // True from a hover until its delay runs out: a scroll that moves the link
    // may still cancel that show.
    let pending = false
    // Where the pointer last moved to in this document.
    let pointer = { x: NaN, y: NaN }
    // A scroll moved the hovered link out from under a shown card, and the
    // pointer has not moved since. The pointer-out the browser fires for that
    // scroll is not the user leaving; the next real move outside the link is.
    let kept = false

    const linkOf = (e: Event) => {
      const path = e.composedPath()
      // Chat messages only: a link elsewhere in the dashboard (Connections, an
      // OAuth approval, Settings) never reaches an app.
      if (!path.some((n) => n instanceof HTMLElement && n.hasAttribute('data-link-preview-scope'))) return null
      // composedPath, so a link inside an open shadow root (a rendered widget)
      // is seen, not only its retargeted host.
      const el = path.find((n): n is HTMLAnchorElement => n instanceof HTMLAnchorElement && Boolean(n.href))
      if (el) {
        const p = providerFor(el.href, providersRef.current)
        return p ? { a: el as HTMLElement, url: (p.fullUrl ? el.href : withoutQuery(el.href)) as string | undefined, text: undefined as string | undefined, p } : null
      }
      // A plain-text match: the owner is re-derived from the span's own text, and
      // the provider gets that text and nothing else.
      const sp = path.find((n): n is HTMLElement => n instanceof HTMLElement && n.hasAttribute('data-link-preview-text'))
      if (!sp) return null
      const text = sp.textContent ?? ''
      const hit = resolveTextPreview(text)
      const p = hit ? providersRef.current.find((x) => x.key === hit.owner) : undefined
      return p ? { a: sp, url: undefined as string | undefined, text: text as string | undefined, p } : null
    }

    const moved = (e: PointerEvent) => Math.abs(e.clientX - pointer.x) >= 1 || Math.abs(e.clientY - pointer.y) >= 1

    const onOver = (e: PointerEvent) => {
      // A finger's over and out belong to its tap (onTapUp), never a hover.
      if (e.pointerType === 'touch') return
      if (kept && current) {
        // A link the scroll slid under a still pointer is not a hover. A real
        // move off the kept link is a leave first, so its card gets `leave`.
        if (!moved(e)) return
        if (e.composedPath().includes(current.a)) kept = false
        else endHover()
      }
      const hit = linkOf(e)
      if (!hit) return
      // Back on a link (its own or another): a close pending from leaving goes.
      cancelGraceOf(graceRef)
      if (hit.a === current?.a) {
        // A mouse or pen on the span a finger tapped: its card is a hover's now.
        if (current.tap) { current.tap = false; if (watched) watched.tap = false; if (anchorRef.current) anchorRef.current.tap = false }
        return
      }
      // No move seen yet (a link slid under a still pointer): this hover's own
      // spot is the baseline, so a later move still counts.
      if (Number.isNaN(pointer.x)) pointer = { x: e.clientX, y: e.clientY }
      start(hit, { alt: e.altKey, shift: e.shiftKey, ctrl: e.ctrlKey, meta: e.metaKey }, false)
    }
    // A hover shows its card after the delay; a tap shows it at once.
    const start = (hit: NonNullable<ReturnType<typeof linkOf>>, modifiers: Modifiers, tap: boolean) => {
      const key = hit.p.key
      const lastFailed = failedAt.current.get(key)
      const link = hit.url ? { url: hit.url } : { text: hit.text }
      // A different link ends the earlier hover here, whether or not its own
      // pointerout ended it (the failure card's leave grace defers that): its
      // pending show, a Retry's included, is dropped and its app told `leave`.
      if (current) host.leave(current.key)
      current = { a: hit.a, key, tap }
      anchorRef.current = { el: hit.a, key, appName: hit.p.appName, link, tap }
      kept = false
      watch(hit.a, key, tap)
      window.clearTimeout(timer)
      pending = true
      // A different link: a failure card for an earlier one goes.
      setNotice(null)
      const after = (run: () => void) => { if (tap) run(); else timer = window.setTimeout(run, HOVER_DELAY_MS) }
      if (lastFailed !== undefined && Date.now() - lastFailed.at < RETRY_AFTER_MS) {
        // A failed frame is not final, but it is not retried on every hover
        // either: the card says why it failed, and its Retry loads it now.
        after(() => {
          pending = false
          if (current?.a !== hit.a || !hit.a.isConnected) return
          setNotice({ key, cause: lastFailed.cause, ...spotFor(hit.a), retrying: false })
        })
        return
      }
      // Create the frame during the delay, so the first card is not late by the load.
      const frame = host.hoverFrame(key, hit.p.appName)
      const a = hit.a
      after(() => {
        pending = false
        if (current?.a !== a || !a.isConnected) return
        host.hideUnpinned('other-provider', key)
        const r = a.getBoundingClientRect()
        void host.show(frame, link, { left: r.left, top: r.top, width: r.width, height: r.height }, modifiers).then((ok) => {
          if (ok) failedAt.current.delete(key)
        })
      })
    }
    const endHover = () => {
      setNotice(null)
      window.clearTimeout(timer)
      pending = false
      kept = false
      if (!current) return
      const key = current.key
      current = null
      anchorRef.current = null
      host.leave(key)
    }
    const onOut = (e: PointerEvent) => {
      if (e.pointerType === 'touch' || !current || kept) return
      const to = e.relatedTarget instanceof Element ? e.relatedTarget.closest('a[href], [data-link-preview-text]') : null
      if (to === current.a) return
      // Into the failure card: the hover goes on, so its Retry can be pressed.
      if (e.relatedTarget instanceof Node && cardRef.current?.contains(e.relatedTarget)) return
      if (!e.composedPath().includes(current.a)) return
      // A failure card is showing: the pointer may be crossing the gap to it.
      if (noticeRef.current) closeAfterGraceOf(graceRef, endHover)
      else endHover()
    }
    leaveCardRef.current = (to) => {
      if (current && to instanceof Node && current.a.contains(to)) return
      closeAfterGraceOf(graceRef, endHover)
    }
    closeCardRef.current = () => {
      cancelGraceOf(graceRef)
      endHover()
    }
    // A move inside a card's frame never reaches this document, so a move seen
    // here is outside every card.
    const onMove = (e: PointerEvent) => {
      // While a card is kept, the baseline stays where the pointer was when the
      // scroll kept it, so many tiny moves still add up to a real one.
      if (kept && current && !moved(e)) return
      pointer = { x: e.clientX, y: e.clientY }
      if (!kept || !current) return
      if (e.composedPath().includes(current.a)) { kept = false; return }
      endHover()
      // The pointer may be resting on a link whose hover was skipped above.
      onOver(e)
    }
    // The finger down now, while its press may still be a tap: one finger only
    // (a second one ends it), and a pan the browser takes over ends in pointercancel.
    // `held`: the link this press stayed on for the hover delay, showing its card.
    let press: { id: number; x: number; y: number; at: number; on: EventTarget | null; held?: HTMLElement } | null = null
    // When each scroller last scrolled: the document, or an element that may hold the span.
    const scrolled = new WeakMap<Node, number>()
    const scrolledSince = (p: { on: EventTarget | null }, at: number) => {
      for (let n = p.on instanceof Node ? p.on : null; n; n = n.parentNode) if ((scrolled.get(n) ?? -Infinity) > at) return true
      return false
    }
    // A finger held on a link: its card shows once the hover delay runs out with
    // the finger still down, within the slop and with nothing scrolled, and stays
    // after the lift like a tapped span's card. A quick tap lifts before this
    // fires, so it stays a click that loads no app code.
    let hold: number | undefined
    const dropHold = () => { window.clearTimeout(hold); hold = undefined }
    // The click that follows the lift of a held press: the card answered the press,
    // so the link is not followed too. Any later click starts with a new press.
    // A lift may bring no click at all (a Windows press-and-hold, a WebKit click
    // drop), so the swallow ends soon after the lift and never eats a later click.
    let swallowOn: HTMLElement | null = null
    let swallowTimer: number | undefined
    const swallowClick = (e: MouseEvent) => {
      if (!swallowOn || !e.composedPath().includes(swallowOn)) return
      e.preventDefault()
      e.stopPropagation()
      stopSwallowing()
    }
    const stopSwallowing = () => {
      swallowOn = null
      window.clearTimeout(swallowTimer)
      window.removeEventListener('click', swallowClick, true)
    }
    const onTapDown = (e: PointerEvent) => {
      stopSwallowing()
      if (e.pointerType !== 'touch') return
      dropHold()
      press = e.isPrimary ? { id: e.pointerId, x: e.clientX, y: e.clientY, at: e.timeStamp, on: e.target } : null
      const p = press
      const hit = p ? linkOf(e) : null
      if (!p || !hit || hit.url === undefined) return
      hold = window.setTimeout(() => {
        hold = undefined
        if (press !== p || !hit.a.isConnected || scrolledSince(p, p.at - TAP_AFTER_SCROLL_MS)) return
        p.held = hit.a
        cancelGraceOf(graceRef)
        if (current?.a === hit.a && (host.isVisible(current.key) || noticeRef.current)) return
        start(hit, TAP_MODIFIERS, true)
      }, HOVER_DELAY_MS)
    }
    const onTapCancel = (e: PointerEvent) => { if (press?.id === e.pointerId) { press = null; dropHold() } }
    const onTapMove = (e: PointerEvent) => {
      if (press?.id === e.pointerId && Math.hypot(e.clientX - press.x, e.clientY - press.y) > TAP_SLOP_PX) dropHold()
    }
    // A tap: a touch pointer only, read from the event, so a mouse or pen on a
    // touch screen still hovers. A tap on a text match shows its card at once and
    // the lift does not end it; a tap on a link stays a click. A tap anywhere else
    // ends a tapped card the way leaving its span does: a tap in the card is in its
    // frame and never reaches this document, and one on the failure card is on its buttons.
    const onTapUp = (e: PointerEvent) => {
      if (e.pointerType !== 'touch') return
      const p = press
      press = null
      dropHold()
      if (p?.id !== e.pointerId) return
      if (p.held) {
        // The browser's click for this lift would follow the link the card is about.
        swallowOn = p.held
        window.addEventListener('click', swallowClick, true)
        swallowTimer = window.setTimeout(stopSwallowing, HELD_CLICK_MS)
        return
      }
      if (e.timeStamp - p.at > TAP_MAX_MS || Math.hypot(e.clientX - p.x, e.clientY - p.y) > TAP_SLOP_PX) return
      if (scrolledSince(p, p.at - TAP_AFTER_SCROLL_MS)) return
      const hit = linkOf(e)
      if (hit && hit.url === undefined) {
        cancelGraceOf(graceRef)
        // A card on screen stays a hover's, and a second tap ends a tapped one. Any other
        // tap on a span (a hover still in its delay, a card its app closed or pinned) opens it now.
        if (current?.a === hit.a && (host.isVisible(current.key) || noticeRef.current)) { if (current.tap) endHover(); return }
        start(hit, TAP_MODIFIERS, true)
        return
      }
      if (!current?.tap || e.composedPath().includes(current.a)) return
      if (e.target instanceof Node && cardRef.current?.contains(e.target)) return
      closeCardRef.current()
    }
    const hideAll = (reason: string) => {
      setNotice(null)
      window.clearTimeout(timer)
      pending = false
      kept = false
      current = null
      anchorRef.current = null
      watched = null
      host.hideUnpinned(reason)
    }
    hideAllRef.current = hideAll
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { if (!e.defaultPrevented) hideAll('escape'); return }
      // A card's own shortcuts (pin, copy): only a plain key, only while the
      // dashboard is not taking text, and only to a card that is showing.
      if (e.ctrlKey || e.metaKey || e.altKey || e.isComposing || e.key.length !== 1) return
      // Shadow-aware: the code editor's editable node sits inside a shadow root,
      // where `document.activeElement` only reports its host.
      if (isEditableTarget(e) || activeElementIsEditable()) return
      host.forwardKey(e)
    }
    // Scrolling inside a card happens in its frame and never reaches this window.
    // A scroll that leaves the link where it was (the sidebar, a transcript
    // settling after load) leaves its card. A scroll that moves the link (the
    // chat, or a streaming reply pulling it along) cancels a show still in its
    // delay, but a card already shown stays where it is: it closes when the
    // pointer moves off, through the usual leave. Only the latest hover's link
    // is known, so a card from an earlier hover (pinned, then unpinned) still
    // goes on any scroll.
    // A tapped card has no pointer to keep it: a scroll that moves its span closes it.
    const onScroll = (e: Event) => {
      scrolled.set(e.target instanceof Node ? e.target : document, e.timeStamp)
      if (watched && watched.el.isConnected && !host.hasUnpinnedDetached()) {
        const r = watched.el.getBoundingClientRect()
        if (Math.abs(r.left - watched.left) < 1 && Math.abs(r.top - watched.top) < 1) return
        if (!pending && !watched.tap && host.isShown(watched.key)) {
          // The pointer is still where the link was: what the browser reports
          // for this scroll is not the user leaving.
          if (current?.a === watched.el) kept = true
          // Every other card still hears the scroll; only this one stays.
          host.hideUnpinned('scroll', watched.key)
          return
        }
      }
      hideAll('scroll')
    }
    // Focus moving into a card's frame blurs this window too; that is the user
    // using the card, not leaving the page.
    const onBlur = () => {
      window.setTimeout(() => { if (!host.isFrame(document.activeElement)) hideAll('blur') }, 0)
    }

    doc.addEventListener('pointerover', onOver, true)
    doc.addEventListener('pointerout', onOut, true)
    doc.addEventListener('pointermove', onMove, true)
    doc.addEventListener('pointerdown', onTapDown, true)
    doc.addEventListener('pointerup', onTapUp, true)
    doc.addEventListener('pointercancel', onTapCancel, true)
    doc.addEventListener('pointermove', onTapMove, true)
    doc.addEventListener('keydown', onKey)
    window.addEventListener('scroll', onScroll, true)
    window.addEventListener('blur', onBlur)
    // A hover is a pointerover, which fires once as the pointer enters a link; a
    // pointer already resting on one when these listeners attach is not seen.
    // The document says when the layer is listening, so a hover can wait for it.
    doc.documentElement.setAttribute(LISTENING_ATTR, '')
    return () => {
      doc.documentElement.removeAttribute(LISTENING_ATTR)
      window.clearTimeout(timer)
      dropHold()
      stopSwallowing()
      cancelGraceOf(graceRef)
      // A card shown through these listeners must not outlive them. Nor may a
      // failure card or its Retry: the hover's link payload was built from the
      // provider list being replaced, so a Retry must not send it again.
      host.hideUnpinned('disabled')
      anchorRef.current = null
      setNotice(null)
      hideAllRef.current = () => {}
      leaveCardRef.current = () => setNotice(null)
      closeCardRef.current = () => setNotice(null)
      doc.removeEventListener('pointerover', onOver, true)
      doc.removeEventListener('pointerout', onOut, true)
      doc.removeEventListener('pointermove', onMove, true)
      doc.removeEventListener('pointerdown', onTapDown, true)
      doc.removeEventListener('pointerup', onTapUp, true)
      doc.removeEventListener('pointercancel', onTapCancel, true)
      doc.removeEventListener('pointermove', onTapMove, true)
      doc.removeEventListener('keydown', onKey)
      window.removeEventListener('scroll', onScroll, true)
      window.removeEventListener('blur', onBlur)
    }
  }, [providers])

  // The app list could not be read, so no provider is known. A hover on a chat
  // link says so, and asks for the list again (at most every RETRY_AFTER_MS).
  // A tap on a link stays a click, so a finger's press is not a hover here either.
  useEffect(() => {
    if (!unreadable) return
    let timer: number | undefined
    let over: Element | null = null
    let askedAt = 0
    const onOver = (e: PointerEvent) => {
      if (e.pointerType === 'touch') return
      const path = e.composedPath()
      if (!path.some((n) => n instanceof HTMLElement && n.hasAttribute('data-link-preview-scope'))) return
      const a = path.find((n): n is HTMLAnchorElement => n instanceof HTMLAnchorElement && n.protocol === 'https:')
      if (!a) return
      cancelGraceOf(graceRef)
      if (a === over) return
      over = a
      window.clearTimeout(timer)
      timer = window.setTimeout(() => {
        if (over !== a || !a.isConnected) return
        setNotice({ key: '', cause: 'unavailable', ...spotFor(a), retrying: false })
        if (Date.now() - askedAt >= RETRY_AFTER_MS) { askedAt = Date.now(); void refetch() }
      }, HOVER_DELAY_MS)
    }
    const leave = () => {
      over = null
      window.clearTimeout(timer)
      setNotice(null)
    }
    const onOut = (e: PointerEvent) => {
      if (e.pointerType === 'touch' || !over || !e.composedPath().includes(over)) return
      if (e.relatedTarget instanceof Node && over.contains(e.relatedTarget)) return
      if (e.relatedTarget instanceof Node && cardRef.current?.contains(e.relatedTarget)) return
      if (noticeRef.current) closeAfterGraceOf(graceRef, leave)
      else leave()
    }
    leaveCardRef.current = (to) => {
      if (over && to instanceof Node && over.contains(to)) return
      closeAfterGraceOf(graceRef, leave)
    }
    closeCardRef.current = () => {
      cancelGraceOf(graceRef)
      leave()
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.defaultPrevented) return
      over = null
      window.clearTimeout(timer)
      setNotice(null)
    }
    document.addEventListener('pointerover', onOver, true)
    document.addEventListener('pointerout', onOut, true)
    document.addEventListener('keydown', onKey)
    return () => {
      window.clearTimeout(timer)
      document.removeEventListener('pointerover', onOver, true)
      document.removeEventListener('pointerout', onOut, true)
      document.removeEventListener('keydown', onKey)
      cancelGraceOf(graceRef)
      leaveCardRef.current = () => setNotice(null)
      closeCardRef.current = () => setNotice(null)
      // This effect's close handlers go with it, so the card for an unreadable
      // list goes too; a provider's failure card (a key) is not its own.
      setNotice((cur) => (cur && cur.key === '' ? null : cur))
    }
  }, [unreadable, refetch])

  // Retry: dispose the provider's failed frame and load it again for this link.
  // The card stays (its button busy) until the new frame shows a card or fails.
  const retry = () => {
    const n = notice
    if (!n || n.retrying) return
    if (n.key === '') {
      setNotice({ ...n, retrying: true })
      void refetch().then((r) => {
        setNotice((cur) => (cur && cur.key === '' ? (r.isError ? { ...cur, retrying: false } : null) : cur))
      })
      return
    }
    const host = hostRef.current
    const a = anchorRef.current
    if (!host || !a || a.key !== n.key || !a.el.isConnected) { setNotice(null); return }
    failedAt.current.delete(n.key)
    setNotice({ ...n, retrying: true })
    host.hideUnpinned('other-provider', n.key)
    const frame = host.retryFrame(n.key, a.appName)
    const r = a.el.getBoundingClientRect()
    void host.show(frame, a.link, { left: r.left, top: r.top, width: r.width, height: r.height }, a.tap ? TAP_MODIFIERS : undefined).then((ok) => {
      if (!ok) {
        // Dropped (a newer hover, a provider refresh): Retry can be pressed again.
        setNotice((cur) => (cur?.key === n.key && cur.retrying ? { ...cur, retrying: false } : cur))
        return
      }
      failedAt.current.delete(n.key)
      // The app's card now stands where this one was: end the hover as if the
      // pointer had moved from the link into it, so the app is told `leave`.
      // Only this Retry's own hover: a newer one (even on the same provider) is left alone.
      // A tapped card lasts until the next tap or a dismissal: no pointer rests on its span.
      if (anchorRef.current === a && !a.tap) closeCardRef.current()
      else setNotice((cur) => (cur?.key === n.key ? null : cur))
    })
  }

  return (
    <>
      {chip}
      {notice ? (
        <div
          ref={cardRef}
          role="group"
          aria-label={i18nT('components.linkPreview.load_failed')}
          data-testid="link-preview-failed"
          data-cause={notice.cause}
          className="fixed z-[2147482000] flex flex-col gap-2 rounded-lg border border-border bg-bg-elevated p-3 text-text shadow-lg"
          style={{ left: notice.left, top: notice.top, width: notice.width }}
          onPointerEnter={() => cancelGraceOf(graceRef)}
          // A finger leaves the card at the end of every press on it.
          onPointerLeave={(e) => { if (e.pointerType !== 'touch') leaveCardRef.current(e.relatedTarget) }}
        >
          {/* No hand-off: the chat composer's unsent draft sits beside this card, and the hand-off navigates away from it. */}
          <ErrorNotice variant="inline" className="w-full" messageClassName="flex-1" message={i18nT(FAILED_LINE[notice.cause])} onDismiss={() => closeCardRef.current()} />
          <div className="flex justify-end">
            <Btn onClick={retry} disabled={notice.retrying} aria-busy={notice.retrying} data-testid="link-preview-retry">
              <RotateCw className="lucide-inline" aria-hidden="true" />
              {i18nT('components.linkPreview.retry')}
            </Btn>
          </div>
        </div>
      ) : null}
    </>
  )
}
