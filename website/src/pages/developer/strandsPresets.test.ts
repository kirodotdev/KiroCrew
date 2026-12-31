/**
 * The preset data's own claims: every shipped vendor row carries its last live
 * check, a check two Strands releases old reads as unverified, and every base URL
 * joined with its SDK's path names the vendor's endpoint once (no `/v1/v1`).
 */
import { describe, expect, it } from 'vitest'

import {
  CUSTOM_PRESET_ID,
  findStrandsPreset,
  STRANDS_PRESETS,
  STRANDS_RELEASES,
  strandsPresetEndpoints,
  strandsPresetUnverified,
  type StrandsPreset,
} from './strandsPresets'
import { STRANDS_WIRES, wireTakesBaseUrl } from './strandsProviders'

const vendor = (over: Partial<StrandsPreset>): StrandsPreset => ({
  id: 'v',
  name: 'Vendor',
  wire: 'openai-chat',
  baseUrls: ['https://api.example.com/v1'],
  models: ['m'],
  lastVerified: { date: '2026-12-14', crewVersion: '1.0.0', strandsVersion: STRANDS_RELEASES[STRANDS_RELEASES.length - 1] },
  ...over,
})

describe('strandsPresets', () => {
  it('starts with Custom and has unique ids', () => {
    expect(STRANDS_PRESETS[0].id).toBe(CUSTOM_PRESET_ID)
    const ids = STRANDS_PRESETS.map(p => p.id)
    expect(new Set(ids).size).toBe(ids.length)
  })

  it('ships a vendor row only with its live check, on a known release', () => {
    for (const p of STRANDS_PRESETS.filter(p => p.id !== CUSTOM_PRESET_ID)) {
      expect(p.lastVerified, p.id).not.toBeNull()
      expect(STRANDS_RELEASES, p.id).toContain(p.lastVerified!.strandsVersion)
      expect(p.lastVerified!.date, p.id).toMatch(/^\d{4}-\d{2}-\d{2}$/)
    }
  })

  it('gives a base URL exactly to the wires that send to one', () => {
    for (const p of STRANDS_PRESETS.filter(p => p.id !== CUSTOM_PRESET_ID)) {
      expect(STRANDS_WIRES, p.id).toContain(p.wire)
      expect(p.baseUrls.length > 0, p.id).toBe(wireTakesBaseUrl(p.wire))
      for (const url of p.baseUrls) expect(url, p.id).toMatch(/^https:\/\/[^/@#]+(\/[^#]*)?$/)
    }
  })

  it('joins every base URL with its SDK path into one endpoint path', () => {
    for (const p of STRANDS_PRESETS) {
      for (const url of strandsPresetEndpoints(p)) {
        expect(url, p.id).not.toMatch(/\/v1\/v1\//)
        expect(url, p.id).not.toMatch(/[^:]\/\//)
      }
    }
  })

  it('catches an Anthropic base URL that already ends in /v1', () => {
    const bad = vendor({ wire: 'anthropic', baseUrls: ['https://api.example.com/anthropic/v1'] })
    expect(strandsPresetEndpoints(bad)).toEqual(['https://api.example.com/anthropic/v1/v1/messages'])
    const good = vendor({ wire: 'anthropic', baseUrls: ['https://api.example.com/anthropic/'] })
    expect(strandsPresetEndpoints(good)).toEqual(['https://api.example.com/anthropic/v1/messages'])
  })

  it('reads a check two releases old as unverified, one release old as fine', () => {
    const at = (strandsVersion: string) =>
      vendor({ lastVerified: { date: '2026-01-01', crewVersion: '1', strandsVersion } })
    const releases = ['0.6.0', '0.7.0', '0.8.0']
    expect(strandsPresetUnverified(at('0.8.0'), releases)).toBe(false)
    expect(strandsPresetUnverified(at('0.7.0'), releases)).toBe(false)
    expect(strandsPresetUnverified(at('0.6.0'), releases)).toBe(true)
    expect(strandsPresetUnverified(at('0.5.0'), releases)).toBe(true)
    expect(strandsPresetUnverified(vendor({ lastVerified: null }))).toBe(false)
  })

  it('reads an unknown id as Custom', () => {
    expect(findStrandsPreset('gone').id).toBe(CUSTOM_PRESET_ID)
  })
})
