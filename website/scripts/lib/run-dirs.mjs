/**
 * A temporary directory for one run of a gate script, which a later run removes if
 * this one dies without cleaning up.
 *
 * On POSIX every run directory lives under one parent per kind and per user
 * (`<tmpdir>/i18n-render-base-<uid>/`, `<tmpdir>/i18n-render-head-<uid>/`) and is
 * named after the pid of the run that made it. Cleanup on exit and on catchable
 * signals is the prompt path (see ./temp-dirs.mjs), but no handler runs on SIGKILL,
 * an OOM kill or a power cut. So each new run first removes every sibling whose
 * owning pid is no longer alive. A leftover therefore lasts only until the next run
 * by the same user on the host.
 *
 * The sweep deletes recursively, so it runs only inside a parent this user is proven
 * to own: after `mkdir` (mode 0700), `lstat` must show a real directory, not a
 * symlink, owned by this uid, with no group or other write bit. A parent that fails
 * any check, such as one another account planted on a shared /tmp, is neither swept
 * nor changed: the run falls back to a plain `mkdtemp` directly in the temp dir and
 * says why on stderr. A dead run's child that is itself a symlink is unlinked by
 * `rmSync`, never followed.
 *
 * A pid that is alive is kept, even when it was reused by an unrelated process:
 * keeping a dead run's tree a little longer is harmless, deleting a live run's is
 * the failure this layout exists to prevent.
 *
 * shortcut: liveness is a pid probe in this process's pid namespace, so two
 * containers that share one temp dir and one uid but not a pid namespace could
 * judge each other's runs dead. Give such runs separate TMPDIRs, or add a host or
 * namespace id to the name if that setup appears.
 *
 * Windows has no uid to name or prove a parent by, and `process.kill(pid, 0)` is not
 * a reliable liveness probe there, so it gets the plain `mkdtemp` and no sweep;
 * leftovers wait for the OS temp cleaner.
 */
import { lstatSync, mkdirSync, mkdtempSync, readdirSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

function isAlive(pid) {
  try {
    process.kill(pid, 0)
    return true
  } catch (err) {
    // EPERM: the process exists but belongs to another user.
    return err.code !== 'ESRCH'
  }
}

function removeDeadSiblings(parent) {
  for (const name of readdirSync(parent)) {
    const match = /^(\d+)-/.exec(name)
    if (!match) continue
    const pid = Number(match[1])
    if (pid === process.pid || isAlive(pid)) continue
    try { rmSync(join(parent, name), { recursive: true, force: true }) } catch { /* another run got it */ }
  }
}

/** Why `parent` cannot be trusted for this uid, or '' when it is this user's private directory. */
function untrustedReason(parent, uid, lstat) {
  try {
    mkdirSync(parent, { mode: 0o700 })
  } catch (err) {
    if (err.code !== 'EEXIST') return `cannot create it (${err.code})`
  }
  let st
  try {
    st = lstat(parent)
  } catch (err) {
    return `cannot inspect it (${err.code})`
  }
  if (st.isSymbolicLink()) return 'it is a symlink'
  if (!st.isDirectory()) return 'it is not a directory'
  if (st.uid !== uid) return `it is owned by uid ${st.uid}`
  if (st.mode & 0o022) return 'it is writable by group or others'
  return ''
}

/**
 * Make a fresh directory for this run under this user's `<tmpRoot>/<kind>-<uid>/`,
 * after removing dead runs' leftovers there. `uid` and `lstat` are seams for tests.
 */
export function makeRunDir(kind, { tmpRoot = tmpdir(), uid = process.getuid?.(), lstat = lstatSync } = {}) {
  if (process.platform === 'win32' || uid === undefined) return mkdtempSync(join(tmpRoot, `${kind}-`))
  const parent = join(tmpRoot, `${kind}-${uid}`)
  const reason = untrustedReason(parent, uid, lstat)
  if (reason) {
    process.stderr.write(`[run-dirs] not using ${parent}: ${reason}; using a plain temp directory, without the leftover sweep\n`)
    return mkdtempSync(join(tmpRoot, `${kind}-`))
  }
  removeDeadSiblings(parent)
  return mkdtempSync(join(parent, `${process.pid}-`))
}
