"""Pod provisioning must find a version-manager node toolchain.

``_trusted_bin`` fails closed on anything under ``$HOME`` -- correct for
``git``/``gh``, which run in the credential-bearing tier -- but Kiro Crew's own
installer puts node under ``$HOME``, so ``kirocrew pod provision`` would raise an
unhandled ``FileNotFoundError: 'npm'``. The node toolchain has its own resolution
tier; these tests pin that ``pod.provision`` passes an absolute npm and a node
``PATH``, reports a remedy when none resolves, and leaves an env-less run inheriting.
"""

from __future__ import annotations

import io
import os
from pathlib import Path

from kiro_crew.pod import provision as prov


def _fake_node_bin(d: Path) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    for name in ("node", "npm"):
        f = d / name
        f.write_text("#!/bin/sh\nexit 0\n")
        f.chmod(0o755)
    return d


# --- pod provision ---
def test_provision_passes_an_absolute_npm_and_a_node_path(tmp_path, monkeypatch):
    website = tmp_path / "website"
    website.mkdir()
    node_bin = _fake_node_bin(tmp_path / "nb")
    seen: list[tuple[list[str], dict | None]] = []

    def fake_run(cmd, cwd, env=None):
        seen.append((cmd, env))
        return 0

    monkeypatch.setattr(prov, "_has_node_modules", lambda w: False)
    monkeypatch.setattr(prov, "find_node_tool", lambda n: str(node_bin / n))
    monkeypatch.setattr(prov, "node_augmented_path", lambda base: f"{node_bin}{os.pathsep}{base}")
    monkeypatch.setattr(prov, "_run", fake_run)

    assert prov.ensure_node_modules(website) is True
    argv, env = seen[0]
    assert argv[0] == str(node_bin / "npm")
    assert os.path.isabs(argv[0])
    assert env is not None
    assert env["PATH"].split(os.pathsep)[0] == str(node_bin)


def test_provision_reports_a_remedy_instead_of_raising(tmp_path, monkeypatch, capsys):
    """Before the fix this surfaced as a raw FileNotFoundError traceback from
    subprocess.Popen — no message, no remedy."""
    website = tmp_path / "website"
    website.mkdir()
    monkeypatch.setattr(prov, "_has_node_modules", lambda w: False)
    monkeypatch.setattr(prov, "find_node_tool", lambda n: None)

    def exploding_run(cmd, cwd, env=None):  # pragma: no cover - must not run
        raise AssertionError(f"must not spawn a bare name: {cmd}")

    monkeypatch.setattr(prov, "_run", exploding_run)

    assert prov.ensure_node_modules(website) is False
    err = capsys.readouterr().err
    assert "npm not found" in err
    assert "ensure-node.sh" in err
    assert "KIROCREW_NODE_BIN_DIR" in err


def test_build_dist_bails_out_when_npm_is_unresolvable(tmp_path, monkeypatch):
    checkout = tmp_path / "wt"
    (checkout / "website").mkdir(parents=True)
    monkeypatch.setattr(prov, "has_dist", lambda c: False)
    monkeypatch.setattr(prov, "ensure_node_modules", lambda w: True)
    monkeypatch.setattr(prov, "find_node_tool", lambda n: None)

    def exploding_run(cmd, cwd, env=None):  # pragma: no cover - must not run
        raise AssertionError(f"must not spawn a bare name: {cmd}")

    monkeypatch.setattr(prov, "_run", exploding_run)
    assert prov.build_dist(checkout) is False


def test_run_without_env_still_inherits(tmp_path, monkeypatch):
    """The `env` parameter defaults to None so existing callers (venv/pip steps)
    keep inheriting the parent environment. The step is spawned with a COPY of
    it -- the relay assigns `PYTHONIOENCODING` so a Python step encodes what the
    relay decodes -- and every inherited variable is still present."""
    monkeypatch.setenv("PROVISION_INHERIT_PROBE", "present")
    captured: dict = {}

    class _Proc:
        def __init__(self, *args, **kwargs):
            captured["env"] = kwargs["env"]
            self.stdout = io.StringIO("")
            self.stderr = io.StringIO("")

        def wait(self):
            return 0

    monkeypatch.setattr(prov.subprocess, "Popen", _Proc)
    assert prov._run(["true"], tmp_path) == 0
    assert captured["env"]["PROVISION_INHERIT_PROBE"] == "present"
    assert captured["env"]["PYTHONIOENCODING"] == "utf-8:replace"
    inherited = {k: v for k, v in captured["env"].items() if k != "PYTHONIOENCODING"}
    assert inherited == {k: v for k, v in os.environ.items() if k != "PYTHONIOENCODING"}
