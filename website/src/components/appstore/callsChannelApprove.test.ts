import { describe, expect, it } from 'vitest'

import { callsChannelApprove } from './TrustAppModal'

// The same rows as `test/test_app_cli_session_approval_consent.py`, which also holds
// them to the gateway's own matcher.
const ADMITS = [
  '/api', '/api/*', '*', '/api/channels', '/api/channels/*', '/api/channels/*/agents/*/approve',
  '/api/channels/ab12cd34/agents/ef56ab78/approve', '=/api/channels/ab12cd34/agents/ef56ab78/approve',
  '/api/channels/ab12cd34', '/api/chan*', '/api/channels/ab*', '/api/channels/ab12cd34*', '/api/channels/*/agents',
  '/api/channels/*/agents/*', '/api/channels/*/agents/ef*', '/api/*/ab12cd34/agents/ef56ab78/approve', '/*/channels',
  '/api/channels/*/agents/*/approv*', '/api/channels/ab12cd34/agents', '/api/channels/ab12cd34/agents/ef56ab78',
  ' /api/channels ', '/api/channels/*/*/ef56ab78/approve', '/api/channels/*/agents/*/*', '\u001c/api/channels',
  '/api/channels\u0085',
]
const REFUSES = [
  '/', '/api/channels/', '/api/channels/*/agents/*/approve/x', '/api/chat', '/api/channels/*/messages',
  '=/api/channels', '/api/channelsx', '/api/channels/*/agents/*/wake', '/api/channels/ab12cd34/agents/ef56ab78/wake',
  '', '/api/chat/slots/*/approve', '/api/approvals', '/api/**', '\ufeff/api/channels', '/api/channels\ufeff',
  '/api/channels/presets', '/api/channels/whatsapp', '/api/channels/whatsapp/*', '/api/channels/abc',
  '/api/channels/abc/agents/dev/approve', '=/api/channels/abc/agents/dev/approve', '/api/channels/AB12CD34',
  '/api/channels/ab12cd345*', '/api/channels/zz*', '/api/channels/**', '/api/channels/*/agents/**',
  '=/api/channels/*/agents/*/approve', '/api/channels/*/agents/dev', '/api/channels/ab12cd34\ufeff',
  '/api/channels/\ufeff',
]
const PLAIN_ADMITS = ADMITS.filter(entry => /^[!-~]+$/.test(entry))
// What Python's `str.strip()`, the gateway's reading of an entry, takes off its ends, as code
// point ranges, and what only JS `trim()` takes off. The pytest file holds the same rows to
// Python and to the gateway's matcher by run.
const STRIPPED = [
  [0x09, 0x0d], [0x1c, 0x20], [0x85, 0x85], [0xa0, 0xa0], [0x1680, 0x1680], [0x2000, 0x200a],
  [0x2028, 0x2029], [0x202f, 0x202f], [0x205f, 0x205f], [0x3000, 0x3000],
]
const ONLY_JS_TRIMS = [0xfeff]
const stripped = STRIPPED.flatMap(([first, last]) => Array.from({ length: last - first + 1 }, (_, i) => first + i))

describe('callsChannelApprove', () => {
  it.each(ADMITS)('sees the channel agent approve route in %j', (entry) => {
    expect(callsChannelApprove([entry])).toBe(true)
  })

  it.each(REFUSES)('sees no channel agent approve route in %j', (entry) => {
    expect(callsChannelApprove([entry])).toBe(false)
  })

  it('lists every code point JS trim() takes off', () => {
    const trimmed: number[] = []
    for (let code = 0; code <= 0x10ffff; code++) {
      if (String.fromCodePoint(code).trim() === '') trimmed.push(code)
    }
    expect(trimmed.filter(code => !stripped.includes(code))).toEqual(ONLY_JS_TRIMS)
    expect(trimmed.every(code => stripped.includes(code) || ONLY_JS_TRIMS.includes(code))).toBe(true)
  })

  it.each(PLAIN_ADMITS)('reads %j with an end either language takes off as the gateway reads it', (base) => {
    for (const code of stripped) {
      const char = String.fromCodePoint(code)
      expect(callsChannelApprove([char + base]), `U+${code.toString(16)} first`).toBe(true)
      expect(callsChannelApprove([base + char]), `U+${code.toString(16)} last`).toBe(true)
    }
    for (const char of ONLY_JS_TRIMS.map(code => String.fromCodePoint(code))) {
      expect(callsChannelApprove([char + base])).toBe(false)
      expect(callsChannelApprove([base + char])).toBe(false)
    }
  })

  it('skips an entry that is not a string, and reads anything but a list as none', () => {
    expect(callsChannelApprove([null, 1, {}, '/api/channels'])).toBe(true)
    expect(callsChannelApprove([null, 1, {}])).toBe(false)
    expect(callsChannelApprove({})).toBe(false)
    expect(callsChannelApprove(undefined)).toBe(false)
  })

  it('reads a list by its entries, and an empty list as none', () => {
    expect(callsChannelApprove(['/api/chat', '/api/channels'])).toBe(true)
    expect(callsChannelApprove([])).toBe(false)
  })
})
