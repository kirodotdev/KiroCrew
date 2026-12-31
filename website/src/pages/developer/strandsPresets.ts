/**
 * Presets for the Strands provider list: a vendor's wire, base URL and suggested
 * models, so adding a provider takes a key and nothing else.
 *
 * A row ships only after its live check passed: one chat turn with two tool
 * rounds approved through Crew's gate, plus a turn that reads history back, with
 * the capture committed under `test/fixtures/acp_frames/strands/`
 * (`docs/request-for-change/rfc-strands-user-providers.md`, "Presets"). Vendors
 * with no passed check stay reachable through Custom.
 *
 * The gateway keys its per-preset flags (field drops, thinking fields, auth
 * style) by the same preset id (`acp/harness/strands_presets.py`), so the flags
 * stay out of this file and a parity test holds the two id lists together.
 */

import type { StrandsWire } from './strandsProviders'

/** When a preset last passed its live check, and on what. */
export interface StrandsPresetCheck {
  /** `YYYY-MM-DD`. */
  date: string
  crewVersion: string
  /** The Strands CLI release the check ran on; one of `STRANDS_RELEASES`. */
  strandsVersion: string
}

export interface StrandsPreset {
  /** Also the gateway's flag-table key. */
  id: string
  /** The vendor's own name. Not translated. Custom's comes from the catalog. */
  name: string
  wire: StrandsWire
  /** The first is filled in; the rest are offered (a region's or a country's
   *  endpoint). Empty for the built-in wires and for Custom. */
  baseUrls: readonly string[]
  /** Suggested model ids. Free text in the entry. */
  models: readonly string[]
  /** Null only for Custom, which has no vendor to check. */
  lastVerified: StrandsPresetCheck | null
}

/** The id of the row that fills nothing in. */
export const CUSTOM_PRESET_ID = 'custom'

/**
 * Every Strands CLI release Crew has pinned, oldest first. A pin bump appends its
 * release, and a backend test holds the last one to `STRANDS_VERIFIED_VERSION`.
 */
export const STRANDS_RELEASES: readonly string[] = ['0.6.0', '0.7.0', '0.7.1']

/** Custom first, then the vendors in the order the picker lists them. */
export const STRANDS_PRESETS: readonly StrandsPreset[] = [
  { id: CUSTOM_PRESET_ID, name: '', wire: 'openai-chat', baseUrls: [], models: [], lastVerified: null },
  {
    id: 'deepseek',
    name: 'DeepSeek',
    wire: 'openai-responses',
    baseUrls: ['https://api.deepseek.com'],
    models: ['deepseek-chat', 'deepseek-reasoner', 'deepseek-flash', 'deepseek-v4-pro'],
    lastVerified: { date: '2026-12-25', crewVersion: '0.18.0', strandsVersion: '0.7.0' },
  },
]

/** The preset *id* names, or Custom for an unknown one. */
export function findStrandsPreset(id: string): StrandsPreset {
  return STRANDS_PRESETS.find(p => p.id === id) ?? STRANDS_PRESETS[0]
}

/**
 * Whether *preset*'s last check is too old to trust: it ran two or more Strands
 * releases before the current one (the last of *releases*), or on a release the
 * list does not know. Custom is never stale.
 */
export function strandsPresetUnverified(preset: StrandsPreset, releases: readonly string[] = STRANDS_RELEASES): boolean {
  if (!preset.lastVerified) return false
  const ran = releases.indexOf(preset.lastVerified.strandsVersion)
  return ran < 0 || releases.length - 1 - ran >= 2
}

/** The paths each wire's SDK appends to the base URL. */
const WIRE_PATHS: Partial<Record<StrandsWire, readonly string[]>> = {
  'openai-responses': ['/responses'],
  'openai-chat': ['/chat/completions'],
  // The Anthropic SDK appends `/v1/messages` itself, so a base URL that already
  // ends in `/v1` would send to `/v1/v1/messages`.
  anthropic: ['/v1/messages'],
}

/** The request URLs *preset*'s SDK would send to, one per base URL and path. */
export function strandsPresetEndpoints(preset: StrandsPreset): string[] {
  const paths = WIRE_PATHS[preset.wire] ?? []
  return preset.baseUrls.flatMap(base => paths.map(path => base.replace(/\/+$/, '') + path))
}
