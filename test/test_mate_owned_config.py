"""The mate-owned-config RFC's load-bearing claims, proven offline.

Covers RFC *mate-owned-agent-config* §5.3/§5.4 where no live pod is needed:

* resolution reads BOTH ``~/.kiro/agents/`` and ``<kiro home>/mates/agents/``,
  user-level wins a name collision, and the crewmate's prompt anchors to its own
  folder (``resolve_projected_spec``);
* a crewmate file wins over a checkout spec of the same name only while a live
  Bot is bound to it, and says so; a file no Bot owns yields to the checkout;
* the session agent picker (``list_agents``) does NOT see a crewmate file;
* the eager copy writes a MINIMAL file (empty additions) — nothing is copied
  from the source agent's payload, so the machine's ``mcp.json`` servers never
  leak into a new mate; the source-defined worker base supplies the baseline;
* the loader's materialized index recognises a crewmate id as a declared agent,
  so a binding ``kiro_agent=<id>`` survives the dangling self-heal and dispatches;
* the mate-tools grant neither forks nor writes the owned file;
* the Capabilities editor's in-place mate path (``mate_capabilities``) writes
  the owned file with no fork and refuses a stale revision.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

import kiro_crew.agent as agent_mod
import kiro_crew.config.paths as paths_mod
from kiro_crew.acp.harness.kas import resolve_projected_spec
from kiro_crew.acp.kas_agents import build_kas_custom_agents
from kiro_crew.mate_config import (
    has_mate_config,
    mate_config_path,
    write_mate_config,
)


@pytest.fixture
def layout(monkeypatch, tmp_path):
    """A user-level agents dir, its sibling ``mates/agents`` dir, and a checkout.

    Per rfc-mate-owned-agent-config, ``mates/agents`` sits beside ``agents`` under
    the kiro home (not the data home), so the fixture patches ``kiro_home``.
    """
    kiro = tmp_path / "home"  # the kiro home (~/.kiro)
    user = kiro / "agents"
    user.mkdir(parents=True)
    mates = kiro / "mates" / "agents"
    mates.mkdir(parents=True)
    checkout = tmp_path / "checkout"
    (checkout / ".kiro" / "agents").mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: user)
    monkeypatch.setattr(paths_mod, "kiro_home", lambda: kiro)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    return user, mates, checkout


def _write(directory: Path, name: str, spec: dict) -> None:
    (directory / f"{name}.json").write_text(json.dumps(spec), encoding="utf-8")


# ── §5.3 resolution reads both folders ──────────────────────────────────────


def test_a_crewmate_file_resolves_when_the_user_level_does_not_declare_it(layout):
    _user, mates, checkout = layout
    _write(mates, "zxc", {"name": "zxc", "prompt": "mate prompt", "tools": ["fs_read"]})

    spec, prompt_dir = resolve_projected_spec(paths_mod.kiro_agents_dir(), "zxc", str(checkout))

    assert spec["prompt"] == "mate prompt"
    assert spec["tools"] == ["fs_read"]
    # The prompt anchors to the crewmate folder, so a ``file://`` prompt inlines
    # from there -- never the user level, never the checkout.
    assert prompt_dir == mates


def test_a_crewmate_prompt_inlines_from_its_own_folder(layout):
    _user, mates, checkout = layout
    (mates / "p.md").write_text("mate prompt body", encoding="utf-8")
    _write(mates, "zxc", {"name": "zxc", "prompt": "file://./p.md", "tools": ["*"]})

    entry = build_kas_custom_agents(*_resolved(mates, checkout, "zxc"))[0]

    assert entry["prompt"] == "mate prompt body"


def test_a_user_level_agent_wins_a_name_collision_with_a_crewmate(layout):
    user, mates, checkout = layout
    _write(user, "shared", {"name": "shared", "prompt": "user prompt", "tools": ["@kept"]})
    _write(mates, "shared", {"name": "shared", "prompt": "mate prompt", "tools": ["*"]})

    spec, prompt_dir = resolve_projected_spec(paths_mod.kiro_agents_dir(), "shared", str(checkout))

    # User-level is authored and read first; the crewmate folder is only reached
    # when the user level does not declare the name.
    assert spec["prompt"] == "user prompt"
    assert prompt_dir == paths_mod.kiro_agents_dir()


def _live_bots(monkeypatch, *bots: str) -> None:
    """The config's live Bots: each id bound to its own file (``kiro_agent`` = id)."""
    from types import SimpleNamespace

    import kiro_crew.mate_capabilities as mc

    cfg = SimpleNamespace(agents={bot: SimpleNamespace(kiro_agent=bot) for bot in bots})
    monkeypatch.setattr(mc, "KiroCrewConfig", SimpleNamespace(load=lambda: cfg))


def test_a_crewmate_file_no_bot_owns_never_shadows_a_checkout_spec(layout, monkeypatch):
    """A deleted Bot's leftover file must not replace the folder agent of that name."""
    _user, mates, checkout = layout
    _live_bots(monkeypatch)  # the Bot was deleted: no binding owns its file
    _write(mates, "investigator", {"name": "investigator", "prompt": "", "tools": []})
    _write(
        checkout / ".kiro" / "agents",
        "investigator",
        {"name": "investigator", "prompt": "project prompt", "tools": ["fs_read"]},
    )
    notices: list[str] = []

    spec, prompt_dir = resolve_projected_spec(
        paths_mod.kiro_agents_dir(), "investigator", str(checkout), notices
    )

    assert spec["prompt"] == "project prompt"
    assert spec["tools"] == ["fs_read"]
    assert prompt_dir == paths_mod.project_agents_dir(str(checkout))
    assert notices == []


def test_a_live_bots_file_wins_over_a_checkout_spec_and_says_so(layout, monkeypatch):
    _user, mates, checkout = layout
    _live_bots(monkeypatch, "investigator")
    _write(mates, "investigator", {"name": "investigator", "prompt": "mate prompt", "tools": []})
    _write(
        checkout / ".kiro" / "agents",
        "investigator",
        {"name": "investigator", "prompt": "project prompt", "tools": ["fs_read"]},
    )
    notices: list[str] = []

    spec, prompt_dir = resolve_projected_spec(
        paths_mod.kiro_agents_dir(), "investigator", str(checkout), notices
    )

    assert spec["prompt"] == "mate prompt"
    assert prompt_dir == mates
    [notice] = notices
    assert "investigator" in notice
    assert ".kiro/agents" in notice
    assert "Bot" in notice


def test_an_ordinary_agent_with_no_crewmate_file_still_resolves_user_level(layout):
    user, _mates, checkout = layout
    _write(user, "solo", {"name": "solo", "prompt": "user prompt", "tools": ["fs_read"]})

    spec, prompt_dir = resolve_projected_spec(paths_mod.kiro_agents_dir(), "solo", str(checkout))

    assert spec["prompt"] == "user prompt"
    assert prompt_dir == paths_mod.kiro_agents_dir()


def test_a_missing_mates_dir_does_not_break_resolution(layout):
    user, mates, checkout = layout
    # Remove the crewmate dir entirely: an ordinary agent must still resolve, and
    # a non-existent folder is "absent", not "unreadable".
    for child in mates.iterdir():
        child.unlink()
    mates.rmdir()
    _write(user, "solo", {"name": "solo", "prompt": "user prompt", "tools": ["fs_read"]})

    spec, _ = resolve_projected_spec(paths_mod.kiro_agents_dir(), "solo", str(checkout))

    assert spec["prompt"] == "user prompt"


# ── §5.3 the picker does not see a crewmate ─────────────────────────────────


def test_the_session_agent_picker_does_not_list_a_crewmate(layout):
    from kiro_crew.agent_discovery import list_agents

    user, mates, _checkout = layout
    _write(user, "solo", {"name": "solo", "prompt": "user prompt"})
    _write(mates, "zxc", {"name": "zxc", "prompt": "mate prompt"})

    names = {a.name for a in list_agents(agents_dir=paths_mod.kiro_agents_dir())}

    assert "solo" in names
    assert "zxc" not in names  # the folder the picker reads is user-level only


# ── §5.4 eager copy + payload equivalence ───────────────────────────────────


def _resolved(agents_dir: Path, checkout: Path, agent: str):
    spec, prompt_dir = resolve_projected_spec(
        paths_mod.kiro_agents_dir() if agents_dir is None else agents_dir,
        agent,
        str(checkout),
    )
    return prompt_dir, agent, spec


def test_write_mate_config_writes_a_minimal_file_and_declares_the_crewmate_id(layout):
    """RFC §5.4: the file starts with EMPTY additions — the source agent's payload
    is NOT copied. The source-defined worker base supplies baseline capability, so
    the machine's ``mcp.json`` servers never leak into a new mate."""
    user, mates, _checkout = layout
    _write(
        user,
        "builder",
        {
            "name": "builder",
            "prompt": "builder prompt",
            "tools": ["fs_read", "@kirocrew-core"],
            "allowedTools": ["fs_read"],
            "mcpServers": {"demo": {"command": "/bin/echo"}},
        },
    )

    path = write_mate_config("zxc")

    assert path == mate_config_path("zxc")
    assert has_mate_config("zxc")
    written = json.loads(path.read_text(encoding="utf-8"))
    # Declares the crewmate id, not the source -- so it resolves under its own id.
    assert written["name"] == "zxc"
    # Empty additions: the source's tools/servers/prompt are NOT copied in.
    assert written["tools"] == []
    assert written["allowedTools"] == []
    assert written["mcpServers"] == {}
    assert written["skills"] == []
    assert written["resources"] == []
    assert written["prompt"] == ""


def test_write_mate_config_does_not_copy_the_source_mcp_servers(layout):
    """A ``mcp.json``-sourced server on the source agent (builder-mcp, etc.) must
    NOT land in a new mate's file — the live bug: such servers read as "added"."""
    user, _mates, _checkout = layout
    _write(
        user,
        "builder",
        {
            "name": "builder",
            "prompt": "p",
            "mcpServers": {"builder-mcp": {"command": "b"}, "pippin-mcp": {"command": "p"}},
            "tools": ["@builder-mcp", "@pippin-mcp"],
        },
    )
    written = json.loads(write_mate_config("zxc").read_text(encoding="utf-8"))
    assert written["mcpServers"] == {}
    assert written["tools"] == []


def test_a_new_crewmate_reads_no_template_file(layout, monkeypatch):
    """Create writes the minimal file without opening any agent file on disk: a
    template's prompt, servers, skills and limits never reach a new crewmate."""
    from kiro_crew import mate_config
    from kiro_crew.agent_sdk import agent_specs

    def _no_read(*_a, **_k):
        raise AssertionError("create must not read an agent file")

    monkeypatch.setattr(agent_specs, "load_agent_spec", _no_read)
    monkeypatch.setattr(mate_config, "_resolved_source_spec", _no_read)
    written = json.loads(write_mate_config("zxc").read_text(encoding="utf-8"))
    assert written == {
        "name": "zxc",
        "prompt": "",
        "mcpServers": {},
        "tools": [],
        "allowedTools": [],
        "skills": [],
        "resources": [],
    }


def test_write_mate_config_overwrites_an_existing_crewmate_file(layout):
    user, _mates, _checkout = layout
    _write(user, "builder", {"name": "builder", "prompt": "v1", "tools": ["*"]})
    write_mate_config("zxc")
    _write(user, "builder", {"name": "builder", "prompt": "v2", "tools": ["*"]})

    path = write_mate_config("zxc")

    # Re-create succeeds and the file is the minimal file (the source's changed
    # payload is never copied, so the only witness is that the re-write landed).
    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["name"] == "zxc"
    assert written["mcpServers"] == {} and written["tools"] == []


def test_a_create_that_lost_the_race_leaves_the_winners_file(layout, monkeypatch, tmp_path):
    """A create writing the file before it publishes refuses a name already bound."""
    from kiro_crew.config import loader as config_loader
    from kiro_crew.memory_stores import MemberAlreadyExists

    _user, mates, _checkout = layout
    config = tmp_path / "config.json"
    monkeypatch.setattr(config_loader, "config_path", lambda: config)
    config.write_text(json.dumps({"agents": {"other": {"kiro_agent": "other"}}}))
    assert json.loads(write_mate_config("ada", unbound=True).read_text())["name"] == "ada"

    edited = {"name": "ada", "prompt": "the owner's edit", "tools": ["fs_read"]}
    _write(mates, "ada", edited)
    config.write_text(json.dumps({"agents": {"ada": {"kiro_agent": "ada"}}}))
    with pytest.raises(MemberAlreadyExists):
        write_mate_config("ada", unbound=True)
    assert json.loads((mates / "ada.json").read_text()) == edited


def test_a_create_racing_its_case_twin_keeps_the_twins_file(layout, monkeypatch, tmp_path):
    """A dashboard create of ``Reviewer`` that a CLI create of ``reviewer`` beat.

    The dashboard captured an absent file, then the CLI published ``reviewer``
    and wrote its file. A case-insensitive file system gives both names that one
    file, so neither the dashboard's write nor its rollback may touch it.
    """
    from kiro_crew.config import loader as config_loader
    from kiro_crew.mate_config import capture_mate_config, restore_mate_config
    from kiro_crew.memory_stores import MemberAlreadyExists

    _user, mates, _checkout = layout
    config = tmp_path / "config.json"
    monkeypatch.setattr(config_loader, "config_path", lambda: config)
    config.write_text(json.dumps({"agents": {}}))
    prior = capture_mate_config("Reviewer")
    assert prior["bytes"] is None

    cli_file = {"name": "reviewer", "prompt": "the CLI crew's file"}
    config.write_text(json.dumps({"agents": {"reviewer": {"kiro_agent": "reviewer"}}}))
    _write(mates, "reviewer", cli_file)
    if not (mates / "Reviewer.json").exists():
        # A case-sensitive file system here: link the two names to one file,
        # as a case-insensitive one gives them.
        os.link(mates / "reviewer.json", mates / "Reviewer.json")
    with pytest.raises(MemberAlreadyExists):
        write_mate_config("Reviewer", unbound=True)
    restore_mate_config("Reviewer", prior)
    assert json.loads((mates / "Reviewer.json").read_text()) == cli_file


def test_a_twin_that_won_the_shared_file_keeps_it_and_the_loser_drops_its_own_entries(
    layout, monkeypatch, tmp_path
):
    """The dashboard create of ``Reviewer`` wrote its file, then a CLI create of
    ``reviewer`` published first and wrote the one file both names reach.

    The rollback leaves that file as the CLI wrote it, and still takes the
    refused ``Reviewer`` out of the owner record and the dispatch snapshot.
    """
    from kiro_crew.config import loader as config_loader
    from kiro_crew.config import loader_snapshots
    from kiro_crew.mate_config import _read_owners, capture_mate_config, restore_mate_config

    _user, mates, _checkout = layout
    config = tmp_path / "config.json"
    monkeypatch.setattr(config_loader, "config_path", lambda: config)
    config.write_text(json.dumps({"agents": {}}))
    prior = capture_mate_config("Reviewer")
    write_mate_config("Reviewer", unbound=True)
    assert "Reviewer" in _read_owners()
    assert "Reviewer" in loader_snapshots._MATERIALIZED_MATE_ONLY

    if not (mates / "reviewer.json").exists():
        # A case-sensitive file system here: link the two names to one file,
        # as a case-insensitive one gives them.
        os.link(mates / "Reviewer.json", mates / "reviewer.json")
    cli_file = {"name": "reviewer", "prompt": "the CLI crew's file"}
    config.write_text(json.dumps({"agents": {"reviewer": {"kiro_agent": "reviewer"}}}))
    _write(mates, "reviewer", cli_file)
    restore_mate_config("Reviewer", prior)
    assert json.loads((mates / "Reviewer.json").read_text()) == cli_file
    assert "Reviewer" not in _read_owners()
    assert "Reviewer" not in loader_snapshots._MATERIALIZED_MATE_ONLY


def test_a_file_identity_that_cannot_be_read_leaves_the_twins_file(layout, monkeypatch, tmp_path):
    """When the rollback cannot tell whether the twin's file is its own, it changes nothing."""
    import kiro_crew.mate_config as mate_config_mod
    from kiro_crew.config import loader as config_loader
    from kiro_crew.mate_config import capture_mate_config, restore_mate_config

    _user, mates, _checkout = layout
    config = tmp_path / "config.json"
    monkeypatch.setattr(config_loader, "config_path", lambda: config)
    config.write_text(json.dumps({"agents": {}}))
    prior = capture_mate_config("Reviewer")

    cli_file = {"name": "reviewer", "prompt": "the CLI crew's file"}
    config.write_text(json.dumps({"agents": {"reviewer": {"kiro_agent": "reviewer"}}}))
    _write(mates, "reviewer", cli_file)
    if not (mates / "Reviewer.json").exists():
        os.link(mates / "reviewer.json", mates / "Reviewer.json")

    def unreadable(*_paths):
        raise PermissionError("stat refused")

    monkeypatch.setattr(mate_config_mod.os.path, "samefile", unreadable)
    restore_mate_config("Reviewer", prior)
    assert json.loads((mates / "Reviewer.json").read_text()) == cli_file
    assert json.loads((mates / "reviewer.json").read_text()) == cli_file


def test_a_case_twin_with_a_file_of_its_own_does_not_stop_the_rollback(
    layout, monkeypatch, tmp_path
):
    """On a case-sensitive file system ``Reviewer.json`` and ``reviewer.json`` are two files.

    The dashboard create of ``Reviewer`` wrote its file, then a CLI create of
    ``reviewer`` published first and wrote its own. The dashboard's rollback
    removes what it wrote and leaves the CLI crew's file as it is.
    """
    from kiro_crew.config import loader as config_loader
    from kiro_crew.config import loader_snapshots
    from kiro_crew.mate_config import _read_owners, capture_mate_config, restore_mate_config

    _user, mates, _checkout = layout
    _write(mates, "reviewer", {})
    if (mates / "Reviewer.json").exists():
        pytest.skip("this file system gives the two names one file")
    (mates / "reviewer.json").unlink()
    config = tmp_path / "config.json"
    monkeypatch.setattr(config_loader, "config_path", lambda: config)
    config.write_text(json.dumps({"agents": {}}))
    prior = capture_mate_config("Reviewer")
    write_mate_config("Reviewer", unbound=True)

    cli_file = {"name": "reviewer", "prompt": "the CLI crew's file"}
    config.write_text(json.dumps({"agents": {"reviewer": {"kiro_agent": "reviewer"}}}))
    _write(mates, "reviewer", cli_file)
    restore_mate_config("Reviewer", prior)
    assert not (mates / "Reviewer.json").exists()
    assert "Reviewer" not in _read_owners()
    assert "Reviewer" not in loader_snapshots._MATERIALIZED_MATE_ONLY
    assert json.loads((mates / "reviewer.json").read_text()) == cli_file


def test_a_bound_name_refuses_where_only_if_absent_would_keep_the_file(
    layout, monkeypatch, tmp_path
):
    """With both options the bound-name refusal comes first, and only_if_absent still
    keeps a file at an unbound name."""
    from kiro_crew import mate_config
    from kiro_crew.config import loader as config_loader
    from kiro_crew.memory_stores import MemberAlreadyExists

    _user, mates, _checkout = layout
    config = tmp_path / "config.json"
    monkeypatch.setattr(config_loader, "config_path", lambda: config)
    config.write_text(json.dumps({"agents": {"other": {"kiro_agent": "other"}}}))
    real_publish = mate_config._publish_if_absent
    real_atomic_write = mate_config.atomic_write
    published: list[Path] = []
    replaced: list[Path] = []

    def _spy_publish(path: Path, text: str) -> bool:
        published.append(Path(path))
        return real_publish(path, text)

    def _spy_atomic_write(path: Any, *args: Any, **kwargs: Any) -> Any:
        replaced.append(Path(path))
        return real_atomic_write(path, *args, **kwargs)

    monkeypatch.setattr(mate_config, "_publish_if_absent", _spy_publish)
    monkeypatch.setattr(mate_config, "atomic_write", _spy_atomic_write)
    written = write_mate_config("ada", only_if_absent=True, unbound=True)
    assert written == mate_config_path("ada") == mates / "ada.json"
    assert json.loads(written.read_text())["name"] == "ada"
    # The file went through the no-replace publish, never a replacing write.
    assert published == [written]
    assert written not in replaced

    # A file that appears after the existence check is kept: the publish never replaces it.
    planted = b'{"name": "cy", "prompt": "appeared after the check"}'

    def _plant_then_publish(path: Path, text: str) -> bool:
        Path(path).write_bytes(planted)
        return real_publish(path, text)

    monkeypatch.setattr(mate_config, "_publish_if_absent", _plant_then_publish)
    assert write_mate_config("cy", only_if_absent=True, unbound=True) is None
    assert (mates / "cy.json").read_bytes() == planted
    monkeypatch.setattr(mate_config, "_publish_if_absent", real_publish)
    monkeypatch.setattr(mate_config, "atomic_write", real_atomic_write)

    edited = {"name": "ada", "prompt": "the owner's edit", "tools": ["fs_read"]}
    _write(mates, "ada", edited)
    kept = (mates / "ada.json").read_bytes()
    assert write_mate_config("ada", only_if_absent=True, unbound=True) is None
    assert (mates / "ada.json").read_bytes() == kept

    config.write_text(
        json.dumps({"agents": {"ada": {"kiro_agent": "ada"}, "bob": {"kiro_agent": "bob"}}})
    )
    with pytest.raises(MemberAlreadyExists):
        write_mate_config("ada", only_if_absent=True, unbound=True)
    assert (mates / "ada.json").read_bytes() == kept

    # A bound name with no file is refused too, and nothing is written.
    with pytest.raises(MemberAlreadyExists):
        write_mate_config("bob", only_if_absent=True, unbound=True)
    assert not (mates / "bob.json").exists()


@pytest.mark.parametrize("text", ['{"agents": {"ada": ', '{"agents": []}'])
def test_a_roster_that_cannot_be_read_refuses_the_write(text, layout, monkeypatch, tmp_path):
    """A config.json that cannot be read may bind the Bot, so its file is kept."""
    from kiro_crew.config import loader as config_loader
    from kiro_crew.memory_stores import UnknownMemoryStore

    _user, mates, _checkout = layout
    config = tmp_path / "config.json"
    monkeypatch.setattr(config_loader, "config_path", lambda: config)
    edited = {"name": "ada", "prompt": "the owner's edit", "tools": ["fs_read"]}
    _write(mates, "ada", edited)
    config.write_text(text)
    with pytest.raises(UnknownMemoryStore, match="configuration is unreadable"):
        write_mate_config("ada", unbound=True)
    assert json.loads((mates / "ada.json").read_text()) == edited


def test_another_instances_crewmate_file_is_never_overwritten(layout, monkeypatch, tmp_path):
    """Two instances share one Kiro home; the same crewmate name names one file."""
    from kiro_crew.mate_config import MateConfigError

    user, _mates, _checkout = layout
    _write(user, "builder", {"name": "builder", "prompt": "first", "tools": ["*"]})
    monkeypatch.setattr(paths_mod, "data_home", lambda: tmp_path / "instance-a")
    path = write_mate_config("ada")

    _write(user, "builder", {"name": "builder", "prompt": "second", "tools": ["*"]})
    monkeypatch.setattr(paths_mod, "data_home", lambda: tmp_path / "instance-b")
    with pytest.raises(MateConfigError, match="another Kiro Crew instance"):
        write_mate_config("ada")
    # The foreign instance's file survives the refused write (minimal files are
    # byte-identical, so the witness is that it still exists and still resolves).
    assert path.exists()
    assert json.loads(path.read_text(encoding="utf-8"))["name"] == "ada"

    # The instance that wrote it may still re-create it.
    monkeypatch.setattr(paths_mod, "data_home", lambda: tmp_path / "instance-a")
    assert json.loads(write_mate_config("ada").read_text())["name"] == "ada"


def test_two_instances_writing_one_name_at_once_never_replace_each_other(
    layout, monkeypatch, tmp_path
):
    """The owner check and both writes run under one lock across instances."""
    import threading

    from kiro_crew import mate_config
    from kiro_crew.mate_config import MateConfigError
    from kiro_crew.testing.wait import wait_until

    user, _mates, _checkout = layout
    _write(user, "builder", {"name": "builder", "prompt": "second", "tools": ["*"]})
    home = threading.local()
    monkeypatch.setattr(
        mate_config, "_this_home", lambda: getattr(home, "value", str(tmp_path / "a"))
    )
    outcome: list[BaseException | None] = []
    started = threading.Event()

    def instance_b() -> None:
        home.value = str(tmp_path / "b")
        started.set()
        try:
            write_mate_config("ada")
            outcome.append(None)
        except BaseException as exc:
            outcome.append(exc)

    with mate_config._owners_lock():
        racer = threading.Thread(target=instance_b)
        racer.start()
        wait_until(started.is_set, timeout=30)
        # B waits for the lock instead of writing past A's unrecorded file.
        assert not mate_config.mate_config_path("ada").exists()
        # Instance A's write, as write_mate_spec makes it under the lock.
        path = mate_config.mate_config_path("ada")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"name": "ada", "prompt": "first"}), encoding="utf-8")
        mate_config._owners_path().write_text(json.dumps({"ada": str(tmp_path / "a")}))
    racer.join(10)

    assert isinstance(outcome[0], MateConfigError)
    assert "another Kiro Crew instance" in str(outcome[0])
    assert json.loads(path.read_text(encoding="utf-8"))["prompt"] == "first"


# ── the mate-tools grant never forks and never writes the owned file ─────────


def test_mate_tools_grant_skips_when_no_owned_file_exists(layout, monkeypatch):
    """The grant does not fork: with no owned mate file it returns mate_file_missing."""
    from types import SimpleNamespace

    from kiro_crew import member_mate_tools
    from kiro_crew.config import loader

    _user, _mates, _checkout = layout
    # A binding whose kiro_agent is NOT a mate id (eager copy never ran).
    monkeypatch.setattr(
        loader.KiroCrewConfig,
        "load",
        classmethod(
            lambda cls: SimpleNamespace(
                agents={"A": SimpleNamespace(kiro_agent="some-template", workspace="")}
            )
        ),
    )
    monkeypatch.setattr(loader, "_invalidate_config_cache", lambda: None)
    assert (
        member_mate_tools.grant_mate_tools_to_new_member("A", catalog=lambda p: {})
        == member_mate_tools.MATE_FILE_MISSING
    )


# ── §5.3 the loader's materialized index recognises a crewmate id ───────────


def test_a_crewmate_id_is_a_declared_agent_in_the_materialized_index(layout, monkeypatch):
    from kiro_crew.config import loader

    user, mates, _checkout = layout
    _write(user, "solo", {"name": "solo", "prompt": "p"})
    _write(mates, "zxc", {"name": "zxc", "prompt": "mate prompt"})
    # The loader reads kiro_agents_dir / mate_agents_dir through its OWN imports.
    monkeypatch.setattr(loader, "kiro_agents_dir", lambda: user)
    monkeypatch.setattr(loader, "mate_agents_dir", lambda: mates)

    loader.refresh_materialized_agents()
    declared = loader._MATERIALIZED_AGENTS

    assert "solo" in declared
    assert "zxc" in declared  # survives the dangling self-heal, dispatches


# ── §5.4 Capabilities edit IN PLACE (no fork) -- mate_capabilities ───────────


def _mate_edit_env(layout, monkeypatch, member="qwe", spec=None):
    """A mate owned file on disk plus a stub binding, for the in-place edit path."""
    import kiro_crew.mate_capabilities as mc

    _user, mates, _checkout = layout
    spec = spec or {"name": member, "prompt": "hi", "tools": [], "allowedTools": []}
    mate_config_path(member).write_text(json.dumps(spec), encoding="utf-8")
    # mate_config + mate_capabilities resolve the owned path through paths_mod
    # (kiro home is already patched by the layout fixture), so has_mate_config,
    # mate_config_path and mate_agents_dir all land in the layout's mates dir.
    monkeypatch.setattr(mc, "mate_agents_dir", lambda: mates)
    return mc, mates


def test_binding_is_mate_true_only_when_binding_points_at_own_id(layout, monkeypatch):
    mc, _mates = _mate_edit_env(layout, monkeypatch)

    class _Binding:
        def __init__(self, kiro_agent):
            self.kiro_agent = kiro_agent

    class _Cfg:
        def __init__(self, ka):
            self.agents = {"qwe": _Binding(ka)}

    # Binding at its own id + owned file exists -> mate.
    monkeypatch.setattr(mc.KiroCrewConfig, "load", staticmethod(lambda: _Cfg("qwe")))
    assert mc.binding_is_mate("qwe") is True
    # Binding on a shared template -> NOT a mate (ordinary fork path).
    monkeypatch.setattr(mc.KiroCrewConfig, "load", staticmethod(lambda: _Cfg("kirocrew")))
    assert mc.binding_is_mate("qwe") is False


def test_a_switched_off_approval_stays_listed_and_can_be_turned_back_on(layout, monkeypatch):
    """Removing an approval records a revocation; the editor still lists it, switched off."""
    mc, mates = _mate_edit_env(
        layout,
        monkeypatch,
        spec={
            "name": "qwe",
            "prompt": "hi",
            "tools": ["@jira"],
            "allowedTools": ["@jira/search"],
            "mcpServers": {"jira": {"command": "jira-mcp"}},
        },
    )

    def _put(action):
        spec = json.loads((mates / "qwe.json").read_text())
        revision = mc._revision(spec)
        op = {"section": "allowedTools", "id": "@jira/search", "action": action}
        if action == "set":
            op["value"] = True
        return mc.put(
            "qwe",
            {
                "revision": revision,
                "operations": [op],
                "preview_token": revision,
                "accept_parent": [],
                "accept_members": [],
            },
            {},
        )

    def _row(view):
        return next(
            r for r in view["rows"] if r["section"] == "allowedTools" and r["id"] == "@jira/search"
        )

    assert _row(_put("remove"))["present"] is False
    assert _row(_put("set"))["present"] is True


def test_removing_a_server_drops_its_selectors_but_keeps_restrictions(layout, monkeypatch):
    mc, mates = _mate_edit_env(
        layout,
        monkeypatch,
        spec={
            "name": "qwe",
            "tools": ["fs_read", "@notes", "@notes/x", "@notes-other"],
            "allowedTools": ["@notes", "@notes/x", "@notes-other/read"],
            "excludedTools": ["@notes", "@notes/write", "@notes-other/write"],
            "mcpServers": {
                "notes": {"command": "notes-mcp"},
                "notes-other": {"command": "other-mcp"},
            },
        },
    )
    before = json.loads((mates / "qwe.json").read_text())
    body = {
        "revision": mc._revision(before),
        "operations": [{"section": "mcpServers", "id": "notes", "action": "remove"}],
        "accept_parent": [],
        "accept_members": [],
    }
    preview = mc.preview("qwe", body, {})
    removed = {(r["section"], r["id"]) for r in preview["impact"] if r["change"] == "removed"}
    assert removed == {
        ("mcpServers", "notes"),
        ("tools", "@notes"),
        ("tools", "@notes/x"),
        ("allowedTools", "@notes"),
        ("allowedTools", "@notes/x"),
    }
    mc.put("qwe", {**body, "preview_token": preview["preview_token"]}, {})

    written = json.loads((mates / "qwe.json").read_text())
    assert set(written["mcpServers"]) == {"notes-other"}
    assert written["tools"] == ["fs_read", "@notes-other"]
    assert written["allowedTools"] == ["@notes-other/read"]
    assert written["excludedTools"] == before["excludedTools"]


def test_a_removed_servers_approvals_leave_the_list_a_kept_servers_stay_off(layout, monkeypatch):
    """Removing a server takes its approvals off the Approvals list; switching one
    off on a server the crewmate keeps still lists it, off, so it can go back on."""
    mc, mates = _mate_edit_env(
        layout,
        monkeypatch,
        spec={
            "name": "qwe",
            "tools": ["@notes", "@panel"],
            "allowedTools": ["@notes/read", "@panel/write"],
            "mcpServers": {"notes": {"command": "notes-mcp"}, "panel": {"command": "panel-mcp"}},
        },
    )

    def _put(op):
        revision = mc._revision(json.loads((mates / "qwe.json").read_text()))
        body = {"revision": revision, "operations": [op], "accept_parent": [], "accept_members": []}
        preview = mc.preview("qwe", body, {})
        return mc.put("qwe", {**body, "preview_token": preview["preview_token"]}, {})

    def _approvals(view):
        return {r["id"]: r["present"] for r in view["rows"] if r["section"] == "allowedTools"}

    _put({"section": "allowedTools", "id": "@notes/read", "action": "remove"})
    view = _put({"section": "mcpServers", "id": "panel", "action": "remove"})

    assert _approvals(view) == {"@notes/read": False}
    assert _approvals(mc.get("qwe", {})) == {"@notes/read": False}


# ``Nul``'s file is ``_Nul.json``, so its revocations must be kept under ``Nul``, not the file name.
@pytest.mark.parametrize("member", ["qwe", "Nul"])
def test_a_base_approval_the_file_never_listed_can_be_switched_off_and_on(
    layout, monkeypatch, member
):
    """A migrated file holds only additions; the worker base's own grants are still editable."""
    mc, mates = _mate_edit_env(layout, monkeypatch, member=member)
    (mates / "kirocrew-mate-worker.json").write_text(
        json.dumps(
            {"name": "kirocrew-mate-worker", "tools": ["fs_read"], "allowedTools": ["fs_read"]}
        ),
        encoding="utf-8",
    )

    def _row(view):
        return next(
            r for r in view["rows"] if r["section"] == "allowedTools" and r["id"] == "fs_read"
        )

    assert _row(mc.get(member, {}))["present"] is True

    def _put(action):
        revision = mc._revision(json.loads(mate_config_path(member).read_text()))
        op = {"section": "allowedTools", "id": "fs_read", "action": action}
        if action == "set":
            op["value"] = True
        body = {
            "revision": revision,
            "operations": [op],
            "preview_token": revision,
            "accept_parent": [],
            "accept_members": [],
        }
        preview_body = {k: v for k, v in body.items() if k != "preview_token"}
        assert any(i["id"] == "fs_read" for i in mc.preview(member, preview_body, {})["impact"])
        return mc.put(member, body, {})

    from kiro_crew import mate_approval_revocations as revocations

    assert _row(_put("remove"))["present"] is False
    assert revocations.revoked(member) == ["fs_read"]
    assert _row(_put("set"))["present"] is True
    assert revocations.revoked(member) == []


def test_a_mate_preview_labels_each_impact_and_shows_the_proposed_rows(layout, monkeypatch):
    """One impact per moved row, labelled by direction; the rows read the PROPOSED spec."""
    mc, mates = _mate_edit_env(
        layout,
        monkeypatch,
        spec={
            "name": "qwe",
            "prompt": "hi",
            "tools": ["@jira", "fs_read"],
            "allowedTools": ["@jira/read"],
            "mcpServers": {"jira": {"command": "jira-mcp"}},
        },
    )
    body = {
        "revision": mc._revision(json.loads((mates / "qwe.json").read_text())),
        "operations": [
            {"section": "allowedTools", "id": "@jira/search", "action": "set", "value": True},
            {"section": "allowedTools", "id": "@jira/read", "action": "remove"},
            {"section": "tools", "id": "fs_read", "action": "remove"},
            {"section": "prompt", "id": "prompt", "action": "set", "value": "bye"},
        ],
        "accept_parent": [],
        "accept_members": [],
    }

    preview = mc.preview("qwe", body, {})

    impact = {
        (i["section"], i["id"]): (i["change"], i["approval_expanded"]) for i in preview["impact"]
    }
    assert len(preview["impact"]) == len(impact)
    assert impact == {
        ("allowedTools", "@jira/search"): ("added", True),
        ("allowedTools", "@jira/read"): ("removed", False),
        ("tools", "fs_read"): ("removed", False),
        ("prompt", "prompt"): ("changed", False),
    }
    rows = {(r["section"], r["id"]): r for r in preview["rows"]}
    assert rows[("prompt", "prompt")]["value"] == "bye"
    assert rows[("allowedTools", "@jira/search")]["present"] is True
    assert ("tools", "fs_read") not in rows


def test_mate_edit_writes_the_owned_file_in_place_no_fork(layout, monkeypatch):
    """A skill-add lands in mates/agents/<id>.json; no crew- draft, binding untouched."""
    mc, mates = _mate_edit_env(layout, monkeypatch)
    catalog = {"kiro-user/agent-sop-author": "skill://agent-sop-author"}

    before = json.loads((mates / "qwe.json").read_text())
    revision = mc._revision(before)
    body = {
        "revision": revision,
        "operations": [
            {
                "section": "skills",
                "id": "kiro-user/agent-sop-author",
                "action": "set",
                "value": True,
            }
        ],
        "preview_token": revision,
        "accept_parent": [],
        "accept_members": [],
    }
    result = mc.put("qwe", body, catalog)

    after = json.loads((mates / "qwe.json").read_text())
    # The skill's resource landed in the OWNED file.
    assert "skill://agent-sop-author" in after.get("resources", [])
    # name stays pinned to the id; no fork draft file anywhere.
    assert after["name"] == "qwe"
    assert not list(mates.glob("crew-*.json"))
    assert result["mode"] == "mate"


def test_mate_edit_refuses_a_stale_revision(layout, monkeypatch):
    mc, mates = _mate_edit_env(layout, monkeypatch)
    from kiro_crew.agent_capabilities import CapabilityError

    body = {
        "revision": "not-the-current-digest",
        "operations": [],
        "preview_token": "x",
        "accept_parent": [],
        "accept_members": [],
    }
    with pytest.raises(CapabilityError) as exc:
        mc.put("qwe", body, {})
    assert exc.value.code == "stale_revision"


# ── guardrail: every kiro_agent -> spec file resolver searches the mate scope ─
#
# RFC §5.3 names FIVE reader sites, not two, because the two-folder table
# under-enumerated them. This test is the registry: a sixth site added later
# that forgets the mate scope fails HERE instead of shipping a crewmate that
# chats fine but breaks its "Built from" tab, its startup context, or its
# Capabilities editor. Each probe writes ONLY a mate file (no user-level
# twin), so a resolver that skips the mate scope entirely answers "absent"
# instead of finding it.


def _only_in_mates(layout, name: str, spec: dict | None = None) -> None:
    _user, mates, _checkout = layout
    _write(mates, name, spec or {"name": name, "prompt": "mate only"})


def _seam_kas_resolve_projected_spec(layout) -> None:
    _only_in_mates(layout, "seam_kas")
    _user, _mates, checkout = layout
    spec, _ = resolve_projected_spec(paths_mod.kiro_agents_dir(), "seam_kas", str(checkout))
    assert spec["prompt"] == "mate only"


def _seam_loader_refresh_materialized_agents(layout, monkeypatch) -> None:
    from kiro_crew.config import loader

    user, mates, _checkout = layout
    _only_in_mates(layout, "seam_loader")
    monkeypatch.setattr(loader, "kiro_agents_dir", lambda: user)
    monkeypatch.setattr(loader, "mate_agents_dir", lambda: mates)
    loader.refresh_materialized_agents()
    assert "seam_loader" in loader._MATERIALIZED_AGENTS


def _seam_essential_context_resolve_template_path(layout) -> None:
    from kiro_crew.member_essential_context import resolve_template_path

    _only_in_mates(layout, "seam_essential")
    path = resolve_template_path("seam_essential")
    assert path is not None and path.read_text(encoding="utf-8")


def _seam_capability_source(layout) -> None:
    from kiro_crew.agent_capabilities import _source

    _only_in_mates(layout, "seam_capability")
    path, spec, _ = _source("seam_capability", "")
    assert spec["name"] == "seam_capability"
    assert path.parent == layout[1]  # resolved under the mate dir


def _seam_agent_detail_candidates(layout) -> None:
    from kiro_crew.dashboard.agent_admin.agent_detail import _agent_detail_candidates

    _only_in_mates(layout, "seam_detail")
    matches = _agent_detail_candidates("seam_detail")
    assert any(spec.get("name") == "seam_detail" for _f, spec in matches)


# Every resolver seam this RFC's §5.3 names, keyed for a clear failure message.
# A sixth seam discovered later is added as one more entry here, not a new
# test file -- that is what keeps this a registry instead of scattered probes.
_RESOLVER_SEAMS: dict[str, Any] = {
    "kas.resolve_projected_spec": _seam_kas_resolve_projected_spec,
    "loader.refresh_materialized_agents": _seam_loader_refresh_materialized_agents,
    "member_essential_context.resolve_template_path": _seam_essential_context_resolve_template_path,
    "agent_capabilities._source": _seam_capability_source,
    "agent_detail._agent_detail_candidates": _seam_agent_detail_candidates,
}


@pytest.mark.parametrize("seam_name", sorted(_RESOLVER_SEAMS))
def test_every_kiro_agent_resolver_seam_searches_the_mate_scope(layout, monkeypatch, seam_name):
    """Each of the RFC's five seams resolves a name that exists ONLY in mates/agents/."""
    probe = _RESOLVER_SEAMS[seam_name]
    import inspect

    if "monkeypatch" in inspect.signature(probe).parameters:
        probe(layout, monkeypatch)
    else:
        probe(layout)


def test_the_resolver_seam_registry_has_exactly_the_rfc_count():
    """A sixth seam is added here, not silently -- this pins the count at five."""
    assert len(_RESOLVER_SEAMS) == 5
