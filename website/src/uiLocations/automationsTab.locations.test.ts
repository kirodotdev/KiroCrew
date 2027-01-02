/**
 * The Automations tab of Customize is drawn only while its Feature Preview is on,
 * so its placement in the committed index carries that switch as a requirement:
 * find_ui names the switch instead of routing to a tab that falls back to another.
 * The other Customize tabs, which no preview gates, require nothing.
 */
import { describe, expect, it } from 'vitest'
import * as fs from 'node:fs'
import * as path from 'node:path'

interface Placement { route: string; entry_kind: string; requires: { kind: string; flag?: string; location?: string }[] }
interface Loc { id: string; placements: Placement[] }

const INDEX_FILE = path.resolve(__dirname, '../../../src/kiro_crew/docs/ui-index.generated.json')
const index = JSON.parse(fs.readFileSync(INDEX_FILE, 'utf-8')) as { locations: Loc[] }
const byId = new Map(index.locations.map(l => [l.id, l]))

describe('Customize > Automations in the UI index', () => {
  it('requires the automations preview switch', () => {
    const [placement] = byId.get('tab.capabilities.automations')!.placements
    expect(placement.route).toBe('/capabilities?tab=automations')
    expect(placement.requires).toEqual([
      { kind: 'preview_flag', flag: 'mc-preview-automations', location: 'setting:developer.automations-tab' },
    ])
  })

  it('leaves the ungated tabs without a requirement', () => {
    for (const id of ['tab.capabilities.hooks', 'tab.capabilities.workflows']) {
      expect(byId.get(id)!.placements[0].requires).toEqual([])
    }
  })
})
