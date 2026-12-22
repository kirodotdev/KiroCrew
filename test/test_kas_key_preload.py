"""``KIRO_API_KEY`` reaches Crew's own engine and none of the processes it starts.

A key-signed bundle spawn carries the ``--require`` preload; a Crew-owned one does
not. Under a real Node, the preload leaves the key in the engine and takes it out
of every child ``child_process`` starts, sync and async, CommonJS and ESM.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.acp import kas_bundle, kas_key_preload
from kiro_crew.acp.harness import kas as kas_harness
from kiro_crew.acp.harness.base import SpawnContext
from kiro_crew.acp.node_compile_cache import _windows_startup_env
from kiro_crew.acp.session_handle import AcpRuntimeError

_KEY = "fake-kiro-api-key-under-test"


async def _plan(monkeypatch, tmp_path, *, key_signs_in):
    async def answer(_environ):
        return key_signs_in

    bundle = SimpleNamespace(
        version="0.66.104", node_version="22", node_bin=tmp_path / "node", acp_server=tmp_path / "s"
    )
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: bundle)
    monkeypatch.setattr(kas_harness, "api_key_sign_in_applies_off_loop", answer)
    monkeypatch.setattr(kas_harness, "ensure_engine_bundle_cache", lambda *a, **k: None)
    ctx = SpawnContext(
        agent="a", work_dir=str(tmp_path), model=None, environ={"KIRO_API_KEY": _KEY}, home=tmp_path
    )
    return await kas_harness.KasHarness().resolve_spawn(ctx)


@pytest.mark.asyncio
async def test_a_key_signed_engine_starts_with_the_preload(monkeypatch, tmp_path):
    preload = tmp_path / "data" / kas_key_preload.PRELOAD_NAME
    monkeypatch.setattr(kas_key_preload, "preload_path", lambda: preload)
    plan = await _plan(monkeypatch, tmp_path, key_signs_in=True)
    assert plan.argv[:3] == [str(tmp_path / "node"), "--require", str(preload)]
    assert preload.read_text(encoding="utf-8") == kas_key_preload._PRELOAD
    assert _KEY not in " ".join(plan.argv)


@pytest.mark.asyncio
async def test_a_crew_owned_engine_starts_without_it(monkeypatch, tmp_path):
    plan = await _plan(monkeypatch, tmp_path, key_signs_in=False)
    assert "--require" not in plan.argv


@pytest.mark.asyncio
async def test_a_key_signed_engine_does_not_start_without_the_preload(monkeypatch, tmp_path):
    def refuse():
        raise OSError("read-only")

    monkeypatch.setattr(kas_key_preload, "ensure_preload", refuse)
    with pytest.raises(AcpRuntimeError, match="key preload"):
        await _plan(monkeypatch, tmp_path, key_signs_in=True)


def test_ensure_preload_rewrites_a_changed_file(monkeypatch, tmp_path):
    preload = tmp_path / "p" / kas_key_preload.PRELOAD_NAME
    monkeypatch.setattr(kas_key_preload, "preload_path", lambda: preload)
    assert kas_key_preload.ensure_preload() == str(preload)
    preload.write_text("tampered", encoding="utf-8")
    kas_key_preload.ensure_preload()
    assert preload.read_text(encoding="utf-8") == kas_key_preload._PRELOAD
    preload.write_bytes(b"\xff\xfe not utf-8")
    kas_key_preload.ensure_preload()
    assert preload.read_text(encoding="utf-8") == kas_key_preload._PRELOAD


_CHILD = "process.stdout.write(JSON.stringify(process.env.KIRO_API_KEY ?? null))"

_ENGINE = """
import cp, { spawn, spawnSync, execSync, execFileSync, execFile, exec, fork } from 'node:child_process';
const node = process.execPath;
const child = %(child)s;
const out = {};
out.engine = process.env.KIRO_API_KEY ?? null;
out.spawnSync = JSON.parse(spawnSync(node, ['-e', child]).stdout.toString());
out.spawnSyncEnv = JSON.parse(
  spawnSync(node, ['-e', child], { env: { ...process.env } }).stdout.toString());
out.spawnSyncNull = JSON.parse(spawnSync(node, ['-e', child], null).stdout.toString());
out.execFileSync = JSON.parse(execFileSync(node, ['-e', child]).toString());
out.execSync = JSON.parse(execSync(`"${node}" child.cjs`).toString());
out.cpSpawnSync = JSON.parse(cp.spawnSync(node, ['-e', child]).stdout.toString());
const collect = (proc) => new Promise((ok) => {
  let text = ''; proc.stdout.on('data', (d) => { text += d; }); proc.on('close', () => ok(JSON.parse(text)));
});
out.spawn = await collect(spawn(node, ['-e', child], { env: { ...process.env } }));
out.spawnDefault = await collect(spawn(node, ['-e', child]));
out.execFile = await new Promise((ok) => execFile(node, ['-e', child], (e, so) => ok(JSON.parse(so))));
out.exec = await new Promise((ok) => exec(`"${node}" child.cjs`, (e, so) => ok(JSON.parse(so))));
out.fork = await collect(fork(process.argv[2], [], { silent: true }));
process.stdout.write(JSON.stringify(out));
"""


def _node_env(node: str) -> dict[str, str]:
    """The start environment of the version probe and the run: no inherited ``NODE_OPTIONS``."""
    return {
        **_windows_startup_env(os.environ),
        # Windows: execSync/exec need an absolute cmd.exe; only its path is carried.
        **{k: v for k, v in os.environ.items() if k.upper() == "COMSPEC"},
        "PATH": str(Path(node).parent),
    }


def _node() -> str | None:
    """The Node on PATH when it is 18 or newer (top-level await, ``??``), else None."""
    node = shutil.which("node")
    if node is None:
        return None
    try:
        done = subprocess.run(
            [node, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,  # flake-ok: a hang guard on a version probe, not a wait
            env=_node_env(node),
            check=True,
        )
        major = int(done.stdout.strip().lstrip("v").split(".")[0])
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return node if major >= 18 else None


_NODE = _node()


@pytest.mark.skipif(_NODE is None, reason="needs Node 18 or newer")
def test_a_node_option_the_shell_sets_does_not_hide_node(monkeypatch):
    monkeypatch.setenv("NODE_OPTIONS", "--no-such-node-option")
    assert _node() == _NODE


@pytest.mark.skipif(_NODE is None, reason="needs Node 18 or newer")
def test_the_preload_keeps_the_key_in_the_engine_and_out_of_every_child(monkeypatch, tmp_path):
    preload = tmp_path / "pre" / kas_key_preload.PRELOAD_NAME
    monkeypatch.setattr(kas_key_preload, "preload_path", lambda: preload)
    child = tmp_path / "child.cjs"
    child.write_text(_CHILD, encoding="utf-8")
    engine = tmp_path / "engine.mjs"
    engine.write_text(_ENGINE % {"child": json.dumps(_CHILD)}, encoding="utf-8")
    argv = kas_key_preload.with_preload(
        [_NODE, str(engine), str(child)], kas_key_preload.ensure_preload()
    )
    done = subprocess.run(
        argv,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,  # flake-ok: a hang guard on a real Node run, not a wait
        cwd=str(tmp_path),
        env={**_node_env(_NODE), "KIRO_API_KEY": _KEY},
        check=True,
    )
    seen = json.loads(done.stdout)
    assert seen.pop("engine") == _KEY
    assert seen and all(value is None for value in seen.values()), seen
