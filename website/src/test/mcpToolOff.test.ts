import { describe, it, expect } from 'vitest'
import { offToolCount, toolIsTurnedOff } from '../lib/mcpToolOff'

// The cases mirror `tool_is_turned_off` in
// src/kiro_crew/connected_computers/mcp_filter.py (exact name, fnmatch glob,
// and a glob fnmatch does not share that covers every tool).
describe('toolIsTurnedOff', () => {
  it('matches an exact name only', () => {
    expect(toolIsTurnedOff('read_file', ['read_file'])).toBe(true)
    expect(toolIsTurnedOff('read_files', ['read_file'])).toBe(false)
  })

  it('matches `*` and `?` globs', () => {
    expect(toolIsTurnedOff('read_file', ['read_*'])).toBe(true)
    expect(toolIsTurnedOff('write_file', ['read_*'])).toBe(false)
    expect(toolIsTurnedOff('tool_a', ['tool_?'])).toBe(true)
    expect(toolIsTurnedOff('tool_ab', ['tool_?'])).toBe(false)
  })

  it('matches a `[...]` class in a glob, negated with `!`', () => {
    expect(toolIsTurnedOff('tool_a', ['tool_[ab]*'])).toBe(true)
    expect(toolIsTurnedOff('tool_c', ['tool_[ab]*'])).toBe(false)
    expect(toolIsTurnedOff('tool_c', ['tool_[!ab]*'])).toBe(true)
  })

  // Expected values are Python's fnmatch.fnmatchcase on the same input.
  it('reads class edge cases as fnmatch does, without throwing', () => {
    expect(toolIsTurnedOff('a', ['[z-a]*'])).toBe(false)
    expect(toolIsTurnedOff('a', ['[a-cz-a]*'])).toBe(true)
    expect(toolIsTurnedOff('abc', ['[]a]*'])).toBe(true)
    expect(toolIsTurnedOff('-', ['[a-]*'])).toBe(true)
    expect(toolIsTurnedOff('b', ['[a-]*'])).toBe(false)
    expect(toolIsTurnedOff('x', ['[!]x]*'])).toBe(false)
    expect(toolIsTurnedOff('a^', ['a[^]*'])).toBe(true)
  })

  it('skips an entry that is not a string', () => {
    expect(toolIsTurnedOff('read_file', [null, 'read_*'])).toBe(true)
    expect(toolIsTurnedOff('read_file', [null, 3])).toBe(false)
  })

  it('reads other characters literally and is case-sensitive', () => {
    expect(toolIsTurnedOff('a.b', ['a.*'])).toBe(true)
    expect(toolIsTurnedOff('axb', ['a.*'])).toBe(false)
    expect(toolIsTurnedOff('Read_file', ['read_*'])).toBe(false)
  })

  it('a glob with `{`, `}` or `\\` turns every tool off', () => {
    expect(toolIsTurnedOff('anything', ['{a,b}*'])).toBe(true)
    expect(toolIsTurnedOff('anything', ['a\\*'])).toBe(true)
  })

  it('a brace without a wildcard is only an exact name', () => {
    expect(toolIsTurnedOff('anything', ['{a,b}'])).toBe(false)
  })

  // A server-sent name of any length must not freeze the dashboard: a regex
  // built from this glob backtracks for seconds on this name.
  it('matches a very long tool name against a many-`*` glob quickly', () => {
    const longName = 'read'.repeat(40000)
    const start = performance.now()
    expect(toolIsTurnedOff(longName, ['*read*file*'])).toBe(false)
    expect(toolIsTurnedOff(`${longName}file`, ['*read*file*'])).toBe(true)
    expect(performance.now() - start).toBeLessThan(1000)
  })
})

describe('offToolCount', () => {
  it('counts only the listed tools that are off', () => {
    expect(offToolCount(['read', 'write'], ['write', 'gone'])).toBe(1)
  })

  it('is 0 when every off tool is no longer listed', () => {
    expect(offToolCount(['read', 'write'], ['old_a', 'old_b'])).toBe(0)
  })

  it('counts each tool a glob covers, once', () => {
    expect(offToolCount(['read_file', 'read_dir', 'write_file'], ['read_*', 'read_file'])).toBe(2)
  })

  it('counts nothing for a config value that is not a list of strings', () => {
    expect(offToolCount(['read'], undefined)).toBe(0)
    expect(offToolCount(['read'], true)).toBe(0)
    expect(offToolCount(['read'], {})).toBe(0)
    expect(offToolCount(['read'], [1, 'read'])).toBe(1)
  })
})
