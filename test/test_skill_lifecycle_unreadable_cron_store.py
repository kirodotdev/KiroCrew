"""The skill lifecycle archives no skill while the scheduler cannot load the cron store.

A cron job that says ``$deploy-helper`` exempts ``auto/deploy-helper`` from
archival. When the scheduler's own load of ``crons.json`` fails (the file is
there, and its bytes, its JSON or its shape give no jobs list), the references
are unknown, so a pass that reads them itself archives nothing and logs a
warning that names the file. The first pass after the store loads again archives
by age as usual. A store the scheduler loads, an absent store file and a link to
no file are walked for references, and a pass given its own ``cron_referenced``
never asks the store.

Runs the real loader on a temp skills home and the real scheduler on a temp data
home; the jobs and skills are made up.
"""

from __future__ import annotations

import json
import logging
import os
import stat
import sys
from datetime import datetime, timedelta, timezone

import pytest

from kiro_crew import cron as cron_mod
from kiro_crew.cron_service.store import _CRONS_FILE, CronStoreUnreadable, _read_job_records
from kiro_crew.skills import AutoSkillProvenance, SkillsLoader

NAMED = "deploy-helper"
UNNAMED = "unused-helper"
BOTH = {f"auto/{NAMED}", f"auto/{UNNAMED}"}

JOB = {
    "id": "job-nightly-1",
    "name": "nightly deploy",
    "enabled": True,
    "schedule": {"kind": "every", "every_secs": 86400},
    "message": f"Run ${NAMED} for the nightly build.",
}
WHOLE = json.dumps({"jobs": [JOB]}, indent=2).encode()
CUT_SHORT = WHOLE[: len(WHOLE) * 2 // 3]
CREATED = datetime(2025, 1, 1, tzinfo=timezone.utc)
PASS_TIME = (CREATED + timedelta(days=200)).timestamp()

# A store state and whether the scheduler's load of it fails.
STATES = [
    pytest.param(None, False, id="no file"),
    pytest.param(b"", True, id="an empty file"),
    pytest.param(b" \n", True, id="white space"),
    pytest.param(CUT_SHORT, True, id="cut short"),
    pytest.param(b"[]", True, id="a JSON list"),
    pytest.param(b'{"jobs": null}', True, id="jobs is null"),
    pytest.param("directory", True, id="a directory"),
    pytest.param(b'{"version": 1}', False, id="no jobs key"),
    pytest.param(b'{"jobs": []}', False, id="no jobs"),
    pytest.param(b'{"jobs": [7]}', False, id="only entries that are not objects"),
    pytest.param(b'{"jobs": [{}]}', False, id="a record the scheduler rejects"),
    pytest.param(WHOLE, False, id="a whole store"),
    pytest.param("link", False, id="a link to no file"),
]


@pytest.fixture()
def store(tmp_path, monkeypatch):
    """The cron store path inside a temp data home."""
    monkeypatch.setattr(cron_mod, "config_dir", lambda: tmp_path / "data")
    path = tmp_path / "data" / _CRONS_FILE
    path.parent.mkdir(parents=True)
    return path


@pytest.fixture()
def loader(tmp_path):
    made = SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False)
    created = CREATED.isoformat(timespec="seconds")
    for slug in (NAMED, UNNAMED):
        name = made.create_auto_skill(
            slug,
            description=f"desc for {slug}",
            triggers=slug,
            procedure_md="## Steps\n\ndo the thing",
            provenance=AutoSkillProvenance(session_key="s", created_at=created),
        )
        assert name == f"auto/{slug}"
    return made


def _put(store, content) -> None:
    """Put the store path into one state: bytes, no file, a directory or a link to no file."""
    if isinstance(content, bytes):
        store.write_bytes(content)
    elif content == "directory":
        store.mkdir()
    elif content == "link":
        try:
            store.symlink_to(store.with_name("gone.json"))
        except (OSError, NotImplementedError):
            pytest.skip("this host makes no symlink")


def _run(loader: SkillsLoader, **kw) -> dict:
    limits = dict(max_auto_skills=100, stale_after_days=30, archive_after_days=90, now=PASS_TIME)
    return loader.run_skill_lifecycle(**{**limits, **kw})


def _live(loader: SkillsLoader) -> set[str]:
    return {s["key"] for s in loader.list_auto_skills()}


def _references() -> set[str]:
    from kiro_crew.cron_service import readers

    return getattr(readers, "skill_references_from_disk", readers.referenced_skill_names)()


def test_a_pass_archives_nothing_while_the_cron_store_is_cut_short(store, loader):
    store.write_bytes(CUT_SHORT)
    with pytest.raises(ValueError):
        json.loads(CUT_SHORT)

    counts = _run(loader)

    assert _live(loader) == BOTH
    assert counts["archived"] == 0


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_a_pass_archives_nothing_while_the_cron_store_has_no_read_permission(store, loader):
    store.write_bytes(WHOLE)
    mode = stat.S_IMODE(os.stat(store).st_mode)
    os.chmod(store, 0)
    try:
        try:
            store.read_bytes()
        except OSError:
            pass
        else:
            pytest.skip("the process reads a file with no permission bits (a privileged user)")

        counts = _run(loader)
    finally:
        os.chmod(store, mode)

    assert _live(loader) == BOTH
    assert counts["archived"] == 0


def test_the_cap_is_not_applied_while_the_cron_store_is_cut_short(store, loader):
    store.write_bytes(CUT_SHORT)

    counts = _run(loader, max_auto_skills=1, archive_after_days=10_000)

    assert _live(loader) == BOTH
    assert counts["capped"] == 0


@pytest.mark.parametrize(("content", "load_fails"), STATES)
def test_a_pass_archives_nothing_exactly_when_the_scheduler_cannot_load_the_store(
    store, loader, caplog, content, load_fails
):
    _put(store, content)

    with caplog.at_level(logging.WARNING, logger="kiro_crew.skills"):
        _run(loader)

    assert (_live(loader) == BOTH) is load_fails
    warned = [r.getMessage() for r in caplog.records if str(store) in r.getMessage()]
    assert bool(warned) is load_fails
    assert all("scheduler cannot load" in w and "cannot be read" not in w for w in warned)
    assert cron_mod.CronService(base_dir=store.parent.parent)._load_failed is load_fails
    assert not load_fails or _read_job_records(store) == ([], False)


def test_the_first_pass_after_a_repair_archives_the_unnamed_skill(store, loader):
    store.write_bytes(CUT_SHORT)
    first = _run(loader)
    assert first["archived"] == 0 and _live(loader) == BOTH

    store.write_bytes(WHOLE)
    second = _run(loader)

    assert _live(loader) == {f"auto/{NAMED}"}
    assert second["archived"] == 1


def test_a_readable_store_keeps_the_named_skill_and_archives_the_unnamed_one(store, loader):
    store.write_bytes(WHOLE)

    counts = _run(loader)

    assert _live(loader) == {f"auto/{NAMED}"}
    assert counts["archived"] == 1


def test_a_pass_with_no_store_file_archives_both_by_age(store, loader):
    assert not store.exists()

    counts = _run(loader)

    assert _live(loader) == set()
    assert counts["archived"] == 2


def test_a_pass_given_its_references_does_not_ask_the_cron_store(store, loader, monkeypatch):
    store.write_bytes(CUT_SHORT)
    asked: list[str] = []

    def record() -> set[str]:
        asked.append("asked")
        return set()

    monkeypatch.setattr(SkillsLoader, "_cron_referenced_skills", staticmethod(record))

    counts = _run(loader, cron_referenced={f"auto/{NAMED}"})

    assert asked == []
    assert _live(loader) == {f"auto/{NAMED}"}
    assert counts["archived"] == 1


def test_the_reader_raises_for_a_cut_store_and_names_the_store(store):
    store.write_bytes(CUT_SHORT)

    with pytest.raises(CronStoreUnreadable) as excinfo:
        _references()

    assert str(store) in str(excinfo.value)


def test_the_reader_answers_the_names_of_a_readable_store(store):
    store.write_bytes(WHOLE)

    assert _references() == {NAMED}


def test_the_reader_walks_past_an_entry_that_is_not_an_object(store):
    store.write_bytes(json.dumps({"jobs": [7, JOB]}).encode())

    assert _references() == {NAMED}


def test_the_reader_answers_an_empty_set_for_no_store_file(store):
    assert not store.exists()

    assert _references() == set()


def test_the_best_effort_reader_still_answers_an_empty_set_for_a_cut_store(store):
    store.write_bytes(WHOLE)
    assert cron_mod.referenced_skill_names() == {NAMED}

    store.write_bytes(CUT_SHORT)

    assert cron_mod.referenced_skill_names() == set()
