/**
 * The warning triangle beside a Connect button, and the redirect address it can
 * hand to an organization admin.
 */
import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { AlertTriangle, Check, Copy, ExternalLink } from 'lucide-react'
import ErrorNotice from '../../components/ErrorNotice'
import { useCopyAck } from '../../components/FilePathMenu'
import { OverlayPortal } from '../../components/overlayRoot'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../../hooks/useEscapeLayer'
import { useDocumentImeLatch } from '../../hooks/useImeGuard'
import { copyToClipboard } from '../../utils/clipboard'

/**
 * Amber warning icon beside Connect for every caveat of that sign-in: a provider's
 * own needs ("Needs GitLab Duo turned on."), a one-time setup, an organization's
 * redirect allowlist, a sign-in some chats cannot use.
 * Hover or focus previews the
 * message as a small bubble; clicking the icon pins the bubble open; clicking
 * anywhere else (or Escape) dismisses it. Modeled on InfoTip: portal-rendered
 * so card overflow cannot clip it, name/description split so the icon's
 * accessible NAME stays a short phrase while the prose rides as its DESCRIPTION.
 *
 * One icon per action: several caveats join in one bubble. An always-visible band
 * would cost every card in the grid a row of prose that is read once.
 */
export default function PrerequisiteTip({ label, heading, text, redirect, link }: {
  label: string
  heading: string
  text: ReactNode
  /** Where this card's sign-in returns, each value with its own copy control, so
   *  an org admin can be handed the whole address (`signInRedirect` on the
   *  status row). */
  redirect?: { caption: string; values: string[] }
  /** A docs page the caveat points at, opened in a new tab. */
  link?: { href: string; label: string }
}) {
  const [pinned, setPinned] = useState(false)
  const [hovered, setHovered] = useState(false)
  const btnRef = useRef<HTMLButtonElement>(null)
  const tipRef = useRef<HTMLDivElement>(null)
  const hoverOff = useRef<number | undefined>(undefined)
  // Set while focus leaves the bubble back to the icon, so that one focus does
  // not reopen it and the next Tab moves on past the icon.
  const leaving = useRef(false)
  const tipId = useId()
  const headingId = useId()
  const open = pinned || hovered
  // A bubble with a link or a copy control is something to operate, not just
  // read, so it is a non-modal dialog the icon's Tab moves into.
  const interactive = !!(link || redirect)
  // IMEs cycle candidates with Tab, so a Tab the bubble re-aims is claimed
  // first: one the IME owns keeps its composition (see useDocumentImeLatch).
  const tipImeLatch = useDocumentImeLatch(open && interactive)

  // WCAG 1.4.13 hoverable: the pointer must be able to travel from the icon
  // into the bubble, so hover-off waits a short grace instead of dismissing
  // the instant the pointer leaves the icon; entering either surface cancels it.
  const holdHover = () => {
    window.clearTimeout(hoverOff.current)
    setHovered(true)
  }
  const releaseHover = () => {
    window.clearTimeout(hoverOff.current)
    hoverOff.current = window.setTimeout(() => setHovered(false), 120)
  }
  useEffect(() => () => window.clearTimeout(hoverOff.current), [])

  const focusables = () =>
    Array.from(tipRef.current?.querySelectorAll<HTMLElement>('a[href], button') ?? [])
  const backToIcon = () => {
    leaving.current = true
    setPinned(false)
    setHovered(false)
    btnRef.current?.focus()
  }

  // Escape dismisses the open bubble through the page-wide Escape stack
  // (#25202), so one press closes the bubble and nothing under it. Gated on
  // `open`, not `pinned`: a tip opened by keyboard focus alone must still
  // dismiss on Escape (WCAG 1.4.13).
  useEscapeLayer(open, () => {
    if (tipRef.current?.contains(document.activeElement)) backToIcon()
    setPinned(false)
    setHovered(false)
    return 'take'
  }, ESCAPE_PRIORITY.menu)

  useEffect(() => {
    // Gated on `open`, not `pinned`: an outside click may as well clear a
    // merely-hovered tip too. A press INSIDE the bubble neither passes
    // through (the bubble is pointer-eventful, so a control hidden beneath it —
    // worst case a sibling Connect starting an unchosen OAuth flow — is never
    // the target) nor dismisses, so the steps stay drag-selectable; dismissal
    // is the icon, an outside press, Escape, or scroll.
    if (!open) return
    const onDown = (e: MouseEvent) => {
      if (btnRef.current?.contains(e.target as Node)) return
      if (tipRef.current?.contains(e.target as Node)) return
      setPinned(false)
      setHovered(false)
    }
    // The bubble is position:fixed and computed once, so scrolling the gallery
    // would detach it from its icon — dismiss instead (capture phase, so any
    // scrolling ancestor counts, not just the window). Scrolling the bubble's
    // own capped content is not a gallery scroll.
    const onScroll = (e: Event) => {
      if (tipRef.current?.contains(e.target as Node)) return
      setPinned(false)
      setHovered(false)
    }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('scroll', onScroll, true)
    return () => {
      document.removeEventListener('mousedown', onDown)
      document.removeEventListener('scroll', onScroll, true)
    }
  }, [open])

  // Bottom-anchored above the icon so bubble height never matters; clamped to
  // the viewport the same way InfoTip clamps, falling below only when the icon
  // sits within bubble reach of the top edge. A bubble with controls is capped
  // to the room on the chosen side and scrolls inside that cap, so it never runs
  // off the screen; Tab into it moves focus, and so the scroll, to each control.
  // A text-only bubble has no focus stop to scroll with, so it stays uncapped.
  const pos = () => {
    if (!btnRef.current) return { top: 0, left: 0 }
    const r = btnRef.current.getBoundingClientRect()
    const tipW = 300
    let left = r.left + r.width / 2 - tipW / 2
    left = Math.max(8, Math.min(left, window.innerWidth - tipW - 8))
    const above = r.top > 132
    const room = above ? r.top - 14 : window.innerHeight - r.bottom - 14
    const cap = interactive ? { maxHeight: room } : {}
    if (above) return { bottom: window.innerHeight - r.top + 6, left, ...cap }
    return { top: r.bottom + 6, left, ...cap }
  }

  return (
    <>
      <button
        ref={btnRef}
        type="button"
        aria-label={label}
        aria-expanded={open}
        aria-describedby={open ? tipId : undefined}
        aria-controls={open && interactive ? tipId : undefined}
        onClick={e => { e.stopPropagation(); setPinned(p => !p) }}
        onKeyDown={e => {
          // The bubble renders in a portal at the end of the document, so Tab
          // would skip it: carry focus into its first control instead.
          if (e.key !== 'Tab' || e.shiftKey || !open) return
          const first = focusables()[0]
          if (!first) return
          if (!tipImeLatch.claimSyntheticKey(e)) return
          e.preventDefault()
          setPinned(true)
          first.focus()
        }}
        onMouseEnter={holdHover}
        onMouseLeave={releaseHover}
        onFocus={() => { if (leaving.current) leaving.current = false; else holdHover() }}
        onBlur={releaseHover}
        className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-warn transition-colors hover:text-warn-text hover:bg-warn-subtle"
      >
        <AlertTriangle className="h-4 w-4" aria-hidden="true" />
      </button>
      {open && <OverlayPortal>{
        /* eslint-disable-next-line jsx-a11y/no-static-element-interactions -- the role is set per render (dialog or tooltip), which the rule cannot read; the mouse listeners implement WCAG 1.4.13 "hoverable" (pointer may cross into the tooltip without it dismissing); the keyboard path is the icon's Tab into the bubble and Tab / Shift+Tab / Escape back out */
        <div
          ref={tipRef}
          id={tipId}
          role={interactive ? 'dialog' : 'tooltip'}
          aria-labelledby={interactive ? headingId : undefined}
          onMouseEnter={holdHover}
          onMouseLeave={releaseHover}
          // Focus inside the bubble (a click on a copy button, or Tab) pins it,
          // so the pointer leaving does not unmount the control that holds focus.
          onFocus={() => setPinned(true)}
          onKeyDown={e => {
            if (e.key !== 'Tab') return
            const items = focusables()
            const at = items.indexOf(document.activeElement as HTMLElement)
            // Out past either end goes back to the icon, closing the bubble.
            if ((e.shiftKey && at === 0) || (!e.shiftKey && at === items.length - 1)) {
              if (!tipImeLatch.claimSyntheticKey(e)) return
              e.preventDefault()
              backToIcon()
            }
          }}
          className={`fixed z-[9999] max-w-[300px] ${interactive ? 'overflow-y-auto' : ''} whitespace-normal rounded-lg border border-warn/30 p-2.5 text-[12px] leading-relaxed text-text`}
          style={{ ...pos(), backgroundColor: 'var(--card)', boxShadow: 'var(--shadow-lg)' }}
        >
          <span id={headingId} className="block font-medium text-text-strong">{heading}</span>
          {text && <span className="mt-0.5 block">{text}</span>}
          {redirect && (
            <>
              <span className="mt-1.5 block text-muted">{redirect.caption}</span>
              {redirect.values.map(value => <RedirectValue key={value} value={value} />)}
            </>
          )}
          {link && (
            <a href={link.href} target="_blank" rel="noopener noreferrer" className="mt-1.5 inline-flex items-center gap-1 font-medium text-accent hover:text-accent-hover">
              {link.label} <ExternalLink className="lucide-inline" aria-hidden="true" />
            </a>
          )}
        </div>
      }</OverlayPortal>}
    </>
  )
}

/** One redirect address with a button that copies exactly that value. The
 *  confirmation is a text swap with no animation, so it reads the same with
 *  reduced motion, and it is announced through a polite live region. A copy the
 *  browser refuses says so and asks the user to select the text instead; it
 *  offers no agent hand-off, which would navigate to chat and drop a return
 *  address typed on a waiting card. */
function RedirectValue({ value }: { value: string }) {
  const { t } = useTranslation()
  // A refusal stays on screen until a later copy succeeds or the user dismisses
  // it, not only for the acknowledgment's moment. It is set from each attempt's
  // own result, so a repeated failure shows again after a dismiss.
  const [failed, setFailed] = useState(false)
  const copyRef = useRef<HTMLButtonElement>(null)
  // The shared acknowledgment: `copied` / `failed`, reset after a moment.
  const { copyStatus, copyPath } = useCopyAck(value, async () => {
    const ok = await copyToClipboard(value)
    setFailed(!ok)
    return ok
  })
  const copied = copyStatus === 'copied'
  return (
    <>
      <span className="mt-0.5 flex items-start gap-1.5">
        <code className="min-w-0 flex-1 select-all break-all font-mono text-[11px] text-text-strong">{value}</code>
        <button
          ref={copyRef}
          type="button"
          onClick={() => void copyPath()}
          aria-label={t('pages.connectionsPage.copy_redirect_address', { address: value })}
          className="inline-flex shrink-0 items-center gap-1 rounded px-1 py-0.5 text-[11px] text-text hover:bg-bg-hover hover:text-text-strong"
        >
          {copied ? <Check className="h-3.5 w-3.5 text-ok" aria-hidden="true" /> : <Copy className="h-3.5 w-3.5" aria-hidden="true" />}
          <span aria-live="polite">{copied ? t('pages.connectionsPage.redirect_address_copied') : ''}</span>
        </button>
      </span>
      {failed && (
        <ErrorNotice
          variant="inline"
          message={t('pages.connectionsPage.redirect_address_copy_failed')}
          askAgent={false}
          // Focus goes back to this address's copy button, not the page body,
          // so the bubble keeps its keyboard path (Tab, Escape) after dismissal.
          onDismiss={() => { copyRef.current?.focus(); setFailed(false) }}
          className="mt-0.5"
        />
      )}
    </>
  )
}
