/** The About hero's status pills draw their text in the text tokens.
 *
 *  Each pill is 11.5px text on a 14% tint of its own colour. The raw `--warn`
 *  and `--ok` colours are about 3.4:1 there on the light theme, under the 4.5:1
 *  that WCAG 1.4.3 asks. `--warn-text` and `--ok-text` are made for text on such
 *  a wash and equal the raw colour in the dark themes. The panel needs a
 *  gateway, an update feed and a check result to reach every pill, so this reads
 *  the line that draws each one.
 */

import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const LINES = readFileSync(resolve(__dirname, '../pages/settings/AboutPanel.tsx'), 'utf8').split('\n')

const PILLS: ReadonlyArray<readonly [testid: string, token: string]> = [
  ['hero-diverged', '--warn-text'],
  ['hero-update-available', '--warn-text'],
  ['hero-channel-move-pending', '--warn-text'],
  ['hero-up-to-date', '--ok-text'],
]

describe('About hero status pills', () => {
  it.each(PILLS)('draws %s text in %s', (testid, token) => {
    const at = LINES.findIndex(line => line.includes(`data-testid="${testid}"`))
    expect(at, `${testid} is rendered`).toBeGreaterThanOrEqual(0)
    // The style prop sits on the line above the test id.
    expect(LINES[at - 1]).toContain(`color: 'var(${token})'`)
  })

  it('draws the installed-update pill in the warn text token', () => {
    const at = LINES.findIndex(line => line.includes("'hero-update-armed'"))
    expect(at).toBeGreaterThanOrEqual(0)
    expect(LINES[at - 1]).toContain("color: 'var(--warn-text)'")
  })
})
