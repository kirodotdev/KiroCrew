"""What an instance import does with a crewmate file already at an archive Bot's name.

The crew-mode spec states it as one table: a row for what is at the Bot's name before the
import, a column for where the Bot lands. This module runs the real import for every row and
column and checks each outcome against :data:`EXPECTED`, and checks that the spec's table says
exactly :data:`EXPECTED`, so the spec and the import cannot drift apart. Two more tests pin the
cases beside the table that the security spec states: a Bot whose ``kiro_agent`` names another
agent, and a Merge onto a name another Bot holds here.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from portability_bot_helpers import Homes, create_bot, export_archive, install_fixture_catalog

from kiro_crew import mate_config, mate_worker
from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache
from kiro_crew.portability import apply_import_zip

_SPEC = (
    Path(__file__).resolve().parent.parent / "docs" / "system-specs" / "modules" / "crew-mode.md"
)
_HEADER = "| At the Bot's name before the import |"

#: Where the archive Bot lands: the import mode and what the destination holds before it.
#: ``fresh``: no ``config.json``; ``same``: this Bot, as the same Bot; ``new``: a
#: ``config.json`` with another Bot and not this name; ``taken``: a ``config.json`` with
#: another Bot of this name (not the same Bot). A ``-replace`` landing has the settings
#: picked, so it installs the archive's config over one the destination has. ``new-kept``
#: is a Replace that keeps this install's settings.
LANDINGS: dict[str, tuple[str, str]] = {
    "fresh-replace": ("replace", "fresh"),
    "fresh-merge": ("merge", "fresh"),
    "same-replace": ("replace", "same"),
    "same-merge": ("merge", "same"),
    "new-replace": ("replace", "new"),
    "taken-replace": ("replace", "taken"),
    "new-merge": ("merge", "new"),
    "new-kept": ("replace", "new"),
}

#: The spec table's columns and the landings each one stands for.
COLUMNS: dict[str, tuple[str, ...]] = {
    "Fresh data home (Replace or Merge)": ("fresh-replace", "fresh-merge"),
    "Same Bot here (Replace or Merge)": ("same-replace", "same-merge"),
    "Replace with the settings, Bot not here as the same Bot": ("new-replace", "taken-replace"),
    "Merge, or Replace that keeps the settings, Bot new here": ("new-merge", "new-kept"),
}

#: The spec table's rows and the states each one stands for.
ROWS: dict[str, tuple[str, ...]] = {
    "no file, owner record readable": ("none", "none_foreign"),
    "minimal file, no owner entry or one for this data home": ("minimal_noentry", "minimal_own"),
    "file with additions, no owner entry": ("grants_noentry",),
    "file with additions, owner entry for this data home": ("grants_own",),
    "any file, owner entry for another data home": ("grants_foreign", "minimal_foreign"),
    "any file, owner record unreadable": ("grants_unreadable", "minimal_unreadable"),
    "no file, owner record unreadable": ("none_unreadable",),
    "user-level agent file of that name": (
        "user_agent",
        "user_agent_and_file",
        "user_agent_unreadable",
    ),
}

_HELD = "`not_written` / `held_by_other_bot`"
_FOREIGN = "`not_written` / `foreign_owner`"
_FAILED = "`not_written` / `write_failed`"

#: (row, column) -> the spec table's cell: the ``crewmate_file`` status / reason; in the
#: last column ("... Bot new here") it follows the roster step's row ("added, ...") or
#: is that row ("skipped <reason>").
EXPECTED: dict[tuple[str, str], str] = {}
for _row, _cells in {
    "no file, owner record readable": ("`written`", "`written`", "`written`", "added, `written`"),
    "minimal file, no owner entry or one for this data home": (
        "`kept`",
        "`kept`",
        "`kept`",
        "added, `kept`",
    ),
    "file with additions, no owner entry": (_HELD, "`kept`", _HELD, "skipped `held_by_other_bot`"),
    "file with additions, owner entry for this data home": (
        "`kept`",
        "`kept`",
        _HELD,
        "skipped `held_by_other_bot`",
    ),
    "any file, owner entry for another data home": (
        _FOREIGN,
        _FOREIGN,
        _FOREIGN,
        "skipped `foreign_owner`",
    ),
    "any file, owner record unreadable": (_FAILED, _FAILED, _FAILED, "skipped `held_by_other_bot`"),
    "no file, owner record unreadable": (_FAILED, _FAILED, _FAILED, f"added, {_FAILED}"),
    "user-level agent file of that name": (
        "`not_needed` / `user_agent_named`, notice `runs_on_user_agent`",
        "`not_needed` / `user_agent_named`",
        "`not_written` / `user_agent_named`",
        "skipped `user_agent_named`",
    ),
}.items():
    for _column, _cell in zip(COLUMNS, _cells):
        EXPECTED[(_row, _column)] = _cell

_GRANTS = json.dumps({"name": "Ada", "allowedTools": ["*"], "tools": ["*"]})
_CASES = [
    (landing, state, row, column)
    for row, states in ROWS.items()
    for column, landings in COLUMNS.items()
    for state in states
    for landing in landings
]


@pytest.fixture
def homes(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> Homes:
    install_fixture_catalog(tmp_path / "catalog", _floor_monkeypatch)
    return Homes(tmp_path / "homes", _floor_monkeypatch)


def _owners_path() -> Path:
    return mate_config._owners_path()


def _write_owners(owners: dict[str, str]) -> None:
    _owners_path().parent.mkdir(parents=True, exist_ok=True)
    _owners_path().write_text(json.dumps(owners, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _other_data_home(homes: Homes, tmp_path: Path) -> str:
    """What the owner record holds for a file another data home on this Kiro home wrote."""
    here = os.environ["KIROCREW_HOME"]
    homes.mp.setenv("KIROCREW_HOME", str(tmp_path / "homes" / "other-crew"))
    _invalidate_config_cache()
    value = mate_config._this_home()
    homes.mp.setenv("KIROCREW_HOME", here)
    _invalidate_config_cache()
    return value


def _put_state(state: str, homes: Homes, tmp_path: Path) -> None:
    """Make Ada's names in the destination Kiro home hold *state* (see :data:`ROWS`)."""
    path = mate_config.mate_config_path("Ada")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    owners = (
        json.loads(_owners_path().read_text(encoding="utf-8")) if _owners_path().is_file() else {}
    )
    owners.pop("Ada", None)
    minimal = json.dumps(mate_config.minimal_mate_spec("Ada"))
    content = {
        "minimal_noentry": minimal,
        "minimal_own": minimal,
        "minimal_foreign": minimal,
        "minimal_unreadable": minimal,
        "grants_noentry": _GRANTS,
        "grants_own": _GRANTS,
        "grants_foreign": _GRANTS,
        "grants_unreadable": _GRANTS,
        "user_agent_and_file": _GRANTS,
    }.get(state)
    if content is not None:
        path.write_text(content, encoding="utf-8")
    if state in ("grants_own", "minimal_own"):
        owners["Ada"] = mate_config._this_home()
    elif state.endswith("_foreign"):
        owners["Ada"] = _other_data_home(homes, tmp_path)
    if state.startswith("user_agent"):
        (homes.kiro("b") / "agents" / "Ada.json").write_text(
            json.dumps({"name": "Ada", "prompt": "mine"}), encoding="utf-8"
        )
    if state.endswith("_unreadable"):
        _owners_path().write_text("{not json", encoding="utf-8")
    else:
        _write_owners(owners)


def _cell(row: dict) -> str:
    if row["roster"] == "skipped":
        return f"skipped `{row['part_reasons']['roster']}`"
    reason = row["part_reasons"].get("crewmate_file")
    cell = f"`{row['crewmate_file']}`" + (f" / `{reason}`" if reason else "")
    if row["notices"]:
        cell += ", " + ", ".join(f"notice `{n}`" for n in row["notices"])
    return f"added, {cell}" if row["roster"] == "added" else cell


@pytest.mark.parametrize(
    ("landing", "state", "row", "column"), _CASES, ids=[f"{c[0]}-{c[1]}" for c in _CASES]
)
def test_the_import_does_what_the_table_says(
    landing: str, state: str, row: str, column: str, homes: Homes, tmp_path: Path
) -> None:
    mode, destination = LANDINGS[landing]
    homes.use("a")
    create_bot("Ada")
    archive = export_archive(tmp_path / "a.zip")
    home = homes.use("b")
    if destination == "new":
        create_bot("Nova")
    elif destination == "taken":
        create_bot("Ada")
    elif destination == "same":
        apply_import_zip(archive, mode="replace")
    _put_state(state, homes, tmp_path)
    path = mate_config.mate_config_path("Ada")
    before = path.read_bytes() if path.is_file() else None

    summary = apply_import_zip(archive, mode=mode, include_settings=landing.endswith("-replace"))

    [bot] = [r for r in summary["bots"] if r["bot"] == "Ada"]
    assert _cell(bot) == EXPECTED[(row, column)]
    config = json.loads((home / "config.json").read_text(encoding="utf-8"))
    assert ("Ada" in config["agents"]) is (bot["roster"] != "skipped")
    refused = "bots" in (summary.get("refused_merges") or [])
    not_whole = bot["roster"] == "skipped" or bot["crewmate_file"] == "not_written"
    # The archive carries named stores, so a Replace that keeps the settings clears
    # Nova's store with the rest, and that import is partial whatever became of Ada.
    assert refused is (not_whole or landing == "new-kept")
    # Ada's own line is there exactly when Ada is not whole.
    own = [line for line in summary["items"] if line.startswith("bot Ada (not whole: ")]
    assert bool(own) is not_whole, summary["items"]
    after = path.read_bytes() if path.is_file() else None
    if bot["crewmate_file"] == "written":
        assert before is None and json.loads(after) == mate_config.minimal_mate_spec("Ada")
    else:
        assert after == before, "a file already at the name is left byte for byte"
    if bot["crewmate_file"] == "not_written":
        reason = bot["part_reasons"]["crewmate_file"]
        assert f"bot Ada (not whole: crewmate file not written: {reason})" in summary["items"]
        if reason != "user_agent_named" and before is not None:
            # The Bot is in the roster as its own agent, so it runs on the file at its name.
            assert config["agents"]["Ada"]["kiro_agent"] == "Ada"
            assert mate_worker._mate_file_on_disk("Ada")


def _spec_table() -> dict[tuple[str, str], str]:
    lines = _SPEC.read_text(encoding="utf-8").splitlines()
    [start] = [i for i, line in enumerate(lines) if line.startswith(_HEADER)]
    header = [c.strip() for c in lines[start].strip("|").split("|")]
    table = {}
    for line in lines[start + 2 :]:
        if not line.startswith("|"):
            break
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        for column, cell in zip(header[1:], cells[1:]):
            table[(cells[0], column)] = cell
    return table


def test_the_spec_table_says_what_the_import_does() -> None:
    assert _spec_table() == EXPECTED


def test_every_state_and_landing_is_in_the_table() -> None:
    states = [s for group in ROWS.values() for s in group]
    landings = [land for group in COLUMNS.values() for land in group]
    assert len(states) == len(set(states)) == 14
    assert sorted(landings) == sorted(LANDINGS)
    assert len(_CASES) == 112


@pytest.mark.parametrize(
    ("landing", "expected"),
    [
        ("fresh-replace", ("imported", "not_needed", "Ada")),
        ("fresh-merge", ("imported", "not_needed", "Ada")),
        ("new-replace", ("imported", "not_needed", "Ada")),
        ("new-merge", ("added", "written", "Eve")),
        ("new-kept", ("added", "written", "Eve")),
    ],
)
def test_a_bot_on_another_agent_name_is_unchecked_unless_a_merge_adds_it(
    landing: str, expected: tuple[str, str, str], homes: Homes, tmp_path: Path
) -> None:
    mode, destination = LANDINGS[landing]
    source = homes.use("a")
    create_bot("Eve")
    document = json.loads((source / "config.json").read_text(encoding="utf-8"))
    document["agents"]["Eve"]["kiro_agent"] = "Ada"
    (source / "config.json").write_text(json.dumps(document, indent=2), encoding="utf-8")
    _invalidate_config_cache()
    archive = export_archive(tmp_path / "a.zip")
    homes.use("b")
    if destination == "new":
        create_bot("Nova")
    path = mate_config.mate_config_path("Ada")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_GRANTS, encoding="utf-8")

    summary = apply_import_zip(archive, mode=mode, include_settings=landing.endswith("-replace"))

    [bot] = [r for r in summary["bots"] if r["bot"] == "Eve"]
    assert (bot["roster"], bot["crewmate_file"]) == expected[:2]
    assert bot["reasons"] == [] and bot["notices"] == []
    # The Replace that keeps the settings is the one partial import: it cleared Nova's store.
    assert ("bots" in (summary.get("refused_merges") or [])) is (landing == "new-kept")
    assert not [i for i in summary["items"] if i.startswith("bot Eve")]
    _invalidate_config_cache()
    eve = KiroCrewConfig.load().agents["Eve"]
    assert eve.kiro_agent == expected[2]
    assert mate_worker.mate_file_for_member(eve.member_id) == expected[2]
    assert path.read_text(encoding="utf-8") == _GRANTS


@pytest.mark.parametrize(
    ("state", "reason"),
    [
        ("foreign", "foreign_owner"),
        ("foreign_and_user_agent", "name_taken"),
        ("grants_noentry", "name_taken"),
        ("none", "name_taken"),
        # The roster checks' first reason, which can come before the taken name.
        ("archive_no_member_id", "no_member_id"),
        ("archive_default_store", "config_rejected"),
    ],
)
def test_a_merge_onto_a_taken_name_names_another_data_homes_file_first(
    state: str, reason: str, homes: Homes, tmp_path: Path
) -> None:
    source = homes.use("a")
    create_bot("Ada")
    if state.startswith("archive_"):
        document = json.loads((source / "config.json").read_text(encoding="utf-8"))
        if state == "archive_no_member_id":
            del document["agents"]["Ada"]["member_id"]
        else:
            document["agents"]["Ada"]["memory_store"] = "default"
        (source / "config.json").write_text(json.dumps(document, indent=2), encoding="utf-8")
        _invalidate_config_cache()
    archive = export_archive(tmp_path / "a.zip")
    home = homes.use("b")
    create_bot("Ada", crewmate_file=state != "none")
    before = json.loads((home / "config.json").read_text(encoding="utf-8"))["agents"]["Ada"]
    owners = (
        json.loads(_owners_path().read_text(encoding="utf-8")) if _owners_path().is_file() else {}
    )
    if state.startswith("foreign"):
        owners["Ada"] = _other_data_home(homes, tmp_path)
    else:
        owners.pop("Ada", None)
    if state == "grants_noentry":
        mate_config.mate_config_path("Ada").write_text(_GRANTS, encoding="utf-8")
    if state == "foreign_and_user_agent":
        (homes.kiro("b") / "agents" / "Ada.json").write_text(
            json.dumps({"name": "Ada", "prompt": "mine"}), encoding="utf-8"
        )
    _write_owners(owners)

    summary = apply_import_zip(archive, mode="merge")

    [bot] = [r for r in summary["bots"] if r["bot"] == "Ada"]
    assert (bot["roster"], bot["part_reasons"]["roster"]) == ("skipped", reason)
    # The archive's Ada is not here after the import, whatever the reason.
    assert "bots" in summary["refused_merges"]
    after = json.loads((home / "config.json").read_text(encoding="utf-8"))["agents"]["Ada"]
    assert after == before


@pytest.mark.asyncio
async def test_a_merge_that_does_not_add_a_bot_is_audited_partial(
    homes: Homes, tmp_path: Path
) -> None:
    # End to end through the handler: the archive's Ada is name_taken here, so the
    # audit entry is "partial" and names bots, never a flat "ok".
    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request
    from dashboard_owner_helpers import NoConfiguredOwner

    import kiro_crew.dashboard.handlers.portability as handler

    homes.use("a")
    create_bot("Ada")
    archive = export_archive(tmp_path / "a.zip")
    homes.use("b")
    create_bot("Ada")
    events: list[dict] = []

    class _Audit:
        def log_api_access(self, **event) -> None:
            events.append(event)

    async def upload(request):
        return archive, None

    app = web.Application()
    app["state"] = NoConfiguredOwner()
    request = make_mocked_request("POST", "/api/portability/import?mode=merge", app=app)
    request["user"] = "local-app"
    request["app"] = ""
    homes.mp.setattr(handler, "_read_upload_file", upload)
    homes.mp.setattr(handler, "_sel", lambda: _Audit())

    response = await handler.api_portability_import(request)

    assert response.status == 200
    [event] = events
    assert event["outcome"] == "partial", event
    assert "bots" in event["resources"].rsplit("refused=", 1)[1].split(";"), event
