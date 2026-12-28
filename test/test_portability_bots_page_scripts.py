"""A Bot's dashboard page that declares refresh scripts, through export and import.

The import carries the page with its scripts or does not write the page: the page gate
validates the whole package and compares its digest. It runs no script and adds no
cron job for one. It names them: the Bot's ``page_scripts_off`` notice, ``page_scripts``
on its row, one ``items`` line with the count and the summary's
``bot_page_scripts_off``. The jobs are the gateway's own page sync's to add
(``dashboard.page_refresh.sync``), which these tests run on a home's real cron store.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import shutil
import textwrap
from pathlib import Path
from typing import Any

import pytest
from portability_bot_helpers import (
    TEMPLATE_ID,
    AppliedDashboard,
    Homes,
    MadeBot,
    apply_dashboard,
    chat_in_dm,
    create_bot,
    dashboard_package,
    export_archive,
    install_fixture_catalog,
)

from kiro_crew.artifact_store import dashboard_package as dp
from kiro_crew.artifacts import ArtifactStore
from kiro_crew.config.paths import data_home
from kiro_crew.dashboard import page_refresh
from kiro_crew.dashboard_templates import instance
from kiro_crew.portability import apply_import_zip, validate_import_zip

PAGE = '<p data-dashboard-field="goal">atlas</p>'
_CI = "def refresh(ctx):\n    ctx.crew_log_append('ci', {'ok': True})\n"
_TICKETS = "def refresh(ctx):\n    ctx.crew_log_append('tickets', {'open': 3})\n"
_TICKETS_OLDER = "def refresh(ctx):\n    ctx.crew_log_append('tickets', {'open': 0})\n"
_LINE = (
    "bot Atlas (page scripts: {count}, from the archive; a new or changed one is off "
    "until you turn it on in Schedule)"
)


@pytest.fixture
def homes(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> Homes:
    install_fixture_catalog(tmp_path / "catalog", _floor_monkeypatch)
    return Homes(tmp_path / "homes", _floor_monkeypatch)


def _entry(type_name: str, script: str, every_min: int = 10) -> dict[str, Any]:
    return {"type": type_name, "every_min": every_min, "script": script}


def _apply(bot: MadeBot, entries: list[dict[str, Any]]) -> AppliedDashboard:
    """As ``apply_dashboard``, for a page that declares the refresh *entries*."""
    package = dashboard_package(bot.slug, PAGE)
    package["refresh"] = entries
    store = ArtifactStore(data_home() / "artifacts")
    art = store.create(
        name=f"{bot.slug} board",
        content=dp.dump_package(dp.validate_package(package)),
        kind=dp.DASHBOARD_KIND,
        source="dashboard",
    )
    loaded = store.get(art.slug)
    content = dp.canonical_package_content(loaded.content or "")
    instance.adopt(bot.slug, TEMPLATE_ID)
    record = instance.apply_package(
        bot.slug, package_slug=art.slug, package_version=int(loaded.version), content=content
    )
    return AppliedDashboard(art.slug, int(loaded.version), str(record.package_digest), PAGE)


def _crons() -> Any:
    """The current home's real cron store, read from disk."""
    from kiro_crew.cron import CronService

    service = CronService(base_dir=data_home())
    service._load()
    return service


def _spec(bot: MadeBot, script: str) -> str:
    return page_refresh.script_spec(bot.slug, script)


def _row(summary: dict[str, Any], name: str) -> dict[str, Any]:
    [row] = [r for r in summary.get("bots", []) if r["bot"] == name]
    return row


def _script_lines(summary: dict[str, Any]) -> list[str]:
    return [line for line in summary["items"] if "page scripts" in line]


def _another_package_bound_to(bot: MadeBot) -> None:
    """A second package here bound to *bot*: the import then rebuilds no page from the first."""
    other = dashboard_package(bot.slug, "<p>other</p>")
    ArtifactStore(data_home() / "artifacts").create(
        name="other board",
        content=dp.dump_package(dp.validate_package(other)),
        kind=dp.DASHBOARD_KIND,
        source="dashboard",
    )


def _in_force(bot: MadeBot) -> int | None:
    """How many scripts the page in force for *bot* declares; ``None`` when none can be read."""
    try:
        return len(page_refresh.applied_refresh(bot.slug)[1])
    except page_refresh.PageUnreadable:
        return None


@pytest.mark.asyncio
async def test_a_page_with_scripts_arrives_whole_and_is_named(homes, tmp_path) -> None:
    homes.use("a")
    atlas = create_bot("Atlas")
    await chat_in_dm(atlas, "hello from the first install")
    entries = [_entry("ci", _CI), _entry("tickets", _TICKETS, every_min=30)]
    board = _apply(atlas, entries)
    archive = export_archive(tmp_path / "a.zip")
    ok, message, manifest = validate_import_zip(archive)
    assert ok, message
    homes.use("b")

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="replace")

    row = _row(summary, "Atlas")
    assert row["dashboard"] == "restored", row
    assert row["notices"] == ["page_scripts_off"], row
    assert row["page_scripts"] == 2, row
    assert _script_lines(summary) == [_LINE.format(count=2)]
    assert summary["bot_page_scripts_off"] == ["Atlas (2)"]
    # The notice says what arrived; it does not make the Bot not whole.
    assert "bots" not in summary.get("refused_merges", []), summary
    # The page in force is the one the source pinned, its scripts included.
    assert instance.read(atlas.slug).package_digest == board.digest
    _version, applied = page_refresh.applied_refresh(atlas.slug)
    assert applied == entries
    # The import added no job. The gateway's own sync adds one per script, each off.
    crons = _crons()
    assert await page_refresh.refresh_jobs(crons, atlas.slug) == []
    assert await page_refresh.sync(crons, atlas.slug, atlas.name) == {
        "kept": 0,
        "added": 2,
        "removed": 0,
    }
    jobs = await page_refresh.refresh_jobs(crons, atlas.slug)
    assert [job.enabled for job in jobs] == [False, False]
    # The preview counts the Bot's one chat, and the import adds that one.
    previewed, added = manifest["contents"]["session_count"], summary["sessions_added"]
    assert (previewed, added) == (1, 1)


def test_a_page_without_scripts_names_nothing(homes, tmp_path) -> None:
    homes.use("a")
    atlas = create_bot("Atlas")
    apply_dashboard(atlas, PAGE)
    archive = export_archive(tmp_path / "a.zip")
    homes.use("b")

    summary = apply_import_zip(archive, mode="replace")

    row = _row(summary, "Atlas")
    assert row["dashboard"] == "restored", row
    assert "page_scripts_off" not in row["notices"], row
    assert "page_scripts" not in row, row
    assert "bot_page_scripts_off" not in summary
    assert _script_lines(summary) == []


@pytest.mark.asyncio
async def test_the_sync_keeps_a_job_on_the_same_script_and_asks_again_for_a_changed_one(
    homes, tmp_path
) -> None:
    homes.use("a")
    atlas = create_bot("Atlas")
    _apply(atlas, [_entry("ci", _CI), _entry("tickets", _TICKETS)])
    archive = export_archive(tmp_path / "a.zip")
    homes.use("b")
    # This install's own cron store, as its owner left it: a job on the SAME ci script
    # and a job on an OLDER tickets script, both on, with the files they run.
    own = [_entry("ci", _CI), _entry("tickets", _TICKETS_OLDER)]
    page_refresh._write_scripts(atlas.slug, own, {_spec(atlas, e["script"]) for e in own})
    seeded = _crons()
    for entry in own:
        seeded.add_managed_job(
            page_refresh.managed_key(atlas.slug, entry["type"]),
            name=f"Dashboard refresh: {entry['type']}",
            message="x",
            every_secs=600,
            script=_spec(atlas, entry["script"]),
        )

    # A Merge keeps this install's cron store; it puts the archive's page in force.
    summary = await asyncio.to_thread(apply_import_zip, archive, mode="merge")

    assert _row(summary, "Atlas")["page_scripts"] == 2, summary
    crons = _crons()
    assert await page_refresh.sync(crons, atlas.slug, atlas.name) == {
        "kept": 1,
        "added": 1,
        "removed": 1,
    }
    listed = await page_refresh.refresh_jobs(crons, atlas.slug)
    jobs = {page_refresh.job_type(job): job for job in listed}
    # The same script keeps the yes this install's owner gave it.
    assert jobs["ci"].enabled is True
    # A changed script is a new job that waits for the owner again.
    assert jobs["tickets"].enabled is False
    assert jobs["tickets"].script == _spec(atlas, _TICKETS)


@pytest.mark.asyncio
async def test_a_job_that_was_on_at_the_source_is_off_after_a_replace_and_after_the_sync(
    homes, tmp_path
) -> None:
    homes.use("a")
    atlas = create_bot("Atlas")
    _apply(atlas, [_entry("ci", _CI)])
    source = _crons()
    assert await page_refresh.sync(source, atlas.slug, atlas.name) == {
        "kept": 0,
        "added": 1,
        "removed": 0,
    }
    [job] = await page_refresh.refresh_jobs(source, atlas.slug)
    assert await source.enable_job_async(job.id, True)  # the owner's yes, at the source
    [job] = await page_refresh.refresh_jobs(_crons(), atlas.slug)
    assert job.enabled is True
    archive = export_archive(tmp_path / "a.zip")
    homes.use("b")

    # A Replace installs the archive's cron store, every job that runs a script paused.
    summary = await asyncio.to_thread(apply_import_zip, archive, mode="replace")

    assert _row(summary, "Atlas")["page_scripts"] == 1, summary
    crons = _crons()
    [job] = await page_refresh.refresh_jobs(crons, atlas.slug)
    assert job.enabled is False
    assert await page_refresh.sync(crons, atlas.slug, atlas.name) == {
        "kept": 1,
        "added": 0,
        "removed": 0,
    }
    [job] = await page_refresh.refresh_jobs(_crons(), atlas.slug)
    assert job.enabled is False


def _assert_named(summary: dict[str, Any], count: int) -> None:
    """The import named *count* scripts for Atlas: the notice, the row, the line, the list."""
    row = _row(summary, "Atlas")
    assert row["dashboard"] == "restored", row
    assert "page_scripts_off" in row["notices"], row
    assert row["page_scripts"] == count, row
    assert _script_lines(summary) == [_LINE.format(count=count)]
    assert summary["bot_page_scripts_off"] == [f"Atlas ({count})"]


@pytest.mark.parametrize("snapshot_lost", [False, True])
def test_a_record_from_the_archive_over_a_package_already_here_names_its_scripts(
    homes, tmp_path, snapshot_lost
) -> None:
    # The Bot's dashboard folder is lost and its package is still here: the record comes
    # from the archive. The snapshot still here serves its page. When that is lost too,
    # the page is written from this install's own package.
    homes.use("a")
    atlas = create_bot("Atlas")
    board = _apply(atlas, [_entry("ci", _CI)])
    archive = export_archive(tmp_path / "a.zip")
    shutil.rmtree(data_home() / "members" / atlas.slug / "dashboard")
    assert (data_home() / "artifacts" / board.package).is_dir()
    snapshot = instance._page_snapshot_path(atlas.slug, board.digest)
    if snapshot_lost:
        snapshot.unlink()

    summary = apply_import_zip(archive, mode="merge")

    _assert_named(summary, 1)
    assert instance.read(atlas.slug).package_digest == board.digest
    assert snapshot.is_file()


def test_a_kept_record_whose_package_comes_back_from_the_archive_names_its_scripts(
    homes, tmp_path
) -> None:
    # The record is this install's own. The package it pins and the page's snapshot are
    # lost, so no page is in force. The archive's package is published and the page is
    # written from it: the import put that page in force.
    homes.use("a")
    atlas = create_bot("Atlas")
    board = _apply(atlas, [_entry("ci", _CI), _entry("tickets", _TICKETS)])
    archive = export_archive(tmp_path / "a.zip")
    shutil.rmtree(data_home() / "artifacts" / board.package)
    instance._page_snapshot_path(atlas.slug, board.digest).unlink()
    with pytest.raises(page_refresh.PageUnreadable):
        page_refresh.applied_refresh(atlas.slug)

    summary = apply_import_zip(archive, mode="merge")

    _assert_named(summary, 2)
    assert (data_home() / "artifacts" / board.package).is_dir()
    assert len(page_refresh.applied_refresh(atlas.slug)[1]) == 2


@pytest.mark.asyncio
async def test_a_kept_record_whose_page_stayed_in_force_names_nothing(homes, tmp_path) -> None:
    # Only the package is lost. The record and the page's snapshot are here, so the page
    # was in force all along, with both jobs on. The import brings the package back and
    # puts no page in force.
    homes.use("a")
    atlas = create_bot("Atlas")
    board = _apply(atlas, [_entry("ci", _CI), _entry("tickets", _TICKETS)])
    crons = _crons()
    assert await page_refresh.sync(crons, atlas.slug, atlas.name) == {
        "kept": 0,
        "added": 2,
        "removed": 0,
    }
    for job in await page_refresh.refresh_jobs(crons, atlas.slug):
        assert await crons.enable_job_async(job.id, True)  # the owner's yes
    archive = export_archive(tmp_path / "a.zip")
    shutil.rmtree(data_home() / "artifacts" / board.package)
    assert len(page_refresh.applied_refresh(atlas.slug)[1]) == 2

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="merge")

    row = _row(summary, "Atlas")
    assert row["dashboard"] == "restored", row
    assert (data_home() / "artifacts" / board.package).is_dir()
    assert "page_scripts_off" not in row["notices"], row
    assert "page_scripts" not in row, row
    assert "bot_page_scripts_off" not in summary
    assert _script_lines(summary) == []
    crons = _crons()
    assert await page_refresh.sync(crons, atlas.slug, atlas.name) == {
        "kept": 2,
        "added": 0,
        "removed": 0,
    }
    jobs = await page_refresh.refresh_jobs(_crons(), atlas.slug)
    assert [job.enabled for job in jobs] == [True, True]


@pytest.mark.asyncio
async def test_a_record_from_the_archive_whose_page_an_old_snapshot_serves_names_its_scripts(
    homes, tmp_path
) -> None:
    # The Bot's dashboard folder is lost and the page's snapshot is not. A second package
    # here is bound to the same Bot, so the import does not rebuild the page from the
    # first one. The record it installs still puts that page in force: the snapshot
    # serves it.
    homes.use("a")
    atlas = create_bot("Atlas")
    board = _apply(atlas, [_entry("ci", _CI)])
    archive = export_archive(tmp_path / "a.zip")
    shutil.rmtree(data_home() / "members" / atlas.slug / "dashboard")
    _another_package_bound_to(atlas)

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="merge")

    row = _row(summary, "Atlas")
    assert row["dashboard"] == "page_not_rebuilt", row
    assert row["reasons"] == ["another_package_of_this_bot"], row
    assert "page_scripts_off" in row["notices"], row
    assert row["page_scripts"] == 1, row
    assert _script_lines(summary) == [_LINE.format(count=1)]
    assert summary["bot_page_scripts_off"] == ["Atlas (1)"]
    assert instance.read(atlas.slug).package_digest == board.digest
    # The page sync then adds the job for the script, off.
    crons = _crons()
    assert await page_refresh.sync(crons, atlas.slug, atlas.name) == {
        "kept": 0,
        "added": 1,
        "removed": 0,
    }
    [job] = await page_refresh.refresh_jobs(crons, atlas.slug)
    assert job.enabled is False


def test_a_record_from_the_archive_whose_page_nothing_here_serves_names_nothing(
    homes, tmp_path
) -> None:
    # As the test above, and the page's snapshot is lost too. The record the import
    # installs pins a page that nothing here serves: no page is in force after the
    # step, so none is named.
    homes.use("a")
    atlas = create_bot("Atlas")
    board = _apply(atlas, [_entry("ci", _CI)])
    archive = export_archive(tmp_path / "a.zip")
    shutil.rmtree(data_home() / "members" / atlas.slug / "dashboard")
    instance._page_snapshot_path(atlas.slug, board.digest).unlink()
    _another_package_bound_to(atlas)

    summary = apply_import_zip(archive, mode="merge")

    row = _row(summary, "Atlas")
    assert row["dashboard"] == "page_not_rebuilt", row
    assert row["reasons"] == ["another_package_of_this_bot"], row
    assert "page_scripts_off" not in row["notices"], row
    assert "page_scripts" not in row, row
    assert "bot_page_scripts_off" not in summary
    assert _script_lines(summary) == []
    assert instance.read(atlas.slug).package_digest == board.digest
    with pytest.raises(page_refresh.PageUnreadable):
        page_refresh.applied_refresh(atlas.slug)


@pytest.mark.parametrize("snapshot_lost", [False, True])
def test_a_kept_record_whose_carried_package_is_refused_names_nothing(
    homes, tmp_path, snapshot_lost
) -> None:
    # The record is this install's own and the package it pins is lost. A second package
    # here is bound to the same Bot, so the archive's package is refused and the import
    # writes no page. With the snapshot here the page was in force all along. With it
    # lost no page is in force before or after. Either way the import put none in force.
    homes.use("a")
    atlas = create_bot("Atlas")
    board = _apply(atlas, [_entry("ci", _CI), _entry("tickets", _TICKETS)])
    archive = export_archive(tmp_path / "a.zip")
    shutil.rmtree(data_home() / "artifacts" / board.package)
    if snapshot_lost:
        instance._page_snapshot_path(atlas.slug, board.digest).unlink()
    _another_package_bound_to(atlas)
    before = _in_force(atlas)
    assert before == (None if snapshot_lost else 2)

    summary = apply_import_zip(archive, mode="merge")

    row = _row(summary, "Atlas")
    assert row["dashboard"] == "page_not_rebuilt", row
    assert row["reasons"] == ["another_package_of_this_bot"], row
    assert "page_scripts_off" not in row["notices"], row
    assert "page_scripts" not in row, row
    assert "bot_page_scripts_off" not in summary
    assert _script_lines(summary) == []
    assert _in_force(atlas) == before


@pytest.mark.asyncio
async def test_a_replace_over_the_same_bot_names_its_job_as_paused_and_no_page(
    homes, tmp_path
) -> None:
    # The destination has the Bot, its page in force and its job on. A Replace keeps the
    # Bot's record, so it puts no page in force. It installs the archive's cron store, in
    # which the job is paused, and names the job among the paused ones.
    homes.use("a")
    atlas = create_bot("Atlas")
    _apply(atlas, [_entry("ci", _CI)])
    crons = _crons()
    assert await page_refresh.sync(crons, atlas.slug, atlas.name) == {
        "kept": 0,
        "added": 1,
        "removed": 0,
    }
    [job] = await page_refresh.refresh_jobs(crons, atlas.slug)
    assert await crons.enable_job_async(job.id, True)  # the owner's yes
    archive = export_archive(tmp_path / "a.zip")

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="replace")

    row = _row(summary, "Atlas")
    assert "page_scripts_off" not in row["notices"], row
    assert "page_scripts" not in row, row
    assert _script_lines(summary) == []
    assert "bot_page_scripts_off" not in summary
    assert job.name in summary["paused_crons"], summary
    crons = _crons()
    [after] = await page_refresh.refresh_jobs(crons, atlas.slug)
    assert after.enabled is False
    assert await page_refresh.sync(crons, atlas.slug, atlas.name) == {
        "kept": 1,
        "added": 0,
        "removed": 0,
    }
    [after] = await page_refresh.refresh_jobs(_crons(), atlas.slug)
    assert after.enabled is False


#: Every top-level key a dashboard package may hold, and what the import does with it.
#: The page gate (``portability_bot_stores._page_of``) validates the whole package and
#: compares the digest of its canonical form, so each key arrives unchanged or the page
#: is not written. A key that joins the package needs a line here: say what the import
#: does with it (carry, check, name), then change the import if that is not enough.
_PACKAGE_KEYS = {
    "kind": "validated",
    "bound_to": "checked against the Bot the page is installed for",
    "model": "carried",
    "view": "carried",
    "theme": "carried",
    "widgets": "carried",
    "refresh": "carried, and named in the import's summary",
}


def test_every_key_a_package_may_hold_is_one_the_import_accounts_for() -> None:
    tree = ast.parse(textwrap.dedent(inspect.getsource(dp.validate_package)))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "_check_keys"
    ]
    # ``validate_package`` names the package's own keys in one ``_check_keys`` call.
    [call] = calls
    allowed = ast.literal_eval(call.args[2])
    assert tuple(allowed) == tuple(_PACKAGE_KEYS), (
        "a dashboard package's top-level keys changed: add the new key to _PACKAGE_KEYS "
        "with what the Bot import does with it"
    )
