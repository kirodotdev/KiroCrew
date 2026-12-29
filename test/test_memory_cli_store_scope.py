"""``memory export`` / ``memory import`` reaching a NAMED store, in both directions.

* ``resolve_store_path`` answers the DEFAULT store's file for an unknown name, so every
  scope test plants a row in the other store and asserts it did not move.
* ``_guarded_entry`` shapes a refused markdown read like an empty file, so
  ``--include-markdown`` on a named store is refused and writes no payload and no file.
* An omitted ``--store`` must still resolve the default store's path.

Store fixtures follow ``test_memory_v2_facet_read.py``: declare the silos first,
resolve second, close every connection at teardown.
"""

from __future__ import annotations

import argparse
import codecs
import contextlib
import json
from pathlib import Path

import pytest

from kiro_crew import cli_commands as cc
from kiro_crew.config import loader as loader_mod
from kiro_crew.config.loader import config_dir
from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE, resolve_store_path
from kiro_crew.vector_memory import VectorMemoryStore, open_member_database

# Each test writes ``config.json`` into its own data home and drops the process-wide
# config cache, so two workers racing that global is a flake.
pytestmark = pytest.mark.xdist_group("memory_cli_store_scope")

_ACME = "acme"
_BETA = "beta"

#: One key per store, so "the right store answered" and "some store answered" are
#: different assertions at every call site.
_ACME_KEY = "project.acme.owner"
_BETA_KEY = "project.beta.owner"
_GLOBAL_KEY = "project.global.only"

_ACME_EPISODE = "The acme crew rotated the ledger signing key."


def _declare_silos(*names: str) -> None:
    """Declare *names* as memory stores in the per-test data home.

    ``memory_stores`` is an OBJECT keyed by store name; spelled as an ARRAY the
    schema drops the whole entry and every name degrades to the default, so a test
    written that way would assert against the operator-shaped file.
    """
    payload = {
        "memory_stores": {
            DEFAULT_MEMORY_STORE: {},
            **{name: {"owner_member": "", "memory_version": 1} for name in names},
        },
        "default_memory_store": DEFAULT_MEMORY_STORE,
    }
    (config_dir() / "config.json").write_text(json.dumps(payload), encoding="utf-8")
    loader_mod._invalidate_config_cache()


@pytest.fixture
def stores():
    """Open vector stores, and let a test release them before touching the files.

    On Windows an open SQLite handle blocks ``unlink`` and ``rmtree``, so a test that
    deletes a store's database calls ``close_all`` first; teardown calls it too.
    """
    opened: list[VectorMemoryStore] = []

    class _Stores:
        def __call__(self, db_path: Path) -> VectorMemoryStore:
            db_path.parent.mkdir(parents=True, exist_ok=True)
            store = VectorMemoryStore(db_path=db_path)
            opened.append(store)
            store.init()
            return store

        def close_all(self) -> None:
            """Release every handle opened through this fixture. Idempotent."""
            while opened:
                opened.pop().close()

    helper = _Stores()
    try:
        yield helper
    finally:
        helper.close_all()


@pytest.fixture
def seeded(stores):
    """``acme`` holds rows, ``beta`` is empty, and the default store holds its own.

    The empty destination and the populated bystander are both load-bearing:
    without them an import that landed in the wrong file, or a read that answered
    from the default store, would still satisfy a single-store assertion.
    """
    _declare_silos(_ACME, _BETA)
    acme = stores(resolve_store_path(_ACME))
    acme.set_semantic(_ACME_KEY, "raymond", 0.9, "test")
    assert acme.write_episodic(_ACME_EPISODE, source="test", importance=0.7) is True
    stores(resolve_store_path(_BETA))
    default = stores(resolve_store_path(DEFAULT_MEMORY_STORE))
    default.set_semantic(_GLOBAL_KEY, "in-the-default-store", 0.9, "test")
    return None


def _ns(**kw: object) -> argparse.Namespace:
    return argparse.Namespace(**kw)


def _refused(capsys: pytest.CaptureFixture[str], **kw: object) -> str:
    """Run one memory verb that must refuse, and return what it wrote to stderr.

    A refusal exits 1 and prints nothing on stdout, so a script chaining the verb
    with ``&&`` cannot read it as a success.
    """
    with pytest.raises(SystemExit) as exc:
        cc._memory_cmd(_ns(**kw))
    assert exc.value.code == 1
    out, err = capsys.readouterr()
    assert out == ""
    return err


def _semantic_keys(name: str) -> list[str]:
    """The live semantic keys in *name*'s own vector file, read directly."""
    path = resolve_store_path(name)
    if name.startswith("member-"):
        store = open_member_database(path, member_id=name.removeprefix("member-"), store_id=name)
    else:
        store = VectorMemoryStore(db_path=path)
        store.init()
    try:
        return sorted(str(row["key"]) for row in store.get_all_semantic())
    finally:
        store.close()


class TestExportReadsTheStoreItWasGiven:
    def test_a_named_store_exports_its_own_rows_and_not_the_default_stores(
        self, seeded, capsys: pytest.CaptureFixture[str]
    ) -> None:
        cc._memory_cmd(_ns(mem_action="export", output=None, store=_ACME))
        payload = json.loads(capsys.readouterr().out)
        assert [row["key"] for row in payload["semantic"]] == [_ACME_KEY]
        assert [row["text"] for row in payload["episodic"]] == [_ACME_EPISODE]

    def test_an_omitted_store_still_exports_the_default_store(
        self, seeded, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The no-flag path must resolve exactly where it always did.

        ``resolve_store_path(DEFAULT_MEMORY_STORE)`` and ``VectorMemoryStore()``'s
        own fallback both compose ``config_dir()/memory.db``; this pins that they
        still agree, because a divergence would silently retarget every existing
        invocation of a verb nobody edited.
        """
        cc._memory_cmd(_ns(mem_action="export", output=None, store=None))
        payload = json.loads(capsys.readouterr().out)
        assert [row["key"] for row in payload["semantic"]] == [_GLOBAL_KEY]

    def test_an_undeclared_store_is_refused_and_answers_with_no_rows(
        self, seeded, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Named, not degraded.

        The refusal is asserted together with the ABSENCE of the default store's
        rows, because "it printed an error" and "it printed no rows" are different
        claims -- and a resolver that answered the default store's file for an
        unknown name would satisfy only the first.
        """
        err = _refused(capsys, mem_action="export", output=None, store="nosuchstore")
        assert "'nosuchstore' is unavailable" in err
        assert _GLOBAL_KEY not in err


class TestADeletedStoreIsRefusedRatherThanRecreatedEmpty:
    """Admission runs BEFORE resolution, and that ordering is the whole guard.

    ``VectorMemoryStore.init`` creates a missing store, so resolving first would turn a
    deleted store into an empty one that exports as "holds nothing" instead of a loss.
    """

    def test_export_refuses_a_declared_store_whose_directory_was_deleted(
        self, seeded, stores, capsys: pytest.CaptureFixture[str]
    ) -> None:
        import shutil

        db_path = resolve_store_path(_ACME)
        assert _semantic_keys(_ACME) == [_ACME_KEY]
        # Release the fixture's handles first: on Windows an open SQLite handle
        # blocks rmtree, so deleting with them open passes on POSIX and fails
        # there. The deletion is the SUBJECT of this test, not incidental setup.
        stores.close_all()
        shutil.rmtree(db_path.parent)

        assert "is missing" in _refused(capsys, mem_action="export", output=None, store=_ACME)
        # The recreation is the harm, so its absence is asserted directly rather
        # than inferred from the message above.
        assert not db_path.parent.exists()
        assert not db_path.exists()

    def test_import_refuses_a_declared_store_whose_directory_was_deleted(
        self, seeded, stores, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Worse in this direction: the rows would land in a store nobody restored."""
        import shutil

        dump = tmp_path / "rows.json"
        dump.write_text(json.dumps({"semantic": [{"key": _BETA_KEY, "value": "x"}]}), "utf-8")
        db_path = resolve_store_path(_BETA)
        stores.close_all()
        shutil.rmtree(db_path.parent)

        assert "is missing" in _refused(capsys, mem_action="import", file=str(dump), store=_BETA)
        assert not db_path.parent.exists()
        assert _semantic_keys(DEFAULT_MEMORY_STORE) == [_GLOBAL_KEY]

    def test_the_default_store_is_still_admitted_with_no_database_yet(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A fresh install must keep working, so the guard is not a blanket one.

        The default store's absence is a normal pre-first-write state and
        ``require_memory_store`` admits it on the startup barrier alone; a DECLARED
        named store's absence is not. A guard that failed to separate those two
        would break every existing `kirocrew memory` verb on a new install.
        """
        _declare_silos()
        assert not resolve_store_path(DEFAULT_MEMORY_STORE).exists()
        cc._memory_cmd(_ns(mem_action="export", output=None, store=None))
        assert json.loads(capsys.readouterr().out)["semantic"] == []

    def test_export_refuses_a_named_store_whose_database_alone_was_deleted(
        self, seeded, stores, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The directory surviving its database is what admission cannot see.

        ``_require_legacy_store_files`` returns on a missing ``memory.db``, so this state
        passes admission and ``init()`` would write an empty database. A read must not
        create.
        """
        db_path = resolve_store_path(_ACME)
        assert _semantic_keys(_ACME) == [_ACME_KEY]
        # Same Windows reason as the sibling above: unlink is refused while a
        # handle is open, and the WAL/shm siblings are handles too.
        stores.close_all()
        for stray in db_path.parent.glob("memory.db*"):
            stray.unlink()
        assert db_path.parent.exists() and not db_path.exists()

        err = _refused(capsys, mem_action="export", output=None, store=_ACME)
        assert "refusing to create one on a read" in err
        # The recreation is the harm; its absence is asserted rather than inferred.
        assert not db_path.exists()

    def test_import_may_still_create_a_named_stores_database(
        self, stores, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        """The read guard must not block the verb whose whole job is to populate.

        Importing into a freshly declared, never-written store is the primary use
        case for `--store`, so a guard spelled "refuse a missing database" rather
        than "refuse a missing database on a READ" would remove the capability this
        PR adds.
        """
        from kiro_crew.memory_stores import ensure_memory_store_dir

        _declare_silos(_BETA)
        ensure_memory_store_dir(_BETA)
        db_path = resolve_store_path(_BETA)
        assert not db_path.exists()
        dump = tmp_path / "rows.json"
        dump.write_text(json.dumps({"semantic": [{"key": _BETA_KEY, "value": "x"}]}), "utf-8")

        cc._memory_cmd(_ns(mem_action="import", file=str(dump), store=_BETA))
        assert "Import complete" in capsys.readouterr().out
        assert _semantic_keys(_BETA) == [_BETA_KEY]


class TestAFailedImportLeavesNoDatabaseBehind:
    """``import`` may create, so its INPUT must be settled before it does.

    ``store.init()`` creates ``memory.db`` at once, and an empty file would make a later
    ``export --store`` answer instead of refusing. Every rejected input must leave the
    destination absent.
    """

    def _deleted_db_store(self) -> Path:
        """A declared store whose directory survived but whose database did not."""
        from kiro_crew.memory_stores import ensure_memory_store_dir

        _declare_silos(_ACME)
        ensure_memory_store_dir(_ACME)
        db_path = resolve_store_path(_ACME)
        assert db_path.parent.exists() and not db_path.exists()
        return db_path

    def test_a_missing_file_argument_creates_nothing(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        db_path = self._deleted_db_store()
        with pytest.raises(SystemExit) as exc:
            cc._memory_cmd(_ns(mem_action="import", file=None, store=_ACME))
        assert exc.value.code == 1
        assert "Usage: kirocrew memory import" in capsys.readouterr().err
        assert not db_path.exists()

    def test_an_absent_file_creates_nothing(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        db_path = self._deleted_db_store()
        with pytest.raises(SystemExit) as exc:
            cc._memory_cmd(
                _ns(mem_action="import", file=str(tmp_path / "absent.json"), store=_ACME)
            )
        assert exc.value.code == 1
        out = capsys.readouterr()
        assert out.out == ""
        assert "File not found" in out.err
        assert not db_path.exists()

    def test_malformed_json_creates_nothing(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        db_path = self._deleted_db_store()
        bad = tmp_path / "bad.json"
        bad.write_text("{not json", encoding="utf-8")
        with pytest.raises(SystemExit) as exc:
            cc._memory_cmd(_ns(mem_action="import", file=str(bad), store=_ACME))
        assert exc.value.code == 1
        assert "could not be read as JSON" in capsys.readouterr().err
        assert not db_path.exists()

    def test_a_utf16_export_is_named_and_creates_nothing(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Windows PowerShell 5.1's `memory export > rows.json` saves UTF-16 with a mark."""
        db_path = self._deleted_db_store()
        dump = tmp_path / "rows.json"
        dump.write_bytes(codecs.BOM_UTF16_LE + '{"semantic": []}'.encode("utf-16-le"))
        err = _refused(capsys, mem_action="import", file=str(dump), store=_ACME)
        assert err == f"Error: {dump}: it is saved as UTF-16; re-save it as UTF-8\n"
        assert not db_path.exists()

    def test_a_non_object_payload_creates_nothing(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """``import_memory`` reads ``data.get(...)``, so a list would raise inside
        the write path -- after the store was opened."""
        db_path = self._deleted_db_store()
        listed = tmp_path / "list.json"
        listed.write_text(json.dumps([{"key": "k"}]), encoding="utf-8")
        with pytest.raises(SystemExit) as exc:
            cc._memory_cmd(_ns(mem_action="import", file=str(listed), store=_ACME))
        assert exc.value.code == 1
        assert "is not an export object" in capsys.readouterr().err
        assert not db_path.exists()

    def test_the_refusal_preserves_the_export_side_loss_signal(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The property the ordering exists for, asserted end to end.

        A failed import followed by an export must still report the loss. If the
        failed import had created the database, the export would answer with rows.
        """
        self._deleted_db_store()
        with pytest.raises(SystemExit):
            cc._memory_cmd(
                _ns(mem_action="import", file=str(tmp_path / "absent.json"), store=_ACME)
            )
        capsys.readouterr()
        err = _refused(capsys, mem_action="export", output=None, store=_ACME)
        assert "refusing to create one on a read" in err

    def test_a_null_collection_creates_nothing(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Dict-ness alone was not enough, and the gap was narrow.

        ``{"semantic": null}`` HAS the key, so ``data.get("semantic", [])`` answers
        ``None`` rather than the default, and ``import_memory`` iterates it outside
        its per-entry ``try``/``except`` -- so the ``TypeError`` landed after
        ``store.init()`` had already created the database.
        """
        db_path = self._deleted_db_store()
        nulled = tmp_path / "nulled.json"
        nulled.write_text(json.dumps({"semantic": None}), encoding="utf-8")
        with pytest.raises(SystemExit) as exc:
            cc._memory_cmd(_ns(mem_action="import", file=str(nulled), store=_ACME))
        assert exc.value.code == 1
        assert "is not a list" in capsys.readouterr().err
        assert not db_path.exists()

    @pytest.mark.parametrize("collection", ["semantic", "episodic"])
    def test_each_iterated_collection_is_checked(
        self, collection: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        db_path = self._deleted_db_store()
        payload = tmp_path / f"{collection}.json"
        payload.write_text(json.dumps({collection: {"not": "a list"}}), encoding="utf-8")
        with pytest.raises(SystemExit) as exc:
            cc._memory_cmd(_ns(mem_action="import", file=str(payload), store=_ACME))
        assert exc.value.code == 1
        assert f"{collection!r} collection that is not a list" in capsys.readouterr().err
        assert not db_path.exists()

    def test_the_checked_collections_are_the_ones_import_memory_iterates(self) -> None:
        """The correspondence, pinned at its source rather than trusted.

        A collection missing from ``_IMPORTED_COLLECTIONS`` would raise only after the
        store was created, so the list is compared with the keys ``import_memory`` reads.
        """
        import inspect
        import re

        source = inspect.getsource(VectorMemoryStore.import_memory)
        iterated = set(re.findall(r'data\.get\(\s*"([a-z_]+)"', source))
        assert iterated, "import_memory no longer reads data.get(...); revisit this pin"
        assert iterated == set(cc._IMPORTED_COLLECTIONS), (iterated, cc._IMPORTED_COLLECTIONS)


class TestAnUnresolvablePathIsRefusedRatherThanRedirected:
    """The `db_path is None` branch, which no other test reaches.

    ``owned_store_path`` answers ``None`` for a symlinked or just-undeclared store; the
    ``None`` is forced here because the real race cannot be scheduled.
    """

    def test_export_refuses_when_the_path_is_not_the_stores_own(
        self, seeded, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr(cc, "owned_store_path", lambda store: None)
        err = _refused(capsys, mem_action="export", output=None, store=_ACME)
        assert "did not resolve to its own file" in err

    def test_import_refuses_when_the_path_is_not_the_stores_own(
        self, seeded, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        """The dangerous direction: a redirect here would WRITE to another store."""
        dump = tmp_path / "rows.json"
        dump.write_text(json.dumps({"semantic": [{"key": _BETA_KEY, "value": "x"}]}), "utf-8")
        monkeypatch.setattr(cc, "owned_store_path", lambda store: None)
        err = _refused(capsys, mem_action="import", file=str(dump), store=_BETA)
        assert "did not resolve to its own file" in err
        assert _semantic_keys(DEFAULT_MEMORY_STORE) == [_GLOBAL_KEY]
        assert _BETA_KEY not in _semantic_keys(_BETA)


class TestAFacetBearingDestinationIsRefusedRatherThanFlattened:
    """``import_memory`` cannot carry a V2 row's attribution, so it must not try.

    It rebuilds rows through ``set_semantic`` and ``write_episodic`` with no ``facets=``,
    so a V2 destination would get rows stripped of scope, surface, crew and session_key.
    """

    def test_a_v2_destination_is_refused_and_receives_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A REAL V2 member store, not a name pattern, is the subject here.

        ``member_memory_helpers.write_member_home`` makes it open as V2 and pass
        admission, so the refusal below is the only thing under test.
        """
        from member_memory_helpers import forget_declared_stores, write_member_home

        from kiro_crew import memory_schema

        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        write_member_home(tmp_path, "alice")
        forget_declared_stores(monkeypatch)
        store_name = "member-alice"

        target = open_member_database(
            resolve_store_path(store_name), member_id="alice", store_id=store_name
        )
        try:
            assert target.algorithm_version == "v2"
        finally:
            target.close()

        dump = tmp_path / "rows.json"
        dump.write_text(json.dumps({"semantic": [{"key": _BETA_KEY, "value": "x"}]}), "utf-8")
        with pytest.raises(SystemExit) as exc:
            cc._memory_cmd(_ns(mem_action="import", file=str(dump), store=store_name))
        assert exc.value.code == 1
        out, err = capsys.readouterr()
        assert "cannot carry the scope, surface, crew, session and derivation facets" in err
        assert out == ""
        assert _BETA_KEY not in _semantic_keys(store_name)
        # The axes the refusal protects, read from the schema rather than restated.
        assert memory_schema.FACET_NAMES == (
            "scope",
            "surface",
            "crew",
            "session_key",
            "derived_from",
        )

    def test_import_memory_carries_no_facets_which_is_why_the_refusal_exists(self) -> None:
        """The premise, pinned at its source rather than asserted in prose.

        ``import_memory`` rebuilds rows through ``set_semantic`` and
        ``write_episodic`` and passes no ``facets=``. If it ever learns to carry
        them, this fails and the refusal above should be reconsidered rather than
        silently kept.
        """
        import inspect

        source = inspect.getsource(VectorMemoryStore.import_memory)
        assert "facets" not in source

    def test_a_v1_destination_still_accepts_an_import(
        self, seeded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """V1 holds no facets to lose, so the refusal must not reach it."""
        dump = tmp_path / "rows.json"
        dump.write_text(json.dumps({"semantic": [{"key": _BETA_KEY, "value": "x"}]}), "utf-8")
        cc._memory_cmd(_ns(mem_action="import", file=str(dump), store=_BETA))
        assert "Import complete" in capsys.readouterr().out
        assert _semantic_keys(_BETA) == [_BETA_KEY]


class TestImportWritesToTheStoreItWasGiven:
    def test_rows_land_in_the_named_store_and_nowhere_else(
        self, seeded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The copy an operator could not perform at all: acme's rows into beta."""
        dump = tmp_path / "acme.json"
        cc._memory_cmd(_ns(mem_action="export", output=str(dump), store=_ACME))
        capsys.readouterr()

        cc._memory_cmd(_ns(mem_action="import", file=str(dump), store=_BETA))
        assert "Import complete" in capsys.readouterr().out
        assert _semantic_keys(_BETA) == [_ACME_KEY]
        # The bystanders are the point: an import that resolved the wrong path
        # would satisfy the line above only if it also disturbed one of these.
        assert _semantic_keys(DEFAULT_MEMORY_STORE) == [_GLOBAL_KEY]
        assert _semantic_keys(_ACME) == [_ACME_KEY]

    def test_an_undeclared_store_is_refused_before_anything_is_written(
        self, seeded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        dump = tmp_path / "rows.json"
        dump.write_text(json.dumps({"semantic": [{"key": _BETA_KEY, "value": "x"}]}), "utf-8")
        err = _refused(capsys, mem_action="import", file=str(dump), store="nosuchstore")
        assert "is unavailable" in err
        # The degraded resolution's target, checked explicitly: a refusal that
        # still wrote would have put the row here.
        assert _semantic_keys(DEFAULT_MEMORY_STORE) == [_GLOBAL_KEY]

    def test_an_export_saved_with_a_utf8_byte_order_mark_imports(
        self, seeded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Windows PowerShell 5.1's `Set-Content -Encoding UTF8` writes the mark."""
        dump = tmp_path / "rows.json"
        rows = json.dumps({"semantic": [{"key": _BETA_KEY, "value": "x"}]})
        dump.write_bytes(codecs.BOM_UTF8 + rows.encode("utf-8"))
        cc._memory_cmd(_ns(mem_action="import", file=str(dump), store=_BETA))
        assert "Import complete" in capsys.readouterr().out
        assert _semantic_keys(_BETA) == [_BETA_KEY]


class TestTheMarkdownLayerIsRefusedRatherThanReportedEmpty:
    def test_include_markdown_on_a_named_store_writes_no_payload(
        self, seeded, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A refusal must not wear the shape of an empty tree.

        ``memory_stores/`` is in ``security._CREW_SECRET_LEAVES``, so the read is refused,
        and ``_guarded_entry`` renders that as ``content: ""``, same as an empty file.
        """
        from kiro_crew.memory_stores import memory_store_dir_for

        markdown = memory_store_dir_for(_ACME) / "memory"
        markdown.mkdir(parents=True, exist_ok=True)
        (markdown / "preferences.md").write_text("- acme prefers tabs\n", encoding="utf-8")

        with pytest.raises(SystemExit) as exc:
            cc._memory_cmd(
                _ns(mem_action="export", output=None, store=_ACME, include_markdown=True)
            )
        assert exc.value.code == 1
        out, err = capsys.readouterr()
        assert "cannot be exported here" in err
        assert out == ""
        assert "acme prefers tabs" not in out

    def test_the_refusal_leaves_no_file_behind(
        self, seeded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """No half-file, because a half-file is what gets mistaken for the copy."""
        out_file = tmp_path / "acme.json"
        with pytest.raises(SystemExit) as exc:
            cc._memory_cmd(
                _ns(
                    mem_action="export",
                    output=str(out_file),
                    store=_ACME,
                    include_markdown=True,
                )
            )
        assert exc.value.code == 1
        assert "cannot be exported here" in capsys.readouterr().err
        assert not out_file.exists()

    def test_include_markdown_still_works_on_the_default_store(
        self, seeded, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The refusal is scoped to a NAMED store; the default path is untouched."""
        from kiro_crew.memory import workspace_dir

        markdown = workspace_dir() / "memory"
        markdown.mkdir(parents=True, exist_ok=True)
        (markdown / "preferences.md").write_text("- global prefers spaces\n", encoding="utf-8")

        cc._memory_cmd(_ns(mem_action="export", output=None, store=None, include_markdown=True))
        payload = json.loads(capsys.readouterr().out)
        assert "global prefers spaces" in payload["markdown"]["preferences"]["content"]


class TestTheFlagIsReachableFromTheCommandLine:
    """The handler above is reached through argparse, which is a separate surface.

    A handler that honours ``args.store`` while the parser never defines the flag
    is unreachable in exactly the way the defect was, so the rendered help is read
    the way ``test_cli_help.py`` reaches the parser.
    """

    @pytest.mark.parametrize("verb", ["export", "import"])
    def test_both_verbs_offer_store(
        self, verb: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
    ) -> None:
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_path))
        monkeypatch.setattr("sys.argv", ["kirocrew", "memory", verb, "--help"])
        from kiro_crew.cli import main

        with pytest.raises(SystemExit):
            main()
        assert "--store" in capsys.readouterr().out

    def test_export_help_no_longer_claims_all_memory(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
    ) -> None:
        """ "all memory" was never a thing one file held: a store is a separate silo."""
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_path))
        monkeypatch.setattr("sys.argv", ["kirocrew", "memory", "--help"])
        from kiro_crew.cli import main

        with pytest.raises(SystemExit):
            main()
        assert "Export all memory" not in capsys.readouterr().out


class TestCarveTakesTheSameAdmission:
    """`carve` is a READ of a named store, so the same guard has to cover it.

    Its own open composed the path itself and called ``init()`` unguarded, which is
    the same silent recreation the export guard exists to prevent -- the guard was
    at one call site while the cause is in ``VectorMemoryStore.init``. These pin the
    behaviour at the OTHER site, so the extraction cannot be undone at one of them.
    """

    _CARVE_ARGS: dict[str, object] = {
        "mem_action": "carve",
        "scope": None,
        "surface": None,
        "crew": None,
        "session_key": None,
        "derived_from": None,
        "kind": None,
        "count_by": "kind",
        "limit": 50,
        "offset": 0,
    }

    def _carve(self, store: str | None) -> None:
        cc._memory_cmd(_ns(store=store, **self._CARVE_ARGS))

    def _carve_refused(self, store: str | None, capsys: pytest.CaptureFixture[str]) -> str:
        return _refused(capsys, store=store, **self._CARVE_ARGS)

    def test_carve_refuses_a_declared_store_whose_directory_was_deleted(
        self, seeded, stores, capsys: pytest.CaptureFixture[str]
    ) -> None:
        import shutil

        db_path = resolve_store_path(_ACME)
        stores.close_all()
        shutil.rmtree(db_path.parent)

        assert "is missing" in self._carve_refused(_ACME, capsys)
        # The recreation is the harm, asserted directly rather than inferred.
        assert not db_path.parent.exists()

    def test_carve_refuses_a_named_store_whose_database_alone_was_deleted(
        self, seeded, stores, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A surviving directory is what lets this state pass admission."""
        db_path = resolve_store_path(_ACME)
        stores.close_all()
        db_path.unlink()

        assert "refusing to create one on a read" in self._carve_refused(_ACME, capsys)
        assert not db_path.exists()

    def test_carve_refuses_an_undeclared_store_without_reading_the_default(
        self, seeded, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Belt and braces, NOT coverage of the guard: it passes with the guard
        removed, because ``resolve_declared_store`` above already raises on an
        undeclared name. Kept so a rewrite that drops that call is caught too.
        """
        err = self._carve_refused("nosuchstore", capsys)
        assert "'nosuchstore' is not declared" in err
        # A refusal that answered from global memory would be the real defect.
        assert _GLOBAL_KEY not in err

    def test_carve_still_reads_a_live_declared_store(
        self, seeded, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Control, deliberately mutation-insensitive: it passes with the guard
        removed as well, which is the point -- it exists to catch a guard that
        refuses a store it should have admitted.
        """
        self._carve(_ACME)
        out = capsys.readouterr().out
        assert "is missing or unreadable" not in out
        assert "refusing to create one on a read" not in out


class TestAnImportThatWritesNothingLeavesNoDatabase:
    """The invariant, which is why these are shape-independent.

    Payloads that write nothing are open-ended (the per-entry ``except Exception`` skips
    them), so the outcome is asserted: an import that writes nothing leaves the store
    as it found it.
    """

    @pytest.mark.parametrize(
        "payload",
        [
            pytest.param({"semantic": [None]}, id="null-entry"),
            pytest.param({"semantic": [{}]}, id="empty-dict-entry"),
            pytest.param({"semantic": [{"nokey": 1}]}, id="entry-missing-key"),
            pytest.param({"episodic": [{"notext": 1}]}, id="episodic-missing-text"),
            pytest.param({"semantic": [], "episodic": []}, id="empty-collections"),
        ],
    )
    def test_a_created_database_is_removed_when_no_row_landed(
        self, seeded, stores, tmp_path: Path, payload, capsys: pytest.CaptureFixture[str]
    ) -> None:
        db_path = resolve_store_path(_ACME)
        stores.close_all()
        db_path.unlink()  # the directory survives; this is the state the guard is for
        dump = tmp_path / "rows.json"
        dump.write_text(json.dumps(payload), encoding="utf-8")

        # An import that landed nothing is a failure, so a script chaining it with
        # `&&` must not read it as success.
        with pytest.raises(SystemExit) as exc:
            cc._memory_cmd(_ns(mem_action="import", file=str(dump), store=_ACME))
        assert exc.value.code == 1
        out = capsys.readouterr().out
        assert f"still has no {db_path.name}" in out
        # The whole point: the loss signal survives, so a later read still refuses.
        assert not db_path.exists()

    def test_the_refusal_leaves_the_read_guard_reporting_the_loss(
        self, seeded, stores, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """End to end, because the two guards only matter together."""
        db_path = resolve_store_path(_ACME)
        stores.close_all()
        db_path.unlink()
        dump = tmp_path / "rows.json"
        dump.write_text(json.dumps({"semantic": [None]}), encoding="utf-8")

        with pytest.raises(SystemExit):
            cc._memory_cmd(_ns(mem_action="import", file=str(dump), store=_ACME))
        capsys.readouterr()
        err = _refused(capsys, mem_action="export", output=None, store=_ACME)
        assert "refusing to create one on a read" in err

    def test_an_import_that_lands_one_row_keeps_the_database_it_created(
        self, seeded, stores, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The guard must not cost `import` the verb's whole purpose."""
        db_path = resolve_store_path(_ACME)
        stores.close_all()
        db_path.unlink()
        dump = tmp_path / "rows.json"
        dump.write_text(
            json.dumps({"semantic": [{"key": _ACME_KEY, "value": "kept"}, None]}), "utf-8"
        )

        cc._memory_cmd(_ns(mem_action="import", file=str(dump), store=_ACME))
        out = capsys.readouterr().out
        assert "still has no" not in out
        assert db_path.exists()
        assert _semantic_keys(_ACME) == [_ACME_KEY]

    def test_an_all_skipped_import_into_a_live_store_removes_nothing(
        self, seeded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Scoped to a database THIS import created, or it would delete real rows."""
        db_path = resolve_store_path(_ACME)
        dump = tmp_path / "rows.json"
        dump.write_text(json.dumps({"semantic": [None]}), encoding="utf-8")

        with pytest.raises(SystemExit) as exc:
            cc._memory_cmd(_ns(mem_action="import", file=str(dump), store=_ACME))
        assert exc.value.code == 1
        captured = capsys.readouterr()
        out = captured.out
        assert "no row in" in captured.err
        assert "still has no" not in out
        assert db_path.exists()
        assert _semantic_keys(_ACME) == [_ACME_KEY]

    def test_an_unreadable_file_is_one_line_and_creates_nothing(
        self, seeded, stores, tmp_path: Path, monkeypatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """`safe_read_file` re-raises OSError, so the refusal has to catch it.

        The error is injected, not made with ``chmod(0o000)``: on Windows ``os.chmod``
        only toggles the read-only flag, so the read would succeed there.
        """
        db_path = resolve_store_path(_ACME)
        stores.close_all()
        db_path.unlink()
        payload = tmp_path / "rows.json"
        payload.write_text("{}", encoding="utf-8")

        def refuse(_path: str) -> str:
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(cc, "safe_read_file", refuse)
        with pytest.raises(SystemExit) as exc:
            cc._memory_cmd(_ns(mem_action="import", file=str(payload), store=_ACME))
        assert exc.value.code == 1
        err = capsys.readouterr().err
        assert "could not be read as JSON" in err
        assert "Permission denied" in err
        assert not db_path.exists()


class TestCreationIsExclusivelyOwned:
    """The removal and the absence check have to be one hold, not two observations.

    Otherwise one import writes rows and another's empty-import cleanup removes the
    populated file. The other tests pass without the lock, so it needs its own check.
    """

    def _spy(self, monkeypatch) -> list[str]:
        """Record the order of lock entry, store writes and unlink."""
        events: list[str] = []
        real_lock = cc.memory_store_namespace_lock

        @contextlib.contextmanager
        def spy_lock(*a, **kw):
            events.append("lock-enter")
            with real_lock(*a, **kw):
                yield
            events.append("lock-exit")

        monkeypatch.setattr(cc, "memory_store_namespace_lock", spy_lock)
        real_unlink = Path.unlink

        def spy_unlink(self, *a, **kw):
            events.append("unlink")
            return real_unlink(self, *a, **kw)

        monkeypatch.setattr(Path, "unlink", spy_unlink)
        real_require = cc.require_memory_store

        def spy_require(*a, **kw):
            events.append("admit")
            return real_require(*a, **kw)

        monkeypatch.setattr(cc, "require_memory_store", spy_require)
        real_version = cc.memory_store_version

        def spy_version(*a, **kw):
            events.append("version")
            return real_version(*a, **kw)

        monkeypatch.setattr(cc, "memory_store_version", spy_version)
        real_open = cc.declared_store

        def spy_open(*a, **kw):
            store = real_open(*a, **kw)
            real_init = store.init

            def init() -> None:
                real_init()
                events.append("open")

            store.init = init
            return store

        monkeypatch.setattr(cc, "declared_store", spy_open)
        return events

    def test_the_empty_import_unlinks_inside_the_lock(
        self, seeded, stores, tmp_path: Path, monkeypatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        db_path = resolve_store_path(_ACME)
        stores.close_all()
        db_path.unlink()
        dump = tmp_path / "rows.json"
        dump.write_text(json.dumps({"semantic": [None]}), encoding="utf-8")
        events = self._spy(monkeypatch)

        with pytest.raises(SystemExit):
            cc._memory_cmd(_ns(mem_action="import", file=str(dump), store=_ACME))
        capsys.readouterr()

        assert "lock-enter" in events, events
        assert "unlink" in events, events
        # The ordering IS the property: an unlink after the release would be the same
        # unprotected window, so entry-before and exit-after are both asserted.
        assert events.index("lock-enter") < events.index("unlink") < events.index("lock-exit")
        # Admission and the version check must be INSIDE the hold too, or they answer
        # about a store a concurrent replace can swap out before the open.
        assert events.index("lock-enter") < events.index("admit") < events.index("lock-exit")
        assert events.index("lock-enter") < events.index("version") < events.index("lock-exit")

    def test_a_read_of_the_default_store_takes_no_namespace_lock(
        self, seeded, monkeypatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Scoped deliberately: only a named store's database is ever removed."""
        events = self._spy(monkeypatch)

        cc._memory_cmd(_ns(mem_action="export", output=None, store=None))
        capsys.readouterr()

        assert "lock-enter" not in events, events

    @pytest.mark.parametrize("verb", ["export", "carve"])
    def test_a_named_store_read_ends_its_hold_before_it_writes_its_output(
        self, verb: str, seeded, monkeypatch
    ) -> None:
        """The check and the open are one hold; writing the output is outside it.

        A reader that stops reading the output (a paused pager) must not keep another
        named-store operation waiting, so one started at the first write takes the lock.
        """
        import io
        import threading

        from kiro_crew.memory_stores import memory_store_namespace_lock

        events = self._spy(monkeypatch)
        taken, others = threading.Event(), []

        def other_operation() -> None:
            with memory_store_namespace_lock():
                taken.set()

        class PausedPager(io.StringIO):
            def write(self, text: str) -> int:
                if text.strip() and not others:
                    events.append("output")
                    others.append(threading.Thread(target=other_operation, daemon=True))
                    others[0].start()
                    events.append("free" if taken.wait(10) else "held")
                return super().write(text)

        out = PausedPager()
        read = (
            _carve_ns(_ACME) if verb == "carve" else _ns(mem_action=verb, output=None, store=_ACME)
        )
        try:
            with contextlib.redirect_stdout(out):
                cc._memory_cmd(read)
        finally:
            for other in others:
                other.join(30)
        assert out.getvalue().strip()
        assert events.index("lock-enter") < events.index("admit") < events.index("open")
        assert events.index("open") < events.index("lock-exit") < events.index("output")
        assert "free" in events, events


@pytest.mark.parametrize("verb", ["export", "carve"])
def test_a_read_racing_an_import_that_removes_its_empty_database_leaves_none(
    verb: str, seeded, stores, tmp_path: Path, monkeypatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The read's existence check, open and close are one hold with the import's removal.

    Forced order: the import has created the database and holds the lock; the read
    starts, and is let past its check only once the import has removed that file.
    """
    import threading

    db_path = resolve_store_path(_ACME)
    stores.close_all()
    db_path.unlink()
    dump = tmp_path / "rows.json"
    dump.write_text(json.dumps({"semantic": [None]}), encoding="utf-8")
    reached, removed, exits = threading.Event(), threading.Event(), []
    read = _carve_ns(_ACME) if verb == "carve" else _ns(mem_action=verb, output=None, store=_ACME)

    def run_read() -> None:
        try:
            cc._memory_cmd(read)
        except SystemExit as exc:
            exits.append(exc.code)

    racer = threading.Thread(target=run_read)
    real_lock, real_open = cc.memory_store_namespace_lock, cc.declared_store
    real_import = VectorMemoryStore.import_memory

    def watched_lock(*a: object, **kw: object) -> object:
        if threading.current_thread() is racer:
            reached.set()
        return real_lock(*a, **kw)

    def watched_open(*a: object, **kw: object) -> object:
        if threading.current_thread() is racer:
            # Past the existence check: wait for the import to remove the file.
            reached.set()
            assert removed.wait(30)
        return real_open(*a, **kw)

    def import_then_race(self: VectorMemoryStore, data: dict) -> dict:
        racer.start()
        assert reached.wait(30)
        return real_import(self, data)

    monkeypatch.setattr(cc, "memory_store_namespace_lock", watched_lock)
    monkeypatch.setattr(cc, "declared_store", watched_open)
    monkeypatch.setattr(VectorMemoryStore, "import_memory", import_then_race)
    with pytest.raises(SystemExit):
        cc._memory_cmd(_ns(mem_action="import", file=str(dump), store=_ACME))
    removed.set()
    racer.join(30)
    assert not racer.is_alive()
    capsys.readouterr()
    assert not db_path.exists()
    assert exits == [1]


class TestAFailedRemovalIsReportedAsOne:
    """The refusal is written from what the filesystem holds, not from intent.

    Removing the empty database is what restores the loss signal, so a removal that
    did not happen cannot be reported as one: the file is still there and a later
    read answers with no rows.
    """

    def test_an_unlink_that_fails_says_the_database_is_still_there(
        self, seeded, stores, tmp_path: Path, monkeypatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        db_path = resolve_store_path(_ACME)
        stores.close_all()
        db_path.unlink()
        dump = tmp_path / "rows.json"
        dump.write_text(json.dumps({"semantic": [None]}), encoding="utf-8")

        real_unlink = Path.unlink

        def refuse_once(self, *a, **kw):
            if self.name == db_path.name:
                raise OSError(16, "Device or resource busy")
            return real_unlink(self, *a, **kw)

        monkeypatch.setattr(Path, "unlink", refuse_once)
        with pytest.raises(SystemExit) as exc:
            cc._memory_cmd(_ns(mem_action="import", file=str(dump), store=_ACME))
        assert exc.value.code == 1
        out = capsys.readouterr().out

        assert "could NOT be removed" in out
        assert "Remove" in out and str(db_path) in out
        # The false claim is the defect being pinned, so assert it is absent.
        assert "was removed" not in out
        assert db_path.exists()


class TestCleanupTouchesOnlyWhatThisImportCreated:
    """`memory.db-*` is not a set of files this code owns.

    An operator's preserved ``memory.db-recovery`` matches that glob exactly as
    SQLite's own ``-wal`` and ``-shm`` do, so undoing an empty import must not sweep
    it away: that copy is the thing a restore would read.
    """

    def test_a_preserved_recovery_sidecar_survives_the_cleanup(
        self, seeded, stores, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        db_path = resolve_store_path(_ACME)
        stores.close_all()
        db_path.unlink()
        recovery = db_path.parent / (db_path.name + "-recovery")
        recovery.write_bytes(b"operator's copy")
        dump = tmp_path / "rows.json"
        dump.write_text(json.dumps({"semantic": [None]}), encoding="utf-8")

        with pytest.raises(SystemExit):
            cc._memory_cmd(_ns(mem_action="import", file=str(dump), store=_ACME))
        out = capsys.readouterr().out

        assert f"still has no {db_path.name}" in out
        assert not db_path.exists()
        # The point of the test: the file the operator kept is still readable.
        assert recovery.exists()
        assert recovery.read_bytes() == b"operator's copy"


class TestFacetsDroppedOnImportAreReported:
    """An import writes no facets, so the drop has to be said out loud.

    An export's rows carry scope, surface, crew, session_key and derived_from (a V2
    store's from the canonical relation, a named V1 store's copied on from
    ``memory_items``), and ``import_memory`` writes none of them. The rows still land
    -- that is what makes a V1 store the recovery destination -- but an operation
    reporting only success would make the attribution loss invisible.
    """

    def test_a_facet_bearing_payload_reports_the_attribution_the_import_drops(
        self, seeded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        dump = tmp_path / "rows.json"
        dump.write_text(
            json.dumps(
                {
                    "semantic": [
                        {"key": "pref.k1", "value": "v1", "scope": "repo:x", "crew": "acme"},
                        {"key": "pref.k2", "value": "v2"},
                    ]
                }
            ),
            encoding="utf-8",
        )

        cc._memory_cmd(_ns(mem_action="import", file=str(dump), store=_BETA))
        out = capsys.readouterr().out

        assert "Import complete:" in out
        # One row carried facets, not both: the count is the load-bearing part.
        assert "1 payload row(s) carried carve facets" in out
        assert "the export file still holds it" in out

    @pytest.mark.parametrize(
        "facets",
        [{}, dict.fromkeys(cc._IMPORT_FACET_KEYS, "")],
        ids=["no-facet-keys", "every-facet-empty"],
    )
    def test_a_payload_without_facets_says_nothing(
        self, seeded, tmp_path: Path, capsys: pytest.CaptureFixture[str], facets: dict
    ) -> None:
        """Control: the note must not fire on an ordinary V1-to-V1 copy.

        A named V1 store's export writes every facet key, ``""`` on a row no writer
        stamped, and an empty facet attributes nothing.
        """
        dump = tmp_path / "rows.json"
        row = {"key": "pref.k1", "value": "v1", **facets}
        dump.write_text(json.dumps({"semantic": [row]}), "utf-8")

        cc._memory_cmd(_ns(mem_action="import", file=str(dump), store=_BETA))
        out = capsys.readouterr().out

        assert "Import complete:" in out
        assert "carried carve facets" not in out

    def test_the_facet_key_list_matches_the_schema(self) -> None:
        """The constant is spelled out to keep `memory_schema` off the boot path.

        That trade only holds if drift is caught, so this is the check that catches
        it: a sixth facet added to the schema fails here rather than going silently
        unreported by the import.
        """
        from kiro_crew import memory_schema

        assert cc._IMPORT_FACET_KEYS == tuple(memory_schema.FACET_NAMES)


class TestASkippedRowIsExplained:
    """A skip names the rule it broke, and an import that landed nothing exits 1."""

    def test_a_file_that_is_not_an_export_is_refused(
        self, seeded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        dump = tmp_path / "rows.json"
        dump.write_text(json.dumps({"hello": 1}), encoding="utf-8")
        err = _refused(capsys, mem_action="import", file=str(dump), store=_BETA)
        assert "is not a Kiro Crew memory export" in err
        assert _semantic_keys(_BETA) == []

    def test_every_row_skipped_names_the_prefixes_and_exits_one(
        self, seeded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        dump = tmp_path / "rows.json"
        dump.write_text(json.dumps({"semantic": [{"key": "k1", "value": "v1"}]}), "utf-8")
        with pytest.raises(SystemExit) as exc:
            cc._memory_cmd(_ns(mem_action="import", file=str(dump), store=_BETA))
        assert exc.value.code == 1
        out, err = capsys.readouterr()
        assert "Skipped:  1" in out
        assert "Skipped 1 row(s)" in err
        assert "pref.*" in err and "confidence" in err and "kirocrew -v memory import" in err
        assert "Error: no row in" in err
        assert _semantic_keys(_BETA) == []

    def test_a_partial_import_explains_the_skip_and_exits_zero(
        self, seeded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        dump = tmp_path / "rows.json"
        rows = [{"key": _BETA_KEY, "value": "x"}, {"key": "k1", "value": "v1"}]
        dump.write_text(json.dumps({"semantic": rows}), "utf-8")
        cc._memory_cmd(_ns(mem_action="import", file=str(dump), store=_BETA))
        out, err = capsys.readouterr()
        assert "Semantic: 1" in out
        assert "Skipped 1 row(s)" in err
        assert "Error:" not in err
        assert _semantic_keys(_BETA) == [_BETA_KEY]

    def test_re_importing_stored_episodes_lands_none_and_exits_one(
        self, seeded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        dump = tmp_path / "rows.json"
        episodes = [{"text": "the deploy runs every friday afternoon"}]
        dump.write_text(json.dumps({"episodic": episodes * 2}), "utf-8")
        cc._memory_cmd(_ns(mem_action="import", file=str(dump), store=_BETA))
        out, err = capsys.readouterr()
        assert "Episodic: 1" in out and "Skipped:  1" in out
        assert "Error:" not in err
        dump.write_text(json.dumps({"episodic": episodes}), "utf-8")
        with pytest.raises(SystemExit) as exc:
            cc._memory_cmd(_ns(mem_action="import", file=str(dump), store=_BETA))
        assert exc.value.code == 1
        err = capsys.readouterr().err
        assert "the store already holds it" in err and "Error: no row in" in err

    def test_every_episode_rejected_exits_one(
        self, seeded, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        dump = tmp_path / "rows.json"
        dump.write_text(json.dumps({"episodic": [{"text": "tiny"}, None]}), "utf-8")
        with pytest.raises(SystemExit) as exc:
            cc._memory_cmd(_ns(mem_action="import", file=str(dump), store=_BETA))
        assert exc.value.code == 1
        err = capsys.readouterr().err
        assert "Skipped 2 row(s)" in err and "Error: no row in" in err
        assert '"text" of 10 to 2000 characters' in err


class TestAnInterruptedImportIsReportedNotDeleted:
    """The cleanup runs on every exit, and an abort is not a claim that nothing landed.

    An interrupt during ``init()`` or the write loop leaves the same empty database a
    completed empty import would, so a cleanup that only ran on the success path never
    saw it. But rows may have been committed before the abort, so that path reports
    what is there instead of deleting it.
    """

    def test_an_interrupted_import_leaves_the_database_and_says_so(
        self, seeded, stores, tmp_path: Path, monkeypatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        db_path = resolve_store_path(_ACME)
        stores.close_all()
        db_path.unlink()
        dump = tmp_path / "rows.json"
        dump.write_text(json.dumps({"semantic": [{"key": "k", "value": "v"}]}), "utf-8")

        real_import = cc.VectorMemoryStore.import_memory

        def interrupted(self, data):  # the abort lands after the store exists
            real_import(self, data)
            raise KeyboardInterrupt

        monkeypatch.setattr(cc.VectorMemoryStore, "import_memory", interrupted)
        with pytest.raises(KeyboardInterrupt):
            cc._memory_cmd(_ns(mem_action="import", file=str(dump), store=_ACME))
        out = capsys.readouterr().out

        assert "did not finish" in out
        assert str(db_path) in out
        # Rows written before the abort must survive, so the file stays.
        assert db_path.exists()

    def test_an_interrupt_during_init_removes_the_database_it_created(
        self, seeded, stores, tmp_path: Path, monkeypatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A failure before the write loop is a PROVABLE zero, so the file goes.

        `init()` is itself a creation step, and nothing can have been imported when it
        raises -- which is what separates this from an abort inside the write loop.
        """
        db_path = resolve_store_path(_ACME)
        stores.close_all()
        db_path.unlink()
        dump = tmp_path / "rows.json"
        dump.write_text(json.dumps({"semantic": [{"key": "k", "value": "v"}]}), "utf-8")

        real_init = cc.VectorMemoryStore.init

        def interrupted_init(self, *a, **kw):
            real_init(self, *a, **kw)  # the file exists by the time this returns
            raise KeyboardInterrupt

        monkeypatch.setattr(cc.VectorMemoryStore, "init", interrupted_init)
        with pytest.raises(KeyboardInterrupt):
            cc._memory_cmd(_ns(mem_action="import", file=str(dump), store=_ACME))
        out = capsys.readouterr().out

        assert f"still has no {db_path.name}" in out
        assert "did not finish" not in out
        assert not db_path.exists()

    def test_an_empty_store_name_is_refused_and_never_falls_back(
        self, seeded, stores, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """`--store ''` is a mistake to report, not a request for the default store.

        A shell expanding an unset variable produces it, and defaulting a WRITE on it
        would land another store's rows in the default one.
        """
        dump = tmp_path / "rows.json"
        dump.write_text(json.dumps({"semantic": [{"key": "intruder", "value": "v"}]}), "utf-8")
        before = _semantic_keys(DEFAULT_MEMORY_STORE)

        for verb, kwargs in (
            ("import", {"file": str(dump)}),
            ("export", {"file": str(tmp_path / "out.json")}),
        ):
            err = _refused(capsys, mem_action=verb, store="", **kwargs)
            assert "invalid memory store name" in err, verb
            assert "empty" in err, verb

        assert _semantic_keys(DEFAULT_MEMORY_STORE) == before
        assert "intruder" not in _semantic_keys(DEFAULT_MEMORY_STORE)
        assert not (tmp_path / "out.json").exists()


_ALICE = "member-alice"
_ALICE_KEY = "pref.editor"
_ALICE_CREW = "finance"


@pytest.fixture
def member_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stores):
    """A REAL V2 member store holding facet-stamped rows, beside a populated default store.

    The seed handle is closed before the verb runs (one store per file). The default
    store's row is the bystander a read from the wrong file would show.
    """
    from member_memory_helpers import forget_declared_stores, write_member_home

    from kiro_crew import memory_schema

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    write_member_home(tmp_path, "alice")
    forget_declared_stores(monkeypatch)
    alice = open_member_database(resolve_store_path(_ALICE), member_id="alice", store_id=_ALICE)
    try:
        facets = memory_schema.MemoryFacets(crew=_ALICE_CREW)
        assert alice.set_semantic(_ALICE_KEY, "vim", 1.0, "user_explicit", facets=facets) is None
        assert alice.write_episodic(_ACME_EPISODE, source="test", facets=facets) is True
    finally:
        alice.close()
    stores(resolve_store_path(DEFAULT_MEMORY_STORE)).set_semantic(
        _GLOBAL_KEY, "in-the-default-store", 0.9, "test"
    )
    stores.close_all()
    return tmp_path


def _carve_ns(store: str | None, **overrides: object) -> argparse.Namespace:
    from kiro_crew import memory_schema

    fields: dict[str, object] = {facet: None for facet in memory_schema.FACET_NAMES}
    fields.update(mem_action="carve", store=store, kind=None, count_by=None, limit=50, offset=0)
    fields.update(overrides)
    return _ns(**fields)


class TestAMemberStoreIsOpenedThroughMemberAdmission:
    """``carve --store`` and ``export --store`` on a V2 member store.

    A bare ``VectorMemoryStore(...).init()`` refuses every member database
    ("Private memory requires canonical member admission"), so both verbs open a
    named store through ``declared_store``, the opener the dashboard reaches through
    ``ContextBuilder.ensure_store``. V2 member stores are the stores facets exist for.
    """

    def test_carve_counts_a_member_store(self, member_home, capsys) -> None:
        cc._memory_cmd(_carve_ns(_ALICE, count_by="crew"))
        assert f"{_ALICE_CREW}: 2" in capsys.readouterr().out

    def test_carve_lists_a_member_stores_rows_with_their_axes(self, member_home, capsys) -> None:
        cc._memory_cmd(_carve_ns(_ALICE, crew=_ALICE_CREW))
        out = capsys.readouterr().out
        assert _ALICE_KEY in out and _ACME_EPISODE in out
        assert f"crew={_ALICE_CREW}" in out
        assert _GLOBAL_KEY not in out

    def test_export_reads_the_member_stores_rows_and_not_the_default_stores(
        self, member_home, capsys
    ) -> None:
        cc._memory_cmd(_ns(mem_action="export", output=None, store=_ALICE))
        payload = json.loads(capsys.readouterr().out)
        assert [row["key"] for row in payload["semantic"]] == [_ALICE_KEY]
        assert [row["text"] for row in payload["episodic"]] == [_ACME_EPISODE]
        # The canonical relation, so the attribution comes out with the rows.
        assert {row["crew"] for row in payload["episodic"]} == {_ALICE_CREW}

    def test_the_opener_binds_a_v2_declaration_and_leaves_v1_alone(self, member_home) -> None:
        """The choice itself, pinned without opening anything."""
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.vector_memory import declared_store

        cfg = KiroCrewConfig.load()
        member = declared_store(resolve_store_path(_ALICE), store_id=_ALICE, config=cfg)
        default = declared_store(
            resolve_store_path(DEFAULT_MEMORY_STORE), store_id=DEFAULT_MEMORY_STORE, config=cfg
        )
        assert member._member_identity == ("alice", _ALICE)
        assert default._member_identity is None

    def test_a_default_entry_marked_v2_still_opens_the_global_store_as_v1(
        self, member_home, capsys
    ) -> None:
        """The global store is never a member store, whatever its entry says.

        ``memory_store_version`` answers 1 for ``default`` without reading the
        entry, so a hand-edited ``memory_version: 2`` on it must not send the
        operator's own memory through member admission.
        """
        config_path = member_home / "config.json"
        payload = json.loads(config_path.read_text(encoding="utf-8"))
        payload["memory_stores"][DEFAULT_MEMORY_STORE] = {
            "memory_version": 2,
            "owner_member_id": "alice",
        }
        config_path.write_text(json.dumps(payload), encoding="utf-8")
        loader_mod._invalidate_config_cache()

        cc._memory_cmd(_ns(mem_action="export", output=None, store=None))
        assert [row["key"] for row in json.loads(capsys.readouterr().out)["semantic"]] == [
            _GLOBAL_KEY
        ]


class TestARefusalIsOneLineNotATraceback:
    """Whatever an opener still raises reaches the operator as one line, exit 1.

    Admission settles the ordinary refusals before anything opens, so what remains
    is what an opener raises past it: a member database that changed between
    admission and the open, the startup barrier, or a file SQLite cannot read.
    """

    def test_a_member_admission_refusal_from_the_open_is_reported(
        self, member_home, monkeypatch, capsys
    ) -> None:
        """The refusal a bare V1 ``init()`` raises on a member database."""

        def refuse(self) -> None:
            raise ValueError("Private memory requires canonical member admission")

        monkeypatch.setattr(VectorMemoryStore, "init", refuse)
        for args in (
            _carve_ns(_ALICE, count_by="crew"),
            _ns(mem_action="export", output=None, store=_ALICE),
        ):
            with pytest.raises(SystemExit) as exited:
                cc._memory_cmd(args)
            assert exited.value.code == 1, args.mem_action
            captured = capsys.readouterr()
            assert captured.err == (
                "Error: Private memory requires canonical member admission\n"
            ), args.mem_action
            assert '"semantic"' not in captured.out

    def test_a_corrupt_database_is_reported_rather_than_raised(self, member_home, capsys) -> None:
        """A real SQLite error, not a stand-in: the default store's file is not a database."""
        db_path = resolve_store_path(DEFAULT_MEMORY_STORE)
        db_path.write_bytes(b"this is not a sqlite database" * 64)

        with pytest.raises(SystemExit) as exited:
            cc._memory_cmd(_ns(mem_action="list"))
        assert exited.value.code == 1
        err = capsys.readouterr().err
        assert err.startswith("Error: ") and "Traceback" not in err
        # Reported, never repaired: the bytes the operator would recover from stay put.
        assert db_path.read_bytes().startswith(b"this is not a sqlite database")

    @pytest.mark.parametrize("from_backup", [None, "no-such-backup.db"])
    def test_a_restore_with_no_backup_is_reported(
        self, seeded, stores, tmp_path, capsys, from_backup
    ) -> None:
        """No backup yet, or ``--from`` naming a missing file, is one line and exit 1."""
        stores.close_all()
        chosen = str(tmp_path / from_backup) if from_backup else None
        args = _ns(mem_action="restore", store=None, from_backup=chosen, cancel_pending=False)
        try:
            cc._memory_cmd(args)
            outcome = "returned"
        except SystemExit as exited:
            outcome = f"exit {exited.code}"
        except Exception as exc:  # report the escaped type instead of erroring
            outcome = f"uncaught {type(exc).__name__}: {exc}"
        assert outcome == "exit 1"
        out, err = capsys.readouterr()
        assert out == ""
        assert err.startswith("Error: ") and "backup" in err
        assert err.count("\n") == 1 and "Traceback" not in err

    def test_cancel_for_an_undeclared_store_logs_no_traceback(
        self, seeded, caplog: pytest.LogCaptureFixture, capsys
    ) -> None:
        # The CLI's console handler shows WARNING records on stderr, so a logged
        # resolution failure would print a traceback above the one-line refusal.
        caplog.set_level("WARNING")
        args = _ns(mem_action="restore", store="nosuch", from_backup=None, cancel_pending=True)
        with pytest.raises(SystemExit) as exc:
            cc._memory_cmd(args)
        assert exc.value.code == 1
        assert "Cancel requires an available memory store" in capsys.readouterr().err
        assert [r.getMessage() for r in caplog.records if r.exc_info] == []


class TestAVerbThatDidNothingExitsOne:
    """``backups --store`` and ``retired --restore`` exit 1 when nothing they were
    asked for exists, like ``memory forget`` on an absent key. The found case stays
    exit 0 with its old output, so a script that already works keeps working."""

    def test_backups_for_an_unknown_store_exits_one(
        self, seeded, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with pytest.raises(SystemExit) as exc:
            cc._memory_cmd(_ns(mem_action="backups", store="nosuch"))
        assert exc.value.code == 1
        assert capsys.readouterr().out == "nosuch: not a declared memory store\n"

    def test_backups_for_an_unknown_store_logs_no_traceback(
        self, seeded, caplog: pytest.LogCaptureFixture
    ) -> None:
        # The CLI's console handler shows WARNING records on stderr, so a logged
        # resolution failure would print a traceback above the one-line answer.
        caplog.set_level("WARNING")
        with pytest.raises(SystemExit):
            cc._memory_cmd(_ns(mem_action="backups", store="nosuch"))
        assert [r.getMessage() for r in caplog.records if r.exc_info] == []

    def test_backups_for_a_declared_store_exits_zero(
        self, seeded, capsys: pytest.CaptureFixture[str]
    ) -> None:
        cc._memory_cmd(_ns(mem_action="backups", store=_ACME))
        assert capsys.readouterr().out == f"{_ACME}:\n  (no backups yet)\n"

    def test_restoring_a_missing_retired_id_exits_one(
        self, seeded, stores, capsys: pytest.CaptureFixture[str]
    ) -> None:
        stores.close_all()
        with pytest.raises(SystemExit) as exc:
            cc._memory_cmd(_ns(mem_action="retired", restore_id="no-such-id", limit=20))
        assert exc.value.code == 1
        assert capsys.readouterr().out == "Not found, or already active.\n"

    def test_restoring_a_found_retired_id_exits_zero(
        self, seeded, stores, monkeypatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        stores.close_all()
        asked: list[str] = []

        def found(self, mem_id: str, source: str = "user_explicit") -> bool:
            asked.append(mem_id)
            return True

        monkeypatch.setattr(VectorMemoryStore, "restore_episodic", found)
        cc._memory_cmd(_ns(mem_action="retired", restore_id="ep-1", limit=20))
        assert asked == ["ep-1"]
        assert capsys.readouterr().out == "Restored.\n"
