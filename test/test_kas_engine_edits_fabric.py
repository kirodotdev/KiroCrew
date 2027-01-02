"""Runtime Fabric's changes to Crew's own engine, put in place while Node loads it.

``_ENGINE`` stands in for the engine: working classes around the very texts of the table, so
the preload finds in it what it finds in the real file. Each case runs it under a real Node,
as shipped and with the preload, and compares what the two print.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import os
import random
import re
import subprocess
import sys
from pathlib import Path
from string import Template
from types import SimpleNamespace

import pytest
from node_vm_child import require_node

from kiro_crew import cli_doctor
from kiro_crew.acp import (
    kas_bundle,
    kas_engine_edits_fabric,
    kas_key_preload,
    runtime_liveness,
)
from kiro_crew.acp.harness import kas as kas_harness
from kiro_crew.acp.harness.base import SpawnContext
from kiro_crew.acp.kas_engine_edits_fabric import EDITS, PRELOAD, PRELOAD_NAME, EngineEdit
from kiro_crew.acp.node_compile_cache import (
    _windows_startup_env,
    prewarm_engine_bundle_cache,
)
from kiro_crew.agent_sdk import kas_bundle as sdk_kas_bundle
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import default_timeout

_MODULE = "kiro_crew.acp.kas_engine_edits_fabric"
_NAMES = [edit.name for edit in EDITS]


def _texts(edit: EngineEdit) -> tuple[str, ...]:
    return (edit.find, *edit.needs)


#: The stand-in. It plays what the file it is given holds and prints what came of it: the messages
#: a history's context holds and how many copies that took, the same for a context that held two
#: messages before, and for the request that sums the history up; what two searches of a tool index answer and how often it was built before
#: and after each; what three MCP tools are made of, how many checks of their arguments were made
#: and how many they have; what each chat sent while its servers changed; how long the agent of
#: each model request keeps an idle connection; at which of its looks, one every 10 s, the engine
#: collected its garbage; what it logs of an event loop that was late.
_ENGINE = Template("""
import { readFileSync } from 'node:fs';
import { setImmediate as turn } from 'node:timers/promises';
import { runInNewContext } from 'node:vm';
const a = () => undefined;
const input = JSON.parse(readFileSync(process.argv[2], 'utf8'));
const out = { contexts: [], copies: [], summed: [], built: [], checks: [] };
Object.assign(out, { sent: [], kept: [], collected: [], late: [] });

let copies = 0, built = 0;
const Message = class t { static { a$message'made';
  this.forcedRole = o.forcedRole ?? false; this.userAuthored = o.userAuthored ?? false;
  copies += 1; } };
const Context = class t { static { a$context$with_messages${dedupe}Message$copied };
const assemble = (e, start) => ${history}start);
const ask = (e, { loadedItems }) => [...e, ...loadedItems];
const sumUp = (e, f) => ask(e, { ${summary}Context.empty());
for (const history of input.histories) {
  const messages = history.map(({ role, entries, ...rest }) => new Message(role, entries, rest));
  copies = 0;
  out.contexts.push(assemble(messages, Context.empty()).messages);
  out.copies.push(copies);
  out.contexts.push(assemble(messages, new Context(messages.slice(-2))).messages);
  copies = 0;
  out.contexts.push(sumUp(messages, messages.slice(0, 1)).messages);
  out.summed.push(copies);
}

const textOf = (e, n, r) => n + ' ' + r;
const Search = class {
  constructor() { built += 1; }
  buildFromDocuments(e) { this.texts = e; }
  search(e, n) { return this.texts.filter(({ text }) => text.includes(e)).slice(0, n); }
};
const Tools = class {
  engine;
  constructor(entries, texts) { this.entries = entries; this.buildIndex(texts); }
  $index(r) => textOf${filled}Search($searched(i) => this.entries[i.payload].toolName); }
};
for (const texts of [undefined, ['a handed text']]) {
  const tools = new Tools([
    { serverName: 'disk', toolName: 'read', description: 'a file' },
    { serverName: 'shell', toolName: 'run', description: 'a command' },
  ], texts);
  out.built.push(built);
  out.contexts.push(tools.search('a'), tools.search('file'), Object.keys(tools));
  out.built.push(built);
}

let checks = 0;
const E = { object: (shape) => { checks += 1; return { passthrough: () => ({ shape, any: true }) }; } };
const Tool = class { constructor(made) { Object.assign(this, made); } };
const McpTool = class extends Tool { constructor(e) { super({ ${schema}E${tagged} 'mcp'] }); } };
const made = ['read', 'write', 'run'].map((toolName) =>
  new McpTool({ serverName: 'disk', toolName, inputSchema: { of: toolName } }));
out.contexts.push(made);
out.checks.push(checks, new Set(made.map((tool) => tool.validationSchema)).size);

// A clock of this script's own: it stands still until a timer or a change is due.
let clock = 0;
const timers = new Set();
performance.now = () => clock;
globalThis.clearTimeout = (timer) => timers.delete(timer);
globalThis.setTimeout = (run, ms) => {
  const timer = { run, at: clock + ms, unref: () => timer };
  timers.add(timer);
  return timer;
};
globalThis.clearInterval = globalThis.clearTimeout;
globalThis.setInterval = (run, ms) => {
  const timer = globalThis.setTimeout(() => { timer.at += ms; timers.add(timer); run(); }, ms);
  return timer;
};
const goTo = (time) => {
  for (;;) {
    const [next] = [...timers].filter(({ at }) => at <= time).sort((x, y) => x.at - y.at);
    if (next === undefined) break;
    timers.delete(next);
    clock = next.at;
    next.run();
  }
  clock = time;
};
const Servers = class {
  servers = new Map();
  boundStatus(e, n) {
    let r;
    switch (n) { $connecting }; default: return { name: e, status: n }; }
  }
  snapshot() { let e = []; for (let [n, r] of this.servers) e.push(this.boundStatus(n, r)); $listed
};
const withScopes = (own) => own;
const Publishing = class {
  constructor(deps) { this.deps = deps; }
  $servers
  ${status_of}withScopes$merged
  sessionScopedMcpStatus() { return true; }
  emitMcpStatus(send) { send('status'); }
  publishEventsStatus(send) { send('events'); }
  recordMcpPoolInventory() {}
};
for (const { changes, closes = Infinity, breaks = Infinity } of input.chats) {
  const sent = [], chat = { mcp: new Servers() };
  let made = 0;
  clock = 0;
  const send = (kind) => {
    if (kind === 'status' && clock >= breaks) throw new Error('cannot send');
    const states = Object.fromEntries(chat.mcp.servers);
    sent.push({ kind, at: clock, made, states });
  };
  const publishing = new Publishing({
    sessionState: () => (clock < closes ? chat : undefined),
    broadcastOutboundFor: () => send,
    contextUsage: { refreshBreakdown: () => send('usage') },
    availableToolsManager: { refresh: () => send('tools') },
    slashCommandManager: { refresh: () => send('commands') },
    progressiveContextManager: { onMcpSkillsChanged: () => send('skills') },
    syncEventSubscriptions: () => send('subscriptions'),
  });
  for (const [at, states] of changes) {
    goTo(at);
    for (const name of Object.keys(states)) chat.mcp.servers.set(name, states[name]);
    made += 1;
    publishing.onSessionMcpChanged('a chat');
  }
  goTo(clock + 1000);
  out.sent.push(sent);
}

const proxy = { options: { timeout: 'its own' } };
const request = (url, { agent }) => out.kept.push(agent ? agent.options.timeout : 'as Node does');
const post = (i, c, s, u) => request${posted}() => {});
for (const [url, agent] of [['https://model/'], ['https://model/', proxy], ['http://model/']]) {
  post(new URL(url), {}, 'a message', agent);
}
const isSentAgain = (e, r = '') => { $reset return !1; };
const Reset = class { get labels() { $again;

// An event loop that stood still for a second. Like Node's, the measure knows only when it is on.
clock = 0;
let still = 0;
const measure = { max: 0, enable: () => { measure.max = 1000; } };
const watch = (c, r, e, i, o, s) => { 0$enabled v = 0; $stalled v }); }, r);
  return () => { const b = c.max; $delayed b }); }; };
const summary = watch(measure, 250, 1000, (name) => out.late.push(name), () => clock + still, a);
goTo(250);
still = 1000;
goTo(500);
summary();

// An engine that becomes quiet. A look finds the processor time of the last 10 s and the memory:
// what is held, and, when it collects, what is left.
clock = 0;
let used = 0, memory = [200], running = false;
process.cpuUsage = (since = { user: 0 }) => ({ user: used - since.user, system: 0 });
process.memoryUsage.rss = () => 2 ** 20 * memory.shift();
const Agent = class {
  connection = { closed: new Promise(() => {}) };
  controller = {
    getActiveSubAgentExecutions: () => [],
    hasQueuedExecution: () => false,
    hasRunningTurn: () => { if (running === 'throws') throw new Error('cannot say'); return running; },
  };
  constructor() { $made
  $closes out.collected.push('its client is gone'); }
  $active for (const r of [{ sessionId: 'a chat' }]) { const i = r.sessionId; (r.busy$turns 0; }
    return e; }
};
new Agent();
const garbage = () => new WeakRef({});
let looks = 0;
for (const { times = 1, cpu = 100, held = 300, left = 250, turn: runs = false } of input.looks) {
  for (let n = 0; n < times; n += 1) {
    const dropped = garbage();
    await turn();
    [used, memory, running] = [used + 1000 * cpu, [held, left], runs];
    goTo(clock + 10_000);
    looks += 1;
    if (!memory.length) out.collected.push(dropped.deref() === undefined ? looks : 'nothing');
  }
}
out.gc = runInNewContext('typeof gc');
out.url = import.meta.url;
process.stdout.write(JSON.stringify(out) + '\\n');
""")


def _engine_source() -> str:
    history, summary, index, servers, model, garbage, delay, check = EDITS
    texts = {"history": history.find, "summary": summary.find, "servers": servers.find}
    texts |= dict(zip(("index", "filled", "searched"), _texts(index), strict=True))
    texts |= dict(zip(("posted", "reset", "again"), _texts(model), strict=True))
    texts |= dict(zip(("closes", "made", "active", "turns"), _texts(garbage), strict=True))
    texts |= dict(zip(("enabled", "stalled", "delayed"), _texts(delay), strict=True))
    texts |= dict(zip(("schema", "tagged"), _texts(check), strict=True))
    names = ("context", "with_messages", "dedupe", "copied", "message")
    texts |= dict(zip(names, history.needs, strict=True))
    texts |= dict(zip(("status_of", "merged", "listed", "connecting"), servers.needs, strict=True))
    return _ENGINE.substitute(texts)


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


#: When a change is due: at once, or together with the ones after it.
_DUE = {"status": 50, "usage": 150, "tools": 150, "commands": 150}


def _chats() -> list[dict]:
    """Chats whose servers start, connect, fail and start again, close together and far apart."""
    rng = random.Random(11)
    gaps = [0, 1, 3, 9, 40, 49, 50, 51, 149, 150, 400]

    def chat(size: int) -> dict:
        states = dict.fromkeys("abcdef"[: rng.randrange(1, 7)], "connecting")
        at, changes = 0, [(0, dict(states))]
        for _ in range(size):
            at += rng.choice(gaps)
            name = rng.choice(list(states))
            states[name] = rng.choice(["connecting", "connected", "failed"])
            changes.append((at, {name: states[name]}))
        return {"changes": changes}

    return [chat(size) for size in (0, 1, 2, 5, 10, 20, 40, 80)]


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
    first, the preload's lines, and the command line."""
    played = tmp_path / "input.json"

    def start(
        engine: Path,
        *,
        changed: bool = True,
        preload: str = PRELOAD,
        chats: list[dict] | None = None,
        looks: list[dict] | None = None,
        **env: str,
    ) -> SimpleNamespace:
        given = {"histories": _histories(), "chats": _chats() if chats is None else chats}
        given["looks"] = _A_QUIET_MINUTE if looks is None else looks
        played.write_text(json.dumps(given), encoding="utf-8")
        argv = [node, str(engine), str(played)]
        if changed:
            path = kas_key_preload.write_preload(tmp_path / "pre" / PRELOAD_NAME, preload)
            argv = kas_key_preload.with_preload(argv, path)
        done = subprocess.run(
            argv,
            env={**_windows_startup_env(os.environ), **env},
            capture_output=True,
            encoding="utf-8",
            timeout=default_timeout(),
            check=False,
        )
        assert done.returncode == 0, done.stderr
        said = [line for line in done.stderr.splitlines() if "kirocrew.engine.edits" in line]
        out, *others = [json.loads(line) for line in done.stdout.splitlines()]
        return SimpleNamespace(out=out, others=others, said=said, argv=argv)

    return start


_A_QUIET_MINUTE = [{"times": 6}]
_COLLECTED = '[INFO] kirocrew.engine.edits {"collected":{"rssMiB":[300,250],"ms":0}}'


def _write(path: Path, source: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return path


def _line(in_force: list[str], not_found: list[str]) -> str:
    facts = {"inForce": in_force, "notFound": not_found}
    level = "WARN" if not_found else "INFO"
    return f"[{level}] kirocrew.engine.edits {json.dumps(facts, separators=(',', ':'))}"


def test_the_changed_engine_answers_the_same_with_the_repeated_work_gone(run, tmp_path):
    engine = _write(tmp_path / "acp-server.mjs", _engine_source())
    shipped, changed = run(engine, changed=False), run(engine)

    assert changed.out["contexts"] == shipped.out["contexts"]
    assert changed.said == [_line(_NAMES, []), _COLLECTED]
    sizes = [len(history) for history in _histories()]
    assert shipped.out["copies"] == [size * (size + 1) // 2 for size in sizes]
    assert changed.out["copies"] == sizes
    asked = [size + min(size, 1) for size in sizes]  # one more message, when there is a history
    assert shipped.out["summed"] == [size * (size + 1) // 2 for size in asked]
    assert changed.out["summed"] == asked
    # Built at once twice as shipped; with the change, by the first search of each index.
    assert shipped.out["built"] == [1, 1, 2, 2]
    assert changed.out["built"] == [0, 1, 1, 2]
    assert (shipped.out["checks"], changed.out["checks"]) == ([3, 3], [1, 1])
    # A request through a proxy brings an agent, and one to an http address needs none.
    assert shipped.out["kept"] == ["as Node does", "its own", "as Node does"]
    assert changed.out["kept"] == [240_000, "its own", "as Node does"]
    assert (shipped.out["collected"], changed.out["collected"]) == ([], [6])
    # V8's flag for it is off again, or the next start could not use this one's compile cache.
    assert changed.out["gc"] == "undefined"
    assert shipped.out["late"] == ["kas.eventLoop.stallEnded", "kas.eventLoop.delay"]
    assert changed.out["late"] == ["kas.eventLoop.stallEnded"]


@pytest.mark.parametrize("edit", ["reworded", "doubled"])
@pytest.mark.parametrize("at", range(max(len(_texts(row)) for row in EDITS)))
def test_a_text_that_is_not_there_exactly_once_leaves_its_row_as_shipped(run, tmp_path, at, edit):
    """Every row that has an *at*-th text loses it in one run; the others stay in force."""
    hit = [row for row in EDITS if at < len(_texts(row))]
    source = _engine_source()
    for row in hit:
        text = _texts(row)[at]
        if edit == "reworded":
            source = source.replace(text, re.sub(r"[({:]", r"\g<0>/**/", text, count=1))
        else:
            source += f"\n/* {text} */\n"
    engine = _write(tmp_path / "acp-server.mjs", source)
    shipped, changed = run(engine, changed=False), run(engine)

    assert changed.out["contexts"] == shipped.out["contexts"]
    left_out = [row.name for row in hit]
    said = _line([name for name in _NAMES if name not in left_out], left_out)
    assert changed.said == [said, *[_COLLECTED] * ("garbage-returned-when-quiet" not in left_out)]
    works = ("copies", "summed", "built", "sent", "kept", "collected", "late", "checks")
    for name, work in zip(_NAMES, works, strict=True):
        assert (changed.out[work] == shipped.out[work]) is (name in left_out)
    line = kas_engine_edits_fabric.doctor_line(engine, Path("no node")).splitlines()[0]
    assert line.startswith("⚠️") and line.endswith(", ".join(left_out))


def test_no_change_of_a_server_is_lost_or_later_than_its_bound(run, tmp_path):
    """Each thing the engine sent at a change, the changed engine sends no later than the bound
    with that change in it, and it ends on the same last state."""
    engine = _write(tmp_path / "acp-server.mjs", _engine_source())
    shipped, changed = run(engine, changed=False), run(engine)
    for was, now in zip(shipped.out["sent"], changed.out["sent"]):
        for kind, due in _DUE.items():
            before, after = ([one for one in sent if one["kind"] == kind] for sent in (was, now))
            assert after[-1]["states"] == before[-1]["states"]
            for one in before:
                told = [each["at"] for each in after if each["made"] >= one["made"]]
                assert one["at"] <= min(told) <= one["at"] + due
        at_every_change = [[one for one in sent if one["kind"] not in _DUE] for sent in (was, now)]
        assert at_every_change[0] == at_every_change[1]


_UP, _DOWN, _START = "connected", "failed", "connecting"


@pytest.mark.parametrize(
    ("changes", "statuses", "lists"),
    [
        pytest.param(
            [(0, {"a": _START, "b": _START, "c": _START}), (10, {"a": _UP}), (20, {"b": _UP})],
            [0, 50],
            [150],
            id="servers that connect together are told together",
        ),
        pytest.param(
            [(0, {"a": _START, "b": _START}), (60, {"a": _UP}), (64, {"b": _UP})],
            [0, 60, 64],
            [64],
            id="the last server to settle is told at once",
        ),
        pytest.param(
            [
                (0, {"a": _START, "b": _START}),
                (400, {"a": _DOWN}),
                (401, {"a": _START}),
                (402, {"a": _DOWN}),
            ],
            [0, 400, 401, 451],
            [150, 550],
            id="a server that starts again is told before its next failure",
        ),
        pytest.param(
            [
                (0, {"a": _START, "b": _START, "c": _START}),
                (10, {"a": _UP}),
                (20, {"b": _DOWN}),
                (60, {"b": _START}),
                (61, {"b": _DOWN}),
            ],
            [0, 50, 60, 110],
            [150],
            id="so is one whose failure went out with an earlier change",
        ),
        pytest.param(
            [(0, {"a": _UP}), (10, {"a": _UP}), (20, {"a": _UP})],
            [0, 50],
            [0, 160],
            id="a server that changes its tools often",
        ),
    ],
)
def test_when_a_change_of_a_server_is_sent(run, tmp_path, changes, statuses, lists):
    engine = _write(tmp_path / "acp-server.mjs", _engine_source())
    (sent,) = run(engine, chats=[{"changes": changes}]).out["sent"]
    times = {kind: [one["at"] for one in sent if one["kind"] == kind] for kind in _DUE}
    assert times == {"status": statuses, "usage": lists, "tools": lists, "commands": lists}


def test_a_closed_chat_and_a_send_that_throws_end_nothing_else(run, tmp_path):
    engine = _write(tmp_path / "acp-server.mjs", _engine_source())
    changes = [(0, {"a": _START, "b": _START}), (10, {"a": _UP}), (200, {"b": _UP})]
    ran = run(
        engine, chats=[{"changes": changes, "closes": 30}, {"changes": changes, "breaks": 40}]
    )
    closed, broken = (
        [one["at"] for one in sent if one["kind"] in _DUE] for sent in ran.out["sent"]
    )
    assert closed == [0]
    assert broken == [0, *[150] * 3, *[200] * 3]
    assert [line.split("] ")[0] for line in ran.said] == ["[INFO", "[WARN", "[WARN", "[INFO"]


@pytest.mark.parametrize(
    ("looks", "collected"),
    [
        pytest.param(
            [{"times": 30, "held": 279}], [], id="less than 80 MiB more than at the start"
        ),
        pytest.param(
            [{"times": 6, "cpu": 199}, {"times": 30, "held": 329}, {"held": 330}],
            [6, 37],
            id="once, and again after 80 MiB more than it left",
        ),
        pytest.param(
            [{"times": 9, "held": 150}, {"held": 229}, {"held": 230}],
            [11],
            id="80 MiB more than the least it held",
        ),
        pytest.param(
            [{"times": 5}, {"turn": True}, {"times": 7}], [12], id="a turn starts the minute anew"
        ),
        pytest.param(
            [{"times": 5}, {"cpu": 200}, {"times": 7}], [12], id="so does work outside a turn"
        ),
    ],
)
def test_when_a_quiet_engine_collects_its_garbage(run, tmp_path, looks, collected):
    engine = _write(tmp_path / "acp-server.mjs", _engine_source())
    assert run(engine, chats=[], looks=looks).out["collected"] == collected


def test_a_look_that_throws_is_the_last_and_ends_nothing_else(run, tmp_path):
    engine = _write(tmp_path / "acp-server.mjs", _engine_source())
    ran = run(engine, chats=[], looks=[{"turn": "throws"}, {"times": 9}])
    assert ran.out["collected"] == []
    assert ran.said[1:] == ['[WARN] kirocrew.engine.edits {"collectWhenQuiet":"Error: cannot say"}']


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
        url, _, text = ran.out["url"].partition("?kirocrew=")
        assert url == engine.resolve().as_uri() and re.fullmatch("[0-9a-f]{8}", text)
        assert (ran.out["copies"][-1], ran.others[0]["copies"][-1]) == (40, 820)
    assert engine.read_bytes() == before


def test_only_the_first_load_of_the_engine_in_its_main_thread_is_changed(run, tmp_path):
    """The hooks are gone once the engine is loaded, and a thread, which the engine starts
    from a text as here, has nothing to change and says nothing."""
    later = (
        "import { Worker } from 'node:worker_threads';\n"
        "if (import.meta.url.includes('?kirocrew=')) {\n"
        "  await import('./acp-server.mjs');\n"
        "  const thread = new Worker('0', { eval: true });\n"
        "  await new Promise((done, fail) => thread.on('error', fail).on('exit', done));\n"
        "}\n"
    )
    engine = _write(tmp_path / "acp-server.mjs", _engine_source() + later)
    ran = run(engine)
    assert ran.said == [_line(_NAMES, []), _COLLECTED]
    assert ran.out["copies"][-1] == 40
    (again,) = ran.others
    assert (again["url"], again["copies"][-1]) == (engine.resolve().as_uri(), 820)


def _entries(cache: Path) -> dict[Path, int]:
    """Each file of a compile cache and when it was written."""
    return {path: path.stat().st_mtime_ns for path in cache.rglob("*") if path.is_file()}


def test_node_keeps_the_shipped_and_the_changed_text_side_by_side_in_its_compile_cache(
    run, tmp_path
):
    engine, cache = _write(tmp_path / "acp-server.mjs", _engine_source()), tmp_path / "cache"
    run(engine, changed=False, NODE_COMPILE_CACHE=str(cache))
    shipped = _entries(cache)
    run(engine, NODE_COMPILE_CACHE=str(cache))
    both = _entries(cache)
    assert shipped.items() < both.items()
    for changed in (False, True):  # each finds its own entry and writes nothing anew
        run(engine, changed=changed, NODE_COMPILE_CACHE=str(cache))
    assert _entries(cache) == both


@pytest.mark.skipif(sys.platform == "win32", reason="no OS sandbox, so the gateway fills no cache")
def test_the_gateway_fills_the_compile_cache_anew_for_the_changes_of_a_later_release(
    run, tmp_path, monkeypatch
):
    """It keeps an entry that is there, and a sandboxed engine cannot write one."""
    monkeypatch.setattr(
        "kiro_crew.sandbox_spawn.sandboxed_spawn_argv",
        lambda argv, *, env, **_kw: (argv, env, None),
    )
    engine, cache = _write(tmp_path / "acp-server.mjs", _engine_source()), tmp_path / "cache"
    later = kas_engine_edits_fabric._preload(EDITS[:-1])
    for preload in (PRELOAD, later):
        assert prewarm_engine_bundle_cache(run(engine, preload=preload).argv, str(cache))
    filled = _entries(cache)
    run(engine, preload=later, NODE_COMPILE_CACHE=str(cache))
    # Only the small entry of the preload itself, whose path stays the same, is written anew.
    assert len(_entries(cache).items() - filled.items()) == 1


def test_a_node_that_cannot_change_the_text_runs_the_engine_as_shipped(run, tmp_path, monkeypatch):
    engine = _write(tmp_path / "acp-server.mjs", _engine_source())
    old = _write(tmp_path / "old-node.cjs", "delete require('node:module').registerHooks;\n")
    ran = run(engine, NODE_OPTIONS=f"--require {old.as_posix()}")
    assert ran.out["copies"][-1] == 820
    assert [line.split("] ")[0] for line in ran.said] == ["[WARN"]


def test_a_change_that_throws_leaves_the_engine_as_shipped(run, tmp_path):
    engine = _write(tmp_path / "acp-server.mjs", _engine_source())
    broken = kas_engine_edits_fabric._preload((EngineEdit("broken", find=None, put=""),))
    ran = run(engine, preload=broken)
    assert ran.out["copies"][-1] == 820
    assert [line.split(":")[0] for line in ran.said] == [
        '[WARN] kirocrew.engine.edits {"asShipped"'
    ]


async def _logged(lines: list[str], caplog, *, recording: bool = True) -> list[tuple[str, str]]:
    """What the gateway logs, from info level up, of an engine that writes *lines* on stderr.
    The last words it would report of the engine's death have none of the preload's lines."""
    stderr = asyncio.StreamReader()
    stderr.feed_data("\n".join(lines).encode())
    stderr.feed_eof()
    runtime = SimpleNamespace(
        _process=SimpleNamespace(stderr=stderr),
        _stderr_lines=[],
        _saw_auth_failure=False,
        _first_session_ready=True,
        recording_allowed=recording,
    )
    with caplog.at_level(logging.INFO):
        await runtime_liveness._drain_stderr(runtime)
    assert stderr.at_eof()
    own = [line for line in lines if "kirocrew.engine.edits" not in line]
    assert runtime._stderr_lines == (own if recording else [])
    return [(record.levelname, record.getMessage()) for record in caplog.records]


@pytest.mark.asyncio
@pytest.mark.parametrize("recording", [True, False])
async def test_the_gateway_logs_what_the_preload_says_whole(recording, caplog, runtime_fabric_on):
    """A start with every change in force is no warning, and anything that runs as shipped is.
    Of an engine whose output is not to be kept nothing is logged."""
    many = _NAMES * 20  # the drain itself logs 200 characters of a line
    all_fit, one_is_left_out = _line(many, []), _line(many, _NAMES[:1])
    lines = [all_fit, "a line of the engine's own", one_is_left_out]
    said = [("INFO", all_fit), ("WARNING", one_is_left_out)]
    assert await _logged(lines, caplog, recording=recording) == [
        (level, line.split("] ")[1]) for level, line in said if recording
    ]


@pytest.mark.asyncio
async def test_a_credential_in_what_the_preload_says_is_not_logged(caplog, runtime_fabric_on):
    """A change that failed says why in the words of the engine's own error."""
    token = github_classic(seed=7)
    why = json.dumps({"serversChanged": f"Error: https://x:{token}@example.test refused"})
    [(level, said)] = await _logged([f"[WARN] kirocrew.engine.edits {why}"], caplog)
    assert level == "WARNING"
    assert "serversChanged" in said and "refused" in said
    assert token not in said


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
    # main's own preload, which the prewarm does not need
    assert argv[:1] + argv[3:] == prewarmed
    assert not {"--require", "--no-memory-reducer"} & set(prewarmed)
    assert _MODULE not in sys.modules


@pytest.mark.asyncio
async def test_with_the_switch_on_the_engine_and_its_prewarm_start_with_the_preload(
    monkeypatch, tmp_path, runtime_fabric_on
):
    """And without V8's own collector of a quiet program, whose work the preload does."""
    preload = _write(kas_key_preload.preload_dir() / PRELOAD_NAME, "// of an earlier release\n")
    argv, prewarmed = await _plan(monkeypatch, tmp_path)
    ours = ["--require", str(preload), "--no-memory-reducer"]
    assert prewarmed[:4] == [str(tmp_path / "node"), *ours]
    assert argv[:1] + argv[3:] == prewarmed  # the two in between are main's own preload
    assert prewarmed.index(str(tmp_path / "acp-server.js")) > 3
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


def _doctor_rows(capsys) -> list[str]:
    cli_doctor._report_kas_bundle([])
    said = capsys.readouterr().out.splitlines()
    return [line for line in said if line.startswith("  edits:") or PRELOAD_NAME in line]


def test_the_doctor_names_the_changes_that_fit(monkeypatch, tmp_path, capsys, runtime_fabric_on):
    """And the flags of the start, because its `spawn:` row is the argv without them."""
    server = _write(tmp_path / "acp-server.js", _engine_source())
    _installed(monkeypatch, server)
    preload = kas_key_preload.preload_dir() / PRELOAD_NAME
    assert _doctor_rows(capsys) == [
        f"  edits:       ✅ {len(EDITS)} of {len(EDITS)} Runtime Fabric changes fit this engine",
        f"               --require {preload} --no-memory-reducer (added after the node binary)",
    ]
    server.unlink()
    assert "⚠️  cannot read the engine" in _doctor_rows(capsys)[0]


def test_the_doctor_says_nothing_of_them_with_the_switch_off(
    monkeypatch, tmp_path, capsys, runtime_fabric_off
):
    _installed(monkeypatch, _write(tmp_path / "acp-server.js", _engine_source()))
    assert _doctor_rows(capsys) == []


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
