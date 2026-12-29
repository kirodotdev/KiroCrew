import { describe, expect, it } from 'vitest'

import { apiPathAllowed } from '../app-sdk/scopedApi'

// The three entries a page declares to attach a machine, as the gateway's
// handlers_hosts_attach.PAGE_ENTRIES names them.
const ENTRIES = [
  '=/api/hosts/attached',
  '/api/hosts/attached/*/check',
  '/api/hosts/attached/*/detach',
] as const

describe('the attach page entries', () => {
  it.each([
    '/api/hosts/attached',
    '/api/hosts/attached/abcdef012345/check',
    '/api/hosts/attached/abcdef012345/detach',
  ])('admit %s', path => {
    expect(apiPathAllowed(ENTRIES, path)).toBe(true)
  })

  it.each([
    '/api/hosts',
    '/api/hosts/',
    '/api/hosts/attached/',
    '/api/hosts/attachedx',
    '/api/hosts/attached/abcdef012345',
    '/api/hosts/attached/abcdef012345/forget',
    '/api/hosts/attached/a/b/check',
    '/api/hosts/attached//check',
    '/api/hosts/attached/check',
    '/api/hosts/other',
    '/api/hosts/other/abcdef012345/check',
    '/api/cloud/launch',
  ])('refuse %s', path => {
    expect(apiPathAllowed(ENTRIES, path)).toBe(false)
  })
})
