"""The policy files a running sandbox shows after the operator changes them on the host.

Each test starts a child under the real namespace sandbox in a data home with no policy
files, so the launcher creates them, then plays the operator outside it.

Linux needs unprivileged user and mount namespaces, which the namespace-sandbox CI job
provides and the shard runners do not, so there these tests skip with that reason.
"""

from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

import pytest

from kiro_crew import sandbox
from kiro_crew.sandbox import userns_available

pytestmark = [
    pytest.mark.skipif(sys.platform != "linux", reason="the namespace launcher is Linux-only"),
    pytest.mark.skipif(
        not userns_available(),
        reason="this host cannot build the namespace sandbox (no unprivileged user and mount "
        "namespaces)",
    ),
    pytest.mark.xdist_group("policy_files_real_sandbox"),
]

LEAVES = ("security_policy.json", "app_admission.json")
OPERATOR_TEXT = '{"written": "by the operator"}\n'

# For each line it gets: what the file holds, and the errno of an append to it.
_CHILD = r"""
import json, sys
print("READY", flush=True)
for line in sys.stdin:
    path = line.rstrip("\n")
    text = open(path, encoding="utf-8").read()
    try:
        open(path, "a").close()
        refused = 0
    except OSError as exc:
        refused = exc.errno
    print(json.dumps([text, refused]), flush=True)
"""


@pytest.fixture
def home(tmp_path, monkeypatch) -> Iterator[Path]:
    home = (tmp_path / "home").resolve()
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setenv("HOME", str(tmp_path))
    sandbox.reset_backend()
    yield home
    sandbox.reset_backend()


@contextmanager
def _sandboxed(home: Path, hidden: tuple[str, ...]) -> Iterator[Callable[[Path], list]]:
    argv = sandbox.namespace_argv(
        [sys.executable, "-c", _CHILD], "standard", extra_hidden_dirs=hidden
    )
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
    with subprocess.Popen(
        argv,
        cwd=home,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    ) as proc:
        assert proc.stdin is not None and proc.stdout is not None
        assert proc.stdout.readline() == "READY\n"

        def look(path: Path) -> list:
            proc.stdin.write(f"{path}\n")
            proc.stdin.flush()
            return json.loads(proc.stdout.readline())

        try:
            yield look
        finally:
            # The child ends at the end of its input, and the launcher reaps it.
            proc.stdin.close()
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()


@pytest.mark.parametrize("leaf", LEAVES)
def test_a_masked_file_shows_the_created_document_and_no_later_edit(home, leaf):
    """An enforced harness's mask: a host edit in place must not reach the running child."""
    path = home / leaf
    with _sandboxed(home, (str(path),)) as look:
        created = path.read_text(encoding="utf-8")
        assert look(path) == [created, errno.EROFS]
        path.write_text(OPERATOR_TEXT, encoding="utf-8")
        assert look(path) == [created, errno.EROFS]
    with _sandboxed(home, (str(path),)) as look:
        assert look(path)[0] == ""


@pytest.mark.parametrize("leaf", LEAVES)
def test_a_masked_file_under_two_spellings_starts_and_shows_its_document(
    tmp_path, monkeypatch, leaf
):
    """A linked HOME, the usual cloud desktop: the mask list names the file by both paths."""
    real = (tmp_path / "real").resolve()
    crew = real / ".kiro" / "crew"
    crew.mkdir(parents=True)
    linked = tmp_path.resolve() / "linked"
    linked.symlink_to(real)
    monkeypatch.setenv("HOME", str(linked))
    monkeypatch.delenv("KIROCREW_HOME", raising=False)
    sandbox.reset_backend()
    spellings = (linked / ".kiro" / "crew" / leaf, crew / leaf)
    for order in (spellings, spellings[::-1]):
        with _sandboxed(crew, tuple(str(path) for path in order)) as look:
            created = (crew / leaf).read_text(encoding="utf-8")
            assert created
            assert [look(path) for path in spellings] == [[created, errno.EROFS]] * 2
    sandbox.reset_backend()


@pytest.mark.parametrize("leaf", LEAVES)
def test_a_file_moved_over_the_created_one_is_read_at_once(home, leaf):
    """The kernel takes the read-only mount off a name another file is moved onto."""
    path = home / leaf
    with _sandboxed(home, ()) as look:
        assert look(path) == [path.read_text(encoding="utf-8"), errno.EROFS]
        (home / "new.json").write_text(OPERATOR_TEXT, encoding="utf-8")
        os.replace(home / "new.json", path)  # rename-ok: fresh tmp dir, no open handle
        assert look(path)[0] == OPERATOR_TEXT
