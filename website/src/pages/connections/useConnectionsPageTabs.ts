/**
 * The browser tab a sign-in opens in, for every connection on the page.
 *
 * The CLICK opens the tab and the address arrives later, which is the only order
 * a browser allows: the gateway answers as soon as the sign-in is scheduled, so a
 * window.open() that waited for the address would fall outside the click's
 * user-activation window and be blocked as a popup. `open` therefore runs inside
 * the click, and the tab is held here until there is somewhere to send it. The
 * page owns the tabs, not a card, because a sign-in also starts from the setup
 * dialog and from the panel.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { isElectron } from '../../lib/electron'
import { i18nT } from '../../i18n/t'

/** What became of the click, so the card never claims a page that did not open:
 *   none     -- this page did not start the sign-in
 *   open     -- the click opened a tab
 *   refused  -- the browser said no, or the tab was closed before its address came
 *   external -- the desktop app handed the address to the default browser */
export type SignInTab = 'none' | 'open' | 'refused' | 'external'

export interface SignInTabRow {
  slug: string
  approvalUrl: string
  /** The provider's page is still expected to need this tab. */
  waiting: boolean
  /** The request that starts the sign-in is still running. */
  starting: boolean
}

interface HeldTab {
  tab: Window | null
  /** This page asked for the sign-in whose address is arriving. A chat banner
   *  folds into the same address with no click of ours, and the desktop app must
   *  not launch a browser at a consent page nobody here asked for. */
  started: boolean
  /** The address already handed over, so an effect that runs twice for one
   *  delivery (StrictMode) opens the browser once. */
  handed: string
}

function closeQuietly(win: Window | null): void {
  try {
    if (win && !win.closed) win.close()
  } catch {
    // A tab that is no longer ours to close stays with the user.
  }
}

/** An opened tab would sit on a bare about:blank for several seconds, which reads
 *  as a misfire. The document is same-origin by construction (this module just
 *  created it), and it is written as TEXT, so a translated name never becomes
 *  nodes. `color-scheme` lets the browser pick colours that fit the theme. */
function describeTab(tab: Window, provider: string): void {
  const body = tab.document.body
  if (!body) return
  const label = i18nT('pages.connectionsPage.opening', { provider })
  tab.document.title = label
  body.setAttribute(
    'style',
    'margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;'
    + 'color-scheme:light dark;font:14px system-ui,-apple-system,sans-serif',
  )
  body.textContent = label
}

export function useConnectionsPageTabs(rows: SignInTabRow[]) {
  const held = useRef(new Map<string, HeldTab>())
  const [tabs, setTabs] = useState<Record<string, SignInTab>>({})
  const mark = useCallback((slug: string, next: SignInTab) => {
    setTabs(current => (current[slug] ?? 'none') === next ? current : { ...current, [slug]: next })
  }, [])

  /** Call inside the click that starts a sign-in, before anything asynchronous. */
  const open = useCallback((slug: string, provider: string) => {
    const before = held.current.get(slug)
    closeQuietly(before?.tab ?? null)
    if (isElectron) {
      // Every window.open there is arbitrated by the main process, which denies a
      // blank target. The address goes to the default browser when it arrives.
      held.current.set(slug, { tab: null, started: true, handed: '' })
      return
    }
    let tab: Window | null = null
    try {
      // `noopener` is NOT passed: it makes window.open return null, and the handle
      // is the feature. The reference it would remove is cut on the next line,
      // while the tab is still the blank same-origin document this call made.
      tab = window.open('', '_blank')
      if (tab) tab.opener = null
    } catch {
      tab = null
    }
    if (tab) describeTab(tab, provider)
    held.current.set(slug, { tab, started: true, handed: '' })
    mark(slug, tab ? 'open' : 'refused')
  }, [mark])

  const rowsRef = useRef(rows)
  rowsRef.current = rows
  const key = rows.map(row => `${row.slug}|${row.waiting}|${row.starting}|${row.approvalUrl}`).join('\n')
  useEffect(() => {
    for (const row of rowsRef.current) {
      const entry = held.current.get(row.slug)
      // Delivery first, so a render that both brings the address and ends the
      // attempt leaves nothing for the reclaim below to close.
      if (entry && row.approvalUrl) {
        if (isElectron) {
          if (entry.started && entry.handed !== row.approvalUrl) {
            entry.handed = row.approvalUrl
            try {
              // The main process opens the default browser and DENIES the in-app
              // window, so the null return is this path's success shape.
              window.open(row.approvalUrl, '_blank', 'noopener,noreferrer')
            } catch {
              // Nothing to recover: the card's own link holds the address.
            }
            mark(row.slug, 'external')
          }
        } else if (entry.tab) {
          const tab = entry.tab
          entry.tab = null
          let sent = false
          try {
            if (!tab.closed) {
              tab.location.href = row.approvalUrl
              sent = true
            }
          } catch {
            sent = false
          }
          // A tab the user closed is not reopened; the card's link is the way back.
          if (!sent) mark(row.slug, 'refused')
        }
      }
      // While the request runs, or the sign-in waits, an address can still come.
      // Any other resting place means none will: the blank tab is taken back and
      // the attempt's outcome does not outlive it.
      if (row.waiting || row.starting) continue
      if (entry) {
        closeQuietly(entry.tab)
        held.current.delete(row.slug)
      }
      mark(row.slug, 'none')
    }
  }, [key, mark])

  // A tab still held at unmount is still blank (delivery lets go of it), so this
  // never closes a page the user is working in.
  useEffect(() => {
    const map = held.current
    return () => {
      for (const entry of map.values()) closeQuietly(entry.tab)
      map.clear()
    }
  }, [])

  return { open, tabOf: (slug: string): SignInTab => tabs[slug] ?? 'none' }
}
