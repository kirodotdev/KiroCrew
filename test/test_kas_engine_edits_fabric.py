"""Runtime Fabric's changes to Crew's own engine, put in place while Node loads it.

``_engine_source`` stands in for the engine: working classes around the very texts of the
table, so the preload finds in it what it finds in the real file. Each case runs it under a
real Node, as shipped and with the preload, and compares what the two print.
"""

from __future__ import annotations

import itertools
import json
import os
import random
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from node_vm_child import require_node

from kiro_crew import cli_doctor
from kiro_crew.acp import kas_bundle, kas_engine_edits_fabric, kas_key_preload
from kiro_crew.acp.harness import kas as kas_harness
from kiro_crew.acp.harness.base import SpawnContext
from kiro_crew.acp.kas_engine_edits_fabric import EDITS, PRELOAD, PRELOAD_NAME, EngineEdit
from kiro_crew.acp.node_compile_cache import _windows_startup_env
from kiro_crew.agent_sdk import kas_bundle as sdk_kas_bundle
from kiro_crew.testing.wait import default_timeout

_MODULE = "kiro_crew.acp.kas_engine_edits_fabric"
_NAMES = [edit.name for edit in EDITS]


def _row(name: str) -> EngineEdit:
    return next(edit for edit in EDITS if edit.name == name)


def _texts(edit: EngineEdit) -> tuple[str, ...]:
    return (edit.find, *edit.needs)


def _engine_source() -> str:
    """A module that prints, for each history in the file it is given, the messages its
    context holds and how many message copies that took, and the same for a context that held
    two messages before, then what two searches of a tool index answer and how often it was
    built before and after them."""
    history, index = _row("history-in-one-pass"), _row("tool-index-on-first-use")
    context, with_messages, dedupe, copied, message = history.needs
    filled, searched = index.needs
    return f"""
import {{ readFileSync }} from 'node:fs';
const a = () => undefined;
const out = {{ contexts: [], copies: [], built: [] }};
let copies = 0, built = 0;
const Message = class t {{ static {{ a{message}'made';
  this.forcedRole = o.forcedRole ?? false; this.userAuthored = o.userAuthored ?? false;
  copies += 1; }} }};
const Context = class t {{ static {{ a{context}{with_messages}{dedupe}Message{copied} }};
const assemble = (e, start) => {history.find}start);
const textOf = (e, n, r) => n + ' ' + r;
const Search = class {{
  constructor() {{ built += 1; }}
  buildFromDocuments(e) {{ this.texts = e; }}
  search(e, n) {{ return this.texts.filter(({{ text }}) => text.includes(e)).slice(0, n); }}
}};
const Tools = class {{
  engine;
  constructor(entries, texts) {{ this.entries = entries; this.buildIndex(texts); }}
  {index.find}(r) => textOf{filled}Search({searched}(i) => this.entries[i.payload].toolName); }}
}};
for (const history of JSON.parse(readFileSync(process.argv[2], 'utf8'))) {{
  const messages = history.map(({{ role, entries, ...rest }}) => new Message(role, entries, rest));
  copies = 0;
  out.contexts.push(assemble(messages, Context.empty()).messages);
  out.copies.push(copies);
  out.contexts.push(assemble(messages, new Context(messages.slice(-2))).messages);
}}
for (const texts of [undefined, ['a handed text']]) {{
  const tools = new Tools([
    {{ serverName: 'disk', toolName: 'read', description: 'a file' }},
    {{ serverName: 'shell', toolName: 'run', description: 'a command' }},
  ], texts);
  out.built.push(built);
  out.contexts.push(tools.search('a'), tools.search('file'), Object.keys(tools));
  out.built.push(built);
}}
out.url = import.meta.url;
process.stdout.write(JSON.stringify(out) + '\\n');
"""


def _histories() -> list[list[dict]]:
    """Histories with repeated attachments, tool entries and every optional field."""
    rng = random.Random(7)
    entries = [
        lambda: {"type": "text", "text": f"text {rng.randrange(99)}"},
        lambda: {"type": "toolUse", "id": f"call {rng.randrange(9)}"},
        lambda: {
            "type": "document",
            "document": {"type": rng.choice(["file", "url"]), "path": f"/f{rng.randrange(6)}"},
        },
    ]

    def message(number: int) -> dict:
        made = {
            "role": rng.choice(["human", "bot", "tool"]),
            "entries": [rng.choice(entries)() for _ in range(rng.randrange(4))],
        }
        optional = {"messageId": f"m{number}", "forcedRole": True, "userAuthored": True}
        return made | {key: value for key, value in optional.items() if rng.random() < 0.5}

    return [[message(number) for number in range(size)] for size in (0, 1, 2, 7, 40)]


@pytest.fixture(scope="module")
def node() -> str:
    """The Node on ``PATH``. The engine's own always has ``module.registerHooks``; where the
    one on ``PATH`` has not, the case skips, and on CI it fails."""
    found = require_node()
    probe = "process.exit(typeof require('node:module').registerHooks === 'function' ? 0 : 1)"
    if subprocess.run([found, "-e", probe], timeout=default_timeout(), check=False).returncode:
        (pytest.fail if "CI" in os.environ else pytest.skip)("needs Node 22.15 or newer")
    return found


@pytest.fixture
def run(node, tmp_path):
    """Run an engine file as shipped, or *changed*: what each module printed, the engine's own
    first, and the preload's lines."""
    preload = kas_key_preload.write_preload(tmp_path / "pre" / PRELOAD_NAME, PRELOAD)
    histories = tmp_path / "histories.json"
    histories.write_text(json.dumps(_histories()), encoding="utf-8")

    def start(engine: Path, *, changed: bool = True, **env: str) -> SimpleNamespace:
        argv = [node, str(engine), str(histories)]
        done = subprocess.run(
            kas_key_preload.with_preload(argv, preload) if changed else argv,
            env={**_windows_startup_env(os.environ), **env},
            capture_output=True,
            encoding="utf-8",
            timeout=default_timeout(),
            check=False,
        )
        assert done.returncode == 0, done.stderr
        said = [line for line in done.stderr.splitlines() if "kirocrew.engine.edits" in line]
        out, *others = [json.loads(line) for line in done.stdout.splitlines()]
        return SimpleNamespace(out=out, others=others, said=said)

    return start


def _write(path: Path, source: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return path


def _line(in_force: list[str], not_found: list[str]) -> str:
    facts = {"inForce": in_force, "notFound": not_found}
    return f"[INFO] kirocrew.engine.edits {json.dumps(facts, separators=(',', ':'))}"


def test_the_changed_engine_answers_the_same_with_the_repeated_work_gone(run, tmp_path):
    engine = _write(tmp_path / "acp-server.mjs", _engine_source())
    shipped, changed = run(engine, changed=False), run(engine)

    assert changed.out["contexts"] == shipped.out["contexts"]
    assert changed.said == [_line(_NAMES, [])]
    sizes = [len(history) for history in _histories()]
    assert shipped.out["copies"] == [size * (size + 1) // 2 for size in sizes]
    assert changed.out["copies"] == sizes
    # Built at once twice as shipped; with the change, by the first search of each index.
    assert shipped.out["built"] == [1, 1, 2, 2]
    assert changed.out["built"] == [0, 1, 1, 2]


@pytest.mark.parametrize("edit", ["reworded", "doubled"])
@pytest.mark.parametrize("at", range(max(len(_texts(row)) for row in EDITS)))
def test_a_text_that_is_not_there_exactly_once_leaves_its_row_as_shipped(run, tmp_path, at, edit):
    """Every row that has an *at*-th text loses it in one run; the others stay in force."""
    hit = [row for row in EDITS if at < len(_texts(row))]
    source = _engine_source()
    for row in hit:
        text = _texts(row)[at]
        if edit == "reworded":
            source = source.replace(text, text.replace("(", "(/**/", 1))
        else:
            source += f"\n/* {text} */\n"
    engine = _write(tmp_path / "acp-server.mjs", source)
    shipped, changed = run(engine, changed=False), run(engine)

    assert changed.out["contexts"] == shipped.out["contexts"]
    left_out = [row.name for row in hit]
    assert changed.said == [_line([name for name in _NAMES if name not in left_out], left_out)]
    for name, work in (("history-in-one-pass", "copies"), ("tool-index-on-first-use", "built")):
        assert (changed.out[work] == shipped.out[work]) is (name in left_out)
    line = kas_engine_edits_fabric.doctor_line(engine)
    assert line.startswith("⚠️") and line.endswith(", ".join(left_out))


def test_any_path_to_the_engine_is_found_and_only_its_own_file_is_changed(run, tmp_path):
    folder = tmp_path / "a folder #1 with 100% é"
    source = _engine_source()
    _write(folder / "other.mjs", source)
    engine = _write(folder / "acp-server.mjs", f"{source}\nawait import('./other.mjs');\n")
    before = engine.read_bytes()
    engine.chmod(0o444)  # as a read-only install holds it
    paths = [engine]
    try:
        (tmp_path / "linked").symlink_to(folder, target_is_directory=True)
        paths.append(tmp_path / "linked" / engine.name)
    except OSError:
        pass  # Windows, without the right to make a link
    for path in paths:
        ran = run(path)
        assert ran.out["url"] == f"{engine.resolve().as_uri()}?kirocrew"
        assert (ran.out["copies"][-1], ran.others[0]["copies"][-1]) == (40, 820)
    assert engine.read_bytes() == before


def test_only_the_first_load_of_the_engine_in_its_main_thread_is_changed(run, tmp_path):
    """The hooks are gone once the engine is loaded, and a thread, which the engine starts
    from a text as here, has nothing to change and says nothing."""
    later = (
        "import { Worker } from 'node:worker_threads';\n"
        "if (import.meta.url.endsWith('?kirocrew')) {\n"
        "  await import('./acp-server.mjs');\n"
        "  const thread = new Worker('0', { eval: true });\n"
        "  await new Promise((done, fail) => thread.on('error', fail).on('exit', done));\n"
        "}\n"
    )
    engine = _write(tmp_path / "acp-server.mjs", _engine_source() + later)
    ran = run(engine)
    assert ran.said == [_line(_NAMES, [])]
    assert ran.out["copies"][-1] == 40
    (again,) = ran.others
    assert (again["url"], again["copies"][-1]) == (engine.resolve().as_uri(), 820)


def test_node_keeps_the_shipped_and_the_changed_text_side_by_side_in_its_compile_cache(
    run, tmp_path
):
    engine, cache = _write(tmp_path / "acp-server.mjs", _engine_source()), tmp_path / "cache"

    def entries() -> dict[Path, int]:
        return {path: path.stat().st_mtime_ns for path in cache.rglob("*") if path.is_file()}

    run(engine, changed=False, NODE_COMPILE_CACHE=str(cache))
    shipped = entries()
    run(engine, NODE_COMPILE_CACHE=str(cache))
    both = entries()
    assert shipped.items() < both.items()
    for changed in (False, True):  # each finds its own entry and writes nothing anew
        run(engine, changed=changed, NODE_COMPILE_CACHE=str(cache))
    assert entries() == both


def test_a_node_that_cannot_change_the_text_runs_the_engine_as_shipped(run, tmp_path, monkeypatch):
    engine = _write(tmp_path / "acp-server.mjs", _engine_source())
    old = _write(tmp_path / "old-node.cjs", "delete require('node:module').registerHooks;\n")
    ran = run(engine, NODE_OPTIONS=f"--require {old.as_posix()}")
    assert ran.out["copies"][-1] == 820
    assert [line.split("] ")[0] for line in ran.said] == ["[WARN"]


async def _plan(monkeypatch, tmp_path) -> tuple[list[str], list[str]]:
    """The argv of a spawn, and the one its compile-cache prewarm was given."""
    prewarmed: list[list[str]] = []

    async def crew_signs_in(_environ) -> bool:
        return False

    bundle = SimpleNamespace(
        version="0.66.202",
        node_version="22",
        node_bin=tmp_path / "node",
        acp_server=tmp_path / "acp-server.js",
    )
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: bundle)
    monkeypatch.setattr(kas_harness, "api_key_sign_in_applies_off_loop", crew_signs_in)
    monkeypatch.setattr(
        kas_harness, "ensure_engine_bundle_cache", lambda argv, **_kw: prewarmed.append(argv)
    )
    ctx = SpawnContext(agent="a", work_dir=str(tmp_path), model=None, environ={}, home=tmp_path)
    plan = await kas_harness.KasHarness().resolve_spawn(ctx)
    return plan.argv, *prewarmed


@pytest.mark.asyncio
async def test_with_the_switch_off_the_engine_starts_as_main_starts_it(
    monkeypatch, tmp_path, runtime_fabric_off
):
    monkeypatch.delitem(sys.modules, _MODULE)
    argv, prewarmed = await _plan(monkeypatch, tmp_path)
    assert argv == prewarmed and "--require" not in argv
    assert _MODULE not in sys.modules


@pytest.mark.asyncio
async def test_with_the_switch_on_the_engine_and_its_prewarm_start_with_the_preload(
    monkeypatch, tmp_path, runtime_fabric_on
):
    argv, prewarmed = await _plan(monkeypatch, tmp_path)
    preload = kas_key_preload.preload_dir() / PRELOAD_NAME
    assert argv[:3] == [str(tmp_path / "node"), "--require", str(preload)]
    assert argv == prewarmed
    assert argv.index(str(tmp_path / "acp-server.js")) > 2
    assert preload.read_text(encoding="utf-8") == PRELOAD


def test_a_preload_that_cannot_be_written_leaves_the_start_as_it_is(monkeypatch, tmp_path, caplog):
    blocked = _write(tmp_path / "a file", "")
    monkeypatch.setattr(kas_engine_edits_fabric, "preload_dir", lambda: blocked)
    argv = ["node", "acp-server.js"]
    assert kas_engine_edits_fabric.apply(argv) == argv
    assert "runs as shipped" in caplog.text


def _installed(monkeypatch, server: Path) -> None:
    installed = sdk_kas_bundle.InstalledKasBundle(
        version=sdk_kas_bundle.KAS_PIN_VERSION,
        node_version="22",
        root=server.parent,
        node_bin=server.parent / "node",
        acp_server=server,
    )
    monkeypatch.setattr(sdk_kas_bundle, "installed_bundle", lambda: installed)
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: installed)


def _doctor_row(capsys) -> list[str]:
    cli_doctor._report_kas_bundle([])
    return [line for line in capsys.readouterr().out.splitlines() if line.startswith("  edits:")]


def test_the_doctor_names_the_changes_that_fit(monkeypatch, tmp_path, capsys, runtime_fabric_on):
    server = _write(tmp_path / "acp-server.js", _engine_source())
    _installed(monkeypatch, server)
    assert _doctor_row(capsys) == [
        f"  edits:       ✅ {len(EDITS)} of {len(EDITS)} Runtime Fabric changes fit this engine"
    ]
    server.unlink()
    assert "⚠️  cannot read the engine" in _doctor_row(capsys)[0]


def test_the_doctor_says_nothing_of_them_with_the_switch_off(
    monkeypatch, tmp_path, capsys, runtime_fabric_off
):
    _installed(monkeypatch, _write(tmp_path / "acp-server.js", _engine_source()))
    assert _doctor_row(capsys) == []


def test_the_command_lists_what_a_new_engine_still_fits(monkeypatch, tmp_path, capsys):
    server = _write(tmp_path / "acp-server.js", _engine_source())
    _installed(monkeypatch, server)
    assert kas_engine_edits_fabric.main([]) == 0
    assert capsys.readouterr().out.splitlines() == [
        str(server),
        *(f"  in force  {name}" for name in _NAMES),
    ]
    gone = EDITS[0].find
    other = _write(tmp_path / "new.js", _engine_source().replace(gone, ""))
    assert kas_engine_edits_fabric.main([str(other)]) == 1
    assert capsys.readouterr().out.splitlines()[1:3] == [
        f"  left out  {EDITS[0].name}",
        f"      found 0 times: {gone}",
    ]
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: None)
    assert kas_engine_edits_fabric.main([]) == 2


def test_no_row_reads_or_replaces_what_another_replaces():
    for one, two in itertools.permutations(EDITS, 2):
        assert not [text for text in _texts(two) if one.find in text or text in one.find]
