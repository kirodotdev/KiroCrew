/**
 * The older-history fetch in flight starts fresh in every test.
 *
 * The pair runs in order: the first test leaves a fetch's abort claimed, and the
 * second finds nothing to abort. The second passes only because paging registers
 * its reset with `registerModuleStateReset`, which integration/setup.ts runs
 * before each test.
 */
import { describe, expect, it, vi } from 'vitest'

import { abortActiveOlderFetch, claimOlderFetchAbort } from './paging'

describe('paging older-fetch abort', () => {
  const abort = vi.fn()

  it('a test leaves an older-history fetch in flight', () => {
    claimOlderFetchAbort(abort)
  })

  it('the next test has no fetch to abort', () => {
    abortActiveOlderFetch()
    expect(abort).not.toHaveBeenCalled()
  })
})
