/**
 * Nothing is covered by the offline band, and nothing covers it (#34355).
 *
 * The band is a strip portalled to <body> above every layer (shell/OfflineBand),
 * so a fixed layer anchored to the window's top would sit under it. Every such
 * layer starts below it through `--offline-band-h` (0 when no strip shows), or
 * is listed here with why its top strip holds no control: a backdrop whose
 * content is centred or at the bottom, a decoration that takes no taps, or a
 * control that starts lower than the band reaches. A new top-anchored layer
 * does one or the other, or this test fails.
 */
import { describe, it, expect } from 'vitest'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'

const SRC = join(__dirname, '..')

/** File -> how many top-anchored fixed layers in it may skip the var, and why. */
const ALLOWED: Record<string, { count: number; why: string }> = {
  'App.tsx': { count: 3, why: 'a centred modal and the two click-through theme decor slots' },
  'apps/aws-control/DrivePageFileDialogs.tsx': { count: 3, why: 'backdrops of centred dialogs' },
  // Adopted apps: their own repositories carry the change (PR Hygiene refuses a wheel-copy edit).
  'apps/aws-control/DrivePageLibrary.tsx': { count: 1, why: 'adopted app (kirocrew-app-aws-control): its library dialog starts at the top' },
  'apps/dev-fleet/DevFleetPage.tsx': { count: 1, why: 'adopted app (kirocrew-app-dev-fleet): its toast sits 0.875rem down' },
  'apps/mochi/snip/main.tsx': { count: 1, why: 'a doc comment naming the class' },
  'components/CommandPalette.tsx': { count: 1, why: 'follows the visual viewport; the panel starts 12% of its height down' },
  'components/QuickSearchSurface.tsx': { count: 1, why: 'follows the visual viewport; the panel starts 12% of its height down' },
  'components/commandBar/CommandBarOverlay.tsx': { count: 1, why: 'follows the visual viewport; the panel starts 12% of its height down' },
  'components/McpAppFrame.tsx': { count: 1, why: 'backdrop; the promoted frame is centred' },
  'components/Modal.tsx': { count: 2, why: 'backdrop and the centring layer of a centred modal' },
  'components/ShortcutsModal.tsx': { count: 1, why: 'backdrop of a centred dialog' },
  'components/SlotTagPopover.tsx': { count: 1, why: 'transparent click-catcher; the popover is anchored to its row' },
  'components/SnipOverlay.tsx': { count: 1, why: 'scrim with centred content' },
  'components/ThemeExperienceLayer.tsx': { count: 1, why: 'backdrop of a centred dialog' },
  'components/UpdateFoundModal.tsx': { count: 1, why: 'backdrop of a centred dialog' },
  'components/UpdateModal.tsx': { count: 2, why: 'centred progress screen and a centred dialog' },
  'components/WidgetFrame.tsx': { count: 1, why: 'click-outside backdrop behind an expanded widget' },
  'components/crew/ConductorModeEffect.tsx': { count: 1, why: 'click-through effect layer' },
  'components/crew/CrewEditorChunkLoading.tsx': { count: 1, why: 'centred loading scrim' },
  'components/markdown/Lightbox.tsx': { count: 4, why: 'backdrop with a centred image, and pills that start 4rem down' },
  'components/mobileConnect.tsx': { count: 2, why: 'backdrop and the centring layer of a centred card' },
  'components/ui/dialog.tsx': { count: 1, why: 'overlay of a centred dialog' },
  'pages/AppDetailPage.tsx': { count: 1, why: 'backdrop of a centred dialog' },
  'pages/AppDetailPageArt.tsx': { count: 1, why: 'backdrop of a centred dialog' },
  'pages/apps/LibraryPage.tsx': { count: 1, why: 'backdrop of a centred dialog' },
  'pages/chat-sidebar/ScrollPeekLayer.tsx': { count: 1, why: 'click-through peek layer' },
  'pages/chat/page/SessionsSidebarChrome.tsx': { count: 1, why: 'drawer backdrop' },
  'pages/chat/quickAsk/QuickAskSheet.tsx': { count: 1, why: 'bottom sheet: content at the bottom' },
  'pages/members/MateEntrance.tsx': { count: 2, why: 'click-through entrance animation' },
  'pages/members/MembersPage.tsx': { count: 2, why: 'click-through face flight and a drawer backdrop' },
  'pages/overview/memoryPage/MemoryActionSheet.tsx': { count: 1, why: 'bottom sheet: content at the bottom' },
  'pages/settings/AboutPanelGatewayUpdate.tsx': { count: 1, why: 'backdrop of a centred dialog' },
  'shell/nav/navRail.tsx': { count: 1, why: 'drawer backdrop' },
  'shell/updates/updateFlow.tsx': { count: 2, why: 'backdrops of centred dialogs' },
}

// Per line, so a class list split across a template literal's branches counts too.
const FIXED = /['"`][^'"`]*(?<![-\w])fixed(?![-\w])/
const TOP_ANCHOR = /(?<![-\w])(inset-0|inset-y-0|top-0|top-safe(?:-offset-[^\s'"`]+)?|top-\[[^\]]+\])(?=[\s'"`]|$)/

function topAnchoredWithoutBand(text: string): number {
  let n = 0
  for (const line of text.split('\n')) {
    if (line.includes('--offline-band-h')) continue
    // An overlay that follows the visual viewport sets its top inline.
    if (/top: vv\.offsetTop\b/.test(line) || (FIXED.test(line) && TOP_ANCHOR.test(line))) n++
  }
  return n
}

function sources(): string[] {
  return (readdirSync(SRC, { recursive: true }) as string[])
    .map(p => p.split('\\').join('/'))
    .filter(p => p.endsWith('.tsx') && !p.includes('.test.') && !p.includes('/stories/') && !p.startsWith('apps/mochi/src/renderer/'))
}

describe('fixed layers anchored to the window top clear the offline band', () => {
  it('each one starts below the band, or is allowed with a reason', () => {
    const found: Record<string, number> = {}
    for (const file of sources()) {
      const n = topAnchoredWithoutBand(readFileSync(join(SRC, file), 'utf8'))
      if (n) found[file] = n
    }
    const allowed = Object.fromEntries(Object.entries(ALLOWED).map(([f, a]) => [f, a.count]))
    expect(found).toEqual(allowed)
  })

  it('counts a top-anchored fixed layer, and not one that uses the band height', () => {
    expect(topAnchoredWithoutBand('<div className="fixed inset-0 z-50" />')).toBe(1)
    expect(topAnchoredWithoutBand('<div className="fixed top-safe-offset-4 right-0" />')).toBe(1)
    expect(topAnchoredWithoutBand('<div className="fixed inset-x-0 bottom-0 top-[var(--offline-band-h,0px)]" />')).toBe(0)
    expect(topAnchoredWithoutBand('<div className="absolute inset-0" />')).toBe(0)
    expect(topAnchoredWithoutBand('<div data-testid="tabs-fixed-cue" className="absolute top-0" />')).toBe(0)
    expect(topAnchoredWithoutBand("className={`fixed ${open ? 'top-safe z-[60]' : 'top-safe-offset-[42px]'} left-0`}")).toBe(1)
    expect(topAnchoredWithoutBand('style={{ top: vv.offsetTop, height: vv.height }}')).toBe(1)
  })

  it('the band publishes --offline-band-h and clears it', () => {
    const src = readFileSync(join(SRC, 'shell/OfflineBand.tsx'), 'utf8')
    expect(src).toContain("setProperty('--offline-band-h'")
    expect(src).toContain("removeProperty('--offline-band-h')")
  })
})
