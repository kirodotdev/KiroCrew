/**
 * A guide link: text that takes the person to a registered place in one press
 * (`docs/request-for-change/rfc-guide-links.md`).
 *
 * Authors name the place by its registry id, never by a path:
 * `<GoLink kind="setting" id="browser.which-browser">Which browser</GoLink>`.
 * Chat markdown renders `[Which browser](/go/setting/browser.which-browser)`
 * through this same component (`MarkdownRenderer`'s anchor).
 *
 * A plain press starts the guide in this tab: the guide provider registers its
 * `openLink` as this window's opener (`guideLinkEvents.ts`). The component reads
 * no registry and no guide state, so chat markdown can carry it in its first load.
 * Rendering does nothing (B5): no request is sent and no route changes until
 * the press. A modified press (Cmd/Ctrl, middle) keeps the real `/go/...`
 * href, so the browser opens it in a new tab, where the gateway's `/go` route
 * starts the guide for the person's own navigation. A window with no provider
 * (a popout) loads the address, which the gateway answers the same way.
 */
import type { MouseEvent, ReactNode } from 'react'
import { guideLinkPath, type GuideLinkKind } from './guideLinkHref'
import { requestGuideLinkOpen } from './guideLinkEvents'

type GoLinkProps = ({ href: string; kind?: never; id?: never } | { kind: GuideLinkKind; id: string; href?: never }) & {
  children: ReactNode
  className?: string
  dir?: string
  lang?: string
  /** Called once a plain press was handled here (a notice may close itself). */
  onOpen?: () => void
}

export default function GoLink(props: GoLinkProps) {
  const href = props.href ?? guideLinkPath(props.kind, props.id)
  const onClick = (e: MouseEvent<HTMLAnchorElement>) => {
    if (e.button !== 0 || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return
    e.preventDefault()
    props.onOpen?.()
    // The guide provider in this window takes the press. A window with none (a
    // popout) loads the address itself, which the gateway's `/go` route answers.
    if (!requestGuideLinkOpen(href)) window.location.assign(href)
  }
  return (
    <a href={href} onClick={onClick} className={props.className} dir={props.dir} lang={props.lang}>
      {props.children}
    </a>
  )
}
