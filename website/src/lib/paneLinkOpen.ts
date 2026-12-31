import { openExternal } from '../hooks/useFrameOpenLink'

/**
 * The click listener an embedded remote crew pane installs on its document
 * (EmbeddedHostBridge). A plain click on a link with no target to another origin
 * would navigate the pane itself off the crew, and the hub's CSP `frame-src`
 * refuses most sites, which leaves the pane blank. Such a click opens the link
 * the way a `target="_blank"` link does instead.
 */
export function openOffOriginLink(event: MouseEvent): void {
  if (event.defaultPrevented || event.button !== 0) return
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
  const link = event.target instanceof Element ? event.target.closest('a[href]') : null
  if (!link || link.hasAttribute('download')) return
  // A click in editable content places the caret; the browser does not follow the link.
  if (link instanceof HTMLElement && link.isContentEditable) return
  const target = link.getAttribute('target')
  if (target && target.toLowerCase() !== '_self') return
  let url: URL
  try {
    url = new URL(link.getAttribute('href') ?? '', document.baseURI)
  } catch {
    return
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') return
  if (url.origin === window.location.origin) return
  event.preventDefault()
  openExternal(url.href)
}
