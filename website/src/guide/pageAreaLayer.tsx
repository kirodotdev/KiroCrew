/**
 * The level a guide held inside an app's page is drawn at: one element, the
 * last child of the page area (`#main-content`), that forms its own stacking
 * context above the app's content and below everything the dashboard puts
 * over the page. So whatever covers the page (a dialog, the full-screen
 * terminal, the phone's nav drawer, a side panel) covers the guide by itself,
 * and no list of those surfaces lives here.
 *
 * The dashboard's lowest cover is z-[46] (the phone nav drawer's scrim); the
 * full-screen terminal is z-[51], with `<main>` isolated under it; dialogs are
 * z-[100] and up, in roots outside the shell's own z-[1] context. z-[45] sits
 * under all of them. It takes no room in main's column (fixed, no size) and no
 * clicks (the card turns them back on). No ancestor of `<main>` has a
 * transform, filter or contain, so `position: fixed` inside it still resolves
 * against the window. It carries `data-guide-layer`, so nothing in it counts as
 * the page's own (`GUIDE_LAYER_SELECTOR`).
 */
import { useInsertionEffect, useState, type ReactNode } from 'react'
import { OverlayContainerScope } from '../components/overlayRoot'
import { GUIDE_LAYER_SELECTOR } from './probeRegistry'

export const PAGE_AREA_LAYER_CLASS = 'pointer-events-none fixed z-[45] h-0 w-0'

/** *found*, the guide's own layer (inside the page area) left out. */
export function pageParts(found: NodeListOf<HTMLElement>): HTMLElement[] {
  return Array.from(found).filter(el => !el.closest(GUIDE_LAYER_SELECTOR))
}

// One element for every guide part, so the card (z-[10003] inside it) stays
// over the outline and the app's ring (z-[10002]) whichever mounted first.
let shared: HTMLElement | null = null
let users = 0

function layer(): HTMLElement {
  if (!shared) {
    shared = document.createElement('div')
    shared.className = PAGE_AREA_LAYER_CLASS
    shared.dataset.guideLayer = ''
    shared.dataset.testid = 'guide-page-area-layer'
  }
  return shared
}

/** Draws *children*'s layers at the page area's level while *on*; off, where they were. */
export function PageAreaLayer({ on = true, children }: { on?: boolean; children: ReactNode }) {
  const [el] = useState(layer)
  useInsertionEffect(() => {
    if (!on) return
    users += 1
    const main = document.getElementById('main-content') ?? document.body
    if (el.parentNode !== main) main.appendChild(el)
    return () => {
      users -= 1
      if (users === 0) el.remove()
    }
  }, [on, el])
  return <OverlayContainerScope container={on ? el : null}>{children}</OverlayContainerScope>
}
