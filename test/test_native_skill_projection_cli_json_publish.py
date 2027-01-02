"""A rename retry must not publish a stale workspace ``cli.json``.

Skill projection reads the workspace settings, stages an overlay or a rollback,
and renames that copy into place. A writer the sidecar lock does not cover can
save the file during the backoff after a refused rename. The retry re-checks the
bytes from the read that built the replacement and leaves a changed file alone.
"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path

import native_skill_projection_helpers
import pytest

from kiro_crew import atomic_write as aw
from kiro_crew import hooks
from kiro_crew.acp import skill_projection as projection

_no_eager_prune = native_skill_projection_helpers._no_eager_prune
_prune_on_every_spawn = native_skill_projection_helpers._prune_on_every_spawn
_end_projections_before_tmp_path_goes = (
    native_skill_projection_helpers._end_projections_before_tmp_path_goes
)
native_tree = native_skill_projection_helpers.native_tree

_USER_SAVE = b'{"toolSearch.enabled": false, "savedByUser": true}'


def _same_path(left: str | os.PathLike[str], right: Path) -> bool:
    return os.path.normcase(os.path.abspath(os.fspath(left))) == os.path.normcase(
        os.path.abspath(right)
    )


def _force_rename_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Open the backoff window on every host so the re-check is what the test pins."""
    monkeypatch.setattr(aw, "_REPLACE_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(
        aw,
        "_retryable_rename_error",
        lambda exc, dst: isinstance(exc, PermissionError),
    )


def _hold_cli_json_once(monkeypatch: pytest.MonkeyPatch, settings: Path, *, rewrite: bytes | None):
    """Deny the first rename onto *settings*, optionally rewriting it in place."""
    original = os.replace
    calls: list[str] = []

    def held(src, dst, *args, **kwargs):
        if _same_path(dst, settings):
            calls.append(os.fspath(dst))
            if len(calls) == 1:
                if rewrite is not None:
                    settings.write_bytes(rewrite)
                raise PermissionError(errno.EACCES, "held")
        return original(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", held)
    return calls


def _author_agent(agents: Path) -> None:
    (agents / "custom.json").write_text('{"name":"custom"}', encoding="utf-8")


@pytest.fixture(params=["ordinary", "oversized"])
def concurrent_save(request, monkeypatch):
    """Exercise the real bounded reader without writing a 50 MiB settings file."""
    if request.param == "oversized":
        monkeypatch.setattr(hooks, "MAX_FILE_BYTES", 1024)
        return _USER_SAVE + b" " * 1024
    return _USER_SAVE


@pytest.mark.parametrize("existing", [True, False], ids=["updated", "created"])
def test_overlay_retry_keeps_a_cli_json_saved_during_backoff(
    native_tree, monkeypatch, existing, concurrent_save
):
    """A save that lands after the first refused overlay rename stays on disk."""
    _home, agents, project = native_tree
    _author_agent(agents)
    settings = project / ".kiro" / "settings" / "cli.json"
    settings.parent.mkdir(parents=True)
    if existing:
        settings.write_text('{"toolSearch.enabled": true}', encoding="utf-8")
    _force_rename_retry(monkeypatch)
    calls = _hold_cli_json_once(monkeypatch, settings, rewrite=concurrent_save)

    prepared = projection.prepare_native_skill_projection(project)

    assert prepared is None
    assert settings.read_bytes() == concurrent_save
    assert len(calls) == 1
    assert list(settings.parent.glob("*.tmp")) == []


def test_rollback_retry_keeps_a_cli_json_saved_during_backoff(
    native_tree, monkeypatch, concurrent_save
):
    """A save that lands after the first refused rollback rename stays on disk."""
    _home, agents, project = native_tree
    _author_agent(agents)
    settings = project / ".kiro" / "settings" / "cli.json"
    assert projection.prepare_native_skill_projection(project) is not None
    assert (
        json.loads(settings.read_text(encoding="utf-8"))["chat.disableInheritingDefaultResources"]
        is True
    )
    monkeypatch.setenv("KIROCREW_NATIVE_SKILL_PROJECTION", "0")
    _force_rename_retry(monkeypatch)
    calls = _hold_cli_json_once(monkeypatch, settings, rewrite=concurrent_save)

    assert projection.prepare_native_skill_projection(project) is None
    assert settings.read_bytes() == concurrent_save
    assert len(calls) == 1
    assert list(settings.parent.glob("*.tmp")) == []


def test_unchanged_cli_json_still_publishes_after_a_short_hold(native_tree, monkeypatch):
    """A hold that clears while the file is unchanged still publishes the overlay."""
    _home, agents, project = native_tree
    _author_agent(agents)
    settings = project / ".kiro" / "settings" / "cli.json"
    settings.parent.mkdir(parents=True)
    settings.write_text('{"toolSearch.enabled": true}', encoding="utf-8")
    _force_rename_retry(monkeypatch)
    calls = _hold_cli_json_once(monkeypatch, settings, rewrite=None)

    prepared = projection.prepare_native_skill_projection(project)

    assert prepared is not None
    assert len(calls) == 2
    saved = json.loads(settings.read_text(encoding="utf-8"))
    assert saved["chat.disableInheritingDefaultResources"] is True
    assert saved["toolSearch.enabled"] is True
