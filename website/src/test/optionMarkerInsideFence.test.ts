import { readFileSync } from 'node:fs'
import path from 'node:path'

import { describe, expect, it } from 'vitest'

import { parseOptions } from '../app-sdk/protocol'
import { findOptionMarkers } from '../app-sdk/protocol/optionMarker'

// The same cases the backend's line reader is held to
// (test/test_options_marker_inside_fence.py), so the two parsers agree on each.
type FenceCase = { name: string; reply: string; options: string[]; kept: string | null }
const casesPath = path.resolve(__dirname, '../../../test/fixtures/options_marker_fence_cases.json')
const { cases } = JSON.parse(readFileSync(casesPath, 'utf-8')) as { cases: FenceCase[] }

describe('an [OPTIONS:] line inside a closed code fence is code', () => {
  it.each(cases)('$name', ({ reply, options, kept }) => {
    const parsed = parseOptions(reply)
    expect(parsed.options).toEqual(options)
    // TurnBlock's hasOptionsMarker: only a real footer makes a message a hand-back.
    expect(findOptionMarkers(reply).length > 0).toBe(options.length > 0)
    if (kept !== null) expect(parsed.text).toContain(kept)
  })
})
