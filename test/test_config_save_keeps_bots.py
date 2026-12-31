"""A ``config.json`` write never drops every Bot, or every named memory store, by accident.

Two refusals, both before a byte of the file or of its endorsed copy changes:

* any write that would leave none of the Bots (by ``member_id``) or none of the named
  stores the file has, bar the callers that pass ``allow_bot_loss``;
* a ``KiroCrewConfig.save()`` over an existing file by an instance not read from one.

The conftest pins ``KIROCREW_HOME`` per test, so every path below is a fresh temp home.
Each case runs with the content check on (Linux, sandbox available) and off (elsewhere).
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import json
from pathlib import Path
from typing import Callable, Iterator

import pytest

import kiro_crew
from kiro_crew.config import loader
from kiro_crew.config import loosening_provenance as lp
from kiro_crew.config.loader import (
    ConfigReadError,
    ConfigWriteRefused,
    KiroCrewConfig,
    config_local_path,
    config_path,
    update_config_locked,
)
from kiro_crew.config.loader_document import PendingEditBlocksSave, write_config_atomically


@pytest.fixture(params=[True, False], ids=["sealed", "unsealed"], autouse=True)
def _enforcement(request, _floor_monkeypatch) -> bool:
    _floor_monkeypatch.setattr(lp, "enforcement_active", lambda: request.param)
    return request.param


def _doc(bots: int = 2, stores: tuple[str, ...] = ("notes",)) -> dict:
    """A config with the built-in rows, *bots* Bots of their own and named *stores*."""
    agents: dict[str, dict] = {"kirocrew": {"kiro_agent": "kirocrew"}, "mate": {"member_id": ""}}
    for n in range(bots):
        agents[f"bot-{n}"] = {"kiro_agent": "kirocrew", "member_id": f"member-{n}"}
    return {
        "agents": agents,
        "default_agent": "kirocrew",
        "memory_stores": {name: {} for name in ("default", *stores)},
        "timezone": "Europe/Paris",
    }


def _seed(doc: dict | None = None) -> tuple[bytes, bytes | None]:
    write_config_atomically(config_path(), _doc() if doc is None else doc)
    return _both()


def _both() -> tuple[bytes, bytes | None]:
    """The file and its endorsed copy."""
    return config_path().read_bytes(), lp.endorsed_bytes(lp.LEAF_CONFIG)


def _replace_with(new: dict) -> Callable[[dict], dict]:
    return lambda _current: json.loads(json.dumps(new))


# ── save() from an instance that was not read from the file ──


def test_a_blank_instance_may_not_replace_an_existing_file() -> None:
    before = _seed()
    # No Bots to lose, so only the "not read from the file" rule can refuse here too.
    with pytest.raises(ConfigWriteRefused, match="not loaded from"):
        KiroCrewConfig().save()
    assert _both() == before

    before = _seed(_doc(bots=2, stores=("notes", "extra")))
    blank = KiroCrewConfig()
    blank.timezone = "UTC"
    with pytest.raises(ConfigWriteRefused, match="not loaded from"):
        blank.save()
    assert _both() == before


def test_a_blank_instance_may_not_reset_the_settings_of_a_file_with_no_bots() -> None:
    before = _seed({"timezone": "Europe/Paris"})
    with pytest.raises(ConfigWriteRefused, match="not loaded from"):
        KiroCrewConfig().save()
    assert _both() == before


def test_a_blank_instance_creates_a_missing_file_and_may_save_again() -> None:
    cfg = KiroCrewConfig()
    cfg.save()
    cfg.timezone = "Europe/Paris"
    cfg.save()
    assert KiroCrewConfig.load().timezone == "Europe/Paris"


def test_a_file_that_appeared_after_the_instance_was_built_is_kept() -> None:
    absent = KiroCrewConfig.load()
    before = _seed()
    with pytest.raises(ConfigWriteRefused, match="not loaded from"):
        absent.save()
    assert _both() == before


def test_an_instance_read_only_from_the_overlay_is_not_read_from_the_file() -> None:
    config_local_path().write_text('{"timezone": "UTC"}', encoding="utf-8")
    overlay_only = KiroCrewConfig.load()
    config_path().unlink(missing_ok=True)
    before = _seed()
    overlay_only._base_read = False  # the load's own write-back may have made the file
    with pytest.raises(ConfigWriteRefused, match="not loaded from"):
        overlay_only.save()
    assert _both() == before


@pytest.mark.parametrize("cached", [False, True], ids=["first-read", "cache-hit"])
def test_a_loaded_instance_saves(cached: bool) -> None:
    _seed()
    if cached:
        KiroCrewConfig.load()
    cfg = KiroCrewConfig.load()
    cfg.timezone = "UTC"
    cfg.save()
    saved = json.loads(config_path().read_bytes())
    assert saved["timezone"] == "UTC"
    assert saved["agents"]["bot-1"]["member_id"] == "member-1"


def test_a_loaded_instance_saves_through_a_symlink(tmp_path: Path) -> None:
    target = tmp_path / "dotfiles.json"
    target.write_text(json.dumps(_doc()), encoding="utf-8")
    try:
        config_path().symlink_to(target)
    except OSError:
        pytest.skip("symlinks unavailable on this platform/runner")
    cfg = KiroCrewConfig.load()
    cfg.timezone = "UTC"
    cfg.save()
    assert config_path().is_symlink()
    assert json.loads(target.read_bytes())["timezone"] == "UTC"
    before = target.read_bytes()
    with pytest.raises(ConfigWriteRefused):
        KiroCrewConfig().save()
    assert target.read_bytes() == before


def test_a_save_keeps_the_harness_pick_the_file_holds_under_the_lock(monkeypatch) -> None:
    """Another process may store a pick after the load; the save must not put the old one back."""
    _seed({**_doc(), "agent": {"acp_backend": "kas"}})
    cfg = KiroCrewConfig.load()
    real_lock = loader._config_write_lock

    @contextlib.contextmanager
    def picked_first(path: Path, **kwargs: bool) -> Iterator[None]:
        with real_lock(path, **kwargs):
            current = json.loads(config_path().read_bytes())
            current["agent"]["acp_backend"] = "kiro"
            write_config_atomically(config_path(), current)
            yield

    monkeypatch.setattr(loader, "_config_write_lock", picked_first)
    cfg.save()
    assert json.loads(config_path().read_bytes())["agent"]["acp_backend"] == "kiro"


# ── any write that drops every Bot or every named store ──


def test_a_loaded_instance_may_not_save_every_bot_away() -> None:
    _seed()
    cfg = KiroCrewConfig.load()
    before = _both()
    cfg.agents = {name: row for name, row in cfg.agents.items() if not row.member_id}
    with pytest.raises(ConfigWriteRefused, match="all 2 Bots"):
        cfg.save()
    assert _both() == before


@pytest.mark.parametrize(
    ("prior", "new", "lost"),
    [
        (_doc(bots=2), _doc(bots=0), "all 2 Bots"),
        # Another data home's document: Bots and stores, none of them this file's.
        (_doc(stores=("notes",)), _doc(stores=("finance", "acme")), "memory store"),
        (_doc(bots=1), _doc(bots=1, stores=()), "memory store"),
        (_doc(bots=3), {"agents": [], "memory_stores": {"notes": {}}}, "all 3 Bots"),
        (_doc(bots=2), {}, "all 2 Bots"),
        # Rows from before Bots had a ``member_id``, on the default store.
        ({"agents": {"mate": {}, "ana": {}, "ben": {}}}, {"agents": {"mate": {}}}, "all 2 Bots"),
        # Names kept, but nothing under them that the load would read.
        ({"agents": {"ana": {}, "ben": {}}}, {"agents": {"ana": None, "ben": []}}, "all 2 Bots"),
        (_doc(bots=1), _doc(bots=1) | {"memory_stores": {"notes": None}}, "memory store"),
        (
            {"agents": {"ana": {}, "ben": {}}},
            {"agents": {"ana": {"member_id": "../a"}, "a/b": {}}},
            "all 2 Bots",
        ),
    ],
    ids=[
        "no-bots",
        "foreign-stores",
        "one-bot-no-stores",
        "agents-not-a-table",
        "empty",
        "no-ids",
        "null-bots",
        "null-stores",
        "rows-the-load-drops",
    ],
)
def test_a_locked_write_that_loses_them_all_is_refused(prior: dict, new: dict, lost: str) -> None:
    before = _seed(prior)
    with pytest.raises(ConfigWriteRefused, match=lost) as refused:
        update_config_locked(mutate=_replace_with(new))
    assert "kirocrew config edit" in str(refused.value)
    assert _both() == before


@pytest.mark.parametrize(
    ("prior", "new"),
    [
        (_doc(bots=1), _doc(bots=0)),
        (_doc(bots=3), _doc(bots=1)),
        (_doc(bots=0, stores=()), _doc(bots=0, stores=())),
        (_doc(stores=("notes", "old")), _doc(stores=("notes",))),
        ({"agents": "oops", "memory_stores": []}, _doc(bots=0, stores=())),
        # The upgrade that gives each older row its ``member_id``.
        (
            {"agents": {"ana": {}, "ben": {}}},
            {"agents": {"ana": {"member_id": "a"}, "ben": {"member_id": "b"}}},
        ),
        ({"agents": {"default": {}, "kirocrew": {}, "mate": {}}}, {}),
    ],
    ids=[
        "last-bot",
        "some-kept",
        "none-before",
        "one-store-kept",
        "damaged-tables",
        "ids-given",
        "built-in-rows",
    ],
)
def test_an_ordinary_change_is_written(prior: dict, new: dict) -> None:
    _seed(prior)
    update_config_locked(mutate=_replace_with(new), stamp_meta=False)
    assert json.loads(config_path().read_bytes()) == new


def test_renaming_every_bot_is_not_a_loss() -> None:
    new = _doc()
    new["agents"] = {f"renamed-{name}": row for name, row in new["agents"].items()}
    from kiro_crew.config.bot_loss import bot_loss, holdings

    assert bot_loss(holdings(_doc()), new) is None


def test_a_first_write_and_a_reset_of_an_unreadable_file_are_written() -> None:
    update_config_locked(mutate=_replace_with({"timezone": "UTC"}))
    config_path().write_text("{ not json", encoding="utf-8")
    # Without its endorsed copy: with one, the file is pending and refused as such.
    lp._endorsed_path(lp.LEAF_CONFIG).unlink(missing_ok=True)
    update_config_locked(mutate=_replace_with({"timezone": "Asia/Tokyo"}), on_corrupt="reset")
    assert json.loads(config_path().read_bytes())["timezone"] == "Asia/Tokyo"


def test_the_bots_are_counted_in_the_document_the_change_was_given() -> None:
    """Not in a second read, and not after the change was made in place."""
    _seed()

    def _mutate(current: dict) -> dict:
        config_path().write_text("{}", encoding="utf-8")
        current["agents"].clear()
        return current

    with pytest.raises(ConfigWriteRefused):
        update_config_locked(mutate=_mutate)
    assert config_path().read_bytes() == b"{}"


@pytest.mark.parametrize("table", ["agents", "memory_stores"])
@pytest.mark.parametrize("how", ["row", "table"])
def test_a_change_made_in_place_does_not_reach_the_names_taken_before_it(
    table: str, how: str
) -> None:
    before = _seed()

    def _mutate(current: dict) -> dict:
        rows = current[table]
        for name in [n for n in rows if n not in ("kirocrew", "mate", "default")]:
            if how == "row" and table == "agents":
                rows[name]["member_id"] = "someone-else"  # another Bot under the same name
            else:
                del rows[name]
        if how == "table":
            current[table] = {}
        return current

    with pytest.raises(ConfigWriteRefused, match="Bots" if table == "agents" else "memory store"):
        update_config_locked(mutate=_mutate)
    assert _both() == before


def _seed_nested(path: Path) -> None:
    """*path* holds a value the JSON parser reads but a recursive Python walk cannot."""
    nested = "[" * 600 + "]" * 600
    text = json.dumps(_doc())[:-1] + f', "nested": {nested}}}'
    path.write_text(text, encoding="utf-8")
    if path == config_path():
        lp._endorsed_path(lp.LEAF_CONFIG).unlink(missing_ok=True)


def _set_file(source: Path, new: dict, *, local: bool = False) -> None:
    from kiro_crew.cli_config import _config_cmd

    source.write_text(json.dumps(new), encoding="utf-8")
    args = argparse.Namespace(config_action="set", file=str(source), key=None, value=None)
    args.local = local
    _config_cmd(args)


def test_config_edit_removes_a_deeply_nested_value(monkeypatch) -> None:
    from kiro_crew import cli_config

    _seed_nested(config_path())

    def editor(_editor: str, path: Path) -> int:
        path.write_text(json.dumps(_doc()), encoding="utf-8")
        return 0

    monkeypatch.setattr(cli_config, "_run_editor", editor)
    cli_config._config_cmd(argparse.Namespace(config_action="edit"))
    stored = json.loads(config_path().read_bytes())
    assert "nested" not in stored
    assert stored["agents"] == _doc()["agents"]


@pytest.mark.parametrize("local", [False, True], ids=["base", "overlay"])
def test_config_set_file_replaces_a_deeply_nested_file(tmp_path: Path, local: bool) -> None:
    target = config_local_path() if local else config_path()
    _seed_nested(target)
    _set_file(tmp_path / "new.json", _doc() | {"timezone": "UTC"}, local=local)
    stored = json.loads(target.read_bytes())
    assert "nested" not in stored
    assert stored["timezone"] == "UTC"


def test_a_deeply_nested_value_does_not_hide_the_loss_of_every_bot(tmp_path: Path, capsys) -> None:
    _seed_nested(config_path())
    before = _both()
    with pytest.raises(SystemExit):
        _set_file(tmp_path / "new.json", {"timezone": "UTC"})
    assert "all 2 Bots" in capsys.readouterr().err
    with pytest.raises(ConfigWriteRefused, match="all 2 Bots"):
        update_config_locked(mutate=_replace_with({"timezone": "UTC"}))
    assert _both() == before


def test_a_direct_write_over_a_file_it_cannot_read_is_refused() -> None:
    config_path().write_text("{ not json", encoding="utf-8")
    with pytest.raises(ConfigReadError):
        write_config_atomically(config_path(), _doc())
    assert config_path().read_bytes() == b"{ not json"


def test_the_overlay_and_other_files_are_not_judged(tmp_path: Path) -> None:
    for path in (config_local_path(), tmp_path / "config.json"):
        write_config_atomically(path, _doc())
        write_config_atomically(path, {})
        assert json.loads(path.read_bytes()) == {}


def test_a_failed_disk_write_leaves_the_file_and_its_copy(monkeypatch, _enforcement) -> None:
    before = _seed()
    cfg = KiroCrewConfig.load()
    before = _both()
    cfg.timezone = "UTC"

    def full(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(loader, "atomic_write", full)
    with pytest.raises(OSError, match="No space left"):
        cfg.save()
    if _enforcement:
        assert _both() == before
    else:  # best effort where nothing reads the copy
        assert config_path().read_bytes() == before[0]


@pytest.mark.parametrize("pending", [False, True], ids=["settled", "pending"])
def test_a_refused_import_names_the_way_on_and_records_no_choice(
    tmp_path: Path, monkeypatch, capsys, _enforcement: bool, pending: bool
) -> None:
    from kiro_crew import cli_config

    _seed()
    if pending:
        edited = _doc()
        edited["timezone"] = "UTC"
        config_path().write_text(json.dumps(edited), encoding="utf-8")
    before = _both()
    source = tmp_path / "new.json"
    source.write_text('{"agent": {"chat_turn_timeout_secs": 7200}}', encoding="utf-8")
    recorded: list[str] = []
    monkeypatch.setattr(cli_config, "ack_explicit_write_tree", lambda key, _v: recorded.append(key))
    args = argparse.Namespace(config_action="set", file=str(source), key=None, value=None)
    with pytest.raises(SystemExit):
        cli_config._config_cmd(args)
    # ``config edit`` refuses while an outside edit is pending, so that comes first.
    way_on = "kirocrew config pending" if pending and _enforcement else "kirocrew config edit"
    assert way_on in capsys.readouterr().err
    assert _both() == before
    assert recorded == []


def test_a_pending_edit_is_named_before_the_loss(_enforcement: bool) -> None:
    _seed()
    config_path().write_text(json.dumps(_doc(bots=3)), encoding="utf-8")
    refusal = PendingEditBlocksSave if _enforcement else ConfigWriteRefused
    with pytest.raises(refusal) as refused:
        write_config_atomically(config_path(), {})
    assert isinstance(refused.value, PendingEditBlocksSave) is _enforcement


#: One value of each JSON type that is no object.
_NOT_OBJECTS = [None, [], "x", 1, 1.5, True]


@pytest.mark.parametrize(
    ("name", "row"),
    [
        *(("ana", value) for value in _NOT_OBJECTS),
        *((name, {}) for name in ("", ".", "..", "a/b", "a\\b", "D:a", "a\nb", "a\rb", "a\0b")),
        *(
            ("ana", {"member_id": bad})
            for bad in (".", "..", "../a", "a\\b", "D:a", "a\nb", "a\0b")
        ),
    ],
    ids=repr,
)
def test_a_bot_row_the_load_drops_saves_no_bot(name: str, row: object) -> None:
    """Every kind of row the load drops: the check must not take it for a Bot that is left."""
    before = _seed({"agents": {"ana": {}, "ben": {}, name: {}}})
    new = {"agents": {name: row}}
    with pytest.raises(ConfigWriteRefused, match="Bots"):
        update_config_locked(mutate=_replace_with(new))
    assert _both() == before
    assert _load_of(new)[0] == set()


@pytest.mark.parametrize("row", _NOT_OBJECTS, ids=repr)
def test_a_store_row_the_load_drops_saves_no_store(row: object) -> None:
    before = _seed(_doc(bots=1))
    new = _doc(bots=1) | {"memory_stores": {"notes": row}}
    with pytest.raises(ConfigWriteRefused, match="memory store"):
        update_config_locked(mutate=_replace_with(new))
    assert _both() == before
    assert _load_of(new)[1] == set()


@pytest.mark.parametrize(
    "row",
    [{}, {"kiro_agent": None}, {"member_id": 7}, {"member_id": ""}, {"member_id": "m"}],
    ids=repr,
)
def test_a_row_with_missing_or_odd_fields_is_still_a_bot(row: dict) -> None:
    """No field is required: the load keeps the row, so the check counts it."""
    from kiro_crew.config import bot_loss

    # Two rows may hold one ``member_id``: the load keeps both.
    document = {"agents": {"ana": row, "ben": row}, "memory_stores": {"a/b": {}, "notes": row}}
    assert set(bot_loss._bots(document)) == _load_of(document)[0] == {"ana", "ben"}
    assert bot_loss._named_stores(document) == _load_of(document)[1] == {"a/b", "notes"}


def test_a_name_given_twice_counts_as_its_last_row(tmp_path: Path, capsys) -> None:
    from kiro_crew.cli_config import _config_cmd

    before = _seed({"agents": {"ana": {}, "ben": {}}})
    twice = tmp_path / "twice.json"
    twice.write_text('{"agents": {"ana": {}, "ana": null}}', encoding="utf-8")
    with pytest.raises(SystemExit):
        _config_cmd(argparse.Namespace(config_action="set", file=str(twice), key=None, value=None))
    assert "all 2 Bots" in capsys.readouterr().err
    assert _both() == before


def _load_of(document: dict) -> tuple[set[str], set[str]]:
    """The Bots and named stores the loader reads from *document*."""
    write_config_atomically(config_path(), document, allow_bot_loss=True)
    loaded = KiroCrewConfig.load()
    return set(loaded.agents) - {"default", "kirocrew", "mate"}, set(loaded.memory_stores) - {
        "default"
    }


# ── the writers that may ──


def test_only_the_named_writers_may_drop_every_bot() -> None:
    """A new ``allow_bot_loss=True`` needs a reason and a test of its own below."""
    root = Path(kiro_crew.__file__).parent
    found = set()
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "allow_bot_loss" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.keyword) and node.arg == "allow_bot_loss":
                if isinstance(node.value, ast.Constant):
                    found.add(path.relative_to(root).as_posix())
    assert found == {"cli_config.py", "dashboard/agent_admin/installed_agents.py"}


def test_config_edit_may_drop_every_bot(monkeypatch) -> None:
    from kiro_crew.cli_config import _config_cmd

    _seed()

    def editor(_editor: str, path: Path) -> int:
        path.write_text(json.dumps(_doc(bots=0, stores=())), encoding="utf-8")
        return 0

    monkeypatch.setattr("kiro_crew.cli_config._run_editor", editor)
    _config_cmd(argparse.Namespace(config_action="edit"))
    assert "bot-0" not in json.loads(config_path().read_bytes())["agents"]


def test_config_edit_opens_a_file_another_process_created_first(monkeypatch) -> None:
    from kiro_crew import cli_config

    config_path().unlink(missing_ok=True)
    real_save = KiroCrewConfig.save
    opened: list[dict] = []

    def late_save(self: KiroCrewConfig) -> None:
        _seed()
        real_save(self)

    def editor(_editor: str, path: Path) -> int:
        opened.append(json.loads(path.read_bytes()))
        return 0

    monkeypatch.setattr(KiroCrewConfig, "save", late_save)
    monkeypatch.setattr(cli_config, "_run_editor", editor)
    cli_config._config_cmd(argparse.Namespace(config_action="edit"))
    assert opened[0]["agents"]["bot-0"]["member_id"] == "member-0"


def test_the_owners_apply_of_a_pending_change_may_drop_every_bot() -> None:
    _seed()
    update_config_locked(mutate=_replace_with(_doc(bots=0, stores=())), resolving_pending=True)
    assert "bot-0" not in json.loads(config_path().read_bytes())["agents"]


def test_the_cli_delete_of_the_last_bot_keeps_its_store_record(capsys) -> None:
    """Deletes go one Bot at a time and leave the store record, so none is refused."""
    from cli_commands_coverage_helpers import _ns

    from kiro_crew import cli_commands
    from kiro_crew.config.loader import KiroCrewAgentConfig
    from kiro_crew.memory_stores import persist_member_config, provision_member_memory

    KiroCrewConfig().save()
    for name in ("scout", "ranger"):
        cfg = KiroCrewConfig.load()
        cfg.agents[name] = KiroCrewAgentConfig(kiro_agent="kirocrew")
        provision_member_memory(cfg, name)
        persist_member_config(cfg, name, create=True)
    stores = set(json.loads(config_path().read_bytes())["memory_stores"]) - {"default"}
    assert len(stores) == 2

    for name in ("scout", "ranger"):
        cli_commands._handle_agent(_ns(agent_action="delete", name=name))

    left = json.loads(config_path().read_bytes())
    assert not {"scout", "ranger"} & set(left["agents"])
    assert stores <= set(left["memory_stores"])
