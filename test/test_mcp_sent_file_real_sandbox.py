"""``file_send`` and a card picture on a shared server, the stub's child in the real sandbox.

The test process plays the server the gateway launched. Each case asserts what that server
gets for a path when the child that reads it runs in the sandbox of the calling chat. A
server that is not shared runs in that sandbox itself, so the same reader runs there too,
and both must agree.

Linux needs unprivileged user and mount namespaces, which the namespace-sandbox CI job
provides and the shard runners do not, so there these tests skip with that reason.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import mcp_caller
from kiro_crew import mcp_mate_decision_cards as cards
from kiro_crew import mcp_sent_file, sandbox
from kiro_crew.browser_harness import upload_copy
from kiro_crew.hooks import safe_read_file_bytes
from kiro_crew.install_liveness import POOLED_BACKEND_ENV, POOLED_BACKEND_VALUE
from kiro_crew.sandbox import userns_available
from kiro_crew.testing.wait import default_timeout

pytestmark = [
    pytest.mark.skipif(sys.platform != "linux", reason="the namespace launcher is Linux-only"),
    pytest.mark.skipif(
        not userns_available(),
        reason="this host cannot build the namespace sandbox (no unprivileged user and mount "
        "namespaces)",
    ),
]

_NONCE, _TOKEN = "0" * 32, "a" * 32
_UNSHARED = (
    "import sys; from kiro_crew.mcp_sent_file import read_chat_file; "
    "data = read_chat_file(sys.argv[1]); sys.stdout.buffer.write(b'none' if data is None else data)"
)


@pytest.fixture(name="places")
def _places(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path.resolve()
    home, crew = root / "home", root / "crew"
    chats = {name: root / "scratch" / name for name in ("mine", "other")}
    for folder in (home / ".docker", crew, *chats.values()):
        folder.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    monkeypatch.setenv(POOLED_BACKEND_ENV, POOLED_BACKEND_VALUE)
    mcp_caller.set_current_tenant_nonce(_NONCE)
    mcp_caller.CURRENT_CALL_META.set({mcp_sent_file.SENT_FILE_META_KEY: _TOKEN})
    sandbox.reset_backend()
    yield {"home": home, "crew": crew, **chats}
    mcp_caller.CURRENT_CALL_META.set(None)
    mcp_caller.set_current_tenant_nonce("")
    sandbox.reset_backend()


def _in_sandbox(places: dict[str, Path], tier: str, argv: list[str], stdin: bytes = b"") -> bytes:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("KIROCREW_SANDBOX_ACTIVE", POOLED_BACKEND_ENV)
    }
    env["PYTHONPATH"] = str(Path(mcp_sent_file.__file__).parents[1])
    wrapped = sandbox.namespace_argv(
        [sys.executable, "-P", *argv], tier, extra_hidden_dirs=(str(places["other"]),)
    )
    done = subprocess.run(
        wrapped,
        cwd=places["mine"],
        env=env,
        input=stdin,
        capture_output=True,
        timeout=default_timeout(),
    )
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    return done.stdout


def _stub_copies(
    places: dict[str, Path],
    tier: str,
    path: Path,
    tool: str = "file_send",
    args: dict | None = None,
) -> None:
    order = {
        "key": mcp_sent_file.key_for(_NONCE),
        "token": _TOKEN,
        "tool": tool,
        "args": args or {"path": str(path)},
    }
    _in_sandbox(places, tier, ["-m", "kiro_crew.mcp_sent_file"], json.dumps(order).encode())


def _target(places: dict[str, Path], case: str) -> Path:
    """The path the chat names for *case*."""
    path = {
        "own temp file": places["mine"] / "chart.txt",
        "owner's file": places["home"] / "notes.txt",
        "another chat's temp file": places["other"] / "chart.txt",
        "docker folder": places["home"] / ".docker" / "context.txt",
        "link": places["mine"] / "link.txt",
    }[case]
    if case == "link":
        path.symlink_to(_target(places, "docker folder"))
    else:
        path.write_bytes(case.encode())
    return path


@pytest.mark.parametrize("tier", ["standard", "strict"])
@pytest.mark.parametrize(
    ("case", "sent"),
    [
        ("own temp file", True),
        ("owner's file", True),
        ("another chat's temp file", False),
        ("docker folder", False),
        ("link", False),
    ],
)
def test_a_shared_server_sends_what_the_chat_can_open(places, tier, case, sent):
    path = _target(places, case)
    assert safe_read_file_bytes(str(path)) is not None, "the server itself could open it"
    _stub_copies(places, tier, path)
    expected = case.encode() if sent else None
    assert mcp_sent_file.read_chat_file(str(path)) == expected
    assert _in_sandbox(places, tier, ["-c", _UNSHARED, str(path)]) == (expected or b"none")


@pytest.mark.parametrize("tier", ["standard", "strict"])
def test_a_file_swapped_for_a_link_after_the_copy_sends_the_copy(places, tier):
    path, hidden = _target(places, "own temp file"), _target(places, "docker folder")
    _stub_copies(places, tier, path)
    path.unlink()
    path.symlink_to(hidden)
    assert mcp_sent_file.read_chat_file(str(path)) == b"own temp file"


@pytest.mark.parametrize("tier", ["standard", "strict"])
def test_a_link_the_chat_plants_for_its_copy_is_refused(places, tier):
    path, hidden = _target(places, "own temp file"), _target(places, "docker folder")
    _stub_copies(places, tier, path)
    plant = (
        "import os, sys; folder = sys.argv[1]; (name,) = os.listdir(folder); "
        "os.unlink(f'{folder}/{name}'); os.symlink(sys.argv[2], f'{folder}/{name}')"
    )
    _in_sandbox(places, tier, ["-c", plant, str(places["crew"] / "mcp_spill"), str(hidden)])
    with pytest.raises(mcp_sent_file.NotCopiedError):
        mcp_sent_file.read_chat_file(str(path))


@pytest.mark.parametrize("tier", ["standard", "strict"])
@pytest.mark.parametrize(
    ("case", "sent"),
    [
        ("own temp file", True),
        ("owner's file", True),
        ("another chat's temp file", False),
        ("docker folder", False),
        ("link", False),
    ],
)
def test_an_upload_lists_what_the_chat_can_open(places, tier, case, sent):
    path = _target(places, case)
    order = {
        "key": mcp_sent_file.key_for(_NONCE),
        "token": _TOKEN,
        "tool": "browser",
        "args": {"op": "upload", "args": {"ref": "e4", "path": str(path)}},
    }
    _in_sandbox(places, tier, ["-m", "kiro_crew.mcp_sent_file"], json.dumps(order).encode())
    listed = upload_copy.read_list(_TOKEN)
    if not sent:
        assert listed["code"] in ("path_missing", "path_unreadable", "path_symlink")
        return
    (group,) = listed["groups"]
    out = places["crew"] / "staged"
    upload_copy.read_files(_TOKEN, [(out, group["sizes"][0])])
    assert out.read_bytes() == case.encode()


@pytest.mark.parametrize("tier", ["standard", "strict"])
@pytest.mark.parametrize("hidden", ["another chat's temp file", "docker folder"])
def test_a_shared_server_shows_the_card_pictures_the_chat_can_open(places, tier, hidden):
    paths = {case: _target(places, case) for case in ("own temp file", "owner's file", hidden)}
    card = {
        "title": "Good?",
        "kind": "go",
        "answers": [{"id": "a", "label": "Use it"}],
        "images": [{"path": str(path)} for path in paths.values()],
    }
    _stub_copies(places, tier, paths[hidden], cards.OPEN, card)
    for i, (case, path) in enumerate(paths.items()):
        if case == hidden:
            with pytest.raises(cards._PictureError, match="cannot be read"):
                cards._read_picture(f"images[{i}].path", str(path), 100)
        else:
            assert cards._read_picture(f"images[{i}].path", str(path), 100) == case.encode()
