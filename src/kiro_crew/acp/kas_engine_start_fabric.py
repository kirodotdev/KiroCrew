"""Runtime Fabric: Crew's own engine starts from code that is already compiled.

The engine is one large file, and each start compiles again what it uses of it. Node's compile
cache keeps only what V8 compiled while it loaded the file. So the gateway's warm-up
(:func:`kiro_crew.acp.node_compile_cache.prewarm_engine_bundle_cache`) also has the engine answer
``initialize``, and stores all the code V8 has by then, with the text it belongs to. The next
starts read that one file instead of the engine's.

:data:`COMPILED` is the part of the engine's one preload
(:mod:`kiro_crew.acp.kas_engine_edits_fabric`) that stores the code and starts from it. The file
lies in the gateway's own compile cache, where a sandboxed agent cannot write, and it comes from
the warm-up alone: what it holds is what every later engine runs.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import subprocess
import tempfile
import time
import zlib
from pathlib import Path

from kiro_crew.acp.agent_env import agent_env_overlay
from kiro_crew.acp.node_compile_cache import (
    NODE_COMPILE_CACHE_ENV,
    NODE_DISABLE_COMPILE_CACHE_ENV,
    ROUTE_ENGINE_BUNDLE,
    _listed_cache_tags,
    _stamp_name,
    _unlink_regular,
    _windows_startup_env,
    node_compile_cache_dir,
)

__all__ = [
    "COMPILED",
    "COMPILED_PREFIX",
    "doctor_line",
    "heard",
    "make_again",
    "prepare_warm_up",
]

COMPILED_PREFIX = "compiled-"
_UNFIT_PREFIX = "unfit-"
_STEP_ENV = "KIROCREW_COMPILED_ENGINE"

COMPILED = r"""
// The engine from compiled code. One file holds the changed engine, written as a script, and all
// that V8 compiled of it up to its first answer: of a module V8 stores only what loading it took.
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { createHash } = require('node:crypto');
const { getCompileCacheDir, isBuiltin } = require('node:module');
const { deserialize, serialize } = require('node:v8');
const { constants, Script } = require('node:vm');
const { crc32 } = require('node:zlib');

const STEP = 'KIROCREW_COMPILED_ENGINE';  // set by the gateway's warm-up alone
// The gateway's compile cache, which like this file's own folder no agent can write.
const KEPT = path.join(__dirname, '..', 'node-compile', 'kas-bundle');
const INITIALIZE = '{"jsonrpc":"2.0","id":1,"method":"initialize",'
  + '"params":{"protocolVersion":1,"clientCapabilities":{}}}\n';

// Where the code of the engine `file` is, and where it is said why there is none, or undefined
// while Node keeps no cache. Node names the folder after itself, this processor and these V8
// flags. It is always the gateway's, also where the environment names another cache: an agent
// may have written there, and V8 runs what it is handed. Only the warm-up fills one of its own.
// The names tell the engine's file and this text, so another of either has another.
function codeFiles(file) {
  const cache = getCompileCacheDir();
  if (!cache) return undefined;
  const folder = STEP in process.env ? cache : path.join(KEPT, path.basename(cache));
  const { size, mtimeNs } = fs.statSync(file, { bigint: true });
  const parts = [file, size, mtimeNs, '__HASH__'].join('\0');
  const name = createHash('sha256').update(parts).digest('hex').slice(0, 16);
  return { code: path.join(folder, `compiled-${name}`), none: path.join(folder, `unfit-${name}`) };
}

// This takes the place of an import and of `import.meta`, and it parses only where code does: in
// a string, a template or a pattern it ends that too early, and V8 refuses the whole script.
const IN_CODE = '"]/#",\'#\',`#`';
const IMPORT = new RegExp('(?<=^|[;}\\s])import\\s*(?:\\*\\s*as\\s+([\\w$]+)\\s+from'
  + '|(?:([\\w$]+)(?:\\s*,\\s*|\\s+(?=from)))?(?:\\{([^{}"\']*)\\}\\s*)?from)\\s*"([^"\\n]+)";?', 'g');
const META = /(?<=[=(,:?!&|;{[]|\btypeof )import\.meta\b/g;

// An import becomes a constant. Node's own modules give the same as long as the engine runs, and
// of other packages these names do.
const LASTING = ['web-tree-sitter Parser', 'web-tree-sitter Language', 'z3-solver init'];

// The engine's module `text` as a script of one function, and the modules it is to be given.
function asScript(text) {
  const names = [], head = [];
  const body = text.replace(/^#!/, '//').replace(IMPORT, (_, all, main, some, from) => {
    if (!names.includes(from)) names.push(from);
    const module = `__kcModules[${names.indexOf(from)}]`;
    if (all) head.push(`const ${all}=${module};`);
    const taken = main ? [['default', main]] : [];
    for (const one of (some ?? '').split(',')) {
      if (one.trim()) taken.push(one.trim().split(/\s+as\s+/));
    }
    for (const [name, own = name] of taken) {
      if (!isBuiltin(from) && !LASTING.includes(`${from} ${name}`)) {
        throw new Error(`"${name}" of ${from} may change once it is loaded`);
      }
      head.push(`const ${own}=${module}.${name};`);
    }
    return `;(${IN_CODE});`;
  }).replace(META, `(${IN_CODE},__kcMeta)`);
  const start = `(async function(__kcMeta,__kcModules){"use strict";${head.join('')}`;
  return { names, text: `${start}${body}\n})` };
}

const scriptOf = (url, text, cachedData) => new Script(text, {
  filename: url, cachedData, importModuleDynamically: constants.USE_MAIN_CONTEXT_DEFAULT_LOADER,
});

// The module Node loads in the engine's place, under its URL: it runs the script. A module has no
// `this`, and so the script gets none.
function starterOf(script, names) {
  __kiroCrew.start = script.runInThisContext();
  const imports = names.map((name, at) => `import*as m${at} from${JSON.stringify(name)};`).join('');
  const modules = names.map((_, at) => `m${at}`);
  const source = `${imports}await(0,__kiroCrew.start)(import.meta,[${modules}]);`;
  return { format: 'module', shortCircuit: true, source };
}

const tell = (facts) =>
  say(facts.notFound.length || facts.compiled === 'refused' ? 'WARN' : 'INFO', facts);

// The engine from its compiled code, or only what to say of why it starts from its file.
function fromCode(url, file) {
  try {
    const files = codeFiles(file);
    if (!files) return { facts: process.env.NODE_COMPILE_CACHE ? { compiled: 'missing' } : {} };
    if (!fs.existsSync(files.code)) {
      return { facts: { compiled: fs.existsSync(files.none) ? 'unfit' : 'missing' } };
    }
    const held = fs.readFileSync(files.code);
    // V8 checks code for its version and flags alone, and a changed byte in it can end Node.
    if (held.length < 4 || crc32(held.subarray(4)) !== held.readUInt32LE()) {
      throw new Error('damaged');
    }
    const { facts, names, text, code } = deserialize(held.subarray(4));
    const script = scriptOf(url, text, code);
    if (script.cachedDataRejected) throw new Error('V8 refuses it');
    return { facts: { ...facts, compiled: 'used' }, starter: starterOf(script, names) };
  } catch (error) {
    return { facts: { compiled: 'refused', why: String(error) } };
  }
}

// Runs the changed engine as a script and stores its code when it ends, or why it has none.
function storedAtExit(url, file, source, facts) {
  const { code, none } = codeFiles(file);
  try {
    const { names, text } = asScript(source.toString());
    const script = scriptOf(url, text);
    process.on('exit', (status) => {
      if (status) return fs.writeFileSync(none, `it ends with status ${status} as a script`);
      const held = serialize({ facts, names, text, code: script.createCachedData() });
      const sum = Buffer.alloc(4);
      sum.writeUInt32LE(crc32(held));
      fs.writeFileSync(code, Buffer.concat([sum, held]));
    });
    return starterOf(script, names);
  } catch (error) {
    fs.writeFileSync(none, String(error));
    return undefined;
  }
}

// The gateway's warm-up, alone in its sandbox, with nobody's content and no model. This process
// only starts engines. The first one stores its code. The second has to start from it and answer,
// and where there is none it runs from the file, for the cache Node fills itself. Three that hang
// still end before the gateway ends this process, which would leave the last one behind.
function warmUp() {
  const { code, none } = codeFiles(realpathSync(process.argv[1]));
  const run = (step) => spawnSync(
    process.execPath, [...process.execArgv, ...process.argv.slice(1)],
    {
      input: INITIALIZE, encoding: 'utf8', env: { ...process.env, [STEP]: step },
      timeout: 36_000, killSignal: 'SIGKILL',
    },
  );
  // What is noted stays for good, so it is only what the engine did itself: not that the system
  // could not start it or its time was up, as on a busy machine (`error`), and not that it was
  // ended for want of memory.
  const note = ({ error, signal }, why) => {
    const byOthers = error || signal === 'SIGKILL' || signal === 'SIGTERM';
    if (!byOthers) fs.writeFileSync(none, why);
  };
  const stored = run('store');
  if (stored.status !== 0) fs.rmSync(code, { force: true });  // cut short, or a full disk
  if (stored.status === null) note(stored, 'it crashes as a script');
  let last = run('');
  const proven = last.status === 0 && last.stdout.includes('"result":')
    && last.stderr.includes('"compiled":"used"');
  if (fs.existsSync(code) && !proven) {
    fs.rmSync(code);
    const why = /"compiled":"refused","why":"(.*)"}/.exec(last.stderr);
    note(last, why ? why[1] : 'the engine does not answer from it');
    last = run('');
  }
  process.exit(last.status ?? 1);
}
"""

#: An engine may have started this long before it says what it found.
_START_SECS = 60
#: Has Node print the name of its folder in the compile cache, and fail where it keeps none. The
#: name holds V8's flags, here as they are once the scripts of ``NODE_OPTIONS`` ran: V8 refuses
#: what it compiled under others.
_SAY_FOLDER = (
    "require('path').basename(require('module').getCompileCacheDir()).replace("
    r"/[^-]{8}(?=(-\d+)?$)/, require('v8').cachedDataVersionTag().toString(16).padStart(8, '0'))"
)
_SAY_TIMEOUT_SECS = 30

#: When an engine last said that it found no code it can use, and 0 when none did.
_missed_at = 0.0
#: The builds, by stamp, whose code this process looked at after that, and had made again where
#: it was not there or damaged. One that fails again is left.
_made_again: set[str] = set()


def prepare_warm_up(env: dict[str, str]) -> None:
    """Have the warm-up that runs with *env* store the engine's code."""
    env[_STEP_ENV] = "make"


def heard(said: str) -> None:
    """Take note when *said*, a line of the preload, tells of an engine that found no code it can
    use. What an agent runs could write such a line too: all it does is one more look."""
    global _missed_at
    if '"compiled":"missing"' in said or '"compiled":"refused"' in said:
        _missed_at = time.time()


def _folder(node: str, environ: dict[str, str]) -> str:
    """The name of the folder in which *node*, started with *environ*, looks for compiled code.

    Node names it after its version, the processor and the V8 flags. "" where it keeps no such
    code or does not start. Blocking (starts *node*, which takes about 40 ms).
    """
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        with tempfile.TemporaryDirectory() as scratch:
            said = subprocess.run(
                [node, "-p", _SAY_FOLDER],
                env={**environ, NODE_COMPILE_CACHE_ENV: scratch},
                stdin=subprocess.DEVNULL,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=_SAY_TIMEOUT_SECS,
            ).stdout
            return said.strip().rpartition("\n")[2]  # a script of NODE_OPTIONS may print too
    return ""


def _warm_up_folder(node: str) -> Path:
    """The folder of the compile cache that the warm-up of *node* fills on this machine."""
    name = _folder(node, _windows_startup_env(os.environ))
    return Path(node_compile_cache_dir(ROUTE_ENGINE_BUNDLE), name)


def _whole(file: Path) -> int:
    """How many bytes of compiled code *file* holds, and 0 when it is damaged."""
    held = file.read_bytes()
    return len(held) if zlib.crc32(held[4:]) == int.from_bytes(held[:4], "little") else 0


def make_again(argv: list[str]) -> None:
    """Undo the warm-up of *argv*, so that the gateway runs it again, where an engine found no
    code it can use although the warm-up was over when it started.

    That is a damaged file, or a machine whose processor changed. Where the warm-up's file is
    there and whole, or what it noted of the engine, the engine's environment has it look
    elsewhere, and both stay. Once for a build in a process. Blocking (file IO, and it starts
    Node).
    """
    cache, stamp = node_compile_cache_dir(ROUTE_ENGINE_BUNDLE), _stamp_name(argv)
    try:
        made_at = os.stat(os.path.join(cache, stamp)).st_mtime
    except OSError:
        return  # no warm-up of it is over
    if stamp in _made_again or _missed_at - made_at < _START_SECS:
        return
    _made_again.add(stamp)
    with contextlib.suppress(OSError):
        folder = _warm_up_folder(argv[0])
        if folder == Path(cache) or any(folder.glob(f"{_UNFIT_PREFIX}*")):
            return  # the system did not start Node for the look, or the engine is at fault
        if any(map(_whole, folder.glob(f"{COMPILED_PREFIX}*"))):
            return
    _unlink_regular(os.path.join(cache, stamp))
    for tag in _listed_cache_tags(cache) or ():
        with contextlib.suppress(OSError):  # a prune may take the folder away just now
            for name in os.listdir(os.path.join(cache, tag)):
                if name.startswith((COMPILED_PREFIX, _UNFIT_PREFIX)):
                    _unlink_regular(os.path.join(cache, tag, name))


def doctor_line(server: Path, node: str, text: str) -> str:
    """Where *node* takes the code of the engine *server* under the preload's *text* from, when
    it starts with this process's environment, for ``kirocrew doctor``."""
    folder, server = _warm_up_folder(node), server.resolve()
    st = server.stat()
    parts = [str(server), str(st.st_size), str(st.st_mtime_ns), text]
    name = hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:16]
    with contextlib.suppress(OSError):
        why = (folder / (_UNFIT_PREFIX + name)).read_text(encoding="utf-8")
        return f"⚠️  compiles the engine at every start: {why}"
    try:
        size = _whole(folder / (COMPILED_PREFIX + name))
    except OSError:
        return "no compiled code yet: it is made behind a start, where the host has an OS sandbox"
    if not size:
        return "⚠️  its compiled code is damaged: each gateway process has it made again once"
    environ = {**os.environ, **agent_env_overlay()}
    if NODE_DISABLE_COMPILE_CACHE_ENV in environ:
        hides = NODE_DISABLE_COMPILE_CACHE_ENV
    elif _folder(node, environ) != folder.name:
        hides = "NODE_OPTIONS"
    else:
        return f"✅ starts from compiled code ({size / 2**20:.0f} MiB)"
    return f"⚠️  compiles the engine at every start where {hides} is set as it is here"
