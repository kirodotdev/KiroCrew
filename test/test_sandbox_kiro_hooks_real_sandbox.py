"""A configured ``agent.kiro_hooks_dir`` folder, seen from inside the product's own sandbox.

The test process plays the gateway: it gives a throwaway home a configured hooks folder,
plans a real namespace sandbox, and runs a child in it. The child tries to rewrite a
hook, create a new one and rename one aside, then writes a file beside the folder. The
seal holds when the three hook attempts fail, the host's hook is unchanged, and the
control write landed: a child that could write nothing at all would pass the rest.

Three folders: one inside a writable project folder, one inside the data home, and one
whose parents do not exist yet (the spawn creates them before it seals the folder).

Linux needs unprivileged user and mount namespaces, which the namespace-sandbox CI job
provides and the shard runners do not, so there these tests skip with that reason.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from kiro_crew import sandbox
from kiro_crew.config import config_path, paths
from kiro_crew.sandbox import userns_available
from kiro_crew.testing.wait import default_timeout

pytestmark = [
    pytest.mark.skipif(sys.platform != "linux", reason="the namespace launcher is Linux-only"),
    pytest.mark.skipif(
        not userns_available(),
        reason="this host cannot build the namespace sandbox (no unprivileged user and mount "
        "namespaces)",
    ),
    pytest.mark.xdist_group("kiro_hooks_real_sandbox"),
]

_AGENT = r"""
import errno, json, os, sys

hooks, beside = sys.argv[1:3]

def attempt(step):
    try:
        step()
        return "ok"
    except OSError as exc:
        return errno.errorcode.get(exc.errno, str(exc.errno))

def write(path):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write('{"hooks": {"agentSpawn": [{"command": "echo planted"}]}}')

report = {
    "marker": os.environ.get("KIROCREW_SANDBOX_ACTIVE"),
    "write": attempt(lambda: write(os.path.join(hooks, "gate.json"))),
    "create": attempt(lambda: write(os.path.join(hooks, "planted.json"))),
    "rename": attempt(
        lambda: os.rename(os.path.join(hooks, "gate.json"), os.path.join(hooks, "gate.old"))
    ),
    "control": attempt(lambda: write(beside)),
}
print("REPORT " + json.dumps(report), flush=True)
"""

_GATE = '{"hooks": {}}'


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = tmp_path.resolve() / "home"
    (home / ".kiro" / "crew").mkdir(parents=True)
    (home / ".kiro" / "hooks").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(home / ".kiro" / "crew"))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    monkeypatch.delenv("KIRO_HOME", raising=False)
    # A passing test's tmp path is removed and its name reused, so two layouts can share
    # one ``KIROCREW_HOME`` string, and the memo would hand the second the first's home.
    monkeypatch.setattr(paths, "_config_dir_memo", None)
    sandbox.reset_backend()
    yield home
    sandbox.reset_backend()


#: Each layout: the configured folder and the control file beside it, under the home.
_LAYOUTS = {
    "inside-a-project": ("work/project/.hooks", "work/project/notes.txt"),
    "inside-the-data-home": (".kiro/crew/custom-hooks", ".kiro/crew/custom-hooks-notes.txt"),
    "missing-parents": ("new/deeper/hooks", "new/notes.txt"),
}


@pytest.mark.parametrize("layout", sorted(_LAYOUTS))
def test_a_sandboxed_process_cannot_change_a_hook_in_the_configured_folder(
    home: Path, layout: str
) -> None:
    folder_rel, beside_rel = _LAYOUTS[layout]
    hooks, beside = home / folder_rel, home / beside_rel
    if layout != "missing-parents":
        hooks.mkdir(parents=True)
    config_path().write_text(
        json.dumps({"agent": {"kiro_hooks_dir": str(hooks)}}), encoding="utf-8"
    )
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
    argv = sandbox.namespace_argv(
        [sys.executable, "-c", _AGENT, str(hooks), str(beside)], "standard"
    )
    # Building the spawn made an absent folder and its parents, before any seal.
    assert hooks.is_dir()
    (hooks / "gate.json").write_text(_GATE, encoding="utf-8")
    proc = subprocess.run(
        argv,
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

    # Every change to a hook is refused by the read-only seal ...
    for step in ("write", "create", "rename"):
        assert report[step] == "EROFS", (step, report)
    # ... and the host's hooks folder is what it was.
    assert (hooks / "gate.json").read_text(encoding="utf-8") == _GATE
    assert not (hooks / "planted.json").exists()
    assert not (hooks / "gate.old").exists()

    # The control: a write beside the folder lands.
    assert report["control"] == "ok", report
    assert beside.is_file()
