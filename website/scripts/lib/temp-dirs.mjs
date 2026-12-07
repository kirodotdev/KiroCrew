/**
 * Temporary directories a gate script removes however it ends.
 *
 * `process.on('exit')` alone misses the commonest ending of a long gate: a Ctrl-C,
 * a Ctrl-\, a closed terminal or a CI cancel. Node's default action for SIGHUP,
 * SIGINT, SIGQUIT and SIGTERM terminates without running `exit` listeners, and each
 * run's directories have unique names, so every cancelled run would leave a full
 * exported tree and its build behind until the next run sweeps it (./run-dirs.mjs).
 * The signal handlers remove the directories synchronously, then exit with the
 * shell's code for that signal, 128 plus its number.
 *
 * A signal sent to the process group while a synchronous child runs (`spawnSync`,
 * `execFileSync`) kills the child too, and the child's result returns before the
 * handler can run: Node runs signal handlers only from the event loop, which the
 * synchronous call blocks, so no flag the handler sets is visible yet. Every such
 * call site hands its result, or the error it threw, to `exitIfChildSignalled`.
 * A child ended by one of the cancel signals above ends the run with that
 * signal's code. A child ended by any other signal crashed on its own (SIGABRT on
 * a heap OOM, SIGKILL from the OOM killer, SIGSEGV), so the helper returns and the
 * caller reports it as the failure it is, with the child's output.
 */
import { rmSync } from 'node:fs'
import { constants } from 'node:os'

const dirs = []

function removeAll() {
  for (const dir of dirs.splice(0)) {
    try { rmSync(dir, { recursive: true, force: true }) } catch { /* best effort */ }
  }
}

function endBySignal(signal) {
  removeAll()
  process.exit(128 + constants.signals[signal])
}

process.on('exit', removeAll)
const CANCEL_SIGNALS = ['SIGHUP', 'SIGINT', 'SIGQUIT', 'SIGTERM']
for (const signal of CANCEL_SIGNALS) {
  process.on(signal, () => endBySignal(signal))
}

export function registerTempDir(dir) {
  dirs.push(dir)
}

/**
 * End the run as `signal`'s handler would when a synchronous child was killed by a
 * cancel signal. `outcome` is a `spawnSync` result or the error `execFileSync` threw;
 * both carry the signal in `.signal`. Returns when the child was not signalled, or
 * was killed by any other signal, so the caller reports its failure.
 */
export function exitIfChildSignalled(outcome) {
  const signal = outcome?.signal
  if (!CANCEL_SIGNALS.includes(signal)) return
  process.stderr.write(`\n[i18n-render] a child process ended by ${signal}; stopping\n`)
  endBySignal(signal)
}
