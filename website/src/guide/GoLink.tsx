/**
 * A guide link: text that takes the person to a registered place in one press
 * (`docs/request-for-change/rfc-guide-links.md`).
 *
 * Authors name the place by its registry id, never by a path:
 * `<GoLink kind="setting" id="browser.which-browser">Which browser</GoLink>`.
 * Chat markdown renders `[Which browser](/go/setting/browser.which-browser)`
 * through this same component (`MarkdownRenderer`'s anchor).
 *
 * A plain press starts the guide in this tab (`useGuide().openLink`).
 * Rendering does nothing (B5): no request is sent and no route changes until
 * the press. A modified press (Cmd/Ctrl, middle) keeps the real `/go/...`
 * href, so the browser opens it in a new tab, where the gateway's `/go` route
 * starts the guide for the person's own navigation. Outside the guide's
 * provider the press is handed to the provider in this window; a window with
 * none (a popout) opens the place's plain route instead.
 */
import type { MouseEvent, ReactNode } from 'react'
import { useGuide } from './GuideContext'
import { guideLinkPath, resolveGuideLink, type GuideLinkKind } from './guideLinks'
import { announceGuideLinkNotice, requestGuideLinkOpen } from './guideLinkEvents'

type GoLinkProps = ({ href: string; kind?: never; id?: never } | { kind: GuideLinkKind; id: string; href?: never }) & {
  children: ReactNode
  className?: string
  /** Called once a plain press was handled here (a notice may close itself). */
  onOpen?: () => void
}

export default function GoLink(props: GoLinkProps) {
  const guide = useGuide()
  const href = props.href ?? guideLinkPath(props.kind, props.id)
  const onClick = (e: MouseEvent<HTMLAnchorElement>) => {
    if (e.button !== 0 || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return
    e.preventDefault()
    props.onOpen?.()
    if (guide) {
      guide.openLink(href)
      return
    }
    // Rendered outside the provider (the notification region): the provider
    // in this window takes the press.
    if (requestGuideLinkOpen(href)) return
    const res = resolveGuideLink(href)
    if (!res.ok) announceGuideLinkNotice(res.reason)
    else window.location.assign(res.fallbackRoute)
  }
  return (
    <a href={href} onClick={onClick} className={props.className}>
      {props.children}
    </a>
  )
}
