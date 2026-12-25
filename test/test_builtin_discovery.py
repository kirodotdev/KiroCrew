"""Property tests for Builtin Auto-Discovery.

Feature: app-sdk-gateway-hooks
Properties 7, 8: Discovery finds valid manifests with correct classification.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from kiro_crew.apps.discovery import discover_builtin_apps
from kiro_crew.apps.manifest import RESERVED_APP_NAMES, UNPORTABLE_APP_NAMES

# Helpers


def _write_manifest(app_dir: Path, manifest: dict) -> None:
    """Write an app.json manifest to a directory."""
    app_dir.mkdir(parents=True, exist_ok=True)
    (app_dir / "app.json").write_text(json.dumps(manifest, indent=2))


def _valid_manifest(name: str) -> dict:
    """Create a minimal valid manifest."""
    return {
        "name": name,
        "version": "1.0.0",
        "displayName": name.replace("-", " ").title(),
        "description": f"Test app {name}",
        "author": "test",
    }


# Strategies

def _app_name() -> st.SearchStrategy[str]:
    """Generate valid kebab-case app names (no trailing hyphens).

    Excludes ``RESERVED_APP_NAMES`` and ``UNPORTABLE_APP_NAMES`` (imported from
    the validator itself, so the strategy tracks the source of truth): manifest
    validation correctly rejects those names, so a draw like ``aux`` would yield
    zero discovered apps and fail the "exactly K valid manifests" properties.
    """
    return (
        st.from_regex(r"[a-z][a-z0-9]+(-[a-z0-9]+)*", fullmatch=True)
        .filter(lambda s: len(s) <= 15)
        .filter(lambda s: s not in UNPORTABLE_APP_NAMES and s not in RESERVED_APP_NAMES)
    )


# Property 7: Builtin discovery finds all valid manifests


class TestBuiltinDiscovery:
    """Property 7: Builtin discovery finds all valid manifests.

    **Validates: Requirements 3.1**
    """

    @settings(max_examples=50, suppress_health_check=[HealthCheck.function_scoped_fixture])
    @given(
        valid_names=st.lists(_app_name(), min_size=0, max_size=5, unique=True),
        invalid_count=st.integers(min_value=0, max_value=3),
    )
    def test_discovers_exactly_valid_manifests(
        self, valid_names: list[str], invalid_count: int, tmp_path: Path,
    ) -> None:
        """Discovery returns exactly K entries for K valid manifests."""
        import uuid
        work_dir = tmp_path / uuid.uuid4().hex
        work_dir.mkdir()

        for name in valid_names:
            _write_manifest(work_dir / name, _valid_manifest(name))

        # Create invalid directories (no manifest or bad manifest)
        for i in range(invalid_count):
            bad_dir = work_dir / f"invalid-{i}"
            bad_dir.mkdir()
            if i % 2 == 0:
                # Missing app.json
                pass
            else:
                # Invalid JSON
                (bad_dir / "app.json").write_text("not json{{{")

        # Also create non-directory files (should be skipped)
        (work_dir / "README.md").write_text("# Builtins")

        apps = discover_builtin_apps(work_dir)
        discovered_names = {a["name"] for a in apps}

        assert discovered_names == set(valid_names)
        assert len(apps) == len(valid_names)

    def test_empty_directory_returns_empty(self, tmp_path: Path) -> None:
        """Empty builtins directory returns empty list."""
        apps = discover_builtin_apps(tmp_path)
        assert apps == []

    def test_nonexistent_directory_returns_empty(self, tmp_path: Path) -> None:
        """Non-existent directory returns empty list."""
        apps = discover_builtin_apps(tmp_path / "nonexistent")
        assert apps == []

    def test_skips_hidden_and_underscore_dirs(self, tmp_path: Path) -> None:
        """Directories starting with . or _ are skipped."""
        _write_manifest(tmp_path / ".hidden", _valid_manifest("hidden"))
        _write_manifest(tmp_path / "__pycache__", _valid_manifest("pycache"))
        _write_manifest(tmp_path / "valid-app", _valid_manifest("valid-app"))

        apps = discover_builtin_apps(tmp_path)
        assert len(apps) == 1
        assert apps[0]["name"] == "valid-app"

    def test_skips_manifest_with_validation_errors(self, tmp_path: Path) -> None:
        """Manifests that fail validation are skipped."""
        # Missing required fields
        bad_dir = tmp_path / "bad-app"
        bad_dir.mkdir()
        (bad_dir / "app.json").write_text(json.dumps({"name": "bad-app"}))

        _write_manifest(tmp_path / "good-app", _valid_manifest("good-app"))

        apps = discover_builtin_apps(tmp_path)
        assert len(apps) == 1
        assert apps[0]["name"] == "good-app"


# Property 8: Discovered builtins have correct classification


class TestBuiltinClassification:
    """Property 8: Discovered builtins have correct classification.

    **Validates: Requirements 3.2**
    """

    @settings(max_examples=50, suppress_health_check=[HealthCheck.function_scoped_fixture])
    @given(name=_app_name())
    def test_discovered_app_has_required_fields(self, name: str, tmp_path: Path) -> None:
        """Each discovered app has name, version, displayName, description."""
        import uuid
        work_dir = tmp_path / uuid.uuid4().hex
        work_dir.mkdir()
        _write_manifest(work_dir / name, _valid_manifest(name))
        apps = discover_builtin_apps(work_dir)

        assert len(apps) == 1
        app = apps[0]
        assert app["name"] == name
        assert app["version"] == "1.0.0"
        assert app["displayName"]
        assert app["description"]

    def test_preserves_extra_fields(self, tmp_path: Path) -> None:
        """Extra fields like defaultEnabled and highlights are preserved."""
        manifest = _valid_manifest("my-app")
        manifest["defaultEnabled"] = False
        manifest["highlights"] = ["Feature 1", "Feature 2"]
        manifest["tags"] = ["test", "demo"]

        _write_manifest(tmp_path / "my-app", manifest)
        apps = discover_builtin_apps(tmp_path)

        assert len(apps) == 1
        app = apps[0]
        assert app["defaultEnabled"] is False
        assert app["highlights"] == ["Feature 1", "Feature 2"]
        assert app["tags"] == ["test", "demo"]

    def test_preserves_permissions_and_ui(self, tmp_path: Path) -> None:
        """Permissions and UI config are preserved in discovery output."""
        manifest = _valid_manifest("ui-app")
        manifest["permissions"] = {"api": ["/api/test"], "events": ["test_event"], "cron": True}
        manifest["ui"] = {"pages": [{"route": "/test", "label": "Test", "icon": "Zap"}]}

        _write_manifest(tmp_path / "ui-app", manifest)
        apps = discover_builtin_apps(tmp_path)

        assert len(apps) == 1
        app = apps[0]
        assert app["permissions"]["api"] == ["/api/test"]
        assert app["permissions"]["cron"] is True
        assert app["ui"]["pages"][0]["route"] == "/test"

    def test_preserves_backend_hooks(self, tmp_path: Path) -> None:
        """Backend hooks config is preserved in discovery output."""
        manifest = _valid_manifest("hooks-app")
        manifest["backend"] = {
            "hooks": {
                "routes": "backend.routes:register_routes",
                "on_startup": "backend.hooks:startup",
            }
        }

        _write_manifest(tmp_path / "hooks-app", manifest)
        apps = discover_builtin_apps(tmp_path)

        assert len(apps) == 1
        app = apps[0]
        assert app["backend"]["hooks"]["routes"] == "backend.routes:register_routes"
        assert app["backend"]["hooks"]["on_startup"] == "backend.hooks:startup"


# Store visibility: hidden builtins stay installed but drop out of Browse


class TestHiddenBuiltins:
    """The `hidden` manifest flag hides a builtin from the App Store Browse grid
    (filter at website AppsPage) while keeping it installed, routable, and on the
    Installed tab. `hidden` is not a _KNOWN_FIELDS key, so it must survive as an
    ``extra`` field through discovery and reach the frontend as manifest.hidden.
    """

    def test_hidden_flag_preserved_through_discovery(self, tmp_path: Path) -> None:
        """A `hidden: true` manifest field is preserved in discovery output."""
        manifest = _valid_manifest("hidden-app")
        manifest["hidden"] = True
        _write_manifest(tmp_path / "hidden-app", manifest)

        apps = discover_builtin_apps(tmp_path)
        assert len(apps) == 1
        assert apps[0]["hidden"] is True

    def test_shipped_workflows_is_hidden_and_deploy_web_is_gone(self) -> None:
        """`workflows` ships hidden; `deploy-web` was DELETED in the Artifact
        Deploy fold-in (capability lives in src/kiro_crew/deploy/ + /deploy
        console) and must not be discovered as a builtin at all."""
        shipped = {a["name"]: a for a in discover_builtin_apps()}
        assert "workflows" in shipped, "workflows builtin not discovered"
        assert shipped["workflows"].get("hidden") is True
        assert "deploy-web" not in shipped, (
            "deploy-web builtin should no longer exist — folded into Artifacts core"
        )


class TestAgentsAndSkillsSurviveDiscovery:
    """``agents`` / ``skills`` are typed ``AppManifest`` fields, not ``extra``.

    So ``_manifest_to_builtin_dict`` has to copy them EXPLICITLY. When it did
    not, both were silently stripped from the dict that ``register_builtin_apps``
    persists as the installed ``app.json`` — and ``bridges.register_app``
    re-reads that stripped file, so a builtin's declared agents were never
    symlinked into ``~/.kiro/agents`` and its skills were never registered. The
    manifest looked correct on disk in the package and the app was simply inert.

    A round-trip assertion is the only thing that catches this: every per-field
    unit test passed while the aggregate dict was missing two keys.
    """

    def test_declared_agents_and_skills_reach_discovery_output(self, tmp_path: Path) -> None:
        manifest = _valid_manifest("agentful-app")
        manifest["agents"] = ["agents/one.json", "agents/two.json"]
        manifest["skills"] = ["skills/the-skill"]
        _write_manifest(tmp_path / "agentful-app", manifest)

        apps = discover_builtin_apps(tmp_path)
        assert len(apps) == 1
        assert apps[0]["agents"] == ["agents/one.json", "agents/two.json"]
        assert apps[0]["skills"] == ["skills/the-skill"]

    def test_absent_agents_and_skills_stay_absent(self, tmp_path: Path) -> None:
        """Omit the keys rather than emitting empty lists.

        ``register_builtin_apps`` merges this dict over existing state, so an
        empty list would be a meaningful value that could clear a real one.
        """
        _write_manifest(tmp_path / "plain-app", _valid_manifest("plain-app"))

        apps = discover_builtin_apps(tmp_path)
        assert "agents" not in apps[0]
        assert "skills" not in apps[0]

    def test_shipped_manifests_keep_their_agents_and_skills(self) -> None:
        """The regression this guards, on the real shipped manifests.

        An app that dispatches to its own agents by name does so as its PRIMARY
        function, so a stripped ``agents`` list is not a degraded feature but a
        dead one — and the failure is silent, because the manifest on disk in the
        package still looks correct.

        Derived from what the packaged ``app.json`` files actually declare rather
        than a hardcoded app list: the invariant is "whatever a manifest declares
        survives discovery", which is what makes this hold for every builtin
        including ones added later. A named list would instead have to be edited
        by the very change most likely to break the round-trip.
        """
        import kiro_crew.apps.builtins as builtins_pkg

        builtins_dir = Path(builtins_pkg.__file__).resolve().parent
        shipped = {a["name"]: a for a in discover_builtin_apps()}

        checked = 0
        for manifest_path in sorted(builtins_dir.glob("*/app.json")):
            declared = json.loads(manifest_path.read_text(encoding="utf-8"))
            name = declared.get("name")
            for field in ("agents", "skills"):
                if not declared.get(field):
                    continue
                assert name in shipped, f"{name} builtin not discovered"
                assert shipped[name].get(field) == declared[field], (
                    f"{name} declares {field} in its manifest but discovery "
                    f"dropped or altered them"
                )
                checked += 1

        assert checked, (
            "no shipped builtin declares agents or skills, so this guard proved "
            "nothing — if that is now genuinely true, delete it"
        )


# The package's own builtins/ is scanned once per process


def _as_package_builtins(monkeypatch, builtins_dir: Path) -> list[str]:
    """Serve *builtins_dir* as the package's ``builtins/``.

    Returns the directory name of each ``app.json`` read from then on.
    """
    from kiro_crew.apps import discovery
    from kiro_crew.apps.manifest import AppManifest

    monkeypatch.setattr(discovery, "_get_builtins_dir", lambda: builtins_dir)
    reads: list[str] = []
    real = AppManifest.from_json_file.__func__

    def counting(cls, path):
        reads.append(Path(path).parent.name)
        return real(cls, path)

    monkeypatch.setattr(AppManifest, "from_json_file", classmethod(counting))
    return reads


def test_the_package_builtins_are_read_once_for_every_caller(tmp_path, monkeypatch):
    """Gateway boot asks three times (registration, orphan check, public ids); each
    manifest is read once, and a caller's edits to its list never reach the next one."""
    for name in ("app-one", "app-two"):
        _write_manifest(tmp_path / name, _valid_manifest(name))
    reads = _as_package_builtins(monkeypatch, tmp_path)

    for _ in range(2):
        apps = discover_builtin_apps()
        apps[0]["name"] = "changed"
        apps.append({"name": "added"})

    assert [a["name"] for a in discover_builtin_apps()] == ["app-one", "app-two"]
    assert sorted(reads) == ["app-one", "app-two"]


def test_a_scan_that_skipped_a_manifest_is_scanned_again(tmp_path, monkeypatch):
    """A skipped manifest may be a passing failure, so the next caller reads it again."""
    _write_manifest(tmp_path / "good-app", _valid_manifest("good-app"))
    _write_manifest(tmp_path / "bad-app", {"name": "bad-app"})
    reads = _as_package_builtins(monkeypatch, tmp_path)

    for _ in range(2):
        assert [a["name"] for a in discover_builtin_apps()] == ["good-app"]
    assert sorted(reads) == ["bad-app", "bad-app", "good-app", "good-app"]


@pytest.mark.parametrize(
    ("exiting", "error", "level", "traceback"),
    [
        (True, RuntimeError, logging.DEBUG, False),
        (False, RuntimeError, logging.WARNING, True),
        (True, OSError, logging.WARNING, True),
    ],
    ids=["pool-refusal-at-exit", "pool-refusal-otherwise", "other-error-at-exit"],
)
def test_a_manifest_failure_is_a_warning_unless_the_exiting_pools_refused_it(
    tmp_path, monkeypatch, caplog, exiting, error, level, traceback
):
    """A scan still running at exit fails on every manifest, since the pools refuse new
    work then: that refusal is a debug line with no traceback. Any other failure stays a
    warning with its traceback."""
    from kiro_crew.apps import discovery
    from kiro_crew.apps.manifest import AppManifest

    _write_manifest(tmp_path / "app-one", _valid_manifest("app-one"))

    def failing(self, *args, **kwargs):
        raise error("the check failed")

    monkeypatch.setattr(AppManifest, "validate", failing)
    # Only discovery's view of the flag: every pool in this process keeps taking work.
    # raising=False: a tree whose discovery never reads the flag shows its real level.
    monkeypatch.setattr(
        discovery, "enqueue_only_pool", SimpleNamespace(_exiting=exiting), raising=False
    )

    with caplog.at_level(logging.DEBUG, logger="kiro_crew.apps.discovery"):
        assert discover_builtin_apps(tmp_path) == []

    manifest = str(tmp_path / "app-one" / "app.json")
    ours = [r for r in caplog.records if r.name == "kiro_crew.apps.discovery"]
    [record] = [r for r in ours if manifest in r.getMessage()]
    assert (record.levelno, record.exc_info is not None) == (level, traceback)


@pytest.mark.parametrize(
    ("exiting", "level"),
    [(True, logging.DEBUG), (False, logging.WARNING)],
    ids=["at-exit", "otherwise"],
)
def test_paths_left_unchecked_at_interpreter_exit_are_a_debug_line(
    tmp_path, monkeypatch, caplog, exiting, level
):
    """At exit the path screen cannot answer, since the pools refuse new work: the builtin
    stays listed and the unchecked paths are a debug line. Otherwise they stay a warning."""
    from kiro_crew.apps import discovery
    from kiro_crew.apps.manifest import AppManifest

    _write_manifest(tmp_path / "app-one", _valid_manifest("app-one"))

    def unanswered(self, app_root=None, *, unchecked=None):
        unchecked.append("ui.entry")
        return []

    monkeypatch.setattr(AppManifest, "validate", unanswered)
    monkeypatch.setattr(
        discovery, "enqueue_only_pool", SimpleNamespace(_exiting=exiting), raising=False
    )

    with caplog.at_level(logging.DEBUG, logger="kiro_crew.apps.discovery"):
        assert [a["name"] for a in discover_builtin_apps(tmp_path)] == ["app-one"]

    ours = [r for r in caplog.records if r.name == "kiro_crew.apps.discovery"]
    [record] = [r for r in ours if "paths not checked yet" in r.getMessage()]
    assert record.levelno == level
