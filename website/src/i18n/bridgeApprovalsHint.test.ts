/**
 * The guide says how each chat app answers the note that the `bridge_approvals` feature
 * preview sends (#34821): Slack by the note's buttons, Telegram, Discord and Webex by a
 * reply. The row itself carries one short line, so the guide is where the apps are named.
 */
import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

import { i18nT } from './t'

describe('bridge_approvals preview', () => {
  it('the guide names Slack, Telegram, Discord and Webex, and never says the note has no buttons', () => {
    const guide = readFileSync(resolve(__dirname, '../../../src/kiro_crew/docs/dashboard.md'), 'utf8')
    const start = guide.indexOf(`- **${i18nT('pages.developer.featurePreviewsTab.bridge_approvals')}**:`)
    expect(start).toBeGreaterThan(0)
    const bullet = guide.slice(start, guide.indexOf('\n- **', start))
    for (const app of ['Slack', 'Telegram', 'Discord', 'Webex']) expect(bullet).toContain(app)
    expect(bullet).not.toMatch(/no buttons/)
  })
})
