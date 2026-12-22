"use strict";
//
// Whether the gateway's own stall watchdog still gives a silent gateway time.
//
// The gateway watches its event loop from a second thread. While a slow loop
// still works, that thread moves the deadline at which the gateway ends itself
// (kiro_crew/dashboard/loop_progress.py) and writes it into the header of its
// crash-dump file. The app reads the deadline there, because a gateway that
// answers no request can still write a file: one deadline, set by the gateway.

const DUMPS_DIR = ["logs", "crash-dumps"];
const DUMP_NAME = /^loopstall-.*\.txt$/;
const HEADER_BYTES = 4096;
// The gateway writes the deadline once per 5 s look, a heartbeat can move it 5 s
// further, and it is cut to whole seconds.
const DEADLINE_MARGIN_MS = 15_000;

/**
 * @param {object} o
 * @param {typeof import("node:fs")} o.fs
 * @param {typeof import("node:path")} o.path
 * @param {string} o.home                    the gateway's data home
 * @param {() => number|null} o.childPid     the gateway this app spawned, if any
 * @param {(msg: string) => void} o.log
 * @param {() => number} [o.now]
 * @returns {() => Promise<boolean>}         true: the deadline has not passed
 */
function createStallDeadlineReader({ fs, path, home, childPid, log, now = Date.now }) {
  const dir = path.join(home, ...DUMPS_DIR);

  async function header() {
    // The name holds the opening time, so the last one is this run's.
    const newest = (await fs.promises.readdir(dir)).filter((name) => DUMP_NAME.test(name)).sort().pop();
    if (!newest) return "";
    // Nonblocking, then regular files only, as crash_dump_store.py reads them: opening
    // a pipe would never return, and the monitor would wait for it instead of
    // restarting a dead gateway.
    const { O_RDONLY, O_NONBLOCK = 0, O_NOFOLLOW = 0 } = fs.constants;
    const file = await fs.promises.open(path.join(dir, newest), O_RDONLY | O_NONBLOCK | O_NOFOLLOW);
    try {
      if (!(await file.stat()).isFile()) throw new Error(`${newest} is not a regular file`);
      const { buffer, bytesRead } = await file.read(Buffer.alloc(HEADER_BYTES), 0, HEADER_BYTES, 0);
      return buffer.toString("utf8", 0, bytesRead);
    } finally {
      await file.close();
    }
  }

  return async function gatewayHasTime() {
    const pid = childPid();
    if (!pid) return false;
    let text;
    try {
      text = await header();
    } catch (error) {
      log(`no stall deadline to read (${error && error.message})`);
      return false;
    }
    const owner = /^# PID: (\d+) /m.exec(text);
    if (!owner || Number(owner[1]) !== pid) {
      log(`no stall deadline for gateway pid ${pid} (newest is for ${owner ? owner[1] : "none"})`);
      return false;
    }
    const due = /alarm-due=(\d+)/.exec(text);
    if (!due) {
      log("the gateway has no stall deadline armed");
      return false;
    }
    const lateMs = now() - Number(due[1]) * 1000;
    if (lateMs <= DEADLINE_MARGIN_MS) return true;
    log(`the gateway's own stall deadline passed ${Math.round(lateMs / 1000)}s ago`);
    return false;
  };
}

module.exports = { createStallDeadlineReader, DEADLINE_MARGIN_MS };
