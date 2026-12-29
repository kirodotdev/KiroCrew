/**
 * Build the host HTML for opening a generated widget in a browser tab.
 *
 * The widget is UNTRUSTED LLM markup. A blob: URL inherits the dashboard's
 * origin, so opening the raw widget as a TOP-LEVEL document would let it
 * read/clear the dashboard's localStorage/cookies. So the popout never hosts the
 * widget directly — it hosts the same `sandbox="allow-scripts"` (null-origin)
 * iframe WidgetFrame uses in-panel, loading the widget from its own minted
 * /sandbox-doc/ URL. The widget therefore stays origin-isolated in the
 * popped-out tab too, and runs under its own document's policy rather than the
 * one a srcdoc inside this blob: page would inherit.
 *
 * This module holds ONLY machine HTML/markup (a DOCTYPE, a fixed stylesheet, an
 * iframe element) — never user-facing copy — which is why it is listed in
 * `eslint.i18n.config.js`'s no-literal-string ignore set, alongside the other
 * mochi `shared/` data/markup modules.
 */

import { POPOUT_FRAME_ATTR, appendPopoutFrameLoader } from '../../../../lib/widgetSrcdoc'

/** The frame has no `src`: the page's frame loader (a fixed same-origin file,
 * lib/popoutFrameLoader.js) sets it to the widget's minted /sandbox-doc/ URL once
 * `openMintedPopout` has it, and drops the tab's opener first. */
export function buildWidgetPopoutHtml(title?: string): string {
  // The nodes are built with DOM APIs, never by interpolating into an
  // HTML-template string: the DOM serializes the iframe and escapes its
  // attributes, so the title cannot break out. The iframe is
  // built DETACHED (never appended to a document) so serializing it can't
  // trigger a frame load. The host chrome around it is fixed, untrusted-free
  // markup — no dynamic HTML-string sink, and no inline script.
  const iframe = document.createElement('iframe')
  iframe.setAttribute('sandbox', 'allow-scripts')
  iframe.setAttribute(POPOUT_FRAME_ATTR, '')

  // Built in a detached document, so nothing loads its src here.
  const holder = document.implementation.createHTMLDocument('')
  appendPopoutFrameLoader(holder, { severOpener: true })
  const loader = holder.body.innerHTML

  let titleTag = ''
  if (title !== undefined) {
    const titleEl = document.createElement('title')
    titleEl.textContent = title
    titleTag = titleEl.outerHTML
  }

  return (
    '<!DOCTYPE html><html><head><meta charset="utf-8">' +
    titleTag +
    '<style>html,body{margin:0;height:100%}' +
    'iframe{border:0;width:100vw;height:100vh;display:block}</style>' +
    '</head><body>' +
    iframe.outerHTML +
    loader +
    '</body></html>'
  )
}
