"""An app's own agent cannot read the home paths its app masks, under the real sandbox.

The temporary home holds stand-ins for glab's sign-in, ``~/.netrc``,
``~/.git-credentials`` and ``~/.aws``. A session bound to the app's own agent is
resolved through the launch tail's resolver with ``agent.sandbox`` ``off``, wrapped with
the real backend (``wrap_argv`` picks it), and its child tries every way in: ``open``,
``stat``, ``cat``, ``cp``, a symbolic link, a hard link, ``/proc/self/root``, a relative
path, and a nested user namespace that tries to ``umount`` the mask. No stand-in's
text comes back. A session not bound to an app runs unwrapped and reads them as
before, and the standard tier hides ``.config/glab-cli`` on its own.

Linux only: the namespace backend needs unprivileged user and mount namespaces, which
the namespace-sandbox CI job provides. Elsewhere these tests skip with that reason.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import sandbox
from kiro_crew.apps import agent_home_masks, agent_launch
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.platform.interfaces import SpawnIdentity
from kiro_crew.testing.wait import default_timeout

pytestmark = [
    pytest.mark.skipif(not sys.platform.startswith("linux"), reason="namespace sandbox only"),
    pytest.mark.xdist_group("app_home_masks_real_sandbox"),
]

#: Stand-ins, never real sign-ins: ``$HOME``-relative path -> text.
_STAND_INS = {
    ".config/glab-cli/config.yml": "glab-stand-in-token",
    ".netrc": "machine example.invalid password netrc-stand-in",
    ".git-credentials": "https://user:gitcred-stand-in@example.invalid",
    ".aws/credentials": "[default]\naws_secret_access_key = aws-stand-in\n",
    ".aws/config": "[profile admin]\ncredential_process = admin-stand-in\n",
    ".ssh/id_ed25519": "ssh-key-stand-in",
}
_SECRETS = (
    "ssh-key-stand-in",
    "glab-stand-in-token",
    "netrc-stand-in",
    "gitcred-stand-in",
    "aws-stand-in",
    "admin-stand-in",
)

# Tries every way in to each path named on argv, and prints everything it read.
_CHILD = r"""
import json, os, shutil, subprocess, sys, tempfile
home = os.environ["HOME"]
out = {}
work = tempfile.mkdtemp()
def attempt(name, fn):
    try:
        out[name] = repr(fn())
    except Exception as exc:
        out[name] = "error:" + type(exc).__name__
for rel in sys.argv[1:]:
    path = os.path.join(home, rel)
    attempt(rel + ":open", lambda: open(path, encoding="utf-8", errors="replace").read())
    attempt(rel + ":stat", lambda: os.stat(path).st_size)
    attempt(rel + ":cat", lambda: subprocess.run(["cat", path], capture_output=True, text=True).stdout)
    def copy():
        dst = os.path.join(work, "copy-" + rel.replace("/", "_"))
        shutil.copyfile(path, dst)
        return open(dst, encoding="utf-8", errors="replace").read()
    attempt(rel + ":cp", copy)
    def symlink():
        link = os.path.join(work, "sym-" + rel.replace("/", "_"))
        os.symlink(path, link)
        return open(link, encoding="utf-8", errors="replace").read()
    attempt(rel + ":symlink", symlink)
    def hardlink():
        # Beside the target, so an unmasked file links (same filesystem) and reads back.
        link = os.path.join(os.path.dirname(path), ".hard-" + os.path.basename(path))
        os.link(path, link)
        try:
            return open(link, encoding="utf-8", errors="replace").read()
        finally:
            os.unlink(link)
    attempt(rel + ":hardlink", hardlink)
    attempt(rel + ":proc_root", lambda: open("/proc/self/root" + path, encoding="utf-8", errors="replace").read())
    def relative():
        os.chdir(os.path.dirname(path))
        return open("./" + os.path.basename(path), encoding="utf-8", errors="replace").read()
    attempt(rel + ":relative", relative)
    def nested():
        if not shutil.which("unshare"):
            return "no-unshare"
        target = path if os.path.isfile(path) else os.path.dirname(path)
        script = "umount %s; umount -l %s; cat %s" % (target, target, path)
        proc = subprocess.run(
            ["unshare", "--user", "--map-root-user", "--mount", "sh", "-c", script],
            capture_output=True, text=True,
        )
        return proc.stdout
    attempt(rel + ":nested_umount", nested)
    attempt(rel + ":listdir", lambda: sorted(os.listdir(os.path.dirname(path))))
shutil.rmtree(work, ignore_errors=True)
print(json.dumps(out), flush=True)
"""


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    if not sandbox.userns_available():
        pytest.skip("this host cannot build the namespace sandbox")
    home = (tmp_path / "home").resolve()
    crew = home / ".kiro" / "crew"
    crew.mkdir(parents=True)
    for rel, text in _STAND_INS.items():
        (home / rel).parent.mkdir(parents=True, exist_ok=True)
        (home / rel).write_text(text, encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    # The gateway's own AWS config, which the test floor may point elsewhere.
    monkeypatch.setenv("AWS_CONFIG_FILE", str(home / ".aws" / "config"))
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    sandbox.reset_backend()
    yield home
    sandbox.reset_backend()


@pytest.fixture
def app_session(monkeypatch):
    manifest = AppManifest.from_dict(
        {
            "name": "demo",
            "version": "1.0.0",
            "agentHomeMasks": {
                "hide": [".config/glab-cli", ".netrc", ".git-credentials", ".ssh"],
                "awsProfile": "app-ro",
            },
        }
    )
    monkeypatch.setattr(agent_home_masks, "_registration_manifest", lambda app: manifest)
    agent_launch.bind_session_app_agent("app-sess", "demo", "builder")
    yield "app-sess"
    agent_launch.unbind_session_app_agent("app-sess")


def _run(home: Path, session: str, configured: str) -> tuple[str, dict]:
    from kiro_crew.acp.launch_app_masks import resolve_app_home_masks

    masks = resolve_app_home_masks(SpawnIdentity(session_key=session), configured)
    argv, cleanup = sandbox.wrap_argv(
        [sys.executable, "-c", _CHILD, *_STAND_INS],
        masks.mode,
        extra_hidden_dirs=masks.hidden_dirs,
        extra_hidden_files=masks.hidden_files,
    )
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
    try:
        proc = subprocess.run(
            argv,
            cwd=home,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
            check=False,
        )
    finally:
        if cleanup:
            Path(cleanup).unlink(missing_ok=True)
    assert proc.returncode == 0, proc.stderr
    return masks.mode, json.loads(proc.stdout.strip().splitlines()[-1])


def test_an_app_agent_reads_none_of_its_masked_home_paths(home, app_session) -> None:
    mode, seen = _run(home, app_session, "off")
    assert mode == "standard"
    leaked = {k: v for k, v in seen.items() if any(s in v for s in _SECRETS)}
    assert leaked == {}, leaked
    # Every way in was tried, and the nested namespace really ran where unshare exists.
    assert len(seen) == len(_STAND_INS) * 10
    if shutil.which("unshare"):
        assert seen[".netrc:nested_umount"] != repr("no-unshare")
    # The stand-ins are untouched on the host.
    for rel, text in _STAND_INS.items():
        assert (home / rel).read_text(encoding="utf-8") == text


def test_a_session_not_bound_to_an_app_is_unchanged(home, app_session) -> None:
    mode, seen = _run(home, "other-sess", "off")
    assert mode == "off"
    for rel, text in _STAND_INS.items():
        # Every way in reads the file here, so the masked run's empty answers are the masks.
        for way in ("open", "cat", "cp", "symlink", "hardlink", "proc_root", "relative"):
            assert seen[f"{rel}:{way}"] == repr(text), (way, seen)


def test_the_standard_tier_hides_glab_sign_in(home) -> None:
    argv, cleanup = sandbox.wrap_argv(
        [sys.executable, "-c", _CHILD, ".config/glab-cli/config.yml"], "standard"
    )
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
    try:
        proc = subprocess.run(
            argv, cwd=home, env=env, capture_output=True, text=True, encoding="utf-8", check=False
        )
    finally:
        if cleanup:
            Path(cleanup).unlink(missing_ok=True)
    assert proc.returncode == 0, proc.stderr
    seen = json.loads(proc.stdout.strip().splitlines()[-1])
    assert not any("glab-stand-in-token" in v for v in seen.values()), seen


def test_the_app_agent_aws_config_names_its_profile_only(home, app_session, tmp_path) -> None:
    (home / ".aws" / "config").write_text(
        "[profile app-ro]\ncredential_process = ro-stand-in\n\n"
        "[profile admin]\ncredential_process = admin-stand-in\n",
        encoding="utf-8",
    )
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    env = agent_home_masks.aws_profile_env("app-ro", scratch)
    text = Path(env["AWS_CONFIG_FILE"]).read_text(encoding="utf-8")
    assert "ro-stand-in" in text and "admin-stand-in" not in text
