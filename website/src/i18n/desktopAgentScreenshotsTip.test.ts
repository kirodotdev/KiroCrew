/**
 * Settings > Computer Use shows two screenshot switches: Attach screenshots for
 * every chat, and the desktop agent's own one in its setup card. The desktop
 * agent's tip tells them apart by naming the other switch by its label and the
 * desktop agent by its name (`desktopAgent.ask`), in every shipped locale. The
 * generated pseudolocale pads every value, so it is skipped.
 */

import { describe, it, expect } from 'vitest'

import { CATALOGS } from './catalogs'
import { SUPPORTED_LANGUAGES } from './languages'

const GENERATED = new Set(SUPPORTED_LANGUAGES.filter(l => l.devOnly).map(l => l.code))

type Translation = {
  desktopAgent: { ask: string; card: Record<string, string> }
  pages: { settings: { computerUsePanel: Record<string, string> } }
}

describe('the desktop agent screenshots tip names the other switch', () => {
  const shipped = Object.keys(CATALOGS).filter(code => !GENERATED.has(code))

  it.each(shipped)('%s: screenshots_tip names Attach screenshots and the desktop agent', code => {
    const translation = CATALOGS[code].translation as unknown as Translation
    const tip = translation.desktopAgent.card.screenshots_tip
    expect(tip).toContain(translation.pages.settings.computerUsePanel.attach_screenshots)
    expect(tip).toContain(translation.desktopAgent.ask)
  })
})
