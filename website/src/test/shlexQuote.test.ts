/**
 * `shlexQuote` must print the same bytes as Python's `shlex.quote`, because the
 * gateway builds the reaper install command with `shlex.join` and the deploy
 * page builds the same command in the browser.
 */
import { describe, it, expect } from 'vitest'

import { shlexQuote } from '../utils/posixQuote'

// Each expected value is `shlex.quote(value)` from CPython 3.12.
const PYTHON_SHLEX_QUOTE: Array<[string, string]> = [
  ['default', 'default'],
  ['us-east-1', 'us-east-1'],
  ['@%+=:,./-_Az9', '@%+=:,./-_Az9'],
  ['', "''"],
  ['my prof', "'my prof'"],
  ['us-east-1;x', "'us-east-1;x'"],
  ["it's", `'it'"'"'s'`],
  ["'", `''"'"''`],
  ['a$b', "'a$b'"],
  ['x`id`', "'x`id`'"],
  ['$(rm -rf ~)', "'$(rm -rf ~)'"],
  ['é', "'é'"],
  ['tab\there', "'tab\there'"],
  ['new\nline', "'new\nline'"],
]

describe('shlexQuote', () => {
  it.each(PYTHON_SHLEX_QUOTE)('quotes %j as Python does', (value, expected) => {
    expect(shlexQuote(value)).toBe(expected)
  })
})
