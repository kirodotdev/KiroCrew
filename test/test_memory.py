"""Tests for memory module."""

from __future__ import annotations

import ast
import os
import re
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path
from types import SimpleNamespace

import file_facts
import pytest
import source_corpus
from source_corpus import iter_source_texts

from conftest import make_dir_link, plant_day_link
from kiro_crew.memory import MemoryStore


class TestMemoryStore:
    def test_init_creates_defaults(self, tmp_path):
        store = MemoryStore(workspace=tmp_path)
        store.init()

        prefs = tmp_path / "memory" / "preferences.md"
        projects = tmp_path / "memory" / "projects.md"
        history_dir = tmp_path / "memory" / "history"
        assert prefs.exists()
        assert projects.exists()
        assert history_dir.is_dir()
        assert "Preferences" in prefs.read_text(encoding="utf-8")

    def test_read_returns_empty_when_missing(self, tmp_path):
        store = MemoryStore(workspace=tmp_path)
        assert store.read() == ""

    def test_write_and_read(self, tmp_path):
        store = MemoryStore(workspace=tmp_path)
        store.write("# My Memory\n\nI like lobsters.")
        assert "lobsters" in store.read()

    def test_get_context_empty_for_default(self, tmp_path):
        store = MemoryStore(workspace=tmp_path)
        store.init()
        assert store.get_context() == ""

    def test_get_context_with_content(self, tmp_path):
        store = MemoryStore(workspace=tmp_path)
        store.write_preferences("# User Preferences\n\n- dark mode\n")
        ctx = store.get_context()
        assert "[Memory" in ctx
        assert "dark mode" in ctx
        assert "[End of memory]" in ctx

    def test_init_does_not_overwrite(self, tmp_path):
        store = MemoryStore(workspace=tmp_path)
        store.write_preferences("custom prefs")
        store.init()
        assert "custom prefs" in store.read_preferences()

    def test_preferences(self, tmp_path):
        store = MemoryStore(workspace=tmp_path)
        store.add_preference("dark mode")
        store.add_preference("vim keybindings")
        store.add_preference("dark mode")  # duplicate
        prefs = store.read_preferences()
        assert prefs.count("dark mode") == 1
        assert "vim keybindings" in prefs

    def test_projects(self, tmp_path):
        store = MemoryStore(workspace=tmp_path)
        store.write_projects("Building KiroCrew agent")
        projects = store.read_projects()
        assert "KiroCrew" in projects
        assert "Updated:" in projects

    def test_daily_history(self, tmp_path):
        store = MemoryStore(workspace=tmp_path)
        store.append_history("Discussed cron scheduling")
        store.append_history("Fixed file locking bug")
        history = store.read_recent_history(days=1)
        assert "cron scheduling" in history
        assert "file locking" in history


class TestRecentHistoryCache:
    """read_recent_history TTL cache (per-message hot path)."""

    def test_repeated_reads_hit_cache(self, tmp_path, monkeypatch):
        """A second read within the TTL must not re-walk the history files."""
        store = MemoryStore(workspace=tmp_path)
        store.append_history("Discussed cron scheduling")

        calls = {"n": 0}
        orig = store._read_recent_history_uncached

        def _counting(days, today):
            calls["n"] += 1
            return orig(days, today)

        monkeypatch.setattr(store, "_read_recent_history_uncached", _counting)
        first = store.read_recent_history(days=1)
        for _ in range(4):
            store.read_recent_history(days=1)
        assert "cron scheduling" in first
        assert calls["n"] == 1  # only the first read walked the files

    def test_append_invalidates_cache(self, tmp_path):
        """A new entry must be visible on the next read despite the cache."""
        store = MemoryStore(workspace=tmp_path)
        store.append_history("first entry")
        assert "first entry" in store.read_recent_history(days=1)
        store.append_history("second entry")
        result = store.read_recent_history(days=1)
        assert "second entry" in result

    def test_distinct_days_arg_not_conflated(self, tmp_path):
        """Different ``days`` arguments must not serve each other's cached value."""
        store = MemoryStore(workspace=tmp_path)
        store.append_history("today entry")
        # days=0 short-circuits to "" before the cache; days=1 returns content.
        assert store.read_recent_history(days=0) == ""
        assert "today entry" in store.read_recent_history(days=1)

    def test_dashboard_replacement_invalidates_cache(self, tmp_path):
        store = MemoryStore(workspace=tmp_path)
        store.append_history("before replacement")
        baseline = store.read_recent_history(days=14)

        assert store.write_today_history(
            "# replacement", expected_baseline=baseline, validate_current=lambda _content: None
        )

        assert store.read_recent_history(days=14) == "# replacement"

    def test_dashboard_replacement_refuses_a_concurrent_append(self, tmp_path):
        store = MemoryStore(workspace=tmp_path)
        store.append_history("before replacement")
        stale = store.read_recent_history(days=14)
        store.append_history("concurrent consolidation")
        current = store.read_recent_history(days=14)

        assert not store.write_today_history(
            "# stale replacement", expected_baseline=stale, validate_current=lambda _content: None
        )

        assert store.read_recent_history(days=14) == current
        assert "concurrent consolidation" in current

    def test_source_citations_in_context(self, tmp_path):
        store = MemoryStore(workspace=tmp_path)
        store.write_preferences("# User Preferences\n\n- likes lobsters\n")
        ctx = store.get_context()
        assert "_[source:" in ctx
        assert "preferences.md" in ctx

    def test_fts_search(self, tmp_path):
        store = MemoryStore(workspace=tmp_path)
        store.init()
        store.write_preferences("# Preferences\n\n- loves Python programming\n")
        store.append_history("Deployed the cron scheduler to production")
        store.rebuild_index()
        results = store.search("Python")
        assert len(results) >= 1
        assert "Python" in results[0]["snippet"] or "python" in results[0]["snippet"].lower()

    def test_fts_search_empty(self, tmp_path):
        store = MemoryStore(workspace=tmp_path)
        store.init()
        store.rebuild_index()
        results = store.search("nonexistent_term_xyz")
        assert results == []

    def test_search_finds_line_added_to_file_on_disk(self, tmp_path):
        """A line written straight into preferences.md on disk is found.

        The store only updates the FTS index from its own writers, so an edit made
        directly to the file (an editor, a sync tool, another process) bypasses the
        index. search() reconciles the on-disk markdown before reading the index,
        so the new line is found the same as one saved through the store.
        """
        store = MemoryStore(workspace=tmp_path)
        store.init()
        store.write_preferences("# Preferences\n\n- Likes tea\n")
        store.rebuild_index()
        assert store.search("quokkablossom") == []
        # Append directly on disk, NOT through the store -- index is untouched.
        prefs = tmp_path / "memory" / "preferences.md"
        with prefs.open("a", encoding="utf-8") as f:
            f.write("- Second p119 snack: quokkablossom tea\n")
        results = store.search("quokkablossom")
        assert len(results) >= 1
        assert "quokkablossom" in results[0]["snippet"].lower()

    def test_search_finds_history_file_edited_on_disk(self, tmp_path):
        """An out-of-band edit to a history file is reconciled too."""
        store = MemoryStore(workspace=tmp_path)
        store.init()
        store.append_history("first entry")
        store.rebuild_index()
        assert store.search("quokkablossom") == []
        history_files = sorted((tmp_path / "memory" / "history").glob("*.md"))
        assert history_files
        with history_files[0].open("a", encoding="utf-8") as f:
            f.write("\nlater: quokkablossom sighting\n")
        results = store.search("quokkablossom")
        assert len(results) >= 1
        assert "quokkablossom" in results[0]["snippet"].lower()

    def test_search_does_not_thrash_on_crlf_vs_lf(self, tmp_path):
        """A CRLF file matching the LF index is not re-flagged on every search.

        The index stores LF content, while the size-capped reader keeps a file's
        CRLF bytes. Comparing them raw marks every file drifted on every search,
        so the drift scan folds both to one newline shape first. A file that is
        unchanged apart from its line endings must therefore leave the stale set
        empty.
        """
        store = MemoryStore(workspace=tmp_path)
        store.init()
        history_dir = tmp_path / "memory" / "history"
        crlf_file = history_dir / "2099-02-02.md"
        # Write CRLF bytes directly; rebuild_index reads with universal newlines
        # and stores the LF form, so disk is CRLF and the index row is LF.
        crlf_file.write_bytes(b"- note: zebracrossing habits\r\n")
        store.rebuild_index()
        # The drift scan itself must not flag the file: comparing raw CRLF to the
        # LF row would mark it stale every search (the catch-up then redraws it,
        # so the thrash is invisible after search() returns -- assert on the scan).
        store._mark_ondisk_drift_stale()
        assert str(crlf_file) not in store._index_stale, (
            "a CRLF file matching the LF index was wrongly marked stale: " f"{store._index_stale}"
        )

    def test_search_skips_oversized_ondisk_history_file(self, tmp_path):
        """Reconciliation reads through the size cap, so a huge file is skipped.

        The history dir is agent-writable; reading a planted oversized file whole
        into memory on every search could exhaust memory and let the OS kill the
        gateway. The drift scan and catch-up use the size-capped reader, so a
        file over the read cap is refused and never read whole or indexed, and
        the search still returns normally. A sparse file is used so the test
        costs no real disk; the uncapped reader would still read it whole.
        """
        store = MemoryStore(workspace=tmp_path)
        store.init()
        store.rebuild_index()
        history_dir = tmp_path / "memory" / "history"
        oversized = history_dir / "2099-01-01.md"
        # Just over the 50 MiB read cap, written sparsely: the token lives at the
        # start, then a hole makes the file exceed the cap without using disk.
        over_cap = 50 * 1024 * 1024 + 1024
        with oversized.open("wb") as f:
            f.write(b"quokkablossom\n")
            f.truncate(over_cap)
        # Search must not read the oversized file whole or index its content;
        # the planted token is therefore not found and the search returns.
        results = store.search("quokkablossom")
        assert results == []

    def test_rebuild_index(self, tmp_path):
        store = MemoryStore(workspace=tmp_path)
        store.init()
        store.append_history("entry one")
        store.append_history("entry two")
        count = store.rebuild_index()
        # preferences + projects + at least 1 history file
        assert count >= 3

    def test_rebuild_index_reports_zero_when_the_index_cannot_open(self, tmp_path):
        """A failed rebuild must not report every source file as indexed."""
        unopenable = tmp_path / "index-is-a-directory"
        unopenable.mkdir()
        store = MemoryStore(workspace=tmp_path, index_db=unopenable)
        store.init()
        store.append_history("entry one")
        count = store.rebuild_index()
        assert store.index_row_count() is None
        assert count == 0, f"rebuild_index reported {count} files indexed, none were"

    def test_write_projects_no_double_header(self, tmp_path):
        """write_projects does not double-wrap the header."""
        store = MemoryStore(workspace=tmp_path)
        store.write_projects("# Active Projects\n\nKiroCrew agent")
        content = store.read_projects()
        assert content.count("# Active Projects") == 1

    def test_write_indexes_projects(self, tmp_path):
        """Legacy write() updates the FTS index."""
        store = MemoryStore(workspace=tmp_path)
        store.init()
        store.write("# Memory\n\nlobster facts")
        store.rebuild_index()
        results = store.search("lobster")
        assert len(results) >= 1

    def test_get_context_with_history_only(self, tmp_path):
        """Context should include history even if prefs/projects are default."""
        store = MemoryStore(workspace=tmp_path)
        store.init()
        store.append_history("Deployed cron scheduler")
        ctx = store.get_context()
        assert "cron scheduler" in ctx

    def test_append_history_creates_date_file(self, tmp_path):
        store = MemoryStore(workspace=tmp_path)
        store.append_history("test entry")
        from datetime import date

        today = date.today().isoformat()
        history_file = tmp_path / "memory" / "history" / f"{today}.md"
        assert history_file.exists()
        assert "test entry" in history_file.read_text(encoding="utf-8")

    def test_read_recent_history_respects_days(self, tmp_path):
        """Only returns history within the requested day range."""
        store = MemoryStore(workspace=tmp_path)
        store.append_history("today entry")
        # read_recent_history(days=0) should return nothing
        assert store.read_recent_history(days=0) == ""

    def test_fts_self_healing(self, tmp_path):
        """Corrupted DB should be auto-deleted and rebuilt."""
        store = MemoryStore(workspace=tmp_path)
        store.init()
        store.write_preferences("# Prefs\n\n- likes Python\n")
        store.rebuild_index()
        # Corrupt the DB
        db_path = tmp_path / "memory_index.db"
        if db_path.exists():
            db_path.write_bytes(b"corrupted data")
        # Should self-heal
        count = store.rebuild_index()
        assert count >= 1

    def test_add_preference_empty_string(self, tmp_path):
        store = MemoryStore(workspace=tmp_path)
        store.add_preference("")
        prefs = store.read_preferences()
        # Empty pref should not add a blank bullet
        assert "\n- \n" not in prefs


class TestActiveProjectsHeader:
    """One normalizer owns the "Active Projects" header contract.

    ``MemoryStore``'s plain and validated writes and the dashboard handler all use it,
    so the write paths cannot disagree about the header.
    """

    def test_content_without_the_header_gains_one(self):
        from kiro_crew.memory import normalize_projects_document

        out = normalize_projects_document("just some notes", today="2026-09-15")
        assert out.startswith("# Active Projects\n\n_Updated: 2026-09-15_\n\n")
        assert out.endswith("just some notes\n")

    def test_content_with_the_header_is_not_wrapped_again(self):
        from kiro_crew.memory import normalize_projects_document

        out = normalize_projects_document("# Active Projects\n\nnotes", today="2026-09-15")
        assert out.count("# Active Projects") == 1
        assert out == "# Active Projects\n\nnotes\n"

    def test_the_two_branches_trim_asymmetrically(self):
        """Preserved, not tidied: only the already-headed branch strips.

        A headed document is written as ``content.strip()``; an unheaded one is wrapped
        RAW, so its outer whitespace survives. Trimming both would change behaviour.
        """
        from kiro_crew.memory import normalize_projects_document

        assert (
            normalize_projects_document("# Active Projects\n\nnotes  ", today="2026-09-15")
            == "# Active Projects\n\nnotes\n"
        )
        assert (
            normalize_projects_document("  notes  ", today="2026-09-15")
            == "# Active Projects\n\n_Updated: 2026-09-15_\n\n  notes  \n"
        )

    def test_the_injected_date_is_the_caller_s(self):
        """The date is a parameter so the two writes can share one clock read."""
        from kiro_crew.memory import normalize_projects_document

        out = normalize_projects_document("notes", today="1999-01-02")
        assert "_Updated: 1999-01-02_" in out

    def test_both_store_paths_agree_on_the_document(self, tmp_path):
        """The validated and unvalidated writes must produce the same bytes."""
        store = MemoryStore(workspace=tmp_path)
        store.write_projects("notes from the plain write")
        plain = store.read_projects()

        assert plain.count("# Active Projects") == 1
        assert "# Active Projects\n\n_Updated: " in plain
        assert plain.endswith("notes from the plain write\n")


class TestRecallSearchFallback:
    def test_default_search_still_requires_every_literal_term(self, tmp_path):
        store = MemoryStore(workspace=tmp_path)
        store.write_projects("# Active Projects\nNotebookquartz migration")
        question = "What do we know about Notebookquartz?"
        assert store.search(question) == []
        rows = store.search(question, match_any=True)
        assert len(rows) == 1
        assert "Notebookquartz" in rows[0]["snippet"]

    def test_or_fallback_quotes_operators_and_preserves_limit(self, tmp_path):
        store = MemoryStore(workspace=tmp_path)
        store.write_projects("# Active Projects\nNotebookquartz project")
        store.write_preferences("Notebookquartz preference")
        store.append_history("Notebookquartz milestone")
        assert len(store.search("Notebookquartz", limit=1, match_any=True)) == 1
        # These are words, not executable FTS operators or a wildcard query.
        assert store.search('" OR NOT NEAR *', match_any=True) == []
        assert store.search("   ", match_any=True) == []
        assert store.search("nonexistentquartz", match_any=True) == []

    def test_question_fallback_does_not_match_indexed_paths(self, tmp_path):
        store = MemoryStore(workspace=tmp_path / "pathonlyquartz")
        store.write_projects("# Active Projects\nActual notebook content")
        assert store.search("pathonlyquartz")
        assert store.search("pathonlyquartz", match_any=True) == []

    def test_natural_question_reaches_an_old_decision_sharing_two_terms(self, tmp_path):
        """A natural question reaches an older day's line through two shared terms.

        The question carries far more terms than that line shares, so majority coverage
        alone loses it. A document sharing a single word is still not admitted.
        """
        store = MemoryStore(workspace=tmp_path)
        store.write_projects("# Active Projects\nQuartzscope dashboard colors")
        old_day = store._history_dir / "2026-01-05.md"
        store._history_dir.mkdir(parents=True, exist_ok=True)
        old_day.write_text(
            "# 2026-01-05\nChose Terraform over CDK for the Quartzscope infra "
            "after the cost review (OLDCHOICE)\n",
            encoding="utf-8",
        )
        store.rebuild_index()
        question = "Why did we pick Terraform for Quartzscope? Infrastructure decision rationale"
        rows = store.search(question, match_any=True)
        assert [row["path"] for row in rows] == [str(old_day)]
        assert "OLDCHOICE" in rows[0]["snippet"]
        assert 0 < rows[0]["relevance"] <= 0.5
        # Majority matches still win outright when one exists.
        store.append_history("Terraform Quartzscope infrastructure decision rationale recorded")
        rows = store.search(question, match_any=True)
        assert len(rows) == 1 and "rationale recorded" in rows[0]["snippet"]


class TestNonUtf8Tolerance:
    """A stray non-UTF-8 byte in a memory file must not raise the reader.

    The PURE readers (``read_recent_history``, ``rebuild_index``) skip the file. The
    read-modify-write readers (``read_preferences``, ``read_projects``,
    ``append_history``) keep a strict decode, so a whole-file rewrite never round-trips
    the bytes lossily.
    """

    # An invalid UTF-8 lead byte (0xff never appears in valid UTF-8).
    BAD = b"# Prefs\n\n- good line \xff bad byte\n"

    def test_read_preferences_strict_leaves_corrupt_file_intact(self, tmp_path):
        """read_preferences feeds RMW callers, so it decodes strictly."""
        import pytest

        store = MemoryStore(workspace=tmp_path)
        store.init()
        store._preferences_file.write_bytes(self.BAD)
        with pytest.raises(UnicodeDecodeError):
            store.read_preferences()
        assert store._preferences_file.read_bytes() == self.BAD

    def test_read_projects_strict_leaves_corrupt_file_intact(self, tmp_path):
        """read_projects feeds RMW callers, so it decodes strictly."""
        import pytest

        store = MemoryStore(workspace=tmp_path)
        store.init()
        store._projects_file.write_bytes(self.BAD)
        with pytest.raises(UnicodeDecodeError):
            store.read_projects()
        assert store._projects_file.read_bytes() == self.BAD

    def test_read_recent_history_skips_corrupt_day(self, tmp_path):
        """A corrupt day file is skipped; a clean day still reads."""
        store = MemoryStore(workspace=tmp_path)
        store.append_history("CLEAN_ENTRY")
        from datetime import date, timedelta

        corrupt_day = (date.today() - timedelta(days=1)).isoformat()
        (store._history_dir / f"{corrupt_day}.md").write_bytes(b"# old \xff bad\n")
        out = store.read_recent_history(days=2)  # must not raise
        assert "CLEAN_ENTRY" in out

    def test_rebuild_index_skips_corrupt_file(self, tmp_path):
        """A corrupt history file is skipped; rebuild still succeeds.

        Trade-off: the corrupt file is left out of the FTS index until it is
        repaired. rebuild_index uses a single read with no reopen.
        """
        store = MemoryStore(workspace=tmp_path)
        store.init()
        store.append_history("CLEAN_ENTRY")
        from datetime import date, timedelta

        corrupt_day = (date.today() - timedelta(days=1)).isoformat()
        (store._history_dir / f"{corrupt_day}.md").write_bytes(b"# old \xff bad\n")
        count = store.rebuild_index()  # must not raise
        assert count >= 1
        # The clean entry is still indexed and searchable.
        assert store.search("CLEAN_ENTRY")

    @staticmethod
    def _list_unencodable_name(store, monkeypatch, *, first: bool, name="notes-caf\udce9.md"):
        """Make the history listing carry one lone-surrogate name, readable as on Linux.

        A real non-UTF-8 name cannot be created on APFS or Windows, so the listing
        and the two reads are substituted; everything after them is the real code.
        """
        bad = store._history_dir / name
        files = store._files
        glob, read_text, read_entry = files.glob, files.read_text, files.read_entry

        def listing(directory, pattern):
            real = glob(directory, pattern)
            return [bad, *real] if first else [*real, bad]

        monkeypatch.setattr(files, "glob", listing)
        monkeypatch.setattr(
            files, "read_text", lambda p: "BADNAME_ENTRY" if p == bad else read_text(p)
        )
        monkeypatch.setattr(
            files,
            "read_entry",
            lambda p, **kw: (
                SimpleNamespace(content="BADNAME_ENTRY") if p == bad else read_entry(p, **kw)
            ),
        )

    def test_rebuild_index_skips_unencodable_name(self, tmp_path, monkeypatch, caplog):
        """One history file whose name is not UTF-8 is skipped, not the whole rebuild."""
        store = MemoryStore(workspace=tmp_path)
        store.init()
        store.append_history("CLEAN_ENTRY")
        with monkeypatch.context() as patch, caplog.at_level("WARNING", logger="kiro_crew.memory"):
            self._list_unencodable_name(store, patch, first=False)
            count = store.rebuild_index()
        assert count >= 1
        assert store.index_row_count() == count
        assert store.search("CLEAN_ENTRY")
        assert store.search("BADNAME_ENTRY") == []
        # The name is logged escaped: a raw surrogate breaks the log handler.
        assert "notes-caf\\udce9.md" in caplog.text
        assert "\udce9" not in caplog.text

    def test_unencodable_name_cannot_forge_a_log_line(self, tmp_path, monkeypatch, caplog):
        """A name with a surrogate AND a newline logs as one escaped line.

        The directory is agent-writable, so a hand-made name must not start a
        second record in the gateway log.
        """
        store = MemoryStore(workspace=tmp_path)
        store.init()
        store.append_history("CLEAN_ENTRY")
        name = "notes-caf\udce9\nERROR forged line.md"
        with monkeypatch.context() as patch, caplog.at_level("WARNING", logger="kiro_crew.memory"):
            self._list_unencodable_name(store, patch, first=False, name=name)
            assert store.rebuild_index() >= 1
        skipped = [
            r.getMessage()
            for r in caplog.records
            if r.name == "kiro_crew.memory" and "forged line.md" in r.getMessage()
        ]
        assert len(skipped) == 1
        assert "non-UTF-8 name" in skipped[0]
        assert "\n" not in skipped[0]
        assert "\udce9" not in skipped[0]
        assert "\\udce9" in skipped[0]
        assert "\\nERROR forged line.md" in skipped[0]

    def test_drift_scan_survives_unencodable_name(self, tmp_path, monkeypatch):
        """An out-of-band edit listed after a non-UTF-8 name is still found by search."""
        store = MemoryStore(workspace=tmp_path)
        store.init()
        store.append_history("CLEAN_ENTRY")
        assert store.rebuild_index() >= 1
        day = next(store._history_dir.glob("*.md"))
        day.write_text(day.read_text(encoding="utf-8") + "\nEDITED_OOB\n", encoding="utf-8")
        self._list_unencodable_name(store, monkeypatch, first=True)
        assert store.search("EDITED_OOB")

    @pytest.mark.skipif(
        sys.platform == "win32", reason="Windows file names are UTF-16, not raw bytes"
    )
    def test_rebuild_index_skips_non_utf8_name_on_disk(self, tmp_path):
        """The same, with a real file named ``notes-caf<0xe9>.md`` where the OS allows it."""
        store = MemoryStore(workspace=tmp_path)
        store.init()
        store.append_history("CLEAN_ENTRY")
        try:
            with open(os.fsencode(store._history_dir) + b"/notes-caf\xe9.md", "wb") as fh:
                fh.write(b"BADNAME_ENTRY\n")
        except OSError:
            pytest.skip("this file system refuses non-UTF-8 file names (APFS)")
        assert store.rebuild_index() >= 1
        assert store.search("CLEAN_ENTRY")
        assert store.search("BADNAME_ENTRY") == []

    def test_append_history_does_not_rewrite_corrupt_file_lossily(self, tmp_path):
        """A corrupt today-file must not be rewritten from a lossy decode.

        append_history is read-modify-write: a lossy read here would persist
        U+FFFD over the original bytes. It keeps a strict decode, so an
        undecodable today-file raises and is left intact and recoverable.
        """
        import pytest

        store = MemoryStore(workspace=tmp_path)
        store.append_history("first entry")
        from datetime import date

        day = store._history_dir / f"{date.today().isoformat()}.md"
        corrupt = day.read_bytes() + b"\ncorrupt \xff marker\n"
        day.write_bytes(corrupt)
        with pytest.raises(UnicodeDecodeError):
            store.append_history("second entry")
        assert day.read_bytes() == corrupt

    def test_get_context_survives_corrupt_preferences(self, tmp_path):
        """The every-turn context build must not raise on a bad preferences byte."""
        store = MemoryStore(workspace=tmp_path)
        store.init()
        store.append_history("CLEAN_ENTRY")
        store._preferences_file.write_bytes(self.BAD)
        # Startup path (include_activity=False) reads preferences only; must not raise.
        store.get_context(include_activity=False)
        # Full path reads preferences + projects + history; skips the corrupt
        # preferences section but still surfaces clean history.
        out = store.get_context(include_activity=True)
        assert "CLEAN_ENTRY" in out

    def test_activity_index_survives_corrupt_projects(self, tmp_path):
        """activity_index reads projects strictly-consumed; must not raise on a bad byte."""
        store = MemoryStore(workspace=tmp_path)
        store.init()
        store.append_history("CLEAN_ENTRY")
        store._projects_file.write_bytes(b"# Active Projects\n\n- proj \xff bad\n")
        out = store.activity_index()  # must not raise
        assert "CLEAN_ENTRY" in out
        assert "proj" not in out  # the corrupt projects section is skipped
        assert "good line" not in out  # the corrupt preferences file is skipped


def _index_titles(index: str) -> list[str]:
    """The title of every ``- <label>: <title>`` slot, in index order."""
    return [line.split(": ", 1)[1] for line in index.splitlines() if line.startswith("- ")]


class TestActivityIndexHistoryStamps:
    """History slots name entries, never the writer's day header or time stamp."""

    # The real writer's %Z under an abbreviation, a mixed-case one ("ChST"), a
    # numeric offset ("+14") and a half-hour zone.
    @pytest.mark.parametrize(
        "zone", ["UTC", "Pacific/Guam", "Pacific/Kiritimati", "America/St_Johns"]
    )
    def test_appended_entries_are_the_only_history_slots(self, tmp_path, local_tz, zone):
        local_tz(zone)
        store = MemoryStore(workspace=tmp_path)
        store.init()
        for name in ("Alphaquartz", "Betaquartz", "Gammaquartz"):
            store.append_history(f"{name} entry")
        assert _index_titles(store.activity_index()) == [
            "Gammaquartz entry",
            "Betaquartz entry",
            "Alphaquartz entry",
        ]

    # Stamp tails written under other configurations: an empty %Z and English
    # Windows names, including the "UTC-11" style ones that do not end in "Time".
    @pytest.mark.parametrize(
        "zone_name",
        ["", "Pacific Standard Time", "W. Europe Standard Time", "UTC-11", "UTC+13"],
    )
    def test_stamp_tails_are_not_slots_but_titled_headings_are(self, tmp_path, zone_name):
        store = MemoryStore(workspace=tmp_path)
        store.init()
        day = store._today_history_file()
        day.write_text(
            f"# {day.stem}\n\n#### 21:43 {zone_name}\nDeltaquartz entry\n"
            "\n#### 10:00 deploy chat\nAgreed to review the checklist.\n",
            encoding="utf-8",
        )
        assert _index_titles(store.activity_index()) == [
            "Agreed to review the checklist.",
            "#### 10:00 deploy chat",
            "Deltaquartz entry",
        ]

    # Localized Windows zone names, which %Z prints from the host's time.tzname.
    @pytest.mark.parametrize(
        "host_zones",
        [
            ("Mitteleuropäische Zeit", "Mitteleuropäische Sommerzeit"),
            ("RTZ 2 (зима)", "RTZ 2 (лето)"),
            ("中国标准时间", "中国夏令时"),
            ("東京 (標準時)", "東京 (夏時間)"),
        ],
        ids=["german", "russian", "chinese", "japanese"],
    )
    def test_host_zone_name_stamps_are_not_slots(self, tmp_path, monkeypatch, host_zones):
        # Rebinds the recognizer module's own `time` name, so nothing else in the
        # worker sees the fake zones.
        monkeypatch.setattr(
            "kiro_crew.memory_history_stamps.time", SimpleNamespace(tzname=host_zones)
        )
        store = MemoryStore(workspace=tmp_path)
        store.init()
        day = store._today_history_file()
        standard, daylight = host_zones
        day.write_text(
            f"# {day.stem}\n\n#### 09:15 {standard}\nEpsilonquartz entry\n"
            f"\n#### 21:43 {daylight}\nZetaquartz entry\n"
            "\n#### 10:00 deploy chat\nAgreed to review the checklist.\n",
            encoding="utf-8",
        )
        assert _index_titles(store.activity_index()) == [
            "Agreed to review the checklist.",
            "#### 10:00 deploy chat",
            "Zetaquartz entry",
            "Epsilonquartz entry",
        ]


class TestUnreadableActivityTolerance:
    def test_activity_context_skips_unreadable_history(self, tmp_path):
        """An unreadable history day costs that one day, not the whole window."""
        from datetime import date, timedelta

        store = MemoryStore(workspace=tmp_path)
        store.init()
        store.write_preferences("# User Preferences\n\n- PREF_SENTINEL\n")
        store.write_projects("PROJECT_SENTINEL")
        store.append_history("VALID_HISTORY_SENTINEL")
        unreadable_day = (date.today() - timedelta(days=1)).isoformat()
        (store._history_dir / f"{unreadable_day}.md").mkdir()

        history = store.read_recent_history(days=14)
        assert "VALID_HISTORY_SENTINEL" in history
        assert unreadable_day not in history

        activity = store.get_activity_context()
        context = store.get_context(include_activity=True)
        assert "PROJECT_SENTINEL" in activity
        assert "PREF_SENTINEL" in context
        assert "PROJECT_SENTINEL" in context
        assert "## Recent History" in activity
        assert "## Recent History" in context
        assert "VALID_HISTORY_SENTINEL" in activity
        assert "VALID_HISTORY_SENTINEL" in context

    def test_activity_context_skips_history_when_whole_window_is_unreadable(
        self, tmp_path, monkeypatch
    ):
        """A failure not tied to one day file drops only the history section."""
        import pytest

        store = MemoryStore(workspace=tmp_path)
        store.init()
        store.write_preferences("# User Preferences\n\n- PREF_SENTINEL\n")
        store.write_projects("PROJECT_SENTINEL")
        store.append_history("VALID_HISTORY_SENTINEL")

        def _unreadable(*args, **kwargs):
            raise PermissionError("history directory is unreadable")

        monkeypatch.setattr(store, "_read_recent_history_uncached", _unreadable)

        with pytest.raises(OSError):
            store.read_recent_history(days=14)

        activity = store.get_activity_context()
        context = store.get_context(include_activity=True)
        assert "PROJECT_SENTINEL" in activity
        assert "PREF_SENTINEL" in context
        assert "PROJECT_SENTINEL" in context
        assert "## Recent History" not in activity
        assert "## Recent History" not in context
        assert "VALID_HISTORY_SENTINEL" not in context

    def test_context_skips_unreadable_projects(self, tmp_path):
        """An unreadable projects file does not suppress preferences or history."""
        import pytest

        store = MemoryStore(workspace=tmp_path)
        store.init()
        store.write_preferences("# User Preferences\n\n- PREF_SENTINEL\n")
        store.append_history("HISTORY_SENTINEL")
        store._projects_file.unlink()
        store._projects_file.mkdir()

        with pytest.raises(OSError):
            store.read_projects()

        activity = store.get_activity_context()
        context = store.get_context(include_activity=True)
        assert "HISTORY_SENTINEL" in activity
        assert "PREF_SENTINEL" in context
        assert "HISTORY_SENTINEL" in context
        assert "## Active Projects" not in activity
        assert "## Active Projects" not in context

    def test_activity_context_skips_linked_history_day(self, tmp_path):
        """A linked history day cannot inject its target into memory context."""
        from datetime import date, timedelta

        store = MemoryStore(workspace=tmp_path)
        store.init()
        outside = tmp_path / "outside"
        outside.mkdir()
        secret = outside / "secret.txt"
        secret.write_text("SECRET_SENTINEL", encoding="utf-8")
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        plant_day_link(store._history_dir / f"{yesterday}.md", secret)
        store.append_history("VALID_HISTORY_SENTINEL")

        history = store.read_recent_history(days=14)
        assert "SECRET_SENTINEL" not in history
        assert "VALID_HISTORY_SENTINEL" in history

        activity = store.get_activity_context()
        context = store.get_context(include_activity=True)
        assert "SECRET_SENTINEL" not in activity
        assert "SECRET_SENTINEL" not in context
        assert "VALID_HISTORY_SENTINEL" in activity
        assert "VALID_HISTORY_SENTINEL" in context

    def test_crlf_history_day_reads_with_universal_newlines(self, tmp_path):
        """A day file with ``\\r\\n`` endings reads exactly as a text-mode read does."""
        from datetime import date, timedelta

        store = MemoryStore(workspace=tmp_path)
        store.init()
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        (store._history_dir / f"{yesterday}.md").write_bytes(
            b"# day\r\n\r\n#### 10:00 UTC\r\nCRLF_SENTINEL\r\n"
        )

        history = store.read_recent_history(days=14)
        assert "CRLF_SENTINEL" in history
        assert "\r" not in history
        assert "# day\n\n#### 10:00 UTC\nCRLF_SENTINEL" in history

    def test_activity_context_skips_linked_projects_file(self, tmp_path):
        """A link planted at ``projects.md`` cannot put its target into the context."""
        store = MemoryStore(workspace=tmp_path)
        store.init()
        store.write_preferences("# User Preferences\n\n- PREF_SENTINEL\n")
        store.append_history("VALID_HISTORY_SENTINEL")
        outside = tmp_path / "outside"
        outside.mkdir()
        secret = outside / "secret.txt"
        secret.write_text("SECRET_SENTINEL", encoding="utf-8")
        store._projects_file.unlink()
        plant_day_link(store._projects_file, secret)

        activity = store.get_activity_context()
        context = store.get_context(include_activity=True)
        assert "SECRET_SENTINEL" not in activity
        assert "SECRET_SENTINEL" not in context
        assert "## Active Projects" not in activity
        assert "PREF_SENTINEL" in context
        assert "VALID_HISTORY_SENTINEL" in activity
        assert "VALID_HISTORY_SENTINEL" in context

    def test_crlf_projects_file_reads_with_universal_newlines(self, tmp_path):
        """A ``\\r\\n`` projects file renders its section without a carriage return."""
        store = MemoryStore(workspace=tmp_path)
        store.init()
        store._projects_file.write_bytes(b"# Active Projects\r\n\r\n- CRLF_PROJECT_SENTINEL\r\n")

        activity = store.get_activity_context()
        assert "## Active Projects" in activity
        assert "CRLF_PROJECT_SENTINEL" in activity
        assert "\r" not in activity


#: The boundary every history decay description opens with. A copy is found where it
#: stands once whitespace runs fold to one space, so a copy's value holds each word whole.
_DECAY_OPENING = "14 full days"
_DECAY_WORDS = _DECAY_OPENING.split()


def _decay_copies(text: str, length: int) -> list[str]:
    """The *length* characters from each decay opening in *text*, whitespace runs folded."""
    if not all(word in text for word in _DECAY_WORDS):
        return []  # folding moves no word, so each one would stand in *text*
    normalized = re.sub(r"\s+", " ", text)
    copies = []
    start = 0
    while (index := normalized.find(_DECAY_OPENING, start)) >= 0:
        copies.append(normalized[index : index + length])
        start = index + len(_DECAY_OPENING)
    return copies


@file_facts.per_text
def _decay_copies_in_constants(source: str, length: int) -> list[str]:
    return [
        copy
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        for copy in _decay_copies(node.value, length)
    ]


def _source_decay_copies(
    sources: Iterable[tuple[Path, str]], length: int
) -> Iterator[tuple[Path, str]]:
    """``(path, copy)`` for each decay copy in a ``str`` constant of the *sources* modules.

    *sources* are ``(path, text)`` pairs, and every module is asked. A copy is a ``str``
    value, which an escape, a backslash-newline or adjacent literals can spell without
    the module's text holding its words, so no text filter can narrow this scan.
    """
    for path, text in sources:
        for copy in _decay_copies_in_constants(text, length):
            yield path, copy


class TestHistoryDecayWording:
    PHRASE = "14 full days, then decayed summaries and counts to day 180"
    #: A drifted copy, planted below as adjacent literals and as escaped digits.
    DRIFTED = "14 full days, then summaries to day 90"

    # No text can narrow a scan of ``str`` values (see ``_source_decay_copies``), so without
    # kept answers (test/file_facts.py) this parses every module: 15 s of CPU on a fast
    # host. Its tree_scan group gives it 300 s (test/conftest.py).
    @pytest.mark.xdist_group(name="tree_scan_test_memory")
    def test_every_history_decay_description_matches_the_tiers(self):
        """Every source and documentation copy states the exact decay boundary."""
        repo = Path(__file__).resolve().parents[1]
        documents = {repo / "src" / "kiro_crew" / "docs" / "configuration.md"}
        documents.update((repo / "docs").rglob("*.md"))

        with source_corpus.untraced():
            copies = [
                (path.relative_to(repo).as_posix(), copy)
                for path, copy in _source_decay_copies(iter_source_texts(), len(self.PHRASE))
            ]
            copies.extend(
                (path.relative_to(repo).as_posix(), copy)
                for path in sorted(documents)
                for copy in _decay_copies(path.read_text(encoding="utf-8"), len(self.PHRASE))
            )

        assert copies, "no history decay descriptions found"
        assert all(copy == self.PHRASE for _, copy in copies), copies

    @pytest.mark.parametrize(
        "spelling",
        [
            pytest.param(f"'1' '{DRIFTED[1:]}'", id="adjacent-literals"),
            pytest.param(rf"'\x31\x34{DRIFTED[2:]}'", id="escaped-digits"),
        ],
    )
    def test_the_scan_sees_copies_the_text_does_not_spell(self, spelling: str) -> None:
        """A drifted copy in adjacent literals or escaped digits still reaches the gate.

        Neither planted module's text holds ``14``, so a filter on that text would skip
        both and the gate would pass.
        """
        module = [(Path("planted.py"), f"NOTE = (\n    {spelling}\n)\n")]
        found = [copy for _, copy in _source_decay_copies(module, len(self.PHRASE))]
        assert found == [self.DRIFTED]

    def test_history_decay_boundaries(self, tmp_path):
        """The full, summary, count, and exclusion tiers meet their stated ages."""
        from datetime import date, timedelta

        store = MemoryStore(workspace=tmp_path)
        store.init()
        today = date(2026, 1, 1)
        days = (0, 13, 14, 60, 61, 180, 181)
        for age in days:
            day = today - timedelta(days=age)
            (store._history_dir / f"{day.isoformat()}.md").write_text(
                f"# {day.isoformat()}\n\n"
                f"#### 10:00 UTC\nFIRST_SENTINEL_{age}\n\n"
                f"#### 11:00 UTC\nSECOND_SENTINEL_{age}\n",
                encoding="utf-8",
            )

        history = store._read_recent_history_uncached(days=14, today=today)

        for age in (0, 13):
            assert f"FIRST_SENTINEL_{age}" in history
            assert f"SECOND_SENTINEL_{age}" in history
        for age in (14, 60):
            assert f"FIRST_SENTINEL_{age}" in history
            assert f"SECOND_SENTINEL_{age}" not in history
        for age in (61, 180):
            day = today - timedelta(days=age)
            assert f"# {day.isoformat()}\n_2 conversation(s)_" in history
            assert f"FIRST_SENTINEL_{age}" not in history
            assert f"SECOND_SENTINEL_{age}" not in history
        excluded_day = today - timedelta(days=181)
        assert excluded_day.isoformat() not in history
        assert "FIRST_SENTINEL_181" not in history
        assert "SECOND_SENTINEL_181" not in history


class TestNamedV1StoreUnderFencedTree:
    """A NAMED V1 store's markdown lives under the fenced ``memory_stores`` tree.

    ``safe_read_file_bytes_nolink`` refuses fenced paths, so the store uses the
    descriptor-pinned reader. The store stays readable; a planted link is still refused.
    """

    NAME = "work"

    def _named_store(self, monkeypatch) -> MemoryStore:
        import json

        from kiro_crew import memory_stores
        from kiro_crew.config import loader as loader_mod
        from kiro_crew.config.loader import config_dir
        from kiro_crew.memory_stores import memory_index_path_for, memory_store_dir_for

        (config_dir() / "config.json").write_text(
            json.dumps({"memory_stores": {"default": {}, self.NAME: {}}}), encoding="utf-8"
        )
        loader_mod._invalidate_config_cache()
        monkeypatch.setattr(memory_stores, "_DECLARED_MEMO", None)
        workspace = memory_store_dir_for(self.NAME)
        workspace.mkdir(parents=True, exist_ok=True)
        store = MemoryStore(workspace=workspace, index_db=memory_index_path_for(self.NAME))
        assert store._memory_store_name == self.NAME
        store.init()
        return store

    @staticmethod
    def _fence(monkeypatch, root) -> None:
        """Make the nolink reader's sensitive-path check fence everything under *root*."""
        import os

        from kiro_crew import hooks

        fenced_root = os.path.realpath(str(root))

        def _fenced(path: str) -> bool:
            try:
                return os.path.commonpath([os.path.realpath(path), fenced_root]) == fenced_root
            except ValueError:
                return False

        monkeypatch.setattr(hooks, "is_sensitive_path", _fenced)

    def test_named_store_stays_readable_under_the_fence(self, tmp_path, monkeypatch):
        store = self._named_store(monkeypatch)
        store.write_preferences("# User Preferences\n\n- PREF_SENTINEL\n")
        store.write_projects("PROJECT_SENTINEL")
        self._fence(monkeypatch, store._workspace)

        from kiro_crew import hooks

        # Precondition: the nolink reader refuses the fenced store's own file.
        assert (
            hooks.safe_read_file_bytes_nolink(
                str(store._preferences_file), within_root=str(store._memory_dir)
            )
            is None
        )

        assert "PREF_SENTINEL" in store.read_preferences()
        assert "PROJECT_SENTINEL" in store.read_projects()
        store.append_history("H1")
        assert "H1" in store.read_recent_history(days=14)
        activity = store.get_activity_context()
        assert "PROJECT_SENTINEL" in activity
        assert "H1" in activity

    def test_linked_day_is_refused_under_the_fence(self, tmp_path, monkeypatch):
        from datetime import date, timedelta

        store = self._named_store(monkeypatch)
        self._fence(monkeypatch, store._workspace)
        outside = tmp_path / "outside"
        outside.mkdir()
        secret = outside / "secret.txt"
        secret.write_text("SECRET_SENTINEL", encoding="utf-8")
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        plant_day_link(store._history_dir / f"{yesterday}.md", secret)
        store.append_history("VALID_HISTORY_SENTINEL")

        history = store.read_recent_history(days=14)
        assert "SECRET_SENTINEL" not in history
        assert "VALID_HISTORY_SENTINEL" in history
        context = store.get_context(include_activity=True)
        assert "SECRET_SENTINEL" not in context
        assert "VALID_HISTORY_SENTINEL" in context

    def test_linked_day_is_refused_by_the_descriptor_open_alone(self, tmp_path, monkeypatch):
        """With the lstat leaf check neutralized, the descriptor path still refuses the link.

        POSIX: ``O_NOFOLLOW`` refuses the symlink. Windows: :func:`plant_day_link` plants
        a junction, which the non-regular check refuses before any open.
        """
        from datetime import date, timedelta

        from kiro_crew import memory_files as memory_mod

        store = self._named_store(monkeypatch)
        self._fence(monkeypatch, store._workspace)
        outside = tmp_path / "outside"
        outside.mkdir()
        secret = outside / "secret.txt"
        secret.write_text("SECRET_SENTINEL", encoding="utf-8")
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        plant_day_link(store._history_dir / f"{yesterday}.md", secret)
        store.append_history("VALID_HISTORY_SENTINEL")
        monkeypatch.setattr(memory_mod, "is_link_or_junction", lambda _p: False)

        history = store.read_recent_history(days=14)
        assert "SECRET_SENTINEL" not in history
        assert "VALID_HISTORY_SENTINEL" in history

    @staticmethod
    def _stub_second_link(monkeypatch, planted) -> None:
        """Make ``os.fstat`` report ``st_nlink == 2`` for the inode at *planted*.

        ``_guarded_entry`` reads the link count only via ``os.fstat``. Matching on
        ``(st_dev, st_ino)`` leaves every other file's real link count.
        """
        import os

        real_fstat = os.fstat
        target = os.stat(planted)
        identity = (target.st_dev, target.st_ino)

        class _SecondLink:
            def __init__(self, wrapped):
                self._wrapped = wrapped

            st_nlink = 2

            def __getattr__(self, name):
                return getattr(self._wrapped, name)

        def _fstat(fd):
            result = real_fstat(fd)
            if (result.st_dev, result.st_ino) == identity:
                return _SecondLink(result)
            return result

        monkeypatch.setattr(os, "fstat", _fstat)

    @pytest.mark.parametrize("shape", ["real_hardlink", "stubbed_link_count"])
    def test_hardlinked_day_is_refused_under_the_fence(self, tmp_path, monkeypatch, shape):
        """A second name for an outside inode at a day name is refused by its link count.

        Where ``os.link`` is refused, ``real_hardlink`` falls back to the
        ``stubbed_link_count`` shape (``st_nlink`` of 2), so the assertion never skips.
        """
        import os
        from datetime import date, timedelta

        store = self._named_store(monkeypatch)
        self._fence(monkeypatch, store._workspace)
        outside = tmp_path / "outside"
        outside.mkdir()
        secret = outside / "secret.txt"
        secret.write_text("SECRET_SENTINEL", encoding="utf-8")
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        planted = store._history_dir / f"{yesterday}.md"
        linked = False
        if shape == "real_hardlink":
            try:
                os.link(secret, planted)
                linked = True
            except (OSError, NotImplementedError, AttributeError):
                linked = False
        if not linked:
            planted.write_text("SECRET_SENTINEL", encoding="utf-8")
            self._stub_second_link(monkeypatch, planted)
        store.append_history("VALID_HISTORY_SENTINEL")

        history = store.read_recent_history(days=14)
        assert "SECRET_SENTINEL" not in history
        assert "VALID_HISTORY_SENTINEL" in history
        context = store.get_context(include_activity=True)
        assert "SECRET_SENTINEL" not in context
        assert secret.read_text(encoding="utf-8") == "SECRET_SENTINEL"

    def test_default_store_history_reads_empty_under_the_same_fence(self, tmp_path, monkeypatch):
        """Control: the DEFAULT store keeps the nolink reader, so the fence empties its history."""
        store = MemoryStore(workspace=tmp_path / "ws")
        assert store._memory_store_name == ""
        store.init()
        store.write_preferences("# User Preferences\n\n- PREF_SENTINEL\n")
        store.append_history("VALID_HISTORY_SENTINEL")
        assert "VALID_HISTORY_SENTINEL" in store.read_recent_history(days=14)
        store._invalidate_history_cache()
        self._fence(monkeypatch, store._workspace)

        assert store.read_recent_history(days=14) == ""
        # The default store's preferences read is a plain strict read, not the
        # nolink reader, so the fence leaves the protected preferences in place.
        assert "PREF_SENTINEL" in store.read_preferences()
        assert "## Recent History" not in store.get_activity_context()


class TestAtomicWriteTextPublishesOnce:
    """``MemoryStore._atomic_write_text`` is ONE unconditional publish.

    A second seam ``write`` per logical write doubles temp files, renames and, for a
    remote provider, round trips, so the write count is the property.
    """

    def test_a_single_atomic_write_calls_the_seam_write_exactly_once(self, tmp_path):
        store = MemoryStore(workspace=tmp_path)
        (tmp_path / "memory" / "history").mkdir(parents=True)
        seam = store._files
        calls: list[str] = []
        real_write = seam.write

        def counting_write(path, content, *, newline=None):
            calls.append(str(path))
            return real_write(path, content, newline=newline)

        seam.write = counting_write  # type: ignore[method-assign]
        store._atomic_write_text(store._preferences_file, "# User Preferences\n\n- once\n")
        assert calls == [str(store._preferences_file)]
        assert store.read_preferences() == "# User Preferences\n\n- once\n"


class TestContextBuildSurvivesLinkedRoot:
    """A linked memory root must not crash the every-turn context build.

    ``read_text`` refuses a linked root with ``OSError``. The refusal stays, but the
    section it guards must DEGRADE rather than abort ``get_context`` or ``rebuild_index``.
    """

    def _linked_root_store(self, tmp_path) -> MemoryStore:
        real = tmp_path / "real-ws"
        (real / "memory" / "history").mkdir(parents=True)
        (real / "memory" / "preferences.md").write_text(
            "# User Preferences\n\n- from target\n", encoding="utf-8"
        )
        link_ws = tmp_path / "link-ws"
        try:
            make_dir_link(link_ws, real)
        except (OSError, NotImplementedError):  # pragma: no cover - Windows CI
            pytest.skip("directory links not available on this platform")
        return MemoryStore(workspace=link_ws)

    def test_get_context_degrades_instead_of_raising_on_a_linked_root(self, tmp_path):
        store = self._linked_root_store(tmp_path)
        # No crash: the refused preferences section is skipped, not raised.
        ctx = store.get_context()
        assert isinstance(ctx, str)
        # The link is refused, so its target's bytes never reach the context.
        assert "from target" not in ctx

    def test_rebuild_index_does_not_erase_the_index_on_a_refused_root(self, tmp_path, monkeypatch):
        store = MemoryStore(workspace=tmp_path)
        store.init()
        store.write_projects("# Active Projects\n\n- PROJ-123 sentinel\n")
        store.rebuild_index()
        before = store.index_row_count()
        assert before and before > 0
        assert store.search("sentinel")

        # Now the seam's read gate refuses the root (a linked/untrusted root):
        # read_text raises OSError. Rebuilding must NOT wipe the existing index
        # by DELETE-ing it and committing an empty one; it keeps the old index.
        # Scope the patch to this block so it reverts without touching any other
        # active patch (a bare monkeypatch.undo() would drop shared ones too).
        with monkeypatch.context() as refused:
            refused.setattr(store._files, "_read_root_guard", lambda: False)
            assert store.rebuild_index() == before
        # Gate restored on context exit: the index is still the one built before.
        assert store.index_row_count() == before
        assert store.search("sentinel")

    def test_rebuild_index_keeps_the_index_when_a_refused_root_enumerates_empty(
        self, tmp_path, monkeypatch
    ):
        """The exact wipe the ``refused`` flag exists to prevent.

        A refused root that also enumerates empty never runs ``_indexable``, so only the
        GATED anchor reads set ``refused``; otherwise ``DELETE FROM memory_fts`` commits
        an empty index.
        """
        store = MemoryStore(workspace=tmp_path)
        store.init()
        store.write_projects("# Active Projects\n\n- PROJ-123 sentinel\n")
        store.rebuild_index()
        before = store.index_row_count()
        assert before and before > 0

        with monkeypatch.context() as refused:
            # Gate refuses the root (read_text raises OSError) ...
            refused.setattr(store._files, "_read_root_guard", lambda: False)
            # ... AND enumeration looks empty: no anchor files, no history days.
            refused.setattr(store._files, "exists", lambda _p: False)
            refused.setattr(store._files, "glob", lambda _d, _pat: [])
            assert store.rebuild_index() == before
        assert store.index_row_count() == before
        assert store.search("sentinel")


class _FullDiskIndex:
    """Stands in for the FTS connection: every INSERT and DELETE fails as a full disk does."""

    def __init__(self, conn) -> None:
        self._conn = conn

    def execute(self, sql, *args):
        import sqlite3

        if sql.lstrip().upper().startswith(("INSERT", "DELETE")):
            raise sqlite3.OperationalError("database or disk is full")
        return self._conn.execute(sql, *args)

    def __getattr__(self, name):
        return getattr(self._conn, name)


def _index_warnings(caplog) -> list:
    return [
        r
        for r in caplog.records
        if r.levelname == "WARNING" and "FTS index update failed" in r.getMessage()
    ]


class TestIndexCatchesUpAfterAFailedUpdate:
    """A memory write whose index update fails is searchable once the cause clears."""

    def test_a_preference_saved_during_a_failure_is_found_once_space_returns(
        self, tmp_path, monkeypatch, caplog
    ):
        """Before the fix the failure was logged at DEBUG and nothing re-indexed the file."""
        import logging

        store = MemoryStore(workspace=tmp_path)
        store.write_preferences("- likes tea\n")
        real = store._get_db
        monkeypatch.setattr(store, "_get_db", lambda: _FullDiskIndex(real()))
        caplog.set_level(logging.DEBUG, logger="kiro_crew.memory")

        assert store.write_preferences("- likes tea\n- codename zebracrossing\n")
        assert store.write_preferences("- likes tea\n- codename zebracrossingwidget\n")
        monkeypatch.setattr(store, "_get_db", real)

        hits = store.search("zebracrossingwidget")
        assert [h["path"] for h in hits] == [str(store._preferences_file)]
        assert store.search("tea"), "the earlier text is still found"
        assert len(_index_warnings(caplog)) == 1, "one WARNING for the whole failure streak"

    def test_a_streak_that_ends_warns_again_on_the_next_failure(
        self, tmp_path, monkeypatch, caplog
    ):
        import logging

        store = MemoryStore(workspace=tmp_path)
        real = store._get_db
        caplog.set_level(logging.DEBUG, logger="kiro_crew.memory")
        monkeypatch.setattr(store, "_get_db", lambda: _FullDiskIndex(real()))
        store.write_preferences("- one\n")
        monkeypatch.setattr(store, "_get_db", real)
        store.write_preferences("- two\n")
        monkeypatch.setattr(store, "_get_db", lambda: _FullDiskIndex(real()))
        store.write_preferences("- three\n")

        assert len(_index_warnings(caplog)) == 2

    def test_a_normal_write_and_search_log_nothing_new(self, tmp_path, caplog):
        import logging

        store = MemoryStore(workspace=tmp_path)
        caplog.set_level(logging.DEBUG, logger="kiro_crew.memory")
        assert store.write_preferences("- likes zebracrossingwidget\n")
        assert store.search("zebracrossingwidget")
        assert not [r for r in caplog.records if "FTS index" in r.getMessage()]

    def test_a_search_catch_up_cannot_overwrite_another_processs_newer_update(
        self, tmp_path, monkeypatch
    ):
        """The catch-up reads a file and commits its row under the writers' own lock.

        Two stores stand in for the gateway and ``kirocrew consolidate``. A free lock
        between read and commit would let the catch-up commit older text over a newer save.
        """
        import os
        from pathlib import Path

        from kiro_crew.platform_compat import file_lock

        gateway = MemoryStore(workspace=tmp_path)
        other = MemoryStore(workspace=tmp_path)
        gateway.write_preferences("- likes tea\n")
        real = gateway._get_db
        monkeypatch.setattr(gateway, "_get_db", lambda: _FullDiskIndex(real()))
        assert gateway.write_preferences("- likes tea\n- codename oldzebra\n")
        monkeypatch.setattr(gateway, "_get_db", real)

        lock_file = gateway._memory_dir / ".write.lock"
        read_text = gateway._files.read_text
        window: list[str] = []

        def _read_then_probe(path, *args, **kwargs):
            content = read_text(path, *args, **kwargs)
            if Path(path) == gateway._preferences_file and not window:
                fd = os.open(lock_file, os.O_RDWR)
                try:
                    with file_lock(fd, exclusive=True, wait=False):
                        window.append("open")
                except BlockingIOError:
                    window.append("held")
                finally:
                    os.close(fd)
                if window == ["open"]:
                    # Nothing keeps another process out of this read-to-commit window.
                    assert other.write_preferences("- likes tea\n- codename newzebra\n")
            return content

        monkeypatch.setattr(gateway._files, "read_text", _read_then_probe)
        gateway.search("tea")
        assert window, "the search ran no catch-up"
        if window == ["held"]:
            assert other.write_preferences("- likes tea\n- codename newzebra\n")

        reader = MemoryStore(workspace=tmp_path)
        assert reader.search("newzebra"), (
            "the catch-up committed older text over another process's newer update "
            f"(writers' lock during the window: {window[0]})"
        )

    def test_a_write_that_fails_before_the_index_step_raises_as_before(
        self, tmp_path, monkeypatch, caplog
    ):
        import errno
        import logging

        store = MemoryStore(workspace=tmp_path)
        store.write_preferences("- likes tea\n")
        files = store._files

        def _full(*_a, **_kw):
            raise OSError(errno.ENOSPC, "No space left on device")

        monkeypatch.setattr(files, "replace_if", _full)
        caplog.set_level(logging.DEBUG, logger="kiro_crew.memory")
        with pytest.raises(OSError):
            store.write_preferences("- likes coffee\n")
        assert not _index_warnings(caplog)
        assert store.search("tea")
        assert not store.search("coffee")
