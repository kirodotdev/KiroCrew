import { useEffect, useState } from 'react'
import { registerModuleStateReset, settleInThisTest } from '../lib/moduleStateReset'
import { ICON_ATTRIBUTE } from '../lib/widgetIconName'
import { inlineLucideIcons } from '../lib/widgetIcons'
import { widgetIconRegistryLoader } from '../lib/widgetIconRegistry'

/** Swaps a widget's `[data-lucide]` elements for SVG in a frame document. */
export type IconInliner = (root: ParentNode, doc: Document) => void

// The icons come from lucide-react's whole namespace, which only the app-sdk
// shared-module registry may import (scripts/lib/lucideDeepImports.mjs). That
// registry is its own chunk, loaded on demand through the loader the dashboard
// entry registers (lib/widgetIconRegistry.ts) the first time a widget names an
// icon. Successful loads are shared by every frame.
type LoadState = 'idle' | 'pending' | 'ready' | 'failed'
let state: LoadState = 'idle'
let inliner: IconInliner | null = null
const listeners = new Set<() => void>()

function notify(): void {
  for (const listener of listeners) listener()
}

function load(): void {
  if (state === 'pending' || state === 'ready') return
  state = 'pending'
  notify()
  // The small SVG builder is static; only the icon registry needs a chunk.
  const loadRegistry = widgetIconRegistryLoader()
  const loading = loadRegistry ? loadRegistry() : Promise.reject(new Error('no widget icon registry loader'))
  settleInThisTest(loading).then(registry => {
    const icons = window.__kirocrew_modules?.['lucide-react']?.icons
    if (!registry || !icons) throw new Error('widget icons failed to load')
    inliner = (root, doc) => { inlineLucideIcons(icons, root, doc) }
    state = 'ready'
    notify()
  }).catch(() => {
    // A failed load leaves icons blank; another mount can try again.
    state = 'failed'
    notify()
  })
}

/** Test seam: the icon module is not loaded, as at page load. */
function __resetWidgetIconsForTests(): void {
  state = 'idle'
  inliner = null
  listeners.clear()
}
registerModuleStateReset(__resetWidgetIconsForTests)

/** True when *html* names a Lucide icon, so its frame needs the inliner. */
export function htmlNamesIcons(html: string): boolean {
  return html.replace(/[A-Z]/g, c => c.toLowerCase()).includes(ICON_ATTRIBUTE)
}

/** Whether a frame for a widget that does (`needed`) or does not name icons can
 * be built yet, and the inliner to build it with. A widget naming no icon is
 * ready at once and never loads the module. */
export function useWidgetIconInliner(needed: boolean): { ready: boolean; inline?: IconInliner } {
  const [result, setResult] = useState<{ ready: boolean; inline?: IconInliner }>({ ready: false })
  useEffect(() => {
    if (!needed) return
    const settle = () => {
      if (state !== 'ready' && state !== 'failed') return
      const settled = inliner ? { ready: true, inline: inliner } : { ready: true }
      // A later retry must neither hide nor rebuild an existing frame.
      setResult(previous => previous.ready ? previous : settled)
    }
    listeners.add(settle)
    load()
    settle()
    return () => { listeners.delete(settle) }
  }, [needed])
  return needed ? result : { ready: true }
}
