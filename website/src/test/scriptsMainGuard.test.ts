/**
 * Each script that is both imported and run must run its main body when the
 * checkout is reached through a symlinked directory. A guard that compares paths
 * as given exits 0 there having done nothing, which a gate's caller reads as a pass.
 */
import { spawnSync } from 'node:child_process'
import { mkdtempSync, readFileSync, readdirSync, rmSync, symlinkSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { pathToFileURL } from 'node:url'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'

import { isMain } from '../../scripts/lib/isMain.mjs'

const REPO = path.resolve(__dirname, '..', '..', '..')
const SCRIPTS = path.join(REPO, 'website', 'scripts')

/** Stops a script at its first lookup or download, before a full scan or a write. */
const STOP_EARLY = `data:text/javascript,${encodeURIComponent(
  "import fs from 'node:fs'; import { syncBuiltinESMExports } from 'node:module';"
    + 'fs.existsSync = () => false; syncBuiltinESMExports();'
    + "globalThis.fetch = async () => { throw new Error('fetch refused by the test') };",
)}`

let root: string
let link: string

beforeAll(() => {
  root = mkdtempSync(path.join(tmpdir(), 'main-guard-'))
  link = path.join(root, 'link')
  // A junction needs no privilege on Windows; POSIX ignores the type.
  symlinkSync(REPO, link, 'junction')
})

afterAll(() => {
  rmSync(root, { recursive: true, force: true })
})

type Case = { script: string; args?: string[]; stopEarly?: boolean; status: number; output: string }

const CASES: Case[] = [
  { script: 'website/scripts/check-bundle-size.mjs', args: ['missing'], status: 2, output: 'missing' },
  { script: 'website/scripts/check-chunk-cycles.mjs', args: ['missing'], status: 2, output: 'missing' },
  { script: 'website/scripts/check-en-catalog-split.mjs', args: ['missing'], status: 2, output: 'missing' },
  { script: 'website/scripts/check-i18n-strings.mjs', stopEarly: true, status: 2, output: 'cannot find eslint' },
  { script: 'website/scripts/check-phantom-classes.mjs', args: ['--test'], status: 0, output: 'probes agree' },
  { script: 'website/scripts/check-restyle-ratchet.mjs', args: ['--test'], status: 0, output: 'probes agree' },
  { script: 'website/scripts/gen-adopted-app-classes.mjs', stopEarly: true, status: 1, output: 'fetch refused by the test' },
  { script: 'website/scripts/gen-vendor-lucide.mjs', args: ['--check'], status: 0, output: 'up to date' },
  { script: 'website/scripts/i18n-translate.mjs', status: 2, output: 'i18n-translate.mjs plan' },
  { script: 'scripts/emit-symbols-manifest.mjs', stopEarly: true, status: 1, output: 'no installed Electron' },
]

describe('a script reached through a symlinked checkout runs its main body', () => {
  it.each(CASES)('$script', ({ script, args = [], stopEarly, status, output }) => {
    const res = spawnSync(
      process.execPath,
      [...(stopEarly ? ['--import', STOP_EARLY] : []), path.join(link, script), ...args],
      // spawnSync blocks the worker, so the test's own timeout cannot stop a hung child.
      { cwd: root, encoding: 'utf-8', timeout: 45_000, killSignal: 'SIGKILL' },
    )
    expect(res.error).toBeUndefined()
    expect(res.stdout + res.stderr).toContain(output)
    expect(res.status).toBe(status)
  }, 60_000)

  it('no website script compares argv[1] itself', () => {
    const files = readdirSync(SCRIPTS, { recursive: true, encoding: 'utf-8' })
      .map((f) => f.split(path.sep).join('/'))
      .filter((f) => f.endsWith('.mjs') && f !== 'lib/isMain.mjs')

    expect(files.length).toBeGreaterThan(0)
    expect(files.filter((f) => readFileSync(path.join(SCRIPTS, f), 'utf-8').includes('process.argv[1]'))).toEqual([])
  })
})

describe('isMain', () => {
  const self = pathToFileURL(path.join(SCRIPTS, 'lib', 'isMain.mjs')).href

  it.each([
    ['another program', path.join(SCRIPTS, 'i18n-translate.mjs')],
    ['an argument that is no file', path.join(SCRIPTS, 'no-such-file')],
    ['no program', undefined],
  ])('is false for %s', (_name, entry) => {
    const argv = process.argv
    process.argv = entry === undefined ? [argv[0]] : [argv[0], entry]
    try {
      expect(isMain(self)).toBe(false)
    } finally {
      process.argv = argv
    }
  })

  it('is false for a script that `node -e` imports from its own argument', () => {
    const code = "const { pathToFileURL } = await import('node:url');"
      + "await import(pathToFileURL(process.argv[1]).href); console.log('imported')"
    for (const base of [REPO, link]) {
      const script = path.join(base, 'website', 'scripts', 'check-bundle-size.mjs')
      const res = spawnSync(
        process.execPath,
        ['--input-type=module', '-e', code, script],
        { cwd: root, encoding: 'utf-8', timeout: 25_000, killSignal: 'SIGKILL' },
      )
      expect(res.error).toBeUndefined()
      expect(res.stderr).toBe('')
      expect(res.stdout.trim()).toBe('imported')
      expect(res.status).toBe(0)
    }
  }, 60_000)

  it('is true for the program itself, through a symlink or not', () => {
    const argv = process.argv
    try {
      for (const base of [REPO, link]) {
        process.argv = [argv[0], path.join(base, 'website', 'scripts', 'lib', 'isMain.mjs')]
        expect(isMain(self)).toBe(true)
      }
    } finally {
      process.argv = argv
    }
  })
})
