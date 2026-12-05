"""The agents-directory revision and the memo pinned to it, shared by the two
``spec_by_declared_name`` callers.

:func:`kiro_crew.agent_discovery.agents_dir_revision` is a fingerprint strong
enough to pin a read answer to: entry metadata, plus a digest of the bytes of
any entry too young for its metadata to be trusted. It answers ``None`` whenever
freshness cannot be proven (a symlinked spec, a young entry it cannot hash, a
bulk write past the digest budget). Where ``ctime`` is creation time (Windows)
every entry is pinned on its bytes. :class:`kiro_crew.agent_discovery.AgentsDirMemo` holds the store and hit
rules once, so the tool-policy read and the KAS projection cannot drift apart.

The KAS tests pin the second caller: a KAS session start resolves its agent by
parsing every spec in the directory, and with a couple of thousand installed
specs that is the same GIL-holding second the tool-policy read paid. An
unchanged directory must answer from one ``scandir``, and the answer handed to a
session must be a copy the caller owns.
"""

from __future__ import annotations

import json
import logging
import os
import stat
import threading
import time
from pathlib import Path
from typing import Any, Callable
from unittest.mock import MagicMock

import pytest

from kiro_crew import agent_discovery
from kiro_crew.acp import kas_agents
from kiro_crew.testing.wait import wait_until

AGENT = "reviewer"


@pytest.fixture(autouse=True)
def _memo_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_discovery, "AGENTS_DIR_MEMO_ENABLED", True)
    monkeypatch.setattr(agent_discovery, "_AGENTS_DIR_RACY_WINDOW_NS", 0)
    monkeypatch.setattr(kas_agents, "_SPEC_SCAN_MEMO", agent_discovery.AgentsDirMemo())


def _write_spec(path: Path, data: dict[str, Any]) -> None:
    path.write_text(json.dumps(data), encoding="utf-8")


def _bump_mtime(path: Path, seconds: int) -> None:
    """Move *path*'s mtime by a whole number of seconds, so an edit is never
    lost inside one filesystem timestamp tick."""
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + seconds * 1_000_000_000))


def _count_spec_reads(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Record every spec the declared-name scan parses."""
    reads: list[Path] = []
    real_read = agent_discovery._read_agent_spec

    def recording_read(path: Path, **kwargs: Any) -> Any:
        reads.append(path)
        return real_read(path, **kwargs)

    monkeypatch.setattr(agent_discovery, "_read_agent_spec", recording_read)
    return reads


# --- agents_dir_revision -------------------------------------------------------


def test_the_revision_sees_content_and_permission_changes(tmp_path: Path) -> None:
    spec = tmp_path / f"{AGENT}.json"
    _write_spec(spec, {"managedToolPolicy": {}})
    before = agent_discovery.agents_dir_revision(tmp_path)

    _write_spec(spec, {"managedToolPolicy": {}, "description": "changed"})
    after_content = agent_discovery.agents_dir_revision(tmp_path)
    assert after_content is not None
    assert after_content != before

    if os.name != "nt":
        # POSIX exposes permission bits through st_mode. Keep this assertion in
        # the cross-platform test rather than skipping the whole ratchet.
        time.sleep(0.05)
        spec.chmod(stat.S_IRUSR)
        after_mode = agent_discovery.agents_dir_revision(tmp_path)
        assert after_mode is not None
        assert after_mode != after_content
        assert after_mode[0][0][6] != after_content[0][0][6]


_NO_INODE_ON_WINDOWS = pytest.mark.skipif(
    os.name == "nt",
    reason="Windows pins every entry on its bytes, so the age rules these pin do not apply",
)


def _everything_young(monkeypatch: pytest.MonkeyPatch) -> None:
    """Widen the racy window past every timestamp, so every entry is young."""
    monkeypatch.setattr(agent_discovery, "_AGENTS_DIR_RACY_WINDOW_NS", 10**18)


@_NO_INODE_ON_WINDOWS
def test_a_fresh_spec_is_pinned_on_its_bytes_until_the_window_expires(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent_discovery, "_AGENTS_DIR_RACY_WINDOW_NS", 2_000_000_000)
    _write_spec(tmp_path / f"{AGENT}.json", {"managedToolPolicy": {}})
    observed_at = time.time_ns()

    fresh = agent_discovery.agents_dir_revision(tmp_path)
    assert fresh is not None, "one fresh spec must not withdraw the pin"
    assert len(fresh[0][0][8]) == 32, "a young entry is pinned on a digest of its bytes"
    assert agent_discovery.agents_dir_revision(tmp_path) == fresh

    monkeypatch.setattr(agent_discovery.time, "time_ns", lambda: observed_at + 3_000_000_000)
    aged = agent_discovery.agents_dir_revision(tmp_path)
    assert aged is not None
    assert aged[0][0][8] == b"", "an entry older than the window is pinned on metadata alone"


@_NO_INODE_ON_WINDOWS
def test_a_same_tick_rewrite_of_a_young_spec_moves_the_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A same-size rewrite inside one timestamp tick leaves every metadata field
    as it was; the entry's stat is frozen here to stand for that tick. The
    bytes moved, so the revision must, and the memo must serve the new answer."""
    _everything_young(monkeypatch)
    spec = tmp_path / f"{AGENT}.json"
    _write_spec(spec, {"name": AGENT, "tools": ["aaaa"]})
    frozen = spec.stat()
    entry = MagicMock()
    entry.name = spec.name
    entry.is_symlink.return_value = False
    entry.stat.side_effect = lambda **kwargs: frozen
    intercept = _serve_fake_entries(monkeypatch, tmp_path, [entry])
    memo: agent_discovery.AgentsDirMemo[list[str]] = agent_discovery.AgentsDirMemo()

    def compute() -> list[str]:
        return json.loads(spec.read_text(encoding="utf-8"))["tools"]

    intercept["active"] = True
    try:
        before = agent_discovery.agents_dir_revision(tmp_path)
        assert memo.get(tmp_path, AGENT, compute) == ["aaaa"]
        _write_spec(spec, {"name": AGENT, "tools": ["bbbb"]})
        after = agent_discovery.agents_dir_revision(tmp_path)
        served = memo.get(tmp_path, AGENT, compute)
    finally:
        intercept["active"] = False

    assert before is not None and after is not None
    assert before != after
    assert served == ["bbbb"], "the memo served the bytes the rewrite replaced"


@_NO_INODE_ON_WINDOWS
def test_a_continuously_written_directory_still_answers_from_the_memo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every entry young, as in a directory being written all the time: the
    memo still answers between writes, a write beside the specs leaves it
    pinned, and an edit or a newly written agent is seen at once."""
    _everything_young(monkeypatch)
    _write_spec(tmp_path / f"{AGENT}.json", {"name": AGENT})
    other = tmp_path / "other.json"
    _write_spec(other, {"name": "other"})
    memo: agent_discovery.AgentsDirMemo[int] = agent_discovery.AgentsDirMemo()
    calls = 0

    def compute() -> int:
        nonlocal calls
        calls += 1
        return calls

    assert memo.get(tmp_path, AGENT, compute) == 1
    assert memo.get(tmp_path, AGENT, compute) == 1, "a young directory was read uncached"

    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
    assert memo.get(tmp_path, AGENT, compute) == 1, "a stray file withdrew the pin"

    _write_spec(other, {"name": "other", "description": "edited"})
    assert memo.get(tmp_path, AGENT, compute) == 2

    _write_spec(tmp_path / "newcomer.json", {"name": "newcomer"})
    assert memo.get(tmp_path, AGENT, compute) == 3, "a newly written agent was hidden"


@_NO_INODE_ON_WINDOWS
def test_a_bulk_write_past_the_digest_budget_is_not_memoized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _everything_young(monkeypatch)
    monkeypatch.setattr(agent_discovery, "_AGENTS_DIR_RACY_MAX_DIGESTS", 2)
    _write_spec(tmp_path / "a.json", {"name": "a"})
    _write_spec(tmp_path / "b.json", {"name": "b"})
    assert agent_discovery.agents_dir_revision(tmp_path) is not None

    _write_spec(tmp_path / "c.json", {"name": "c"})
    assert agent_discovery.agents_dir_revision(tmp_path) is None

    monkeypatch.setattr(agent_discovery, "_AGENTS_DIR_RACY_MAX_DIGESTS", 64)
    monkeypatch.setattr(agent_discovery, "_AGENTS_DIR_RACY_MAX_DIGEST_BYTES", 20)
    assert agent_discovery.agents_dir_revision(tmp_path) is None


@_NO_INODE_ON_WINDOWS
def test_a_young_entry_that_cannot_be_hashed_gives_no_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _everything_young(monkeypatch)
    _write_spec(tmp_path / f"{AGENT}.json", {"name": AGENT})
    (tmp_path / "odd.json").mkdir()

    assert agent_discovery.agents_dir_revision(tmp_path) is None


@_NO_INODE_ON_WINDOWS
def test_the_revision_sees_a_hard_link_appear(tmp_path: Path) -> None:
    """The hardened reader refuses a spec with a second link, so the link count
    is part of what an answer depends on."""
    agents = tmp_path / "agents"
    agents.mkdir()
    spec = agents / f"{AGENT}.json"
    _write_spec(spec, {"name": AGENT})
    before = agent_discovery.agents_dir_revision(agents)

    os.link(spec, tmp_path / "elsewhere")
    after = agent_discovery.agents_dir_revision(agents)

    assert before is not None and after is not None
    assert (before[0][0][7], after[0][0][7]) == (1, 2)


def test_a_directory_of_thousands_of_specs_is_memoized(tmp_path: Path) -> None:
    """The walk is one ``stat`` per spec and the read it saves is one parse per
    spec, so a large directory is exactly where the memo pays."""
    for i in range(4100):
        _write_spec(tmp_path / f"agent-{i:04d}.json", {"name": f"agent-{i}"})
    memo: agent_discovery.AgentsDirMemo[int] = agent_discovery.AgentsDirMemo()
    calls = 0

    def compute() -> int:
        nonlocal calls
        calls += 1
        return calls

    assert agent_discovery.agents_dir_revision(tmp_path) is not None
    assert memo.get(tmp_path, AGENT, compute) == 1
    assert memo.get(tmp_path, AGENT, compute) == 1, "a large directory was read uncached"
    pin = memo._answers[str(tmp_path)][0]
    assert isinstance(pin, bytes) and len(pin) == 32, "the memo retained the listing itself"


def test_the_revision_is_unavailable_when_the_platform_cannot_prove_freshness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent_discovery, "AGENTS_DIR_MEMO_ENABLED", False)
    _write_spec(tmp_path / f"{AGENT}.json", {"name": AGENT})

    assert agent_discovery.agents_dir_revision(tmp_path) is None


class _FakeScan:
    """The context-manager iterator ``os.scandir`` returns, over fake entries."""

    def __init__(self, entries):
        self._it = iter(entries)

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._it)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def close(self):
        return None


def _serve_fake_entries(
    monkeypatch: pytest.MonkeyPatch, target: Path, entries: list[Any] | OSError
) -> dict[str, bool]:
    """Make ``scandir`` of *target* yield *entries* while ``active`` is set; every
    other directory still reaches the real ``scandir``. An ``OSError`` instance
    in place of the list is raised by the ``scandir`` call itself."""
    real_scandir = os.scandir
    intercept = {"active": False}

    def scan(path=".", *args, **kwargs):
        try:
            is_target = Path(path).resolve() == target.resolve()
        except TypeError:
            is_target = False
        if intercept["active"] and is_target:
            if isinstance(entries, OSError):
                raise entries
            return _FakeScan(entries)
        return real_scandir(path, *args, **kwargs)

    monkeypatch.setattr(agent_discovery.os, "scandir", scan)
    return intercept


def test_a_symlink_entry_is_seen_without_creating_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = MagicMock()
    entry.name = f"{AGENT}.json"
    entry.is_symlink.return_value = True
    intercept = _serve_fake_entries(monkeypatch, tmp_path, [entry])

    intercept["active"] = True
    try:
        assert agent_discovery.agents_dir_revision(tmp_path) is None
    finally:
        intercept["active"] = False
    entry.stat.assert_not_called()


def test_an_unlistable_directory_gives_no_revision_but_keeps_the_catalog_signature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A directory that cannot be listed is not an empty one: a spec inside it
    may still be read directly by name, and an in-place edit of that spec moves
    nothing the revision could see. The catalog signature stays tolerant."""
    _write_spec(tmp_path / f"{AGENT}.json", {"managedToolPolicy": {}})
    intercept = _serve_fake_entries(monkeypatch, tmp_path, PermissionError(13, "Permission denied"))

    intercept["active"] = True
    try:
        assert agent_discovery.agents_dir_revision(tmp_path) is None
        assert agent_discovery._dir_signature(tmp_path) == ()
    finally:
        intercept["active"] = False


def test_an_entry_whose_kind_cannot_be_read_gives_no_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ``DirEntry`` of unknown ``d_type`` answers ``is_symlink`` with an
    ``lstat``, which can fail; freshness is then unprovable and the failure must
    not escape to the caller."""
    entry = MagicMock()
    entry.name = f"{AGENT}.json"
    entry.is_symlink.side_effect = PermissionError(13, "Permission denied")
    intercept = _serve_fake_entries(monkeypatch, tmp_path, [entry])

    intercept["active"] = True
    try:
        assert agent_discovery.agents_dir_revision(tmp_path) is None
    finally:
        intercept["active"] = False
    entry.stat.assert_not_called()


def test_the_revision_ignores_files_the_spec_scans_ignore(tmp_path: Path) -> None:
    _write_spec(tmp_path / f"{AGENT}.json", {"managedToolPolicy": {}})
    before = agent_discovery.agents_dir_revision(tmp_path)
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
    # The directory's own mtime moved, but no scan reads the stray file, so
    # neither the entries nor the revision do.
    after = agent_discovery.agents_dir_revision(tmp_path)
    assert before is not None and after is not None
    assert after == before
    assert [e[0] for e in after[0]] == [f"{AGENT}.json"]


def test_the_catalog_signature_stays_on_where_the_revision_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The catalog caches tolerate a same-tick edit and must keep caching where
    the stricter fingerprint declines; the two walks share a scan, not a contract.

    The symlinked entry is a fake ``DirEntry`` over a real file's ``stat``, so
    no symlink is created (unelevated Windows cannot create one)."""
    target = tmp_path / "real.json"
    _write_spec(target, {"name": "real"})
    real_entry = MagicMock()
    real_entry.name = "real.json"
    real_entry.is_symlink.return_value = False
    real_entry.stat.side_effect = lambda **kwargs: target.stat()
    link_entry = MagicMock()
    link_entry.name = f"{AGENT}.json"
    link_entry.is_symlink.return_value = True
    link_entry.stat.side_effect = lambda **kwargs: target.stat()
    intercept = _serve_fake_entries(monkeypatch, tmp_path, [real_entry, link_entry])

    intercept["active"] = True
    try:
        assert agent_discovery.agents_dir_revision(tmp_path) is None
        signature = agent_discovery._dir_signature(tmp_path)
    finally:
        intercept["active"] = False
    assert sorted(name for name, _ in signature) == sorted([f"{AGENT}.json", "real.json"])
    assert all(mtime > 0 for _, mtime in signature)


# --- AgentsDirMemo -------------------------------------------------------------


def test_the_memo_serves_an_unchanged_directory_and_sees_an_edit(tmp_path: Path) -> None:
    spec = tmp_path / f"{AGENT}.json"
    _write_spec(spec, {"name": AGENT})
    memo: agent_discovery.AgentsDirMemo[int] = agent_discovery.AgentsDirMemo()
    calls = 0

    def compute() -> int:
        nonlocal calls
        calls += 1
        return calls

    assert memo.get(tmp_path, AGENT, compute) == 1
    assert memo.get(tmp_path, AGENT, compute) == 1
    assert memo.get(tmp_path, "someone-else", compute) == 2

    _write_spec(spec, {"name": AGENT, "description": "edited"})
    _bump_mtime(spec, 5)
    assert memo.get(tmp_path, AGENT, compute) == 3


def test_the_memo_stores_nothing_when_compute_raises(tmp_path: Path) -> None:
    _write_spec(tmp_path / f"{AGENT}.json", {"name": AGENT})
    memo: agent_discovery.AgentsDirMemo[int] = agent_discovery.AgentsDirMemo()

    def boom() -> int:
        raise ValueError("refused")

    with pytest.raises(ValueError):
        memo.get(tmp_path, AGENT, boom)
    # Nothing was stored under the key: the next call computes.
    assert memo.get(tmp_path, AGENT, lambda: 7) == 7


def test_the_memo_answer_set_is_capped_per_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent_discovery, "_AGENTS_DIR_MEMO_MAX_KEYS", 2)
    _write_spec(tmp_path / f"{AGENT}.json", {"name": AGENT})
    memo: agent_discovery.AgentsDirMemo[str] = agent_discovery.AgentsDirMemo()

    assert memo.get(tmp_path, "a", lambda: "a1") == "a1"
    assert memo.get(tmp_path, "b", lambda: "b1") == "b1"
    assert memo.get(tmp_path, "a", lambda: "a2") == "a1"
    # A third key overflows the set: it is cleared and the new answer stored.
    assert memo.get(tmp_path, "c", lambda: "c1") == "c1"
    assert memo.get(tmp_path, "a", lambda: "a3") == "a3"


def test_the_catalog_invalidation_point_moves_the_revision_past_memoized_answers(
    tmp_path: Path,
) -> None:
    """In-process spec writers call ``clear_list_agents_cache``; the generation
    in the revision tuple moves, so a stored answer misses and the memo
    computes again without being told."""
    _write_spec(tmp_path / f"{AGENT}.json", {"name": AGENT})
    memo: agent_discovery.AgentsDirMemo[int] = agent_discovery.AgentsDirMemo()
    calls = 0

    def compute() -> int:
        nonlocal calls
        calls += 1
        return calls

    assert memo.get(tmp_path, AGENT, compute) == 1
    assert memo.get(tmp_path, AGENT, compute) == 1, "the answer was stored"
    before = agent_discovery.agents_dir_revision(tmp_path)
    assert agent_discovery.agents_dir_revision(tmp_path) == before

    agent_discovery.clear_list_agents_cache()

    assert agent_discovery.agents_dir_revision(tmp_path) != before
    assert memo.get(tmp_path, AGENT, compute) == 2, "the stored answer misses after the clear"


# --- kas_agents.load_agent_spec ------------------------------------------------


def test_kas_load_agent_spec_reads_once_per_directory_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    others = 5
    for i in range(others):
        _write_spec(tmp_path / f"other-{i}.json", {"name": f"other-{i}"})
    spec = tmp_path / f"SomePackage-{AGENT}.json"
    _write_spec(spec, {"name": AGENT, "description": "first"})
    reads = _count_spec_reads(monkeypatch)

    assert kas_agents.load_agent_spec(tmp_path, AGENT)["description"] == "first"
    assert len(reads) == others + 1

    reads.clear()
    assert kas_agents.load_agent_spec(tmp_path, AGENT)["description"] == "first"
    assert reads == [], (
        "the agents directory did not change between two session starts, yet "
        "the second start re-read every spec"
    )

    _write_spec(spec, {"name": AGENT, "description": "edited"})
    _bump_mtime(spec, 5)
    reads.clear()
    assert kas_agents.load_agent_spec(tmp_path, AGENT)["description"] == "edited"
    assert len(reads) == others + 1


def test_kas_memoized_spec_is_a_copy(tmp_path: Path) -> None:
    _write_spec(tmp_path / f"SomePackage-{AGENT}.json", {"name": AGENT, "tools": ["shell"]})

    first = kas_agents.load_agent_spec(tmp_path, AGENT)
    first["tools"].append("browser")
    first["name"] = "someone-else"

    second = kas_agents.load_agent_spec(tmp_path, AGENT)
    assert second == {"name": AGENT, "tools": ["shell"]}
    assert second is not first


def test_kas_refusals_are_re_derived_on_every_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_spec(tmp_path / f"Alpha-{AGENT}.json", {"name": AGENT, "description": "alpha"})
    _write_spec(tmp_path / f"Beta-{AGENT}.json", {"name": AGENT, "description": "beta"})
    reads = _count_spec_reads(monkeypatch)

    with pytest.raises(kas_agents.KasAgentTranslationError):
        kas_agents.load_agent_spec(tmp_path, AGENT)
    assert reads
    reads.clear()
    with pytest.raises(kas_agents.KasAgentTranslationError):
        kas_agents.load_agent_spec(tmp_path, AGENT)
    assert reads, "a refusal must not be served from the memo"


def test_kas_direct_filename_fallback_is_not_memoized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With nothing declaring the id, the scan's ``None`` is memoized but the
    ``<id>.json`` read is one file and is performed every call."""
    direct = tmp_path / f"{AGENT}.json"
    _write_spec(direct, {"name": "other", "description": "stem fallback"})
    _write_spec(tmp_path / "sibling.json", {"name": "sibling"})
    reads = _count_spec_reads(monkeypatch)
    strict_reads: list[Path] = []
    real_strict = kas_agents.read_agent_spec_strict

    def recording_strict(path: Path, **kwargs: Any) -> Any:
        strict_reads.append(path)
        return real_strict(path, **kwargs)

    monkeypatch.setattr(kas_agents, "read_agent_spec_strict", recording_strict)

    assert kas_agents.load_agent_spec(tmp_path, AGENT)["description"] == "stem fallback"
    assert reads and strict_reads == [direct]
    reads.clear()
    assert kas_agents.load_agent_spec(tmp_path, AGENT)["description"] == "stem fallback"
    assert reads == []
    assert strict_reads == [direct, direct]


# --- every entry pinned on its bytes (Windows) ---------------------------------


def _pin_every_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    """The rule Windows runs under, where ``st_ctime_ns`` is creation time."""
    monkeypatch.setattr(agent_discovery, "_PIN_EVERY_ENTRY_ON_BYTES", True)
    monkeypatch.setattr(agent_discovery, "_AGENTS_DIR_RACY_WINDOW_NS", 2_000_000_000)


def test_with_every_entry_pinned_an_old_directory_still_has_a_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pin_every_entry(monkeypatch)
    spec = tmp_path / f"{AGENT}.json"
    _write_spec(spec, {"name": AGENT})
    _bump_mtime(spec, -3600)

    revision = agent_discovery.agents_dir_revision(tmp_path)
    assert revision is not None, "the memo is still off where ctime cannot be trusted"
    assert len(revision[0][0][8]) == 32, "an old entry was pinned on metadata alone"
    assert agent_discovery.agents_dir_revision(tmp_path) == revision


def test_with_every_entry_pinned_a_same_size_rewrite_with_its_mtime_restored_is_seen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Where ctime is creation time, an old entry rewritten in place with its
    size and mtime kept moves no metadata the revision trusts; its bytes did
    move, so the memo must serve the new answer."""
    _pin_every_entry(monkeypatch)
    spec = tmp_path / f"{AGENT}.json"
    _write_spec(spec, {"name": AGENT, "tools": ["aaaa"]})
    _bump_mtime(spec, -3600)
    old = spec.stat()
    memo: agent_discovery.AgentsDirMemo[list[str]] = agent_discovery.AgentsDirMemo()

    def compute() -> list[str]:
        return json.loads(spec.read_text(encoding="utf-8"))["tools"]

    before = agent_discovery.agents_dir_revision(tmp_path)
    assert memo.get(tmp_path, AGENT, compute) == ["aaaa"]
    _write_spec(spec, {"name": AGENT, "tools": ["bbbb"]})
    os.utime(spec, ns=(old.st_atime_ns, old.st_mtime_ns))
    after = agent_discovery.agents_dir_revision(tmp_path)

    assert before is not None and after is not None
    # Size and mtime are as they were; the digest is what moved. (POSIX moves
    # the ctime as well, which Windows does not.)
    assert (after[0][0][1], after[0][0][3]) == (before[0][0][1], before[0][0][3])
    assert after[0][0][8] != before[0][0][8]
    assert memo.get(tmp_path, AGENT, compute) == ["bbbb"], "the memo served replaced bytes"


def test_with_every_entry_pinned_add_remove_and_rename_move_the_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pin_every_entry(monkeypatch)
    _write_spec(tmp_path / f"{AGENT}.json", {"name": AGENT})
    seen = [agent_discovery.agents_dir_revision(tmp_path)]

    _write_spec(tmp_path / "added.json", {"name": "added"})
    seen.append(agent_discovery.agents_dir_revision(tmp_path))
    (tmp_path / "added.json").rename(tmp_path / "renamed.json")
    seen.append(agent_discovery.agents_dir_revision(tmp_path))
    (tmp_path / "renamed.json").unlink()
    seen.append(agent_discovery.agents_dir_revision(tmp_path))

    assert all(revision is not None for revision in seen)
    assert len(set(seen[:3])) == 3
    assert seen[3][0] == seen[0][0], "removing the file did not restore the listing"


def test_with_every_entry_pinned_a_directory_past_the_byte_budget_has_no_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _pin_every_entry(monkeypatch)
    for name in ("a", "b", "c"):
        _write_spec(tmp_path / f"{name}.json", {"name": name})
    assert agent_discovery.agents_dir_revision(tmp_path) is not None
    # No cap on how many entries: the count budget is the age rule's alone.
    monkeypatch.setattr(agent_discovery, "_AGENTS_DIR_RACY_MAX_DIGESTS", 1)
    assert agent_discovery.agents_dir_revision(tmp_path) is not None

    monkeypatch.setattr(agent_discovery, "_AGENTS_DIR_ALL_ENTRIES_MAX_DIGEST_BYTES", 20)
    with caplog.at_level(logging.INFO, logger="kiro_crew.agent_discovery"):
        assert agent_discovery.agents_dir_revision(tmp_path) is None
    assert "cannot be hashed" not in caplog.text, "a spent byte budget blamed a readable spec"


def test_an_entry_that_cannot_be_hashed_is_logged_once_until_the_directory_has_a_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """One entry the revision cannot hash turns the memo off for its directory, so
    one WARNING names the folder; the next waits for a revision in between."""
    _pin_every_entry(monkeypatch)
    _write_spec(tmp_path / f"{AGENT}.json", {"name": AGENT})
    odd = tmp_path / "odd.json"
    odd.mkdir()
    memo: agent_discovery.AgentsDirMemo[int] = agent_discovery.AgentsDirMemo()

    def records() -> list[logging.LogRecord]:
        return [r for r in caplog.records if "cannot be hashed" in r.getMessage()]

    with caplog.at_level(logging.INFO, logger="kiro_crew.agent_discovery"):
        assert memo.get(tmp_path, AGENT, lambda: 1) == 1
        assert memo.get(tmp_path, AGENT, lambda: 2) == 2, "an unprovable directory was memoized"
        assert len(records()) == 1
        assert records()[0].levelno == logging.WARNING
        assert str(tmp_path) in records()[0].getMessage()

        odd.rmdir()
        assert agent_discovery.agents_dir_revision(tmp_path) is not None
        odd.mkdir()
        assert agent_discovery.agents_dir_revision(tmp_path) is None
        assert len(records()) == 2


# --- prefill ------------------------------------------------------------------


def test_a_prefill_answers_every_other_key_from_one_walk(tmp_path: Path) -> None:
    _write_spec(tmp_path / "a.json", {"name": "a"})
    memo: agent_discovery.AgentsDirMemo[str] = agent_discovery.AgentsDirMemo()
    walks: list[str] = []
    computes: list[str] = []

    def prefill() -> dict[str, str]:
        walks.append("walk")
        return {"a": "A", "b": "B"}

    def compute_for(key: str):  # type: ignore[no-untyped-def]
        return lambda: computes.append(key) or key.upper()

    assert memo.get(tmp_path, "a", compute_for("a"), prefill=prefill) == "A"
    assert memo.get(tmp_path, "b", compute_for("b"), prefill=prefill) == "B"
    assert memo.get(tmp_path, "c", compute_for("c"), prefill=prefill) == "C"
    assert memo.get(tmp_path, "c", compute_for("c"), prefill=prefill) == "C"
    assert walks == ["walk"], "the prefill ran more than once under one revision"
    assert computes == ["c"], "a key the prefill did not answer was not stored after its read"

    _write_spec(tmp_path / "new.json", {"name": "new"})
    assert memo.get(tmp_path, "b", compute_for("b"), prefill=prefill) == "B"
    assert walks == ["walk", "walk"], "a new revision did not walk again"


def test_a_prefill_read_across_an_edit_stores_nothing(tmp_path: Path) -> None:
    spec = tmp_path / "a.json"
    _write_spec(spec, {"name": "a"})
    memo: agent_discovery.AgentsDirMemo[str] = agent_discovery.AgentsDirMemo()

    def editing_prefill() -> dict[str, str]:
        _write_spec(spec, {"name": "a", "description": "edited"})
        _bump_mtime(spec, 5)
        return {"a": "stale", "b": "stale"}

    assert memo.get(tmp_path, "a", lambda: "fresh", prefill=editing_prefill) == "fresh"
    assert "b" not in memo._answers.get(str(tmp_path), (b"", {}, False))[1]


def test_a_prefill_stores_no_alias_and_survives_its_own_os_error(tmp_path: Path) -> None:
    from kiro_crew.agent_spec_format import NATIVE_SKILL_ALIAS_PREFIX

    alias = f"{NATIVE_SKILL_ALIAS_PREFIX}0123456789abcdef01234567"
    _write_spec(tmp_path / "a.json", {"name": "a"})
    memo: agent_discovery.AgentsDirMemo[str] = agent_discovery.AgentsDirMemo()

    def failing_prefill() -> dict[str, str]:
        raise OSError("walk failed")

    assert memo.get(tmp_path, "a", lambda: "computed", prefill=failing_prefill) == "computed"

    other: agent_discovery.AgentsDirMemo[str] = agent_discovery.AgentsDirMemo()
    assert other.get(tmp_path, "a", lambda: "x", prefill=lambda: {"a": "A", alias: "Z"}) == "A"
    assert set(other._answers[str(tmp_path)][1]) == {"a"}


def test_a_prefill_past_the_key_cap_keeps_the_asked_key_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """More names than the cap: the asked-for answer is kept, the set stays
    under the cap, and a name left out is read on its own and then kept."""
    monkeypatch.setattr(agent_discovery, "_AGENTS_DIR_MEMO_MAX_KEYS", 3)
    _write_spec(tmp_path / "a.json", {"name": "a"})
    memo: agent_discovery.AgentsDirMemo[str] = agent_discovery.AgentsDirMemo()
    answers = {"a": "A", "b": "B", "c": "C", "d": "D"}
    walks = 0

    def prefill() -> dict[str, str]:
        nonlocal walks
        walks += 1
        return answers

    assert memo.get(tmp_path, "d", lambda: "x", prefill=prefill) == "D"
    assert memo._answers[str(tmp_path)][1] == {"d": "D", "a": "A"}
    assert memo.get(tmp_path, "d", lambda: "x", prefill=prefill) == "D"
    assert memo.get(tmp_path, "c", lambda: "computed", prefill=prefill) == "computed"
    assert memo.get(tmp_path, "c", lambda: "again", prefill=prefill) == "computed"
    assert walks == 1


# --- readers that miss together -------------------------------------------------
#
# After a spec changes every stored answer is stale, and a burst of reads then
# misses at once: the policy reads every live session's shared MCP servers send
# after a broker restart, or a batch of chats starting together. One walk of the
# folder answers them all.
#
# Each burst holds its first walk until every reader has looked up the walk that
# answers it, so the readers overlap by construction rather than by scheduling.

READERS = 8
BURST_SPECS = 50
BURST_AGENTS = ("kirocrew", "kirocrew-mate", "kirocrew-mate-worker", AGENT)
# Long enough that only a hang reaches it (testing-conventions D1).
_HANG_SECS = 30


def _signal_when_every_reader_joined(
    monkeypatch: pytest.MonkeyPatch, memo: agent_discovery.AgentsDirMemo[Any]
) -> threading.Event:
    """An event set once READERS threads have each looked up their walk in *memo*.

    Install it after any warm-up read, so only the burst's threads count.
    """
    everyone_joined = threading.Event()
    lock = threading.Lock()
    joined: set[int] = set()
    real_join = memo._join

    def counted_join(*args: Any) -> Any:
        found = real_join(*args)
        with lock:
            joined.add(threading.get_ident())
            if len(joined) == READERS:
                everyone_joined.set()
        return found

    monkeypatch.setattr(memo, "_join", counted_join)
    return everyone_joined


def _read_together(read: Callable[[int], Any], everyone_joined: threading.Event) -> dict[int, Any]:
    """Run *read* on READERS threads at once; each one's answer, or what it raised."""
    answers: dict[int, Any] = {}

    def reader(i: int) -> None:
        try:
            answers[i] = read(i)
        except Exception as exc:  # noqa: BLE001 - the caller asserts on it
            answers[i] = exc

    threads = [threading.Thread(target=reader, args=(i,), daemon=True) for i in range(READERS)]
    try:
        for thread in threads:
            thread.start()
        wait_until(
            lambda: not any(thread.is_alive() for thread in threads),
            describe=lambda: f"readers still running: {sum(t.is_alive() for t in threads)}",
        )
    finally:
        everyone_joined.set()
    return answers


def _populate_burst_folder(agents_dir: Path) -> None:
    for i in range(BURST_SPECS):
        name = BURST_AGENTS[i] if i < len(BURST_AGENTS) else f"app-agent-{i}"
        _write_spec(
            agents_dir / f"{name}.json", {"name": name, "managedToolPolicy": {"exclude": [f"t{i}"]}}
        )


def _edit(spec: Path, data: dict[str, Any]) -> None:
    """Rewrite *spec* with an mtime in the past, so the revision moves now and
    never moves again as the clock passes the stamp."""
    _write_spec(spec, data)
    _bump_mtime(spec, -5)


def _edit_one_burst_spec(agents_dir: Path) -> None:
    _edit(
        agents_dir / "app-agent-9.json",
        {"name": "app-agent-9", "managedToolPolicy": {"exclude": ["edited"]}},
    )


def _count_held_spec_opens(
    monkeypatch: pytest.MonkeyPatch, everyone_joined: threading.Event
) -> list[Path]:
    """Record every spec file opened; each open waits until every reader has joined."""
    opened: list[Path] = []
    real_read = agent_discovery._read_spec_bytes

    def held_read(real: Path, **kwargs: Any) -> bytes:
        opened.append(real)
        assert everyone_joined.wait(_HANG_SECS), "the readers never all joined"
        return real_read(real, **kwargs)

    monkeypatch.setattr(agent_discovery, "_read_spec_bytes", held_read)
    return opened


def test_policy_reads_that_miss_together_walk_the_agents_folder_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard.handlers import sessions as sessions_mod

    memo: agent_discovery.AgentsDirMemo[Any] = agent_discovery.AgentsDirMemo()
    monkeypatch.setattr(sessions_mod, "_TOOL_POLICY_MEMO", memo)
    _populate_burst_folder(tmp_path)
    first = BURST_AGENTS[0]
    assert sessions_mod._read_managed_tool_policy_sync(tmp_path, first) == {"exclude": ["t0"]}
    _edit_one_burst_spec(tmp_path)
    everyone_joined = _signal_when_every_reader_joined(monkeypatch, memo)
    opened = _count_held_spec_opens(monkeypatch, everyone_joined)

    answers = _read_together(
        lambda i: sessions_mod._read_managed_tool_policy_sync(
            tmp_path, BURST_AGENTS[i % len(BURST_AGENTS)]
        ),
        everyone_joined,
    )

    assert answers == {i: {"exclude": [f"t{i % len(BURST_AGENTS)}"]} for i in range(READERS)}
    assert len(opened) == BURST_SPECS, (
        f"{READERS} policy reads that missed together opened {len(opened)} spec files "
        f"({len(opened) / BURST_SPECS:.0f} walks of the {BURST_SPECS}-spec folder)"
    )


def test_session_starts_of_one_agent_that_miss_together_walk_the_agents_folder_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _populate_burst_folder(tmp_path)
    first = BURST_AGENTS[0]
    assert kas_agents._declared_spec(tmp_path, first) is not None
    _edit_one_burst_spec(tmp_path)
    everyone_joined = _signal_when_every_reader_joined(monkeypatch, kas_agents._SPEC_SCAN_MEMO)
    opened = _count_held_spec_opens(monkeypatch, everyone_joined)

    answers = _read_together(lambda _i: kas_agents._declared_spec(tmp_path, first), everyone_joined)

    assert not [a for a in answers.values() if isinstance(a, Exception)], answers
    assert {answer[0].name for answer in answers.values()} == {f"{first}.json"}
    assert len(opened) == BURST_SPECS, (
        f"{READERS} starts of one agent that missed together opened {len(opened)} spec files "
        f"({len(opened) / BURST_SPECS:.0f} walks of the {BURST_SPECS}-spec folder)"
    )


def test_a_refusal_is_re_derived_by_each_reader_that_waited_on_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refusal is never stored, so each reader that waited on one is refused by its own read."""
    from kiro_crew.dashboard.handlers import sessions as sessions_mod

    memo: agent_discovery.AgentsDirMemo[Any] = agent_discovery.AgentsDirMemo()
    monkeypatch.setattr(sessions_mod, "_TOOL_POLICY_MEMO", memo)
    _populate_burst_folder(tmp_path)
    contested = BURST_AGENTS[1]
    _write_spec(tmp_path / "pkg-twin.json", {"name": contested, "managedToolPolicy": {}})
    _edit_one_burst_spec(tmp_path)
    everyone_joined = _signal_when_every_reader_joined(monkeypatch, memo)
    _count_held_spec_opens(monkeypatch, everyone_joined)

    answers = _read_together(
        lambda _i: sessions_mod._read_managed_tool_policy_sync(tmp_path, contested),
        everyone_joined,
    )

    assert all(isinstance(a, agent_discovery.AmbiguousAgentSpecError) for a in answers.values())


def _first_call_held(
    everyone_joined: threading.Event, first: Callable[[], str], rest: Callable[[], str]
) -> Callable[[], str]:
    """A ``compute`` whose first call waits for every reader, then runs *first*; later calls run *rest*."""
    lock = threading.Lock()
    calls = 0

    def compute() -> str:
        nonlocal calls
        with lock:
            calls += 1
            leading = calls == 1
        if not leading:
            return rest()
        assert everyone_joined.wait(_HANG_SECS), "the readers never all joined"
        return first()

    return compute


def test_a_walk_that_raises_leaves_each_waiting_reader_its_own_fresh_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = tmp_path / "a.json"
    _write_spec(spec, {"name": "a", "v": 1})
    memo: agent_discovery.AgentsDirMemo[str] = agent_discovery.AgentsDirMemo()
    assert memo.get(tmp_path, "a", lambda: "v1") == "v1"
    _edit(spec, {"name": "a", "v": 2})
    everyone_joined = _signal_when_every_reader_joined(monkeypatch, memo)

    def boom() -> str:
        raise ValueError("walk failed")

    compute = _first_call_held(everyone_joined, boom, lambda: "v2")
    answers = _read_together(lambda _i: memo.get(tmp_path, "a", compute), everyone_joined)

    raised = [a for a in answers.values() if isinstance(a, ValueError)]
    assert len(raised) == 1, answers
    assert [a for a in answers.values() if not isinstance(a, ValueError)] == ["v2"] * (READERS - 1)


def test_a_spec_written_during_the_walk_leaves_each_waiting_reader_its_own_fresh_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = tmp_path / "a.json"
    _write_spec(spec, {"name": "a", "v": 1})
    memo: agent_discovery.AgentsDirMemo[str] = agent_discovery.AgentsDirMemo()
    everyone_joined = _signal_when_every_reader_joined(monkeypatch, memo)

    def read_spec() -> str:
        return f"v{json.loads(spec.read_text(encoding='utf-8'))['v']}"

    def read_then_write() -> str:
        answer = read_spec()
        _edit(spec, {"name": "a", "v": 2})
        return answer

    compute = _first_call_held(everyone_joined, read_then_write, read_spec)
    answers = _read_together(lambda _i: memo.get(tmp_path, "a", compute), everyone_joined)

    assert sorted(answers.values()) == ["v1"] + ["v2"] * (READERS - 1)
    assert memo.get(tmp_path, "a", read_spec) == "v2"


def test_a_reader_under_a_newer_revision_does_not_wait_for_the_older_walk(
    tmp_path: Path,
) -> None:
    spec = tmp_path / "a.json"
    _write_spec(spec, {"name": "a", "v": 1})
    memo: agent_discovery.AgentsDirMemo[str] = agent_discovery.AgentsDirMemo()
    walking = threading.Event()
    release = threading.Event()
    answers: dict[str, str] = {}

    def held_walk() -> str:
        walking.set()
        assert release.wait(_HANG_SECS), "the older walk was never released"
        return "v1"

    older = threading.Thread(
        target=lambda: answers.update(older=memo.get(tmp_path, "a", held_walk)), daemon=True
    )
    newer = threading.Thread(
        target=lambda: answers.update(newer=memo.get(tmp_path, "a", lambda: "v2")), daemon=True
    )
    older.start()
    try:
        assert walking.wait(_HANG_SECS), "the older walk never started"
        _edit(spec, {"name": "a", "v": 2})
        newer.start()
        newer.join(_HANG_SECS)
        assert not newer.is_alive(), "a reader under a newer revision waited for the older walk"
    finally:
        release.set()
    older.join(_HANG_SECS)
    assert answers == {"older": "v1", "newer": "v2"}
