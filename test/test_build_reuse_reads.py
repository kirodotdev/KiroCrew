"""What a member build's readers keep inside the ``build_reuse.one_build`` block it opens.

The agent spec reader keeps the bytes of a plain read of a regular file, under the
file's identity, and parses them again for each caller. It never keeps a fenced read or
a refusal, so a fenced caller always reads under its own fence and every refusal writes
its own SEL denial row. The Soul reader keeps the record's bytes the same way and checks
its member on every ask. A replaced file, or one whose size, link count or timestamps
move during the block, is read again. A link is never kept, and nothing is kept outside
a block, from one block to the next, or in a block that does not opt in to the two
questions, such as a session start's. The spec reader looks at a file's identity only
where it would keep the read, and only after the UNC gate and the Windows link screen,
which still judge every call. The pinned-memory binding, which a member build asks too,
reads its chat's metadata line once.
"""

from __future__ import annotations

import json
import os
import threading
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from conftest import requires_symlinks
from kiro_crew import agent_discovery, build_reuse, hooks, members, pinned_memory
from kiro_crew.agent_discovery import _read_agent_spec
from kiro_crew.history import ConversationLog

KEY = "dashboard:chat-1-1700000000"
SPEC = {"name": "writer", "tools": ["read"]}


def _build() -> Any:
    """The block a Bot turn's essentials build opens."""
    return build_reuse.one_build(opt_in=True)


def _mine() -> Any:
    """Whether a call runs on this test's thread: every patch is seen by every thread."""
    owner = threading.get_ident()
    return lambda: threading.get_ident() == owner


def _spec(tmp_path: Path, body: dict = SPEC) -> Path:
    path = tmp_path / "agents" / "writer.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


@pytest.fixture
def spec_reads(monkeypatch: pytest.MonkeyPatch) -> Counter:
    reads: Counter = Counter()
    real = agent_discovery._read_spec_bytes
    mine = _mine()

    def counted(path: Path, **kwargs: Any) -> bytes:
        if mine():
            reads[Path(path).name] += 1
        return real(path, **kwargs)

    monkeypatch.setattr(agent_discovery, "_read_spec_bytes", counted)
    return reads


@pytest.fixture
def denials(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    rows: list[str] = []
    real = agent_discovery._audit_denied
    mine = _mine()

    def audited(**row: Any) -> None:
        if not mine():
            return real(**row)
        rows.append(row["error"])
        return None

    monkeypatch.setattr(agent_discovery, "_audit_denied", audited)
    return rows


@pytest.fixture
def identities(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    looked: list[str] = []
    real = build_reuse.file_identity
    mine = _mine()

    def counted(path: Any) -> Any:
        if mine():
            looked.append(Path(path).name)
        return real(path)

    monkeypatch.setattr(build_reuse, "file_identity", counted)
    return looked


@pytest.fixture
def soul_reads(monkeypatch: pytest.MonkeyPatch) -> Counter:
    reads: Counter = Counter()
    real = members.read_bytes_with_retry
    mine = _mine()

    def counted(path: Any, *args: Any, **kwargs: Any) -> bytes:
        if mine():
            reads[Path(path).name] += 1
        return real(path, *args, **kwargs)

    monkeypatch.setattr(members, "read_bytes_with_retry", counted)
    return reads


def test_nothing_is_kept_outside_a_block_or_from_one_block_to_the_next(
    tmp_path, spec_reads, identities
):
    spec = _spec(tmp_path)
    for _ in range(2):
        assert _read_agent_spec(spec, operation="op", source="src") == SPEC
    with build_reuse.one_rebuild(lambda: 0, frozenset({"another.question"})):
        assert _read_agent_spec(spec, operation="op", source="src") == SPEC
    # Where nothing would be kept, the reader does not even look at the file.
    assert identities == []
    for _ in range(2):
        with _build():
            assert _read_agent_spec(spec, operation="op", source="src") == SPEC
    assert spec_reads == {"writer.json": 5}
    assert identities == ["writer.json"] * 2


def test_a_block_that_does_not_opt_in_keeps_neither_the_spec_nor_the_soul(
    tmp_path, spec_reads, soul_reads, identities
):
    spec = _spec(tmp_path)
    members.write_member_soul("writer", member="writer", text="Short answers.", enabled=True)
    with build_reuse.one_build():  # a session start's block
        for _ in range(2):
            assert _read_agent_spec(spec, operation="op", source="src") == SPEC
            assert members.read_member_soul("writer", "writer") == ("Short answers.", True)
        with _build():  # inside it, a member build keeps only what it keeps
            assert _read_agent_spec(spec, operation="op", source="src") == SPEC
            assert members.read_member_soul("writer", "writer") == ("Short answers.", True)
    assert spec_reads == {"writer.json": 3}
    assert soul_reads == {"writer.json": 3}
    assert identities == []


def test_a_plain_spec_read_is_read_once_and_each_caller_gets_its_own_copy(tmp_path, spec_reads):
    spec = _spec(tmp_path)
    with _build():
        first = _read_agent_spec(spec, operation="op", source="src")
        assert first == SPEC
        first["tools"].append("write")
        with build_reuse.one_build():  # a nested block shares the outer one's answers
            again = _read_agent_spec(spec, operation="op", source="src")
        assert again == SPEC
        again["name"] = "changed"
        assert _read_agent_spec(spec, operation="op", source="src") == SPEC
        # Another surface's labels name only its refusals, so it gets the same read.
        assert _read_agent_spec(spec, operation="other_op", source="other") == SPEC
    assert spec_reads == {"writer.json": 1}


def test_a_spec_nested_hundreds_of_levels_deep_is_kept_and_parsed_again(tmp_path, spec_reads):
    spec = tmp_path / "agents" / "deep.json"
    spec.parent.mkdir()
    spec.write_text('{"name": "deep", "a": ' + "[" * 900 + "]" * 900 + "}", encoding="utf-8")
    with _build():
        first = _read_agent_spec(spec, operation="op", source="src")
        again = _read_agent_spec(spec, operation="op", source="src")
    assert first is not None and again is not None and again is not first
    assert again["name"] == "deep"
    assert spec_reads == {"deep.json": 1}


def test_a_spec_written_during_the_block_is_read_again(tmp_path, spec_reads):
    spec = _spec(tmp_path)
    with _build():
        assert _read_agent_spec(spec, operation="op", source="src") == SPEC
        _spec(tmp_path, {"name": "writer", "tools": ["read", "write"]})
        changed = _read_agent_spec(spec, operation="op", source="src")
        assert changed is not None and changed["tools"] == ["read", "write"]
    assert spec_reads == {"writer.json": 2}


def test_a_spec_hardlinked_during_the_build_is_not_served_from_a_kept_read(
    tmp_path, monkeypatch, spec_reads
):
    spec = _spec(tmp_path)
    real_identity = build_reuse.file_identity
    first_ctime_ns: int | None = None

    def windows_identity(path: Any) -> Any:
        # Windows reports the creation time as the change time, so a new link keeps it.
        nonlocal first_ctime_ns
        identity = real_identity(path)
        if identity is None:
            return None
        if first_ctime_ns is None:
            first_ctime_ns = identity.ctime_ns
        return identity._replace(ctime_ns=first_ctime_ns)

    monkeypatch.setattr(build_reuse, "file_identity", windows_identity)
    with _build():
        assert _read_agent_spec(spec, operation="op", source="src") == SPEC
        try:
            os.link(spec, tmp_path / "writer-hardlink.json")
        except (NotImplementedError, OSError) as exc:
            pytest.skip(f"hardlinks are unavailable: {exc}")
        assert _read_agent_spec(spec, operation="op", source="src") is None
    assert spec_reads == {"writer.json": 2}


@requires_symlinks
def test_a_spec_read_through_a_link_is_never_kept(tmp_path, spec_reads):
    target = _spec(tmp_path)
    link = tmp_path / "agents" / "linked.json"
    os.symlink(target, link)
    with _build():
        for _ in range(2):
            assert _read_agent_spec(link, operation="op", source="src") == SPEC
    assert spec_reads == {"writer.json": 2}


def test_a_refused_unc_spelling_is_never_looked_at_and_each_call_writes_its_denial(
    monkeypatch, identities, denials
):
    # On Windows a look at a UNC spelling is itself the SMB probe the gate refuses.
    monkeypatch.setattr(agent_discovery, "_WINDOWS", True)
    monkeypatch.setattr(agent_discovery, "unc_probe_allowed", lambda raw: False)
    share = Path("//evil/share/agents/writer.json")
    with _build():
        for _ in range(2):
            assert _read_agent_spec(share, operation="op", source="src") is None
    assert identities == []
    assert denials == ["untrusted UNC path rejected"] * 2


def test_a_spec_whose_links_the_screen_rewrote_is_never_kept(
    tmp_path, monkeypatch, spec_reads, identities
):
    monkeypatch.setattr(agent_discovery, "_WINDOWS", True)
    target = _spec(tmp_path)
    spelling = tmp_path / "agents" / "linked.json"
    spelling.write_text(json.dumps(SPEC), encoding="utf-8")
    # The screen rewrote the spelling's links to their vetted target, so the spelling's
    # own identity says nothing about the file that is read.
    monkeypatch.setattr(hooks, "_screen_windows_links", lambda raw, *collect: str(target))
    with _build():
        for _ in range(2):
            assert _read_agent_spec(spelling, operation="op", source="src") == SPEC
    assert identities == []
    assert spec_reads == {"writer.json": 2}


def test_a_fenced_read_never_gets_the_plain_answer_and_writes_its_denial(
    tmp_path, spec_reads, denials
):
    spec = _spec(tmp_path)
    with _build():
        assert _read_agent_spec(spec, operation="op", source="src") == SPEC
        assert _read_agent_spec(spec, operation="op", source="src", fence=lambda _p: True) is None
        assert _read_agent_spec(spec, operation="op", source="src", fence=lambda _p: False) == SPEC
    assert spec_reads == {"writer.json": 3}
    assert denials and set(denials) == {"consumer fence rejected"}


def test_a_refused_spec_read_is_never_kept_so_each_writes_its_denial_row(
    tmp_path, monkeypatch, spec_reads, denials
):
    spec = _spec(tmp_path)
    real_fence = agent_discovery._fence_refuses
    mine = _mine()
    monkeypatch.setattr(agent_discovery, "_fence_refuses", lambda real: mine() or real_fence(real))
    with _build():
        assert _read_agent_spec(spec, operation="op", source="src") is None
        assert _read_agent_spec(spec, operation="op", source="src") is None
    assert denials == ["sensitive path rejected"] * 2
    assert not spec_reads


def test_a_soul_record_is_read_once_and_its_member_checked_on_every_ask(soul_reads):
    members.write_member_soul("writer", member="writer", text="Short answers.", enabled=True)
    with _build():
        assert members.read_member_soul("writer", "writer") == ("Short answers.", True)
        assert members.read_member_soul("writer", "writer") == ("Short answers.", True)
        # Name-scoped: the record, written for "writer", reads as none for another member.
        assert members.read_member_soul("writer", "other") == ("", None)
        # A Bot with no Soul has no file to keep, so each ask looks again.
        assert members.read_member_soul("absent", "absent") == ("", None)
        assert members.read_member_soul("absent", "absent") == ("", None)
    assert soul_reads == {"writer.json": 1, "absent.json": 2}


def test_a_soul_saved_during_the_block_is_read_again(soul_reads):
    members.write_member_soul("writer", member="writer", text="Short answers.", enabled=True)
    with _build():
        assert members.read_member_soul("writer", "writer") == ("Short answers.", True)
        members.write_member_soul("writer", member="writer", text="Long answers.", enabled=False)
        assert members.read_member_soul("writer", "writer") == ("Long answers.", False)
    assert soul_reads == {"writer.json": 2}


def test_the_pinned_memory_binding_reads_its_chat_line_once(monkeypatch):
    ConversationLog().append(KEY, "user", "hello")
    reads: list[str] = []
    real = ConversationLog._read_metadata_status
    mine = _mine()

    def counted(log: ConversationLog, key: str) -> tuple[dict, bool]:
        if mine():
            reads.append(key)
        return real(log, key)

    monkeypatch.setattr(ConversationLog, "_read_metadata_status", counted)
    binding = pinned_memory.chat_binding(KEY)
    assert (binding.session_key, binding.store) == (KEY, "")
    assert reads == [KEY]
