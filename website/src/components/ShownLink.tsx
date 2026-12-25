import { safeHref } from '../utils/safeHref'

/**
 * An external page's address shown as the address itself, under the control
 * that opens it. A press can open nothing in places the page does not control
 * (a popup blocker on an open that follows an await, the desktop app's hand-off
 * to the OS browser failing, an embedded web view dropping `target="_blank"`),
 * so the person is always left a link to open, select or copy.
 *
 * Only an http(s) address becomes a link (`safeHref`); anything else is plain
 * text. `plain` always shows text to select or copy, never a link: for an
 * address whose open must go through a check (the share dialog re-reads the
 * site policy) or through a hand-off that just failed (the desktop notice). `wrap` breaks a short address across lines; a long one (an OAuth URL
 * with its query) stays on one line and scrolls, and selecting it copies all of it.
 */
export default function ShownLink({ url, wrap = false, plain = false, className = '', testId, offlineLocal = false }: {
  url: string
  wrap?: boolean
  plain?: boolean
  className?: string
  testId?: string
  /** Opening the address needs no crew link, so a held offline pane leaves
   *  the link live (`data-offline-local`). */
  offlineLocal?: boolean
}) {
  const href = plain ? null : safeHref(url)
  const shape = wrap ? 'break-all' : 'block max-w-full overflow-x-auto whitespace-nowrap'
  if (!href) {
    // Drawn as a field, never like a link: a bordered box whose text selects
    // as one piece, so nobody presses it expecting it to open.
    return (
      <code
        className={`${shape} select-all rounded-md border border-border bg-bg-elevated px-2 py-1 font-mono text-[12px] text-text-strong no-underline ${className}`}
        data-testid={testId}
      >
        {url}
      </code>
    )
  }
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      data-testid={testId}
      {...(offlineLocal ? { 'data-offline-local': '' } : {})}
      className={`${shape} font-mono text-[12px] text-muted underline underline-offset-2 hover:text-text focus-ring ${className}`}
    >
      {url}
    </a>
  )
}
