"""A command's whole output reaches the agent, however busy the engine's process is.

The engine builds a command's result 100 ms after the command ended when its pipes are
still open. Under a real Node, a busy process can be told of that end before it read what
the command wrote. Crew's engine starts with a preload that puts the two in order.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from node_vm_child import require_node

from kiro_crew.acp import kas_bundle, kas_engine_output, kas_engine_proxy
from kiro_crew.acp.harness import kas as kas_harness
from kiro_crew.acp.harness.base import SpawnContext
from kiro_crew.agent_sdk.kas_bundle import bundle_spawn_argv
from kiro_crew.testing.wait import default_timeout

#: One worker runs the tests that start Node, so its cold starts do not pile up.
_one_worker = pytest.mark.xdist_group("engine_output_node")


def _run(argv: list[str], folder: Path):
    done = subprocess.run(
        argv,
        cwd=folder,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


# ── the engine's start ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_engine_starts_with_the_preload_and_the_doctor_says_so(monkeypatch, tmp_path):
    preload = tmp_path / "data" / kas_engine_output.PRELOAD_NAME
    monkeypatch.setattr(kas_engine_output, "preload_path", lambda: preload)
    bundle = SimpleNamespace(
        version="0.66.104", node_version="22", node_bin=tmp_path / "node", acp_server=tmp_path / "s"
    )
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: bundle)
    monkeypatch.setattr(kas_harness, "ensure_engine_bundle_cache", lambda *a, **k: None)
    monkeypatch.setattr(kas_engine_proxy, "apply", lambda argv, *_a: (argv, {}))
    monkeypatch.delenv("CLOUD_CONFIG_ENDPOINT", raising=False)
    ctx = SpawnContext(agent="a", work_dir=str(tmp_path), model=None, environ={}, home=tmp_path)
    plan = await kas_harness.KasHarness().resolve_spawn(ctx)
    assert plan.argv[:3] == [str(tmp_path / "node"), "--require", str(preload)]
    assert preload.read_text(encoding="utf-8") == kas_engine_output._PRELOAD
    assert bundle_spawn_argv(bundle)[:3] == plan.argv[:3]


def test_an_engine_starts_without_it_when_it_cannot_be_written(monkeypatch, caplog):
    def refuse(*_a):
        raise OSError("read-only")

    monkeypatch.setattr(kas_engine_output, "write_preload", refuse)
    assert kas_engine_output.apply(["node", "server.js"]) == ["node", "server.js"]
    assert "without the output preload" in caplog.text


# ── what the preload does ──────────────────────────────────────────────────────

_ORDER = """
const { ChildProcess } = require('child_process');
const { Readable } = require('stream');
const pipe = () => new Readable({ read() {} });
const turn = () => new Promise((ok) => setImmediate(ok));
function child(stdout, stderr) {
  const c = new ChildProcess(), seen = [];
  Object.assign(c, { stdout, stderr });
  if (stdout) stdout.on('data', (b) => seen.push(String(b)));
  for (const name of ['exit', 'close']) c.on(name, (...args) => seen.push([name, ...args]));
  return { c, seen };
}
(async () => {
  const out = {};
  {
    // The output arrives in the round of reads after the one the end came in.
    const { c, seen } = child(pipe(), pipe());
    out.listened = c.emit('exit', 3, null);
    out.at_once = [...seen];
    await turn();
    out.same_round = [...seen];
    c.stdout.push('whole');
    await turn();
    await turn();
    out.next_round = [...seen];
    c.emit('close', 3, null);
    await turn();
    await turn();
    out.end = [...seen];
  }
  {
    const { c, seen } = child(pipe(), null);
    c.emit('exit', null, 'SIGKILL');
    c.emit('close', null, 'SIGKILL');
    await turn();
    await turn();
    out.close_first = [...seen];
  }
  {
    const { c, seen } = child(null, null);
    c.emit('exit', 0, null);
    out.no_pipe = [...seen];
  }
  {
    // A reader that comes with the end: Node empties a pipe nobody reads right after it.
    const { c, seen } = child(null, pipe());
    c.emit('exit', 0, null);
    out.unread_pipe = [...seen];
  }
  {
    const done = pipe();
    done.resume();
    done.push(null);
    await new Promise((ok) => done.once('end', ok));
    const { c, seen } = child(done, null);
    c.emit('exit', 0, null);
    out.read_already = [...seen];
  }
  process.stdout.write(JSON.stringify(out));
})();
"""


@_one_worker
def test_an_end_waits_for_one_more_round_of_reads_and_stays_before_close(monkeypatch, tmp_path):
    node = require_node()
    monkeypatch.setattr(kas_engine_output, "preload_path", lambda: tmp_path / "pre" / "o.cjs")
    script = tmp_path / "order.cjs"
    script.write_text(_ORDER, encoding="utf-8")
    seen = _run(kas_engine_output.apply([node, str(script)]), tmp_path)
    assert seen["listened"] is True
    assert seen["at_once"] == [] and seen["same_round"] == []
    assert seen["next_round"] == ["whole", ["exit", 3, None]]
    assert seen["end"] == ["whole", ["exit", 3, None], ["close", 3, None]]
    assert seen["close_first"] == [["exit", None, "SIGKILL"], ["close", None, "SIGKILL"]]
    assert seen["no_pipe"] == [["exit", 0, None]]
    assert seen["unread_pipe"] == [["exit", 0, None]]
    assert seen["read_already"] == [["exit", 0, None]]


#: The engine's rule for a command's result, in a process whose one thread is busy. Each
#: wait is for a state of a real process (``/proc``), so the order is the same every time.
_BUSY = """
const cp = require('child_process'), fs = require('fs');
const dir = process.argv[2];
const ended = (pid) => { try { return fs.readFileSync(`/proc/${pid}/stat`, 'utf8').split(') ')[1][0] === 'Z'; } catch { return true; } };
const until = (ok) => { while (!ok()); };
const busy = (ms) => { const end = Date.now() + ms; until(() => Date.now() >= end); };
// A detached shell that writes *text* once *file* exists, and ends when this process does.
// It is given this process's id: its own parent is another one if this process ended first.
const sh = (file, text) => cp.spawn('/bin/sh', ['-c',
  `while [ ! -e '${dir}/${file}' ]; do kill -0 ${process.pid} 2>/dev/null || exit; sleep 0.01; done; echo ${text}`,
], { stdio: ['ignore', 'pipe', 'pipe'], detached: true });

// The command: it writes and ends once the gate opens.
const command = sh('gate', 'whole');
const output = [];
const result = new Promise((ok) => {
  let timer;
  command.stdout.on('data', (b) => output.push(String(b)));
  command.on('exit', () => { timer = setTimeout(() => ok(output.join('')), 100); });
  command.on('close', () => { clearTimeout(timer); ok(output.join('')); });
});
// One round of reads holds another child's end and a message that takes long to handle;
// the command writes and ends meanwhile. Then the thread is busy for more than 100 ms.
const other = sh('say', 'message');
other.on('spawn', () => setImmediate(() => {
  fs.writeFileSync(`${dir}/say`, '');
  until(() => ended(other.pid));
  busy(20);  // the signal of that end comes right after the state
}));
other.stdout.once('data', () => {
  fs.writeFileSync(`${dir}/gate`, '');
  until(() => ended(command.pid));
  setImmediate(() => busy(250));
});
result.then((text) => { process.stdout.write(JSON.stringify(text)); process.exit(0); });
"""


@_one_worker
@pytest.mark.skipif(sys.platform != "linux", reason="reads a child's state from /proc")
@pytest.mark.parametrize("preload, output", [(False, ""), (True, "whole\n")])
def test_a_busy_engine_gives_a_commands_whole_output(monkeypatch, tmp_path, preload, output):
    """Without the preload the output is lost: that row is why the preload is there."""
    node = require_node()
    monkeypatch.setattr(kas_engine_output, "preload_path", lambda: tmp_path / "pre" / "o.cjs")
    script, gate = tmp_path / "busy.cjs", tmp_path / "gate"
    script.write_text(_BUSY, encoding="utf-8")
    gate.mkdir()
    argv = [node, str(script), str(gate)]
    assert _run(kas_engine_output.apply(argv) if preload else argv, tmp_path) == output
