// Shared by native-logging.test.js. (Not a *.test.js file, so `node --test
// test/*.test.js` does not run it.)

"use strict";

/**
 * fs double over an in-memory file set, recording renames.
 * `present` lists paths that exist; `throwOn` makes renameSync fail.
 *
 * Also models the things the credential-hygiene path needs: file CONTENT (so a
 * redaction can be observed), file MODE (so a tightening can be), `wx` create
 * semantics on BOTH `openSync` and `writeFileSync` (so "must not truncate an
 * existing log" and "must not follow a planted temp path" are testable),
 * DESCRIPTORS with per-fd read positions (so the streaming pass and
 * `fchmodSync` can be driven), and SYMLINKS via `links` — an entry there is
 * visible to `lstatSync` as a non-regular file, which is what the symlink guard
 * has to reject. Every write is recorded in `writes` with its flag, so the
 * exclusive-create contract can be asserted directly rather than inferred.
 * `contents` seeds bodies for paths in `present`; `throwReadOn` makes a read of
 * that path fail, which is the fail-soft case.
 */
function fakeFs({
  present = [],
  throwOn = null,
  contents = {},
  throwReadOn = null,
  throwWriteOn = null,
  links = {},
  shortWriteTo = null,
} = {}) {
  const files = new Set(present);
  const renames = [];
  const unlinked = [];
  const writes = [];
  const body = new Map(Object.entries(contents));
  const modes = new Map();
  const symlinks = new Map(Object.entries(links));
  const inos = new Map();
  const handles = new Map();
  let nextIno = 1;
  let nextFd = 10;
  for (const p of present) modes.set(p, 0o644); // what Chromium's umask leaves
  for (const p of present) inos.set(p, nextIno++);
  for (const p of symlinks.keys()) files.add(p);

  const enoent = (p) => {
    const err = new Error(`ENOENT: no such file or directory, open '${p}'`);
    err.code = "ENOENT";
    return err;
  };
  const statFor = (p, isFile) => ({
    size: Buffer.byteLength(body.get(p) || "", "latin1"),
    ino: inos.get(p) || 0,
    mode: modes.has(p) ? modes.get(p) : 0o644, // permission bits only
    isFile: () => isFile,
    isSymbolicLink: () => !isFile,
  });

  const api = {
    files,
    renames,
    unlinked,
    writes,
    body,
    modes,
    symlinks,
    inos,
    handles,
    existsSync: (p) => files.has(p),
    renameSync(from, to) {
      if (throwOn) throw new Error(throwOn);
      // Windows refuses to replace a file this process still holds open (EPERM),
      // which POSIX allows: modelled always, so every rename path is held to it.
      if ([...handles.values()].some((h) => h.path === to)) {
        const err = new Error(`EPERM: operation not permitted, rename '${from}' -> '${to}'`);
        err.code = "EPERM";
        throw err;
      }
      renames.push({ from, to });
      files.delete(from);
      files.add(to);
      for (const map of [body, modes, inos]) {
        if (map.has(from)) {
          map.set(to, map.get(from));
          map.delete(from);
        }
      }
      // A rename MOVES a symlink rather than resolving it, which is exactly how a
      // planted live-log link becomes the retained generation.
      if (symlinks.has(from)) {
        symlinks.set(to, symlinks.get(from));
        symlinks.delete(from);
      }
    },
    unlinkSync(p) {
      unlinked.push(p);
      files.delete(p);
      body.delete(p);
      modes.delete(p);
      inos.delete(p);
      symlinks.delete(p);
    },
    openSync(p, flag, mode) {
      const f = String(flag);
      const creating = f.includes("w") || f.includes("a") || f.includes("x");
      if (f.includes("x") && files.has(p)) {
        const err = new Error(`EEXIST: file already exists, open '${p}'`);
        err.code = "EEXIST";
        throw err;
      }
      if (!creating && !files.has(p)) throw enoent(p);
      if (creating) {
        files.add(p);
        body.set(p, "");
        if (!inos.has(p)) inos.set(p, nextIno++);
        if (mode !== undefined) modes.set(p, mode);
      }
      const fd = nextFd++;
      handles.set(fd, { path: p, pos: 0, buf: Buffer.from(body.get(p) || "", "latin1") });
      return fd;
    },
    closeSync(fd) {
      handles.delete(fd);
    },
    lstatSync(p) {
      if (symlinks.has(p)) return statFor(p, false);
      if (!files.has(p)) throw enoent(p);
      return statFor(p, true);
    },
    statSync(p) {
      if (!files.has(p) && !symlinks.has(p)) throw enoent(p);
      return statFor(p, true);
    },
    fstatSync(fd) {
      const h = handles.get(fd);
      if (!h) throw new Error("EBADF");
      return statFor(h.path, true);
    },
    fchmodSync(fd, mode) {
      const h = handles.get(fd);
      if (!h) throw new Error("EBADF");
      modes.set(h.path, mode);
    },
    readSync(fd, buffer, offset, length) {
      const h = handles.get(fd);
      if (!h) throw new Error("EBADF");
      if (throwReadOn && h.path === throwReadOn) throw new Error("EIO");
      const n = h.buf.copy(buffer, offset, h.pos, Math.min(h.pos + length, h.buf.length));
      h.pos += n;
      return n;
    },
    writeSync(fd, data, offset, length) {
      const h = handles.get(fd);
      if (!h) throw new Error("EBADF");
      if (throwWriteOn && h.path === throwWriteOn) throw new Error("ENOSPC");
      // Mirrors the real signature: a Buffer plus an offset/length window, and a
      // return count that MAY be short. `shortWriteTo` makes it short on purpose.
      let text;
      let count;
      if (Buffer.isBuffer(data)) {
        const start = offset || 0;
        const span = length === undefined ? data.length - start : length;
        const allowed = shortWriteTo === h.path ? Math.max(1, Math.floor(span / 2)) : span;
        // latin1 throughout the double, so every byte maps 1:1 to one code unit and
        // a non-UTF-8 byte survives the in-memory representation unchanged. A utf8
        // round-trip here would corrupt exactly what the byte-exactness test checks.
        text = data.subarray(start, start + allowed).toString("latin1");
        count = allowed;
      } else {
        text = String(data);
        count = Buffer.byteLength(text, "latin1");
      }
      writes.push({ path: h.path, flag: "fd", mode: modes.get(h.path), bytes: count });
      body.set(h.path, (body.get(h.path) || "") + text);
      return count;
    },
    readFileSync(p) {
      if (throwReadOn && p === throwReadOn) throw new Error("EIO");
      return body.get(p) || "";
    },
    writeFileSync(p, data, opts) {
      if (throwWriteOn && p === throwWriteOn) throw new Error("ENOSPC");
      const flag = opts && opts.flag !== undefined ? String(opts.flag) : "w";
      writes.push({ path: p, flag, mode: opts && opts.mode });
      if (flag.includes("x") && files.has(p)) {
        const err = new Error(`EEXIST: file already exists, open '${p}'`);
        err.code = "EEXIST";
        throw err;
      }
      files.add(p);
      body.set(p, Buffer.isBuffer(data) ? data.toString("latin1") : String(data));
      if (!inos.has(p)) inos.set(p, nextIno++);
      if (opts && opts.mode !== undefined && !modes.has(p)) modes.set(p, opts.mode);
    },
  };
  return api;
}

module.exports = { fakeFs };
