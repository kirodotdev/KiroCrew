"""The installed-app record: InstalledApp and AppResult serialisation, field fallbacks
and legacy-field migration, credential stripping at the write boundary, the
property tests, and ``app_enabled_state`` telling an unreadable record from an
absent one. ``test_app_manager.py`` heads the suite and lists its parts.
"""

from __future__ import annotations

import collections
import json
import os
import stat
import sys
from pathlib import Path

import pytest
from app_manager_helpers import app_home_fixture  # noqa: F401 - fixture
from app_manager_helpers import _make_app_source
from hypothesis import given, settings
from hypothesis import strategies as st

from kiro_crew.apps import manager
from kiro_crew.apps.manager import (
    AppResult,
    InstalledApp,
    _read_installed,
    _write_installed,
    app_enabled_state,
    get_app,
    install_app,
    is_app_enabled,
    list_apps,
    uninstall_app,
    update_app,
)

# InstalledApp dataclass


class TestInstalledApp:
    def test_round_trip(self):
        meta = InstalledApp(
            name="my-app",
            version="1.0.0",
            displayName="My App",
            enabled=True,
            installedAt="2026-04-10T00:00:00Z",
            source="/tmp/src",
            origin="registry",
            resources="gateway",
            lifecycle="gateway",
        )
        d = meta.to_dict()
        meta2 = InstalledApp.from_dict(d)
        assert meta2.name == meta.name
        assert meta2.version == meta.version
        assert meta2.enabled == meta.enabled
        assert meta2.origin == meta.origin
        assert meta2.resources == meta.resources
        assert meta2.lifecycle == meta.lifecycle
        assert meta2.schemaVersion == 2

    def test_from_empty_dict(self):
        meta = InstalledApp.from_dict({})
        assert meta.name == ""
        assert meta.enabled is True  # default
        assert meta.origin == "registry"
        assert meta.resources == "gateway"
        assert meta.lifecycle == "gateway"

    def test_builtin_fields(self):
        meta = InstalledApp.from_dict(
            {
                "name": "channels",
                "origin": "builtin",
                "resources": "gateway",
                "lifecycle": "locked",
            }
        )
        assert meta.origin == "builtin"
        assert meta.lifecycle == "locked"

    def test_external_fields(self):
        meta = InstalledApp.from_dict(
            {
                "name": "some-external-app",
                "origin": "external",
                "resources": "app",
                "lifecycle": "app",
            }
        )
        assert meta.origin == "external"
        assert meta.resources == "app"
        assert meta.lifecycle == "app"

    def test_invalid_origin_falls_back(self):
        meta = InstalledApp.from_dict({"name": "bad", "origin": "typo"})
        assert meta.origin == "registry"  # default fallback

    def test_invalid_lifecycle_falls_back(self):
        meta = InstalledApp.from_dict({"name": "bad", "lifecycle": "gatway"})
        assert meta.lifecycle == "gateway"

    def test_invalid_resources_falls_back(self):
        meta = InstalledApp.from_dict({"name": "bad", "resources": "self"})
        assert meta.resources == "gateway"

    @pytest.mark.parametrize(
        "bad",
        [
            "two",
            [1],
            {},
            None,
            True,
            float("inf"),  # json.loads("1e400") / "Infinity" parse to this
            float("nan"),
        ],
    )
    def test_non_integer_schema_version_falls_back(self, bad):
        # A corrupted or hand-edited installed.json whose schemaVersion is not a
        # plain integer must degrade like every other malformed field, not crash
        # from_dict: the str/bool fields never raise, so schemaVersion (the one
        # int() coercion) must not either. A non-finite float (1e400 -> inf)
        # makes int() raise OverflowError, which the helper also swallows. It
        # reads as 1, forcing the legacy-migration pass that bumps a pre-origin
        # record up to 2.
        meta = InstalledApp.from_dict({"name": "bad", "schemaVersion": bad})
        assert meta.schemaVersion == 2  # 1 -> migration pass -> 2

    def test_numeric_string_schema_version_is_read(self):
        # A JSON integer is the norm; a numeric string still coerces cleanly.
        meta = InstalledApp.from_dict({"name": "ok", "origin": "registry", "schemaVersion": "2"})
        assert meta.schemaVersion == 2

    def test_validate_fields_valid(self):
        meta = InstalledApp(origin="builtin", resources="app", lifecycle="locked")
        assert meta.validate_fields() == []

    def test_validate_fields_invalid(self):
        meta = InstalledApp(origin="bad", resources="bad", lifecycle="bad")
        errors = meta.validate_fields()
        assert len(errors) == 3

    def test_schema_version_persisted(self):
        meta = InstalledApp(name="x")
        d = meta.to_dict()
        assert d["schemaVersion"] == 2

    @pytest.mark.parametrize(
        "coordinate",
        [
            "/tmp/pkg:a@host:path",
            "./pkg:a@host:path",
            "../pkg:a@host:path",
            r"C:\work\pkg:a@host:path",
            "C:/work/pkg:a@host:path",
            "registry:my-app",
            "deploy@host.example:Owner/Repo.git",
            "deploy:local-segment@host.example:Owner/Repo.git",
        ],
    )
    def test_write_boundary_preserves_non_uri_source_metadata(self, app_home, coordinate: str):
        _write_installed(
            "metadata-app",
            InstalledApp(
                name="metadata-app",
                source=coordinate,
                sourceRegistry=coordinate,
            ),
        )

        stored = _read_installed("metadata-app")
        assert stored is not None
        assert stored.source == coordinate
        assert stored.sourceRegistry == coordinate

    @pytest.mark.parametrize(
        "scheme,leading_whitespace",
        [("https", ""), ("ftp", ""), ("s3", "  "), ("x", "")],
    )
    def test_write_boundary_strips_explicit_uri_credentials(
        self, app_home, scheme: str, leading_whitespace: str
    ):
        raw = (
            f"{leading_whitespace}{scheme}://user:secret@example.test/Owner/Repo"
            "?token=secret#private"
        )
        safe = f"{scheme}://example.test/Owner/Repo"
        _write_installed(
            "metadata-app",
            InstalledApp(
                name="metadata-app",
                source=raw,
                sourceUrl=raw,
                sourceRegistry=raw,
            ),
        )

        stored = _read_installed("metadata-app")
        assert stored is not None
        assert stored.source == safe
        assert stored.sourceUrl == safe
        assert stored.sourceRegistry == safe

    # ── Migration from old "managed" field ──

    def test_migrate_managed_self(self):
        """Old managed='self' → external/app/app classification."""
        meta = InstalledApp.from_dict({"name": "old", "managed": "self"})
        assert meta.origin == "external"
        assert meta.resources == "app"
        assert meta.lifecycle == "app"
        assert meta.schemaVersion == 2

    def test_migrate_managed_builtin(self):
        """Old managed='builtin' → builtin/gateway/locked classification."""
        meta = InstalledApp.from_dict({"name": "old", "managed": "builtin"})
        assert meta.origin == "builtin"
        assert meta.resources == "gateway"
        assert meta.lifecycle == "locked"
        assert meta.schemaVersion == 2

    def test_migrate_managed_kirocrew(self):
        """Old managed='kirocrew' with no source → defaults to registry."""
        meta = InstalledApp.from_dict({"name": "old", "managed": "kirocrew"})
        assert meta.origin == "registry"
        assert meta.resources == "gateway"
        assert meta.lifecycle == "gateway"
        assert meta.schemaVersion == 2

    @pytest.mark.parametrize(
        "source, origin",
        [
            pytest.param("/Users/dev/my-tool", "local", id="local_source"),
            pytest.param("registry:my-app", "registry", id="registry_source"),
        ],
    )
    def test_migrate_managed_kirocrew_source(self, source, origin):
        """Old managed='kirocrew' takes its origin from the source's form."""
        meta = InstalledApp.from_dict({"name": "old", "managed": "kirocrew", "source": source})
        assert meta.origin == origin
        assert meta.resources == "gateway"
        assert meta.lifecycle == "gateway"

    def test_migrate_skipped_when_origin_present(self):
        """If origin is already in the dict, migration is skipped even with schemaVersion < 2."""
        meta = InstalledApp.from_dict(
            {
                "name": "old",
                "managed": "self",
                "origin": "local",
                "schemaVersion": 1,
            }
        )
        # origin was explicitly set — migration should NOT override it
        assert meta.origin == "local"
        assert meta.resources == "gateway"  # default, not migrated to "app"

    @pytest.mark.parametrize("origin", ["builtin", "local"])
    def test_retired_uninstall_refuses_locked_non_qualifying_app(self, app_home, origin):
        from kiro_crew.apps.manager import app_dir

        name = "agent-worlds"
        _write_installed(name, InstalledApp(name=name, origin=origin, lifecycle="locked"))
        path = app_dir(name) / "installed.json"
        before = path.read_bytes()
        result = uninstall_app(name, retired_builtin=True)
        assert not result.ok and result.error_code == "not_orphaned"
        assert path.read_bytes() == before

    def test_uninstall_locked_rejected(self, tmp_path, app_home):
        """lifecycle=locked apps cannot be uninstalled."""
        from kiro_crew.apps.discovery import discover_builtin_apps
        from kiro_crew.apps.manager import register_builtin_apps

        register_builtin_apps()
        # Any built-in the wheel still ships is registered locked.
        name = sorted(app["name"] for app in discover_builtin_apps())[0]
        result = uninstall_app(name)
        assert not result.ok
        assert "locked" in result.error


# InstalledApp property tests (Hypothesis)

_valid_origins = st.sampled_from(["builtin", "registry", "local", "external"])


_valid_resources = st.sampled_from(["gateway", "app"])


_valid_lifecycles = st.sampled_from(["gateway", "app", "locked"])


class TestInstalledAppProperties:
    # Feature: app-classification-redesign, Property 1: InstalledApp serialisation round-trips
    @given(
        name=st.from_regex(r"[a-z][a-z0-9\-]{0,20}", fullmatch=True),
        version=st.from_regex(r"[0-9]+\.[0-9]+\.[0-9]+", fullmatch=True),
        enabled=st.booleans(),
        origin=_valid_origins,
        resources=_valid_resources,
        lifecycle=_valid_lifecycles,
    )
    @settings(max_examples=200)
    def test_round_trip_property(self, name, version, enabled, origin, resources, lifecycle):
        """**Validates: Requirements 1.4**"""
        meta = InstalledApp(
            name=name,
            version=version,
            displayName=f"App {name}",
            enabled=enabled,
            installedAt="2026-01-01T00:00:00Z",
            source="test",
            origin=origin,
            resources=resources,
            lifecycle=lifecycle,
        )
        d = meta.to_dict()
        restored = InstalledApp.from_dict(d)
        assert restored.name == meta.name
        assert restored.version == meta.version
        assert restored.enabled == meta.enabled
        assert restored.origin == meta.origin
        assert restored.resources == meta.resources
        assert restored.lifecycle == meta.lifecycle
        assert restored.schemaVersion == meta.schemaVersion

    # Feature: app-classification-redesign, Property 2: invalid field values fall back to defaults
    @given(
        bad_origin=st.text(min_size=1, max_size=10).filter(
            lambda s: s not in {"builtin", "registry", "local", "external"}
        ),
        bad_resources=st.text(min_size=1, max_size=10).filter(
            lambda s: s not in {"gateway", "app"}
        ),
        bad_lifecycle=st.text(min_size=1, max_size=10).filter(
            lambda s: s not in {"gateway", "app", "locked"}
        ),
    )
    @settings(max_examples=200)
    def test_invalid_fields_fallback_property(self, bad_origin, bad_resources, bad_lifecycle):
        """**Validates: Requirements 1.6**"""
        meta = InstalledApp.from_dict(
            {
                "name": "test",
                "origin": bad_origin,
                "resources": bad_resources,
                "lifecycle": bad_lifecycle,
            }
        )
        assert meta.origin == "registry"
        assert meta.resources == "gateway"
        assert meta.lifecycle == "gateway"


# AppResult


class TestAppResult:
    def test_success(self):
        r = AppResult(ok=True, name="x", message="done")
        d = r.to_dict()
        assert d["ok"] is True
        assert d["name"] == "x"
        assert "error" not in d

    def test_failure(self):
        r = AppResult(ok=False, name="x", error="bad")
        d = r.to_dict()
        assert d["ok"] is False
        assert d["error"] == "bad"


class TestEnabledStateTellsUnreadableFromNotInstalled:
    """``app_enabled_state`` exists to keep those apart, and ``is_file()`` cannot.

    ``Path.is_file()`` answers a silent False for a dangling symlink, a directory or fifo,
    a symlink loop and a non-directory parent, none of which is absence. ``hook_reconcile``
    reads this on a 15s tick: a wrong ``False`` tears a live app down, ``None`` defers.
    """

    def test_a_dangling_symlink_is_unknown(self, app_home):
        app_root = app_home / "apps" / "shape-probe"
        app_root.mkdir(parents=True)
        (app_root / "installed.json").symlink_to(app_root / "gone.json")

        assert app_enabled_state("shape-probe") is None

    def test_a_directory_in_its_place_is_unknown(self, app_home):
        (app_home / "apps" / "shape-probe" / "installed.json").mkdir(parents=True)

        assert app_enabled_state("shape-probe") is None

    @pytest.mark.skipif(
        not hasattr(os, "mkfifo"),
        reason="a FIFO is a POSIX-only path shape; os.mkfifo does not exist on Windows",
    )
    def test_a_fifo_in_its_place_is_unknown(self, app_home):
        app_root = app_home / "apps" / "shape-probe"
        app_root.mkdir(parents=True)
        os.mkfifo(app_root / "installed.json")

        assert app_enabled_state("shape-probe") is None

    def test_a_symlink_loop_is_unknown(self, app_home):
        app_root = app_home / "apps" / "shape-probe"
        app_root.mkdir(parents=True)
        (app_root / "installed.json").symlink_to(app_root / "other.json")
        (app_root / "other.json").symlink_to(app_root / "installed.json")

        assert app_enabled_state("shape-probe") is None

    def test_a_non_directory_parent_is_unknown(self, app_home):
        """Something occupies the app directory's own path."""
        (app_home / "apps").mkdir(parents=True, exist_ok=True)
        (app_home / "apps" / "shape-probe").write_text("not a directory", encoding="utf-8")

        assert app_enabled_state("shape-probe") is None

    def test_a_non_directory_parent_is_unknown_under_the_windows_error_class(
        self, app_home, monkeypatch
    ):
        """The verdict must come from the path's SHAPE, not the exception class.

        POSIX raises NotADirectoryError here, but Windows maps ERROR_PATH_NOT_FOUND to
        FileNotFoundError, the class a missing file raises. The Windows mapping is injected so
        this runs on every platform.
        """
        (app_home / "apps").mkdir(parents=True, exist_ok=True)
        (app_home / "apps" / "shape-probe").write_text("not a directory", encoding="utf-8")

        real_stat = Path.stat

        def as_windows(self, *args, **kwargs):
            try:
                return real_stat(self, *args, **kwargs)
            except NotADirectoryError as exc:
                raise FileNotFoundError(2, "No such file or directory", str(self)) from exc

        monkeypatch.setattr(Path, "stat", as_windows)

        assert app_enabled_state("shape-probe") is None

    def test_genuine_absence_stays_false_under_the_windows_error_class(self, app_home, monkeypatch):
        """The control for the above: the shape check must not swallow real absence.

        Uninstall depends on this False, so a fix for the wrong-shape case that also
        reported unknown for a missing file would break the caller it exists to serve.
        """
        (app_home / "apps" / "shape-probe").mkdir(parents=True)

        real_stat = Path.stat

        def as_windows(self, *args, **kwargs):
            try:
                return real_stat(self, *args, **kwargs)
            except NotADirectoryError as exc:
                raise FileNotFoundError(2, "No such file or directory", str(self)) from exc

        monkeypatch.setattr(Path, "stat", as_windows)

        assert app_enabled_state("shape-probe") is False

    def test_a_dangling_windows_junction_ancestor_is_unknown(self, app_home, monkeypatch):
        """A dangling junction occupies the path while looking absent to every predicate.

        ``is_symlink`` is False for a Windows junction, so a dangling one reads
        ``is_dir=False, exists=False, is_symlink=False``. Fed as a SHAPE (no POSIX junction
        exists): a missing path already has that shape, so only the junction probe is stubbed.
        """
        (app_home / "apps").mkdir(parents=True, exist_ok=True)
        junction = app_home / "apps" / "shape-probe"
        assert not junction.exists() and not junction.is_symlink() and not junction.is_dir()

        monkeypatch.setattr(
            "kiro_crew.apps.manager.is_link_or_junction",
            lambda path: Path(path) == junction,
        )

        assert app_enabled_state("shape-probe") is None

    def test_a_dangling_junction_at_the_metadata_path_is_unknown(self, app_home, monkeypatch):
        """The same shape ON the metadata path, which the ancestor walk cannot reach.

        ``Path.parents`` excludes the path itself, so `_absence_is_genuine` never inspects
        `installed.json`, and `is_symlink` alone answers False for a junction.
        """
        (app_home / "apps" / "shape-probe").mkdir(parents=True)
        meta = app_home / "apps" / "shape-probe" / "installed.json"
        assert not meta.exists() and not meta.is_symlink() and not meta.is_dir()

        monkeypatch.setattr(
            "kiro_crew.apps.manager.is_link_or_junction",
            lambda path: Path(path) == meta,
        )

        assert app_enabled_state("shape-probe") is None

    def test_an_unreadable_directory_was_already_correct(self, app_home):
        """The boundary: is_file() RE-RAISES EACCES, so this case never regressed.

        Kept so the distinction is pinned -- the bug was path SHAPES reading as
        absence, not permission faults.
        """
        app_root = app_home / "apps" / "shape-probe"
        app_root.mkdir(parents=True)
        (app_root / "installed.json").write_text('{"enabled": true}', encoding="utf-8")
        os.chmod(app_root, 0o000)
        try:
            if os.access(app_root / "installed.json", os.R_OK):
                pytest.skip("this user bypasses directory permissions")
            assert app_enabled_state("shape-probe") is None
        finally:
            os.chmod(app_root, stat.S_IRWXU)

    def test_nothing_there_is_still_a_definite_false(self, app_home):
        """The one case that DOES mean not installed, which uninstall relies on."""
        (app_home / "apps" / "shape-probe").mkdir(parents=True)

        assert app_enabled_state("shape-probe") is False

    def test_a_readable_record_still_reports_its_flag(self, app_home):
        app_root = app_home / "apps" / "shape-probe"
        app_root.mkdir(parents=True)
        (app_root / "installed.json").write_text(
            '{"name": "shape-probe", "enabled": false}', encoding="utf-8"
        )

        assert app_enabled_state("shape-probe") is False

        (app_root / "installed.json").write_text(
            '{"name": "shape-probe", "enabled": true}', encoding="utf-8"
        )

        assert app_enabled_state("shape-probe") is True

    @staticmethod
    def _link_record_to(app_home, target: Path, *, enabled: bool) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({"name": "shape-probe", "enabled": enabled}), encoding="utf-8")
        app_root = app_home / "apps" / "shape-probe"
        app_root.mkdir(parents=True)
        (app_root / "installed.json").symlink_to(target)

    def test_a_link_into_a_protected_location_is_unknown_and_not_read(
        self, app_home, tmp_path, monkeypatch
    ):
        """The record is screened as the owner lookup screens it: a refusal is None."""
        home = tmp_path / "home"
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setattr(Path, "home", lambda: home)
        self._link_record_to(app_home, home / ".aws" / "installed.json", enabled=True)

        def no_read(self, *args, **kwargs):
            raise AssertionError(f"read {self} past the screen")

        monkeypatch.setattr(Path, "read_text", no_read)

        assert app_enabled_state("shape-probe") is None

    @pytest.mark.parametrize("enabled", [True, False])
    def test_a_link_to_an_ordinary_file_still_reports_its_flag(
        self, app_home, tmp_path, monkeypatch, enabled
    ):
        """The control: the screen refuses protected targets only, not every link."""
        home = tmp_path / "home"
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setattr(Path, "home", lambda: home)
        self._link_record_to(app_home, home / "elsewhere" / "installed.json", enabled=enabled)

        assert app_enabled_state("shape-probe") is enabled

    def test_a_regular_record_reads_beside_an_unlistable_apps_entry(self, app_home):
        """A looped apps entry fences the whole apps folder; a regular record still reads."""
        app_root = app_home / "apps" / "shape-probe"
        app_root.mkdir(parents=True)
        (app_root / "installed.json").write_text(
            '{"name": "shape-probe", "enabled": true}', encoding="utf-8"
        )
        (app_home / "apps" / "loop").symlink_to(app_home / "apps" / "loop")

        assert app_enabled_state("shape-probe") is True


class TestEnabledReadsStrictly:
    """Only a JSON boolean ``true`` (or a missing key) reads as enabled.

    ``bool(data.get("enabled", True))`` made any non-empty string enabled, so
    ``"enabled": "false"`` turned an app ON for every reader. Each reader family
    is checked, since they all share ``InstalledApp.from_dict``.
    """

    @pytest.mark.parametrize("value", ["false", "true", "0", "no", 1, 0, None, [], {}])
    def test_from_dict_reads_a_non_boolean_as_disabled(self, value):
        assert InstalledApp.from_dict({"name": "x", "enabled": value}).enabled is False

    @pytest.mark.parametrize("value", [True, False])
    def test_from_dict_keeps_a_real_boolean(self, value):
        assert InstalledApp.from_dict({"name": "x", "enabled": value}).enabled is value

    def test_a_missing_key_still_reads_as_enabled(self):
        assert InstalledApp.from_dict({"name": "x"}).enabled is True

    def _write_record(self, app_home, enabled):
        app_root = app_home / "apps" / "strict-probe"
        app_root.mkdir(parents=True)
        (app_root / "installed.json").write_text(
            json.dumps({"name": "strict-probe", "enabled": enabled}), encoding="utf-8"
        )

    def test_every_reader_reports_a_string_false_as_disabled(self, app_home):
        self._write_record(app_home, "false")

        assert app_enabled_state("strict-probe") is False
        assert is_app_enabled("strict-probe") is False
        assert get_app("strict-probe")["enabled"] is False
        rows = [r for r in list_apps() if r.get("name") == "strict-probe"]
        assert [r["enabled"] for r in rows] == [False]

    def test_every_reader_reports_a_real_true_as_enabled(self, app_home):
        self._write_record(app_home, True)

        assert app_enabled_state("strict-probe") is True
        assert is_app_enabled("strict-probe") is True
        assert get_app("strict-probe")["enabled"] is True
        rows = [r for r in list_apps() if r.get("name") == "strict-probe"]
        assert [r["enabled"] for r in rows] == [True]


class TestRecordThatIsNotAnObject:
    """An ``installed.json`` that parses but is not an object is reported as damaged.

    Never read as "not installed" (that would let install and cleanup paths treat
    the tree as a leftover), and never allowed to take the whole listing down.
    """

    def _write(self, app_home, name, payload):
        app_root = app_home / "apps" / name
        app_root.mkdir(parents=True)
        path = app_root / "installed.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    @pytest.mark.parametrize("payload", [[], None, "x", 3])
    def test_the_listing_skips_it_and_keeps_the_others(self, app_home, payload):
        bad = self._write(app_home, "bad-record", payload)
        self._write(app_home, "good-record", {"name": "good-record", "enabled": True})
        before = bad.read_bytes()

        try:
            names = [r.get("name") for r in list_apps()]
        except AttributeError as exc:
            pytest.fail(f"one damaged record took the listing down: {exc}")

        assert "good-record" in names
        assert "bad-record" not in names
        assert bad.read_bytes() == before

    def test_readers_get_one_typed_error_not_absent(self, app_home):
        from kiro_crew.apps.manager_records import InstalledRecordShapeError

        self._write(app_home, "bad-record", [])
        with pytest.raises(InstalledRecordShapeError):
            _read_installed("bad-record")
        assert app_enabled_state("bad-record") is None

    @pytest.mark.parametrize("payload", [[], None, "x", 3])
    def test_install_and_update_refuse_it_and_leave_it_as_it_is(self, app_home, tmp_path, payload):
        from kiro_crew.apps.manager_records import InstalledRecordShapeError

        src = _make_app_source(tmp_path, name="bad-record")
        bad = self._write(app_home, "bad-record", payload)
        before = bad.read_bytes()

        try:
            results = (install_app(src), update_app(src, expected_name="bad-record"))
        except InstalledRecordShapeError as exc:
            pytest.fail(f"the damaged record escaped as an exception: {exc}")
        for result in results:
            assert result.ok is False
            assert result.to_dict()["code"] == "app_record_damaged"
            assert "'bad-record' has a damaged installed.json" in result.error
        assert bad.read_bytes() == before

    def test_the_orphan_scan_never_marks_it_for_teardown(self, app_home):
        from kiro_crew.apps.manager_builtins import (
            detect_orphaned_builtins,
            invalidate_orphan_cache,
        )

        self._write(app_home, "bad-record", [])
        invalidate_orphan_cache()
        assert "bad-record" not in detect_orphaned_builtins()

    def test_a_legacy_record_with_a_non_string_source_still_reads(self, app_home):
        self._write(app_home, "legacy-record", {"name": "legacy-record", "source": 1})
        assert _read_installed("legacy-record").name == "legacy-record"


class TestListingReusesTheWalk:
    """``list_apps`` walks the apps folder only when the folder changed.

    Strays (entries with no record) cost nothing on an unchanged folder, while each
    record is still read on every call, so an in-place edit shows at once.
    """

    _SETTLED_NS = 1_000_000_000_000_000_000  # 2001, long past the settle window

    def _record(self, app_home, name, **fields):
        root = app_home / "apps" / name
        root.mkdir(parents=True, exist_ok=True)
        (root / "installed.json").write_text(
            json.dumps({"name": name, "enabled": True, **fields}), encoding="utf-8"
        )

    def _settle(self, app_home, ns=_SETTLED_NS):
        os.utime(app_home / "apps", ns=(ns, ns))

    def _count_walks(self, monkeypatch, app_home):
        from kiro_crew.apps import manager_records

        walks: list[str] = []
        real = manager_records.os.scandir
        # manager_records.os is the shared os module, so other callers' one-time
        # scans of the apps folder (credential masks, orphaned built-ins, the
        # grants import) reach this patch too; only the listing's own walk counts.
        listing_walk = manager_records._recorded_app_names.__code__

        def counting(path=".", *args, **kwargs):
            if sys._getframe(1).f_code is listing_walk:
                walks.append(os.fspath(path))
            return real(path, *args, **kwargs)

        monkeypatch.setattr(manager_records.os, "scandir", counting)
        return walks

    def test_an_unchanged_folder_is_not_walked_again(self, app_home, monkeypatch):
        self._record(app_home, "real-app")
        for i in range(5):
            (app_home / "apps" / f"stray-{i}" / "data").mkdir(parents=True)
        self._settle(app_home)
        walks = self._count_walks(monkeypatch, app_home)

        first = [r["name"] for r in list_apps()]
        second = [r["name"] for r in list_apps()]

        assert first == second == ["real-app"]
        assert len(walks) == 1

    def test_a_changed_folder_is_walked_again(self, app_home, monkeypatch):
        self._record(app_home, "real-app")
        self._settle(app_home)
        walks = self._count_walks(monkeypatch, app_home)

        assert [r["name"] for r in list_apps()] == ["real-app"]
        (app_home / "apps" / "stray" / "data").mkdir(parents=True)
        # Two seconds, so the stamp also moves on a volume that stores two-second stamps.
        self._settle(app_home, ns=self._SETTLED_NS + 2_000_000_000)
        assert [r["name"] for r in list_apps()] == ["real-app"]

        assert walks == [os.fspath(app_home / "apps")] * 2

    def test_an_in_place_record_edit_is_seen(self, app_home):
        self._record(app_home, "real-app", version="1.0.0")
        self._settle(app_home)
        assert [r["version"] for r in list_apps()] == ["1.0.0"]

        self._record(app_home, "real-app", version="2.0.0")
        self._settle(app_home)

        assert [r["version"] for r in list_apps()] == ["2.0.0"]

    def test_a_record_written_into_a_stray_entry_is_listed(self, app_home):
        (app_home / "apps" / "late-app" / "data").mkdir(parents=True)
        self._settle(app_home)
        assert list_apps() == []

        _write_installed("late-app", InstalledApp(name="late-app"))

        # Touched, so another process's listing sees the new record too.
        assert (app_home / "apps").stat().st_mtime_ns != self._SETTLED_NS
        assert [r["name"] for r in list_apps()] == ["late-app"]

    def test_a_scan_started_inside_the_settle_window_is_not_reused(self, app_home, monkeypatch):
        from kiro_crew.apps import manager_records
        from kiro_crew.testing.clock import ManualClock

        apps_root = app_home / "apps"
        (apps_root / "late-app" / "data").mkdir(parents=True)
        self._settle(app_home)
        clock = ManualClock(start=self._SETTLED_NS / 1e9 + 2)  # inside the 3 s window
        clock.install(monkeypatch, manager_records)
        real_scandir = manager_records.os.scandir
        # manager_records.os is the shared os module: only the listing's own walk
        # moves the clock, not another caller's scan of the apps folder.
        listing_walk = manager_records._recorded_app_names.__code__

        def slow_walk(path=".", *args, **kwargs):
            if sys._getframe(1).f_code is listing_walk:
                clock.advance(5)  # the walk ends past the window
            return real_scandir(path, *args, **kwargs)

        monkeypatch.setattr(manager_records.os, "scandir", slow_walk)

        assert list_apps() == []
        self._record(app_home, "late-app")
        self._settle(app_home)  # The write landed in the same timestamp tick.

        assert [record["name"] for record in list_apps()] == ["late-app"]

    @pytest.mark.skipif(os.name == "nt", reason="chmod does not deny directory search on Windows")
    @pytest.mark.skipif(
        getattr(os, "geteuid", lambda: 0)() == 0,
        reason="root bypasses directory search permissions",
    )
    def test_a_transient_inspection_failure_is_not_reused(self, app_home):
        self._record(app_home, "temporarily-unreadable")
        app_root = app_home / "apps" / "temporarily-unreadable"
        original_mode = stat.S_IMODE(app_root.stat().st_mode)
        self._settle(app_home)

        app_root.chmod(0)
        try:
            assert list_apps() == []
        finally:
            app_root.chmod(original_mode)

        assert [record["name"] for record in list_apps()] == ["temporarily-unreadable"]

    def test_a_symlink_loop_entry_is_skipped(self, app_home):
        self._record(app_home, "real-app")
        (app_home / "apps" / "loop").symlink_to(app_home / "apps" / "loop")

        assert [r["name"] for r in list_apps()] == ["real-app"]

    def test_a_record_moved_aside_and_back_is_listed(self, app_home):
        self._record(app_home, "real-app")
        self._settle(app_home)
        assert [r["name"] for r in list_apps()] == ["real-app"]
        record = app_home / "apps" / "real-app" / "installed.json"
        aside = record.with_name("installed.json.aside")

        record.rename(aside)
        (app_home / "apps" / "other").mkdir()
        self._settle(app_home, ns=self._SETTLED_NS + 1)  # a new walk, with the record away
        assert list_apps() == []
        aside.rename(record)  # moves the entry's mtime, not the apps folder's

        assert [r["name"] for r in list_apps()] == ["real-app"]

    def test_a_record_moved_aside_right_after_install_is_listed(self, app_home):
        (app_home / "apps").mkdir(parents=True, exist_ok=True)
        _write_installed("new-app", InstalledApp(name="new-app"))
        assert [r["name"] for r in list_apps()] == ["new-app"]  # a scan inside the window
        record = app_home / "apps" / "new-app" / "installed.json"
        aside = record.with_name("installed.json.aside")

        record.rename(aside)
        self._settle(app_home)
        assert list_apps() == []
        aside.rename(record)

        assert [r["name"] for r in list_apps()] == ["new-app"]


class TestTheGrantsRowReadsTheStoreOnly:
    """An app row's ``approvedGrants`` comes from the protected store alone.

    ``list_apps`` and ``get_app`` read each install record before they build a row, so
    the grants part of the row reads only the store.
    """

    _STORED = {"approvedGrants": {"api": ["/api/sessions"], "events": ["slots:own"]}}

    def _install(self, tmp_path, name):
        src = _make_app_source(
            tmp_path, name, permissions={"api": ["/api/sessions"], "events": ["slots:own"]}
        )
        result = install_app(src)
        assert result.ok, result.error

    def _count_record_reads(self, monkeypatch):
        reads: collections.Counter[str] = collections.Counter()
        real = manager._read_installed

        def counting(name, *args, **kwargs):
            reads[name] += 1
            return real(name, *args, **kwargs)

        # Through the facade, which patches every owner's binding of the name.
        monkeypatch.setattr(manager, "_read_installed", counting)
        return reads

    def test_the_grants_row_reads_no_install_record(self, app_home, tmp_path, monkeypatch):
        self._install(tmp_path, "grants-app")
        reads = self._count_record_reads(monkeypatch)

        assert manager._approved_grants_row("grants-app") == self._STORED
        assert reads == {}

    def test_get_app_reads_its_record_once(self, app_home, tmp_path, monkeypatch):
        self._install(tmp_path, "grants-app")
        reads = self._count_record_reads(monkeypatch)

        assert get_app("grants-app")["approvedGrants"] == self._STORED["approvedGrants"]
        # A read budget: a new reader in get_app raises it on purpose, here.
        assert reads == {"grants-app": 1}

    def _assert_shown(self, name, expected):
        """The row, ``get_app``, ``list_apps`` and the grant checks all give *expected*."""
        assert manager._approved_grants_row(name) == {"approvedGrants": expected}
        assert get_app(name)["approvedGrants"] == expected
        assert [row["approvedGrants"] for row in list_apps()] == [expected]
        effective = manager._effective_approved_grants(name, manager._read_installed(name))
        assert {family: effective[family] for family in ("api", "events")} == expected

    def test_the_row_shows_the_stored_set(self, app_home, tmp_path):
        self._install(tmp_path, "grants-app")
        self._assert_shown("grants-app", self._STORED["approvedGrants"])

        # A stored subset of what the manifest declares: the row shows the store.
        subset = {"api": [], "events": ["slots:own"]}
        manager._write_approved_grants("grants-app", subset)
        self._assert_shown("grants-app", subset)

        # The store gone: nothing is approved, and the row says so.
        manager._write_approved_grants("grants-app", None)
        self._assert_shown("grants-app", {"api": [], "events": []})


class TestTheRowAndItsConsentCheckShareOneManifestRead:
    """``list_apps`` and ``get_app`` read an app's ``app.json`` once.

    Each hands ``_read_installed`` a reader of the manifest, so the record's consent
    check and the caller share one read, made only after the record is read. Nothing
    is kept between calls: the next call reads every manifest again. The apps here
    declare no grant family, so no grant lookup (``staged_app_grants``) reads the
    record again. The frame-sources scan reads only an enabled app's manifest.
    """

    def _app(self, app_home, name, *, record=None, **manifest):
        root = app_home / "apps" / name
        root.mkdir(parents=True, exist_ok=True)
        body = {"name": name, "version": "1.0.0", "displayName": name, "description": "d"}
        (root / "app.json").write_text(json.dumps({**body, **manifest}), encoding="utf-8")
        (root / "installed.json").write_text(
            json.dumps({"name": name, "version": "1.0.0", "enabled": True, **(record or {})}),
            encoding="utf-8",
        )

    def _count_manifest_reads(self, monkeypatch, app_home):
        from kiro_crew.apps.manifest import AppManifest

        reads: collections.Counter[str] = collections.Counter()
        real = AppManifest.from_json_file.__func__
        apps = app_home / "apps"

        def counting(cls, path):
            if Path(path).parent.parent == apps:
                reads[Path(path).parent.name] += 1
            return real(cls, path)

        monkeypatch.setattr(AppManifest, "from_json_file", classmethod(counting))
        return reads

    def test_a_listing_reads_each_manifest_once(self, app_home, monkeypatch):
        for name in ("app-a", "app-b", "app-c"):
            self._app(app_home, name)
        list_apps()  # the folder walk and the grant stores' one-time freeze
        reads = self._count_manifest_reads(monkeypatch, app_home)

        assert [r["name"] for r in list_apps()] == ["app-a", "app-b", "app-c"]
        assert reads == {"app-a": 1, "app-b": 1, "app-c": 1}

    def test_get_app_reads_its_manifest_once(self, app_home, monkeypatch):
        self._app(app_home, "app-a")
        get_app("app-a")  # the grant store's one-time freeze reads the manifest too
        reads = self._count_manifest_reads(monkeypatch, app_home)

        assert get_app("app-a")["name"] == "app-a"
        assert reads == {"app-a": 1}

    def test_the_frame_sources_scan_reads_only_an_enabled_apps_manifest(
        self, app_home, monkeypatch
    ):
        from kiro_crew.apps import frame_sources

        # The disabled record does not settle consent on its own, yet the scan reads
        # only its enabled state, so its manifest is not read.
        self._app(app_home, "on-app")
        self._app(app_home, "off-app", record={"enabled": False})
        reads = self._count_manifest_reads(monkeypatch, app_home)

        assert frame_sources._scan() == []
        assert reads == {"on-app": 1}

    def test_the_record_is_judged_before_the_manifest_is_read(self, app_home, monkeypatch):
        from kiro_crew.apps import frame_sources

        # A damaged record, a folder with no record, and a disabled app whose record
        # settles consent on its own: none of them needs the manifest.
        self._app(app_home, "broken")
        (app_home / "apps" / "broken" / "installed.json").write_text("[]", encoding="utf-8")
        self._app(app_home, "no-record")
        (app_home / "apps" / "no-record" / "installed.json").unlink()
        self._app(
            app_home, "held", record={"enabled": False, "sessionApprovalConsentPending": True}
        )
        list_apps()  # the folder walk and the grant stores' one-time freeze
        reads = self._count_manifest_reads(monkeypatch, app_home)

        assert frame_sources._scan() == []
        assert reads == {}
        # The listed row reads its own manifest; the damaged record is skipped unread.
        assert [r["name"] for r in list_apps()] == ["held"]
        assert reads == {"held": 1}

    def test_an_app_whose_manifest_is_missing_or_unparseable_is_still_listed(self, app_home):
        # No manifest to hand over: the row has none, and the consent check finds none.
        self._app(app_home, "no-manifest")
        (app_home / "apps" / "no-manifest" / "app.json").unlink()
        self._app(app_home, "bad-manifest")
        (app_home / "apps" / "bad-manifest" / "app.json").write_text("{", encoding="utf-8")
        expected = {"bad-manifest": ({}, False), "no-manifest": ({}, False)}

        listed = {
            r["name"]: (r["manifest"], r["sessionApprovalConsentPending"]) for r in list_apps()
        }
        single = {
            n: (get_app(n)["manifest"], get_app(n)["sessionApprovalConsentPending"])
            for n in expected
        }

        assert listed == single == expected

    def test_list_and_get_agree_on_consent(self, app_home):
        # No consent key, the grant declared: never consented, so pending.
        self._app(app_home, "unrecorded", permissions={"sessionApproval": True})
        # Consented before the member-thread scope was declared: pending again.
        self._app(
            app_home,
            "scope-added",
            record={"sessionApprovalConsentPending": False},
            permissions={"sessionApproval": True, "memberThreads": True},
        )
        # Consented with the scope: not pending.
        self._app(
            app_home,
            "consented",
            record={"sessionApprovalConsentPending": False, "memberThreadsConsented": True},
            permissions={"sessionApproval": True, "memberThreads": True},
        )
        # Nothing to consent to.
        self._app(app_home, "plain")
        expected = {"consented": False, "plain": False, "scope-added": True, "unrecorded": True}

        listed = {r["name"]: r["sessionApprovalConsentPending"] for r in list_apps()}
        single = {n: get_app(n)["sessionApprovalConsentPending"] for n in expected}

        assert listed == single == expected

    def test_a_failed_read_is_not_kept_for_the_rest_of_the_call(self, app_home, monkeypatch):
        from kiro_crew.apps.manifest import AppManifest

        # The consent check's read fails once; the row's own use reads again, as the
        # second read on main did, and shows the manifest.
        self._app(app_home, "app-a", version="2.0.0")
        get_app("app-a")  # the grant store's one-time freeze reads the manifest too
        real = AppManifest.from_json_file.__func__
        calls: list[object] = []

        def first_fails(cls, path):
            calls.append(path)
            if len(calls) == 1:
                raise OSError(5, "Input/output error")
            return real(cls, path)

        monkeypatch.setattr(AppManifest, "from_json_file", classmethod(first_fails))

        assert get_app("app-a")["manifest"]["version"] == "2.0.0"
        assert len(calls) == 2

    def test_the_next_call_reads_an_edited_manifest(self, app_home, monkeypatch):
        self._app(app_home, "app-a")
        assert [r["sessionApprovalConsentPending"] for r in list_apps()] == [False]
        assert get_app("app-a")["sessionApprovalConsentPending"] is False
        reads = self._count_manifest_reads(monkeypatch, app_home)

        # The manifest gains the grant in place; the record is not touched.
        manifest = app_home / "apps" / "app-a" / "app.json"
        data = json.loads(manifest.read_text(encoding="utf-8"))
        manifest.write_text(
            json.dumps({**data, "version": "2.0.0", "permissions": {"sessionApproval": True}}),
            encoding="utf-8",
        )

        rows = list_apps()
        assert [(r["sessionApprovalConsentPending"], r["manifest"]["version"]) for r in rows] == [
            (True, "2.0.0")
        ]
        single = get_app("app-a")
        assert (single["sessionApprovalConsentPending"], single["manifest"]["version"]) == (
            True,
            "2.0.0",
        )
        assert reads == {"app-a": 2}


class TestARecordReaderThatUsesNoConsentFlagSkipsTheCheck:
    """``builtin_owns_installed``, the frame-sources scan and the skills catalog's
    disabled-app check read an app's record only.

    None reads ``sessionApprovalConsentPending``, so each reads the record with
    ``check_consent=False`` and opens no ``app.json`` for the consent check. The
    owner's disable still applies, and every other field is the one the check reads.
    """

    _app = TestTheRowAndItsConsentCheckShareOneManifestRead._app
    _count_manifest_reads = TestTheRowAndItsConsentCheckShareOneManifestRead._count_manifest_reads

    def _ownership(self):
        return {
            name: manager.builtin_owns_installed(name)
            for name in ("shipped", "older", "shadow", "absent")
        }

    def _owners(self, app_home):
        self._app(app_home, "shipped", record={"source": "builtin"})
        self._app(app_home, "older", record={"origin": "builtin"})
        self._app(app_home, "shadow", record={"source": "/src/shadow", "origin": "local"})

    def test_builtin_ownership_reads_no_manifest(self, app_home, monkeypatch):
        # None of these records settles consent on its own, so the consent check would
        # read each manifest; the ownership answer reads only source and origin.
        self._owners(app_home)
        reads = self._count_manifest_reads(monkeypatch, app_home)

        owned = self._ownership()

        assert owned == {"shipped": True, "older": True, "shadow": False, "absent": False}
        assert reads == {}

    def test_builtin_ownership_does_not_depend_on_the_manifest(self, app_home, monkeypatch):
        # The record alone decides: an app.json whose stat raises, which the consent
        # check would raise from, does not change the answer, as a missing one does not.
        self._owners(app_home)
        real_is_file = Path.is_file
        apps = app_home / "apps"

        def is_file(path, **kwargs):
            if path.name == "app.json" and path.parent.parent == apps:
                raise PermissionError(13, "Permission denied", str(path))
            return real_is_file(path, **kwargs)

        monkeypatch.setattr(Path, "is_file", is_file)

        assert self._ownership() == {
            "shipped": True,
            "older": True,
            "shadow": False,
            "absent": False,
        }

    def test_the_first_party_names_read_no_data_home_manifest(self, app_home, monkeypatch):
        from kiro_crew.apps.execution import builtin_app_names

        manager.register_builtin_apps()
        records = {
            path.parent.name: json.loads(path.read_text(encoding="utf-8"))
            for path in (app_home / "apps").glob("*/installed.json")
        }
        registered = {name for name, record in records.items() if record.get("source") == "builtin"}
        assert registered, "premise: registration installed the built-ins"
        # Premise: no built-in record settles consent on its own, so the check would read.
        assert not any(
            records[name].get("sessionApprovalConsentPending") is True
            or records[name].get("memberThreadsConsented") is True
            for name in registered
        )
        reads = self._count_manifest_reads(monkeypatch, app_home)

        assert builtin_app_names() == registered
        assert reads == {}

        # A user record under a shipped name drops out at the next read.
        user = sorted(registered)[0]
        record = app_home / "apps" / user / "installed.json"
        record.write_text(
            json.dumps({**records[user], "source": "/src/user-copy", "origin": "local"}),
            encoding="utf-8",
        )
        assert builtin_app_names() == registered - {user}
        assert reads == {}

    def test_an_owner_disabled_app_stays_out_of_the_scan_unread(self, app_home, monkeypatch):
        from kiro_crew.apps import frame_sources, protected_app_state

        self._app(app_home, "held-off")
        protected_app_state.set_owner_disabled("held-off", True)
        reads = self._count_manifest_reads(monkeypatch, app_home)

        assert frame_sources._scan() == []
        assert reads == {}
        assert manager._read_installed("held-off", check_consent=False).enabled is False

    def test_the_skills_disabled_app_check_reads_no_manifest(self, app_home, monkeypatch):
        # Asked on every message; the answer is the one a listing gives, an app whose
        # app.json does not parse included, without opening any app.json.
        from kiro_crew.apps import protected_app_state
        from kiro_crew.skill_runtime import catalog

        self._app(app_home, "on-app")
        self._app(app_home, "off-app", record={"enabled": False})
        self._app(app_home, "held-off")
        protected_app_state.set_owner_disabled("held-off", True)
        self._app(app_home, "broken", record={"enabled": False})
        (app_home / "apps" / "broken" / "app.json").write_text("{", encoding="utf-8")
        listed = {app["name"] for app in list_apps() if not app["enabled"]}
        reads = self._count_manifest_reads(monkeypatch, app_home)

        assert catalog._disabled_app_names() == listed == {"off-app", "held-off", "broken"}
        assert reads == {}

    def test_only_the_pending_flag_differs_from_a_checked_read(self, app_home):
        # The stored flag, then the record with the check: declared and never consented,
        # consented before the member-thread scope, held pending, nothing to consent to.
        self._app(app_home, "unrecorded", permissions={"sessionApproval": True})
        self._app(
            app_home,
            "scope-added",
            record={"sessionApprovalConsentPending": False},
            permissions={"sessionApproval": True, "memberThreads": True},
        )
        self._app(
            app_home,
            "held",
            record={"enabled": False, "sessionApprovalConsentPending": True},
            permissions={"sessionApproval": True},
        )
        self._app(app_home, "plain")
        names = ("unrecorded", "scope-added", "held", "plain")

        checked = {name: _read_installed(name) for name in names}
        unchecked = {name: _read_installed(name, check_consent=False) for name in names}

        assert {n: r.sessionApprovalConsentPending for n, r in unchecked.items()} == {
            "unrecorded": False,
            "scope-added": False,
            "held": True,
            "plain": False,
        }
        assert {n: r.sessionApprovalConsentPending for n, r in checked.items()} == {
            "unrecorded": True,
            "scope-added": True,
            "held": True,
            "plain": False,
        }
        for name in names:
            pending = checked[name].sessionApprovalConsentPending
            unchecked[name].sessionApprovalConsentPending = pending
        assert unchecked == checked
