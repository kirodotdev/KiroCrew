"""File diff engine fixes for the deferred items of the complete file diffs work.

A redacted diff's checksums are keyed for that diff alone, the media vet keeps no
window verdict in the shared scan cache, indexing runs under the diff's deadline,
``redacted_count`` counts each hidden value once, and the deadline's allowance
scales with the diff's size.
"""

from __future__ import annotations

import io
import shutil
from pathlib import Path

import pytest
from test_file_diff_engine import _PNG, _commit, _git, _req

from kiro_crew.dashboard.file_diff import engine
from kiro_crew.security import redact
from kiro_crew.testing.synthetic_credentials import github_classic

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not available")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init")
    _git(root, "config", "user.email", "t@example.test")
    _git(root, "config", "user.name", "T")
    return root


def _zip_of(members: dict[str, bytes]) -> bytes:
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buf.getvalue()


def test_a_redacted_checksum_is_keyed_for_its_own_diff_only(repo: Path, monkeypatch) -> None:
    """Both sides of one diff get that diff's key; another diff gets its own."""
    from kiro_crew.dashboard.file_diff import fingerprint, formats

    real = formats.normalize_to_file
    keys: list[bytes | None] = []

    def spy(*args, checksum_key=None, **kwargs):
        keys.append(checksum_key)
        return real(*args, checksum_key=checksum_key, **kwargs)

    monkeypatch.setattr(formats, "normalize_to_file", spy)
    member = {"keep.txt": b"password = hunter2\n"}

    def member_row(listing: str) -> str:
        (row,) = [line for line in listing.splitlines() if "keep.txt" in line]
        return row

    per_diff = []
    for name in ("one.zip", "two.zip"):
        keys.clear()
        f = _commit(repo, name, _zip_of({**member, "other.txt": b"old\n"}))
        f.write_bytes(_zip_of({**member, "other.txt": f"new {name}\n".encode()}))
        s = engine.compute(_req(f, redactor=redact))
        assert s["status"] == "modified" and s["view"] == "listing", s
        # The unchanged member reads the same on both sides.
        assert member_row(s["small"]["original"]) == member_row(s["small"]["current"])
        assert keys == [fingerprint.diff_key(s["diff_id"])] * 2  # one key, both sides
        per_diff.append(keys[0])

    assert per_diff[0] != per_diff[1]  # 32-byte keys of two diff ids


def test_vetting_a_media_side_keeps_no_window_verdict_in_the_shared_cache(
    repo: Path, monkeypatch
) -> None:
    """Each scan window is one-off bytes; keeping their verdicts would evict other uploads'."""
    from collections import OrderedDict

    from kiro_crew.platform import context

    monkeypatch.setattr(context, "_SCAN_VERDICTS", OrderedDict())
    upload = b"an upload another gate scanned" * 10
    assert context.binary_content_is_flagged(upload) is False
    kept = list(context._SCAN_VERDICTS)
    assert kept  # the other upload's verdicts

    monkeypatch.setattr(engine, "_MEDIA_SCAN_CHUNK", 4096)  # many windows from a small side
    monkeypatch.setattr(engine, "_MEDIA_SCAN_OVERLAP", 256)
    body = bytes(range(256)) * 256
    f = _commit(repo, "big.png", _PNG + body)
    f.write_bytes(_PNG + body[::-1])
    s = engine.compute(_req(f, redactor=redact))

    assert s["view"] == "media" and s.get("reason") is None, s
    assert list(context._SCAN_VERDICTS) == kept


def test_indexing_runs_under_the_diff_deadline(repo: Path, monkeypatch, tmp_path: Path) -> None:
    """Each index writer calls the engine's deadline check while it walks its text."""
    from kiro_crew.dashboard.file_diff import index

    monkeypatch.setattr(index, "_CHECK_EVERY_READS", 2)
    text = tmp_path / "side.txt"
    text.write_bytes(b"### Sheet: a\n" + b"row\n" * 10)

    class Late(Exception):
        pass

    def late() -> None:
        raise Late()

    for write in (index.index_lines, index.index_sheets, index.index_patch):
        with pytest.raises(Late):
            write(text, tmp_path / "out", late)

    checks: list[str] = []
    for name in ("index_patch", "index_lines"):
        real = getattr(index, name)

        def spy(src, out, check=None, *, _real=real, _name=name):
            assert check is not None, _name
            check()  # inside the deadline: returns
            checks.append(_name)
            return _real(src, out, check)

        monkeypatch.setattr(index, name, spy)
    f = _commit(repo, "a.txt", b"one\n")
    f.write_bytes(b"two\n")
    assert engine.compute(_req(f))["status"] == "modified"
    assert sorted(set(checks)) == ["index_lines", "index_patch"]


def test_a_hex_view_counts_a_hidden_credential_once(repo: Path) -> None:
    """The byte vet scans the side with the pass too; only the pass that writes the dump counts."""
    secret = github_classic(seed=911)
    head = b"\x00\x01\x02BIN" + bytes(range(7, 40))
    f = _commit(repo, "a.db", head + b"\n")
    # A byte that is not ASCII puts the window through the vet's UTF-8 read-back.
    f.write_bytes(head + b"Authorization: token " + secret.encode() + b"\n\xff\xfe")

    s = engine.compute(_req(f, redactor=redact, view="hex"))

    assert s["view"] == "hex" and s["redacted"] is True, s
    assert s["redacted_count"] == 1


def test_a_view_that_expands_its_side_stays_inside_the_cache_budget_while_staged(
    repo: Path, monkeypatch
) -> None:
    """The normalizer writes only what the budget leaves, so staging never holds more."""
    from kiro_crew.dashboard.file_diff import cache, formats

    budget = 900  # both raw sides (512 bytes) fit; a hex dump of one (about 4x) does not
    monkeypatch.setattr(cache, "budget_bytes", lambda: budget)
    real = formats.normalize_to_file
    staged: list[int] = []

    def spy(kind, view, src, dst, **kwargs):
        result = real(kind, view, src, dst, **kwargs)
        staged.append(cache.staged_bytes(dst.parent))  # before the engine drops a partial text
        return result

    monkeypatch.setattr(formats, "normalize_to_file", spy)
    body = bytes(range(256))
    f = _commit(repo, "a.db", body)
    f.write_bytes(body[::-1])

    s = engine.compute(_req(f, view="hex"))

    assert s.get("reason") == "too_large", s
    assert staged and max(staged) <= budget


@pytest.mark.parametrize(
    ("name", "view", "body"),
    [
        ("a.csv", "cells", b"a,b\n" * 250),  # the credential-free ``.pre`` copy
        ("a.db", "hex", bytes(range(256))),  # the masked bytes, ``.masked``
    ],
    ids=["csv-pre", "hex-masked"],
)
def test_a_redacted_copy_stops_before_it_passes_the_cache_budget(
    repo: Path, monkeypatch, name: str, view: str, body: bytes
) -> None:
    """A derived copy gets what the budget leaves as its limit, so staging never holds more."""
    from kiro_crew.dashboard.file_diff import cache, redact_stream

    budget = 2 * len(body) + len(body) // 2  # both raw sides fit; a full copy of one does not
    monkeypatch.setattr(cache, "budget_bytes", lambda: budget)
    staged: list[int] = []

    def spying(real):
        def spy(src, dst, *args, **kwargs):
            try:
                return real(src, dst, *args, **kwargs)
            finally:
                staged.append(cache.staged_bytes(dst.parent))

        return spy

    for writer in ("redact_file", "redact_bytes_file"):
        monkeypatch.setattr(redact_stream, writer, spying(getattr(redact_stream, writer)))
    f = _commit(repo, name, body)
    f.write_bytes(body[::-1])

    s = engine.compute(_req(f, view=view, redactor=redact))

    assert s.get("reason") == "too_large", s
    assert staged and max(staged) <= budget, staged


#: The engine's shipped allowance rule, read at import, before any test's guard
#: raises its result to the suite's fallback bound (``conftest_resets_file_diff``).
_SHIPPED_DEADLINE_SECS = engine.deadline_secs


@pytest.fixture
def shipped_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Puts the shipped allowance rule back for a test of the rule itself."""
    monkeypatch.setattr(
        engine, "deadline_secs", _SHIPPED_DEADLINE_SECS
    )  # flake-ok: the shipped rule, which these tests pin


def test_the_deadline_scales_with_size_and_is_capped(shipped_deadline: None) -> None:
    assert engine.deadline_secs(0) == 10.0
    assert engine.deadline_secs(20 * 2**20) == 30.0
    assert engine.deadline_secs(10 * 2**30) == 600.0


def test_a_request_with_a_credential_pass_earns_the_larger_allowance(
    shipped_deadline: None,
) -> None:
    assert engine.deadline_secs(0, redacted=True) == 10.0
    assert engine.deadline_secs(20 * 2**20, redacted=True) == 110.0
    assert engine.deadline_secs(10 * 2**30, redacted=True) == 600.0


def test_a_pass_over_raw_bytes_earns_its_own_allowance_while_it_fits_the_cap(
    shipped_deadline: None,
) -> None:
    assert engine.deadline_secs(0, raw_bytes=True) == 10.0
    assert engine.deadline_secs(4 * 2**20, raw_bytes=True) == 310.0
    assert engine.deadline_secs(7 * 2**20, redacted=True, raw_bytes=True) == 535.0
    # Past the cap the raw-bytes allowance is not given: it keeps the one it has without.
    assert engine.deadline_secs(8 * 2**20, raw_bytes=True) == 18.0
    assert engine.deadline_secs(8 * 2**20, redacted=True, raw_bytes=True) == 50.0
    assert engine.deadline_secs(10 * 2**30, raw_bytes=True) == 600.0
