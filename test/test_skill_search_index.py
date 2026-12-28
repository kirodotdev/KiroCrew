"""Skill discovery at scale — the term index and the family line.

Two properties are pinned here, because both are invisible at a few dozen skills
and decisive at a thousand:

* ``search_skills``'s body fallback answers from the persisted term index, so a
  repeated query reads no ``SKILL.md`` at all, and an unusable index still returns
  the same skills through the original reader.
* The default discovery entry names the FAMILIES the eight listed skills leave
  out, so the tail is reachable by a query the model can form instead of guess.

Everything stays under ``tmp_path``: the index file is resolved from the skills
root's parent, which the fixtures own.
"""

from __future__ import annotations

import math
import os
import threading
from contextlib import closing
from pathlib import Path

import pytest

from kiro_crew import skill_search_index as skill_search_index_module
from kiro_crew.skill_runtime import search as search_module
from kiro_crew.skill_search_index import (
    SKILL_SEARCH_INDEX_FILENAME,
    SkillSearchIndex,
    body_fingerprint,
    prefix_upper_bound,
)
from kiro_crew.skills import SkillsLoader, _namespace_groups
from kiro_crew.testing.wait import wait_until

pytestmark = pytest.mark.xdist_group("skill_search_index")


def _encodable(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _outcome(call):
    """What *call* returns, or the ValueError it raises, so an assert reads either."""
    try:
        return call()
    except ValueError as exc:
        return exc


def _skill(root: Path, key: str, *, description: str = "nothing relevant here", body: str) -> Path:
    path = root / key / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\nname: {key.split('/')[-1]}\ndescription: {description}\n---\n# H\n{body}\n",
        encoding="utf-8",
    )
    return path


def _loader(tmp_path: Path, *, opened) -> SkillsLoader:
    return opened(SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False))


@pytest.fixture
def small_ceiling(monkeypatch):
    """Reach the index's size ceiling without writing a megabyte per test.

    The branch under test is "this body is too large to index, read it directly",
    which a 2 KB ceiling reaches exactly as the shipped one does. Five megabyte
    fixtures in one file is real cost in a shared xdist worker, paid on every run
    for no extra coverage. The shipped value is documented in
    `docs/system-specs/modules/memory-skills-hooks.md`.
    """
    monkeypatch.setattr(skill_search_index_module, "_MAX_INDEXED_BODY_BYTES", 2_000)
    return 2_000


@pytest.fixture(autouse=True)
def _no_wall_clock_budget_on_body_work(_floor_monkeypatch):
    """A search here indexes and reads every body it needs, however loaded the host is.

    The shipped budget is wall-clock seconds, so on a busy worker the same five reads
    can outrun it and a test sees a partial answer. The tests that ARE about the
    budget pass ``budget_seconds`` to ``sync`` themselves, which this leaves alone.
    """
    _floor_monkeypatch.setattr(
        search_module,
        "_BODY_WORK_BUDGET_SECS",
        math.inf,  # flake-ok: removes the wall-clock budget rather than setting a short one
    )


class TestBodyIndex:
    # The second cell decodes past the JSON decoder's depth: RecursionError, not ValueError.
    @pytest.mark.parametrize("cell", ["[]", "[" * 100_000 + "]" * 100_000], ids=["list", "deep"])
    def test_invalid_persisted_metadata_is_reparsed(self, tmp_path, opened, cell):
        import sqlite3

        _skill(tmp_path / "skills", "repair", description="zirconium", body="procedure")
        loader = _loader(tmp_path, opened=opened)
        loader.list_skills()
        # ``with`` on a sqlite3 connection scopes a TRANSACTION, not the handle.
        with closing(sqlite3.connect(tmp_path / SKILL_SEARCH_INDEX_FILENAME)) as db:
            with db:
                db.execute("UPDATE skill_metadata SET metadata = ?", (cell,))
        assert _loader(tmp_path, opened=opened).search_skills("zirconium")[0]["key"] == "repair"

    def test_metadata_write_failure_retains_search_recall(self, tmp_path, monkeypatch, opened):
        _skill(tmp_path / "skills", "repair", description="zirconium", body="procedure")
        loader = _loader(tmp_path, opened=opened)
        monkeypatch.setattr(loader._search_index, "store_metadata", lambda rows: False)
        monkeypatch.setattr(loader, "_body_matches", lambda *args: ({}, False))
        assert loader.search_skills("zirconium")[0]["key"] == "repair"

    def test_surrogate_path_fails_the_write_cleanly(self, tmp_path, opened):
        """A folder name that is not valid UTF-8 reaches Python as a lone surrogate.

        sqlite3 raises ``UnicodeEncodeError`` binding it, which is a ValueError;
        the write must report ``False`` and leave the index usable, not raise.
        """
        index = opened(SkillSearchIndex(tmp_path / "index.sqlite3"))
        bad = "/skills/caf\udce9/SKILL.md"
        good = str(tmp_path / "good" / "SKILL.md")
        meta = {"name": "n", "description": "d"}

        outcome = _outcome(lambda: index.store_metadata([(good, "fp", meta), (bad, "fp", meta)]))

        assert outcome is False
        assert index.metadata_snapshot() == {}
        assert index.store_metadata([(good, "fp", meta)]) is True
        assert set(index.metadata_snapshot()) == {good}

    def test_sync_defers_a_surrogate_row_id_and_indexes_the_rest(self, tmp_path, opened):
        path = tmp_path / "SKILL.md"
        path.write_text("alpha term", encoding="utf-8")
        fingerprint = body_fingerprint(path)
        assert fingerprint is not None
        index = opened(SkillSearchIndex(tmp_path / "index.sqlite3"))
        bad = "/skills/caf\udce9/SKILL.md"

        outcome = _outcome(
            lambda: index.sync(
                [(bad, bad, "fp"), ("k", str(path), fingerprint)], live_keys=[bad, "k"]
            )
        )

        assert not isinstance(outcome, ValueError)
        assert outcome.deferred == frozenset({bad})
        assert outcome.pending == frozenset()
        assert index.body_hits(["k"], ["alpha"]) == {"k": 1}

    def test_search_survives_a_surrogate_path_row(self, tmp_path, monkeypatch, opened, caplog):
        _skill(tmp_path / "skills", "alpha", description="nothing", body="zirconium procedure")
        loader = _loader(tmp_path, opened=opened)
        listed = loader.list_skills()
        bad_path = "/skills/caf\udce9/SKILL.md"
        bad = {
            **listed[0],
            "key": "caf\udce9",
            "name": "cafe",
            "path": bad_path,
            "fingerprint": "fp",
        }
        monkeypatch.setattr(loader, "list_skills", lambda *args, **kwargs: [*listed, bad])

        with caplog.at_level("DEBUG"):
            found = _outcome(lambda: loader.search_skills("zirconium"))

        assert isinstance(found, list)
        assert [row["key"] for row in found] == ["alpha"]
        # A raw surrogate in a log record cannot cross an xdist worker's report.
        assert all(_encodable(message) for message in caplog.messages)

    def test_context_pins_a_required_skill_whose_folder_name_is_a_surrogate(
        self, tmp_path, monkeypatch, opened
    ):
        _skill(tmp_path / "skills", "alpha", description="nothing", body="alpha required body")
        loader = _loader(tmp_path, opened=opened)
        listed = loader.list_skills()
        bad_key = "caf\udce9"
        bad = {
            **listed[0],
            "key": bad_key,
            "name": "cafe",
            "path": f"/skills/{bad_key}/SKILL.md",
            "always": True,
        }
        monkeypatch.setattr(loader, "scoped_skills", lambda *args, **kwargs: [*listed, bad])
        real_read = loader.read_scoped_skill
        monkeypatch.setattr(
            loader,
            "read_scoped_skill",
            lambda key, **kwargs: (
                "---\nname: cafe\n---\ncafe required body\n"
                if key == bad_key
                else real_read(key, **kwargs)
            ),
        )

        context = _outcome(
            lambda: loader.get_context(
                budget=4000, only=None, project_dir=None, project_body_budget=4000
            )
        )

        assert isinstance(context, str)
        assert "### Skill: caf\\udce9\n\ncafe required body" in context
        assert "**alpha**" in context

    def test_external_mapping_survives_a_surrogate_named_folder(
        self, tmp_path, monkeypatch, opened
    ):
        import kiro_crew.skills as skills_module

        valid = _skill(tmp_path / "external", "valid", description="nothing", body="zirconium")
        bad_path = Path(str(tmp_path / "external" / "caf\udce9" / "SKILL.md"))
        real_walk = skills_module._iter_skill_files

        def walk_with_bad_folder(*args, **kwargs):
            yield from real_walk(*args, **kwargs)
            if "exclude_roots" in kwargs:  # the mapping walk, not the catalog walks
                yield "cafe", bad_path

        monkeypatch.setattr(skills_module, "_iter_skill_files", walk_with_bad_folder)
        loader = _loader(tmp_path, opened=opened)
        pattern = str(tmp_path / "external" / "*" / "SKILL.md")

        rows = _outcome(lambda: loader.scoped_skills(only=[pattern]))

        assert isinstance(rows, list)
        assert [Path(row["path"]) for row in rows if row["path"] == str(valid)] == [valid]

    def test_sync_defers_a_row_whose_fingerprint_is_a_surrogate(self, tmp_path, opened):
        """A symlinked mapping root whose target is not UTF-8 ends the fingerprint with it."""
        path = tmp_path / "SKILL.md"
        path.write_text("alpha term", encoding="utf-8")
        fingerprint = body_fingerprint(path)
        assert fingerprint is not None
        index = opened(SkillSearchIndex(tmp_path / "index.sqlite3"))
        unbindable = f"{fingerprint}:/root/caf\udce9"

        outcome = _outcome(
            lambda: index.sync(
                [("odd", str(path), unbindable), ("k", str(path), fingerprint)],
                live_keys=["odd", "k"],
            )
        )

        assert not isinstance(outcome, ValueError)
        assert outcome.deferred == frozenset({"odd"})
        assert index.body_hits(["k"], ["alpha"]) == {"k": 1}

    def test_a_mapped_row_under_a_surrogate_root_stays_indexable(
        self, tmp_path, monkeypatch, opened
    ):
        """A mapping root whose target is not UTF-8 must not keep its rows out of the index.

        Every child of that root carries it in its fingerprint, so an unencodable root
        would defer them all, and a repeated search could never move past them.
        """
        path = _skill(tmp_path / "external", "valid", body="zirconium")
        loader = _loader(tmp_path, opened=opened)
        ascii_root = "/root/external"
        bad_root = "/root/caf\udce9"
        rows = []
        for root in (ascii_root, bad_root):
            monkeypatch.setattr(
                loader, "_iter_visible", lambda _project, root=root: [("valid", path, None, root)]
            )
            rows.append(loader.list_skills()[0])

        assert rows[0]["fingerprint"].endswith(f":{ascii_root}")
        assert rows[1]["fingerprint"].endswith(":/root/caf\\udce9")
        assert _encodable(rows[1]["fingerprint"])
        outcome = loader._search_index.sync(
            [(str(path), str(path), rows[1]["fingerprint"])], live_keys=[str(path)]
        )
        assert outcome is not None and not outcome.deferred

    @pytest.mark.parametrize("budget", [4000, None], ids=["budgeted", "legacy"])
    def test_context_text_for_a_surrogate_key_can_be_encoded(
        self, tmp_path, monkeypatch, opened, budget
    ):
        _skill(tmp_path / "skills", "alpha", description="nothing", body="alpha body")
        loader = _loader(tmp_path, opened=opened)
        listed = loader.list_skills()
        bad_key = "caf\udce9"
        bad = {
            **listed[0],
            "key": bad_key,
            "name": bad_key,
            "path": f"/skills/{bad_key}/SKILL.md",
        }
        monkeypatch.setattr(loader, "scoped_skills", lambda *args, **kwargs: [*listed, bad])

        context = _outcome(
            lambda: loader.get_context(
                budget=budget, only=None, project_dir=None, project_body_budget=4000
            )
        )

        assert isinstance(context, str)
        assert _encodable(context)
        assert "caf\\udce9" in context

    def test_discovery_pointer_names_a_surrogate_key_escaped(self, tmp_path, monkeypatch, opened):
        _skill(tmp_path / "skills", "alpha", description="nothing", body="alpha body")
        loader = _loader(tmp_path, opened=opened)
        listed = loader.list_skills()
        bad = {**listed[0], "key": "caf\udce9", "name": "cafe", "path": "/skills/x/SKILL.md"}
        monkeypatch.setattr(loader, "scoped_skills", lambda *args, **kwargs: [*listed, bad])

        context = _outcome(
            lambda: loader.get_context(
                budget=4000,
                only=None,
                project_dir=None,
                project_body_budget=4000,
                discovery_only=True,
                required_parts_out=[],
            )
        )

        assert isinstance(context, str)
        assert "- caf\\udce9: " in context
        assert _encodable(context)

    def test_a_surrogate_named_skill_without_a_description_lists_an_escaped_one(
        self, tmp_path, monkeypatch, opened
    ):
        import kiro_crew.skills as skills_module

        path = tmp_path / "skills" / "plain" / "SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text("---\nname: plain\n---\nbody\n", encoding="utf-8")
        real_walk = skills_module._iter_skill_files

        def walk_renamed(*args, **kwargs):
            for _name, found in real_walk(*args, **kwargs):
                yield "caf\udce9", found

        monkeypatch.setattr(skills_module, "_iter_skill_files", walk_renamed)
        loader = _loader(tmp_path, opened=opened)

        rows = _outcome(loader.list_skills)

        assert isinstance(rows, list)
        assert [row["description"] for row in rows] == ["caf\\udce9"]

    def test_trigger_pointer_names_a_surrogate_skill_escaped(self, tmp_path, monkeypatch, opened):
        loader = _loader(tmp_path, opened=opened)
        bad_key = "caf\udce9"
        bad_file = Path(f"/skills/{bad_key}/SKILL.md")
        monkeypatch.setattr(
            loader, "_resolve_path_and_root", lambda name, project: (bad_file, None)
        )
        monkeypatch.setattr(loader, "_readable_frontmatter", lambda *args, **kwargs: {})

        hint = _outcome(lambda: loader.trigger_hint([bad_key], None))

        assert isinstance(hint, str)
        assert _encodable(hint)
        assert "caf\\udce9" in hint and "SKILL.md" in hint

    def test_unreadable_skill_warning_holds_no_raw_surrogate(self, caplog):
        from kiro_crew.skill_runtime import listing

        listing._warn_unreadable_skill.cache_clear()
        path = "/skills/caf\udce9/SKILL.md"
        with caplog.at_level("WARNING", logger="kiro_crew.skills"):
            listing._warn_unreadable_skill(path, "", f"could not stat: [Errno 2] {path!s}")

        assert caplog.messages
        assert all(_encodable(message) for message in caplog.messages)
        assert "caf\\udce9" in caplog.messages[0]

    def test_list_skills_survives_a_surrogate_path_row(self, tmp_path, monkeypatch, opened):
        _skill(tmp_path / "skills", "alpha", description="zirconium", body="procedure")
        loader = _loader(tmp_path, opened=opened)
        real = loader._search_index.store_metadata
        bad = "/skills/caf\udce9/SKILL.md"
        monkeypatch.setattr(
            loader._search_index,
            "store_metadata",
            lambda rows: real([(bad, "fp", {"name": "bad"}), *rows]),
        )

        rows = _outcome(loader.list_skills)

        assert isinstance(rows, list)
        assert [row["key"] for row in rows] == ["alpha"]
        assert rows[0]["metadata_indexed"] is False

    def test_external_mapping_body_fallback_without_index(self, tmp_path, opened):
        path = _skill(tmp_path / "external", "repair", body="zirconium procedure")
        loader = _loader(tmp_path, opened=opened)
        loader._search_index = None
        rows = loader.search_skills("zirconium", only=[str(path)])
        assert len(rows) == 1 and rows[0]["key"].startswith("mapped/")

    def test_repeated_body_search_reads_no_files(self, tmp_path, monkeypatch, opened):
        """The second identical query must not touch a single body file.

        This is the whole point of the index: without it the metadata-miss path
        reads every skill on the machine, on every call, so its cost grows with
        the corpus instead of with the query.
        """
        skills_dir = tmp_path / "skills"
        for n in range(5):
            _skill(skills_dir, f"s{n}", body=f"This mentions kubernetes and topic{n} internally.")
        loader = _loader(tmp_path, opened=opened)

        reads: list[str] = []
        original = SkillsLoader.load_skill

        def counting(self, key, project_dir=None, **kwargs):
            reads.append(str(key))
            return original(self, key, project_dir, **kwargs)

        monkeypatch.setattr(SkillsLoader, "load_skill", counting)

        first = [h["key"] for h in loader.search_skills("kubernetes")]
        assert sorted(first) == ["s0", "s1", "s2", "s3", "s4"]
        reads.clear()
        second = [h["key"] for h in loader.search_skills("kubernetes")]
        assert second == first
        assert reads == []

    def test_index_file_lands_beside_the_skills_root(self, tmp_path, opened):
        _skill(tmp_path / "skills", "s1", body="This mentions kubernetes internally.")
        loader = _loader(tmp_path, opened=opened)
        assert [h["key"] for h in loader.search_skills("kubernetes")] == ["s1"]
        assert (tmp_path / SKILL_SEARCH_INDEX_FILENAME).exists()

    def test_edited_body_is_reindexed(self, tmp_path, opened):
        """A changed fingerprint must re-read, or a skill keeps matching its old text."""
        skills_dir = tmp_path / "skills"
        path = _skill(skills_dir, "s1", body="This mentions kubernetes internally.")
        loader = _loader(tmp_path, opened=opened)
        assert [h["key"] for h in loader.search_skills("kubernetes")] == ["s1"]

        path.write_text(
            "---\nname: s1\ndescription: nothing relevant here\n---\n# H\nNow about terraform.\n",
            encoding="utf-8",
        )
        loader._invalidate_iter_cache()
        assert [h["key"] for h in loader.search_skills("terraform")] == ["s1"]
        assert loader.search_skills("kubernetes") == []

    def test_terms_after_index_ceiling_use_full_body_fallback(
        self, tmp_path, small_ceiling, opened
    ):
        """A global skill remains searchable beyond the index's memory ceiling."""
        body = "x" * (small_ceiling + 1)
        _skill(tmp_path / "skills", "s1", body=f"{body} tailneedle")
        loader = _loader(tmp_path, opened=opened)

        assert [h["key"] for h in loader.search_skills("tailneedle")] == ["s1"]

    def test_prefix_match_still_finds_a_longer_body_word(self, tmp_path, opened):
        """``deploy`` must still reach a body that only says ``deployment``."""
        _skill(tmp_path / "skills", "s1", body="Covers the deployment pipeline.")
        loader = _loader(tmp_path, opened=opened)
        assert [h["key"] for h in loader.search_skills("deploy")] == ["s1"]

    def test_unusable_index_falls_back_to_reading_bodies(self, tmp_path, monkeypatch, opened):
        """Same results with the database refusing to open — the negative control.

        A read-only home or a held lock must cost the search nothing but speed.
        """
        _skill(tmp_path / "skills", "s1", body="This mentions kubernetes internally.")
        loader = _loader(tmp_path, opened=opened)
        monkeypatch.setattr(SkillSearchIndex, "_db", lambda self: None)
        assert [h["key"] for h in loader.search_skills("kubernetes")] == ["s1"]

    def test_missing_index_object_falls_back(self, tmp_path, opened):
        _skill(tmp_path / "skills", "s1", body="This mentions kubernetes internally.")
        loader = _loader(tmp_path, opened=opened)
        loader._search_index = None
        assert [h["key"] for h in loader.search_skills("kubernetes")] == ["s1"]

    def test_metadata_hit_outranks_a_body_hit(self, tmp_path, opened):
        """Ranking is unchanged: metadata is worth ten body hits, as before."""
        skills_dir = tmp_path / "skills"
        _skill(skills_dir, "meta", description="kubernetes rollout", body="unrelated prose")
        _skill(skills_dir, "body", body="kubernetes " * 20)
        loader = _loader(tmp_path, opened=opened)
        assert [h["key"] for h in loader.search_skills("kubernetes")][0] == "meta"


class TestIndexUnit:
    def test_fingerprint_changes_with_content(self, tmp_path):
        path = tmp_path / "SKILL.md"
        path.write_text("one", encoding="utf-8")
        first = body_fingerprint(path)
        path.write_text("one and more", encoding="utf-8")
        assert first is not None
        assert body_fingerprint(path) != first

    def test_same_size_same_mtime_replacement_is_reindexed(self, tmp_path, opened):
        path = tmp_path / "SKILL.md"
        path.write_text("alpha term", encoding="utf-8")
        index = opened(SkillSearchIndex(tmp_path / "index.sqlite3"))
        first = body_fingerprint(path)
        assert first is not None
        assert index.sync([("k", str(path), first)], live_keys=["k"]).deferred == frozenset()
        assert index.body_hits(["k"], ["alpha"]) == {"k": 1}

        original = path.stat()
        replacement = tmp_path / "replacement.md"
        replacement.write_text("bravo term", encoding="utf-8")
        os.utime(replacement, ns=(original.st_atime_ns, original.st_mtime_ns))
        os.replace(replacement, path)
        replaced = path.stat()
        assert replaced.st_size == original.st_size
        assert replaced.st_mtime_ns == original.st_mtime_ns

        second = body_fingerprint(path)
        assert second is not None
        assert second != first
        assert index.sync([("k", str(path), second)], live_keys=["k"]).deferred == frozenset()
        assert index.body_hits(["k"], ["alpha"]) == {}
        assert index.body_hits(["k"], ["bravo"]) == {"k": 1}

    def test_wal_shrinks_back_after_a_checkpoint_on_a_long_lived_handle(
        self, tmp_path, monkeypatch, opened
    ):
        # In WAL mode SQLite reuses the log after a checkpoint rather than
        # shrinking it, so one long-lived connection kept the -wal at its largest
        # transaction for the whole uptime. A small cap reaches the same branch
        # as the shipped 4 MiB one without writing megabytes per test.
        limit = 64 * 1024
        monkeypatch.setattr(skill_search_index_module, "_WAL_SIZE_LIMIT_BYTES", limit)
        db_path = tmp_path / "index.sqlite3"
        wal_path = Path(str(db_path) + "-wal")
        index = opened(SkillSearchIndex(db_path))
        rows = [(f"k{i}", "/p/" + "x" * 256 + str(i), "") for i in range(4000)]
        assert index.store_catalog("scope", rows, epoch=index.catalog_epoch()) == "stored"
        assert wal_path.stat().st_size > limit, "the large write did not grow the log"

        conn = index._db()
        assert conn is not None
        assert conn.execute("PRAGMA journal_size_limit").fetchone()[0] == limit
        # A full passive checkpoint is what SQLite's own auto-checkpoint does.
        busy, _log, _done = conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
        assert busy == 0
        # The next write restarts the log; that is where the cap applies. It goes
        # to another scope: rewriting "scope" would delete the 4,000 rows and put
        # every one of those pages into the restarted log.
        small = [("k", "/p/small", "")]
        assert index.store_catalog("other", small, epoch=index.catalog_epoch()) == "stored"

        assert wal_path.stat().st_size <= limit
        snapshot = index.catalog_snapshot("other")
        assert snapshot is not None and snapshot.rows == small

    def test_fingerprint_of_missing_path_is_none(self, tmp_path):
        assert body_fingerprint(tmp_path / "absent" / "SKILL.md") is None

    def test_sync_prunes_keys_that_are_gone(self, tmp_path, opened):
        path = tmp_path / "SKILL.md"
        path.write_text("terraform plan", encoding="utf-8")
        index = opened(SkillSearchIndex(tmp_path / "index.sqlite3"))
        fingerprint = body_fingerprint(path)
        assert fingerprint is not None
        assert (
            index.sync([("gone", str(path), fingerprint)], live_keys=["gone"]).deferred
            == frozenset()
        )
        assert index.body_hits(["gone"], ["terraform"]) == {"gone": 1}
        assert index.sync([], live_keys=["other"]).deferred == frozenset()
        assert index.body_hits(["gone"], ["terraform"]) == {}

    def test_prune_missing_metadata_drops_only_admitted_rows_whose_file_is_gone(
        self, tmp_path, opened
    ):
        live = tmp_path / "live" / "SKILL.md"
        gone = tmp_path / "gone" / "SKILL.md"
        foreign = tmp_path / "foreign" / "SKILL.md"
        for path in (live, gone, foreign):
            path.parent.mkdir()
            path.write_text("x", encoding="utf-8")
        index = opened(SkillSearchIndex(tmp_path / "index.sqlite3"))
        assert index.store_metadata(
            [
                (str(p), "fp", {"name": p.parent.name, "description": "zirconium"})
                for p in (live, gone, foreign)
            ]
        )
        assert set(index.metadata_snapshot()) == {str(live), str(gone), str(foreign)}
        gone.unlink()
        foreign.unlink()
        checked: list[str] = []

        def screen(path: str) -> str | None:
            checked.append(path)
            return None if path == str(foreign) else path

        assert index.prune_missing_metadata(screen) == 1
        # A row its screen refuses is another loader's: kept, even though its file is gone.
        assert set(index.metadata_snapshot()) == {str(live), str(foreign)}
        assert index.metadata_matches(["zirconium"]) == {
            str(live): {"zirconium"},
            str(foreign): {"zirconium"},
        }
        assert set(checked) == {str(live), str(gone), str(foreign)}
        assert index.prune_missing_metadata(screen) == 0

    def test_prune_stats_the_screened_path_not_the_stored_one(self, tmp_path, opened):
        stored = tmp_path / "link" / "SKILL.md"
        target = tmp_path / "target" / "SKILL.md"
        target.parent.mkdir()
        target.write_text("x", encoding="utf-8")
        index = opened(SkillSearchIndex(tmp_path / "index.sqlite3"))
        assert index.store_metadata([(str(stored), "fp", {"name": "s", "description": "d"})])

        # The stored spelling does not exist; the path the screen vouches for does.
        assert index.prune_missing_metadata(lambda path: str(target)) == 0
        assert set(index.metadata_snapshot()) == {str(stored)}

    def test_prune_keeps_a_row_whose_stat_fails_for_another_reason(
        self, tmp_path, monkeypatch, opened
    ):
        locked = tmp_path / "locked" / "SKILL.md"
        index = opened(SkillSearchIndex(tmp_path / "index.sqlite3"))
        assert index.store_metadata([(str(locked), "fp", {"name": "l", "description": "d"})])
        real_stat = os.stat

        def stat(path, *args, **kwargs):
            if os.fspath(path) == str(locked):
                raise PermissionError(13, "Permission denied", str(locked))
            return real_stat(path, *args, **kwargs)

        monkeypatch.setattr(skill_search_index_module.os, "stat", stat)
        assert index.prune_missing_metadata(lambda path: path) == 0
        assert set(index.metadata_snapshot()) == {str(locked)}

    def test_prune_reads_rows_in_bounded_batches_and_skips_oversized_fields(
        self, tmp_path, monkeypatch, opened
    ):
        monkeypatch.setattr(skill_search_index_module, "_PRUNE_BATCH_ROWS", 2)
        gone = [str(tmp_path / f"gone{i}" / "SKILL.md") for i in range(5)]
        wide = str(tmp_path / ("w" * skill_search_index_module._MAX_PRUNE_FIELD_BYTES) / "SKILL.md")
        index = opened(SkillSearchIndex(tmp_path / "index.sqlite3"))
        assert index.store_metadata(
            [(path, "fp", {"name": "g", "description": "d"}) for path in [*gone, wide]]
        )
        screened: list[str] = []
        deleted_batches: list[int] = []
        real_delete = index._delete_metadata_rows

        def delete(rows):
            deleted_batches.append(len(rows))
            return real_delete(rows)

        monkeypatch.setattr(index, "_delete_metadata_rows", delete)

        def screen(path: str) -> str | None:
            screened.append(path)
            return path

        assert index.prune_missing_metadata(screen) == 5
        assert sorted(screened) == sorted(gone)
        assert deleted_batches and max(deleted_batches) <= 2
        # A path wider than the field ceiling is never handed back from SQL, so it stays.
        assert set(index.metadata_snapshot()) == {wide}

    def test_prune_keeps_a_row_rewritten_after_it_was_read(self, tmp_path, monkeypatch, opened):
        gone = tmp_path / "gone" / "SKILL.md"
        index = opened(SkillSearchIndex(tmp_path / "index.sqlite3"))
        assert index.store_metadata([(str(gone), "old", {"name": "gone", "description": "d"})])

        def rewritten_between(path: str) -> str:
            # A listing rewrites the row after the prune read it, before the delete.
            assert index.store_metadata([(path, "new", {"name": "gone", "description": "d"})])
            return path

        assert index.prune_missing_metadata(rewritten_between) == 0
        assert index.metadata_snapshot()[str(gone)][0] == "new"

    def test_prune_probe_path_screens_before_anything_is_probed(self, tmp_path, monkeypatch):
        from kiro_crew import skills as skills_module
        from kiro_crew.skill_runtime import catalog as catalog_module

        root = str(tmp_path / "skills")
        inside = str(tmp_path / "skills" / "a" / "SKILL.md")
        calls: list[str] = []

        def refuse(path: str) -> None:
            calls.append(path)
            return None

        monkeypatch.setattr(skills_module, "validate_file_path", refuse)
        # Outside the roots, or not a SKILL.md: refused lexically, the screen is never reached.
        assert (
            catalog_module._prune_probe_path((root,), str(tmp_path / "other" / "SKILL.md")) is None
        )
        assert (
            catalog_module._prune_probe_path((root,), str(tmp_path / "skills" / "a" / "x.md"))
            is None
        )
        assert calls == []
        # A path the screen refuses (a UNC share, a link to one) is not probed: its row is kept.
        assert catalog_module._prune_probe_path((root,), inside) is None
        assert calls == [inside]
        # A `..` part passes the text prefix check, so it is refused before the screen.
        climbing = root + "/../outside/SKILL.md"
        assert catalog_module._prune_probe_path((root,), climbing) is None
        assert calls == [inside]
        # A canonical path outside the roots (a link out of them) is not probed either.
        monkeypatch.setattr(skills_module, "validate_file_path", lambda path: "/elsewhere/SKILL.md")
        assert catalog_module._prune_probe_path((root,), inside) is None
        canonical = str(tmp_path / "skills" / "b" / "SKILL.md")
        monkeypatch.setattr(skills_module, "validate_file_path", lambda path: canonical)
        assert catalog_module._prune_probe_path((root,), inside) == canonical

    def test_catalog_rebuild_prunes_a_deleted_skills_metadata(self, tmp_path, opened):
        import shutil

        root = tmp_path / "skills"
        keep = _skill(root, "keep", body="procedure")
        gone = _skill(root, "gone", body="procedure")
        first = _loader(tmp_path, opened=opened)
        first.list_skills()
        # Another loader's row, outside this loader's roots: not ours to check or drop.
        foreign = str(tmp_path / "elsewhere" / "other" / "SKILL.md")
        assert first._search_index.store_metadata([(foreign, "fp", {"name": "other"})])
        shutil.rmtree(gone.parent)

        second = _loader(tmp_path, opened=opened)
        done = second._request_catalog_refresh("")
        assert done is not None and done.wait(timeout=30.0), "the catalog rebuild never finished"
        index = second._search_index
        # The prune runs after the waiter is released: wait for the row it deletes.
        wait_until(
            lambda: str(gone) not in index.metadata_snapshot(),
            describe=lambda: sorted(index.metadata_snapshot()),
        )
        # Read through the index's own connection: it may use another SQLite library.
        with index._lock:
            db = index._db()
            paths = sorted(r[0] for r in db.execute("SELECT path FROM skill_metadata"))
            (terms,) = db.execute(
                "SELECT count(*) FROM skill_meta_term WHERE path = ?", (str(gone),)
            ).fetchone()
        assert paths == sorted([str(keep), foreign])
        assert terms == 0

    def test_prune_skips_a_nul_padded_or_wide_row_and_prunes_the_rows_after_it(
        self, tmp_path, opened
    ):
        import sqlite3

        index = opened(SkillSearchIndex(tmp_path / "index.sqlite3"))
        wide = "x" * (skill_search_index_module._MAX_PRUNE_FIELD_BYTES + 1)
        padded = str(tmp_path / "padded" / "SKILL.md") + "\x00" + wide
        assert index.store_metadata([(padded, "fp", {"name": "p", "description": "d"})])
        assert index.store_metadata([("/fp-wide/SKILL.md", wide, {"name": "w"})])
        gone = str(tmp_path / "gone" / "SKILL.md")
        assert index.store_metadata([(gone, "fp", {"name": "g", "description": "d"})])
        with closing(sqlite3.connect(tmp_path / "index.sqlite3")) as db:
            # SQLite's length() on TEXT stops at the NUL; the stored bytes do not.
            (counted,) = db.execute(
                "SELECT length(path) FROM skill_metadata WHERE rowid = 1"
            ).fetchone()
            assert counted < len(padded)
        screened: list[str] = []

        def screen(path: str) -> str | None:
            screened.append(path)
            return path

        assert index.prune_missing_metadata(screen) == 1
        assert screened == [gone]
        assert set(index.metadata_snapshot()) == {padded, "/fp-wide/SKILL.md"}

    def test_a_run_of_rejected_rows_does_not_widen_one_prune_batch(
        self, tmp_path, monkeypatch, opened
    ):
        monkeypatch.setattr(skill_search_index_module, "_PRUNE_BATCH_ROWS", 2)
        index = opened(SkillSearchIndex(tmp_path / "index.sqlite3"))
        wide = "x" * (skill_search_index_module._MAX_PRUNE_FIELD_BYTES + 1)
        rejected = [(f"/wide{i}/SKILL.md", wide, {"name": "w"}) for i in range(3)]
        gone = str(tmp_path / "gone" / "SKILL.md")
        assert index.store_metadata([*rejected, (gone, "fp", {"name": "g"})])

        # The first window holds only the first two rows, both rejected.
        assert index.prune_metadata_batch(lambda path: path, 0) == (0, 2)
        assert index.prune_missing_metadata(lambda path: path) == 1
        assert gone not in index.metadata_snapshot()

    def test_prune_skips_an_invalid_utf8_row_without_ending_the_sweep(self, tmp_path, opened):
        import sqlite3

        index = opened(SkillSearchIndex(tmp_path / "index.sqlite3"))
        gone = str(tmp_path / "gone" / "SKILL.md")
        assert index.store_metadata([(gone, "fp", {"name": "g", "description": "d"})])
        with closing(sqlite3.connect(tmp_path / "index.sqlite3")) as db:
            with db:
                db.execute(
                    "INSERT INTO skill_metadata(path, fingerprint, metadata) "
                    "VALUES (CAST(X'2F6261642FC328' AS TEXT), 'fp', '{}')"
                )
                db.execute(
                    "INSERT INTO skill_metadata(path, fingerprint, metadata) VALUES (?, 'fp', '{}')",
                    (str(tmp_path / "later" / "SKILL.md"),),
                )

        assert index.prune_missing_metadata(lambda path: path) == 2
        # Read through the index's own connection: it may use another SQLite library.
        rows = index._db().execute("SELECT hex(CAST(path AS BLOB)) FROM skill_metadata").fetchall()
        assert rows == [("2F6261642FC328",)]

    def test_a_cold_waiter_is_released_before_the_prune_finishes(
        self, tmp_path, monkeypatch, opened
    ):
        import threading

        _skill(tmp_path / "skills", "keep", body="procedure")
        entered = threading.Event()
        release = threading.Event()
        real_batch = SkillSearchIndex.prune_metadata_batch

        def held_batch(self, screen, after):
            entered.set()
            assert release.wait(timeout=30.0), "the test never released the prune"
            return real_batch(self, screen, after)

        monkeypatch.setattr(SkillSearchIndex, "prune_metadata_batch", held_batch)
        loader = _loader(tmp_path, opened=opened)
        index = loader._search_index
        done = loader._request_catalog_refresh("")
        try:
            assert done is not None and done.wait(timeout=30.0), "the waiter was never released"
            assert entered.wait(timeout=30.0), "the prune never started"
            # A close during the prune leaves the handle to the prune batch.
            loader.close()
            assert index._conn is not None
        finally:
            release.set()
        wait_until(lambda: index._conn is None, describe=lambda: index._conn)

    def test_a_rebuild_that_reuses_another_loaders_walk_still_prunes(
        self, tmp_path, monkeypatch, opened
    ):
        import shutil

        from kiro_crew.skill_runtime import catalog as catalog_module
        from kiro_crew.skill_runtime import shared_walk

        root = tmp_path / "skills"
        _skill(root, "keep", body="procedure")
        gone = _skill(root, "gone", body="procedure")
        first = _loader(tmp_path, opened=opened)
        first.list_skills()
        first.close()
        shutil.rmtree(gone.parent)
        second = _loader(tmp_path, opened=opened)
        second.list_skills()
        index = second._search_index
        # Hold the metadata row as the reused walk finds it, whatever the earlier
        # builds' own prunes did.
        assert index.store_metadata([(str(gone), "fp", {"name": "gone", "description": "d"})])
        reused: list[bool] = []
        real_claim = shared_walk.claim

        def claim(*args, **kwargs):
            walk, shared = real_claim(*args, **kwargs)
            reused.append(shared is not None)
            return walk, shared

        monkeypatch.setattr(catalog_module.shared_walk, "claim", claim)
        done = second._request_catalog_refresh("")
        assert done is not None and done.wait(timeout=30.0), "the catalog rebuild never finished"
        assert reused == [True], reused
        wait_until(
            lambda: str(gone) not in index.metadata_snapshot(),
            describe=lambda: sorted(index.metadata_snapshot()),
        )

    def test_refused_hardened_read_clears_stale_terms(self, tmp_path, monkeypatch, opened):
        path = tmp_path / "SKILL.md"
        path.write_text("oldterm", encoding="utf-8")
        index = opened(SkillSearchIndex(tmp_path / "index.sqlite3"))
        first = body_fingerprint(path)
        assert first is not None
        assert index.sync([("k", str(path), first)], live_keys=["k"]).deferred == frozenset()
        assert index.body_hits(["k"], ["oldterm"]) == {"k": 1}

        path.write_text("secretterm replacement", encoding="utf-8")
        second = body_fingerprint(path)
        assert second is not None
        reads: list[str] = []

        def refuse(raw, *args, **kwargs):
            reads.append(str(raw))
            return None

        monkeypatch.setattr(skill_search_index_module, "safe_read_file_bytes_nolink", refuse)
        # Handed back for a direct read, NOT silently answered as a body with no
        # terms: the caller's own reader decides whether those bytes are served.
        assert index.sync([("k", str(path), second)], live_keys=["k"]).deferred == frozenset({"k"})
        assert reads == [str(path)]
        assert index.body_hits(["k"], ["oldterm", "secretterm"]) == {}
        # No fingerprint was stored, so the next search retries instead of
        # treating the refusal as a cached answer.
        assert index.sync([("k", str(path), second)], live_keys=["k"]).deferred == frozenset({"k"})

    def test_body_hits_counts_each_term_once(self, tmp_path, opened):
        path = tmp_path / "SKILL.md"
        path.write_text("terraform terraform plan plan plan", encoding="utf-8")
        index = opened(SkillSearchIndex(tmp_path / "index.sqlite3"))
        fingerprint = body_fingerprint(path)
        assert fingerprint is not None
        index.sync([("k", str(path), fingerprint)], live_keys=["k"])
        assert index.body_hits(["k"], ["terraform", "plan"]) == {"k": 2}

    def test_unreadable_database_reports_none(self, tmp_path, opened):
        """A directory where the file belongs makes every method report None."""
        (tmp_path / "index.sqlite3").mkdir()
        index = opened(SkillSearchIndex(tmp_path / "index.sqlite3"))
        assert index.sync([]) is None
        assert index.body_hits(["k"], ["terraform"]) is None

    def test_astral_term_is_found_by_its_prefix(self, tmp_path, opened):
        """A body word continuing with an astral character must still match.

        ``\\uffff`` encodes as ``EF BF BF`` and an astral character starts at
        ``F0``, so a high-sentinel upper bound sorted BELOW the very terms it was
        meant to include and the prefix search returned nothing.
        """
        path = tmp_path / "SKILL.md"
        path.write_text("\U00020000\U00020001 计划", encoding="utf-8")
        index = opened(SkillSearchIndex(tmp_path / "index.sqlite3"))
        fingerprint = body_fingerprint(path)
        assert fingerprint is not None
        index.sync([("k", str(path), fingerprint)], live_keys=["k"])
        assert index.body_hits(["k"], ["\U00020000"]) == {"k": 1}

    def test_prefix_upper_bound_edges(self):
        assert prefix_upper_bound("deploy") == "deploz"
        assert prefix_upper_bound("\U00020000") == "\U00020001"
        # An increment landing in the surrogate block skips past it, because a
        # lone surrogate cannot be encoded for the query parameter.
        assert prefix_upper_bound("\ud7ff") == "\ue000"
        # No representable bound above the maximum code point; the caller then
        # scans from the lower bound alone.
        assert prefix_upper_bound("\U0010ffff") is None
        assert prefix_upper_bound("") is None

    def test_max_code_point_term_still_matches(self, tmp_path, opened):
        """The unbounded branch must still find the term it scans for."""
        path = tmp_path / "SKILL.md"
        path.write_text("terraform", encoding="utf-8")
        index = opened(SkillSearchIndex(tmp_path / "index.sqlite3"))
        fingerprint = body_fingerprint(path)
        assert fingerprint is not None
        index.sync([("k", str(path), fingerprint)], live_keys=["k"])
        assert index.body_hits(["k"], ["\U0010ffff"]) == {}

    def test_index_survives_use_from_another_thread(self, tmp_path, opened):
        """A second thread must not latch the index unusable.

        Searches legitimately arrive on different threads — the dashboard route
        hands the call to a thread pool — and a thread-bound connection raises
        there. Because a raise latches this index off, one such call would drop
        every later search back to reading files for the life of the process.
        """
        path = tmp_path / "SKILL.md"
        path.write_text("terraform plan", encoding="utf-8")
        index = opened(SkillSearchIndex(tmp_path / "index.sqlite3"))
        fingerprint = body_fingerprint(path)
        assert fingerprint is not None
        assert index.sync([("k", str(path), fingerprint)], live_keys=["k"]).deferred == frozenset()

        results: list[dict[str, int] | None] = []

        def worker() -> None:
            results.append(index.body_hits(["k"], ["terraform"]))

        thread = threading.Thread(target=worker)
        thread.start()
        thread.join(timeout=10)
        assert results == [{"k": 1}]
        # Still usable on the original thread afterwards.
        assert index.body_hits(["k"], ["plan"]) == {"k": 1}


class TestFamilyLine:
    def test_groups_label_namespace_and_hyphen_prefix(self):
        groups = _namespace_groups(
            [
                {"key": "kirocrew-dev/babysit"},
                {"key": "kirocrew-dev/kirocrew-prepare-pr"},
                {"key": "web-verify"},
                {"key": "web-browse"},
                {"key": "web-preview"},
                {"key": "artifacts"},
                {"key": "lonely-one"},
            ]
        )
        assert groups == [("web-*", 3), ("kirocrew-dev/", 2)]

    @staticmethod
    def _parse(text: str) -> tuple[set[str], list[tuple[str, int]]]:
        """The keys the entry named, and the (label, count) pairs on its line."""
        named = {
            line[2:].split(":", 1)[0]
            for line in text.splitlines()
            if line.startswith("- ") and ":" in line
        }
        families: list[tuple[str, int]] = []
        for line in text.splitlines():
            if not line.startswith("More families: "):
                continue
            for item in line[len("More families: ") :].split(", "):
                if item.startswith("+"):
                    continue
                label, _, count = item.rpartition(" ")
                families.append((label, int(count.strip("()"))))
        return named, families

    def test_family_counts_are_the_members_the_entry_hides(self, tmp_path, opened):
        """Each count must equal that family's UNNAMED members, not its size.

        The line exists to cover what the entry hides. Counting a member the
        reader can already see spends the budget saying nothing, and on a tight
        budget it crowds out a family that is genuinely unreachable.

        Asserted as an exact mapping rather than as a sum, because WHICH eight of
        twelve equal-usage skills get named follows directory enumeration order.
        A family with a single hidden member is deliberately absent: its siblings
        are named, so the reader already has that word.
        """
        skills_dir = tmp_path / "skills"
        keys = [f"alpha-{n}" for n in range(6)] + [f"beta-{n}" for n in range(6)]
        for key in keys:
            _skill(skills_dir, key, body="body")
        loader = _loader(tmp_path, opened=opened)
        text = loader.get_context(budget=4000, discovery_only=True)

        named, families = self._parse(text)
        assert len(named) == 8
        hidden_per_family = {
            label: len([k for k in keys if k.startswith(label) and k not in named])
            for label in ("alpha-", "beta-")
        }
        expected = {f"{label}*": count for label, count in hidden_per_family.items() if count > 1}
        assert expected, "an entry hiding four skills must name at least one family"
        assert dict(families) == expected

    def test_named_skills_win_a_tight_budget(self, tmp_path, opened):
        """Under pressure the descriptions survive and the family line is dropped.

        A name carries the only text that says what a skill DOES, so it outranks
        the coverage hint rather than competing with it.
        """
        skills_dir = tmp_path / "skills"
        for n in range(12):
            _skill(skills_dir, f"web-{n}", body="body")
        loader = _loader(tmp_path, opened=opened)
        full = loader.get_context(budget=4000, discovery_only=True)
        assert "More families" in full
        tight = loader.get_context(budget=len(full) - 20, discovery_only=True)
        assert "More families" not in tight
        assert tight.count("\n- ") == 8

    def test_no_family_line_when_nothing_is_hidden(self, tmp_path, opened):
        """Eight or fewer skills are all named, so the line would repeat them."""
        skills_dir = tmp_path / "skills"
        for key in ("web-verify", "web-browse"):
            _skill(skills_dir, key, body="body")
        loader = _loader(tmp_path, opened=opened)
        text = loader.get_context(budget=4000, discovery_only=True)
        assert "web-verify" in text
        assert "More families" not in text


class TestDecliningOneBodyDoesNotCostTheCatalog:
    """A body this index will not store must not disable it for every other skill.

    Both reasons it declines -- a body past the size ceiling, and one the hardened
    reader refuses -- resolve the same way: that ONE key is handed back for a direct
    read. Answering for the whole call instead would send an entire catalog to
    reading files on every search, which is the cost this index exists to remove.
    """

    def test_an_oversized_body_defers_only_itself(
        self, tmp_path, monkeypatch, small_ceiling, opened
    ):
        skills = tmp_path / "skills"
        _skill(skills, "small", body="smallneedle")
        big = "x" * (small_ceiling + 1)
        _skill(skills, "huge", body=f"{big} tailneedle")
        loader = _loader(tmp_path, opened=opened)

        # Both stay findable: the small one from the index, the huge one by a read.
        assert [h["key"] for h in loader.search_skills("smallneedle")] == ["small"]
        assert [h["key"] for h in loader.search_skills("tailneedle")] == ["huge"]

        index = opened(SkillSearchIndex(tmp_path / "index.sqlite3"))
        rows = []
        for key in ("small", "huge"):
            body = skills / key / "SKILL.md"
            fingerprint = body_fingerprint(body)
            assert fingerprint is not None
            rows.append((key, str(body), fingerprint))
        assert index.sync(rows, live_keys=["small", "huge"]).deferred == frozenset({"huge"})
        # The small body was still indexed by that very same call.
        assert index.body_hits(["small"], ["smallneedle"]) == {"small": 1}

    def test_only_the_deferred_body_is_read_from_disk(
        self, tmp_path, monkeypatch, small_ceiling, opened
    ):
        """The caller must read the ONE key the index declines, not the catalog.

        This is the whole point of a per-key answer: declining for the whole call
        would send every body back through ``load_skill`` on every search, which is
        the cost this index exists to remove.
        """
        skills = tmp_path / "skills"
        for n in range(5):
            _skill(skills, f"plain-{n}", body=f"plainneedle{n}")
        big = "x" * (small_ceiling + 1)
        _skill(skills, "huge", body=f"{big} tailneedle")
        loader = _loader(tmp_path, opened=opened)
        loader.search_skills("warmup")  # build the index once

        read: list[str] = []
        original = loader.load_selected_skill

        def counting(key, *args, **kwargs):
            read.append(str(key))
            return original(key, *args, **kwargs)

        monkeypatch.setattr(loader, "load_selected_skill", counting)
        assert [h["key"] for h in loader.search_skills("tailneedle")] == ["huge"]
        assert read == ["huge"]

    def test_a_hardlinked_body_is_not_served(self, tmp_path, opened):
        """A declined index read must not fall back to an unsafe direct read."""
        skills = tmp_path / "skills"
        _skill(skills, "ordinary", body="ordinaryneedle")
        outside = tmp_path / "outside.md"
        outside.write_text(
            "---\nname: linked\ndescription: A skill.\n---\nlinkedneedle\n", encoding="utf-8"
        )
        linked = skills / "linked"
        linked.mkdir(parents=True)
        os.link(outside, linked / "SKILL.md")
        assert (linked / "SKILL.md").stat().st_nlink > 1
        loader = _loader(tmp_path, opened=opened)

        assert loader.search_skills("linkedneedle") == []
        assert [h["key"] for h in loader.search_skills("ordinaryneedle")] == ["ordinary"]


class TestTransientLockDoesNotLatch:
    """A busy neighbour must not downgrade the whole process to reading files.

    The module promises the caller reads bodies "this once" when a lock outlives the
    timeout. Latching there would make one contended moment permanent.
    """

    def test_a_busy_database_is_retried(self, tmp_path, monkeypatch, opened):
        """Driven by a REAL contended lock, so the message this matches on is real."""
        db_path = tmp_path / "index.sqlite3"
        path = tmp_path / "SKILL.md"
        path.write_text("alpha term", encoding="utf-8")
        # Patch before construction: the connection takes its timeout at connect.
        monkeypatch.setattr(skill_search_index_module, "_BUSY_TIMEOUT_SECS", 0.05)
        index = opened(SkillSearchIndex(db_path))
        first = body_fingerprint(path)
        assert first is not None
        assert index.sync([("k", str(path), first)], live_keys=["k"]).deferred == frozenset()

        path.write_text("bravo term", encoding="utf-8")
        # Same size and inode, so only the times tell the bodies apart, and two
        # writes inside one filesystem timestamp tick share them: set the mtime.
        before = os.stat(path)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
        second = body_fingerprint(path)
        assert second is not None
        assert second != first

        blocker = skill_search_index_module.sqlite3.connect(str(db_path), timeout=0.05)
        try:
            blocker.execute("BEGIN EXCLUSIVE")
            # The write cannot get the lock within the timeout.
            assert index.sync([("k", str(path), second)], live_keys=["k"]) is None
            # Nor does it keep the write transaction it had opened: every later
            # explicit transaction on the shared connection would fail on it.
            assert index._conn is not None and not index._conn.in_transaction
        finally:
            blocker.rollback()
            blocker.close()

        # Not latched: with the neighbour gone the very next call indexes again.
        assert index.sync([("k", str(path), second)], live_keys=["k"]).deferred == frozenset()
        assert index.body_hits(["k"], ["bravo"]) == {"k": 1}

    def test_a_broken_database_still_latches(self, tmp_path, monkeypatch, opened):
        path = tmp_path / "SKILL.md"
        path.write_text("alpha term", encoding="utf-8")
        index = opened(SkillSearchIndex(tmp_path / "index.sqlite3"))
        fingerprint = body_fingerprint(path)
        assert fingerprint is not None
        assert index.sync([("k", str(path), fingerprint)], live_keys=["k"]).deferred == frozenset()

        class _Broken:
            def execute(self, *args, **kwargs):
                raise skill_search_index_module.sqlite3.DatabaseError("file is not a database")

            def rollback(self):
                pass

        with monkeypatch.context() as mp:
            mp.setattr(index, "_db", lambda: _Broken())
            assert index.body_hits(["k"], ["alpha"]) is None
        # Latched: a corrupt file would raise and log once per search otherwise.
        assert index.body_hits(["k"], ["alpha"]) is None
        assert index.sync([("k", str(path), fingerprint)], live_keys=["k"]) is None


class TestTokenizerChangeInvalidatesTheIndex:
    """Stored terms are the tokenizer's output, so its change must drop them.

    A tokenizer edit that resplits or renormalizes leaves rows a new query can no
    longer match. That is a MISS, not an error: nothing raises, nothing logs, and
    the search quietly answers with fewer skills. Neither the body fingerprint nor
    a hand-maintained schema number can see it.
    """

    def test_signature_follows_the_tokenizer_answer(self, monkeypatch):
        before = skill_search_index_module.tokenizer_signature()
        assert before == skill_search_index_module.tokenizer_signature()

        monkeypatch.setattr(
            skill_search_index_module,
            "recall_terms",
            lambda text: frozenset({"deliberately", "different"}),
        )
        assert skill_search_index_module.tokenizer_signature() != before

    def test_stored_terms_are_dropped_when_the_tokenizer_changes(
        self, tmp_path, monkeypatch, opened
    ):
        db_path = tmp_path / "index.sqlite3"
        path = tmp_path / "SKILL.md"
        path.write_text("alpha term", encoding="utf-8")
        fingerprint = body_fingerprint(path)
        assert fingerprint is not None

        index = opened(SkillSearchIndex(db_path))
        assert index.sync([("k", str(path), fingerprint)], live_keys=["k"]).deferred == frozenset()
        assert index.body_hits(["k"], ["alpha"]) == {"k": 1}

        # A different tokenizer, same file, same fingerprint: a fresh index over
        # the same database must rebuild rather than trust the stored terms.
        real = skill_search_index_module.recall_terms
        monkeypatch.setattr(
            skill_search_index_module,
            "recall_terms",
            lambda text: frozenset({f"z{t}" for t in real(text)}),
        )
        rebuilt = opened(SkillSearchIndex(db_path))
        assert rebuilt.body_hits(["k"], ["alpha"]) == {}
        assert (
            rebuilt.sync([("k", str(path), fingerprint)], live_keys=["k"]).deferred == frozenset()
        )
        assert rebuilt.body_hits(["k"], ["zalpha"]) == {"k": 1}


class TestBothPathsScoreTheSameWay:
    """The index and the direct read must agree on what counts as a body hit.

    They can answer within ONE search -- the index hands individual keys back for a
    direct read -- so a substring scan on one side and token-prefix matching on the
    other would make a skill's rank depend on which side answered for it.
    """

    def test_a_term_inside_a_longer_word_matches_neither_path(
        self, tmp_path, small_ceiling, opened
    ):
        skills = tmp_path / "skills"
        _skill(skills, "indexed", body="scrollback history")
        big = "x" * (small_ceiling + 1)
        # Deferred to a direct read, and carrying the same near-miss word.
        _skill(skills, "deferred", body=f"{big} scrollback history")
        loader = _loader(tmp_path, opened=opened)

        # `rollback` is strictly inside `scrollback`: a near miss on both paths.
        assert loader.search_skills("rollback") == []
        # The whole token still matches on both.
        assert sorted(h["key"] for h in loader.search_skills("scrollback")) == [
            "deferred",
            "indexed",
        ]

    def test_a_prefix_matches_on_both_paths(self, tmp_path, small_ceiling, opened):
        skills = tmp_path / "skills"
        _skill(skills, "indexed", body="deployment runbook")
        big = "x" * (small_ceiling + 1)
        _skill(skills, "deferred", body=f"{big} deployment runbook")
        loader = _loader(tmp_path, opened=opened)

        assert sorted(h["key"] for h in loader.search_skills("deploy")) == [
            "deferred",
            "indexed",
        ]


class TestCoverageAndPersistedMetadata:
    def test_new_loader_dedupes_from_persisted_digest_without_content_reads(
        self, tmp_path, monkeypatch, opened
    ):
        root = tmp_path / "skills"
        first_path = _skill(root, "one/payment", body="payment procedure")
        second_path = _skill(root, "two/payment", body="payment procedure")
        second_path.write_bytes(first_path.read_bytes())
        assert len(_loader(tmp_path, opened=opened).search_skills("payment")) == 1

        warm = _loader(tmp_path, opened=opened)

        def unexpected(*args, **kwargs):
            pytest.fail("persisted metadata and body index should avoid content reads")

        monkeypatch.setattr(warm, "_cached_frontmatter", unexpected)
        monkeypatch.setattr(warm._search_index, "_read_terms", unexpected)
        assert len(warm.search_skills("payment")) == 1

    def test_multiword_body_coverage_beats_single_metadata_word(self, tmp_path, opened):
        root = tmp_path / "skills"
        for n in range(60):
            _skill(root, f"distractor-{n}", description="deploy", body="unrelated")
        _skill(root, "rare-repair", body="zirconium deployment")
        loader = _loader(tmp_path, opened=opened)
        # Complete the bounded incremental refresh before testing the ranking.
        for _ in range(80):
            report = loader.search_skills_report("deploy zirconium")
            if not report.incomplete:
                break
        assert not report.incomplete
        assert report.matches[0]["key"] == "rare-repair"

    def test_new_loader_reuses_metadata_and_body_then_refreshes_a_change(
        self, tmp_path, monkeypatch, opened
    ):
        root = tmp_path / "skills"
        path = _skill(root, "team/repair", description="deployment", body="zirconium")
        first = _loader(tmp_path, opened=opened)
        assert first.search_skills("zirconium")[0]["key"] == "team/repair"
        second = _loader(tmp_path, opened=opened)

        def unexpected(*args, **kwargs):
            pytest.fail("unchanged persistent index should not read skill content")

        with monkeypatch.context() as m:
            m.setattr(second, "_cached_frontmatter", unexpected)
            m.setattr(second._search_index, "_read_terms", unexpected)
            assert second.search_skills("deployment")[0]["key"] == "team/repair"
            assert second.search_skills("zirconium")[0]["key"] == "team/repair"
        path.write_text("---\nname: repair\ndescription: updated\n---\nnewword", encoding="utf-8")
        third = _loader(tmp_path, opened=opened)
        assert third.search_skills("zirconium") == []
        assert third.search_skills("newword")[0]["key"] == "team/repair"

    def test_bounded_refresh_reports_pending_keys_and_eventually_reaches_tail(
        self, tmp_path, opened
    ):
        root = tmp_path / "skills"
        paths = [_skill(root, f"s{n}", body="zirconium") for n in range(4)]
        index = opened(SkillSearchIndex(tmp_path / "bounded.sqlite3"))
        rows = [(p.parent.name, str(p), body_fingerprint(p)) for p in paths]
        bounded = index.sync(rows, budget_seconds=0)
        assert bounded is not None
        assert bounded.deferred == frozenset(p.parent.name for p in paths)
        assert bounded.pending
        assert index.sync(rows) == (frozenset(), frozenset())
        assert len(index.body_hits([r[0] for r in rows], ["zirconium"])) == 4


class TestConcurrentSearchesKeepTheirOwnAnswer:
    """One loader and one index serve every concurrent search in the gateway.

    The dashboard hands each search to a worker thread, so whether an answer may be
    missing matches has to travel with that call's result. Kept on the shared
    object, the flag is whatever the search that finished last wrote.
    """

    _WAIT = 30.0

    def test_a_later_sync_does_not_rewrite_an_earlier_pending_set(self, tmp_path, opened):
        """``sync`` holds the index lock, so two calls never overlap inside it.

        The race was reading the answer back after the lock was released, by
        which time a later call had replaced it. A returned outcome cannot be.
        """
        root = tmp_path / "skills"
        paths = [_skill(root, f"s{n}", body="zirconium") for n in range(3)]
        index = opened(SkillSearchIndex(tmp_path / "shared.sqlite3"))
        rows = [(p.parent.name, str(p), body_fingerprint(p)) for p in paths]
        bounded = index.sync(rows, budget_seconds=0)
        complete = index.sync(rows)
        assert bounded == (frozenset({"s0", "s1", "s2"}),) * 2
        assert complete == (frozenset(), frozenset())
        assert not hasattr(index, "pending_keys")

    def test_an_incomplete_search_is_not_overwritten_by_a_complete_one(
        self, tmp_path, monkeypatch, opened
    ):
        """The incomplete search is held after its sync until the other one finishes."""
        root = tmp_path / "skills"
        for n in range(3):
            _skill(root, f"s{n}", body="zirconium procedure")
        loader = _loader(tmp_path, opened=opened)
        assert len(loader.scoped_skills()) == 3, "the catalog walk did not finish"
        index = loader._search_index
        assert index is not None
        real_sync = index.sync
        synced = threading.Event()
        released = threading.Event()

        def interleaved(rows, **kwargs):
            if threading.current_thread().name == "incomplete-search":
                # No budget: every changed body is left pending, so this search
                # can only honestly answer "may be missing matches".
                outcome = real_sync(rows, **{**kwargs, "budget_seconds": 0})
                synced.set()
                assert released.wait(timeout=self._WAIT), "the complete search never ran"
                return outcome
            return real_sync(rows, **{**kwargs, "budget_seconds": None})

        monkeypatch.setattr(index, "sync", interleaved)
        reports: dict[str, object] = {}

        def search(name: str) -> None:
            reports[name] = loader.search_skills_report("zirconium")

        def complete_search() -> None:
            assert synced.wait(timeout=self._WAIT), "the incomplete search never synced"
            try:
                search("complete")
            finally:
                released.set()

        threads = [
            threading.Thread(target=search, args=("incomplete",), name="incomplete-search"),
            threading.Thread(target=complete_search, name="complete-search"),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=self._WAIT)
            assert not thread.is_alive(), "a search never returned"

        incomplete, complete = reports["incomplete"], reports["complete"]
        assert incomplete.incomplete is True, "a later complete search erased this answer"
        assert complete.incomplete is False
        assert sorted(row["key"] for row in complete.matches) == ["s0", "s1", "s2"]

    def test_pending_bodies_read_directly_do_not_mark_the_answer_incomplete(
        self, tmp_path, monkeypatch, opened
    ):
        """Without index hits every body is read directly, pending ones included."""
        root = tmp_path / "skills"
        for n in range(3):
            _skill(root, f"s{n}", body="zirconium procedure")
        loader = _loader(tmp_path, opened=opened)
        assert len(loader.scoped_skills()) == 3, "the catalog walk did not finish"
        index = loader._search_index
        assert index is not None
        real_sync = index.sync
        monkeypatch.setattr(
            index, "sync", lambda rows, **kwargs: real_sync(rows, **{**kwargs, "budget_seconds": 0})
        )
        monkeypatch.setattr(index, "body_matches", lambda keys, terms: None)
        report = loader.search_skills_report("zirconium")
        assert sorted(row["key"] for row in report.matches) == ["s0", "s1", "s2"]
        assert report.incomplete is False


class TestUnchangedMetadataIsNotReread:
    """``metadata_snapshot`` runs on every ``list_skills`` call, so every chat turn.

    Reading the whole table each time costs one GIL-releasing ``sqlite3`` step per
    indexed skill; an unchanged table must cost none.
    """

    def test_an_unchanged_listing_reads_no_metadata_rows(self, tmp_path, opened):
        root = tmp_path / "skills"
        for n in range(3):
            _skill(root, f"s{n}", body="procedure")
        loader = _loader(tmp_path, opened=opened)
        # The first listing stores the metadata it parsed; the second reads it back.
        assert len(loader.list_skills()) == 3
        assert len(loader.list_skills()) == 3
        db = loader._search_index._db()
        statements: list[str] = []
        db.set_trace_callback(statements.append)
        try:
            assert len(loader.list_skills()) == 3
        finally:
            db.set_trace_callback(None)
        assert not [s for s in statements if "FROM skill_metadata" in s], statements

    def test_every_writer_is_seen_and_results_stay_private(self, tmp_path, opened):
        import sqlite3

        index_path = tmp_path / "index.sqlite3"
        index = opened(SkillSearchIndex(index_path))
        assert index.store_metadata([("a", "fp1", {"name": "one"})])
        first = index.metadata_snapshot()
        assert first == {"a": ("fp1", {"name": "one"})}
        first["a"][1]["name"] = "mutated by a caller"
        assert index.metadata_snapshot()["a"][1] == {"name": "one"}
        # This connection's own write.
        assert index.store_metadata([("b", "fp2", {"name": "two"})])
        assert set(index.metadata_snapshot()) == {"a", "b"}
        # Another connection's write, as another process's would be.
        with closing(sqlite3.connect(index_path)) as other:
            with other:
                other.execute("DELETE FROM skill_metadata WHERE path = 'a'")
        assert set(index.metadata_snapshot()) == {"b"}
