// Widget kit: the host's stylesheet, `KC` runtime and chart libraries for an
// `<mcwidget>` fragment (issue #61183). A fragment opts in with a `kc` root class
// (`<div class="kc">…</div>`); one without it gets none of this and renders
// exactly as before. Only the chat widget frame (components/WidgetFrame.tsx)
// turns the kit on, through `buildSrcdoc({ widgetKit })`.
//
// What a kit fragment's document gets, in addition to what every frame has:
//   - the kit stylesheet (widgetKit.css), scoped under `.kc`;
//   - the `KC` runtime (widgetKitRuntime.js) as a host script ahead of the
//     fragment, so the fragment's own scripts can call it;
//   - d3 and Observable Plot as same-origin `<script src>`, and those two exact
//     paths in the document's CSP `script-src`, only when the fragment draws a
//     chart (it names `KC.chart` or `Plot.`).
// The sandbox, the origin model and `connect-src 'none'` do not change.
//
// This module is small and static. The stylesheet and runtime text are a
// separate chunk (widgetKitAssets.ts) the frame loads the first time a kit
// fragment is shown (hooks/useWidgetKit.ts), so the first load does not carry them.

import { frameDocumentBase, withBase } from './basePath'
import { D3_RUNTIME_PATH, PLOT_RUNTIME_PATH } from './vendorPaths'

/** The class that turns the kit on for the element that carries it. */
export const KIT_ROOT_CLASS = 'kc'

/** The kit's stylesheet and runtime text (widgetKitAssets.ts). */
export interface WidgetKitAssets {
  css: string
  runtime: string
}

/** True when inertly parsed *html* has an element with the `kc` class token. */
export function htmlUsesKit(html: string): boolean {
  const doc = new DOMParser().parseFromString(html, 'text/html')
  return Array.from(doc.querySelectorAll('[class]')).some(el => el.classList.contains(KIT_ROOT_CLASS))
}

/** True when *html* draws a chart, so its document needs d3 and Plot. */
export function htmlUsesCharts(html: string): boolean {
  return html.includes('KC.chart') || html.includes('Plot.')
}

/** The chart libraries' served paths under this build's base, d3 first (Plot's
 *  UMD build reads the `d3` global). Never the relayed pane's base: the paths are
 *  written into the frame document (see frameDocumentBase). */
export function chartScriptPaths(): string[] {
  const base = frameDocumentBase()
  return [withBase(D3_RUNTIME_PATH, base), withBase(PLOT_RUNTIME_PATH, base)]
}

/** What `buildSrcdoc` adds for *html* when the kit is on: nothing for a fragment
 *  without the root class, else the kit and, when it draws a chart, the chart
 *  script URLs on *scriptOrigin*. */
export function widgetKitPlan(
  html: string,
  assets: WidgetKitAssets | undefined,
  scriptOrigin: string,
): { assets: WidgetKitAssets; chartScripts: string[] } | null {
  if (!assets || !htmlUsesKit(html)) return null
  return {
    assets,
    chartScripts: htmlUsesCharts(html) ? chartScriptPaths().map(path => scriptOrigin + path) : [],
  }
}

export type WidgetKitPlan = NonNullable<ReturnType<typeof widgetKitPlan>>

/** Adds the kit stylesheet to *doc*'s head and the `KC` runtime to its body,
 *  where the page is about to go. Text assignment only: no page content is
 *  interpolated. */
export function appendWidgetKit(doc: Document, plan: WidgetKitPlan, hostScript: () => HTMLScriptElement): void {
  const style = doc.createElement('style')
  style.textContent = plan.assets.css
  doc.head.appendChild(style)
  const runtime = hostScript()
  // The runtime text is ours and holds no `</script`; escaping here would only
  // hide a regression the widgetKit test catches.
  runtime.textContent = plan.assets.runtime
  doc.body.appendChild(runtime)
}

/** The chart libraries' `<script src>` tags, written into the serialized head
 *  after the Tailwind runtime's (a live element would make happy-dom fetch it).
 *  `crossorigin="anonymous"` for the same Private Network Access reason as that
 *  tag. Static host strings: the URLs are the dashboard origin plus our paths. */
export function chartScriptTags(plan: WidgetKitPlan | null, nonce: string): string {
  if (!plan) return ''
  const doc = document.implementation.createHTMLDocument('')
  return plan.chartScripts.map(src => {
    const script = doc.createElement('script')
    script.setAttribute('src', src)
    script.setAttribute('crossorigin', 'anonymous')
    if (nonce) script.setAttribute('nonce', nonce)
    return script.outerHTML
  }).join('')
}
