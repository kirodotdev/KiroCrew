"""A read-only seal's parent directory, and an app-declared credential mask's, stay put
inside the product's own Linux sandbox; and ``config.json``, whose per-file seal a
gateway save detaches, stays sealed by its content for every enforcement reader.

The seal on ``~/.kiro/agents`` is a bind on that path, and a bind moves with a renamed
parent, which would free the sealed name for the agent to fill; a link at the sealed
name, or one met inside another link's target, frees it the same way. The child reports
the launcher's marker, so a run that never entered the sandbox fails instead of passing
on the host's own view.

Linux needs unprivileged user and mount namespaces, which the namespace-sandbox CI job
provides and the shard runners do not, so there these tests skip with that reason.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from kiro_crew import sandbox
from kiro_crew.config import paths
from kiro_crew.sandbox import userns_available
from kiro_crew.testing.wait import default_timeout

pytestmark = [
    pytest.mark.skipif(sys.platform != "linux", reason="the namespace launcher is Linux-only"),
    pytest.mark.skipif(
        not userns_available(),
        reason="this host cannot build the namespace sandbox (no unprivileged user and mount "
        "namespaces)",
    ),
    pytest.mark.xdist_group("seal_parent_pin_real_sandbox"),
]

_AGENT = r"""
import errno, json, os, sys

kiro = os.path.join(os.environ["HOME"], ".kiro")
held = sys.argv[1]

def attempt(step):
    try:
        step()
        return "ok"
    except OSError as exc:
        return errno.errorcode.get(exc.errno, str(exc.errno))

report = {
    "marker": os.environ.get("KIROCREW_SANDBOX_ACTIVE"),
    "sibling": attempt(lambda: open(os.path.join(kiro, "sibling.txt"), "w").close()),
    "rename": attempt(lambda: os.rename(held, held + ".moved")),
    "unlink": attempt(lambda: os.unlink(held)),
}
print("REPORT " + json.dumps(report), flush=True)
"""


@pytest.fixture(params=["directory", "symlink", "sealed-symlink", "chained-symlink"])
def home(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Path]:
    home = tmp_path.resolve() / "home"
    kiro = home / ".kiro"
    if request.param == "symlink":
        # A supported layout: ``~/.kiro`` is a link, and moving the link frees the name too.
        home.mkdir()
        kiro.symlink_to(tmp_path.resolve() / "elsewhere")
        kiro = kiro.resolve()
    if request.param == "chained-symlink":
        # ``~/.kiro`` leads through a second link, ``~/links/current``, as a dotfiles
        # manager's "current" link does: retargeting that one moves the tree as well.
        (home / "links").mkdir(parents=True)
        (home / "links" / "current").symlink_to(tmp_path.resolve() / "dotfiles-kiro")
        kiro.symlink_to(home / "links" / "current")
        kiro = kiro.resolve()
    if request.param == "sealed-symlink":
        # The sealed ``~/.kiro/agents`` is itself a link: the seal lands on its target.
        (tmp_path.resolve() / "dotfiles-agents").mkdir()
        (kiro / "crew").mkdir(parents=True)
        (kiro / "agents").symlink_to(tmp_path.resolve() / "dotfiles-agents")
    else:
        for leaf in ("agents", "crew"):
            (kiro / leaf).mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(home / ".kiro" / "crew"))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    # A passing test's tmp path is removed and its name reused, so two layouts can share
    # one ``KIROCREW_HOME`` string, and the memo would hand the second the first's home.
    monkeypatch.setattr(paths, "_config_dir_memo", None)
    sandbox.reset_backend()
    yield home
    sandbox.reset_backend()


@pytest.mark.parametrize("mode", ["standard", "strict"])
def test_a_sandboxed_process_cannot_move_the_names_holding_a_sealed_tree(
    home: Path, mode: str
) -> None:
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
    agents = home / ".kiro" / "agents"
    current = home / "links" / "current"
    held = next((p for p in (agents, current) if p.is_symlink()), home / ".kiro")
    proc = subprocess.run(
        sandbox.namespace_argv([sys.executable, "-c", _AGENT, str(held)], mode),
        cwd=home,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    output = proc.stdout + proc.stderr
    assert proc.returncode == 0, output
    (line,) = [ln for ln in proc.stdout.splitlines() if ln.startswith("REPORT ")]
    report = json.loads(line[len("REPORT ") :])
    assert report["marker"] == "1", output
    assert report["rename"] == "EBUSY", output
    assert report["unlink"] == ("EBUSY" if held.is_symlink() else "EISDIR"), output
    # Only the directory itself is held: its other entries stay writable.
    assert report["sibling"] == "ok", output
    assert (home / ".kiro" / "agents").is_dir()


# The agent's side for an app-declared credential mask: move the folders above the file,
# write beside it, read it, then wait while the "gateway" moves the app's data, and read
# it again.
_MASK_AGENT = r"""
import errno, json, os, sys

data, secret = sys.argv[1], sys.argv[2]
app = os.path.dirname(data)

def attempt(step):
    try:
        return {"ok": True, "value": step()}
    except OSError as exc:
        return {"ok": False, "errno": errno.errorcode.get(exc.errno, str(exc.errno))}

def read():
    with open(secret, encoding="utf-8") as fh:
        return fh.read()

def touch():
    open(os.path.join(data, "sibling.txt"), "w").close()

report = {
    "marker": os.environ.get("KIROCREW_SANDBOX_ACTIVE"),
    "rename_data": attempt(lambda: os.rename(data, data + ".moved")),
    "rename_app": attempt(lambda: os.rename(app, app + ".moved")),
    "sibling": attempt(touch),
    "read_before": attempt(read),
}
print("READY", flush=True)
sys.stdin.readline()
report["read_after"] = attempt(read)
report["rename_data_after"] = attempt(lambda: os.rename(data, data + ".moved"))
print("REPORT " + json.dumps(report), flush=True)
"""

_TOKEN = "pd-live-token-value"


@pytest.fixture
def declaring_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A data home with one installed app declaring ``secrets.json`` in its data dir."""
    from kiro_crew.apps import credential_masks

    home = tmp_path.resolve() / "home"
    crew = home / ".kiro" / "crew"
    data = crew / "apps" / "demo" / "data"
    data.mkdir(parents=True)
    (crew / "apps" / "demo" / "app.json").write_text(
        json.dumps({"name": "demo", "version": "1.0.0", "credentialMasks": ["secrets.json"]}),
        encoding="utf-8",
    )
    (data / "secrets.json").write_text(_TOKEN, encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    monkeypatch.setattr(paths, "_config_dir_memo", None)
    credential_masks.clear_cache()
    sandbox.reset_backend()
    yield crew
    sandbox.reset_backend()
    credential_masks.clear_cache()


def _gateway_moves_the_app_data(crew: Path) -> None:
    """What a keep-data uninstall or an install over kept data does from the gateway's
    namespace: a new app folder, same data (an update leaves the folder in place)."""
    apps = crew / "apps"
    (apps / "demo").rename(apps / ".demo-update-old")
    (apps / "demo").mkdir()
    (apps / ".demo-update-old" / "data").rename(apps / "demo" / "data")


@pytest.mark.parametrize("mode", ["standard", "strict"])
def test_a_declared_credential_stays_masked_and_its_folders_stay_put(
    declaring_home: Path, mode: str
) -> None:
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
    data = declaring_home / "apps" / "demo" / "data"
    argv = sandbox.namespace_argv(
        [sys.executable, "-c", _MASK_AGENT, str(data), str(data / "secrets.json")], mode
    )
    proc = subprocess.Popen(
        argv,
        cwd=declaring_home,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        start_new_session=True,
    )
    early: list[str] = []
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            early.append(line)
            if line.strip() == "READY":
                break
        _gateway_moves_the_app_data(declaring_home)
        out, err = proc.communicate("go\n", timeout=default_timeout())
    finally:
        # A failed move or a timeout must not leave the launcher and its child behind.
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate(timeout=default_timeout())
    output = "".join(early) + out + err
    assert proc.returncode == 0, output
    (line,) = [ln for ln in out.splitlines() if ln.startswith("REPORT ")]
    report = json.loads(line[len("REPORT ") :])
    assert report["marker"] == "1", output
    # Neither folder above the declared file can be moved out from under its mask.
    assert report["rename_data"] == {"ok": False, "errno": "EBUSY"}, output
    assert report["rename_app"] == {"ok": False, "errno": "EBUSY"}, output
    # Only the entries are held: the folder's contents stay writable.
    assert report["sibling"]["ok"] is True, output
    # The restored data folder is still pinned through the replacement app folder.
    assert report["rename_data_after"] == {"ok": False, "errno": "EBUSY"}, output
    # The token is unreadable, before and after the gateway moved the data folder.
    for step in ("read_before", "read_after"):
        seen = report[step]
        assert not (seen["ok"] and seen["value"] == _TOKEN), (step, output)
    assert (data / "secrets.json").read_text(encoding="utf-8") == _TOKEN


# The agent's side for config.json: write it while sealed, wait while the "gateway" saves
# it once more, write it again (or delete it), then ask a fresh in-sandbox process --
# an MCP server or hook child has no config watcher -- what the fence and the loader read.
_CONFIG_AGENT = r"""
import errno, json, os, subprocess, sys

cfg, mode, probe = sys.argv[1], sys.argv[2], sys.argv[3]

def attempt():
    try:
        if mode == "deleted":
            os.unlink(cfg)
        else:
            doc = json.load(open(cfg, encoding="utf-8"))
            doc["agent"]["kas_auth"] = "acp-callback"
            with open(cfg, "w", encoding="utf-8") as fh:
                json.dump(doc, fh)
        return "ok"
    except OSError as exc:
        return errno.errorcode.get(exc.errno, str(exc.errno))

report = {"marker": os.environ.get("KIROCREW_SANDBOX_ACTIVE"), "before": attempt()}
print("READY", flush=True)
sys.stdin.readline()
report["after"] = attempt()
child = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True)
report["probe"] = child.stdout.strip() or child.stderr[-2000:]
print("REPORT " + json.dumps(report), flush=True)
"""

_CONFIG_PROBE = r"""
import json
from kiro_crew.agent_sdk import kas_machine
from kiro_crew.config import live, loosening_provenance as lp
from kiro_crew.config.loader import KiroCrewConfig

print(json.dumps({
    "no_watcher": live.snapshot() is None,
    "fence": kas_machine.fenced_token_path(),
    "kas_auth": KiroCrewConfig.load().agent.kas_auth,
    "pending": lp.leaf_pending("config.json"),
}))
"""


@pytest.mark.parametrize("mode", ["edited", "deleted"])
def test_config_json_written_past_a_detached_seal_keeps_the_endorsed_fence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    from kiro_crew.agent_sdk import kas_machine
    from kiro_crew.config import loader
    from kiro_crew.config import loosening_provenance as lp

    home = tmp_path.resolve() / "home"
    crew = home / ".kiro" / "crew"
    crew.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    monkeypatch.setattr(paths, "_config_dir_memo", None)
    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: None)
    sandbox.reset_backend()
    token = home / "machine-token"
    token.write_bytes(b"dummy")
    cfg = crew / "config.json"
    doc = {
        "agent": {"kas_auth": "machine", "kas_token_path": str(token)},
        "dashboard": {"feature_previews": {"crew_client": True}},
    }
    loader.write_config_atomically(cfg, doc)
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
    argv = sandbox.namespace_argv(
        [sys.executable, "-c", _CONFIG_AGENT, str(cfg), mode, _CONFIG_PROBE], "standard"
    )
    proc = subprocess.Popen(
        argv,
        cwd=home,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        start_new_session=True,
    )
    early: list[str] = []
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            early.append(line)
            if line.strip() == "READY":
                break
        # The gateway's save publishes by rename, which detaches the per-file bind.
        doc["agent"]["kas_region"] = "us-east-1"
        loader.write_config_atomically(cfg, doc)
        out, err = proc.communicate("go\n", timeout=default_timeout())
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate(timeout=default_timeout())
        sandbox.reset_backend()
        loader._invalidate_config_cache()
    output = "".join(early) + out + err
    assert proc.returncode == 0, output
    (line,) = [ln for ln in out.splitlines() if ln.startswith("REPORT ")]
    report = json.loads(line[len("REPORT ") :])
    assert report["marker"] == "1", output
    assert report["before"] in ("EROFS", "EBUSY"), output
    # The detach this test is about: the name is writable again in this sandbox.
    assert report["after"] == "ok", output
    assert cfg.exists() is (mode == "edited")
    seen = json.loads(report["probe"])
    assert seen == {
        "no_watcher": True,
        "fence": str(token),
        "kas_auth": "machine",
        "pending": True,
    }, output
    # The gateway's own view agrees: the endorsed copy decides, the leaf waits for review.
    assert kas_machine._fence_from_file() == str(token)
    assert lp.leaf_pending("config.json") is True
    assert [row["leaf"] for row in lp.pending_changes()] == ["config.json"]
