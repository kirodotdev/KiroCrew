import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

/**
 * `process.exit()` stops V8's worker threads before it frees the heap. A background
 * compile still waiting on a main-thread GC then blocks the exit forever, after the
 * script has printed its whole report. Ending the script by setting `process.exitCode`
 * avoids it. The race is too rare to drive from a test, so this pins the exit shape:
 * a success path ends on its own, and only a failure exit (a literal non-zero code)
 * may still call `process.exit()`.
 */
const SCRIPTS = [
  'i18n-check.mjs',
  'gen-pseudolocale.mjs',
  'check-source-strings.mjs',
  'check-unit-literals.mjs',
  'check-i18n-keys.mjs',
  'i18n-codemod.mjs',
  'check-i18n-render.mjs',
  'check-phantom-classes.mjs',
  'check-restyle-ratchet.mjs',
  'patch-happy-dom-iframe.mjs',
  'patch-pierre-diffs-row-heights.mjs',
  'check-theme-colors.mjs',
  'bundle-report.mjs',
]

const exitCalls = (file: string) =>
  readFileSync(resolve(__dirname, '../../scripts', file), 'utf-8')
    .replace(/\r\n/g, '\n')
    .split('\n')
    .filter((line) => !/^\s*(\/\/|\/\*|\*)/.test(line))
    .flatMap((line) => [...line.matchAll(/process\.exit\(([^)]*)\)/g)].map((m) => m[1].trim()))

describe('website scripts end their success paths without process.exit()', () => {
  it.each(SCRIPTS)('%s calls process.exit() only with a non-zero code', (file) => {
    expect(exitCalls(file).filter((arg) => !/^[1-9]\d*$/.test(arg))).toEqual([])
  })
})
