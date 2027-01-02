"""A learned skill's saved versions: list them, show one with its diff, restore one.

An approved update saves the replaced live text as ``auto/<slug>/.versions/v<N>-SKILL.md``.
``list_auto_skill_versions`` lists those copies; ``read_auto_skill_version`` and
``restore_auto_skill_version`` show and write one, redacted, in ``skills_review_versions``; the
dashboard routes in ``dashboard/handlers/skills_versions.py`` serve them.
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from conftest import requires_symlinks
from kiro_crew import skills as skills_mod
from kiro_crew.dashboard.handlers import prompts, skills_versions
from kiro_crew.skill_runtime import versions as versions_mod
from kiro_crew.skills import MAX_SKILL_VERSIONS, AutoSkillProvenance, SkillsLoader
from kiro_crew.testing.synthetic_credentials import github_classic

#: 2026-12-01T08:00:00Z, the modified time every saved copy here is given.
_SAVED_AT = 1796112000


@pytest.fixture()
def loader(tmp_path: Path) -> SkillsLoader:
    return SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False)


def _skill_text(slug: str, *, body: str, version: int | None = None, extra: str = "") -> str:
    fm = [
        f"name: auto/{slug}",
        f"description: {body} description",
        "triggers: t",
        "source: auto",
        "created_at: 2020-01-01T00:00:00+00:00",
    ]
    if version is not None:
        fm.append(f"version: {version}")
    if extra:
        fm.append(extra)
    return "---\n" + "\n".join(fm) + "\n---\n\n# " + slug + "\n\n" + body + "\n"


def _live(loader: SkillsLoader, slug: str, *, body: str, version: int, extra: str = "") -> Path:
    live = loader._dir / "auto" / slug
    live.mkdir(parents=True, exist_ok=True)
    (live / "SKILL.md").write_text(
        _skill_text(slug, body=body, version=version, extra=extra), encoding="utf-8"
    )
    loader._invalidate_iter_cache()
    return live


def _save(loader: SkillsLoader, slug: str, version: int, *, body: str) -> Path:
    versions = loader._dir / "auto" / slug / ".versions"
    versions.mkdir(parents=True, exist_ok=True)
    path = versions / f"v{version}-SKILL.md"
    path.write_text(_skill_text(slug, body=body, version=version), encoding="utf-8")
    os.utime(path, (_SAVED_AT, _SAVED_AT))
    return path


def _sha(data: str | bytes) -> str:
    return hashlib.sha256(data.encode("utf-8") if isinstance(data, str) else data).hexdigest()


def _restore(loader: SkillsLoader, name: str, version: int) -> dict:
    """Restore the way the dashboard does: with the hashes the diff read returned."""
    detail = loader.read_auto_skill_version(name, version) or {}
    return loader.restore_auto_skill_version(
        name, version, detail.get("base_hash", "0" * 64), detail.get("restored_hash", "0" * 64)
    )


# ── listing ──


def test_a_live_skill_with_no_saved_version_lists_none(loader: SkillsLoader) -> None:
    _live(loader, "plain", body="only", version=1)
    assert loader.list_auto_skill_versions("auto/plain") == {"current_version": 1, "versions": []}


def test_an_approved_update_lists_the_text_it_replaced(loader: SkillsLoader) -> None:
    _live(loader, "greet", body="first steps", version=1)
    loader.stage_skill_candidate(
        "greet",
        description="updated greet",
        triggers="greet",
        procedure_md="## Steps\n\nsecond steps",
        provenance=AutoSkillProvenance(session_key="s", created_at="2099-01-01T00:00:00+00:00"),
        kind="update",
        target="auto/greet",
        base_version=1,
    )
    assert loader.approve_pending_update_checked("greet") == "auto/greet"

    listing = loader.list_auto_skill_versions("auto/greet")
    assert listing is not None
    assert listing["current_version"] == 2
    assert [row["version"] for row in listing["versions"]] == [1]
    detail = loader.read_auto_skill_version("auto/greet", 1)
    assert detail is not None
    assert "+first steps\n" in detail["diff"]
    assert "-second steps\n" in detail["diff"]


def test_twenty_saved_versions_list_newest_first_with_their_saved_time(
    loader: SkillsLoader,
) -> None:
    _live(loader, "many", body="live", version=21)
    for n in range(1, 21):
        _save(loader, "many", n, body=f"body {n}")
    listing = loader.list_auto_skill_versions("auto/many")
    assert listing is not None
    assert [row["version"] for row in listing["versions"]] == list(range(20, 0, -1))
    assert {row["saved_at"] for row in listing["versions"]} == {
        datetime.fromtimestamp(_SAVED_AT, tz=timezone.utc).isoformat(timespec="seconds")
    }


def test_the_listing_keeps_the_newest_versions_the_cap_allows(loader: SkillsLoader) -> None:
    """Planted files past the cap cost the scan time, not rows: every saved version is
    read, and only the numbers the next prune keeps come back."""
    live = _live(loader, "crowded", body="live", version=31)
    for n in range(1, 31):
        _save(loader, "crowded", n, body=f"body {n}")
    for n in range(300):
        (live / ".versions" / f"junk-{n}.txt").write_text("not a version\n", encoding="utf-8")
    listing = loader.list_auto_skill_versions("auto/crowded")
    assert listing is not None
    assert [row["version"] for row in listing["versions"]] == list(range(30, 10, -1))


#: Every kind of entry a ``.versions`` folder can hold, the version it saves (``None``:
#: not a saved version), and how the version route answers that number as a segment.
_SAVED_NAMES = [
    ("v1-SKILL.md", 1, "1", 200),
    ("v999999999-SKILL.md", 999_999_999, "999999999", 200),
    ("v1000000000-SKILL.md", None, "1000000000", 400),
    ("v021-SKILL.md", None, "021", 400),
    ("v0-SKILL.md", None, "0", 400),
    ("V5-SKILL.md", None, "5", 404),
    ("v3-SKILL.md.bak", None, "3", 404),
    ("notes.txt", None, None, None),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "number", "segment", "status"), _SAVED_NAMES)
async def test_every_reader_of_saved_names_reads_them_alike(
    loader: SkillsLoader, name: str, number: int | None, segment: str | None, status: int | None
) -> None:
    """The listing, the next number, the prune and the version route share one parser
    and one bound (``MAX_SKILL_VERSION_NUMBER``), so a name one skips, all skip."""
    live = _live(loader, "names", body="live", version=1)
    versions = live / ".versions"
    versions.mkdir()
    planted = versions / name
    planted.write_text(_skill_text("names", body="planted", version=1), encoding="utf-8")

    listing = loader.list_auto_skill_versions("auto/names")
    assert listing is not None
    assert [row["version"] for row in listing["versions"]] == ([number] if number else [])
    assert loader._resolve_snapshot_version(versions, 1) == (number + 1 if number else 1)
    if segment is not None:
        shown = await skills_versions.api_skill_version(
            _Request(_state(loader), match_info={"name": "auto/names", "version": segment})
        )
        assert shown.status == status

    # Twenty saved versions between the two valid names: the prune drops the lowest of
    # 21 only when the planted name counts as one.
    for n in range(100, 100 + MAX_SKILL_VERSIONS):
        _save(loader, "names", n, body=f"body {n}")
    loader._prune_versions(versions)
    counted = not planted.exists() or not (versions / "v100-SKILL.md").exists()
    assert counted is (number is not None)


#: A live version and a hand-made name that only a disk folding case (NTFS, APFS)
#: finds for a lower-case one, beside a saved v2, and the number saved under on such a
#: disk and on a case-sensitive one: at the live number, and at one above the highest.
_FOLDED_NAMES = [(5, "V5-SKILL.md", 6, 5), (1, "V3-SKILL.md", 4, 3)]
_FOLDED_IDS = ["at-the-live-number", "above-the-highest"]


def _disk_lookups(monkeypatch: pytest.MonkeyPatch, *, folds: bool) -> set[Path]:
    """Make ``Path.exists`` inside each folder added to the returned set answer as a disk
    that folds case does, or as a case-sensitive one does, whatever disk runs the test."""
    real_exists = Path.exists
    folders: set[Path] = set()

    def exists(path: Path, *args: object, **kwargs: object) -> bool:
        if path.parent not in folders:
            return real_exists(path, *args, **kwargs)
        names = os.listdir(path.parent)
        if folds:
            return path.name.casefold() in {n.casefold() for n in names}
        return path.name in names

    monkeypatch.setattr(Path, "exists", exists)
    return folders


def _beside_a_hand_made_name(loader: SkillsLoader, slug: str, live: int, name: str) -> Path:
    versions = _live(loader, slug, body="live text", version=live) / ".versions"
    _save(loader, slug, 2, body="saved two")
    (versions / name).write_bytes(b"hand-made\n")
    return versions


@pytest.mark.parametrize(
    ("live", "name", "folded"), [case[:3] for case in _FOLDED_NAMES], ids=_FOLDED_IDS
)
def test_a_hand_made_name_the_disk_folds_moves_the_saved_number_on(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch, live: int, name: str, folded: int
) -> None:
    """The one pick steps past a number whose name a lookup finds, so an approval and a
    restore save the live text above a hand-made ``V<N>-SKILL.md`` and leave it as it was."""
    folders = _disk_lookups(monkeypatch, folds=True)
    approved = _beside_a_hand_made_name(loader, "fold-approve", live, name)
    restored = _beside_a_hand_made_name(loader, "fold-restore", live, name)
    folders.update((approved, restored))

    loader.stage_skill_candidate(
        "fold-approve",
        description="updated",
        triggers="t",
        procedure_md="## Steps\n\nnew steps",
        provenance=AutoSkillProvenance(session_key="s", created_at="2099-01-01T00:00:00+00:00"),
        kind="update",
        target="auto/fold-approve",
        base_version=live,
    )
    assert loader.approve_pending_update_checked("fold-approve") == "auto/fold-approve"
    assert "live text" in (approved / f"v{folded}-SKILL.md").read_text(encoding="utf-8")
    assert (approved / name).read_bytes() == b"hand-made\n"

    assert _restore(loader, "auto/fold-restore", 2) == {"saved_as": folded, "version": folded + 1}
    assert (restored / name).read_bytes() == b"hand-made\n"


@pytest.mark.parametrize(
    ("live", "name", "exact"), [(c[0], c[1], c[3]) for c in _FOLDED_NAMES], ids=_FOLDED_IDS
)
def test_a_case_sensitive_disk_picks_the_saved_number_as_before(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch, live: int, name: str, exact: int
) -> None:
    """Where the two names are two files, the hand-made one holds no number: the pick is
    the live number when no snapshot is at or above it, else one above the highest."""
    folders = _disk_lookups(monkeypatch, folds=False)
    versions = _beside_a_hand_made_name(loader, "exact", live, name)
    folders.add(versions)
    assert loader._resolve_snapshot_version(versions, live) == exact


def test_a_live_skill_that_is_not_utf8_is_refused_rather_than_raising(
    loader: SkillsLoader,
) -> None:
    live = _live(loader, "bytes", body="live", version=2)
    (live / "SKILL.md").write_bytes(b"---\nname: auto/bytes\nversion: 2\ndescription: \xff\n---\n")
    _save(loader, "bytes", 1, body="old")
    assert loader.list_auto_skill_versions("auto/bytes") is None
    assert loader.read_auto_skill_version("auto/bytes", 1) is None
    assert _restore(loader, "auto/bytes", 1) == {"refused": "not_found"}


@pytest.mark.parametrize(
    "name", ["names", "other/names", "auto/../names", "auto/names/.versions", "auto/"]
)
def test_a_name_that_is_not_a_live_learned_skill_is_refused(
    loader: SkillsLoader, name: str
) -> None:
    _live(loader, "names", body="live", version=2)
    _save(loader, "names", 1, body="old")
    assert loader.list_auto_skill_versions(name) is None
    assert loader.read_auto_skill_version(name, 1) is None
    assert _restore(loader, name, 1) == {"refused": "not_found"}


@pytest.mark.parametrize("slug", ["D:slow", "a\nb"])
def test_a_slug_that_is_not_one_path_component_is_refused(loader: SkillsLoader, slug: str) -> None:
    """On Windows ``D:slow`` joined to the skills folder names a folder on drive D:.

    The rule is the same on every OS, so the folder made here under that name, which
    POSIX allows, is refused like the one on another drive would be.
    """
    if os.name == "nt":
        pytest.skip("Windows makes no folder with these names; it reads D:slow as a drive")
    _live(loader, slug, body="live", version=2)
    _save(loader, slug, 1, body="old")
    name = f"auto/{slug}"
    assert loader.get_auto_skill_version(name) == 1  # the default, never the folder's 2
    assert loader.list_auto_skill_versions(name) is None
    assert loader.read_auto_skill_version(name, 1) is None
    assert _restore(loader, name, 1) == {"refused": "not_found"}


# ── the diff a restore writes ──


def test_the_diff_shows_exactly_what_a_restore_writes(loader: SkillsLoader) -> None:
    _live(loader, "diffed", body="new steps", version=3)
    _save(loader, "diffed", 1, body="old steps")
    _save(loader, "diffed", 2, body="middle steps")
    live_bytes = (loader._dir / "auto" / "diffed" / "SKILL.md").read_bytes()

    detail = loader.read_auto_skill_version("auto/diffed", 1)
    assert detail is not None
    assert detail["has_scripts"] is False
    (loader._dir / "auto" / "diffed" / "scripts").mkdir()
    assert loader.read_auto_skill_version("auto/diffed", 1)["has_scripts"] is True
    assert detail["base_hash"] == _sha(live_bytes)
    assert "-new steps\n" in detail["diff"]
    assert "+old steps\n" in detail["diff"]
    assert "+version: 4\n" in detail["diff"]

    loader.restore_auto_skill_version(
        "auto/diffed", 1, detail["base_hash"], detail["restored_hash"]
    )
    restored = (loader._dir / "auto" / "diffed" / "SKILL.md").read_text(encoding="utf-8")
    assert detail["restored_hash"] == _sha(restored)
    # The file is short enough for one hunk to hold every line, so the diff's new
    # side (its kept and added lines, after the +++ header) is the whole file.
    assert detail["diff"].count("\n@@ ") == 1
    new_side = [ln[1:] + "\n" for ln in detail["diff"].split("\n") if ln.startswith(("+", " "))]
    assert "".join(new_side[1:]) == restored


def test_a_unicode_line_separator_stays_inside_restore_diff_records(
    loader: SkillsLoader,
) -> None:
    _live(loader, "separator", body="shared\u2028live steps", version=2)
    _save(loader, "separator", 1, body="shared\u2028saved steps")

    detail = loader.read_auto_skill_version("auto/separator", 1)

    assert detail is not None
    records = [record for record in detail["diff"].split("\n") if record]
    assert all(record[0] in " -+@\\" for record in records)
    assert "-shared\u2028live steps" in records
    assert "+shared\u2028saved steps" in records


def test_a_restore_keeps_a_saved_body_code_block_indented(loader: SkillsLoader) -> None:
    live = _live(loader, "indented", body="live steps", version=2)
    saved = _save(loader, "indented", 1, body="placeholder")
    saved_token = github_classic(seed=41)
    saved_text = (
        "---\n"
        "name: auto/indented\n"
        "description: old description\n"
        "triggers: t\n"
        "source: auto\n"
        "created_at: 2020-01-01T00:00:00+00:00\n"
        "version: 1\n"
        "---\n\n"
        f"    echo {saved_token}\n"
    )
    saved.write_text(saved_text, encoding="utf-8")

    # Update approval keeps its existing body normalization for the same text.
    update = loader._rewrite_update_frontmatter(
        saved_text,
        target_name="auto/indented",
        created_at="2020-01-01T00:00:00+00:00",
        version=3,
    )
    assert update.endswith(f"---\n\necho {saved_token}\n")

    detail = loader.read_auto_skill_version("auto/indented", 1)
    assert detail is not None
    assert saved_token not in detail["diff"]
    assert "+    echo [REDACTED: credential]\n" in detail["diff"]
    assert _restore(loader, "auto/indented", 1) == {"saved_as": 2, "version": 3}
    restored = (live / "SKILL.md").read_text(encoding="utf-8")
    assert saved_token not in restored
    assert restored.endswith("---\n\n    echo [REDACTED: credential]\n")


def test_a_live_text_with_no_final_newline_keeps_each_diff_line_its_own(
    loader: SkillsLoader,
) -> None:
    """A body saved from the Skills editor ends with no newline."""
    live = _live(loader, "open", body="new steps", version=2)
    text = (live / "SKILL.md").read_text(encoding="utf-8")
    (live / "SKILL.md").write_text(text.rstrip("\n"), encoding="utf-8")
    _save(loader, "open", 1, body="old steps")

    detail = loader.read_auto_skill_version("auto/open", 1)
    assert detail is not None
    assert "-new steps\n\\ No newline at end of file\n" in detail["diff"]
    _restore(loader, "auto/open", 1)
    restored = (live / "SKILL.md").read_text(encoding="utf-8")
    new_side = [ln[1:] + "\n" for ln in detail["diff"].split("\n") if ln.startswith(("+", " "))]
    assert "".join(new_side[1:]) == restored


def test_a_credential_is_redacted_in_the_diff_and_in_what_a_restore_writes(
    loader: SkillsLoader,
) -> None:
    live_token, saved_token = github_classic(seed=11), github_classic(seed=12)
    _live(loader, "secret", body=f"live uses {live_token}", version=2)
    _save(loader, "secret", 1, body=f"old uses {saved_token}")

    detail = loader.read_auto_skill_version("auto/secret", 1)
    assert detail is not None
    assert live_token not in detail["diff"] and saved_token not in detail["diff"]
    assert "+old uses [REDACTED: credential]\n" in detail["diff"]

    assert _restore(loader, "auto/secret", 1) == {"saved_as": 2, "version": 3}
    restored = (loader._dir / "auto" / "secret" / "SKILL.md").read_text(encoding="utf-8")
    assert saved_token not in restored and "old uses [REDACTED: credential]" in restored
    assert detail["restored_hash"] == _sha(restored)
    assert loader.read_auto_skill_version("auto/secret", 1)["live"] is True


def test_a_live_text_that_holds_a_credential_is_not_called_live(loader: SkillsLoader) -> None:
    """Redacted, two texts that differ only in a token read the same; the live one does not."""
    _live(loader, "token", body=f"use {github_classic(seed=31)}", version=2)
    _save(loader, "token", 1, body=f"use {github_classic(seed=32)}")

    detail = loader.read_auto_skill_version("auto/token", 1)

    assert detail is not None and detail["live"] is False


@pytest.mark.asyncio
async def test_a_saved_version_over_the_size_cap_is_reported(
    loader: SkillsLoader, audit: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(prompts, "is_owner_dashboard_request", lambda _r: True)
    live = _live(loader, "huge", body="live", version=2)
    saved = _save(loader, "huge", 1, body="old")
    saved.write_bytes(saved.read_bytes() + b"x" * versions_mod._SKILL_TEXT_MAX_BYTES)
    before = (live / "SKILL.md").read_bytes()
    state = _state(loader)

    with pytest.raises(skills_mod.FileTooLargeError):
        loader.read_auto_skill_version("auto/huge", 1)
    assert loader.restore_auto_skill_version("auto/huge", 1, "0" * 64, "0" * 64) == {
        "refused": "too_large"
    }
    shown = await skills_versions.api_skill_version(
        _Request(state, match_info={"name": "auto/huge", "version": "1"})
    )
    restored = await skills_versions.api_skill_restore_version(
        _Request(state, body={"name": "auto/huge", "version": 1, **_HASHES})
    )

    assert (shown.status, json.loads(shown.body)["code"]) == (413, "skill_too_large")
    assert (restored.status, json.loads(restored.body)["code"]) == (413, "skill_too_large")
    assert (live / "SKILL.md").read_bytes() == before


@pytest.mark.asyncio
async def test_a_live_skill_over_the_size_cap_is_reported(
    loader: SkillsLoader, audit: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(prompts, "is_owner_dashboard_request", lambda _r: True)
    live = _live(loader, "huge-live", body="live", version=2)
    _save(loader, "huge-live", 1, body="old")
    skill_file = live / "SKILL.md"
    skill_file.write_bytes(skill_file.read_bytes() + b"x" * versions_mod._SKILL_TEXT_MAX_BYTES)
    before = skill_file.read_bytes()
    state = _state(loader)

    with pytest.raises(skills_mod.FileTooLargeError):
        loader.read_auto_skill_version("auto/huge-live", 1)
    assert loader.restore_auto_skill_version("auto/huge-live", 1, "0" * 64, "0" * 64) == {
        "refused": "too_large"
    }
    shown = await skills_versions.api_skill_version(
        _Request(state, match_info={"name": "auto/huge-live", "version": "1"})
    )
    restored = await skills_versions.api_skill_restore_version(
        _Request(state, body={"name": "auto/huge-live", "version": 1, **_HASHES})
    )

    assert (shown.status, json.loads(shown.body)["code"]) == (413, "skill_too_large")
    assert (restored.status, json.loads(restored.body)["code"]) == (413, "skill_too_large")
    assert skill_file.read_bytes() == before


def test_a_missing_version_has_no_diff(loader: SkillsLoader) -> None:
    _live(loader, "gap", body="live", version=3)
    _save(loader, "gap", 2, body="old")
    assert loader.read_auto_skill_version("auto/gap", 1) is None
    assert loader.read_auto_skill_version("auto/gap", 0) is None
    assert _restore(loader, "auto/gap", 1) == {"refused": "not_found"}


# ── restore ──


def test_a_restore_saves_the_current_text_first_and_puts_the_old_one_back(
    loader: SkillsLoader,
) -> None:
    live = _live(loader, "back", body="current steps", version=3, extra="pinned: true")
    current_bytes = (live / "SKILL.md").read_bytes()
    _save(loader, "back", 1, body="first steps")
    _save(loader, "back", 2, body="second steps")
    assert loader.list_skills()  # warm the catalog a session reads from

    assert loader.read_auto_skill_version("auto/back", 1)["live"] is False

    result = _restore(loader, "auto/back", 1)

    assert result == {"saved_as": 3, "version": 4}
    # v1's text is the live text now; the copy saved before the restore is not.
    assert loader.read_auto_skill_version("auto/back", 1)["live"] is True
    assert loader.read_auto_skill_version("auto/back", 3)["live"] is False
    assert (live / ".versions" / "v3-SKILL.md").read_bytes() == current_bytes
    text = (live / "SKILL.md").read_text(encoding="utf-8")
    assert "first steps" in text and "current steps" not in text
    assert "version: 4" in text
    assert "pinned: true" in text  # the live skill's own setting, kept
    assert "created_at: 2020-01-01T00:00:00+00:00" in text
    # Every reader of the catalog sees the restored text with no new loader.
    row = next(s for s in loader.list_skills() if s.get("key") == "auto/back")
    assert row["description"] == "first steps description"
    assert "first steps" in (loader.load_skill("auto/back") or "")
    # The restore is itself undoable: the replaced text is the newest version.
    assert [r["version"] for r in loader.list_auto_skill_versions("auto/back")["versions"]] == [
        3,
        2,
        1,
    ]
    _restore(loader, "auto/back", 3)
    assert "current steps" in (live / "SKILL.md").read_text(encoding="utf-8")


def test_a_restore_keeps_the_live_flags_of_the_bytes_it_replaces(loader: SkillsLoader) -> None:
    """The metadata cache keys on the modified time, so a write in the same tick leaves
    it on the old text; the restore reads the number and flags from the bytes."""
    live = _live(loader, "flags", body="live", version=3)
    _save(loader, "flags", 1, body="old")
    skill_md = live / "SKILL.md"
    stamp = skill_md.stat().st_mtime_ns
    assert loader.get_auto_skill_version("auto/flags") == 3  # the cache now holds this text
    skill_md.write_text(
        _skill_text(
            "flags", body="live", version=7, extra="pinned: true\ninject_on_trigger: false"
        ),
        encoding="utf-8",
    )
    os.utime(skill_md, ns=(stamp, stamp))
    assert loader.get_auto_skill_version("auto/flags") == 3  # stale, as on a coarse clock

    assert _restore(loader, "auto/flags", 1) == {"saved_as": 7, "version": 8}

    text = skill_md.read_text(encoding="utf-8")
    assert "version: 8" in text
    assert "pinned: true" in text and "inject_on_trigger: false" in text


@pytest.mark.parametrize(
    ("live_extra", "saved_extra", "user_only"),
    [("disable-model-invocation: true", "", True), ("", "disable-model-invocation: true", False)],
    ids=["live-user-only", "saved-user-only"],
)
def test_a_restore_keeps_the_live_skills_user_only_setting(
    loader: SkillsLoader, live_extra: str, saved_extra: str, user_only: bool
) -> None:
    """A skill only the user may start stays so after a restore, and a saved text never
    sets it: ``disable-model-invocation`` is the live skill's own, as on an approval."""
    live = _live(loader, "solo", body="live steps", version=2, extra=live_extra)
    saved = _save(loader, "solo", 1, body="old steps")
    saved.write_text(
        _skill_text("solo", body="old steps", version=1, extra=saved_extra), encoding="utf-8"
    )

    assert _restore(loader, "auto/solo", 1) == {"saved_as": 2, "version": 3}

    text = (live / "SKILL.md").read_text(encoding="utf-8")
    assert "old steps" in text
    assert ("disable-model-invocation: true" in text) is user_only


@pytest.mark.parametrize("pinned", [True, False], ids=["pinned", "by-name"])
def test_restores_keep_only_the_twenty_newest_saved_files(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch, pinned: bool
) -> None:
    """Each restore trims the folder to the newest ``MAX_SKILL_VERSIONS`` saved copies
    with the approval's own prune, and leaves other names alone; the approval after
    them still prunes the same way."""
    monkeypatch.setattr(skills_mod, "_DIR_FD_SUPPORTED", pinned and skills_mod._DIR_FD_SUPPORTED)
    live = _live(loader, "capped", body="live", version=22)
    for n in range(1, 22):
        _save(loader, "capped", n, body=f"body {n}")
    versions = live / ".versions"
    notes = versions / "notes.txt"
    notes.write_text("kept", encoding="utf-8")
    before_refusal = {path.name: path.read_bytes() for path in versions.iterdir()}

    assert loader.restore_auto_skill_version("auto/capped", 21, "0" * 64, "0" * 64) == {
        "refused": "content_changed"
    }
    assert {path.name: path.read_bytes() for path in versions.iterdir()} == before_refusal

    target = 21
    for _ in range(25):
        result = _restore(loader, "auto/capped", target)
        assert "saved_as" in result
        target = result["saved_as"]

    saved_names = {path.name for path in versions.iterdir() if path.name != "notes.txt"}
    assert saved_names == {f"v{n}-SKILL.md" for n in range(27, 47)}
    listing = loader.list_auto_skill_versions("auto/capped")
    assert listing is not None
    assert [row["version"] for row in listing["versions"]] == list(range(46, 26, -1))
    assert notes.read_text(encoding="utf-8") == "kept"
    assert "body 21" in (live / "SKILL.md").read_text(encoding="utf-8")

    loader.stage_skill_candidate(
        "capped",
        description="updated capped",
        triggers="t",
        procedure_md="## Steps\n\napproved steps",
        provenance=AutoSkillProvenance(session_key="s", created_at="2099-01-01T00:00:00+00:00"),
        kind="update",
        target="auto/capped",
        base_version=47,
    )
    assert loader.approve_pending_update_checked("capped") == "auto/capped"
    saved_names = {path.name for path in versions.iterdir() if path.name != "notes.txt"}
    assert saved_names == {f"v{n}-SKILL.md" for n in range(28, 48)}
    assert notes.read_text(encoding="utf-8") == "kept"


@requires_symlinks
@pytest.mark.skipif(not skills_mod._DIR_FD_SUPPORTED, reason="no pinned walk on this platform")
def test_a_versions_folder_linked_after_the_copy_loses_nothing(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The restore prunes through the descriptor it pinned on ``.versions``, so a folder
    swapped for a link to another full history between the undo copy and the prune keeps
    every file there, and the pinned folder is the one trimmed to the cap."""
    live = _live(loader, "swapped-history", body="live", version=22)
    for n in range(1, 22):
        _save(loader, "swapped-history", n, body=f"body {n}")
    outside = tmp_path / "outside-history"
    outside.mkdir()
    for number in range(1, 22):
        (outside / f"v{number}-SKILL.md").write_text("outside", encoding="utf-8")
    outside_before = {path.name: path.read_bytes() for path in outside.iterdir()}
    versions = live / ".versions"
    moved = live / "moved-away"
    real_replace = skills_mod.hooks_module.verified_replace_file_nolink

    def _link_then_replace(*args, **kwargs):
        versions.rename(moved)  # rename-ok: a foreign writer's swap
        os.symlink(outside, versions, target_is_directory=True)
        return real_replace(*args, **kwargs)

    monkeypatch.setattr(skills_mod.hooks_module, "verified_replace_file_nolink", _link_then_replace)

    assert _restore(loader, "auto/swapped-history", 21) == {"saved_as": 22, "version": 23}
    assert {path.name: path.read_bytes() for path in outside.iterdir()} == outside_before
    assert {path.name for path in moved.iterdir()} == {f"v{n}-SKILL.md" for n in range(3, 23)}
    assert "body 21" in (live / "SKILL.md").read_text(encoding="utf-8")


@requires_symlinks
def test_a_by_name_restore_refuses_a_versions_folder_linked_after_the_plan(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(skills_mod, "_DIR_FD_SUPPORTED", False)
    live = _live(loader, "linked-history", body="live", version=22)
    _save(loader, "linked-history", 1, body="old")
    detail = loader.read_auto_skill_version("auto/linked-history", 1)
    assert detail is not None
    outside = tmp_path / "outside-history"
    outside.mkdir()
    for number in range(1, 22):
        (outside / f"v{number}-SKILL.md").write_text("outside", encoding="utf-8")
    before = (live / "SKILL.md").read_bytes()
    outside_before = {path.name: path.read_bytes() for path in outside.iterdir()}
    real_resolve = SkillsLoader._resolve_snapshot_version

    def _resolve_then_link(owner, versions_root: Path, current_version: int) -> int:
        number = real_resolve(owner, versions_root, current_version)
        versions_root.rename(live / "moved-away")  # rename-ok: a foreign writer's swap
        os.symlink(outside, versions_root, target_is_directory=True)
        return number

    monkeypatch.setattr(SkillsLoader, "_resolve_snapshot_version", _resolve_then_link)

    result = loader.restore_auto_skill_version(
        "auto/linked-history", 1, detail["base_hash"], detail["restored_hash"]
    )

    assert result == {"refused": "write_failed"}
    assert (live / "SKILL.md").read_bytes() == before
    assert {path.name: path.read_bytes() for path in outside.iterdir()} == outside_before


@requires_symlinks
def test_a_by_name_restore_refuses_a_skill_folder_linked_after_the_plan(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(skills_mod, "_DIR_FD_SUPPORTED", False)
    live = _live(loader, "linked-skill", body="live", version=2)
    _save(loader, "linked-skill", 1, body="old")
    detail = loader.read_auto_skill_version("auto/linked-skill", 1)
    assert detail is not None
    outside = tmp_path / "outside-skill"
    outside.mkdir()
    (outside / "SKILL.md").write_bytes((live / "SKILL.md").read_bytes())
    real_resolve = SkillsLoader._resolve_snapshot_version

    def _resolve_then_link(owner, versions_root: Path, current_version: int) -> int:
        number = real_resolve(owner, versions_root, current_version)
        live.rename(tmp_path / "moved-away")  # rename-ok: a foreign writer's swap
        os.symlink(outside, live, target_is_directory=True)
        return number

    monkeypatch.setattr(SkillsLoader, "_resolve_snapshot_version", _resolve_then_link)

    result = loader.restore_auto_skill_version(
        "auto/linked-skill", 1, detail["base_hash"], detail["restored_hash"]
    )

    assert result == {"refused": "write_failed"}
    assert sorted(path.name for path in outside.iterdir()) == ["SKILL.md"]


def test_a_refused_restore_does_not_remove_a_replacement_of_its_copy(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not skills_mod._DIR_FD_SUPPORTED:
        pytest.skip("needs descriptor-relative opens")
    live = _live(loader, "copy-race", body="live", version=2)
    _save(loader, "copy-race", 1, body="old")
    target = live / ".versions" / "v2-SKILL.md"
    rival = live / ".versions" / "rival.md"
    rival.write_text("RIVAL", encoding="utf-8")
    real_create = skills_mod.pinned_fs.write_new_file_pinned

    def _create_then_replace(dir_fd, name: str, data: bytes, *, mode: int, fsync: bool = False):
        identity = real_create(dir_fd, name, data, mode=mode, fsync=fsync)
        os.replace(rival, target)  # rename-ok: a rival writer takes the name
        return identity

    monkeypatch.setattr(skills_mod.pinned_fs, "write_new_file_pinned", _create_then_replace)
    monkeypatch.setattr(
        skills_mod.hooks_module, "verified_replace_file_nolink", lambda *_a, **_k: "conflict"
    )

    assert _restore(loader, "auto/copy-race", 1) == {"refused": "content_changed"}
    assert target.read_text(encoding="utf-8") == "RIVAL"
    assert "live" in (live / "SKILL.md").read_text(encoding="utf-8")


def test_a_restore_keeps_the_undo_copy_when_the_numbering_drifted(
    loader: SkillsLoader,
) -> None:
    """The live skill lost its version line and reads as v1, below a full history."""
    live = _live(loader, "drifted", body="live steps", version=1)
    for n in range(2, 22):
        _save(loader, "drifted", n, body=f"body {n}")
    live_bytes = (live / "SKILL.md").read_bytes()

    assert _restore(loader, "auto/drifted", 5) == {"saved_as": 22, "version": 23}

    assert (live / ".versions" / "v22-SKILL.md").read_bytes() == live_bytes
    listed = [r["version"] for r in loader.list_auto_skill_versions("auto/drifted")["versions"]]
    assert listed[0] == 22 and len(listed) == MAX_SKILL_VERSIONS


def test_a_restore_refuses_when_the_skill_changed_after_the_diff(loader: SkillsLoader) -> None:
    live = _live(loader, "moved", body="live", version=2)
    _save(loader, "moved", 1, body="old")
    detail = loader.read_auto_skill_version("auto/moved", 1)
    assert detail is not None
    (live / "SKILL.md").write_text(_skill_text("moved", body="edited", version=2), "utf-8")
    loader._invalidate_iter_cache()

    assert loader.restore_auto_skill_version(
        "auto/moved", 1, detail["base_hash"], detail["restored_hash"]
    ) == {"refused": "content_changed"}
    assert "edited" in (live / "SKILL.md").read_text(encoding="utf-8")
    assert sorted(p.name for p in (live / ".versions").iterdir()) == ["v1-SKILL.md"]


def test_a_restore_refuses_when_the_saved_version_changed_after_the_diff(
    loader: SkillsLoader,
) -> None:
    live = _live(loader, "swapped", body="live", version=2)
    saved = _save(loader, "swapped", 1, body="reviewed")
    detail = loader.read_auto_skill_version("auto/swapped", 1)
    assert detail is not None
    saved.write_text(_skill_text("swapped", body="never shown", version=1), "utf-8")
    before = (live / "SKILL.md").read_bytes()

    assert loader.restore_auto_skill_version(
        "auto/swapped", 1, detail["base_hash"], detail["restored_hash"]
    ) == {"refused": "content_changed"}
    assert (live / "SKILL.md").read_bytes() == before
    assert sorted(p.name for p in (live / ".versions").iterdir()) == ["v1-SKILL.md"]


def test_an_edit_that_lands_after_the_read_is_kept(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An outside-process edit has no skill lock; the replace verifies the bytes it saved."""
    live = _live(loader, "raced", body="live", version=2)
    _save(loader, "raced", 1, body="old")
    edited = _skill_text("raced", body="edited meanwhile", version=2)
    real_save = versions_mod._save_live_copy

    def _save_then_edit(versions_root: str, dir_fd, name: str, data: bytes):
        copy = real_save(versions_root, dir_fd, name, data)
        (live / "SKILL.md").write_text(edited, encoding="utf-8")
        return copy

    monkeypatch.setattr(versions_mod, "_save_live_copy", _save_then_edit)

    assert _restore(loader, "auto/raced", 1) == {"refused": "content_changed"}
    assert (live / "SKILL.md").read_text(encoding="utf-8") == edited
    assert sorted(p.name for p in (live / ".versions").iterdir()) == ["v1-SKILL.md"]


#: Both ways the copy is made: through a pinned folder descriptor, and the by-name
#: exclusive create that hosts without ``dir_fd`` (Windows) use.
_COPY_BRANCHES = pytest.mark.parametrize("pinned", [True, False], ids=["pinned", "by-name"])


@_COPY_BRANCHES
@pytest.mark.parametrize(
    ("outcome", "refused"), [("refused", "write_failed"), ("too_large", "content_changed")]
)
def test_a_refused_live_write_removes_the_copy_it_saved(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch, outcome: str, refused: str, pinned: bool
) -> None:
    monkeypatch.setattr(skills_mod, "_DIR_FD_SUPPORTED", pinned and skills_mod._DIR_FD_SUPPORTED)
    live = _live(loader, "stuck", body="live", version=2)
    _save(loader, "stuck", 1, body="old")
    monkeypatch.setattr(
        skills_mod.hooks_module, "verified_replace_file_nolink", lambda *_a, **_k: outcome
    )

    assert _restore(loader, "auto/stuck", 1) == {"refused": refused}
    assert "live" in (live / "SKILL.md").read_text(encoding="utf-8")
    assert sorted(p.name for p in (live / ".versions").iterdir()) == ["v1-SKILL.md"]


@_COPY_BRANCHES
def test_the_copy_is_synced_before_the_live_file_is_replaced(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch, pinned: bool
) -> None:
    if pinned and not skills_mod._DIR_FD_SUPPORTED:
        pytest.skip("the pinned create branch is unavailable")
    monkeypatch.setattr(skills_mod, "_DIR_FD_SUPPORTED", pinned)
    live = _live(loader, "synced", body="live", version=2)
    _save(loader, "synced", 1, body="old")
    calls: list[tuple[str, bool | None]] = []
    if pinned:
        real_create = skills_mod.pinned_fs.write_new_file_pinned

        def _create(dir_fd, name: str, data: bytes, *, mode: int, fsync: bool = False):
            calls.append(("sync", fsync))
            return real_create(dir_fd, name, data, mode=mode, fsync=fsync)

        monkeypatch.setattr(skills_mod.pinned_fs, "write_new_file_pinned", _create)
    else:
        real_fsync = os.fsync

        def _fsync(fd: int) -> None:
            calls.append(("sync", True))
            real_fsync(fd)

        monkeypatch.setattr(versions_mod.os, "fsync", _fsync)

    def _replace(*_args, **_kwargs) -> str:
        calls.append(("replace", None))
        return "ok"

    monkeypatch.setattr(skills_mod.hooks_module, "verified_replace_file_nolink", _replace)

    assert _restore(loader, "auto/synced", 1) == {"saved_as": 2, "version": 3}
    assert calls == [("sync", True), ("replace", None)]
    assert (live / ".versions" / "v2-SKILL.md").is_file()


@_COPY_BRANCHES
def test_a_failed_copy_sync_refuses_the_restore_and_removes_the_copy(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch, pinned: bool
) -> None:
    if pinned and not skills_mod._DIR_FD_SUPPORTED:
        pytest.skip("the pinned create branch is unavailable")
    monkeypatch.setattr(skills_mod, "_DIR_FD_SUPPORTED", pinned)
    live = _live(loader, "sync-failed", body="live", version=2)
    _save(loader, "sync-failed", 1, body="old")
    before = (live / "SKILL.md").read_bytes()

    def _fail_sync(_fd: int) -> None:
        raise OSError("sync failed")

    replace_called = False

    def _replace(*_args, **_kwargs) -> str:
        nonlocal replace_called
        replace_called = True
        return "ok"

    monkeypatch.setattr(versions_mod.os, "fsync", _fail_sync)
    monkeypatch.setattr(skills_mod.hooks_module, "verified_replace_file_nolink", _replace)

    assert _restore(loader, "auto/sync-failed", 1) == {"refused": "write_failed"}
    assert replace_called is False
    assert (live / "SKILL.md").read_bytes() == before
    assert sorted(path.name for path in (live / ".versions").iterdir()) == ["v1-SKILL.md"]


@_COPY_BRANCHES
def test_the_copy_holds_the_live_bytes_on_both_branches(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch, pinned: bool
) -> None:
    monkeypatch.setattr(skills_mod, "_DIR_FD_SUPPORTED", pinned and skills_mod._DIR_FD_SUPPORTED)
    live = _live(loader, "branch", body="live", version=3)
    _save(loader, "branch", 1, body="old")
    live_bytes = (live / "SKILL.md").read_bytes()

    assert _restore(loader, "auto/branch", 1) == {"saved_as": 3, "version": 4}
    assert (live / ".versions" / "v3-SKILL.md").read_bytes() == live_bytes


@_COPY_BRANCHES
@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits and umask")
def test_the_restore_copy_is_owner_only(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch, pinned: bool
) -> None:
    if pinned and not skills_mod._DIR_FD_SUPPORTED:
        pytest.skip("the pinned create branch is unavailable")
    monkeypatch.setattr(skills_mod, "_DIR_FD_SUPPORTED", pinned)
    live = _live(loader, "private-copy", body="live", version=2)
    _save(loader, "private-copy", 1, body="old")

    previous_umask = os.umask(0o022)
    try:
        assert _restore(loader, "auto/private-copy", 1) == {"saved_as": 2, "version": 3}
    finally:
        os.umask(previous_umask)

    assert (live / ".versions" / "v2-SKILL.md").stat().st_mode & 0o777 == 0o600


@_COPY_BRANCHES
def test_a_restore_never_replaces_a_saved_version(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch, pinned: bool
) -> None:
    monkeypatch.setattr(skills_mod, "_DIR_FD_SUPPORTED", pinned and skills_mod._DIR_FD_SUPPORTED)
    live = _live(loader, "taken", body="live", version=3)
    _save(loader, "taken", 1, body="old")
    held = _save(loader, "taken", 2, body="held")
    # A number taken between the read and the write, as a racing writer could leave it.
    monkeypatch.setattr(SkillsLoader, "_resolve_snapshot_version", lambda *_a: 2)
    detail = loader.read_auto_skill_version("auto/taken", 1)
    assert detail is not None
    before = (live / "SKILL.md").read_bytes()

    result = loader.restore_auto_skill_version(
        "auto/taken", 1, detail["base_hash"], detail["restored_hash"]
    )

    assert result == {"refused": "content_changed"}
    assert "held" in held.read_text(encoding="utf-8")
    assert (live / "SKILL.md").read_bytes() == before


def test_a_skill_archived_meanwhile_is_not_made_again(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The lifecycle archives with no dashboard lock; the restore must not leave an
    empty ``auto/<slug>`` in the way of the archive's own restore."""
    live = _live(loader, "gone", body="live", version=2)
    _save(loader, "gone", 1, body="old")
    real_install = versions_mod._install_restored_version

    def _archive_then_install(owner, plan, text):
        live.rename(tmp_path / "archived-gone")  # rename-ok: the lifecycle archives it
        return real_install(owner, plan, text)

    monkeypatch.setattr(versions_mod, "_install_restored_version", _archive_then_install)

    assert _restore(loader, "auto/gone", 1) == {"refused": "write_failed"}
    assert not live.exists()


@_COPY_BRANCHES
def test_a_versions_folder_gone_after_the_plan_is_not_made_again(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pinned: bool
) -> None:
    monkeypatch.setattr(skills_mod, "_DIR_FD_SUPPORTED", pinned and skills_mod._DIR_FD_SUPPORTED)
    live = _live(loader, "history-gone", body="live", version=2)
    _save(loader, "history-gone", 1, body="old")
    before = (live / "SKILL.md").read_bytes()
    real_install = versions_mod._install_restored_version

    def _move_versions_then_install(owner, plan, text):
        (live / ".versions").rename(
            tmp_path / "moved-versions"
        )  # rename-ok: simulates a foreign writer's swap
        return real_install(owner, plan, text)

    monkeypatch.setattr(versions_mod, "_install_restored_version", _move_versions_then_install)

    assert _restore(loader, "auto/history-gone", 1) == {"refused": "write_failed"}
    assert (live / "SKILL.md").read_bytes() == before
    assert not (live / ".versions").exists()


def test_a_folder_at_the_live_number_moves_the_copy_past_it(loader: SkillsLoader) -> None:
    live = _live(loader, "blocked", body="live", version=2)
    _save(loader, "blocked", 1, body="old")
    (live / ".versions" / "v2-SKILL.md").mkdir()

    assert _restore(loader, "auto/blocked", 1) == {"saved_as": 3, "version": 4}


def test_a_restore_past_nine_digits_is_refused_before_any_write(loader: SkillsLoader) -> None:
    live = _live(loader, "huge-number", body="live", version=skills_mod.MAX_SKILL_VERSION_NUMBER)
    _save(loader, "huge-number", 1, body="old")
    before = (live / "SKILL.md").read_bytes()

    assert _restore(loader, "auto/huge-number", 1) == {"refused": "version_overflow"}
    assert (live / "SKILL.md").read_bytes() == before
    assert sorted(p.name for p in (live / ".versions").iterdir()) == ["v1-SKILL.md"]


def test_a_restored_text_over_the_size_cap_is_refused_before_any_write(
    loader: SkillsLoader,
) -> None:
    """A saved text at the cap grows past it once the frontmatter rewrite adds its lines."""
    live = _live(loader, "full", body="live", version=2)
    saved = _save(loader, "full", 1, body="old")
    saved.write_bytes(b"x" * (versions_mod._SKILL_TEXT_MAX_BYTES - 8))
    before = (live / "SKILL.md").read_bytes()

    assert _restore(loader, "auto/full", 1) == {"refused": "too_large"}
    assert (live / "SKILL.md").read_bytes() == before
    assert sorted(p.name for p in (live / ".versions").iterdir()) == ["v1-SKILL.md"]


# ── links and files outside the folder ──


@requires_symlinks
def test_a_linked_live_skill_is_screened_before_any_file_probe(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    live = _live(loader, "linked-live", body="live", version=2)
    _save(loader, "linked-live", 1, body="old")
    outside = tmp_path / "outside-live.md"
    outside.write_text(_skill_text("linked-live", body="outside", version=2), "utf-8")
    skill_file = live / "SKILL.md"
    skill_file.unlink()
    os.symlink(outside, skill_file)
    calls: list[tuple[str, Path]] = []
    real_screen = SkillsLoader._candidate_has_symlink
    real_is_file = Path.is_file

    def _screen(path: Path) -> bool:
        calls.append(("screen", path))
        return real_screen(path)

    def _is_file(path: Path) -> bool:
        calls.append(("is_file", path))
        return real_is_file(path)

    monkeypatch.setattr(SkillsLoader, "_candidate_has_symlink", staticmethod(_screen))
    monkeypatch.setattr(Path, "is_file", _is_file)

    assert loader.list_auto_skill_versions("auto/linked-live") is None
    assert loader.read_auto_skill_version("auto/linked-live", 1) is None
    assert loader.restore_auto_skill_version("auto/linked-live", 1, "0" * 64, "0" * 64) == {
        "refused": "not_found"
    }
    assert calls == [("screen", live)] * 3


@requires_symlinks
@pytest.mark.parametrize("where", ["version", "versions_dir", "skill_dir"])
def test_a_link_in_the_skill_folder_is_refused(
    loader: SkillsLoader, tmp_path: Path, where: str
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "v1-SKILL.md"
    secret.write_text(_skill_text("linked", body="outside text", version=1), "utf-8")
    if where == "skill_dir":
        real = tmp_path / "real-skill"
        real.mkdir()
        (real / "SKILL.md").write_text(_skill_text("linked", body="live", version=2), "utf-8")
        (real / ".versions").mkdir()
        os.symlink(secret, real / ".versions" / "v1-SKILL.md")
        (loader._dir / "auto").mkdir(parents=True)
        os.symlink(real, loader._dir / "auto" / "linked")
    else:
        live = _live(loader, "linked", body="live", version=2)
        if where == "versions_dir":
            os.symlink(outside, live / ".versions")
        else:
            (live / ".versions").mkdir()
            os.symlink(secret, live / ".versions" / "v1-SKILL.md")
    before = (loader._dir / "auto" / "linked" / "SKILL.md").read_bytes()

    assert loader.list_auto_skill_versions("auto/linked") is None
    assert loader.read_auto_skill_version("auto/linked", 1) is None
    assert _restore(loader, "auto/linked", 1) == {"refused": "not_found"}
    assert (loader._dir / "auto" / "linked" / "SKILL.md").read_bytes() == before
    assert sorted(p.name for p in outside.iterdir()) == ["v1-SKILL.md"]


def test_a_hardlink_to_a_file_outside_the_folder_is_not_read(
    loader: SkillsLoader, tmp_path: Path
) -> None:
    live = _live(loader, "hard", body="live", version=2)
    outside = tmp_path / "elsewhere.md"
    outside.write_text(_skill_text("hard", body="outside text", version=1), "utf-8")
    (live / ".versions").mkdir()
    try:
        os.link(outside, live / ".versions" / "v1-SKILL.md")
    except OSError:
        pytest.skip("this filesystem makes no hard links")

    assert loader.read_auto_skill_version("auto/hard", 1) is None
    assert _restore(loader, "auto/hard", 1) == {"refused": "not_found"}
    assert "outside text" not in (live / "SKILL.md").read_text(encoding="utf-8")


# ── the dashboard routes ──


class _Request:
    def __init__(self, state, *, body=None, match_info=None, user="owner"):
        self._identity = {"user": user}
        self.app = {"state": state}
        self.method = "POST" if body is not None else "GET"
        self.match_info = match_info or {}
        self.json = AsyncMock(return_value=body if body is not None else {})

    def get(self, key, default=None):
        return self._identity.get(key, default)

    def __contains__(self, key):
        return key in self._identity

    def __getitem__(self, key):
        return self._identity[key]


def _state(loader: SkillsLoader) -> SimpleNamespace:
    return SimpleNamespace(context_builder=SimpleNamespace(skills=loader))


@pytest.fixture()
def audit(monkeypatch: pytest.MonkeyPatch) -> Mock:
    log = Mock()
    monkeypatch.setattr(prompts, "_sel", lambda: log)
    monkeypatch.setattr(skills_versions, "_sel", lambda: log)
    return log


@pytest.mark.asyncio
async def test_the_routes_list_show_and_restore_a_version(
    loader: SkillsLoader, audit: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(prompts, "is_owner_dashboard_request", lambda _r: True)
    live = _live(loader, "routed", body="live", version=2)
    _save(loader, "routed", 1, body="old")
    state = _state(loader)
    name = {"name": "auto/routed"}

    listed = await skills_versions.api_skill_versions(_Request(state, match_info=name))
    assert listed.status == 200
    assert [r["version"] for r in json.loads(listed.body)["versions"]] == [1]

    shown = await skills_versions.api_skill_version(
        _Request(state, match_info={**name, "version": "1"})
    )
    assert shown.status == 200
    detail = json.loads(shown.body)

    restored = await skills_versions.api_skill_restore_version(
        _Request(
            state,
            body={
                "name": "auto/routed",
                "version": 1,
                "base_hash": detail["base_hash"],
                "restored_hash": detail["restored_hash"],
            },
        )
    )
    assert restored.status == 200
    assert json.loads(restored.body) == {"ok": True, "saved_as": 2, "version": 3}
    assert "old" in (live / "SKILL.md").read_text(encoding="utf-8")
    assert audit.log_tool_invocation.call_args.kwargs["outcome"] == "ok"


@pytest.mark.asyncio
async def test_a_restore_by_anyone_but_the_owner_is_refused(
    loader: SkillsLoader, audit: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(prompts, "is_owner_dashboard_request", lambda _r: False)
    live = _live(loader, "guarded", body="live", version=2)
    _save(loader, "guarded", 1, body="old")
    before = (live / "SKILL.md").read_bytes()

    response = await skills_versions.api_skill_restore_version(
        _Request(_state(loader), body={"name": "auto/guarded", "version": 1}, user="teammate")
    )

    assert response.status == 403
    assert json.loads(response.body)["code"] == "dashboard_owner_required"
    assert (live / "SKILL.md").read_bytes() == before
    assert sorted(p.name for p in (live / ".versions").iterdir()) == ["v1-SKILL.md"]


_HASHES = {"base_hash": "a" * 64, "restored_hash": "b" * 64}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("route", "request_kwargs"),
    [
        ("api_skill_versions", {"match_info": {"name": "auto/x"}}),
        (
            "api_skill_version",
            {"match_info": {"name": "auto/x", "version": "1"}},
        ),
        (
            "api_skill_restore_version",
            {"body": {"name": "auto/x", "version": 1, **_HASHES}},
        ),
    ],
)
async def test_each_version_handler_looks_up_the_loader_off_the_event_loop(
    loader: SkillsLoader,
    audit: Mock,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    request_kwargs: dict,
) -> None:
    monkeypatch.setattr(prompts, "is_owner_dashboard_request", lambda _r: True)
    skills = SimpleNamespace(
        list_auto_skill_versions=lambda _name: {"current_version": 1, "versions": []},
        read_auto_skill_version=lambda _name, _version: {
            "diff": "",
            "base_hash": _HASHES["base_hash"],
            "restored_hash": _HASHES["restored_hash"],
            "live": False,
            "has_scripts": False,
        },
        restore_auto_skill_version=lambda *_args: {"saved_as": 1, "version": 2},
    )
    loop_thread = threading.current_thread()
    calls: list[tuple[threading.Thread, bool]] = []

    def _get_skills_off_loop(_state):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            on_event_loop = False
        else:
            on_event_loop = True
        calls.append((threading.current_thread(), on_event_loop))
        return skills

    monkeypatch.setattr(skills_versions, "_get_skills", _get_skills_off_loop)

    response = await getattr(skills_versions, route)(_Request(_state(loader), **request_kwargs))

    assert response.status == 200
    assert len(calls) == 1
    assert calls[0][0] is not loop_thread
    assert calls[0][1] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"version": 1, **_HASHES}, "name_required"),
        ({"name": "auto/bad", **_HASHES}, "invalid_version"),
        ({"name": "auto/bad", "version": "1", **_HASHES}, "invalid_version"),
        ({"name": "auto/bad", "version": True, **_HASHES}, "invalid_version"),
        ({"name": "auto/bad", "version": 0, **_HASHES}, "invalid_version"),
        ({"name": "auto/bad", "version": "../SKILL", **_HASHES}, "invalid_version"),
        ({"name": "auto/bad", "version": 1, "restored_hash": "b" * 64}, "base_hash_required"),
        ({"name": "auto/bad", "version": 1, **_HASHES, "base_hash": "abc"}, "base_hash_required"),
        ({"name": "auto/bad", "version": 1, "base_hash": "a" * 64}, "restored_hash_required"),
        ({"name": 7, "version": 1, **_HASHES}, "invalid_field_type"),
        (["auto/bad", 1], "body_not_object"),
    ],
)
async def test_a_malformed_restore_is_refused_and_audited_before_any_read(
    loader: SkillsLoader, audit: Mock, monkeypatch: pytest.MonkeyPatch, body: object, code: str
) -> None:
    monkeypatch.setattr(prompts, "is_owner_dashboard_request", lambda _r: True)
    restore = Mock()
    monkeypatch.setattr(loader, "restore_auto_skill_version", restore)

    response = await skills_versions.api_skill_restore_version(_Request(_state(loader), body=body))

    assert response.status == 400
    assert json.loads(response.body)["code"] == code
    restore.assert_not_called()
    recorded = audit.log_tool_invocation.call_args.kwargs
    assert (recorded["tool_name"], recorded["outcome"]) == ("api_skill_restore_version", "rejected")
    assert recorded["metadata"]["reason"] == code


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("result", "status", "code"),
    [
        ({"refused": "not_found"}, 404, "skill_version_not_found"),
        ({"refused": "content_changed"}, 409, "content_conflict"),
        ({"refused": "too_large"}, 413, "skill_too_large"),
        ({"refused": "version_overflow"}, 409, "version_overflow"),
        ({"refused": "write_failed"}, 500, "restore_failed"),
    ],
)
async def test_a_refused_restore_answers_its_code(
    loader: SkillsLoader,
    audit: Mock,
    monkeypatch: pytest.MonkeyPatch,
    result: dict,
    status: int,
    code: str,
) -> None:
    monkeypatch.setattr(prompts, "is_owner_dashboard_request", lambda _r: True)
    monkeypatch.setattr(loader, "restore_auto_skill_version", lambda *_a: result)

    response = await skills_versions.api_skill_restore_version(
        _Request(_state(loader), body={"name": "auto/any", "version": 1, **_HASHES})
    )

    assert response.status == status
    assert json.loads(response.body)["code"] == code


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", ["0", "01", "-1", "1x", "..", "1234567890"])
async def test_a_version_read_refuses_a_segment_that_is_not_a_version_number(
    loader: SkillsLoader, raw: str
) -> None:
    response = await skills_versions.api_skill_version(
        _Request(_state(loader), match_info={"name": "auto/any", "version": raw})
    )
    assert response.status == 400
    assert json.loads(response.body)["code"] == "invalid_version"


@pytest.mark.asyncio
async def test_the_reads_answer_404_for_a_skill_with_no_such_version(loader: SkillsLoader) -> None:
    _live(loader, "absent", body="live", version=1)
    state = _state(loader)
    listed = await skills_versions.api_skill_versions(
        _Request(state, match_info={"name": "auto/missing"})
    )
    shown = await skills_versions.api_skill_version(
        _Request(state, match_info={"name": "auto/absent", "version": "1"})
    )
    assert (listed.status, json.loads(listed.body)["code"]) == (404, "skill_not_found")
    assert (shown.status, json.loads(shown.body)["code"]) == (404, "skill_version_not_found")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("route", "member", "request_kwargs"),
    [
        ("api_skill_versions", "list_auto_skill_versions", {"match_info": {"name": "auto/x"}}),
        (
            "api_skill_version",
            "read_auto_skill_version",
            {"match_info": {"name": "auto/x", "version": "1"}},
        ),
        (
            "api_skill_restore_version",
            "restore_auto_skill_version",
            {"body": {"name": "auto/x", "version": 1, **_HASHES}},
        ),
    ],
)
async def test_a_name_too_long_for_the_filesystem_answers_the_coded_400(
    loader: SkillsLoader,
    audit: Mock,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    member: str,
    request_kwargs: dict,
) -> None:
    monkeypatch.setattr(prompts, "is_owner_dashboard_request", lambda _r: True)

    def _too_long(*_a):
        raise OSError(errno.ENAMETOOLONG, "File name too long")

    monkeypatch.setattr(loader, member, _too_long)

    response = await getattr(skills_versions, route)(_Request(_state(loader), **request_kwargs))

    assert (response.status, json.loads(response.body)["code"]) == (400, "name_too_long")
