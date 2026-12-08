/**
 * Export one commit's whole tree into a directory of its own, for the i18n render
 * gate's `[vs-base]` half (see `buildBaseBundle` in ../check-i18n-render.mjs).
 *
 * Every call gets a fresh directory of its own (see ./run-dirs.mjs). A name derived
 * from the commit alone is shared by every run on the same base on one host: the
 * second run's reset of that directory deletes the tree the first is still
 * building, which then fails with ENOENT or builds a half-extracted base. Nothing
 * reuses an export across runs, so a private directory costs nothing.
 *
 * On failure the directory is removed before the error is rethrown, so a caller
 * that dies on the error leaves nothing behind. On success the caller owns it.
 */
import { execFileSync } from 'node:child_process'
import { rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { makeRunDir } from './run-dirs.mjs'

export function exportBaseTree(repo, sha, { tmpRoot = tmpdir() } = {}) {
  const dir = makeRunDir('i18n-render-base', { tmpRoot })
  const tarball = join(dir, 'base.tar')
  try {
    execFileSync('git', ['archive', '--format=tar', '-o', tarball, sha], { cwd: repo, stdio: 'pipe' })
    execFileSync('tar', ['-xf', tarball, '-C', dir], { stdio: 'pipe' })
    rmSync(tarball, { force: true })
  } catch (err) {
    rmSync(dir, { recursive: true, force: true })
    throw err
  }
  return dir
}
