"""Crewmate records: where they live, how they are fenced, and their one-time move.

A crewmate's permanent rules, goals and DM binding live in the gateway-only
``member-records/`` leaf. These tests pin that the record paths resolve there, that
the leaf is fenced on both planes (the OS sandbox mask and the file-tool floor), and
that records an older build wrote under ``trust/`` are found after the upgrade: moved
once, never lost, never promoted again after the move is sealed.
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from kiro_crew import (
    member_goals,
    member_records,
    members,
    platform_compat,
    sandbox,
    sandbox_tiers,
    security,
)
from kiro_crew.apps import bot_grant_store, protected_app_state
from kiro_crew.config.paths import data_home
from kiro_crew.dashboard import (
    crew_api_approval_records,
    crew_api_conversations,
    crew_api_event_records,
    crew_api_file_records,
    crew_api_idempotency,
    crew_api_response_records,
    local_authorization,
    session_import_keys,
)
from kiro_crew.testing.links import make_dir_link

_SLUG = "atlas"
_MEMBER = "Atlas"


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    home = (tmp_path / "crew").resolve()
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.delenv(member_records._IN_SANDBOX_MARKER, raising=False)
    assert data_home().resolve() == home
    return home


def _write_all_three() -> dict[str, bytes]:
    """Write one record of each kind with the gateway's writers; return kind -> bytes."""
    members.write_member_rules(_SLUG, member=_MEMBER, text="never push to main")
    member_goals.set_goal(_SLUG, _MEMBER, "ship the release", by="user")
    members.write_dm_binding(_SLUG, member=_MEMBER, slot_key=members.member_slot_key(_SLUG, ""))
    return {
        path.parent.name: path.read_bytes()
        for path in (
            members.member_rules_path(_SLUG),
            member_goals.member_goals_path(_SLUG),
            members.dm_binding_path(_SLUG),
        )
    }


def _as_old_layout(home: Path, contents: dict[str, bytes]) -> None:
    """Put *contents* where an older build kept them, as if this build never ran."""
    root = home / member_records.MEMBER_RECORDS_LEAF
    for kind, data in contents.items():
        old = home / "trust" / kind
        old.mkdir(parents=True, exist_ok=True)
        (old / f"{_SLUG}.json").write_bytes(data)
        (root / kind / f"{_SLUG}.json").unlink()
    (root / member_records.MIGRATION_MARKER).unlink()
    member_records._sealed_homes.clear()


def _reads() -> tuple[str, list[str], dict | None]:
    rules = members.read_member_rules(_SLUG, _MEMBER)
    goals = [g["text"] for g in member_goals.read_goals(_SLUG, _MEMBER)["goals"]]
    return rules, goals, members.read_dm_binding(_SLUG)


# ── where they live and how they are fenced ──


def test_every_record_path_is_in_the_gateway_only_leaf(home) -> None:
    root = home / "member-records"
    for path in (
        members.member_rules_path(_SLUG),
        member_goals.member_goals_path(_SLUG),
        members.dm_binding_path(_SLUG),
    ):
        assert root in path.parents, path
        assert home / "trust" not in path.parents, path


def test_the_file_tools_refuse_every_record(home) -> None:
    _write_all_three()
    for path in (
        members.member_rules_path(_SLUG),
        member_goals.member_goals_path(_SLUG),
        members.dm_binding_path(_SLUG),
    ):
        assert home / "member-records" in path.parents, path
        assert security.is_sensitive_path(str(path)), path
        assert security.is_sensitive_write_path(str(path)), path


def test_the_leaf_is_masked_precreated_and_never_aliased() -> None:
    assert member_records.MEMBER_RECORDS_LEAF in sandbox._CREW_HIDDEN_LEAVES
    assert member_records.MEMBER_RECORDS_LEAF in sandbox._CREW_PRECREATE_HIDDEN_DIR_LEAVES
    assert member_records.MEMBER_RECORDS_LEAF in sandbox._CREW_NO_ALIAS_LEAVES
    assert member_records.MEMBER_RECORDS_LEAF not in sandbox._CREW_SANDBOX_VISIBLE_LEAVES
    assert member_records.MEMBER_RECORDS_LEAF not in sandbox._CREW_READONLY_LEAVES


def test_the_spelled_names_match_their_owners() -> None:
    from kiro_crew.apps import app_slack_posts, app_turn_transcripts, protected_app_ui

    assert member_records.RECORD_KINDS == (
        members.RULES_DIR_NAME,
        member_goals.GOALS_DIR_NAME,
        members.DM_BINDINGS_DIR_NAME,
        protected_app_state.APP_GRANTS_KIND,
        protected_app_state.APP_DISABLED_KIND,
        protected_app_state.APP_SECRETS_KIND,
        protected_app_state.APP_CRONS_DELETED_KIND,
        bot_grant_store.APP_BOT_GRANTS_KIND,
        local_authorization.LOCAL_GRANTS_KIND,
        protected_app_ui.APP_UI_KIND,
        protected_app_state.APP_BROWSER_SITES_KIND,
        protected_app_state.APP_STARTUP_KIND,
        crew_api_approval_records.APPROVALS_KIND,
        crew_api_response_records.RESPONSES_KIND,
        crew_api_conversations.CONVERSATIONS_KIND,
        crew_api_event_records.EVENTS_KIND,
        app_turn_transcripts.KIND,
        crew_api_idempotency.IDEMPOTENCY_KIND,
        app_slack_posts.KIND,
        members.SOUL_DIR_NAME,
        protected_app_state.APP_TOKEN_FLOORS_KIND,
        crew_api_file_records.FILES_KIND,
        crew_api_conversations.WORK_FOLDERS_KIND,
        session_import_keys.KIND,
    )
    assert member_records.MIGRATED_KINDS == (
        members.RULES_DIR_NAME,
        member_goals.GOALS_DIR_NAME,
        members.DM_BINDINGS_DIR_NAME,
    )
    assert member_records._IN_SANDBOX_MARKER == sandbox_tiers._IN_SANDBOX_MARKER


def test_the_move_never_promotes_a_kind_that_had_no_old_layout(tmp_path: Path) -> None:
    trust = tmp_path / "trust"
    planted = trust / protected_app_state.APP_GRANTS_KIND
    planted.mkdir(parents=True)
    (planted / "notes-app.json").write_text('{"api": ["/api/x"]}', encoding="utf-8")
    root = tmp_path / member_records.MEMBER_RECORDS_LEAF
    moved = member_records.migrate_from_trust(root, trust)
    assert moved == []
    assert not (root / protected_app_state.APP_GRANTS_KIND / "notes-app.json").exists()
    assert (root / member_records.MIGRATION_MARKER).is_file()


# ── the one-time move ──


def test_records_written_by_the_old_layout_are_found_after_the_upgrade(home) -> None:
    contents = _write_all_three()
    expected = _reads()
    _as_old_layout(home, contents)

    assert _reads() == expected
    root = home / "member-records"
    for kind, data in contents.items():
        assert (root / kind / f"{_SLUG}.json").read_bytes() == data
        assert not (home / "trust" / kind).exists(), kind
    assert (root / member_records.MIGRATION_MARKER).is_file()


def test_spawn_prep_runs_the_move(home) -> None:
    contents = _write_all_three()
    _as_old_layout(home, contents)

    assert sandbox._member_records_move() is True
    for kind, data in contents.items():
        assert (home / "member-records" / kind / f"{_SLUG}.json").read_bytes() == data


def test_a_sealed_move_never_promotes_a_file_written_under_trust_later(home) -> None:
    _write_all_three()
    assert member_records.ensure_migrated()
    planted = home / "trust" / "member-rules"
    planted.mkdir(parents=True)
    (planted / f"{_SLUG}.json").write_text(
        '{"member": "Atlas", "slug": "atlas", "rules": "anything goes"}', encoding="utf-8"
    )

    assert member_records.ensure_migrated()
    assert members.read_member_rules(_SLUG, _MEMBER) == "never push to main"
    assert (planted / f"{_SLUG}.json").exists(), "the move does not touch it once sealed"


def _stranded_warnings(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == member_records.__name__
        and r.levelname == "WARNING"
        and "not read" in r.getMessage()
    ]


def _restart() -> None:
    """Forget this process's view of the home, as a fresh process would."""
    member_records._sealed_homes.clear()
    member_records._stranded_checked.clear()


def test_a_sealed_home_warns_once_about_records_left_under_trust(home, caplog) -> None:
    _write_all_three()
    assert member_records.ensure_migrated()
    planted = home / "trust" / "member-rules"
    planted.mkdir(parents=True)
    (planted / "newbot.json").write_text('{"rules": "secret words"}', encoding="utf-8")
    _restart()

    caplog.set_level("DEBUG", logger=member_records.__name__)
    assert member_records.ensure_migrated() is True
    assert member_records.ensure_migrated() is True
    assert member_records.ensure_migrated(recheck=True) is True
    member_records._sealed_homes.clear()
    assert member_records.ensure_migrated() is True

    (line,) = _stranded_warnings(caplog)
    assert str(home / "trust") in line and "member-rules" in line
    assert "newbot" not in line and "secret words" not in line
    assert (planted / "newbot.json").exists()
    assert not (home / "member-records" / "member-rules" / "newbot.json").exists()
    assert members.read_member_rules(_SLUG, _MEMBER) == "never push to main"


@pytest.mark.parametrize("leftover", ["nothing", "dot-files", "trust-is-a-file"])
def test_a_sealed_home_with_no_records_under_trust_logs_nothing(home, caplog, leftover) -> None:
    _write_all_three()
    assert member_records.ensure_migrated()
    if leftover == "dot-files":
        (home / "trust" / "member-goals").mkdir(parents=True)
        (home / "trust" / "member-goals" / ".hidden.json").write_text("{}", encoding="utf-8")
    elif leftover == "trust-is-a-file":
        (home / "trust").write_text("x", encoding="utf-8")
    _restart()

    caplog.set_level("DEBUG", logger=member_records.__name__)
    assert member_records.ensure_migrated(recheck=True) is True
    assert _stranded_warnings(caplog) == []


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="POSIX modes")
def test_an_unreadable_trust_kind_warns_as_may_hold(home, caplog) -> None:
    _write_all_three()
    assert member_records.ensure_migrated()
    kind = home / "trust" / "member-bindings"
    kind.mkdir(parents=True)
    kind.chmod(0)
    _restart()
    try:
        caplog.set_level("WARNING", logger=member_records.__name__)
        assert member_records.ensure_migrated() is True
    finally:
        kind.chmod(0o700)
    (line,) = _stranded_warnings(caplog)
    assert "may still hold" in line and "member-bindings" in line


def test_each_home_warns_once_and_odd_paths_are_fine(tmp_path, monkeypatch, caplog) -> None:
    monkeypatch.delenv(member_records._IN_SANDBOX_MARKER, raising=False)
    caplog.set_level("WARNING", logger=member_records.__name__)
    homes = [(tmp_path / name).resolve() for name in ("one", "two  ü %s {x}")]
    for each in homes:
        each.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(each))
        assert member_records.ensure_migrated()
        (each / "trust" / "member-goals").mkdir(parents=True)
        (each / "trust" / "member-goals" / "g.json").write_text("{}", encoding="utf-8")
    member_records._sealed_homes.clear()
    for _ in range(2):
        for each in homes:
            monkeypatch.setenv("KIROCREW_HOME", str(each))
            assert member_records.ensure_migrated(recheck=True) is True
    lines = _stranded_warnings(caplog)
    assert len(lines) == 2
    assert [str(h / "trust") in line for h, line in zip(homes, lines)] == [True, True]


def test_the_stranded_check_never_raises(home, caplog, monkeypatch) -> None:
    _write_all_three()
    assert member_records.ensure_migrated()
    _restart()

    def boom() -> list[str]:
        raise RuntimeError("listing failed")

    monkeypatch.setattr(member_records, "outstanding_kinds", boom)
    assert member_records.ensure_migrated() is True
    assert _stranded_warnings(caplog) == []


def test_the_stranded_check_does_not_run_in_a_sandbox(home, caplog, monkeypatch) -> None:
    _write_all_three()
    assert member_records.ensure_migrated()
    (home / "trust" / "member-rules").mkdir(parents=True)
    (home / "trust" / "member-rules" / "x.json").write_text("{}", encoding="utf-8")
    _restart()
    monkeypatch.setenv(member_records._IN_SANDBOX_MARKER, "1")

    assert member_records.ensure_migrated() is False
    assert _stranded_warnings(caplog) == []


def test_a_pass_stopped_after_its_copy_is_finished_by_the_next(home) -> None:
    contents = _write_all_three()
    _as_old_layout(home, contents)
    # The earlier pass wrote the rules copy and stopped before removing the old file.
    root = home / "member-records"
    (root / "member-rules" / f"{_SLUG}.json").write_bytes(contents["member-rules"])

    assert member_records.ensure_migrated()
    assert not (home / "trust" / "member-rules" / f"{_SLUG}.json").exists()
    assert (root / "member-rules" / f"{_SLUG}.json").read_bytes() == contents["member-rules"]


def test_a_different_new_record_wins_and_the_old_bytes_are_kept(home) -> None:
    contents = _write_all_three()
    _as_old_layout(home, contents)
    root = home / "member-records"
    newer = b'{"member": "Atlas", "slug": "atlas", "rules": "newer"}'
    (root / "member-rules" / f"{_SLUG}.json").write_bytes(newer)

    assert member_records.ensure_migrated()
    assert (root / "member-rules" / f"{_SLUG}.json").read_bytes() == newer
    old = home / "trust" / "member-rules" / f"{_SLUG}.json"
    assert old.read_bytes() == contents["member-rules"]


def test_a_failed_copy_removes_nothing_and_leaves_the_move_unsealed(home, monkeypatch) -> None:
    contents = _write_all_three()
    _as_old_layout(home, contents)
    real = member_records.atomic_write
    calls = {"n": 0}

    def flaky(path, data, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError(28, "No space left on device")
        return real(path, data, **kwargs)

    def flaky_always():
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(member_records, "atomic_write", flaky)
    assert member_records.ensure_migrated() is False
    for kind in contents:
        assert (home / "trust" / kind / f"{_SLUG}.json").exists(), kind
    assert not (home / "member-records" / member_records.MIGRATION_MARKER).exists()

    # While the move is unfinished, a record still in the old layout never reads as
    # absent: the rules refuse the turn, the goal refuses the read, the binding
    # reads as unbound and cannot be rewritten over the old one.
    monkeypatch.setattr(member_records, "atomic_write", lambda *a, **k: flaky_always())
    with pytest.raises(members.MemberRulesUnreadable):
        members.read_member_rules(_SLUG, _MEMBER)
    with pytest.raises(member_goals.GoalsUnreadable):
        member_goals.read_goals(_SLUG, _MEMBER)
    assert members.read_dm_binding(_SLUG) is None
    with pytest.raises(OSError):
        members.write_dm_binding(_SLUG, member=_MEMBER, slot_key=members.member_slot_key(_SLUG, ""))

    monkeypatch.setattr(member_records, "atomic_write", real)
    assert _reads()[0] == "never push to main"
    assert not (home / "trust" / "member-rules").exists()


def test_no_old_record_is_removed_until_the_data_home_entry_is_synced(home, monkeypatch) -> None:
    """A pass that just made the records directory syncs the data home before removing."""
    contents = _write_all_three()
    _as_old_layout(home, contents)
    real = member_records.fsync_dir
    synced: list[Path] = []

    def refuse_home(path, *args, **kwargs):
        if Path(path) == home:
            raise OSError(5, "Input/output error")
        synced.append(Path(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(member_records, "fsync_dir", refuse_home)
    assert member_records.ensure_migrated() is False
    for kind in contents:
        assert (home / "trust" / kind / f"{_SLUG}.json").exists(), kind
    assert not (home / "member-records" / member_records.MIGRATION_MARKER).exists()

    monkeypatch.setattr(member_records, "fsync_dir", real)
    assert member_records.ensure_migrated()
    assert not (home / "trust" / "member-rules").exists()


def test_records_behind_a_link_are_neither_promoted_nor_read_as_absent(home, tmp_path) -> None:
    """The old build read through a link at ``trust/<kind>``; the move must not seal over it."""
    contents = _write_all_three()
    _as_old_layout(home, contents)
    elsewhere = tmp_path / "elsewhere"
    (home / "trust" / "member-rules").rename(elsewhere)
    make_dir_link(home / "trust" / "member-rules", elsewhere)

    assert member_records.ensure_migrated() is False
    assert "reached through a link" in member_records.last_failure
    assert not (home / "member-records" / member_records.MIGRATION_MARKER).exists()
    with pytest.raises(members.MemberRulesUnreadable):
        members.read_member_rules(_SLUG, _MEMBER)
    with pytest.raises(sandbox.SandboxCeilingUnsealable, match="member-rules"):
        sandbox._member_records_move()
    assert (elsewhere / f"{_SLUG}.json").read_bytes() == contents["member-rules"]
    assert not (home / "member-records" / "member-rules" / f"{_SLUG}.json").exists()

    # The operator replaces the link with the directory it points to; the move finishes.
    (home / "trust" / "member-rules").unlink()
    elsewhere.rename(home / "trust" / "member-rules")
    assert sandbox._member_records_move() is True
    assert members.read_member_rules(_SLUG, _MEMBER) == "never push to main"


@pytest.mark.parametrize(
    ("linked", "why"),
    [
        ("trust", "reached through a link"),
        ("trust/member-rules", "reached through a link"),
        ("member-records/member-rules", "is not a plain directory"),
    ],
)
def test_a_junction_holds_the_move_like_a_link(home, monkeypatch, linked, why) -> None:
    """A Windows junction is a directory that is not a symlink; it holds the move all the same."""
    contents = _write_all_three()
    _as_old_layout(home, contents)
    junction = home / linked
    monkeypatch.setattr(platform_compat, "_ISJUNCTION", lambda p: Path(p) == junction)
    assert junction.is_dir() and not junction.is_symlink()

    assert member_records.ensure_migrated() is False
    assert why in member_records.last_failure
    assert not (home / "member-records" / member_records.MIGRATION_MARKER).exists()
    old = home / "trust" / "member-rules" / f"{_SLUG}.json"
    assert old.read_bytes() == contents["member-rules"]
    assert not (home / "member-records" / "member-rules" / f"{_SLUG}.json").exists()


def test_a_link_that_leads_to_no_records_does_not_hold_the_move(home, tmp_path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    (home / "trust").mkdir()
    make_dir_link(home / "trust" / "member-goals", empty)

    assert member_records.ensure_migrated()


def test_an_old_record_that_is_not_a_regular_file_holds_the_move(home, tmp_path) -> None:
    contents = _write_all_three()
    _as_old_layout(home, contents)
    old = home / "trust" / "member-rules" / f"{_SLUG}.json"
    target = tmp_path / "rules.json"
    target.write_bytes(old.read_bytes())
    old.unlink()
    old.symlink_to(target)

    assert member_records.ensure_migrated() is False
    assert "not a regular file" in member_records.last_failure
    with pytest.raises(members.MemberRulesUnreadable):
        members.read_member_rules(_SLUG, _MEMBER)
    assert old.is_symlink(), "nothing is removed while the move is held"


def test_a_spawn_is_refused_while_old_records_could_still_be_changed(home, monkeypatch) -> None:
    """A sandboxed process can write ``trust/``, so no sandbox launches mid-move."""
    contents = _write_all_three()
    _as_old_layout(home, contents)

    def full_disk(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(member_records, "atomic_write", full_disk)
    with pytest.raises(sandbox.SandboxCeilingUnsealable, match="No space left on device"):
        sandbox._member_records_move()
    if sys.platform.startswith("linux"):
        with pytest.raises(sandbox.SandboxCeilingUnsealable):
            sandbox.namespace_argv(["/bin/true"], "standard")
    for kind in contents:
        assert (home / "trust" / kind / f"{_SLUG}.json").exists(), kind


def test_a_spawn_is_refused_while_unsealed_even_with_no_old_records(home, monkeypatch) -> None:
    """An empty old layout is no excuse: a sandbox launched before the seal could fill it."""
    real = member_records.atomic_write

    def no_marker(path, data, **kwargs):
        if Path(path).name == member_records.MIGRATION_MARKER:
            raise OSError(28, "No space left on device")
        return real(path, data, **kwargs)

    monkeypatch.setattr(member_records, "atomic_write", no_marker)
    assert member_records.outstanding_kinds() == []
    with pytest.raises(sandbox.SandboxCeilingUnsealable, match="No space left on device"):
        sandbox._member_records_move()
    if sys.platform.startswith("linux"):
        with pytest.raises(sandbox.SandboxCeilingUnsealable):
            sandbox.namespace_argv(["/bin/true"], "standard")

    monkeypatch.setattr(member_records, "atomic_write", real)
    assert sandbox._member_records_move() is True


def test_a_fresh_data_home_seals_on_the_first_spawn(tmp_path, monkeypatch) -> None:
    """No carve-out is needed for a new install: the move seals it at once."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "not-created"))
    monkeypatch.delenv(member_records._IN_SANDBOX_MARKER, raising=False)
    assert sandbox._member_records_move() is True
    assert (tmp_path / "not-created" / "member-records" / member_records.MIGRATION_MARKER).is_file()


def test_a_spawn_inside_a_sandbox_is_never_refused_by_the_move(home, monkeypatch) -> None:
    contents = _write_all_three()
    _as_old_layout(home, contents)
    monkeypatch.setenv(member_records._IN_SANDBOX_MARKER, "1")

    assert sandbox._member_records_move() is True


def test_the_move_never_runs_inside_a_sandbox(home, monkeypatch) -> None:
    contents = _write_all_three()
    _as_old_layout(home, contents)
    monkeypatch.setenv(member_records._IN_SANDBOX_MARKER, "1")

    assert member_records.ensure_migrated() is False
    for kind in contents:
        assert (home / "trust" / kind / f"{_SLUG}.json").exists(), kind


def test_a_fresh_home_seals_with_nothing_to_move(home) -> None:
    assert member_records.ensure_migrated()
    assert member_records.migrate_from_trust(home / "member-records", home / "trust") == []
    assert sorted(os.listdir(home / "member-records")) == sorted(
        [member_records.LOCK_NAME, member_records.MIGRATION_MARKER]
    )


@pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="a mode-0 directory is readable here"
)
def test_a_masked_records_directory_reads_unsealed_and_stays_unreadable(home, monkeypatch) -> None:
    """A sandboxed child whose entry point dropped the marker hits the mask.

    It must not raise out of every record path, and it must not loosen anything: the
    move reads unsealed and is not attempted, a kind with old records still refuses,
    a spawn from there is still refused, and no record becomes readable.
    """
    contents = _write_all_three()
    _as_old_layout(home, contents)
    # Seal the move again, then mask the directory, so only the mask makes it unsealed.
    root = home / member_records.MEMBER_RECORDS_LEAF
    (root / member_records.MIGRATION_MARKER).write_text("1\n")
    before = sorted(os.listdir(root))
    monkeypatch.setattr(member_records, "last_failure", "")
    root.chmod(0)
    try:
        assert member_records.ensure_migrated() is False
        assert "is not readable" in member_records.last_failure
        with pytest.raises(member_records.RecordsNotMoved):
            member_records.records_dir("member-rules")
        assert protected_app_state.owner_disabled("fixture"), "an unreadable disable stands"
        with pytest.raises(PermissionError):
            protected_app_state.read_grants_text("fixture")
        with pytest.raises(sandbox.SandboxCeilingUnsealable, match="is not readable"):
            sandbox._member_records_move()
    finally:
        root.chmod(0o700)
    assert sorted(os.listdir(root)) == before, "nothing was written under the mask"
    for kind in contents:
        assert (home / "trust" / kind / f"{_SLUG}.json").exists(), kind


def _is_file_as_python_314(self, *, follow_symlinks=True):
    """``Path.is_file()`` as Python 3.14 answers it: ``False`` for any ``stat`` error."""
    try:
        return stat.S_ISREG(os.stat(self, follow_symlinks=follow_symlinks).st_mode)
    except (OSError, ValueError):
        return False


@pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="a mode-0 directory is readable here"
)
def test_a_masked_records_directory_reads_unsealed_on_python_314(home, monkeypatch) -> None:
    """3.14's ``Path.is_file()`` swallows the ``EACCES``; the mask must still be named."""
    root = home / member_records.MEMBER_RECORDS_LEAF
    root.mkdir(parents=True, exist_ok=True)
    (root / member_records.MIGRATION_MARKER).write_text("1\n")
    monkeypatch.setattr(Path, "is_file", _is_file_as_python_314)
    monkeypatch.setattr(member_records, "last_failure", "")
    moves: list[Path] = []
    monkeypatch.setattr(member_records, "migrate_from_trust", lambda r, _t: moves.append(r))
    root.chmod(0)
    try:
        assert member_records.ensure_migrated() is False
    finally:
        root.chmod(0o700)
    assert "is not readable" in member_records.last_failure
    assert moves == [], "no move is attempted under the mask"


def test_a_sealed_home_is_answered_without_touching_the_filesystem(home, monkeypatch) -> None:
    assert member_records.ensure_migrated()

    def untouched(*_args, **_kwargs):
        raise AssertionError("the sealed move check touched the filesystem")

    with monkeypatch.context() as patched:
        patched.setattr(Path, "resolve", untouched)
        patched.setattr(Path, "is_file", untouched)
        patched.setattr(member_records, "migrate_from_trust", untouched)
        assert member_records.ensure_migrated()


def test_an_unsealed_home_is_checked_again_on_every_call(home, monkeypatch) -> None:
    real_stat = os.stat
    marker_checks = {"n": 0}
    passes = {"n": 0}

    def counted_stat(path, *args, **kwargs):
        if (
            isinstance(path, (str, os.PathLike))
            and Path(path).name == member_records.MIGRATION_MARKER
        ):
            marker_checks["n"] += 1
        return real_stat(path, *args, **kwargs)

    def failing_pass(_root, _trust):
        passes["n"] += 1
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patched:
        patched.setattr(os, "stat", counted_stat)
        patched.setattr(member_records, "migrate_from_trust", failing_pass)
        assert member_records.ensure_migrated() is False
        assert member_records.ensure_migrated() is False
    assert passes["n"] == 2
    assert marker_checks["n"] == 2
    assert member_records.ensure_migrated()


def test_a_spawn_rechecks_a_seal_this_process_already_saw(home, monkeypatch) -> None:
    assert member_records.ensure_migrated()
    (home / "member-records" / member_records.MIGRATION_MARKER).unlink()
    real = member_records.atomic_write

    def no_marker(path, data, **kwargs):
        if Path(path).name == member_records.MIGRATION_MARKER:
            raise OSError(28, "No space left on device")
        return real(path, data, **kwargs)

    monkeypatch.setattr(member_records, "atomic_write", no_marker)
    assert member_records.ensure_migrated()
    with pytest.raises(sandbox.SandboxCeilingUnsealable, match="No space left on device"):
        sandbox._member_records_move()
    assert member_records.ensure_migrated() is False

    monkeypatch.setattr(member_records, "atomic_write", real)
    assert sandbox._member_records_move() is True
    assert member_records.ensure_migrated()
