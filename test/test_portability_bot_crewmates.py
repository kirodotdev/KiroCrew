"""The crewmate file an instance import writes per imported Bot (spec kc-37418 R6).

The import writes only the minimal file, only for a safe imported name that runs
as its own agent, and only where nothing is at the path: an existing file, even
one that appears inside the owner-lock window, is left byte-for-byte unchanged.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import kiro_crew.agent as agent_mod
import kiro_crew.config.paths as paths_mod
from conftest import requires_symlinks
from kiro_crew import mate_config, platform_compat
from kiro_crew.portability_bot_crewmates import (
    crewmate_file_notices,
    crewmate_name_held,
    restore_crewmate_files,
    safe_crewmate_name,
)
from kiro_crew.portability_bot_types import (
    ImportedBot,
    crewmate_file_state,
    is_minimal_crewmate_file,
)


@pytest.fixture
def kiro(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A throwaway Kiro home with an empty user-level agents folder."""
    home = tmp_path / "kiro"
    (home / "agents").mkdir(parents=True)
    monkeypatch.setenv("KIRO_HOME", str(home))
    monkeypatch.setattr(paths_mod, "kiro_home", lambda: home)
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: home / "agents")
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    return home


def _bot(name: str, kiro_agent: str | None = None) -> ImportedBot:
    return ImportedBot(
        name=name,
        slug=name.lower(),
        member_id=name.lower(),
        memory_store=f"{name.lower()}-store",
        generation="1",
        slot_key=f"members:{name.lower()}",
        kiro_agent=name if kiro_agent is None else kiro_agent,
    )


def _tree(root: Path) -> dict[str, bytes | None]:
    return {
        p.relative_to(root).as_posix(): (p.read_bytes() if p.is_file() else None)
        for p in sorted(root.rglob("*"))
        if not p.name.endswith(".lock")
    }


def _only(outcomes):
    assert len(outcomes) == 1
    out = outcomes[0]
    assert out.part == "crewmate_file"
    return out.status, out.reason


def test_absent_file_is_written_as_the_minimal_file(kiro: Path) -> None:
    out = _only(restore_crewmate_files([_bot("ada")]))

    assert out == ("written", "")
    doc = json.loads(mate_config.mate_config_path("ada").read_text(encoding="utf-8"))
    assert is_minimal_crewmate_file(doc, "ada")
    assert mate_config.crewmate_file_on_record("ada")


def test_existing_file_is_kept_byte_for_byte(kiro: Path) -> None:
    path = mate_config.mate_config_path("ada")
    path.parent.mkdir(parents=True)
    original = b'{"name": "ada", "tools": ["fs_read"], "allowedTools": ["*"]}'
    path.write_bytes(original)

    assert _only(restore_crewmate_files([_bot("ada")])) == ("kept", "")
    assert path.read_bytes() == original
    # A kept file is not claimed for this instance.
    assert not mate_config._owners_path().exists()


@pytest.mark.parametrize(
    ("owned", "expected"),
    [
        (frozenset({"ada"}), ("kept", "")),
        (frozenset(), ("not_written", "held_by_other_bot")),
    ],
)
def test_existing_file_is_this_bots_only_when_it_was_here(
    kiro: Path, owned: frozenset[str], expected: tuple[str, str]
) -> None:
    path = mate_config.mate_config_path("ada")
    path.parent.mkdir(parents=True)
    original = b'{"name": "ada", "tools": ["fs_read"]}'
    path.write_bytes(original)

    assert _only(restore_crewmate_files([_bot("ada")], owned_names=owned)) == expected
    assert path.read_bytes() == original


def _on_record_with_grants(name: str) -> Path:
    """A crewmate file this data home wrote for *name*, with an ability added since."""
    spec = {**mate_config.minimal_mate_spec(name), "allowedTools": ["*"]}
    path = mate_config.write_mate_spec(name, spec, only_if_absent=True)
    assert path is not None and mate_config.crewmate_file_on_record(name)
    return path


@pytest.mark.parametrize(
    ("fresh_home", "expected"),
    [
        # A fresh data home at the same path finds the file this instance wrote (A20).
        (True, ("kept", "")),
        # This data home wrote it, for an earlier Bot of that name that is gone (A24).
        (False, ("not_written", "held_by_other_bot")),
    ],
)
def test_a_file_on_record_with_grants_is_own_only_in_a_fresh_data_home(
    kiro: Path, fresh_home: bool, expected: tuple[str, str]
) -> None:
    path = _on_record_with_grants("ada")
    before = path.read_bytes()

    outcome = restore_crewmate_files([_bot("ada")], owned_names=frozenset(), fresh_home=fresh_home)

    assert _only(outcome) == expected
    assert path.read_bytes() == before


@pytest.mark.parametrize("on_record", [True, False])
def test_an_exactly_minimal_file_is_kept_whoever_wrote_it(kiro: Path, on_record: bool) -> None:
    path = mate_config.mate_config_path("ada")
    if on_record:
        assert mate_config.write_mate_config("ada", only_if_absent=True) is not None
    else:
        path.parent.mkdir(parents=True)
        path.write_text(
            mate_config.mate_spec_text(mate_config.minimal_mate_spec("ada")), encoding="utf-8"
        )
    assert mate_config.crewmate_file_on_record("ada") is on_record

    outcome = restore_crewmate_files([_bot("ada")], owned_names=frozenset())

    assert _only(outcome) == ("kept", "")


def test_the_minimal_document_in_other_whitespace_is_still_minimal(kiro: Path) -> None:
    # Equal as parsed JSON: the same document, written without indentation.
    path = mate_config.mate_config_path("ada")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(mate_config.minimal_mate_spec("ada")), encoding="utf-8")

    assert crewmate_name_held("ada") == ""
    assert _only(restore_crewmate_files([_bot("ada")], owned_names=frozenset())) == ("kept", "")


def test_a_bom_saved_minimal_crewmate_file_is_still_minimal(kiro: Path) -> None:
    # Saved with a UTF-8 byte-order mark: the agent spec reader drops one, so the file is live as it is.
    path = mate_config.mate_config_path("ada")
    path.parent.mkdir(parents=True)
    minimal = mate_config.minimal_mate_spec("ada")
    bom = b"\xef\xbb\xbf"
    path.write_bytes(bom + json.dumps(minimal).encode("utf-8"))

    assert crewmate_file_state("ada") == "minimal"
    assert crewmate_name_held("ada") == ""

    path.write_bytes(bom + json.dumps({**minimal, "tools": ["fs_read"]}).encode("utf-8"))

    assert crewmate_file_state("ada") == "customised"


def test_a_sharing_violation_on_the_crewmate_open_is_retried(
    kiro: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Windows refuses an open of a file another process holds; the agent spec reader tries again.
    path = mate_config.mate_config_path("ada")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(mate_config.minimal_mate_spec("ada")), encoding="utf-8")
    real_open = platform_compat.open_file_no_reparse
    opens: list[str] = []

    def held_once(target, **kwargs):
        if Path(target).name == path.name:
            opens.append(str(target))
            if len(opens) == 1:
                raise PermissionError(13, "being used by another process", str(target))
        return real_open(target, **kwargs)

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr("kiro_crew.atomic_write._REPLACE_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(platform_compat, "open_file_no_reparse", held_once)

    assert crewmate_file_state("ada") == "minimal"
    assert len(opens) == 2


def _foreign_file(name: str, body: bytes) -> Path:
    """A crewmate file the owner record gives another data home."""
    path = mate_config.mate_config_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    mate_config._owners_path().write_text(
        json.dumps({name: "/elsewhere/other-crew-home"}), encoding="utf-8"
    )
    return path


@pytest.mark.parametrize("owned", [None, frozenset({"ada"}), frozenset()])
@pytest.mark.parametrize("fresh_home", [True, False])
def test_a_file_another_data_home_owns_is_never_own_or_free(
    kiro: Path, owned: frozenset[str] | None, fresh_home: bool
) -> None:
    minimal = mate_config.mate_spec_text(mate_config.minimal_mate_spec("ada")).encode()
    path = _foreign_file("ada", minimal)

    assert crewmate_name_held("ada", fresh_home=fresh_home) == "foreign_owner"
    outcome = restore_crewmate_files([_bot("ada")], owned_names=owned, fresh_home=fresh_home)
    assert _only(outcome) == ("not_written", "foreign_owner")
    assert path.read_bytes() == minimal


@requires_symlinks
def test_a_link_another_data_home_owns_is_foreign_too(kiro: Path) -> None:
    path = mate_config.mate_config_path("ada")
    path.parent.mkdir(parents=True)
    # Dangling, beside the file, so the name still resolves inside the crewmate folder.
    path.symlink_to(path.parent / "missing.json")
    mate_config._owners_path().write_text(
        json.dumps({"ada": "/elsewhere/other-crew-home"}), encoding="utf-8"
    )

    assert crewmate_name_held("ada") == "foreign_owner"
    assert _only(restore_crewmate_files([_bot("ada")])) == ("not_written", "foreign_owner")
    assert path.is_symlink()


def test_an_unreadable_owner_record_makes_an_existing_file_held(kiro: Path) -> None:
    path = mate_config.mate_config_path("ada")
    path.parent.mkdir(parents=True)
    path.write_text(
        mate_config.mate_spec_text(mate_config.minimal_mate_spec("ada")), encoding="utf-8"
    )
    mate_config._owners_path().write_text("{not json", encoding="utf-8")

    assert crewmate_name_held("ada") == "held_by_other_bot"


def test_crewmate_name_held_follows_the_own_file_rule(kiro: Path) -> None:
    path = mate_config.mate_config_path("ada")
    assert crewmate_name_held("ada") == ""
    path.parent.mkdir(parents=True)
    path.write_bytes(b'{"name": "ada", "allowedTools": ["*"]}')
    assert crewmate_name_held("ada") == "held_by_other_bot"
    assert crewmate_name_held("ada", fresh_home=True) == "held_by_other_bot"
    path.unlink()
    assert mate_config.write_mate_config("ada", only_if_absent=True) is not None
    assert crewmate_name_held("ada") == ""
    path.unlink()
    _on_record_with_grants("ada")
    assert crewmate_name_held("ada") == "held_by_other_bot"
    assert crewmate_name_held("ada", fresh_home=True) == ""
    (kiro / "agents" / "bea.json").write_text(json.dumps({"name": "bea"}), encoding="utf-8")
    assert crewmate_name_held("bea") == "user_agent_named"


def test_file_created_after_the_absence_check_is_kept(kiro: Path, monkeypatch) -> None:
    """A writer that lands inside the owner-lock window, after the check, wins."""
    path = mate_config.mate_config_path("ada")
    racer = b'{"name": "ada", "prompt": "racer"}'
    real_stage = mate_config._stage_spec
    calls: list[str] = []

    def stage_then_race(target: Path, text: str) -> str:
        staged = real_stage(target, text)
        calls.append(staged)
        target.write_bytes(racer)
        return staged

    monkeypatch.setattr(mate_config, "_stage_spec", stage_then_race)

    assert _only(restore_crewmate_files([_bot("ada")])) == ("kept", "")
    assert calls, "the race stub never ran"
    assert path.read_bytes() == racer
    assert not Path(calls[0]).exists()
    assert sorted(p.name for p in path.parent.iterdir()) == ["ada.json"]


def test_file_created_once_the_lock_is_held_is_kept(kiro: Path, monkeypatch) -> None:
    path = mate_config.mate_config_path("ada")
    racer = b'{"name": "ada", "prompt": "racer"}'
    real_read = mate_config._read_owners

    def read_then_race() -> dict[str, str]:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(racer)
        return real_read()

    monkeypatch.setattr(mate_config, "_read_owners", read_then_race)

    assert _only(restore_crewmate_files([_bot("ada")])) == ("kept", "")
    assert path.read_bytes() == racer


def test_bot_running_another_agent_needs_no_file(kiro: Path) -> None:
    assert _only(restore_crewmate_files([_bot("ada", kiro_agent="builder")])) == (
        "not_needed",
        "",
    )
    assert not mate_config.mate_config_path("ada").exists()


@pytest.mark.parametrize("name", ["../x", "a/b", ".hidden", "a\\b", "nul\0x", ""])
def test_unsafe_names_write_nothing_anywhere(kiro: Path, name: str) -> None:
    mate_config.mate_config_path("seed").parent.mkdir(parents=True)
    before = _tree(kiro)

    assert _only(restore_crewmate_files([_bot(name)])) == ("not_written", "unsafe_name")
    assert _tree(kiro) == before
    assert not safe_crewmate_name(name)


def test_name_through_a_linked_path_is_unsafe(kiro: Path, tmp_path: Path) -> None:
    folder = paths_mod.mate_agents_dir()
    folder.mkdir(parents=True)
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    try:
        (folder / "ada.json").symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")

    assert _only(restore_crewmate_files([_bot("ada")])) == ("not_written", "unsafe_name")
    assert outside.read_text(encoding="utf-8") == "{}"


def test_a_mate_service_name_never_reaches_the_crewmate_step(kiro: Path) -> None:
    # A44: a service name is a reserved name (is_reserved_bot_name), so no import step
    # hands one to restore_crewmate_files; should one arrive, the writer's own refusal
    # writes nothing and the part is a failed write, never a file over the spec.
    from kiro_crew.agent_files import MATE_SERVICE_AGENT_NAMES
    from kiro_crew.portability_bot_types import REASONS, is_reserved_bot_name

    name = sorted(MATE_SERVICE_AGENT_NAMES)[0]
    assert is_reserved_bot_name(name)
    assert "reserved_name" not in REASONS
    before = _tree(kiro)

    assert _only(restore_crewmate_files([_bot(name)])) == ("not_written", "write_failed")
    assert _tree(kiro) == before


def test_a_user_level_agent_on_a_bot_that_was_here_is_not_needed(kiro: Path) -> None:
    # The default owned_names (None) owns every Bot: the Bot was here and runs on the
    # person's own user-level agent of its name, as it did before the import.
    (kiro / "agents" / "ada.json").write_text(
        json.dumps({"name": "ada", "prompt": "mine"}), encoding="utf-8"
    )
    before = _tree(kiro)
    notices: dict[str, list[str]] = {}

    assert _only(restore_crewmate_files([_bot("ada")], notices=notices)) == (
        "not_needed",
        "user_agent_named",
    )
    assert notices == {}
    assert not mate_config.mate_config_path("ada").exists()
    assert _tree(kiro) == before


def test_a_user_level_agent_on_a_bot_new_here_is_still_not_written(kiro: Path) -> None:
    (kiro / "agents" / "ada.json").write_text(
        json.dumps({"name": "ada", "prompt": "mine"}), encoding="utf-8"
    )
    before = _tree(kiro)

    outcomes = restore_crewmate_files([_bot("ada")], owned_names=frozenset())
    assert _only(outcomes) == ("not_written", "user_agent_named")
    assert not mate_config.mate_config_path("ada").exists()
    assert _tree(kiro) == before


def test_a_user_level_agent_on_a_bot_of_a_fresh_home_is_not_needed_with_a_notice(
    kiro: Path,
) -> None:
    (kiro / "agents" / "ada.json").write_text(
        json.dumps({"name": "ada", "prompt": "mine"}), encoding="utf-8"
    )
    notices: dict[str, list[str]] = {}

    outcomes = restore_crewmate_files(
        [_bot("ada")], owned_names=frozenset(), fresh_home=True, notices=notices
    )
    assert _only(outcomes) == ("not_needed", "user_agent_named")
    assert notices == {"ada": ["runs_on_user_agent"]}
    assert not mate_config.mate_config_path("ada").exists()


def _twins() -> tuple[ImportedBot, ImportedBot]:
    """Two version-1 Bots whose names derive one slug: the first was here, the second is new."""
    from kiro_crew.members import slug_for_name

    here, new = "twin_bot", "twin-bot"
    slug = slug_for_name(here)
    # Names that stop sharing a slug must fail here, not pass for another reason.
    assert here != new and slug_for_name(new) == slug

    def bot(name: str) -> ImportedBot:
        return ImportedBot(
            name=name,
            slug=slug,
            member_id="",
            memory_store="default",
            generation="",
            slot_key=f"member-{slug}",
            kiro_agent=name,
        )

    return bot(here), bot(new)


def test_a_new_bot_that_shares_an_owned_slug_on_a_user_level_agent_is_not_written(
    kiro: Path,
) -> None:
    # The file a Bot runs on is found by the Bot's name, so the Bot that was here is told
    # from the new one by name. A slug that the two share proves nothing about either.
    here, new = _twins()
    for bot in (here, new):
        (kiro / "agents" / f"{bot.name}.json").write_text(
            json.dumps({"name": bot.name, "prompt": "mine"}), encoding="utf-8"
        )
    before = _tree(kiro)

    outcomes = restore_crewmate_files([here, new], owned_names=frozenset({here.name}))

    assert [(out.bot, out.status, out.reason) for out in outcomes] == [
        (here.name, "not_needed", "user_agent_named"),
        (new.name, "not_written", "user_agent_named"),
    ]
    assert _tree(kiro) == before


def test_a_new_bot_that_shares_an_owned_slug_does_not_keep_a_file_with_additions(
    kiro: Path,
) -> None:
    # The file at the new Bot's name carries grants this data home wrote for another
    # Bot of that name. The Bot that was here owns the slug, not that file.
    here, new = _twins()
    path = _on_record_with_grants(new.name)
    original = path.read_bytes()

    outcomes = restore_crewmate_files([here, new], owned_names=frozenset({here.name}))

    assert [(out.bot, out.status, out.reason) for out in outcomes] == [
        (here.name, "written", ""),
        (new.name, "not_written", "held_by_other_bot"),
    ]
    assert path.read_bytes() == original


def test_foreign_owner_is_reported_and_its_file_kept(kiro: Path, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(paths_mod, "data_home", lambda: tmp_path / "instance-a")
    mate_config.write_mate_config("ada")
    path = mate_config.mate_config_path("ada")
    path.write_bytes(b'{"name": "ada", "prompt": "theirs"}')
    monkeypatch.setattr(paths_mod, "data_home", lambda: tmp_path / "instance-b")

    assert _only(restore_crewmate_files([_bot("ada")])) == ("not_written", "foreign_owner")
    assert path.read_bytes() == b'{"name": "ada", "prompt": "theirs"}'


def test_write_error_is_reported_not_raised(kiro: Path, monkeypatch) -> None:
    def boom(*_a, **_k):
        raise mate_config.MateConfigError("disk full")

    monkeypatch.setattr(mate_config, "write_mate_config", boom)
    assert _only(restore_crewmate_files([_bot("ada")])) == ("not_written", "write_failed")

    def crash(*_a, **_k):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(mate_config, "write_mate_config", crash)
    assert _only(restore_crewmate_files([_bot("ada")])) == ("not_written", "write_failed")


def test_one_outcome_per_bot_in_order(kiro: Path) -> None:
    bots = [_bot("ada"), _bot("../x"), _bot("bo", kiro_agent="builder")]
    outcomes = restore_crewmate_files(bots)
    assert [(o.bot, o.status) for o in outcomes] == [
        ("ada", "written"),
        ("../x", "not_written"),
        ("bo", "not_needed"),
    ]


def test_customised_bot_gets_the_notice_and_only_imported_names_count(kiro: Path) -> None:
    bots = [_bot("ada"), _bot("bo")]
    customised = ["ada", "stranger"]

    outcomes = restore_crewmate_files(bots)

    assert [o.status for o in outcomes] == ["written", "written"]
    written = {o.bot for o in outcomes if o.status == "written"}
    assert crewmate_file_notices(bots, customised, written=written) == {
        "ada": ["starting_abilities_only"]
    }
    # A file already here kept its abilities: nothing was lost, so no notice.
    assert crewmate_file_notices(bots, customised, written=set()) == {}
    assert not mate_config.mate_config_path("stranger").exists()
    # The written file is the minimal one, never the customised abilities.
    doc = json.loads(mate_config.mate_config_path("ada").read_text(encoding="utf-8"))
    assert is_minimal_crewmate_file(doc, "ada")


def test_default_write_still_replaces_an_existing_file(kiro: Path) -> None:
    path = mate_config.mate_config_path("ada")
    path.parent.mkdir(parents=True)
    path.write_bytes(b'{"name": "ada", "tools": ["x"]}')

    assert mate_config.write_mate_config("ada") == path
    assert is_minimal_crewmate_file(json.loads(path.read_text(encoding="utf-8")), "ada")


def test_write_mate_spec_only_if_absent_returns_the_path_or_none(kiro: Path) -> None:
    spec = {"name": "ada", "prompt": "p"}
    path = mate_config.write_mate_spec("ada", dict(spec), only_if_absent=True)
    assert path == mate_config.mate_config_path("ada")
    first = path.read_bytes()

    assert (
        mate_config.write_mate_spec("ada", {"name": "ada", "prompt": "q"}, only_if_absent=True)
        is None
    )
    assert path.read_bytes() == first
