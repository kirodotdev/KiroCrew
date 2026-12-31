// Open a widget in its own tab, with the tab opened inside the click.
//
// Both widget pop-outs (chat's "Open in new tab", Mochi's "Open in browser")
// open a small wrapper page as a `blob:` whose one sandboxed frame loads the
// widget from its own minted `/sandbox-doc/` URL. A fetched document runs only
// under its own policy; a `srcdoc` there would inherit the dashboard's.
//
// The order is the point of this module:
//  1. `window.open` on the `blob:` runs synchronously, inside the click. An
//     engine that drops the click's activation across a network round trip
//     (WebKit) would otherwise refuse the window. Opening it on the `blob:`
//     itself, never blank then navigated, is also what the desktop shell's
//     navigation guard admits: only a window opened on a `blob:` may load one
//     (electron/window-lifecycle.js), and a blank window is denied outright.
//  2. The mint runs after the open. The wrapper page's frame loader
//     (lib/popoutFrameLoader.js, added by `appendPopoutFrameLoader`) posts a
//     ready message, and this answers it with the minted URL. A message, not a
//     reach into the tab's DOM, so the open does not depend on the two
//     documents sharing an origin.
//  3. A refused mint, or a tab that never says it is ready, closes the tab it
//     opened and reports `failed`.

import { api } from '../api/client'
import { BASE_PATH, withBase, withoutPaneBase } from './basePath'

export type PopoutOutcome = 'opened' | 'blocked' | 'failed'

/** How long the tab has to load its wrapper page and say so. */
const READY_WAIT_MS = 10_000
/** How long the `blob:` stays fetchable; the tab has loaded it well before. */
const BLOB_LIFETIME_MS = 60_000

const READY = 'kirocrew-popout:ready'
const FRAME = 'kirocrew-popout:frame'

/** Resolves true once *win* posts its ready message, false after the wait or
 *  once it is closed. Listens from the call, so a fast tab is not missed. */
function readyFrom(win: Window): Promise<boolean> {
  return new Promise((resolve) => {
    const finish = (ready: boolean) => {
      window.removeEventListener('message', onMessage)
      clearInterval(closedPoll)
      clearTimeout(timer)
      resolve(ready)
    }
    const onMessage = (e: MessageEvent) => {
      const d = e.data as { type?: unknown } | null
      if (e.source === win && d && typeof d === 'object' && d.type === READY) finish(true)
    }
    window.addEventListener('message', onMessage)
    const closedPoll = setInterval(() => { if (win.closed) finish(false) }, 250)
    const timer = setTimeout(() => finish(false), READY_WAIT_MS)
  })
}

/** Open *html* as a `blob:` page in a new tab, synchronously; null when the
 *  window is refused (a popup blocker, or a desktop shell that denies it). */
export function openBlobPopout(html: string): Window | null {
  const blob = new Blob([html], { type: 'text/html;charset=utf-8' })
  const blobUrl = URL.createObjectURL(blob)
  setTimeout(() => URL.revokeObjectURL(blobUrl), BLOB_LIFETIME_MS)
  return window.open(blobUrl, '_blank')
}

/**
 * Open *wrapperHtml* (a page holding one sandboxed iframe with no `src`, marked
 * `data-popout-frame`, and the frame loader `appendPopoutFrameLoader` adds) in a
 * new tab, then mint *srcdoc* and hand the tab the URL to load. Call it from the
 * click handler before any `await`: the open happens synchronously in the call.
 *
 * *base* is the runtime base: a relayed pane's base is scrubbed from the
 * document before the mint (as `useSandboxDoc` does), and the minted path is
 * served under it.
 */
export async function openMintedPopout(
  wrapperHtml: string,
  srcdoc: string,
  { base = BASE_PATH }: { base?: string } = {},
): Promise<PopoutOutcome> {
  // A refused window gets nothing minted for it.
  const win = openBlobPopout(wrapperHtml)
  if (!win) return 'blocked'
  const ready = readyFrom(win)
  let docUrl: string
  try {
    docUrl = (await api.sandboxDocUrl(withoutPaneBase(srcdoc, base))).url
  } catch {
    win.close()
    return 'failed'
  }
  if (!(await ready)) {
    // The person closed the tab before it was ready: nothing to show or tell.
    if (win.closed) return 'opened'
    win.close()
    return 'failed'
  }
  // Absolute: a blob: page cannot resolve a path against its own URL.
  const url = new URL(withBase(docUrl, base), window.location.origin).href
  // The tab is this document's own blob: page, so it shares this origin; an
  // opaque document's tab is opaque too, and cannot be named.
  win.postMessage({ type: FRAME, url }, self.origin === 'null' ? '*' : window.location.origin)
  return 'opened'
}
