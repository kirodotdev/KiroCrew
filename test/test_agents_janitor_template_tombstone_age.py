"""A deleted template's recovery copy keeps the janitor's full 14-day backup window.

Deleting a template on the Agent templates tab renames ``<name>.json`` to the
one-deep tombstone ``<name>.json.bak.<epoch>`` (``agent_templates._tombstone``),
a shape the agents-directory janitor treats as an aged backup: swept, when
``agent.sweep_agents_backups`` is on, once it is 14 days old by its mtime. A
rename keeps the mtime, so the delete stamps it first: the copy's age counts
from the delete, not from the template's last edit. A template last edited a
month ago keeps its recovery copy through the next boot sweep, and loses it 14
days after the delete. A spec whose stamp is refused is renamed untouched.

Counts what the real sweep removes after the real delete handler ran, at given
reference times; no clock waits, no sleeps.
"""

from __future__ import annotations

import errno
import json
import os
import sys
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web

from kiro_crew.agents_janitor import DEFAULT_BACKUP_MAX_AGE_SECONDS, sweep_agents_dir
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.handlers.agent_templates import _tombstone, api_agent_template_delete

_DAY = 24 * 60 * 60
_LOGGER = "kiro_crew.dashboard.handlers.agent_templates"


@pytest.fixture(autouse=True)
def _owner_caller(_floor_monkeypatch):
    """Past the owner boundary; owner-auth has its own enumerated coverage."""
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )


@pytest.fixture
def agents_dir(tmp_path):
    d = tmp_path / "agents"
    d.mkdir()
    with patch("kiro_crew.agent.KIRO_AGENTS_DIR", d):
        yield d


def _delete_request(name: str):
    request = MagicMock(spec=web.Request)
    request.method = "DELETE"
    request.match_info = {"name": name}
    state = MagicMock()
    state.read_folders = AsyncMock(side_effect=lambda read: read([]))

    async def _hold(section):
        return await section([])

    state.hold_folders = AsyncMock(side_effect=_hold)
    request.app = {"state": state}
    return request


def _edited_days_ago(path, days: float) -> None:
    edited = time.time() - days * _DAY
    os.utime(path, (edited, edited))


async def _delete_template_last_edited_days_ago(agents_dir, days) -> tuple[str, float]:
    spec = agents_dir / "reviewer.json"
    spec.write_text(
        json.dumps({"name": "reviewer", "tools": ["fs_read"], "prompt": "hand-written"}),
        encoding="utf-8",
    )
    _edited_days_ago(spec, days)
    KiroCrewConfig().save()

    deleted_at = time.time()
    resp = await api_agent_template_delete(_delete_request("reviewer"))
    assert resp.status == 200, resp.text
    graves = [p.name for p in agents_dir.iterdir() if p.name.startswith("reviewer.json.bak.")]
    assert len(graves) == 1, graves
    return graves[0], deleted_at


@pytest.mark.asyncio
async def test_boot_sweep_keeps_a_just_deleted_templates_recovery_copy(agents_dir):
    """Neither doctor nor the boot sweep, with backups opted in, takes it right after the delete."""
    grave, deleted_at = await _delete_template_last_edited_days_ago(agents_dir, days=30)

    # What `kirocrew doctor` reports (dry run) and what the boot sweep removes,
    # one minute after the delete.
    report = sweep_agents_dir(agents_dir, now=deleted_at + 60, sweep_backups=True, dry_run=True)
    assert report.removed_names == [], "doctor calls the fresh recovery copy a stale backup"
    swept = sweep_agents_dir(agents_dir, now=deleted_at + 60, sweep_backups=True)
    assert swept.removed == 0, f"boot sweep removed {swept.removed_names}"
    assert (agents_dir / grave).exists()


@pytest.mark.asyncio
async def test_recovery_copy_is_swept_once_14_days_past_the_delete(agents_dir):
    """The window counts from the delete: kept a minute before it ends, swept a minute after."""
    grave, deleted_at = await _delete_template_last_edited_days_ago(agents_dir, days=30)

    almost = sweep_agents_dir(
        agents_dir, now=deleted_at + DEFAULT_BACKUP_MAX_AGE_SECONDS - 60, sweep_backups=True
    )
    assert almost.removed == 0, almost.removed_names
    later = deleted_at + DEFAULT_BACKUP_MAX_AGE_SECONDS + 60
    swept = sweep_agents_dir(agents_dir, now=later, sweep_backups=True)
    assert swept.removed_names == [grave]
    assert not (agents_dir / grave).exists()


@pytest.mark.asyncio
async def test_a_spec_whose_stamp_is_refused_is_still_retired_untouched(
    agents_dir, monkeypatch, caplog
):
    """As for another user's file we cannot write: the delete goes ahead, one warning names
    it, and its grave is that same file with its last-edit age, never a copy this user owns."""
    real, spec = os.utime, []

    def refused(path, *args, **kwargs):
        named = isinstance(path, (str, os.PathLike)) and os.path.basename(path).startswith(
            "reviewer.json.bak."
        )
        if named and not (args or kwargs):
            spec.append(os.lstat(path))
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "utime", refused)
    with caplog.at_level("WARNING", logger=_LOGGER):
        grave, deleted_at = await _delete_template_last_edited_days_ago(agents_dir, days=30)

    copy = agents_dir / grave
    assert json.loads(copy.read_text(encoding="utf-8"))["prompt"] == "hand-written"
    after = os.lstat(copy)
    assert (after.st_dev, after.st_ino) == (spec[0].st_dev, spec[0].st_ino), "a new file"
    assert after.st_mtime < deleted_at - 29 * _DAY, "the grave was rewritten"
    warned = [
        r.getMessage() for r in caplog.records if r.name == _LOGGER and grave in r.getMessage()
    ]
    assert len(warned) == 1, warned


@pytest.mark.skipif(sys.platform == "win32", reason="symlink creation is privileged on Windows")
def test_a_symlinked_spec_is_retired_without_stamping_its_target(agents_dir):
    """The stamp never follows a link onto the spec it names; the janitor never sweeps a link."""
    target = agents_dir / "real.json"
    target.write_text(json.dumps({"name": "real"}), encoding="utf-8")
    _edited_days_ago(target, 30)
    edited = target.stat().st_mtime
    link = agents_dir / "lnk.json"
    link.symlink_to(target)

    grave = _tombstone(link)

    assert (agents_dir / grave).is_symlink()
    assert target.stat().st_mtime == edited
    report = sweep_agents_dir(agents_dir, sweep_backups=True, dry_run=True)
    assert report.removed_names == []
