"""The upgrade move of a Bot whose old agent carries restrictions.

Each restriction the worker keeps exactly is written into the Bot's file; the
rest are held for a person (``mate_held_rules``), and the Bot still moves and
its worker still starts. Split from ``test_mate_config_migration``, whose
fixtures and helpers these tests share.
"""

from __future__ import annotations

import json

import pytest
import test_mate_config_migration as _migration
from test_mate_config_migration import BASE, _cfg, _file, _template, _write

from kiro_crew import mate_worker
from kiro_crew.config.loader import KiroCrewAgentConfig
from kiro_crew.mate_config_migration import migrate_existing_crewmates
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import default_timeout, wait_until

#: The fixtures this file shares with ``test_mate_config_migration``.
layout = _migration.layout
persisted = _migration.persisted


def test_a_shell_deny_rule_with_an_auto_approved_cron_stays_on_the_worker(layout, persisted):
    """Raphael's report: deny-only rules (shell, web, an mcp deny except kept tools)
    were dropped, so every action asked and auto approval took it."""
    user, mates = layout
    rules = [
        {"capability": "shell", "effect": "deny"},
        {"capability": "web_fetch", "effect": "deny"},
        {"capability": "mcp", "effect": "deny", "match": ["*"], "exclude": ["kirocrew-core/*"]},
        {"capability": "web_search", "effect": "allow"},
    ]
    _write(user, "crew-boxed", _template("crew-boxed", permissions={"rules": rules}))
    cfg = _cfg(box=KiroCrewAgentConfig(member_id="box", kiro_agent="crew-boxed"))
    persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == ["box"]
    written = _file(mates, "box")
    merged = mate_worker.merge_worker_spec(BASE, mate_worker.worker_additions(BASE, written))
    # Every restriction lands; the allow-only rule is a grant and is not written.
    assert merged["permissions"]["rules"] == rules[:3]


def test_a_restriction_the_worker_cannot_carry_moves_held_and_its_worker_starts(layout, persisted):
    """Never a startup failure: the limit is held for a person and an ``ask`` stands in."""
    from kiro_crew.mate_held_rules import HELD_KEY

    user, mates = layout
    unknown = {"execute_bash": {"fallbackAction": "deny"}}
    _write(user, "odd", _template("odd", toolsSettings=unknown))
    cfg = _cfg(qwe=KiroCrewAgentConfig(member_id="qwe", kiro_agent="odd"))
    persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == ["qwe"] and report.dry_run_failed == {}
    written = _file(mates, "qwe")
    assert "toolsSettings" not in written
    merged = mate_worker.merge_worker_spec(BASE, mate_worker.worker_additions(BASE, written))
    assert {"capability": "shell", "effect": "ask"} in merged["permissions"]["rules"]
    ledger = json.loads((mates.parent / "migrated.json").read_text(encoding="utf-8"))
    assert [r["capability"] for r in ledger[HELD_KEY]["qwe"]["rules"]] == ["shell"]


@pytest.mark.parametrize("unrecorded", [False, True], ids=["recorded", "final-record-fails"])
@pytest.mark.parametrize("windows", [False, True], ids=["io-error", "held-open-on-windows"])
def test_a_private_copy_that_moved_keeps_its_held_limits_though_the_last_rename_fails(
    layout, persisted, monkeypatch, windows, unrecorded
):
    """The copy is out of the agents folder and the rename that drops its lineage fails, on
    Windows after every retry of a file another program holds open, and a full disk stops the
    copy from being put back. The Bot runs on its own
    file by then, so the limits held for it stay. The next start drops the lineage, and puts
    the move on record when the full disk refused that too, so the repairs read the Bot."""
    import os
    from pathlib import Path

    from kiro_crew import agent_state, atomic_write, host_import_ledger
    from kiro_crew import mate_config_migration as migration
    from kiro_crew import platform_compat
    from kiro_crew.mate_held_rules import HELD_KEY

    user, mates = layout
    unknown = {"execute_bash": {"fallbackAction": "deny"}}
    _write(user, "qwe", _template("qwe", toolsSettings=unknown))
    agent_state.set_fork_info("qwe", "kirocrew", "qwe")
    cfg = _cfg(qwe=KiroCrewAgentConfig(member_id="qwe", kiro_agent="qwe"))
    persisted(cfg)
    replace, tried = os.replace, []
    write_ledger = migration._write_ledger

    def no_space(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    def full_after_the_move(data):
        if unrecorded and tried:
            raise OSError(28, "No space left on device")
        write_ledger(data)

    def held_open(src, dst, **kwargs):
        if Path(dst).name == agent_state._STATE_FILENAME:
            tried.append(dst)
            if not windows:
                raise OSError(5, "Input/output error")
            # Windows only for this rename's own retries, so nothing else acts as if there.
            more = len(tried) < atomic_write._REPLACE_MAX_ATTEMPTS
            held.setattr(platform_compat, "IS_WINDOWS", more or os.name == "nt")
            refused = PermissionError(13, "The process cannot access the file")
            refused.winerror = 32  # ERROR_SHARING_VIOLATION
            raise refused
        return replace(src, dst, **kwargs)

    with monkeypatch.context() as held:
        held.setattr(os, "replace", held_open)
        held.setattr(migration, "_write_ledger", full_after_the_move)
        held.setattr(host_import_ledger, "crew_written", no_space)
        ManualClock().install(held, atomic_write)
        report = migrate_existing_crewmates(cfg)

    assert report.migrated == ["qwe"] and report.repoint_failed == {}
    assert len(tried) == (atomic_write._REPLACE_MAX_ATTEMPTS if windows else 1)
    assert not (user / "qwe.json").exists()
    assert (mates.parent / "retired" / "qwe.json").exists()
    ledger = migration._read_ledger()
    limits = ledger[HELD_KEY]["qwe"]
    assert [r["capability"] for r in limits["rules"]] == ["shell"]
    assert migration._already_moved(ledger, "qwe", "qwe") is not unrecorded

    assert migrate_existing_crewmates(cfg).migrated == []

    ledger = migration._read_ledger()
    assert migration._already_moved(ledger, "qwe", "qwe")
    assert ledger["reasons"]["qwe"].startswith("moved; ") and ledger[HELD_KEY]["qwe"] == limits
    # The mount repair read the Bot, and the limits it moved with are not repaired again.
    assert "qwe" in ledger["mounts_checked"] and "qwe" in ledger["policy_checked"]
    assert agent_state.get_fork_info("qwe", strict=True) is None
    assert "unfinished" not in ledger


def test_a_move_that_is_undone_is_never_finished_without_its_limits(layout, persisted, monkeypatch):
    """The copy stays, so the limits held for the move go. Its owner then takes the copy away:
    the Bot runs on its own file with no limit held, so it is not recorded as moved with them."""
    from kiro_crew import agent_state
    from kiro_crew import mate_config_migration as migration
    from kiro_crew.mate_held_rules import HELD_KEY

    user, _mates = layout
    _write(
        user, "qwe", _template("qwe", toolsSettings={"execute_bash": {"fallbackAction": "deny"}})
    )
    agent_state.set_fork_info("qwe", "kirocrew", "qwe")
    cfg = _cfg(qwe=KiroCrewAgentConfig(member_id="qwe", kiro_agent="qwe"))
    persisted(cfg)

    def refused(*_args):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as full:
        full.setattr(migration, "_retire_shadow", refused)
        assert "qwe" in migrate_existing_crewmates(cfg).repoint_failed
    assert not migration._read_ledger().get(HELD_KEY)
    (user / "qwe.json").unlink()

    migrate_existing_crewmates(cfg)

    ledger = migration._read_ledger()
    assert not migration._already_moved(ledger, "qwe", "qwe")
    assert "qwe" not in ledger.get("policy_checked", [])


def _limited_private_copy(user, persisted, name="qwe"):
    """Bot *name* on its own private copy, which has a limit only a hold can keep."""
    from kiro_crew import agent_state

    unknown = {"execute_bash": {"fallbackAction": "deny"}}
    _write(user, name, _template(name, toolsSettings=unknown))
    agent_state.set_fork_info(name, "kirocrew", name)
    cfg = _cfg(**{name: KiroCrewAgentConfig(member_id=name, kiro_agent=name)})
    persisted(cfg)
    return cfg


def test_a_stop_before_the_limits_are_held_leaves_no_move_to_finish(layout, persisted, monkeypatch):
    """Nothing is held yet, so the next start must not record the Bot as moved with its
    limits, even with its copy taken away meanwhile."""
    from kiro_crew import mate_config_migration as migration

    user, _mates = layout
    cfg = _limited_private_copy(user, persisted)

    def killed(*_args):
        raise SystemExit("killed")

    with monkeypatch.context() as stop:
        stop.setattr(migration, "record_carry", killed)
        with pytest.raises(SystemExit):
            migrate_existing_crewmates(cfg)
    (user / "qwe.json").unlink()

    migrate_existing_crewmates(cfg)

    assert not migration._already_moved(migration._read_ledger(), "qwe", "qwe")


def test_a_second_gateway_that_loses_the_move_keeps_the_limits_of_the_first(
    layout, persisted, monkeypatch
):
    """Both planned it and the first took the copy away, then stopped. The Bot runs on its own
    file, so the second's failure leaves its limits, and the next start records the move."""
    import os

    from kiro_crew import mate_config_migration as migration
    from kiro_crew.mate_held_rules import HELD_KEY

    user, _mates = layout
    cfg = _limited_private_copy(user, persisted)
    retire = migration._retire_shadow

    def lost(cfg_, name, path, *rest):
        target = migration._retired_path(path)
        target.parent.mkdir(exist_ok=True)
        os.replace(path, target)  # rename-ok: stands in for the other gateway's move
        return retire(cfg_, name, path, *rest)

    with monkeypatch.context() as race:
        race.setattr(migration, "_retire_shadow", lost)
        assert "qwe" in migrate_existing_crewmates(cfg).repoint_failed
    limits = migration._read_ledger()[HELD_KEY]["qwe"]
    assert [r["capability"] for r in limits["rules"]] == ["shell"]

    migrate_existing_crewmates(cfg)

    ledger = migration._read_ledger()
    assert migration._already_moved(ledger, "qwe", "qwe") and ledger[HELD_KEY]["qwe"] == limits


def test_two_private_copies_that_want_one_archive_name_move_in_one_start(layout, persisted):
    """``x.json`` is taken in ``retired/``, so Bot ``x`` goes to the name Bot ``x.1`` has."""
    from kiro_crew import agent_state

    user, mates = layout
    (mates.parent / "retired").mkdir()
    _write(mates.parent / "retired", "x", _template("x"))
    for name in ("x", "x.1"):
        _write(user, name, _template(name))
        agent_state.set_fork_info(name, "kirocrew", name)
    cfg = _cfg(**{n: KiroCrewAgentConfig(member_id=n, kiro_agent=n) for n in ("x", "x.1")})
    persisted(cfg)

    assert sorted(migrate_existing_crewmates(cfg).migrated) == ["x", "x.1"]


def test_an_archive_name_another_gateway_took_since_the_switch_is_not_picked(
    layout, persisted, monkeypatch
):
    """The name is picked under the spec lock, and is on record before the copy goes there."""
    import os
    from pathlib import Path

    from kiro_crew import mate_config_migration as migration

    user, mates = layout
    retired = mates.parent / "retired"
    retired.mkdir()
    cfg = _limited_private_copy(user, persisted)
    repoint, replace, landed = migration._repoint, os.replace, []

    def others_copy_lands(name, **kwargs):
        repoint(name, **kwargs)
        _write(retired, "qwe", _template("other"))

    def watched(src, dst, **kwargs):
        if Path(dst).parent == retired:
            landed.append((str(dst), migration._read_ledger()["unfinished"]["qwe"]["archive"]))
        return replace(src, dst, **kwargs)

    monkeypatch.setattr(migration, "_repoint", others_copy_lands)
    monkeypatch.setattr(os, "replace", watched)

    assert migrate_existing_crewmates(cfg).migrated == ["qwe"]
    assert landed == [(str(retired / "qwe.1.json"),) * 2]
    assert _file(retired, "qwe")["name"] == "other"


@pytest.mark.parametrize("b_moved", [False, True], ids=["b-not-moved", "b-moved-itself"])
def test_finishing_a_move_never_speaks_for_a_new_bot_of_the_same_name(
    layout, persisted, monkeypatch, b_moved
):
    """Bot A is deleted and made again as B after the start read its config. The record names
    A, so B still moves; a record B has of its own by then stays."""
    from kiro_crew import mate_config_migration as migration

    _user, mates = layout
    _write(mates, "qwe", {"name": "qwe"})
    a = _cfg(qwe=KiroCrewAgentConfig(member_id="a", kiro_agent="qwe"))
    persisted(_cfg(qwe=KiroCrewAgentConfig(member_id="b", kiro_agent="builder")))
    entry = {"from": "builder", "reason": "moved", "member_id": "a"}
    migration._record_migrated("qwe", "builder", moved=False, unfinished=entry)
    drop = migration._drop_moved_lineage

    def b_moves_meanwhile(name):
        if b_moved:
            migration._record_migrated("qwe", "builder", reason="moved")
        return drop(name)

    monkeypatch.setattr(migration, "_drop_moved_lineage", b_moves_meanwhile)

    migration.finish_moves(a)

    ledger = migration._read_ledger()
    assert migration._already_moved(ledger, "qwe", "b") is b_moved
    assert migration._already_moved(ledger, "qwe", "a") is not b_moved


def test_a_lineage_whose_rename_fails_leaves_the_private_copy_where_it_was(
    layout, persisted, monkeypatch
):
    """The copy is put back, so its lineage never speaks for another file of that name."""
    import os
    from pathlib import Path

    from kiro_crew import agent_state
    from kiro_crew import mate_config_migration as migration
    from kiro_crew.mate_held_rules import HELD_KEY

    user, mates = layout
    cfg = _limited_private_copy(user, persisted)
    held, replace = (user / "qwe.json").read_bytes(), os.replace

    def refused(src, dst, **kwargs):
        if Path(dst).name == agent_state._STATE_FILENAME:
            raise OSError(5, "Input/output error")
        return replace(src, dst, **kwargs)

    with monkeypatch.context() as broken:
        broken.setattr(os, "replace", refused)
        assert "qwe" in migrate_existing_crewmates(cfg).repoint_failed
    assert (user / "qwe.json").read_bytes() == held
    assert agent_state.get_fork_info("qwe", strict=True)
    assert not list((mates.parent / "retired").glob("*"))
    ledger = migration._read_ledger()
    assert not ledger.get(HELD_KEY) and "unfinished" not in ledger

    assert migrate_existing_crewmates(cfg).migrated == ["qwe"]
    assert agent_state.get_fork_info("qwe", strict=True) is None


def test_the_repairs_run_without_the_lock_of_the_moves(layout, persisted, monkeypatch):
    """A Bot an earlier release moved gets its limits back though no Bot can be moved."""
    from kiro_crew import mate_policy_repair, platform_compat

    user, _mates = layout
    cfg = _limited_private_copy(user, persisted)
    opened, repaired = platform_compat.open_lock_file, []

    def refused(path, **kwargs):
        if path.name == "moves.lock":
            raise PermissionError(13, "Permission denied")
        return opened(path, **kwargs)

    monkeypatch.setattr(platform_compat, "open_lock_file", refused)
    monkeypatch.setattr(mate_policy_repair, "restore_dropped_policy", repaired.append)
    monkeypatch.setattr(
        "kiro_crew.mate_config_migration.repair_partial_platform_servers",
        lambda: repaired.append("servers"),
    )

    assert migrate_existing_crewmates(cfg).migrated == []
    assert repaired == ["servers", cfg] and (user / "qwe.json").exists()


def test_a_gateway_that_waited_for_anothers_move_leaves_its_held_limits(
    layout, persisted, monkeypatch
):
    """Both read the config before either moved. The second finds the row changed once the
    first is done, so it neither moves the Bot nor cleans up after a move of its own."""
    import copy

    from kiro_crew import mate_config_migration as migration
    from kiro_crew import platform_compat
    from kiro_crew.mate_held_rules import HELD_KEY

    user, mates = layout
    unknown = {"execute_bash": {"fallbackAction": "deny"}}
    _write(user, "odd", _template("odd", toolsSettings=unknown))
    cfg = _cfg(qwe=KiroCrewAgentConfig(member_id="qwe", kiro_agent="odd"))
    persisted(cfg)
    second = copy.deepcopy(cfg)

    def stops(name, *_args, **_kwargs):
        # The second gateway cannot start its own pass while this one runs.
        with platform_compat.open_lock_file(mates.parent / "moves.lock") as fd:
            with pytest.raises(OSError), platform_compat.file_lock(fd, wait=False):
                pass
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as full:
        full.setattr(migration, "_record_done", stops)
        assert migrate_existing_crewmates(cfg).migrated == ["qwe"]
    limits = migration._read_ledger()[HELD_KEY]["qwe"]
    with monkeypatch.context() as lost:
        _fail_repoint(lost)
        report = migrate_existing_crewmates(second)

    assert report.migrated == [] and report.repoint_failed == {}
    ledger = migration._read_ledger()
    assert ledger[HELD_KEY]["qwe"] == limits and "qwe" in ledger["unfinished"]


#: A gateway that stops in the middle of moving a Bot, with the lock of the moves held and the
#: Bot's limits recorded, and says so with a file, until its parent writes a line.
_MOVING_GATEWAY = """
import pathlib
import sys
from kiro_crew import mate_config_migration as migration
from kiro_crew.config.loader import KiroCrewConfig
repoint = migration._repoint
def paused(name, **kwargs):
    pathlib.Path("moving").touch()
    sys.stdin.readline()
    repoint(name, **kwargs)
migration._repoint = paused
print(migration.migrate_existing_crewmates(KiroCrewConfig.load()).migrated, flush=True)
"""


def _moved_by_an_earlier_release(user, mates, **ids):
    """Each Bot of *ids* on its own file, without the limits of the agent ``odd`` it ran on."""
    limits = {"execute_bash": {"fallbackAction": "deny"}}
    deny = {"rules": [{"capability": "shell", "effect": "deny", "match": ["rm *"]}]}
    _write(user, "odd", _template("odd", toolsSettings=limits, permissions=deny))
    for name in ids:
        _write(mates, name, {"name": name})
    threads = {n: {"from": "odd", "member_id": i, "done": True} for n, i in ids.items()}
    ledger = {"migrated": sorted(ids), "migrated_ids": ids, "threads": threads}
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")


#: What the repair gives such a Bot back: the rules in its file, and the limits held for a person.
_REPAIRED_RULES = [
    {"capability": "shell", "effect": "ask"},
    {"capability": "shell", "effect": "deny", "match": ["rm *"]},
]
_REPAIRED_HOLD = [{"text": "its toolsSettings for execute_bash", "capability": "shell"}]


@pytest.mark.xdist_group("two_gateways")
@pytest.mark.parametrize("gives_up", [True, False], ids=["gives-up", "gets-the-lock"])
@pytest.mark.parametrize("homes", [1, 2], ids=["one-data-home", "two-data-homes"])
def test_a_gateway_that_waited_repairs_no_bot_whose_row_changed(
    homes, gives_up, tmp_path, monkeypatch
):
    """Two processes. This one read the config, then ``qwe`` was deleted and made again while
    the other gateway moves a Bot: the new ``qwe`` itself when both serve one data home, else a
    Bot of its own. Repaired by the old row, the new ``qwe`` would get the old one's limits in
    its file, or lose the hold its move recorded. ``ijk`` did not change and gets its limits back.
    """
    import contextlib
    import os
    import subprocess
    import sys

    from kiro_crew import mate_config_migration as migration
    from kiro_crew import platform_compat
    from kiro_crew.config import paths as paths_mod
    from kiro_crew.config.loader import KiroCrewConfig, update_config_locked
    from kiro_crew.mate_held_rules import HELD_KEY

    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "kiro"))
    user, mates = paths_mod.kiro_agents_dir(), paths_mod.mate_agents_dir()
    user.mkdir(parents=True)
    mates.mkdir(parents=True)
    _write(mates, "kirocrew-mate-worker", BASE)
    _moved_by_an_earlier_release(user, mates, ijk="ijk", qwe="qwe-old")

    def rows(**agents):
        def put(doc):
            table = doc.setdefault("agents", {})
            table.update({n: {"member_id": i, "kiro_agent": a} for n, (i, a) in agents.items()})
            return doc

        update_config_locked(mutate=put)

    rows(qwe=("qwe-old", "qwe"), ijk=("ijk", "ijk"))
    before = KiroCrewConfig.load()
    rows(qwe=("qwe-new", "odd" if homes == 1 else "qwe"))
    env = dict(os.environ)
    if homes == 2:
        env["KIROCREW_HOME"] = str(tmp_path / "other")
        (tmp_path / "other").mkdir()
        doc = {"agents": {"rst": {"member_id": "rst", "kiro_agent": "odd"}}}
        (tmp_path / "other" / "config.json").write_text(json.dumps(doc), encoding="utf-8")

    flock, took = platform_compat.flock_exclusive, []
    with (tmp_path / "other.log").open("w", encoding="utf-8") as log:
        other = subprocess.Popen(
            [sys.executable, "-c", _MOVING_GATEWAY],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=log,
            text=True,
            encoding="utf-8",
            cwd=tmp_path,
            env=env,
        )

        @contextlib.contextmanager
        def waits(fd):
            if not os.path.samestat(os.fstat(fd), os.stat(mates.parent / "moves.lock")):
                with flock(fd):
                    yield
                return
            if not gives_up:
                # Held by the other gateway, which ends its move only now that this one waits.
                with pytest.raises(OSError), platform_compat.file_lock(fd, wait=False):
                    pass
                other.stdin.write("\n")
                other.stdin.flush()
            # Held for as long as this one tries, so one try stands for a wait that ran out.
            with platform_compat.file_lock(fd, wait=not gives_up, timeout=default_timeout()):
                took.append(fd)
                yield

        try:
            moving = (tmp_path / "moving").exists
            wait_until(lambda: moving() or other.poll() is not None)
            assert moving(), (tmp_path / "other.log").read_text(encoding="utf-8")
            held, file = migration._read_ledger()[HELD_KEY], _file(mates, "qwe")
            with monkeypatch.context() as now:
                now.setattr(platform_compat, "flock_exclusive", waits)
                assert migrate_existing_crewmates(before).migrated == []
            assert bool(took) != gives_up
            out, _ = other.communicate("\n" if gives_up else None, timeout=default_timeout())
        finally:
            other.kill()
            other.wait()

    assert out == ("['qwe']\n" if homes == 1 else "['rst']\n")
    ledger = migration._read_ledger()
    assert _file(mates, "qwe") == file
    assert _file(mates, "ijk")["permissions"]["rules"] == _REPAIRED_RULES
    assert ledger[HELD_KEY].pop("ijk") == {"member_id": "ijk", "rules": _REPAIRED_HOLD}
    held.pop("ijk", None)  # with one data home the other gateway repaired it before its move
    assert ledger[HELD_KEY] == held and ("qwe" in held) == (homes == 1)
    # Only its own move records it as checked; a repair that skips it leaves it for a next start.
    assert ("qwe" in ledger["policy_checked"]) == (homes == 1)


@pytest.mark.parametrize("gets_lock", [True, False], ids=["gets-the-lock", "no-lock"])
@pytest.mark.parametrize("again", ["same", "changed", "unreadable", "overlay-unreadable"])
def test_the_repairs_go_by_the_settings_read_again(
    again, gets_lock, layout, persisted, monkeypatch
):
    """The same settings repair the Bot at once. A row that changed, or settings that cannot be
    read, leave its file, its held limits and its place in the queue, and the next start
    repairs it."""
    from kiro_crew import mate_config_migration as migration
    from kiro_crew import platform_compat
    from kiro_crew.mate_held_rules import HELD_KEY

    user, mates = layout
    _moved_by_an_earlier_release(user, mates, ijk="ijk")
    cfg = _cfg(ijk=KiroCrewAgentConfig(member_id="ijk", kiro_agent="ijk"))
    before = _cfg(ijk=KiroCrewAgentConfig(member_id="ijk", kiro_agent="ijk"))
    persisted(cfg)
    ledger_file = mates.parent / "migrated.json"
    was = (_file(mates, "ijk"), ledger_file.read_bytes())
    opened = platform_compat.open_lock_file

    def refused(path, **kwargs):
        if path.name == "moves.lock":
            raise PermissionError(13, "Permission denied")
        return opened(path, **kwargs)

    def unreadable():
        raise OSError(5, "Input/output error")

    with monkeypatch.context() as first:
        if not gets_lock:
            first.setattr(platform_compat, "open_lock_file", refused)
        if again == "changed":
            first.setattr(cfg.agents["ijk"], "member_id", "ijk-new")
        elif again == "overlay-unreadable":
            first.setattr(cfg, "_overlay_unreadable", True)
        elif again == "unreadable":
            first.setattr(migration.KiroCrewConfig, "load", staticmethod(unreadable))
        migrate_existing_crewmates(before)
        if again != "same":
            assert (_file(mates, "ijk"), ledger_file.read_bytes()) == was
            first.undo()
            migrate_existing_crewmates(cfg)

    assert _file(mates, "ijk")["permissions"]["rules"] == _REPAIRED_RULES
    held = migration._read_ledger()[HELD_KEY]
    assert held == {"ijk": {"member_id": "ijk", "rules": _REPAIRED_HOLD}}


def test_a_wide_hold_of_a_bot_whose_row_changed_is_not_narrowed(layout, persisted):
    """The third repair reads only the ledger, so it is told which Bots to leave: a wide hold
    still asks for every call until a start whose row is unchanged narrows it."""
    from kiro_crew import mate_config_migration as migration
    from kiro_crew.mate_held_rules import ANY, HELD_KEY
    from kiro_crew.mate_policy_repair import mark_checked

    user, mates = layout
    _moved_by_an_earlier_release(user, mates, ijk="ijk")
    hooks = {"preToolUse": [{"command": "guard", "matcher": "use_aws"}]}
    _write(user, "odd", _template("odd", hooks=hooks))
    mark_checked("ijk")
    ledger = migration._read_ledger()
    wide = {"text": "its preToolUse hook on use_aws", "capability": ANY}
    ledger[HELD_KEY] = {"ijk": {"member_id": "ijk", "rules": [wide]}}
    migration._write_ledger(ledger)
    cfg = _cfg(ijk=KiroCrewAgentConfig(member_id="ijk", kiro_agent="ijk"))
    persisted(cfg)

    migrate_existing_crewmates(_cfg(ijk=KiroCrewAgentConfig(member_id="ijk", kiro_agent="odd")))
    assert migration._read_ledger() == ledger

    migrate_existing_crewmates(cfg)
    held = migration._read_ledger()[HELD_KEY]["ijk"]["rules"]
    assert held == [{**wide, "capability": "tool:use_aws"}]


def test_a_write_fallback_deny_moves_into_the_file_and_nothing_is_held(layout, persisted):
    """The worker applies the write tool's ``fallbackAction: "deny"`` exactly, so it
    is written like any other limit it keeps, not held for a person."""
    from kiro_crew.mate_held_rules import HELD_KEY

    user, mates = layout
    write = {"write": {"allowedPaths": ["team/**"], "fallbackAction": "deny"}}
    _write(user, "scribe", _template("scribe", toolsSettings=write))
    cfg = _cfg(scr=KiroCrewAgentConfig(member_id="scr", kiro_agent="scribe"))
    persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == ["scr"]
    assert _file(mates, "scr").get("toolsSettings") == write
    ledger_path = mates.parent / "migrated.json"
    ledger = json.loads(ledger_path.read_text(encoding="utf-8")) if ledger_path.exists() else {}
    assert "scr" not in ledger.get(HELD_KEY, {})


def test_a_restriction_on_a_backend_that_cannot_apply_it_is_held_not_written(
    layout, persisted, monkeypatch
):
    """Only KAS applies a Bot file's restrictions; elsewhere nothing is written and all are held."""
    from kiro_crew.mate_held_rules import HELD_KEY

    user, mates = layout
    deny = {"rules": [{"capability": "shell", "effect": "deny"}]}
    _write(user, "careful", _template("careful", permissions=deny))
    cfg = _cfg(ijk=KiroCrewAgentConfig(member_id="ijk", kiro_agent="careful"))
    persisted(cfg)
    monkeypatch.setattr(mate_worker, "crewmate_worker_backend", lambda c, n=None: "kiro-cli")

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == ["ijk"]
    assert "permissions" not in _file(mates, "ijk")
    ledger = json.loads((mates.parent / "migrated.json").read_text(encoding="utf-8"))
    assert ledger[HELD_KEY]["ijk"]["rules"][0]["capability"] == "shell"


def _fail_write(monkeypatch):
    from kiro_crew.mate_config import MateConfigError

    def refuse(name, spec):
        raise MateConfigError("disk full")

    monkeypatch.setattr("kiro_crew.mate_config_migration._write_file", refuse)


def _fail_read_back_check(monkeypatch):
    import kiro_crew.mate_config_migration as migration

    real, calls = migration._loosening_besides_restrictions, []

    def second_says_looser(diff):
        calls.append(diff)
        return "it would gain a tool" if len(calls) == 2 else real(diff)

    monkeypatch.setattr(migration, "_loosening_besides_restrictions", second_says_looser)


def _fail_repoint(monkeypatch):
    from kiro_crew.memory_stores import MemberFieldConflict

    def switched(c, name, **kw):
        raise MemberFieldConflict("kiro_agent")

    monkeypatch.setattr("kiro_crew.memory_stores.persist_member_config", switched)


@pytest.mark.parametrize(
    "prompt, fail",
    [
        ("", _fail_write),
        ("", _fail_read_back_check),
        ("", _fail_repoint),
        ("file://missing-prompt.md", _fail_write),
        ("file://missing-prompt.md", _fail_repoint),
    ],
    ids=["write", "read-back", "repoint", "default-template-write", "default-template-repoint"],
)
def test_a_bot_that_stays_on_its_old_agent_keeps_no_held_limit(
    layout, persisted, monkeypatch, prompt, fail
):
    """Its old agent still enforces its own limits, so a hold recorded for the move
    it did not make would only make its calls ask a person, with no notice saying why."""
    from kiro_crew.mate_held_rules import HELD_KEY

    user, mates = layout
    _write(user, "kirocrew", _template("kirocrew"))
    deny = {"rules": [{"capability": "shell", "effect": "deny"}]}
    extra = {"prompt": prompt} if prompt else {}
    _write(user, "careful", _template("careful", permissions=deny, **extra))
    cfg = _cfg(ijk=KiroCrewAgentConfig(member_id="ijk", kiro_agent="careful"))
    persisted(cfg)
    monkeypatch.setattr(mate_worker, "crewmate_worker_backend", lambda c, n=None: "kiro-cli")
    fail(monkeypatch)

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == []
    ledger_path = mates.parent / "migrated.json"
    ledger = json.loads(ledger_path.read_text(encoding="utf-8")) if ledger_path.exists() else {}
    assert "ijk" not in ledger.get(HELD_KEY, {})


def test_a_bot_whose_hook_names_cannot_be_recorded_keeps_no_held_limit(
    layout, persisted, monkeypatch
):
    """The hold is written before the names, so a names write that fails after it
    leaves the Bot on its old agent with the hold that landed undone too."""
    from kiro_crew import mate_restriction_carry
    from kiro_crew.mate_held_rules import HELD_KEY

    user, mates = layout
    named = {
        "trigger": "preToolUse",
        "matcher": "*",
        "action": {"type": "command", "command": "guard"},
        "name": "guard",
    }
    unknown = {"execute_bash": {"fallbackAction": "deny"}}
    _write(user, "careful", _template("careful", hooks=[named], toolsSettings=unknown))
    cfg = _cfg(ijk=KiroCrewAgentConfig(member_id="ijk", kiro_agent="careful"))
    persisted(cfg)
    real = mate_restriction_carry.record_names

    def disk_full(member_id, rows):
        if rows:
            raise OSError(28, "No space left on device")
        real(member_id, rows)

    monkeypatch.setattr(mate_restriction_carry, "record_names", disk_full)

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == [] and "ijk" in report.repoint_failed
    ledger = json.loads((mates.parent / "migrated.json").read_text(encoding="utf-8"))
    assert "ijk" not in ledger.get(HELD_KEY, {})


def test_a_bot_another_gateway_keeps_under_the_same_name_keeps_its_hold(
    layout, persisted, monkeypatch
):
    """Two gateways with their own data homes share this Kiro home. The other one
    moved its Bot ``ijk`` and holds its limits; this one's ``ijk`` cannot take that
    file, so it stays and the other Bot's hold is left exactly as it was."""
    from kiro_crew.mate_held_rules import HELD_KEY

    user, mates = layout
    deny = {"rules": [{"capability": "shell", "effect": "deny"}]}
    _write(user, "careful", _template("careful", permissions=deny))
    _write(mates, "ijk", {"name": "ijk", "mcpServers": {}, "tools": [], "allowedTools": []})
    (mates.parent / "owners.json").write_text(json.dumps({"ijk": "/other/data/home"}))
    theirs = {"member_id": "theirs", "rules": [{"text": "deny shell", "capability": "shell"}]}
    (mates.parent / "migrated.json").write_text(json.dumps({HELD_KEY: {"ijk": theirs}}))
    cfg = _cfg(ijk=KiroCrewAgentConfig(member_id="ours", kiro_agent="careful"))
    persisted(cfg)
    monkeypatch.setattr(mate_worker, "crewmate_worker_backend", lambda c, n=None: "kiro-cli")

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == [] and "ijk" in report.copy_failed
    ledger = json.loads((mates.parent / "migrated.json").read_text(encoding="utf-8"))
    assert ledger[HELD_KEY]["ijk"] == theirs


@pytest.mark.parametrize(("backend", "says_reads_run"), [("", True), ("claude", False)])
def test_a_held_read_limit_on_kiro_cli_says_its_folder_reads_still_run(
    layout, persisted, monkeypatch, backend, says_reads_run
):
    """Kiro CLI reads inside the worker's own folder with no permission request, as
    for any Kiro CLI agent, so the notice must not claim those reads ask first."""
    from kiro_crew.mate_upgrade_notice import claim_policy_notice
    from kiro_crew.members import member_slug

    user, _mates = layout
    deny = {"rules": [{"capability": "fs_read", "effect": "deny"}]}
    _write(user, "careful", _template("careful", permissions=deny))
    cfg = _cfg(ijk=KiroCrewAgentConfig(member_id="ijk", kiro_agent="careful"))
    persisted(cfg)
    monkeypatch.setattr(mate_worker, "crewmate_worker_backend", lambda c, n=None: backend)

    assert migrate_existing_crewmates(cfg).migrated == ["ijk"]

    prompt, held = claim_policy_notice(member_slug("ijk"), "ijk")
    assert held is True and "asks you" in prompt
    assert ("inside its own folder without asking" in prompt) is says_reads_run
