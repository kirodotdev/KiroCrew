import { describe, it, expect, afterEach } from 'vitest'
import { execFileSync, spawn } from 'node:child_process'
import { chmodSync, existsSync, lstatSync, mkdirSync, symlinkSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, sep } from 'node:path'
import { pathToFileURL } from 'node:url'
import { exportBaseTree } from '../../scripts/lib/export-base-tree.mjs'
import { makeRunDir } from '../../scripts/lib/run-dirs.mjs'

/**
 * The i18n render gate exports the base commit's tree once per run. Two runs on
 * the same base on one host must not share that directory: the second run's
 * export would delete the tree the first is still building from.
 */
const dirs: string[] = []
afterEach(() => {
  for (const d of dirs.splice(0)) rmSync(d, { recursive: true, force: true })
})

function scratch(prefix: string) {
  const d = mkdtempSync(join(tmpdir(), prefix))
  dirs.push(d)
  return d
}

/** A one-commit repo with a `website/package.json`; returns the repo and its commit. */
function repoWithWebsite() {
  const repo = scratch('export-base-repo-')
  const git = (...args: string[]) => execFileSync('git', args, { cwd: repo, encoding: 'utf-8' }).trim()
  git('init', '-q')
  git('config', 'core.autocrlf', 'false')
  mkdirSync(join(repo, 'website'))
  writeFileSync(join(repo, 'website', 'package.json'), '{"name":"website"}\n')
  git('add', '.')
  git('-c', 'user.name=t', '-c', 'user.email=t@example.com', '-c', 'commit.gpgsign=false', 'commit', '-q', '-m', 'base')
  return { repo, sha: git('rev-parse', 'HEAD') }
}

const LIB_DIR = join(__dirname, '..', '..', 'scripts', 'lib')

const UID = process.getuid?.()
/** This user's base-export parent under `tmpRoot` (POSIX only). */
const baseParent = (tmpRoot: string) => join(tmpRoot, `i18n-render-base-${UID}`)

/** Every base export left under `tmpRoot`: inside this user's parent, or made beside it by the fallback. */
function runDirs(tmpRoot: string) {
  const left: string[] = []
  for (const name of readdirSync(tmpRoot).filter(n => n.startsWith('i18n-render-base-'))) {
    if (join(tmpRoot, name) === baseParent(tmpRoot)) left.push(...readdirSync(baseParent(tmpRoot)))
    else left.push(name)
  }
  return left
}

/** A private parent planted the way makeRunDir makes one, so the umask cannot add group write. */
function plantParent(parent: string) {
  mkdirSync(parent, { mode: 0o700 })
  chmodSync(parent, 0o700)
}

/** Above every OS's pid range, so it is never alive. */
const DEAD_PID = 2147483647

const IDLE = ['setInterval(() => {}, 1000)']

/**
 * Start a node child that exports `sha`, registers the export for cleanup the way
 * the render gate does, prints its path and then runs `tail` (by default it idles
 * until signalled). The child leads its own process group, so a test can signal
 * the group the way a terminal or a CI cancel does.
 */
async function exportInChild(repo: string, sha: string, tmpRoot: string, tail: string[] = IDLE) {
  const script = join(scratch('export-base-child-'), 'child.mjs')
  writeFileSync(script, [
    `import { execFileSync, spawnSync } from 'node:child_process'`,
    `import { exportBaseTree } from ${JSON.stringify(pathToFileURL(join(LIB_DIR, 'export-base-tree.mjs')).href)}`,
    `import { registerTempDir, exitIfChildSignalled } from ${JSON.stringify(pathToFileURL(join(LIB_DIR, 'temp-dirs.mjs')).href)}`,
    `const dir = exportBaseTree(${JSON.stringify(repo)}, ${JSON.stringify(sha)}, { tmpRoot: ${JSON.stringify(tmpRoot)} })`,
    'registerTempDir(dir)',
    'process.stdout.write(dir + "\\n")',
    ...tail,
  ].join('\n'))
  const child = spawn(process.execPath, [script], { cwd: tmpRoot, stdio: ['ignore', 'pipe', 'pipe'], detached: true })
  const exited = new Promise<number | null>(resolve => child.on('exit', code => resolve(code)))
  let printed = ''
  const waiters: Array<{ line: string, resolve: () => void }> = []
  child.stdout.on('data', chunk => {
    printed += chunk
    for (const waiter of waiters.filter(w => printed.split('\n').includes(w.line))) waiter.resolve()
  })
  /** Resolves once the child (or a grandchild sharing its stdout) has printed `line`, before or after this call. */
  const printedLine = (line: string) => new Promise<void>((resolve, reject) => {
    if (printed.split('\n').includes(line)) return resolve()
    waiters.push({ line, resolve })
    child.on('exit', code => reject(new Error(`child exited ${code} before printing ${line}`)))
  })
  await withinTenSeconds(new Promise<void>((resolve, reject) => {
    child.stdout.on('data', () => { if (printed.includes('\n')) resolve() })
    child.on('exit', code => reject(new Error(`child exited ${code} before exporting`)))
  }), 'child did not export')
  const dir = printed.split('\n')[0]
  return { child, dir, exited, printedLine }
}

function withinTenSeconds<T>(promise: Promise<T>, what: string) {
  return Promise.race([
    promise,
    new Promise<never>((_, reject) => setTimeout(() => reject(new Error(`${what} within 10s`)), 10_000)),
  ])
}

/** SIGKILL the child's whole group, grandchildren included; a group already gone is fine. */
function killGroup(pid: number | undefined) {
  if (pid === undefined) return
  try { process.kill(-pid, 'SIGKILL') } catch { /* already gone */ }
}

describe.skipIf(process.platform === 'win32')('registerTempDir on a signal', () => {
  // Windows has no catchable SIGTERM: `kill` there ends the process outright.
  it.each([['SIGTERM', 143], ['SIGINT', 130], ['SIGHUP', 129], ['SIGQUIT', 131]] as const)(
    'removes the export when the run gets %s, and exits %i',
    async (signal, expectedCode) => {
      const { repo, sha } = repoWithWebsite()
      const tmpRoot = scratch('export-base-tmp-')
      const { child, dir, exited } = await exportInChild(repo, sha, tmpRoot)
      try {
        expect(existsSync(join(dir, 'website', 'package.json'))).toBe(true)
        child.kill(signal)
        expect(await withinTenSeconds(exited, 'child did not exit')).toBe(expectedCode)
        expect(runDirs(tmpRoot)).toEqual([])
      } finally {
        killGroup(child.pid)
      }
    },
    20_000,
  )

  it('ends with the signal\'s code when the group is signalled while a spawnSync child runs', async () => {
    const { repo, sha } = repoWithWebsite()
    const tmpRoot = scratch('export-base-tmp-')
    const grandchild = `process.stdout.write('grandchild started\\n'); setTimeout(() => {}, 60000)`
    const { child, exited, printedLine } = await exportInChild(repo, sha, tmpRoot, [
      // The grandchild writes straight to the child's stdout, so the test sees it start.
      `const res = spawnSync(process.execPath, ['-e', ${JSON.stringify(grandchild)}], { stdio: ['ignore', 'inherit', 'inherit'] })`,
      // The render gate's own shape: a failed child is a die(), exit 2.
      'exitIfChildSignalled(res)',
      'process.exit(2)',
    ])
    try {
      await withinTenSeconds(printedLine('grandchild started'), 'grandchild did not start')
      process.kill(-child.pid!, 'SIGTERM')
      expect(await withinTenSeconds(exited, 'child did not exit')).toBe(143)
      expect(runDirs(tmpRoot)).toEqual([])
    } finally {
      killGroup(child.pid)
    }
  }, 20_000)

  // A heap OOM ends in SIGABRT, which would also write a core dump on hosts that keep
  // them, so the cases use crash signals that dump nothing: the helper treats every
  // signal outside its cancel set the same way.
  it.each(['SIGKILL', 'SIGUSR2'] as const)(
    'reports a spawnSync child that crashed with %s as a failure, with its output, when the run itself was not signalled',
    async (crash) => {
      const { repo, sha } = repoWithWebsite()
      const tmpRoot = scratch('export-base-tmp-')
      const grandchild = `process.stderr.write('FATAL ERROR: heap out of memory\\n'); process.kill(process.pid, ${JSON.stringify(crash)})`
      const { child, exited, printedLine } = await exportInChild(repo, sha, tmpRoot, [
        `const res = spawnSync(process.execPath, ['-e', ${JSON.stringify(grandchild)}], { encoding: 'utf-8' })`,
        // The render gate's own shape: print the child's output tail, then die(), exit 2.
        'process.stdout.write(res.stderr)',
        'exitIfChildSignalled(res)',
        'process.exit(2)',
      ])
      try {
        await withinTenSeconds(printedLine('FATAL ERROR: heap out of memory'), 'tail was not printed')
        expect(await withinTenSeconds(exited, 'child did not exit')).toBe(2)
        expect(runDirs(tmpRoot)).toEqual([])
      } finally {
        killGroup(child.pid)
      }
    },
    20_000,
  )

  it('ends with the signal\'s code when an execFileSync child is killed by a signal', async () => {
    const { repo, sha } = repoWithWebsite()
    const tmpRoot = scratch('export-base-tmp-')
    const { child, exited } = await exportInChild(repo, sha, tmpRoot, [
      'try {',
      `  execFileSync(process.execPath, ['-e', 'process.kill(process.pid, "SIGTERM")'])`,
      '} catch (err) {',
      '  exitIfChildSignalled(err)',
      '}',
      'process.exit(2)',
    ])
    try {
      expect(await withinTenSeconds(exited, 'child did not exit')).toBe(143)
      expect(runDirs(tmpRoot)).toEqual([])
    } finally {
      killGroup(child.pid)
    }
  }, 20_000)
})

describe('exportBaseTree', () => {
  it('gives two runs on the same base their own trees, so one never deletes the other\'s', () => {
    const { repo, sha } = repoWithWebsite()
    const tmpRoot = scratch('export-base-tmp-')

    const first = exportBaseTree(repo, sha, { tmpRoot })
    const second = exportBaseTree(repo, sha, { tmpRoot })

    expect(second).not.toBe(first)
    // The first run is still building from its tree when the second one exports.
    expect(readFileSync(join(first, 'website', 'package.json'), 'utf-8')).toBe('{"name":"website"}\n')
    expect(readFileSync(join(second, 'website', 'package.json'), 'utf-8')).toBe('{"name":"website"}\n')
    expect(existsSync(join(first, 'base.tar'))).toBe(false)
  })

  it.skipIf(process.platform === 'win32')('names its directory after this run and removes the leftovers of runs that died without cleaning up', () => {
    const { repo, sha } = repoWithWebsite()
    const tmpRoot = scratch('export-base-tmp-')
    const parent = baseParent(tmpRoot)
    plantParent(parent)
    const dead = join(parent, `${DEAD_PID}-abc123`)
    const live = join(parent, `${process.ppid}-def456`)
    const foreign = join(parent, 'not-a-run')
    for (const d of [dead, live, foreign]) mkdirSync(join(d, 'website'), { recursive: true })

    const dir = exportBaseTree(repo, sha, { tmpRoot })

    expect(dir.startsWith(join(parent, `${process.pid}-`))).toBe(true)
    expect(existsSync(dead)).toBe(false)
    expect(existsSync(live)).toBe(true)
    expect(existsSync(foreign)).toBe(true)
  })

  it('removes its directory when the export fails', () => {
    const { repo } = repoWithWebsite()
    const tmpRoot = scratch('export-base-tmp-')

    expect(() => exportBaseTree(repo, '0'.repeat(40), { tmpRoot })).toThrow()
    expect(runDirs(tmpRoot)).toEqual([])
  })
})

describe.skipIf(process.platform === 'win32')('makeRunDir only sweeps a parent it proves is this user\'s', () => {
  const KIND = 'i18n-render-head'
  /** This user's parent, and the shared un-suffixed name, so a sweep that skips the per-user parent is caught too. */
  const candidateParents = (tmpRoot: string) => [join(tmpRoot, `${KIND}-${UID}`), join(tmpRoot, KIND)]

  it('ignores a parent that is a symlink: the link\'s target is untouched and the run still gets a directory', () => {
    const tmpRoot = scratch('run-dirs-tmp-')
    const elsewhere = scratch('run-dirs-elsewhere-')
    const victim = join(elsewhere, `${DEAD_PID}-precious`)
    mkdirSync(join(victim, 'data'), { recursive: true })
    for (const parent of candidateParents(tmpRoot)) symlinkSync(elsewhere, parent)

    const dir = makeRunDir(KIND, { tmpRoot })

    expect(existsSync(join(victim, 'data'))).toBe(true)
    expect(dir.startsWith(elsewhere)).toBe(false)
    expect(lstatSync(dir).isDirectory()).toBe(true)
  })

  it('ignores a parent owned by another uid: no sweep, and the run still gets a directory', () => {
    const tmpRoot = scratch('run-dirs-tmp-')
    const parents = candidateParents(tmpRoot)
    const dead = parents.map(parent => join(parent, `${DEAD_PID}-left`))
    for (const [i, parent] of parents.entries()) { plantParent(parent); mkdirSync(dead[i]) }
    const otherOwner = (p: string) => Object.assign(lstatSync(p), { uid: UID! + 1 })

    const dir = makeRunDir(KIND, { tmpRoot, lstat: otherOwner })

    expect(dead.map(d => existsSync(d))).toEqual([true, true])
    expect(parents.some(parent => dir.startsWith(parent + sep))).toBe(false)
    expect(lstatSync(dir).isDirectory()).toBe(true)
  })

  it('ignores a parent that group or others can write: no sweep, and the run still gets a directory', () => {
    const tmpRoot = scratch('run-dirs-tmp-')
    const parents = candidateParents(tmpRoot)
    const dead = parents.map(parent => join(parent, `${DEAD_PID}-left`))
    for (const [i, parent] of parents.entries()) { plantParent(parent); mkdirSync(dead[i]); chmodSync(parent, 0o777) }

    const dir = makeRunDir(KIND, { tmpRoot })

    expect(dead.map(d => existsSync(d))).toEqual([true, true])
    expect(parents.some(parent => dir.startsWith(parent + sep))).toBe(false)
    expect((lstatSync(parents[0]).mode & 0o777)).toBe(0o777)
  })

  it('gives two users two parents', () => {
    const tmpRoot = scratch('run-dirs-tmp-')
    const asOwner = (uid: number) => (p: string) => Object.assign(lstatSync(p), { uid })

    const a = makeRunDir(KIND, { tmpRoot, uid: 1001, lstat: asOwner(1001) })
    const b = makeRunDir(KIND, { tmpRoot, uid: 1002, lstat: asOwner(1002) })

    expect(a.startsWith(join(tmpRoot, `${KIND}-1001`, `${process.pid}-`))).toBe(true)
    expect(b.startsWith(join(tmpRoot, `${KIND}-1002`, `${process.pid}-`))).toBe(true)
  })

  it('unlinks a dead run\'s child that is a symlink instead of following it', () => {
    const tmpRoot = scratch('run-dirs-tmp-')
    const parent = join(tmpRoot, `${KIND}-${UID}`)
    plantParent(parent)
    const elsewhere = scratch('run-dirs-elsewhere-')
    writeFileSync(join(elsewhere, 'keep.txt'), 'keep')
    const link = join(parent, `${DEAD_PID}-link`)
    symlinkSync(elsewhere, link)

    makeRunDir(KIND, { tmpRoot })

    expect(existsSync(link)).toBe(false)
    expect(readFileSync(join(elsewhere, 'keep.txt'), 'utf-8')).toBe('keep')
  })
})
