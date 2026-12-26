"""The copy that leaves the host is redacted; the copy on local disk is not.

A local bundle sits on the machine that already holds these secrets, and redacting it would
destroy the only copy that restores complete. ``snapshot.prepare_redacted_copy`` makes the
separate copy an off-host sender consumes; the destination belongs to the AWS Control app.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import random
import tarfile
from array import array
from contextlib import closing, nullcontext
from pathlib import Path

import pytest
from redaction_structured_cases import github_classic

from conftest import requires_symlinks
from kiro_crew import security
from kiro_crew import snapshot as snap
from kiro_crew import snapshot_redact
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.platform import build_default_context
from kiro_crew.platform.context import scoped_context

# A checksummed GitHub token: an AWS key ID is an Identifier and stays visible.
_TOKEN = github_classic(seed=11)
#: A token pasted into memory, a second value the redaction must reach.
_MEMORY_KEY = github_classic(seed=12)


def _real_db(path: Path, secret: str | None = None) -> bytes:
    conn = snap.sqlite3.connect(str(path))
    conn.execute("CREATE TABLE semantic_memory (key, value_json)")
    conn.execute("INSERT INTO semantic_memory VALUES (?, ?)", ("note", secret or "nothing secret"))
    conn.commit()
    conn.close()
    return path.read_bytes()


TOKEN = "8412345678:AAH9xSECRETtokenvalue_here12345"


@pytest.fixture(autouse=True)
def opted_in(monkeypatch):
    """Outbound redaction is OFF by default, so these tests must ask for it.

    Redaction is an opt-in the operator sets, so a test of the redaction PASS has to turn
    it on the way an operator would. `TestTheOptOut` patches this same function in its own
    bodies, which runs after this fixture and therefore still wins.
    """
    monkeypatch.setattr(snapshot_redact, "outbound_redaction_enabled", lambda: True)


@pytest.fixture
def bundle(tmp_path):
    """A written archive carrying a bot token in config and a key inside memory."""
    payload = tmp_path / "kirocrew-snapshot-20260101T000000Z"
    payload.mkdir(parents=True)
    (payload / "config.json").write_text(
        json.dumps({"telegram": {"bot_token": TOKEN}}), encoding="utf-8"
    )
    (payload / "memory.db").write_bytes(
        _real_db(tmp_path / "src.db", f"my key is {_MEMORY_KEY} ok")
    )
    (payload / "memory_index.db").write_bytes(_real_db(tmp_path / "idx.db"))
    (payload / "MANIFEST.json").write_text(
        json.dumps({"version": 3, "components": {"memory": "unresolved"}}),
        encoding="utf-8",
    )
    out = tmp_path / "kirocrew-snapshot-20260101T000000Z.tar.gz"
    with tarfile.open(out, "w:gz") as tf:
        tf.add(str(payload), arcname=payload.name)
    return out


@pytest.fixture
def workdir(tmp_path):
    """A caller-owned directory the redacted copy is written inside."""
    d = tmp_path / "work"
    d.mkdir()
    return d


def _prepare(bundle: Path, workdir: Path):
    """Drive redaction through the surviving seam and return the redacted copy's path."""
    return snap.prepare_redacted_copy(bundle, workdir, ["memory"])


def _read_member(archive: Path, suffix: str) -> bytes:
    with tarfile.open(archive) as tf:
        for m in tf.getmembers():
            if m.name.endswith(suffix):
                f = tf.extractfile(m)
                assert f is not None
                return f.read()
    raise AssertionError(f"{suffix} not found in {archive}")


def _member_names(archive: Path) -> list[str]:
    with tarfile.open(archive) as tf:
        return tf.getnames()


def _bundle_with(tmp_path: Path, extra: dict[str, bytes]) -> Path:
    """A minimal valid bundle carrying *extra* entries alongside a real manifest."""
    payload = tmp_path / "kirocrew-snapshot-20260101T000000Z"
    payload.mkdir(parents=True)
    (payload / "MANIFEST.json").write_text(
        json.dumps({"version": 3, "components": {"memory": "unresolved"}}), encoding="utf-8"
    )
    (payload / "memory.db").write_bytes(_real_db(tmp_path / "m.db"))
    for name, data in extra.items():
        target = payload / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    out = tmp_path / "kirocrew-snapshot-20260101T000000Z.tar.gz"
    with tarfile.open(out, "w:gz") as tf:
        tf.add(str(payload), arcname=payload.name)
    return out


class TestTheOutboundCopyIsRedacted:
    def test_the_token_does_not_leave_the_host(self, bundle, workdir, capsys):
        redacted = _prepare(bundle, workdir)
        out = capsys.readouterr().out
        assert redacted is not None, out
        assert TOKEN not in _read_member(redacted, "config.json").decode("utf-8")

    def test_a_key_pasted_into_memory_does_not_leave_either(self, bundle, workdir, capsys):
        redacted = _prepare(bundle, workdir)
        assert redacted is not None, capsys.readouterr().out
        assert _MEMORY_KEY.encode() not in _read_member(redacted, "memory.db")

    def test_the_redacted_database_is_still_a_database(self, bundle, workdir, tmp_path, capsys):
        """The whole reason redaction goes through SQL instead of over the bytes."""
        redacted = _prepare(bundle, workdir)
        assert redacted is not None, capsys.readouterr().out
        restored = tmp_path / "roundtrip.db"
        restored.write_bytes(_read_member(redacted, "memory.db"))
        conn = snap.sqlite3.connect(str(restored))
        assert conn.execute("PRAGMA integrity_check;").fetchone()[0] == "ok"
        assert conn.execute("SELECT count(*) FROM semantic_memory").fetchone()[0] == 1
        conn.close()

    def test_the_local_bundle_is_left_unredacted(self, bundle, workdir, capsys):
        redacted = _prepare(bundle, workdir)
        assert redacted is not None, capsys.readouterr().out
        assert TOKEN in _read_member(bundle, "config.json").decode(
            "utf-8"
        ), "the local archive was modified -- it must stay restorable"

    def test_the_redacted_copy_lives_in_the_caller_workdir(self, bundle, workdir, capsys):
        """The seam writes the copy inside the directory the caller controls and removes."""
        redacted = _prepare(bundle, workdir)
        assert redacted is not None, capsys.readouterr().out
        assert workdir in redacted.parents, redacted
        assert redacted != bundle

    def test_it_reports_what_it_changed(self, bundle, workdir, capsys):
        _prepare(bundle, workdir)
        out = capsys.readouterr().out
        assert "Redacted the outbound copy" in out, out
        assert "config.json" in out, out
        assert "still restores complete" in out, out


class TestRedactionFailureRefusesRatherThanLeaking:
    def test_a_pass_that_cannot_run_prepares_nothing(self, bundle, workdir, monkeypatch):
        """An IO failure inside the pass is a refusal, not a traceback or a silent pass.

        A traceback would leave the operator unable to tell a crash from a leak, and
        "could not redact" must never fall through to "send it unredacted".
        """

        def boom(*_a, **_k):
            raise OSError("no space left on device")

        monkeypatch.setattr(snapshot_redact, "redact_bundle_for_egress", boom)
        with pytest.raises(snap.RedactionFailed) as e:
            _prepare(bundle, workdir)
        assert "no space left on device" in str(e.value)

    def test_an_unreadable_bundle_refuses_with_a_reason(self, tmp_path, workdir):
        """Refused before redaction is even reached, by the re-read guard.

        Asserted as a refusal rather than a message, because which guard catches it is an
        ordering detail; that nothing usable is produced is the property.
        """
        broken = tmp_path / "kirocrew-snapshot-20260101T000000Z.tar.gz"
        broken.write_bytes(b"not a tarball")
        with pytest.raises(snap.RedactionFailed):
            _prepare(broken, workdir)


class TestTheProductsOwnKnowledgeLibraryCanLeave:
    """The library is made by its own class, so a table or trigger it gains is judged here."""

    LIBRARY = "workspace/knowledge/knowledge.db"
    WRITERS = "SELECT entity_id, audience FROM entity_text_writers"

    @pytest.fixture
    def library(self, tmp_path, opened):
        """Opens the library at a path, or the live one, and closes it after the test."""
        from kiro_crew.knowledge.store import KnowledgeStore

        def _open(path: Path = tmp_path / "live.db"):
            return opened(KnowledgeStore(str(path)))

        return _open

    @pytest.fixture
    def staged(self, tmp_path, library):
        """Copies the live library, with a token in it, as a snapshot does."""

        def _stage(rel: str = self.LIBRARY, *, script: str = "") -> Path:
            store = library()
            store.ensure_fts_index_current()
            store.add_item("東京都", f"key {_TOKEN} here", "note")
            store.db.execute("UPDATE items SET embedding_sig = ?", (f"sig {_TOKEN}",))
            store.db.execute(
                "INSERT INTO entities (id, name, entity_type, description, created_at, "
                "updated_at) VALUES ('e1', 'n', 'x', ?, 'now', 'now')",
                (f"about {_TOKEN}",),
            )
            store.db.execute("INSERT INTO entity_text_writers VALUES ('e1', 'bot:one')")
            store.db.executescript(script)
            staged = tmp_path / "stage" / rel
            staged.parent.mkdir(parents=True)
            with closing(snap.sqlite3.connect(str(staged))) as copy:
                store.db.backup(copy)
            return staged

        return _stage

    @staticmethod
    def _schema(db: Path) -> list[tuple]:
        with closing(snap.sqlite3.connect(str(db))) as conn:
            return conn.execute(
                "SELECT type, name, sql FROM sqlite_schema ORDER BY name"
            ).fetchall()

    def test_it_is_redacted_and_opens_as_a_whole_library(self, tmp_path, library, staged):
        db = staged()
        schema = self._schema(db)

        snapshot_redact.redact_bundle_for_egress(tmp_path / "stage")

        assert _TOKEN.encode() not in db.read_bytes()
        assert self._schema(db) == schema, "nothing is taken out of the copy"
        store = library(db)
        assert store.db.execute("SELECT count(*) FROM items").fetchone()[0] == 1
        assert [tuple(row) for row in store.db.execute(self.WRITERS)] == [("e1", "bot:one")]

    def test_a_cjk_word_inside_a_run_is_still_found(self, tmp_path, library, staged):
        db = staged()
        assert len(library().search_items_fts("東京")) == 1

        snapshot_redact.redact_bundle_for_egress(tmp_path / "stage")

        assert len(library(db).search_items_fts("東京")) == 1

    def test_the_same_library_under_the_operators_own_path_refuses(self, tmp_path, staged):
        staged("workspace/mine/knowledge.db")
        with pytest.raises(snapshot_redact.OpaqueFilesPresent):
            snapshot_redact.redact_bundle_for_egress(tmp_path / "stage")

    @pytest.mark.parametrize(
        "changed",
        [
            "CREATE TRIGGER clobber AFTER UPDATE ON items BEGIN UPDATE notes SET n = 'x'; END",
            "CREATE TRIGGER clobber AFTER UPDATE ON vector_generation BEGIN DELETE FROM notes; END",
            "DROP TRIGGER vector_gen_items_upd; CREATE TRIGGER vector_gen_items_upd "
            "AFTER UPDATE ON items BEGIN UPDATE notes SET n = 'x'; END",
            "ALTER TABLE vector_generation ADD COLUMN mine",
            "ALTER TABLE entity_text_writers ADD COLUMN mine",
            "ALTER TABLE entity_text_writers ADD COLUMN mine AS (entity_id || audience)",
            "CREATE INDEX mine ON entity_text_writers (entity_id || audience)",
            "CREATE TRIGGER mine AFTER INSERT ON entity_text_writers BEGIN SELECT 1; END",
            "CREATE TABLE mine (k TEXT PRIMARY KEY) WITHOUT ROWID",
        ],
    )
    def test_anything_the_library_did_not_make_there_refuses(self, tmp_path, staged, changed):
        staged(script=f"CREATE TABLE notes (n); {changed};")
        with pytest.raises(snapshot_redact.PayloadDatabaseUnprovable):
            snapshot_redact.redact_bundle_for_egress(tmp_path / "stage")

    @pytest.mark.parametrize(
        "value", [f"bot:{_TOKEN}", _TOKEN.encode(), b"plain bytes", "bot\x00one"]
    )
    def test_a_writer_that_is_not_clean_text_refuses(self, tmp_path, library, staged, value):
        store = library()
        store.db.execute("INSERT INTO entity_text_writers VALUES ('e2', ?)", (value,))
        store.db.commit()
        staged()
        with pytest.raises(snapshot_redact.PayloadDatabaseUnprovable):
            snapshot_redact.redact_bundle_for_egress(tmp_path / "stage")

    def test_a_token_a_trigger_copies_into_the_writers_refuses(self, tmp_path, staged):
        """The table is read again after the rows that feed it were rewritten."""
        staged(
            script="CREATE TRIGGER keep AFTER UPDATE OF content ON items BEGIN "
            "INSERT INTO entity_text_writers VALUES ('e3', OLD.content); END;"
        )
        with pytest.raises(snapshot_redact.PayloadDatabaseUnprovable):
            snapshot_redact.redact_bundle_for_egress(tmp_path / "stage")

    @pytest.mark.parametrize("version", [1, 7])
    def test_another_index_of_that_name_keeps_its_version(self, tmp_path, version):
        db = tmp_path / "stage" / self.LIBRARY
        db.parent.mkdir(parents=True)
        with closing(snap.sqlite3.connect(str(db))) as conn:
            conn.executescript(
                "CREATE VIRTUAL TABLE items_fts USING fts5(title); "
                f"PRAGMA user_version = {version};"
            )

        snapshot_redact.redact_bundle_for_egress(tmp_path / "stage")

        with closing(snap.sqlite3.connect(str(db))) as conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == version

    def test_the_index_of_a_newer_version_refuses_and_says_so(self, tmp_path, staged):
        staged(script="PRAGMA user_version = 99;")

        with pytest.raises(snapshot_redact.PayloadDatabaseUnprovable) as refused:
            snapshot_redact.redact_bundle_for_egress(tmp_path / "stage")

        assert "written by a newer Kiro Crew" in str(refused.value.details)


class TestBytecodeCachesDoNotStopTheCopy:
    CACHE = "skills/x/scripts/__pycache__/run.cpython-312.pyc"
    SCRIPT = {"skills/x/scripts/run.py": b"print(1)\n"}
    BYTECODE = b"\xcb\r\r\n\x00\x00"

    @pytest.mark.parametrize(
        "name",
        [
            "run.cpython-312.pyc",
            "run.cpython-313t.pyc",
            "run.pypy310.pyc",
            "run.cpython-312.opt-2.pyc",
            "run.cpython-312-pytest-8.3.2.pyc",
            "run.cpython-312-pytest-9.0.0rc1.pyc",
            "sync.jobs.cpython-312.pyc",
        ],
    )
    def test_a_cache_beside_its_script_is_left_out_and_named(self, tmp_path, workdir, name):
        cache = f"skills/x/scripts/__pycache__/{name}"
        script = "skills/x/scripts/sync.jobs.py"
        source = _bundle_with(tmp_path, {**self.SCRIPT, script: b"", cache: self.BYTECODE})

        copy, _report = snap.redacted_bundle_copy(source, workdir)

        names = _member_names(copy)
        assert any(n.endswith("scripts/run.py") for n in names)
        assert not any(n.endswith(".pyc") for n in names)
        assert json.loads(_read_member(copy, "MANIFEST.json"))["redaction"]["dropped"] == [
            "Python cache files (1)"
        ]
        assert any(n.endswith(".pyc") for n in _member_names(source)), "only the copy changes"

    def test_the_report_counts_the_caches_and_not_their_folder(self, tmp_path, workdir):
        folder = "skills/x/scripts/__pycache__"
        files = {
            **self.SCRIPT,
            self.CACHE: self.BYTECODE,
            f"{folder}/run.cpython-313.pyc": self.BYTECODE,
            f"{folder}/notes.txt": b"mine\n",
        }

        copy, report = snap.redacted_bundle_copy(_bundle_with(tmp_path, files), workdir)

        assert any(n.endswith("__pycache__/notes.txt") for n in _member_names(copy))
        assert report.dropped == ["Python cache files (2)"]

    @pytest.mark.parametrize(
        "files",
        [
            {CACHE: BYTECODE},
            {**SCRIPT, "skills/x/scripts/run.pyc": BYTECODE},
            {**SCRIPT, "skills/x/scripts/__pycache__/run.bin": BYTECODE},
            {**SCRIPT, "skills/x/scripts/__pycache__/other.cpython-312.pyc": BYTECODE},
            {**SCRIPT, "skills/x/scripts/__pycache__/deep/run.cpython-312.pyc": BYTECODE},
            {**SCRIPT, "skills/x/scripts/__pycache__/run.notes.pyc": BYTECODE},
            {**SCRIPT, "skills/x/scripts/__pycache__/run.cpython-.pyc": BYTECODE},
            {**SCRIPT, "skills/x/scripts/__pycache__/run.cpython-312.saved.pyc": BYTECODE},
            {**SCRIPT, "skills/x/scripts/__pycache__/run.old.cpython-312.pyc": BYTECODE},
        ],
        ids=[
            "no-script",
            "outside-the-folder",
            "another-file",
            "another-script",
            "deeper",
            "no-python-tag",
            "no-version-in-the-tag",
            "more-after-the-tag",
            "the-script-of-another-name",
        ],
    )
    def test_what_python_would_not_write_again_still_refuses(self, tmp_path, workdir, files):
        with pytest.raises(snap.RedactionFailed):
            snap.redacted_bundle_copy(_bundle_with(tmp_path, files), workdir)

    @requires_symlinks
    @pytest.mark.parametrize("linked", ["cache", "script"])
    def test_a_link_is_not_taken_for_a_cache_or_its_script(self, tmp_path, linked):
        folder = tmp_path / "stage" / "skills"
        (folder / "__pycache__").mkdir(parents=True)
        for name, path, content in (
            ("cache", folder / "__pycache__" / "run.cpython-312.pyc", self.BYTECODE),
            ("script", folder / "run.py", b"print(1)"),
        ):
            target = tmp_path / "elsewhere" if name == linked else path
            target.write_bytes(content)
            if target != path:
                path.symlink_to(target)

        with pytest.raises(snapshot_redact.OpaqueFilesPresent):
            snapshot_redact.redact_bundle_for_egress(tmp_path / "stage")


class TestTheOptOut:
    def test_disabling_redaction_prepares_no_copy_so_the_original_is_sent(
        self, bundle, workdir, monkeypatch, capsys
    ):
        # The opt-out is not a config field: it lives behind the keystone fence on the
        # backup directory, because a switch the agent can write is a switch the agent can
        # use to publish plaintext credentials through a sanctioned path.
        monkeypatch.setattr(snapshot_redact, "outbound_redaction_enabled", lambda: False)
        redacted = _prepare(bundle, workdir)
        out = capsys.readouterr().out
        assert redacted is None, out
        assert "Redaction is DISABLED" in out, out
        # None means the caller sends the ORIGINAL bundle -- which is unredacted.
        assert TOKEN in _read_member(bundle, "config.json").decode(
            "utf-8"
        ), "the opt-out must leave the complete bundle to be sent"

    def test_an_unreadable_app_config_does_not_change_the_switch(
        self, bundle, workdir, monkeypatch, capsys
    ):
        """The switch is its own fenced file, not a field in the app config.

        So a config that cannot be read says nothing about redaction either way: with the
        operator opted in, the pass still runs.
        """
        from kiro_crew.config import loader as cfg_loader

        def boom(*a, **k):
            raise OSError("config unreadable")

        monkeypatch.setattr(cfg_loader.KiroCrewConfig, "load", staticmethod(boom))
        redacted = _prepare(bundle, workdir)
        assert redacted is not None, capsys.readouterr().out
        assert TOKEN not in _read_member(redacted, "config.json").decode("utf-8")


class TestNothingUnprovableLeavesTheHost:
    """Anything that cannot be shown redacted is removed, not shipped hoping it is fine."""

    def test_secret_only_files_are_left_out(self, tmp_path, workdir, capsys):
        out = _bundle_with(tmp_path, {"telemetry_salt": b"saltvalue", "sel_hmac.key": b"k"})
        redacted = _prepare(out, workdir)
        assert redacted is not None, capsys.readouterr().out
        names = _member_names(redacted)
        assert not any(n.endswith("telemetry_salt") for n in names), names
        assert not any(n.endswith("sel_hmac.key") for n in names), names

    def test_an_ordinary_source_file_is_redacted_not_deleted(self, tmp_path, workdir, capsys):
        """A workspace holds arbitrary files; an unlisted suffix is not a reason to drop one.

        `tool.py` is text. Deciding by suffix classified it as opaque and removed it, so an
        off-host restore reported success while permanently lacking the operator's file.
        """
        out = _bundle_with(
            tmp_path,
            {
                "workspace/project/tool.py": f'TOKEN = "{TOKEN}"\nprint("hi")\n'.encode(),
                "workspace/data/rows.csv": b"a,b\n1,2\n",
                "workspace/page.html": b"<p>ok</p>",
            },
        )
        redacted = _prepare(out, workdir)
        assert redacted is not None, capsys.readouterr().out
        names = _member_names(redacted)
        for keep in ("tool.py", "rows.csv", "page.html"):
            assert any(n.endswith(keep) for n in names), f"{keep} was dropped: {names}"
        # And it was actually redacted, not merely kept.
        assert TOKEN not in _read_member(redacted, "tool.py").decode("utf-8")

    def test_a_file_that_cannot_be_read_refuses_rather_than_passing(
        self, tmp_path, workdir, monkeypatch
    ):
        """Unreadable is not the same as clean, and it must not escape as a traceback.

        Patched rather than produced with permissions, because a mode-000 file is still
        readable by its owner on Windows -- the branch would go untested exactly where the
        platform differs.
        """
        out = _bundle_with(tmp_path, {"workspace/notes.md": b"hello"})
        real_read = Path.read_text

        def fail_on_notes(self, *a, **k):
            if self.name == "notes.md":
                raise OSError(5, "Input/output error")
            return real_read(self, *a, **k)

        monkeypatch.setattr(Path, "read_text", fail_on_notes)
        with pytest.raises(snap.RedactionFailed) as e:
            _prepare(out, workdir)
        assert "Traceback" not in str(e.value)

    def test_the_unreadable_signal_is_an_io_error(self):
        """So the upload path's IO handler reports it instead of letting it escape."""
        assert issubclass(snapshot_redact._FileUnreadable, OSError)

    def test_a_genuinely_opaque_file_refuses_and_is_kept(self, tmp_path, workdir, capsys):
        """Not text -> cannot be shown clean. Refuse; do not quietly drop the file.

        The bytes here are undecodable on purpose: a NUL-filled file IS valid UTF-8, so
        "looks binary" is not the test -- decoding is.
        """
        png = b"\x89PNG\r\n\x1a\n\xff\xd8\xff\xe0binary"
        out = _bundle_with(tmp_path, {"workspace/shot.png": png})
        with pytest.raises(snap.RedactionFailed) as e:
            _prepare(out, workdir)
        text = str(e.value)
        assert "not text" in text, text
        assert "shot.png" in text, text
        assert "NOT removed" in text, text
        # The local bundle is untouched, so the operator still holds the complete copy.
        assert any(n.endswith("shot.png") for n in _member_names(out))

    def test_only_the_upload_offers_the_upload_remedies(self, tmp_path, workdir):
        """The shared copy names the files; the upload adds its own controls to that.

        An app's export (``apps/host_exports_sdk.py``) also calls ``redacted_bundle_copy``
        and offers neither ``--components`` nor the backup directory's switch.
        """
        png = b"\x89PNG\r\n\x1a\n\xff\xd8\xff\xe0binary"
        out = _bundle_with(tmp_path, {"workspace/shot.png": png})
        with pytest.raises(snap.RedactionFailed) as shared:
            snap.redacted_bundle_copy(out, workdir)
        bare = str(shared.value)
        assert "shot.png" in bare, bare
        assert "--components" not in bare and "backup directory" not in bare, bare
        upload_dir = tmp_path / "upload"
        upload_dir.mkdir()
        with pytest.raises(snap.RedactionFailed) as upload:
            _prepare(out, upload_dir)
        told = str(upload.value)
        assert told.startswith(bare) and "--components" in told, told
        assert isinstance(upload.value.__cause__, snapshot_redact.OpaqueFilesPresent)

    def test_a_corrupt_product_database_refuses_rather_than_shipping_without_it(
        self, tmp_path, workdir
    ):
        """Dropping the payload IS shipping a broken backup, so this refuses instead.

        A copy without it reports success and restores nothing, found only once the source
        machine is gone. The refusal names the database and leaves the local archive intact.
        """
        out = _bundle_with(
            tmp_path, {"workspace/knowledge/knowledge.db": b"this is not a database"}
        )
        with pytest.raises(snap.RedactionFailed) as e:
            _prepare(out, workdir)
        assert "knowledge.db" in str(e.value)

    def test_a_corrupt_database_the_product_does_not_own_refuses(self, tmp_path, workdir):
        """Deleting an operator's file to protect them from it is not a trade to make."""
        out = _bundle_with(tmp_path, {"workspace/projects/notes.db": b"not a database"})
        with pytest.raises(snap.RedactionFailed) as e:
            _prepare(out, workdir)
        assert "notes.db" in str(e.value)

    def test_the_redacted_manifest_records_the_redaction(self, bundle, workdir, capsys):
        """Restore's warning depends on this stamp, so the redaction pass must write it."""
        redacted = _prepare(bundle, workdir)
        assert redacted is not None, capsys.readouterr().out
        mf = json.loads(_read_member(redacted, "MANIFEST.json").decode("utf-8"))
        assert mf.get("redaction", {}).get("redacted") is True, mf
        assert mf["redaction"]["replacements"], mf

    def test_a_redaction_failure_prepares_nothing(self, tmp_path, workdir):
        """Two roots is a state the pass refuses -- and a refusal must not produce a copy."""
        stage = tmp_path / "two"
        for name in ("kirocrew-snapshot-20260101T000000Z", "kirocrew-snapshot-other"):
            (stage / name).mkdir(parents=True)
        out = tmp_path / "kirocrew-snapshot-20260101T000000Z.tar.gz"
        with tarfile.open(out, "w:gz") as tf:
            for child in sorted(stage.iterdir()):
                tf.add(str(child), arcname=child.name)

        with pytest.raises(snap.RedactionFailed):
            _prepare(out, workdir)


class TestRestoreAnnouncesARedactedBundle:
    def test_it_says_the_credentials_are_inert(self, tmp_path, capsys):
        payload = tmp_path / "snap"
        payload.mkdir()
        (payload / "MANIFEST.json").write_text(
            json.dumps(
                {
                    "version": 3,
                    "components": {"memory": "unresolved"},
                    "redaction": {
                        "redacted": True,
                        "replacements": {"config.json": 1},
                        "dropped": ["telemetry_salt"],
                        "indexes_needing_rebuild": ["memory_index.db"],
                    },
                }
            ),
            encoding="utf-8",
        )
        snap._report_redacted_bundle(payload)
        out = capsys.readouterr().out
        assert "REDACTED before it left its host" in out, out
        assert "config.json: 1" in out, out
        assert "Re-enter those credentials" in out, out
        assert "rebuilding" in out, out

    def test_it_stays_quiet_for_an_ordinary_bundle(self, tmp_path, capsys):
        payload = tmp_path / "snap"
        payload.mkdir()
        (payload / "MANIFEST.json").write_text(
            json.dumps({"version": 3, "components": {"memory": "unresolved"}}),
            encoding="utf-8",
        )
        snap._report_redacted_bundle(payload)
        assert capsys.readouterr().out == ""


class TestNoRowidIsBelowTheScan:
    """Every row is scanned, whatever its rowid -- including negative ones.

    A pager starting at `last = -1` with `handle > ?` would skip rows at rowid <= -1, and
    SQLite allows an explicit negative INTEGER PRIMARY KEY. The INT64 minimum is the row any
    FIXED sentinel floor would still miss, so the first page must have no floor.
    """

    TOKEN = _TOKEN

    def _staged(self, tmp_path):
        stage = tmp_path / "stage"
        stage.mkdir()
        db = stage / "memory.db"
        conn = snap.sqlite3.connect(str(db))
        conn.executescript("CREATE TABLE t(id INTEGER PRIMARY KEY, body TEXT);")
        for rid, label in (
            (5, "positive"),
            (-1, "minus-one"),
            (-5, "negative"),
            (-(2**63), "int64min"),
        ):
            conn.execute("INSERT INTO t(id, body) VALUES(?, ?)", (rid, f"{label} {self.TOKEN}"))
        conn.commit()
        conn.close()
        return stage, db

    def test_a_credential_at_a_negative_rowid_is_still_redacted(self, tmp_path):
        stage, db = self._staged(tmp_path)
        snapshot_redact.redact_bundle_for_egress(stage)

        conn = snap.sqlite3.connect(str(db))
        rows = conn.execute("SELECT id, body FROM t").fetchall()
        conn.close()

        assert len(rows) == 4, "the pass must not drop rows"
        kept = [rid for rid, body in rows if self.TOKEN in (body or "")]
        assert not kept, f"rowid(s) {kept} shipped the credential unredacted"

    def test_the_report_counts_every_row_it_changed(self, tmp_path):
        """A count that omits the skipped rows is how the bypass stayed invisible."""
        stage, _ = self._staged(tmp_path)
        report = snapshot_redact.redact_bundle_for_egress(stage)
        assert report.replacements.get("memory.db") == 4, report.replacements


class TestAWriteOnlyTriggerThatReplacesARowIsRefused:
    """A body with no `DELETE` can still destroy a row, and those forms are refused.

    `INSERT OR REPLACE` and `REPLACE INTO` delete the conflicting row, and the fixpoint cannot
    bring back a row that is gone. A plain value-copying trigger must still be cleaned:
    refusing every non-FTS UPDATE trigger would refuse the product's own index.
    """

    TOKEN = _TOKEN

    def _staged(self, tmp_path, schema: str, *, with_other: bool):
        stage = tmp_path / "stage"
        stage.mkdir()
        db = stage / "memory.db"
        conn = snap.sqlite3.connect(str(db))
        conn.executescript(schema)
        if with_other:
            conn.execute("INSERT INTO other(id, keep) VALUES(1, 'operator data')")
        conn.execute("INSERT INTO t(id, body) VALUES(1, ?)", (f"secret {self.TOKEN}",))
        conn.commit()
        conn.close()
        return stage, db

    def test_insert_or_replace_in_an_update_trigger_refuses(self, tmp_path):
        stage, _ = self._staged(
            tmp_path,
            """
            CREATE TABLE t(id INTEGER PRIMARY KEY, body TEXT);
            CREATE TABLE other(id INTEGER PRIMARY KEY, keep TEXT);
            CREATE TRIGGER clobber AFTER UPDATE ON t BEGIN
              INSERT OR REPLACE INTO other(id, keep) VALUES (1, 'stomped');
            END;
            """,
            with_other=True,
        )
        with pytest.raises(snapshot_redact.PayloadDatabaseUnprovable):
            snapshot_redact.redact_bundle_for_egress(stage)

    def test_replace_into_in_an_update_trigger_refuses(self, tmp_path):
        stage, _ = self._staged(
            tmp_path,
            """
            CREATE TABLE t(id INTEGER PRIMARY KEY, body TEXT);
            CREATE TABLE other(id INTEGER PRIMARY KEY, keep TEXT);
            CREATE TRIGGER clobber AFTER UPDATE ON t BEGIN
              REPLACE INTO other(id, keep) VALUES (1, 'stomped');
            END;
            """,
            with_other=True,
        )
        with pytest.raises(snapshot_redact.PayloadDatabaseUnprovable):
            snapshot_redact.redact_bundle_for_egress(stage)

    def test_a_plain_value_writing_trigger_is_still_cleaned_not_refused(self, tmp_path):
        """The discrimination half. Refusing this would discard the fixpoint."""
        stage, db = self._staged(
            tmp_path,
            """
            CREATE TABLE t(id INTEGER PRIMARY KEY, body TEXT, mirror TEXT);
            CREATE TRIGGER copyval AFTER UPDATE ON t BEGIN
              UPDATE t SET mirror = NEW.body WHERE id = NEW.id;
            END;
            """,
            with_other=False,
        )
        snapshot_redact.redact_bundle_for_egress(stage)
        conn = snap.sqlite3.connect(str(db))
        body = conn.execute("SELECT body FROM t WHERE id=1").fetchone()[0]
        conn.close()
        assert self.TOKEN not in body, "the fixpoint no longer cleans a value-writing trigger"


class TestFtsDetectionIsCaseInsensitive:
    """SQLite stores DDL verbatim, and its own docs write `USING FTS5(...)`.

    An unrecognised FTS table's `WITHOUT ROWID` shadow tables raise `no such column: rowid`
    in the pager and refuse the whole backup. The contentless refusal must still fire for an
    uppercase `CONTENT=''`, or a case fix trades a false refusal for a leak.
    """

    TOKEN = _TOKEN

    def _staged(self, tmp_path, ddl: str):
        stage = tmp_path / "stage"
        stage.mkdir()
        db = stage / "memory.db"
        conn = snap.sqlite3.connect(str(db))
        conn.executescript(ddl)
        conn.execute("INSERT INTO docs(id, body) VALUES(1, ?)", (f"secret {self.TOKEN}",))
        conn.commit()
        conn.close()
        return stage, db

    def test_an_uppercase_fts5_table_does_not_refuse_a_sound_database(self, tmp_path):
        stage, db = self._staged(
            tmp_path,
            """
            CREATE TABLE docs(id INTEGER PRIMARY KEY, body TEXT);
            CREATE VIRTUAL TABLE docs_fts USING FTS5(body, content='docs', content_rowid='id');
            """,
        )
        snapshot_redact.redact_bundle_for_egress(stage)
        conn = snap.sqlite3.connect(str(db))
        body = conn.execute("SELECT body FROM docs WHERE id=1").fetchone()[0]
        conn.close()
        assert self.TOKEN not in body

    def test_a_contentless_index_is_still_refused_when_declared_uppercase(self, tmp_path):
        """The half a naive case fix would lose."""
        stage, _ = self._staged(
            tmp_path,
            """
            CREATE TABLE docs(id INTEGER PRIMARY KEY, body TEXT);
            CREATE VIRTUAL TABLE docs_fts USING FTS5(body, CONTENT='');
            """,
        )
        with pytest.raises(snapshot_redact.PayloadDatabaseUnprovable):
            snapshot_redact.redact_bundle_for_egress(stage)


class TestAGeneratedColumnCannotCarryACredentialOffHost:
    """`PRAGMA table_info` omits GENERATED columns, and they are read-only.

    So the row pass can neither see nor rewrite one. A credential ASSEMBLED across columns
    (`a || b`) matches no single value and no DDL literal, so it is refused. A harmless
    generated column must not refuse, and FTS columns (hidden flag 1, not 2 or 3) must keep
    working.
    """

    HEAD = _TOKEN[:20]
    TAIL = _TOKEN[20:]

    def _staged(self, tmp_path, ddl: str, rows: list[tuple]):
        stage = tmp_path / "stage"
        stage.mkdir()
        conn = snap.sqlite3.connect(str(stage / "memory.db"))
        conn.executescript(ddl)
        for row in rows:
            conn.execute(f"INSERT INTO t VALUES({', '.join('?' * len(row))})", row)
        conn.commit()
        conn.close()
        return stage

    _GEN = (
        "CREATE TABLE t(id INTEGER PRIMARY KEY, a TEXT, b TEXT, "
        "joined TEXT GENERATED ALWAYS AS (a || b) STORED);"
    )

    def test_a_credential_assembled_across_columns_refuses_the_upload(self, tmp_path):
        stage = self._staged(tmp_path, self._GEN, [(1, self.HEAD, self.TAIL)])
        with pytest.raises(snapshot_redact.PayloadDatabaseUnprovable) as e:
            snapshot_redact.redact_bundle_for_egress(stage)
        assert "GENERATED column" in str(e.value)

    def test_a_generated_column_with_nothing_sensitive_is_not_refused(self, tmp_path):
        """The discrimination half: refusing every generated column would be an outage."""
        stage = self._staged(tmp_path, self._GEN, [(1, "hello", "world")])
        report = snapshot_redact.redact_bundle_for_egress(stage)
        # Nothing was redacted or dropped, and the harmless row is still there to upload.
        assert (report.total, report.dropped) == (0, [])
        conn = snap.sqlite3.connect(str(stage / "memory.db"))
        try:
            assert conn.execute("SELECT a, b, joined FROM t").fetchall() == [
                ("hello", "world", "helloworld")
            ]
        finally:
            conn.close()

    def test_a_bytes_valued_generated_column_is_scanned_too(self, tmp_path):
        """`isinstance(value, str)` alone would walk straight past this one.

        `a || b` yields TEXT even over blobs; `CAST(... AS BLOB)` really stores bytes, as the
        `typeof()` probe confirms.
        """
        stage = tmp_path / "stage"
        stage.mkdir()
        conn = snap.sqlite3.connect(str(stage / "memory.db"))
        conn.executescript(
            "CREATE TABLE t(id INTEGER PRIMARY KEY, a TEXT, b TEXT, "
            "joined BLOB GENERATED ALWAYS AS (CAST(a || b AS BLOB)) STORED);"
        )
        conn.execute("INSERT INTO t(id, a, b) VALUES(1, ?, ?)", (self.HEAD, self.TAIL))
        conn.commit()
        kind = conn.execute("SELECT typeof(joined) FROM t").fetchone()[0]
        conn.close()
        assert kind == "blob", f"probe no longer stores bytes ({kind}) -- retarget this test"

        with pytest.raises(snapshot_redact.PayloadDatabaseUnprovable):
            snapshot_redact.redact_bundle_for_egress(stage)

    def test_an_fts_table_is_untouched_by_the_generated_column_check(self, tmp_path):
        """FTS columns present as hidden flag 1, not 2 or 3, so they must not be swept in."""
        stage = tmp_path / "stage"
        stage.mkdir()
        conn = snap.sqlite3.connect(str(stage / "memory.db"))
        conn.executescript("""
            CREATE TABLE docs(id INTEGER PRIMARY KEY, body TEXT);
            CREATE VIRTUAL TABLE docs_fts USING fts5(body, content='docs', content_rowid='id');
            """)
        conn.execute("INSERT INTO docs(id, body) VALUES(1, ?)", (f"secret {self.HEAD}{self.TAIL}",))
        conn.commit()
        conn.close()
        snapshot_redact.redact_bundle_for_egress(stage)
        conn = snap.sqlite3.connect(str(stage / "memory.db"))
        body = conn.execute("SELECT body FROM docs WHERE id=1").fetchone()[0]
        conn.close()
        assert self.HEAD + self.TAIL not in body


class TestAStaleFtsIndexIsRebuiltEvenWithNoRowHits:
    """The FTS rebuild must not be gated on `hits`, which cannot see this case.

    An external-content FTS index does NOT auto-sync, so it can hold text no live row has
    while the row scan reports `hits == 0`. VACUUM never re-tokenizes. Asserted through a
    QUERY and on the lowercased bytes, because FTS5's default tokenizer lowercases terms.
    """

    HEAD = _TOKEN[:20]
    TAIL = _TOKEN[20:]

    def _staged(self, tmp_path, *, go_stale: bool):
        stage = tmp_path / "stage"
        stage.mkdir()
        conn = snap.sqlite3.connect(str(stage / "memory.db"))
        conn.executescript("""
            CREATE TABLE docs(id INTEGER PRIMARY KEY, body TEXT);
            CREATE VIRTUAL TABLE docs_fts USING fts5(body, content='docs', content_rowid='id');
            """)
        conn.execute(
            "INSERT INTO docs(id, body) VALUES(1, ?)", (f"key {self.HEAD}{self.TAIL} here",)
        )
        conn.execute("INSERT INTO docs_fts(docs_fts) VALUES('rebuild')")
        conn.commit()
        if go_stale:
            # The base table moves on without the index -- the ordinary external-content
            # situation, with no trigger here to sync it.
            conn.execute("UPDATE docs SET body = 'key redacted here' WHERE id = 1")
            conn.commit()
        conn.close()
        return stage

    def _searchable(self, stage) -> int:
        conn = snap.sqlite3.connect(str(stage / "memory.db"))
        try:
            return conn.execute(
                "SELECT count(*) FROM docs_fts WHERE docs_fts MATCH ?",
                (self.HEAD + self.TAIL,),
            ).fetchone()[0]
        finally:
            conn.close()

    def test_a_stale_index_is_cleaned_even_though_no_row_matched(self, tmp_path):
        stage = self._staged(tmp_path, go_stale=True)
        assert self._searchable(stage) == 1, "probe did not create a stale index"

        snapshot_redact.redact_bundle_for_egress(stage)

        assert self._searchable(stage) == 0, "stale index still answers a search for the key"
        raw = (stage / "memory.db").read_bytes()
        assert (self.HEAD + self.TAIL).lower().encode() not in raw

    def test_the_ordinary_case_still_works(self, tmp_path):
        stage = self._staged(tmp_path, go_stale=False)
        snapshot_redact.redact_bundle_for_egress(stage)
        assert self._searchable(stage) == 0


class TestATriggerOverwritingAnotherTableIsRefused:
    """The redaction's own UPDATE can fire a trigger that overwrites UNRELATED rows.

    A data-loss problem: the clobbered row rides the upload and is later RESTORED, and the
    fixpoint cannot bring a value back. Refused by TARGET; broader rules would refuse the
    product's own FTS index or an ordinary mirror column, the allowed shapes pinned below.
    """

    KEY = _TOKEN

    def _run(self, tmp_path, ddl: str, insert_body: str = "items"):
        stage = tmp_path / "stage"
        stage.mkdir()
        conn = snap.sqlite3.connect(str(stage / "memory.db"))
        conn.executescript(ddl)
        conn.execute(f"INSERT INTO {insert_body}(body) VALUES(?)", (f"key {self.KEY} here",))
        conn.commit()
        conn.close()
        return stage

    def test_an_update_to_another_table_refuses(self, tmp_path):
        stage = self._run(
            tmp_path,
            """
            CREATE TABLE items(id INTEGER PRIMARY KEY, body TEXT);
            CREATE TABLE unrelated(id INTEGER PRIMARY KEY, note TEXT);
            INSERT INTO unrelated(id, note) VALUES(1, 'the operator''s own note');
            CREATE TRIGGER clobber AFTER UPDATE ON items BEGIN
              UPDATE unrelated SET note = 'CLOBBERED';
            END;
            """,
        )
        with pytest.raises(snapshot_redact.PayloadDatabaseUnprovable):
            snapshot_redact.redact_bundle_for_egress(stage)
        # Refused BEFORE the damage, not after: the note must still be the operator's.
        conn = snap.sqlite3.connect(str(stage / "memory.db"))
        note = conn.execute("SELECT note FROM unrelated WHERE id=1").fetchone()[0]
        conn.close()
        assert note == "the operator's own note"

    def test_an_unbound_update_on_its_own_table_refuses(self, tmp_path):
        """An UPDATE on the trigger's own table with no row bound rewrites EVERY row.

        Told apart from the mirror column below by binding to the triggering row, not by
        which table it names.
        """
        stage = self._run(
            tmp_path,
            """
            CREATE TABLE items(id INTEGER PRIMARY KEY, body TEXT, note TEXT);
            CREATE TRIGGER clobber_self AFTER UPDATE ON items BEGIN
              UPDATE items SET note = 'CLOBBERED';
            END;
            """,
        )
        with pytest.raises(snapshot_redact.PayloadDatabaseUnprovable):
            snapshot_redact.redact_bundle_for_egress(stage)

    def test_a_mirror_column_on_its_own_table_is_still_allowed(self, tmp_path):
        """Ordinary shape, and the fixpoint cleans it -- refusing it would be an outage."""
        stage = self._run(
            tmp_path,
            """
            CREATE TABLE items(id INTEGER PRIMARY KEY, body TEXT, mirror TEXT);
            CREATE TRIGGER copyval AFTER UPDATE ON items BEGIN
              UPDATE items SET mirror = NEW.body WHERE id = NEW.id;
            END;
            """,
        )
        snapshot_redact.redact_bundle_for_egress(stage)
        conn = snap.sqlite3.connect(str(stage / "memory.db"))
        body = conn.execute("SELECT body FROM items WHERE id=1").fetchone()[0]
        conn.close()
        assert self.KEY not in body

    def test_an_insert_of_a_copy_is_still_allowed(self, tmp_path):
        """An inserted copy is what the fixpoint exists for; only overwrites are refused."""
        stage = self._run(
            tmp_path,
            """
            CREATE TABLE items(id INTEGER PRIMARY KEY, body TEXT);
            CREATE TABLE audit(note TEXT);
            CREATE TRIGGER keep_old AFTER UPDATE ON items BEGIN
              INSERT INTO audit(note) VALUES (OLD.body);
            END;
            """,
        )
        snapshot_redact.redact_bundle_for_egress(stage)
        conn = snap.sqlite3.connect(str(stage / "memory.db"))
        rows = conn.execute("SELECT note FROM audit").fetchall()
        conn.close()
        assert all(self.KEY not in (r[0] or "") for r in rows)


class TestAWideEncodedCredentialCannotRideOutUnscanned:
    """UTF-16LE with no BOM decodes as valid UTF-8, because NUL is a legal codepoint.

    The text reads `A\\x00K\\x00I\\x00A...`, so no pattern matches across the NULs and `_scrub`
    finds 0 hits. Treating every NUL-bearing file as opaque would refuse ordinary binary
    blobs, so the wide encodings are scanned instead; both halves are asserted below.
    """

    KEY = _TOKEN

    def _stage(self, tmp_path):
        stage = tmp_path / "stage"
        (stage / "workspace").mkdir(parents=True)
        return stage

    def test_a_utf16le_credential_refuses_the_upload(self, tmp_path):
        stage = self._stage(tmp_path)
        f = stage / "workspace" / "notes.md"
        f.write_bytes(f"my key is {self.KEY} keep safe".encode("utf-16-le"))
        # The premise: nothing in this file matches as plain ASCII.
        assert self.KEY.encode() not in f.read_bytes()

        with pytest.raises(snapshot_redact.OpaqueFilesPresent):
            snapshot_redact.redact_bundle_for_egress(stage)

    def test_a_utf16be_credential_refuses_too(self, tmp_path):
        stage = self._stage(tmp_path)
        f = stage / "workspace" / "notes.md"
        f.write_bytes(f"my key is {self.KEY} keep safe".encode("utf-16-be"))
        with pytest.raises(snapshot_redact.OpaqueFilesPresent):
            snapshot_redact.redact_bundle_for_egress(stage)

    def test_a_utf32le_credential_refuses_too(self, tmp_path):
        """UTF-16 coverage alone does not close this.

        Read as UTF-16LE, a UTF-32LE credential is STILL NUL-separated -- `A\\x00` then `\\x00\\x00`
        -- so it survived the UTF-16-only scan exactly as it survived the original one.
        """
        stage = self._stage(tmp_path)
        f = stage / "workspace" / "notes.md"
        f.write_bytes(f"my key is {self.KEY} keep safe".encode("utf-32-le"))
        with pytest.raises(snapshot_redact.OpaqueFilesPresent):
            snapshot_redact.redact_bundle_for_egress(stage)

    def test_a_wide_encoded_blob_column_refuses(self, tmp_path):
        """The column path had the same hole for the same reason.

        It decodes latin-1, which is lossless byte-to-codepoint and therefore PRESERVES the NUL
        spacing, so its zero-hit result was not evidence of a clean value.
        """
        stage = tmp_path / "stage"
        stage.mkdir()
        conn = snap.sqlite3.connect(str(stage / "memory.db"))
        conn.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, v BLOB)")
        conn.execute("INSERT INTO t(id, v) VALUES(1, ?)", (self.KEY.encode("utf-16-le"),))
        conn.commit()
        conn.close()
        with pytest.raises(snapshot_redact.PayloadDatabaseUnprovable):
            snapshot_redact.redact_bundle_for_egress(stage)

    @pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"])
    @pytest.mark.parametrize("before, after", [(1, 0), (2, 1), (3, 0), (0, 1), (5, 5)])
    @pytest.mark.parametrize("held", ["file", "bytes", "text"])
    @pytest.mark.parametrize(
        "text",
        [
            "{key}",
            "key {key}",
            "password=\u043f\u0430\u0440\u043e\u043b\u044c\u0434\u043b\u044f\u0432\u0441\u0435\u0445",
        ],
    )
    def test_it_is_found_at_every_offset(self, tmp_path, encoding, before, after, held, text):
        raw = b"\x01" * before + text.format(key=self.KEY).encode(encoding) + b"\x02" * after
        stage = self._stage(tmp_path)
        if held == "file":
            (stage / "workspace" / "notes.md").write_bytes(raw)
        else:
            with closing(snap.sqlite3.connect(str(stage / "memory.db"))) as conn:
                conn.execute("CREATE TABLE t (v)")
                value = raw if held == "bytes" else raw.decode("utf-8")
                conn.execute("INSERT INTO t VALUES (?)", (value,))
                conn.commit()

        refused = snapshot_redact.OpaqueFilesPresent, snapshot_redact.PayloadDatabaseUnprovable
        with pytest.raises(refused):
            snapshot_redact.redact_bundle_for_egress(stage)

    @pytest.mark.parametrize("before", ["", "\u0436" * 1_100_000], ids=["short", "long"])
    def test_an_apps_copy_asks_the_policy_about_every_wide_text(
        self, tmp_path, monkeypatch, before
    ):
        """A companion may know shapes that hold no ASCII."""
        shape = "\u0442\u0430\u0439\u043d\u0430"
        monkeypatch.setattr(
            "kiro_crew.apps.app_redaction.redacted_for_app",
            lambda text: text.replace(shape, "[masked]"),
        )
        stage = self._stage(tmp_path)
        with closing(snap.sqlite3.connect(str(stage / "memory.db"))) as conn:
            conn.execute("CREATE TABLE t (v)")
            conn.execute("INSERT INTO t VALUES (?)", ((before + shape).encode("utf-16-le"),))
            conn.commit()

        with (
            snapshot_redact.for_app_policy(),
            pytest.raises(snapshot_redact.PayloadDatabaseUnprovable),
        ):
            snapshot_redact.redact_bundle_for_egress(stage)

    @pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"])
    @pytest.mark.parametrize("held", ["file", "bytes"])
    def test_a_companions_label_is_found_behind_one_byte(self, tmp_path, encoding, held):
        """Four characters in a row that read as ASCII take a reading to its policy too."""

        class Policy:
            def redact(self, text: str) -> str:
                return security.redact(text).replace("example-label=1", "[masked]")

        raw = b"\x01" + "example-label=1".encode(encoding)
        stage = self._stage(tmp_path)
        if held == "file":
            (stage / "workspace" / "notes.md").write_bytes(raw)
        else:
            with closing(snap.sqlite3.connect(str(stage / "memory.db"))) as conn:
                conn.execute("CREATE TABLE t (v)")
                conn.execute("INSERT INTO t VALUES (?)", (raw,))
                conn.commit()

        (stage / "MANIFEST.json").write_text("{}", encoding="utf-8")
        base = build_default_context(KiroCrewConfig())
        unprovable = pytest.raises(snapshot_redact.PayloadDatabaseUnprovable)
        with (
            scoped_context(dataclasses.replace(base, credentials=Policy())),
            snapshot_redact.for_app_policy(),
            unprovable if held == "bytes" else nullcontext(),
        ):
            report = snapshot_redact.redact_bundle_for_egress(stage)
        if held == "file":
            assert report.left_out.names == ["workspace/notes.md"]
            assert not (stage / "workspace" / "notes.md").exists()

    def test_a_file_is_read_as_it_is(self, tmp_path):
        """One letter here has the byte 0D, which a text read turns into another letter."""
        key = next(
            key for key in (github_classic(seed=seed) for seed in range(60)) if "H" in key[4:]
        )
        stage = self._stage(tmp_path)
        text = f"key {key.replace('H', chr(0x210D))}"
        (stage / "workspace" / "notes.md").write_bytes(text.encode("utf-16-le"))

        with pytest.raises(snapshot_redact.OpaqueFilesPresent):
            snapshot_redact.redact_bundle_for_egress(stage)

    @pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"])
    @pytest.mark.parametrize("held", ["file", "bytes", "generated"])
    @pytest.mark.parametrize("shifted", [False, True], ids=["whole", "shifted"])
    def test_full_width_letters_are_found_too(self, tmp_path, encoding, held, shifted):
        """The scanners read a text in NFKC, so the reader may not ask for plain ASCII."""
        wide = "".join(chr(ord(char) + 0xFEE0) for char in self.KEY)
        raw = b"\x01" * shifted + wide.encode(encoding)
        stage = self._stage(tmp_path)
        if held == "file":
            (stage / "workspace" / "notes.md").write_bytes(raw)
        else:
            with closing(snap.sqlite3.connect(str(stage / "memory.db"))) as conn:
                if held == "bytes":
                    conn.execute("CREATE TABLE t (v)")
                else:
                    conn.execute(f"CREATE TABLE t (n, v AS (CAST(x'{raw.hex()}' AS BLOB)))")
                conn.execute("INSERT INTO t VALUES (?)", (raw if held == "bytes" else 1,))
                conn.commit()

        refused = snapshot_redact.OpaqueFilesPresent, snapshot_redact.PayloadDatabaseUnprovable
        with pytest.raises(refused):
            snapshot_redact.redact_bundle_for_egress(stage)

    def test_it_finds_whatever_a_read_of_the_whole_value_finds(self):
        """The reads at an offset add to that read. They never stand in for it."""
        rng = random.Random(7)
        invisible = "\u200b\u2060\ufeff"

        def written(char: str) -> str:
            wide = chr(ord(char) + 0xFEE0) if rng.random() < odds else char
            return wide + (rng.choice(invisible) if rng.random() < odds / 2 else "")

        found = 0
        for _ in range(400):
            odds = rng.choice([0, 0.5, 1])
            text = rng.choice(["", "\u6f22 ", "key "]) + "".join(map(written, self.KEY))
            encoding = rng.choice(["utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"])
            raw = text.encode(encoding) + rng.choice([b"", b"", "\u6f22".encode(encoding), b"\x02"])
            whole = []
            for each in ("utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"):
                with contextlib.suppress(UnicodeDecodeError):
                    whole.append(raw.decode(each))
            if any(snapshot_redact._scrub(one)[1] for one in whole):
                found += 1
                assert snapshot_redact._carries_wide_encoded_credential(raw), (encoding, text)
        assert found > 100

    @pytest.mark.parametrize("cast", ["BLOB", "TEXT"])
    def test_a_generated_column_that_holds_it_refuses(self, tmp_path, cast):
        stage = self._stage(tmp_path)
        with closing(snap.sqlite3.connect(str(stage / "memory.db"))) as conn:
            conn.execute(
                "CREATE TABLE t (v TEXT, "
                f"made AS (CAST(char(1) || replace(v, '.', char(0)) AS {cast})))"
            )
            conn.execute("INSERT INTO t (v) VALUES (?)", (".".join(self.KEY) + ".",))
            conn.commit()

        with pytest.raises(snapshot_redact.PayloadDatabaseUnprovable):
            snapshot_redact.redact_bundle_for_egress(stage)

    def test_embeddings_and_wide_text_without_a_credential_still_leave(self, tmp_path):
        vectors = array("f", (index / 7 - 50 for index in range(1024))).tobytes()
        values = [vectors, b"\x01" + "an ordinary note".encode("utf-16-le"), "a\x00b\x00c\x00" * 9]
        stage = self._stage(tmp_path)
        with closing(snap.sqlite3.connect(str(stage / "memory.db"))) as conn:
            conn.execute("CREATE TABLE t (v)")
            conn.executemany("INSERT INTO t VALUES (?)", [(value,) for value in values])
            conn.commit()

        snapshot_redact.redact_bundle_for_egress(stage)

        with closing(snap.sqlite3.connect(str(stage / "memory.db"))) as conn:
            assert [row[0] for row in conn.execute("SELECT v FROM t ORDER BY rowid")] == values

    def test_a_plain_ascii_credential_in_a_column_is_still_redacted(self, tmp_path):
        """The discrimination half for the column path: refuse only what cannot be rewritten."""
        stage = tmp_path / "stage"
        stage.mkdir()
        conn = snap.sqlite3.connect(str(stage / "memory.db"))
        conn.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT)")
        conn.execute("INSERT INTO t(id, v) VALUES(1, ?)", (f"key {self.KEY} here",))
        conn.commit()
        conn.close()

        snapshot_redact.redact_bundle_for_egress(stage)

        conn = snap.sqlite3.connect(str(stage / "memory.db"))
        got = conn.execute("SELECT v FROM t WHERE id=1").fetchone()[0]
        conn.close()
        assert self.KEY not in got

    def test_a_nul_bearing_file_with_no_credential_is_untouched(self, tmp_path):
        """The discrimination half -- refusing this would cost a legitimate upload."""
        stage = self._stage(tmp_path)
        f = stage / "workspace" / "blob.bin"
        raw = b"\x00\x01binary\x00payload\x00nothing secret\x00"
        f.write_bytes(raw)
        snapshot_redact.redact_bundle_for_egress(stage)
        assert f.read_bytes() == raw
