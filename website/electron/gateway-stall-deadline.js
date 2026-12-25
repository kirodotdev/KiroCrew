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
// A data home that stopped answering must not hold the monitor, which probes again
// only after this answer.
const LOOKUP_MS = 5_000;

/**
 * @param {object} o
 * @param {typeof import("node:fs")} o.fs
 * @param {typeof import("node:path")} o.path
 * @param {string} o.home                    the gateway's data home
 * @param {() => number|null} o.childPid     the gateway this app spawned, if any
 * @param {(msg: string) => void} o.log
 * @param {() => number} [o.now]
 * @param {typeof setTimeout} [o.setTimeoutFn]
 * @returns {() => Promise<boolean>}         true: the deadline has not passed
 */
function createStallDeadlineReader({ fs, path, home, childPid, log, now = Date.now, setTimeoutFn = setTimeout }) {
  const dir = path.join(home, ...DUMPS_DIR);

  async function header(name) {
    // Nonblocking, then regular files only, as crash_dump_store.py reads them: opening
    // a pipe would never return.
    const { O_RDONLY, O_NONBLOCK = 0, O_NOFOLLOW = 0 } = fs.constants;
    const file = await fs.promises.open(path.join(dir, name), O_RDONLY | O_NONBLOCK | O_NOFOLLOW);
    try {
      if (!(await file.stat()).isFile()) throw new Error(`${name} is not a regular file`);
      const { buffer, bytesRead } = await file.read(Buffer.alloc(HEADER_BYTES), 0, HEADER_BYTES, 0);
      return buffer.toString("utf8", 0, bytesRead);
    } finally {
      await file.close();
    }
  }

  // The name holds the opening time, so the newest file with the pid is this run's.
  // Another gateway on the same data home may have opened a newer one.
  async function newestHeaderOf(pid) {
    const names = (await fs.promises.readdir(dir)).filter((name) => DUMP_NAME.test(name)).sort().reverse();
    let unread = "";
    for (const name of names) {
      let text;
      try {
        text = await header(name);
      } catch (error) {
        unread = `; ${error && error.message}`;
        continue;
      }
      const owner = /^# PID: (\d+) /m.exec(text);
      if (owner && Number(owner[1]) === pid) return text;
    }
    throw new Error(`none of ${names.length} dump files is for gateway pid ${pid}${unread}`);
  }

  async function withinLookupTime(lookup) {
    let timer;
    const late = new Promise((_, reject) => {
      timer = setTimeoutFn(() => reject(new Error("the dump folder does not answer")), LOOKUP_MS);
    });
    try {
      return await Promise.race([lookup, late]);
    } finally {
      clearTimeout(timer);
    }
  }

  return async function gatewayHasTime() {
    const pid = childPid();
    if (!pid) return false;
    let text;
    try {
      text = await withinLookupTime(newestHeaderOf(pid));
    } catch (error) {
      log(`no stall deadline to read (${error && error.message})`);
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
