"""Crew's own engine starts from code that is already compiled (Runtime Fabric).

``_ENGINE`` stands in for the engine: one module that imports in every way the real file does and
answers ``initialize`` with what it is made of. Each case starts it as the gateway does, warm-up
included, under a real Node; only the OS sandbox around the warm-up is left out.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from node_vm_child import require_node

from kiro_crew.acp import kas_engine_edits_fabric as edits
from kiro_crew.acp import kas_engine_start_fabric as start_fabric
from kiro_crew.acp import node_compile_cache as ncc
from kiro_crew.acp.kas_engine_edits_fabric import EngineEdit
from kiro_crew.agent_sdk import kas_bundle
from kiro_crew.testing.wait import default_timeout

_MODULE = "kiro_crew.acp.kas_engine_start_fabric"
_INITIALIZE = '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n'

#: What of a gateway's environment decides where its engines look for compiled code.
_LOOKS = ("NODE_OPTIONS", ncc.NODE_COMPILE_CACHE_ENV, ncc.NODE_DISABLE_COMPILE_CACHE_ENV)

#: Conditions in an engine of the warm-up: it stores its code, or it has to answer from it.
_STORES = 'process.env.KIROCREW_COMPILED_ENGINE==="store"'
_PROVES = 'process.env.KIROCREW_COMPILED_ENGINE===""&&typeof arguments!="undefined"'
#: Blocks the engine, and no signal but SIGKILL ends it.
_HANG = (
    'process.on("SIGTERM",()=>{});'
    "Atomics.wait(new Int32Array(new SharedArrayBuffer(4)),0,0,60_000);"
)

#: The one change these cases make to the engine: the stored code has to hold it.
_CHANGE = EngineEdit("answer", find='answer="as shipped"', put='answer="changed"')

_ANOTHER = EngineEdit("format", find='format("%d",1)', put='format("%d",2)')

_ENGINE = """#!/usr/bin/env node
import*as whole from"node:path";import os,{EOL as eol}from"node:os";import{existsSync as there}from"node:fs";
import url from "node:url";import { createInterface } from "node:readline";import{Parser as tree}from"web-tree-sitter";
var lazy=()=>[1,2].map(n=>`${n}é`),answer="as shipped",at=import.meta.url,own=typeof import.meta;
function place(...all){return[all.length,new Error("here").stack.match(/acp-server[^:]*:(\\d+):/)[1]]}
class Kept{#held=7;get held(){return this.#held}}
const beside=await import("./beside.mjs"),util=await import("node:util"),again=await import("web-tree-sitter");
const about=async()=>({answer,at,own,eol,lazy:lazy(),self:typeof this,strict:(function(){return this===void 0})(),
joined:whole.posix.join("a","b"),os:typeof os.cpus,there:there(url.fileURLToPath(new URL(import.meta.url))),
place:place(import.meta.dirname),held:new Kept().held,beside:beside.default,util:util.format("%d",1),one:tree===again.Parser,
words:["import x from 'y'","import.meta","import(a)"]});
for await(const line of createInterface({input:process.stdin})){const{id}=JSON.parse(line);
console.log(JSON.stringify({jsonrpc:"2.0",id,result:await about()}))}
"""


@pytest.fixture(scope="module")
def node() -> str:
    """The Node on ``PATH``. The engine's own always has ``module.registerHooks``; where the
    one on ``PATH`` has not, the case skips, and on CI it fails."""
    found = require_node()
    probe = "process.exit(typeof require('node:module').registerHooks === 'function' ? 0 : 1)"
    if subprocess.run([found, "-e", probe], timeout=default_timeout(), check=False).returncode:
        (pytest.fail if "CI" in os.environ else pytest.skip)("needs Node 22.15 or newer")
    return found


class _Gateway:
    """One that starts the engine file *server*, and has its warm-up done when `start` returns."""

    def __init__(self, node: str, server: Path) -> None:
        self.node, self.server, self.flags = node, server, []
        self.cache = Path(ncc.node_compile_cache_dir(ncc.ROUTE_ENGINE_BUNDLE))

    def argv(self) -> list[str]:
        return edits.apply([self.node, *self.flags, str(self.server), "--transport=stdio"])

    def start(self) -> SimpleNamespace:
        """What the engine answers, and what the preload says of where its code came from. It
        has the gateway's environment."""
        argv, env = self.argv(), {**os.environ, **start_fabric.agent_env_overlay()}
        self.cache.mkdir(parents=True, exist_ok=True)
        ncc.apply_node_compile_cache(env, engine_bundle=True)
        ncc.ensure_engine_bundle_cache(argv)
        done = subprocess.run(
            # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args -- the test's own engine file, no shell
            argv,
            env=env,
            input=_INITIALIZE,
            capture_output=True,
            encoding="utf-8",
            timeout=default_timeout(),
            check=True,
        )
        for thread in threading.enumerate():
            if thread.name == ncc.PREWARM_THREAD_NAME:
                thread.join(default_timeout())
        (said,) = [line for line in done.stderr.splitlines() if edits.log_line(line)]
        level, _, facts = said.partition(" kirocrew.engine.edits ")
        facts = {"compiled": None, **json.loads(facts)}
        answer = json.loads(done.stdout) if done.stdout else {}
        return SimpleNamespace(answer=answer.get("result"), level=level, **facts)

    def files(self, name: str = "*") -> list[Path]:
        return sorted(path for path in self.cache.glob(f"*/{name}") if path.is_file())

    def let_time_pass(self) -> None:
        """Every warm-up so far, and every word of an engine, is an hour old."""
        start_fabric._missed_at -= 3600
        for stamp in self.cache.glob(f"{ncc._STAMP_PREFIX}*"):
            an_hour_ago = time.time() - 3600
            os.utime(stamp, (an_hour_ago, an_hour_ago))

    def doctor(self) -> str:
        """The row's part that says where the next start takes its code from."""
        installed = kas_bundle.InstalledKasBundle(
            version="0",
            node_version="",
            root=self.server.parent,
            node_bin=Path(self.node),
            acp_server=self.server,
        )
        return kas_bundle.engine_edits_line(installed).splitlines()[-1].strip()


def _made(file: Path) -> tuple[int, int]:
    """Another one once *file* was made again."""
    held = file.stat()
    return held.st_ino, held.st_mtime_ns


@pytest.fixture
def no_sandbox(monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.sandbox_spawn.sandboxed_spawn_argv",
        lambda argv, *, env, **_kw: (argv, env, None),
    )


@pytest.fixture
def without_warm_up(node, tmp_path, monkeypatch, runtime_fabric_on) -> _Gateway:
    """On a host that has no OS sandbox, as Windows is."""

    def no_backend(*_args, **_kw):
        raise RuntimeError("no OS sandbox")

    monkeypatch.setattr("kiro_crew.sandbox_spawn.sandboxed_spawn_argv", no_backend)
    monkeypatch.setattr(edits, "EDITS", (_CHANGE,))
    monkeypatch.setattr(edits, "PRELOAD", edits._preload((_CHANGE,)))
    for name in _LOOKS:
        monkeypatch.delenv(name, raising=False)
    folder = tmp_path / "a folder #1 with 100% é"
    folder.mkdir()
    (folder / "beside.mjs").write_text("export default 'the file beside it';export let changes=1")
    package = folder / "node_modules" / "web-tree-sitter"
    package.mkdir(parents=True)
    (package / "package.json").write_text('{"type":"module","exports":"./index.js"}')
    (package / "index.js").write_text("export class Parser{}")
    server = folder / "acp-server.mjs"
    server.write_text(_ENGINE, encoding="utf-8")
    return _Gateway(node, server)


@pytest.fixture
def gateway(without_warm_up, no_sandbox) -> _Gateway:
    if sys.platform == "win32":
        pytest.skip("no OS sandbox, so the gateway has no warm-up")
    return without_warm_up


def _rewrite(server: Path, old: str, new: str) -> None:
    text = server.read_text(encoding="utf-8")
    assert old in text
    server.write_text(text.replace(old, new), encoding="utf-8")


@pytest.mark.parametrize("letter", ["é", "中"])
def test_an_engine_from_its_compiled_code_is_the_one_its_file_makes(gateway, letter):
    """With the changes in it, and whether its text takes one byte a letter or two."""
    _rewrite(gateway.server, "}é", "}" + letter)
    first, second = gateway.start(), gateway.start()
    assert (first.compiled, second.compiled) == ("missing", "used")
    assert second.answer == first.answer
    assert first.answer["answer"] == "changed" and first.answer["one"]
    assert first.answer["lazy"] == ["1" + letter, "2" + letter]
    assert (second.level, second.inForce, second.notFound) == ("[INFO]", ["answer"], [])
    assert gateway.doctor().startswith("✅ starts from compiled code")


def test_an_engine_that_a_chat_uses_never_stores_its_code(without_warm_up):
    """A command of the agent can reach that engine, and what is stored runs in every later one.
    So without a warm-up each starts from its file, and the doctor says so."""
    starts = [without_warm_up.start(), without_warm_up.start()]
    assert [(one.compiled, one.answer["answer"]) for one in starts] == [("missing", "changed")] * 2
    assert without_warm_up.files("compiled-*") == []
    assert "no compiled code yet" in without_warm_up.doctor()


def test_an_engine_that_has_its_code_does_not_read_its_file(gateway):
    gateway.start()
    before = gateway.server.stat()
    _rewrite(gateway.server, '"as shipped"', '"not seen: "')
    os.utime(gateway.server, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert gateway.server.stat().st_size == before.st_size
    assert gateway.start().answer["answer"] == "changed"


@pytest.mark.parametrize(
    "name, value",
    [
        ("NODE_OPTIONS", "--expose-gc"),
        (ncc.NODE_DISABLE_COMPILE_CACHE_ENV, ""),
    ],
)
def test_an_engine_that_looks_elsewhere_leaves_the_code_as_it_is(gateway, monkeypatch, name, value):
    """An engine has the gateway's environment, and that may give V8 other flags, or turn the
    cache off. It compiles at every start then, and the doctor says what makes it do so."""
    gateway.start()
    (held,) = gateway.files("compiled-*")
    made, overlay = _made(held), {name: value}
    gateway.let_time_pass()
    with monkeypatch.context() as patch:
        if name == "NODE_OPTIONS":  # the one name `agent.env` refuses
            patch.setenv(name, value)
        else:
            patch.setattr(start_fabric, "agent_env_overlay", lambda: overlay)
        gateway.cache.chmod(0o500)  # as the OS sandbox has it for an engine
        try:
            starts = [gateway.start()]
        finally:
            gateway.cache.chmod(0o700)
        starts += [gateway.start(), gateway.start()]
        row = gateway.doctor()
    said = None if name == ncc.NODE_DISABLE_COMPILE_CACHE_ENV else "missing"
    assert [one.compiled for one in starts] == [said] * 3
    assert row == f"⚠️  compiles the engine at every start where {name} is set as it is here"
    assert gateway.files("compiled-*") == [held] and _made(held) == made
    assert gateway.start().compiled == "used" and gateway.doctor().startswith("✅")


def test_what_is_noted_of_an_engine_that_looks_elsewhere_stays(gateway, monkeypatch):
    """Nothing is gained by one more warm-up of an engine that cannot run from its code."""
    _rewrite(gateway.server, "var lazy", "export const kept=1;var lazy")
    gateway.start()
    (noted,) = gateway.files("unfit-*")
    made = _made(noted)
    gateway.let_time_pass()
    monkeypatch.setenv("NODE_OPTIONS", "--expose-gc")
    assert [gateway.start().compiled for _ in range(2)] == ["missing", "missing"]
    assert gateway.files("unfit-*") == [noted] and _made(noted) == made


def test_the_code_stays_when_node_does_not_start_to_say_where_it_is(gateway, monkeypatch):
    gateway.start()
    (held,) = gateway.files("compiled-*")
    made, argv = _made(held), gateway.argv()
    gateway.let_time_pass()
    start_fabric.heard('{"compiled":"missing"}')
    monkeypatch.setattr(start_fabric, "_folder", lambda _node, _environ: "")
    start_fabric.make_again(argv)
    assert gateway.files("compiled-*") == [held] and _made(held) == made


@pytest.mark.parametrize(
    "name, value",
    [
        ("NODE_OPTIONS", "--no-deprecation"),
        (ncc.NODE_COMPILE_CACHE_ENV, "{gateway.cache}"),
        (ncc.NODE_COMPILE_CACHE_ENV, "{gateway.server.parent}/its own"),
    ],
)
def test_a_variable_that_hides_no_code_changes_nothing(gateway, monkeypatch, name, value):
    """An option V8 does not see, the cache itself, as a shell of an agent has its engine's, or a
    cache of the owner's own, which only Node uses."""
    gateway.start()
    monkeypatch.setenv(name, value.format(gateway=gateway))
    assert gateway.start().compiled == "used" and gateway.doctor().startswith("✅")


def test_code_in_a_cache_of_the_owners_own_is_not_run(without_warm_up, monkeypatch):
    """An agent may write there. What lies there here is whole, and made for this very engine."""
    gateway, own = without_warm_up, without_warm_up.server.parent / "its own"
    monkeypatch.setenv(ncc.NODE_COMPILE_CACHE_ENV, str(own))
    shipped, written = gateway.server.read_text(encoding="utf-8"), gateway.server.stat()
    _rewrite(gateway.server, '"as shipped"', '"an agent\'s"')
    os.utime(gateway.server, ns=(written.st_atime_ns, written.st_mtime_ns))
    with monkeypatch.context() as patch:
        patch.setenv("KIROCREW_COMPILED_ENGINE", "store")
        assert gateway.start().answer["answer"] == "an agent's"
    gateway.server.write_text(shipped, encoding="utf-8")
    os.utime(gateway.server, ns=(written.st_atime_ns, written.st_mtime_ns))
    assert gateway.server.stat().st_size == written.st_size
    assert len(list(own.glob("*/compiled-*"))) == 1
    started = gateway.start()
    assert (started.compiled, started.answer["answer"]) == ("missing", "changed")


def test_a_data_home_behind_a_link_has_the_same_engine(gateway):
    link = gateway.server.parent.with_name("link")
    link.symlink_to(gateway.server.parent, target_is_directory=True)
    gateway.server = link / gateway.server.name
    assert [gateway.start().compiled for _ in range(2)] == ["missing", "used"]
    assert gateway.doctor().startswith("✅")


@pytest.mark.parametrize("change", ["size", "time", "path", "preload"])
def test_another_engine_or_another_set_of_changes_has_another_file(gateway, monkeypatch, change):
    """The next start makes it, and the file of the engine before goes."""
    gateway.start()
    (old,) = gateway.files("compiled-*")
    if change == "size":
        before = gateway.server.stat()
        _rewrite(gateway.server, "%d", "%d ")
        os.utime(gateway.server, ns=(before.st_atime_ns, before.st_mtime_ns))
    elif change == "time":
        os.utime(gateway.server, ns=(1, 1))
    elif change == "path":
        moved = gateway.server.with_name("acp-server-2.mjs")
        gateway.server = gateway.server.rename(moved)  # rename-ok: tmp dir, no open handle
    else:
        monkeypatch.setattr(edits, "PRELOAD", edits._preload((_CHANGE, _ANOTHER)))
    assert gateway.start().compiled == "missing"
    (new,) = gateway.files("compiled-*")
    assert new.name != old.name
    assert gateway.start().compiled == "used"


#: What an engine may hold that leaves it without compiled code, and what the doctor says then.
_UNFIT = {
    "an import this release does not know": (
        "import { basename } from 'node:path';",
        "Cannot use import statement outside a module",
    ),
    "a name that may change later": ('import{changes}from"./beside.mjs";', '"changes" of ./beside'),
    "a text that looks like an import": ('const a=`;import{b}from"node:fs";`;', "SyntaxError"),
    "an export": ("export const kept=1;", "SyntaxError"),
    "a V8 flag": (
        'import{setFlagsFromString as flag}from"node:v8";flag("--expose-gc");',
        "V8 refuses it",
    ),
    "a module that ends as a script": (
        'if(typeof arguments!="undefined")process.exit(3);',
        "it ends with status 3 as a script",
    ),
    "no answer": ("console.log=()=>{};", "the engine does not answer from it"),
    "an end that is not clean": (
        f"if({_PROVES})process.exitCode=3;",
        "the engine does not answer from it",
    ),
    "a crash as a script": (
        f"if({_STORES})process.kill(process.pid,'SIGSEGV');",
        "it crashes as a script",
    ),
    "a crash from compiled code": (
        f"if({_PROVES})process.kill(process.pid,'SIGSEGV');",
        "the engine does not answer from it",
    ),
}

#: The time that the warm-up gives one engine, in ms.
_LIMIT = "timeout: 36_000"


@pytest.mark.parametrize("more", _UNFIT)
def test_an_engine_that_cannot_start_from_compiled_code_starts_from_its_file(gateway, more):
    """Every time without a try, with the code that Node itself keeps of the file, and the doctor
    says why."""
    text, why = _UNFIT[more]
    _rewrite(gateway.server, "var lazy", text + "var lazy")
    assert ncc.prewarm_engine_bundle_cache(gateway.argv(), str(gateway.cache))
    held = {path: path.stat().st_mtime_ns for path in gateway.files()}
    assert any(b"changed" in path.read_bytes() for path in held)  # a word of the engine's text
    gateway.let_time_pass()
    starts = [gateway.start(), gateway.start()]
    assert [one.compiled for one in starts] == ["unfit", "unfit"]
    if more != "no answer":
        assert [one.answer["answer"] for one in starts] == ["changed", "changed"]
    assert {path: path.stat().st_mtime_ns for path in gateway.files()} == held
    assert gateway.files("compiled-*") == []
    assert gateway.doctor().startswith("⚠️") and why in gateway.doctor()


def _damage(path: Path, how: str) -> None:
    held = bytearray(path.read_bytes())
    if how == "empty":
        held.clear()
    elif how == "cut":
        del held[len(held) // 2 :]
    else:
        held[
            {
                "sum": 0,
                "facts": 30,
                "text": (
                    held.index(b"as shipped") if b"as shipped" in held else held.index(b"changed")
                ),
                "code": len(held) - 999,
            }[how]
        ] ^= 0x10
    path.write_bytes(held)


@pytest.mark.parametrize("how", ["empty", "cut", "sum", "facts", "text", "code"])
def test_a_damaged_file_is_not_used_and_made_again_once(gateway, how):
    first = gateway.start()
    gateway.let_time_pass()
    (held,) = gateway.files("compiled-*")
    _damage(held, how)
    row = gateway.doctor()
    assert row == "⚠️  its compiled code is damaged: each gateway process has it made again once"
    refused = gateway.start()
    assert (refused.compiled, refused.level) == ("refused", "[WARN]")
    assert refused.answer == first.answer
    assert gateway.start().compiled == "missing"  # taken away, and made again behind this start
    assert gateway.start().compiled == "used"

    gateway.let_time_pass()
    _damage(held, how)
    assert [gateway.start().compiled for _ in range(3)] == ["refused"] * 3
    assert gateway.doctor() == row
    start_fabric._made_again.clear()  # another gateway process
    start_fabric._missed_at = 0.0
    assert [gateway.start().compiled for _ in range(3)] == ["refused", "missing", "used"]


def test_code_that_v8_refuses_is_not_used(gateway, monkeypatch, tmp_path):
    """Its file is whole and so it stays: what it holds is the sum of what V8 would check. Here V8
    gets another flag after Node has looked up the folder."""
    first = gateway.start()
    (held,) = gateway.files("compiled-*")
    made = _made(held)
    gateway.let_time_pass()
    flag = tmp_path / "flag.cjs"
    flag.write_text("require('node:v8').setFlagsFromString('--expose-gc')")
    monkeypatch.setenv("NODE_OPTIONS", f"--require {flag}")
    for _ in range(3):
        refused = gateway.start()
        assert (refused.compiled, refused.why) == ("refused", "Error: V8 refuses it")
        assert refused.answer == first.answer
    assert _made(held) == made
    assert "every start where NODE_OPTIONS is set as it is here" in gateway.doctor()


def test_the_doctor_reads_past_what_a_script_of_node_options_prints(gateway, monkeypatch, tmp_path):
    gateway.start()
    script = tmp_path / "says.cjs"
    script.write_text("console.log('loaded')")
    monkeypatch.setenv("NODE_OPTIONS", f"--require {script}")
    assert gateway.doctor().startswith("✅")


def test_an_engine_on_another_processor_gets_its_own_file(gateway):
    """As when a machine changes its type, or a Mac runs the other build of Node."""
    first = gateway.start()
    (held,) = gateway.files("compiled-*")
    other = held.parent.with_name(f"{held.parent.name.rsplit('-', 2)[0]}-other")
    held.parent.rename(other)  # rename-ok: tmp dir, no open handle
    gateway.let_time_pass()
    assert "no compiled code yet" in gateway.doctor()
    assert [gateway.start().compiled for _ in range(3)] == ["missing", "missing", "used"]
    assert list(other.glob("compiled-*")) == []
    assert gateway.start().answer == first.answer


def test_a_folder_that_is_pruned_just_then_does_not_stop_the_start(gateway, monkeypatch):
    """The gateway removes the folder of another Node on a thread of its own."""
    gateway.start()
    gateway.let_time_pass()
    (held,) = gateway.files("compiled-*")
    held.unlink()
    assert gateway.start().compiled == "missing"
    listed = start_fabric._listed_cache_tags
    monkeypatch.setattr(start_fabric, "_listed_cache_tags", lambda at: ["v0-pruned", *listed(at)])
    assert [gateway.start().compiled for _ in range(2)] == ["missing", "used"]


def test_a_start_beside_the_first_warm_up_does_not_ask_for_a_second(gateway):
    """An engine that starts before the warm-up is over finds no code and no reason, and that is
    no fault. Here it is the reason that stays as it is."""
    _rewrite(gateway.server, "var lazy", "export const kept=1;var lazy")
    gateway.start()
    (held,) = gateway.files("unfit-*")
    made = _made(held)
    for _ in range(2):
        edits.log_line('[INFO] kirocrew.engine.edits {"compiled":"missing"}')
        assert gateway.start().compiled == "unfit"
    assert _made(held) == made


def test_two_gateways_warm_up_at_the_same_time(gateway, monkeypatch):
    """Each has stored its code before either clears away what it did not make itself."""
    both_run, both_stored = (threading.Barrier(2, timeout=default_timeout()) for _ in "ab")
    clear_away = ncc._drop_earlier_builds

    def passed_through(argv, *, env, **_kw):
        both_run.wait()
        return argv, env, None

    def after_both(*args):
        both_stored.wait()
        clear_away(*args)

    with monkeypatch.context() as patch, ThreadPoolExecutor(2) as pool:
        patch.setattr("kiro_crew.sandbox_spawn.sandboxed_spawn_argv", passed_through)
        patch.setattr(ncc, "_drop_earlier_builds", after_both)
        runs = (gateway.argv(), str(gateway.cache))
        for run in [pool.submit(ncc.prewarm_engine_bundle_cache, *runs) for _ in "ab"]:
            run.result(default_timeout())
    assert len(gateway.files("compiled-*")) == 1
    assert gateway.start().compiled == "used"


def test_a_warm_up_that_is_cut_off_leaves_nothing(gateway, monkeypatch):
    def cut_off(argv, *, env, timeout, **_kw):
        tag = Path(env[ncc.NODE_COMPILE_CACHE_ENV]) / "v22.0.0-x64-0"
        tag.mkdir()
        (tag / "compiled-0").write_bytes(b"half of it")
        raise subprocess.TimeoutExpired(argv, timeout)

    monkeypatch.setattr("kiro_crew.sandbox.run_limited", cut_off)
    assert not ncc.prewarm_engine_bundle_cache(gateway.argv(), str(gateway.cache))
    assert list(gateway.cache.iterdir()) == []
    runs = Path(ncc.node_compile_cache_dir("x")).parents[2] / "run" / "node-prewarm"
    assert list(runs.iterdir()) == []


def test_a_warm_up_ends_an_engine_that_hangs(gateway, monkeypatch, caplog):
    """Each of the three, before the gateway ends the warm-up itself: that would leave the last one
    behind."""
    assert _LIMIT in edits.PRELOAD and 3 * 36 < ncc._PREWARM_TIMEOUT_SECS
    monkeypatch.setattr(edits, "PRELOAD", edits.PRELOAD.replace(_LIMIT, "timeout: 99"))
    monkeypatch.setattr(ncc, "_PREWARM_TIMEOUT_SECS", default_timeout())
    _rewrite(gateway.server, "const about", f"{_HANG}const about")
    with caplog.at_level(logging.INFO, ncc.__name__):
        assert not ncc.prewarm_engine_bundle_cache(gateway.argv(), str(gateway.cache))
    assert isinstance(caplog.records[-1].exc_info[1], subprocess.CalledProcessError)
    assert gateway.files() == []


@pytest.mark.parametrize(
    "what",
    [
        f"{how} as it {does}"
        for how in ("SIGKILL", "SIGTERM", "its time is up")
        for does in ("stores", "proves")
    ]
    + ["not started"],
)
def test_what_the_system_does_to_a_warm_up_is_not_noted_of_the_engine(gateway, monkeypatch, what):
    """It, or a daemon that watches its memory, ends one for want of memory, say, it has no process
    for it, or it is too busy to have it done in time. The start is as it was, and the code is made
    again."""
    short = gateway.server.with_name("short of memory")
    short.touch()
    name, stores = json.dumps(str(short)), what.endswith("as it stores")
    change, does = None, f"process.kill(process.pid,{json.dumps(what.split()[0])});"
    if what == "not started":
        run = "process.execPath, ["
        change = run, f"step && fs.existsSync({name}) ? '/no/such/node' : {run}"
    elif what.startswith("its time is up"):
        this_one, does = "step" if stores else "fs.existsSync(code)", _HANG
        change = _LIMIT, f"timeout: {this_one} && fs.existsSync({name}) ? 99 : 36_000"
    if change:
        was, becomes = change
        assert was in edits.PRELOAD
        monkeypatch.setattr(edits, "PRELOAD", edits.PRELOAD.replace(was, becomes))
    if what != "not started":
        stop = f"if({_STORES if stores else _PROVES}&&there({name})){{{does}}}"
        _rewrite(gateway.server, "const about", stop + "const about")
    first = gateway.start()
    assert gateway.files("compiled-*") == gateway.files("unfit-*") == []
    assert list(gateway.cache.glob(f"{ncc._STAMP_PREFIX}*"))  # Node's own code is stored, as today
    assert "no compiled code yet" in gateway.doctor()
    short.unlink()
    gateway.let_time_pass()
    starts = [gateway.start() for _ in range(3)]
    assert [one.compiled for one in starts] == ["missing", "missing", "used"]
    assert [one.answer for one in starts] == [first.answer] * 3


def test_the_engines_of_a_warm_up_are_confined(gateway):
    """Both that it asks: the one that stores its code, and the one that answers from it."""
    seen = gateway.server.with_name("flags")
    write = (
        f'(await import("node:fs")).appendFileSync({json.dumps(str(seen))},process.execArgv+"\\n");'
    )
    _rewrite(gateway.server, "const{id}", write + "const{id}")
    assert ncc.prewarm_engine_bundle_cache(gateway.argv(), str(gateway.cache))
    stores, proves = seen.read_text(encoding="utf-8").splitlines()
    assert ncc._CONFINE_BOOTSTRAP_NAME in stores and ncc._CONFINE_BOOTSTRAP_NAME in proves


def test_a_full_disk_leaves_the_start_as_it_is(gateway):
    full = gateway.server.with_name("full-disk.cjs")
    full.write_text(
        "const fs = require('node:fs'), write = fs.writeFileSync;\n"
        "fs.writeFileSync = (name, held) => {\n"
        "  write(name, held.subarray(0, 99));\n"
        "  throw new Error('ENOSPC: no space left on device, write');\n"
        "};\n"
    )
    gateway.flags = ["--require", str(full)]
    first, second = gateway.start(), gateway.start()
    assert (first.compiled, second.compiled) == ("missing", "missing")
    assert second.answer == first.answer
    assert gateway.files("compiled-*") == gateway.files("unfit-*") == []


def test_a_file_that_is_in_use_stays_and_the_engine_starts(gateway, monkeypatch):
    """Windows refuses to remove one."""
    first = gateway.start()
    gateway.let_time_pass()
    (held,) = gateway.files("compiled-*")
    _damage(held, "cut")
    gateway.start()
    unlink = os.unlink

    def in_use(path, *args, **kwargs):
        if os.fspath(path) == str(held):
            raise PermissionError(13, "in use", str(path))
        unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", in_use)
    again = gateway.start()
    assert (again.compiled, again.answer) == ("refused", first.answer)


def test_only_the_engines_own_code_may_be_larger_than_a_file_of_node(tmp_path, runtime_fabric_on):
    tag = tmp_path / "v22.0.0-x64-0"
    tag.mkdir()
    own = start_fabric.COMPILED_PREFIX + "0123456789abcdef"
    for name, taken in ((own, [tag.name]), ("0a1b2c3d", [])):
        with open(tag / name, "wb") as held:
            held.truncate(ncc._MAX_CACHE_FILE_BYTES + 1)
        assert ncc._validated_cache_entry(str(tmp_path)) == taken


def test_with_the_switch_off_the_warm_up_is_mains(
    node, tmp_path, monkeypatch, no_sandbox, runtime_fabric_off
):
    monkeypatch.delitem(sys.modules, _MODULE)
    envs = []

    def runs(argv, *, env, **_kw):
        envs.append(env)
        tag = Path(env[ncc.NODE_COMPILE_CACHE_ENV]) / "v22.0.0-x64-0"
        tag.mkdir()
        with open(tag / "compiled-0a", "wb") as held:
            held.truncate(ncc._MAX_CACHE_FILE_BYTES + 1)

    monkeypatch.setattr("kiro_crew.sandbox.run_limited", runs)
    assert not ncc.prewarm_engine_bundle_cache([node, "acp-server.js"], str(tmp_path / "cache"))
    assert set(envs[0]) - set(ncc._windows_startup_env(os.environ)) == {
        "PATH",
        "HOME",
        ncc.NODE_COMPILE_CACHE_ENV,
    }
    assert _MODULE not in sys.modules
