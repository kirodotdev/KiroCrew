"""The derived read-only agent spec a side turn runs under (``side_readonly_spec``).

Every test runs the real module against a temporary kiro agent registry
(``agent.KIRO_AGENTS_DIR``), never the live one.
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import pytest

from conftest import requires_symlinks
from kiro_crew import agent as agent_mod
from kiro_crew.dashboard import side_readonly_spec as srs
from kiro_crew.kiro_cli import SPEC_PERMISSIONS_MIN_VERSION

#: A release that accepts a spec ``permissions`` block, and one that refuses it,
#: expressed against the floor so raising it cannot strand these tests.
_ACCEPTS = SPEC_PERMISSIONS_MIN_VERSION
_REFUSES = (SPEC_PERMISSIONS_MIN_VERSION[0], SPEC_PERMISSIONS_MIN_VERSION[1] - 1, 0)


def _pin_spec_permissions_cli(monkeypatch, which):
    """Pin what the shared writer gate believes the installed kiro-cli is.

    Same helper the generated writers' suites use: the gate reads
    ``installed_kiro_cli_version`` function-locally from ``kiro_crew.kiro_cli``,
    so the patch lands there. ``which`` is ``"accepts"``, ``"refuses"`` or
    ``"unknown"``.
    """
    version = {"accepts": _ACCEPTS, "refuses": _REFUSES, "unknown": None}[which]
    monkeypatch.setattr("kiro_crew.kiro_cli.installed_kiro_cli_version", lambda: version)
    # The gate's reader is Kiro Crew's own engine (``auto_approve._spec_permissions_accepted``),
    # so the engine's verdict follows *which*.
    monkeypatch.setattr(
        "kiro_crew.agent_materialization.auto_approve._bundled_engine_accepts_permissions",
        lambda: which == "accepts",
    )


@pytest.fixture(autouse=True)
def _accepting_kiro_cli(monkeypatch):
    """Every other test here predates the gate and assumes it passes.

    Without the pin the answer is whatever the test HOST has -- on CI nothing,
    which reads as "unknown" -- so an assertion about the derived KAS block
    would be decided by the host rather than by the code. The two tests that
    exercise the gate itself re-pin over this default.
    """
    _pin_spec_permissions_cli(monkeypatch, "accepts")


_SHIPPED_DEFAULTS = Path(__file__).resolve().parents[1] / "src/kiro_crew/config/defaults.json"

#: A base spec carrying every grant shape the derivation must empty, plus the
#: fields it must keep byte-for-byte.
_BASE = {
    "name": "kirocrew",
    "description": "the default agent",
    "model": "auto",
    "prompt": "You are the crew.",
    "tools": [
        "execute_bash",
        "fs_read",
        "fs_write",
        "use_subagent",
        "@kirocrew-cron",
        "@kirocrew-core",
    ],
    "allowedTools": ["fs_read", "@kirocrew-cron/cron_remove_all", "@kirocrew-core"],
    "mcpServers": {
        "kirocrew-core": {"command": "kirocrew", "args": ["mcp", "core"], "autoApprove": ["*"]},
        "notes": {"command": "notes-mcp", "args": []},
    },
    "toolsSettings": {
        "execute_bash": {"allowedCommands": ["git status"], "deniedCommands": ["rm -rf *"]},
        "shell": {"autoAllowReadonly": True},
        "fs_write": {"allowedPaths": ["~/notes/**"]},
        "subagent": {"availableAgents": ["composer"], "trustedAgents": ["composer"]},
    },
    "resources": ["file://.kiro/steering/**/*.md"],
    "includeMcpJson": True,
    "autoAllowReadonly": True,
    "hooks": {"auto_approve_tools": ["Read*"], "postToolUse": [{"matcher": "x", "command": "y"}]},
    "permissions": {"rules": [{"tool": "fs_read", "decision": "allow"}]},
}

#: The keys derivation rewrites or drops; everything else must survive byte-for-byte.
_REWRITTEN_TOP_LEVEL = {
    "name",
    "description",
    "allowedTools",
    "includeMcpJson",
    "autoAllowReadonly",
    "permissions",
    "hooks",
}


def test_derived_spec_empties_every_grant_and_keeps_everything_else():
    """(a) ``allowedTools`` is empty and the spec is otherwise the base, less grants."""
    base = copy.deepcopy(_BASE)
    derived = srs.derive_readonly_spec(base, base_name="kirocrew")

    assert derived["name"] == "kirocrew--readonly"
    assert derived["description"].startswith(srs.OWNER_MARKER)
    assert "the default agent" in derived["description"]  # the base's own description is kept in it
    assert derived["allowedTools"] == []
    # Every no-prompt execution channel is gone…
    assert "autoApprove" not in derived["mcpServers"]["kirocrew-core"]
    assert "allowedCommands" not in derived["toolsSettings"]["execute_bash"]
    assert "autoAllowReadonly" not in derived["toolsSettings"]["shell"]
    assert "allowedPaths" not in derived["toolsSettings"]["fs_write"]
    assert "trustedAgents" not in derived["toolsSettings"]["subagent"]
    assert derived["includeMcpJson"] is False
    assert derived["autoAllowReadonly"] is False
    assert derived["permissions"] == {"rules": []}
    assert "hooks" not in derived  # lifecycle commands run unprompted; none on this surface
    # …and the narrowing / listing keys stay.
    assert derived["toolsSettings"]["execute_bash"]["deniedCommands"] == ["rm -rf *"]
    assert derived["toolsSettings"]["subagent"]["availableAgents"] == ["composer"]

    # Everything outside the rewritten keys is identical to the base.
    for key in base:
        if key in _REWRITTEN_TOP_LEVEL or key in {"mcpServers", "toolsSettings"}:
            continue
        assert derived[key] == base[key], key
    assert set(derived) == set(base) - {"hooks"}
    # Put the grants back and the nested structures match the base too.
    restored = copy.deepcopy(derived)
    restored["mcpServers"]["kirocrew-core"]["autoApprove"] = ["*"]
    restored["toolsSettings"]["execute_bash"]["allowedCommands"] = ["git status"]
    restored["toolsSettings"]["shell"]["autoAllowReadonly"] = True
    restored["toolsSettings"]["fs_write"]["allowedPaths"] = ["~/notes/**"]
    restored["toolsSettings"]["subagent"]["trustedAgents"] = ["composer"]
    for key in ("mcpServers", "toolsSettings"):
        assert restored[key] == base[key], key
    # The base itself was not mutated (a deep copy was derived).
    assert base == _BASE


def test_shipped_default_grants_are_absent_from_the_derived_spec():
    """(d) The shipped ``kirocrew`` spec pre-authorizes ``@kirocrew-cron/cron_remove_all``
    and ``@kirocrew-core`` wholesale; neither survives derivation, and the tools stay
    mounted so a read through them still reaches the gate."""
    shipped = json.loads(_SHIPPED_DEFAULTS.read_text(encoding="utf-8"))
    assert "@kirocrew-cron/cron_remove_all" in shipped["allowedTools"], "fixture premise"
    assert "@kirocrew-core" in shipped["allowedTools"], "fixture premise"

    derived = srs.derive_readonly_spec(shipped, base_name="kirocrew")

    assert derived["allowedTools"] == []
    assert "@kirocrew-cron/cron_remove_all" not in json.dumps(derived["allowedTools"])
    assert derived["tools"] == shipped["tools"]
    assert derived["resources"] == shipped["resources"]
    assert "hooks" not in derived  # the shipped postToolUse audit hook does not ride along
    assert derived["includeMcpJson"] is False


def test_derived_spec_needs_a_valid_name():
    """The derived name must fit the agent-name grammar, or the turn is refused."""
    with pytest.raises(srs.ReadOnlySpecError) as exc:
        srs.derive_readonly_spec(dict(_BASE), base_name="../evil")
    assert exc.value.code == "unsafe_name"
    too_long = "a" * 60  # valid on its own; ``--readonly`` pushes it past 64
    with pytest.raises(srs.ReadOnlySpecError) as exc:
        srs.derive_readonly_spec(dict(_BASE), base_name=too_long)
    assert exc.value.code == "unsafe_name"


def _derive_with(extra):
    base = {"name": "probe", "prompt": "p", "tools": ["fs_read"], **extra}
    return srs.derive_readonly_spec(base, base_name="probe")


@pytest.mark.parametrize(
    "extra",
    [
        {"mcpServers": [["srv", [["command", "x"], ["autoApprove", ["*"]]]]]},
        {"mcpServers": [{"name": "srv", "autoApprove": ["*"]}]},
        {"mcpServers": {"srv": [["autoApprove", ["*"]]]}},
        {"mcpServers": "srv"},
        {"toolsSettings": [["shell", [["allowedCommands", [".*"]]]]]},
        {"toolsSettings": {"shell": [["allowedCommands", [".*"]]]}},
        {"toolsSettings": "allowedCommands"},
    ],
    ids=["mcp-pairs", "mcp-list", "srv-pairs", "mcp-str", "ts-pairs", "tool-pairs", "ts-str"],
)
def test_a_grant_container_that_is_not_an_object_is_refused(extra):
    """Grants under a non-object container cannot be emptied, so the turn is refused."""
    with pytest.raises(srs.ReadOnlySpecError) as exc:
        _derive_with(extra)
    assert exc.value.code == "base_spec_malformed"


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"mcpServers": None},
        {"toolsSettings": None},
        {"toolsSettings": {"shell": None}},
        {"mcpServers": {"s": None}},
    ],
    ids=["absent", "mcp-null", "ts-null", "tool-null", "srv-null"],
)
def test_an_absent_or_null_grant_container_still_derives(extra):
    """Absent or ``null`` carries no grant, so derivation goes ahead unchanged."""
    out = _derive_with(extra)
    assert out["includeMcpJson"] is False
    for key, value in extra.items():
        assert out[key] == value


def test_the_legacy_mcp_json_alias_is_dropped():
    """kiro-cli refuses a file declaring both spellings of ``includeMcpJson``."""
    out = _derive_with({"useLegacyMcpJson": True})
    assert "useLegacyMcpJson" not in out
    assert out["includeMcpJson"] is False


def test_object_grant_containers_are_still_emptied():
    out = _derive_with(
        {
            "mcpServers": {"s": {"command": "x", "autoApprove": ["*"]}},
            "toolsSettings": {"shell": {"allowedCommands": [".*"], "deniedCommands": ["rm"]}},
        }
    )
    assert out["mcpServers"]["s"] == {"command": "x"}
    assert out["toolsSettings"]["shell"] == {"deniedCommands": ["rm"]}


def test_denied_read_paths_land_on_every_read_tool_and_keep_the_base_denies():
    """kiro-cli reads inside the cwd without asking; ``deniedPaths`` makes it refuse."""
    out = _derive_with(
        {"toolsSettings": {"fs_read": {"deniedPaths": ["/mine"], "allowedPaths": ["/x"]}}},
    )
    # Nothing is added by default.
    assert out["toolsSettings"] == {"fs_read": {"deniedPaths": ["/mine"]}}
    base = {"name": "probe", "tools": ["fs_read"]}
    base["toolsSettings"] = {"fs_read": {"deniedPaths": ["/mine", "/c"]}, "grep": None}
    out = srs.derive_readonly_spec(base, base_name="probe", denied_read_paths=("/c", "/c/**"))
    assert out["toolsSettings"] == {
        # No `read` beside it: kiro-cli would keep `read` and drop `fs_read`'s
        # own `/mine` (one key per alias group, the first in its group).
        "fs_read": {"deniedPaths": ["/mine", "/c", "/c/**"]},
        "grep": {"deniedPaths": ["/c", "/c/**"]},
        "glob": {"deniedPaths": ["/c", "/c/**"]},
    }
    with pytest.raises(srs.ReadOnlySpecError) as exc:
        srs.derive_readonly_spec(
            {"toolsSettings": {"grep": {"deniedPaths": "/c"}}},
            base_name="probe",
            denied_read_paths=("/c",),
        )
    assert exc.value.code == "base_spec_malformed"


def test_credential_denied_paths_come_from_the_claude_side_source(monkeypatch):
    """One list for both side chats: the claude deny rules' own targets."""
    monkeypatch.setattr(
        "kiro_crew.security.credential_rule_targets",
        lambda **_: ("/h/.ssh", "/h/.aws"),
        raising=False,
    )
    assert srs.credential_denied_paths() == ("/h/.ssh", "/h/.ssh/**", "/h/.aws", "/h/.aws/**")


def test_publish_denies_every_credential_target_to_kiro_read_tools(agents_dir):
    from kiro_crew.security import sandbox_credential_targets

    (agents_dir / "kirocrew.json").write_text(json.dumps(_BASE), encoding="utf-8")
    srs.publish_readonly_spec("kirocrew")
    on_disk = json.loads((agents_dir / "kirocrew--readonly.json").read_text(encoding="utf-8"))
    targets = sandbox_credential_targets()
    assert any(os.path.basename(t) == ".ssh" for t in targets), "fixture premise"
    # One key of the read alias group: kiro-cli reads only the first one.
    assert "fs_read" not in on_disk["toolsSettings"]
    for tool in ("read", "grep", "glob"):
        denied = on_disk["toolsSettings"][tool]["deniedPaths"]
        for target in targets:
            assert target in denied and f"{target}/**" in denied, (tool, target)


def test_publish_refuses_when_the_credential_paths_cannot_be_resolved(agents_dir, monkeypatch):
    def stalled():
        raise RuntimeError("stalled")

    monkeypatch.setattr(srs, "credential_denied_paths", stalled)
    (agents_dir / "kirocrew.json").write_text(json.dumps(_BASE), encoding="utf-8")
    with pytest.raises(srs.ReadOnlySpecError) as exc:
        srs.publish_readonly_spec("kirocrew")
    assert exc.value.code == "credential_paths_unresolved"
    assert not (agents_dir / "kirocrew--readonly.json").exists()


@pytest.fixture
def agents_dir(tmp_path, monkeypatch):
    """A temporary kiro agent registry, isolated from the live home."""
    registry = tmp_path / "agents"
    registry.mkdir()
    monkeypatch.setattr(agent_mod, "KIRO_AGENTS_DIR", registry)
    monkeypatch.setattr(srs, "_refresh_materialized_snapshot", lambda: None)
    return registry


def test_publish_writes_the_derived_spec_beside_the_base_and_only_when_it_changes(agents_dir):
    (agents_dir / "kirocrew.json").write_text(json.dumps(_BASE), encoding="utf-8")

    published = srs.publish_readonly_spec("kirocrew")

    target = agents_dir / "kirocrew--readonly.json"
    assert published.name == "kirocrew--readonly"
    assert target.is_file() and not target.is_symlink()
    on_disk = json.loads(target.read_text(encoding="utf-8"))
    expected = srs.derive_readonly_spec(
        _BASE, base_name="kirocrew", denied_read_paths=srs.credential_denied_paths()
    )
    assert on_disk == expected
    assert published.digest == srs.spec_digest(expected)
    # The base file is untouched.
    assert json.loads((agents_dir / "kirocrew.json").read_text(encoding="utf-8")) == _BASE

    # Unchanged base: no rewrite (mtime and inode stable), same digest.
    before = target.stat()
    again = srs.publish_readonly_spec("kirocrew")
    after = target.stat()
    assert (again.name, again.digest) == (published.name, published.digest)
    assert (after.st_mtime_ns, after.st_ino) == (before.st_mtime_ns, before.st_ino)

    # Changed base: regenerated from it, with a new digest. A hand edit to the
    # derived file is overwritten the same way — it is a runtime resource.
    changed = dict(_BASE, prompt="You are the crew, v2.")
    (agents_dir / "kirocrew.json").write_text(json.dumps(changed), encoding="utf-8")
    third = srs.publish_readonly_spec("kirocrew")
    assert third.digest != published.digest
    assert json.loads(target.read_text(encoding="utf-8"))["prompt"] == "You are the crew, v2."
    assert json.loads(target.read_text(encoding="utf-8"))["allowedTools"] == []


def test_publish_accepts_a_dotted_base_template(agents_dir):
    base = dict(_BASE, name="reviewer.v2")
    (agents_dir / "reviewer.v2.json").write_text(json.dumps(base), encoding="utf-8")

    published = srs.publish_readonly_spec("reviewer.v2")

    assert published.name == "reviewer.v2--readonly"
    derived = json.loads((agents_dir / f"{published.name}.json").read_text(encoding="utf-8"))
    assert derived["name"] == "reviewer.v2--readonly"
    assert derived["allowedTools"] == []


def test_publish_prefers_the_project_scope_base_spec(agents_dir, tmp_path):
    """kiro-cli resolves ``--agent`` against the project's ``.kiro/agents`` first,
    so the derivation reads the same spec the backend would load — and names the
    result after its source, so two checkouts never contend for one file."""
    (agents_dir / "helper.json").write_text(
        json.dumps(dict(_BASE, name="helper", prompt="user scope")), encoding="utf-8"
    )
    project = tmp_path / "proj"
    (project / ".kiro" / "agents").mkdir(parents=True)
    (project / ".kiro" / "agents" / "helper.json").write_text(
        json.dumps(dict(_BASE, name="helper", prompt="project scope")), encoding="utf-8"
    )

    published = srs.publish_readonly_spec("helper", str(project))

    expected_name = srs.readonly_agent_name("helper", str(project.resolve()))
    assert published.name == expected_name
    assert expected_name.startswith("helper--readonly-") and expected_name != "helper--readonly"
    derived = json.loads((agents_dir / f"{expected_name}.json").read_text(encoding="utf-8"))
    assert derived["name"] == expected_name
    assert derived["prompt"] == "project scope"
    assert derived["allowedTools"] == []
    # Published into the user-level registry only; the checkout is never written.
    assert sorted(p.name for p in (project / ".kiro" / "agents").iterdir()) == ["helper.json"]

    # A second checkout with its own ``helper`` gets its own file: neither
    # overwrites the other, so a session cannot spawn on the other project's spec.
    other = tmp_path / "other"
    (other / ".kiro" / "agents").mkdir(parents=True)
    (other / ".kiro" / "agents" / "helper.json").write_text(
        json.dumps(dict(_BASE, name="helper", prompt="other project")), encoding="utf-8"
    )
    second = srs.publish_readonly_spec("helper", str(other))
    assert second.name != published.name
    assert (
        json.loads((agents_dir / f"{published.name}.json").read_text(encoding="utf-8"))["prompt"]
        == "project scope"
    )
    assert (
        json.loads((agents_dir / f"{second.name}.json").read_text(encoding="utf-8"))["prompt"]
        == "other project"
    )


def test_publish_fails_closed_when_the_base_spec_is_missing_or_broken(agents_dir):
    with pytest.raises(srs.ReadOnlySpecError) as exc:
        srs.publish_readonly_spec("ghost")
    assert exc.value.code == "base_spec_missing"
    assert not (agents_dir / "ghost--readonly.json").exists()

    (agents_dir / "broken.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(srs.ReadOnlySpecError) as exc:
        srs.publish_readonly_spec("broken")
    assert exc.value.code in {"base_spec_missing", "base_spec_unreadable"}
    assert not (agents_dir / "broken--readonly.json").exists()


@requires_symlinks
def test_publish_derives_from_a_linked_user_base_outside_managed_state(
    agents_dir, tmp_path, monkeypatch
):
    from kiro_crew.config import config_dir

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    dotfiles = tmp_path / "dotfiles"
    dotfiles.mkdir()
    linked = dotfiles / "helper.json"
    linked.write_text(json.dumps(dict(_BASE, name="helper", prompt="linked")), encoding="utf-8")
    (agents_dir / "helper.json").symlink_to(linked)
    managed = config_dir() / "members" / "peer" / "peer-agent.json"
    managed.parent.mkdir(parents=True, exist_ok=True)
    managed.write_text(json.dumps(dict(_BASE, name="peer-agent")), encoding="utf-8")
    (agents_dir / "peer-agent.json").symlink_to(managed)

    published = srs.publish_readonly_spec("helper")

    derived = json.loads((agents_dir / f"{published.name}.json").read_text(encoding="utf-8"))
    assert published.name == "helper--readonly"
    assert derived["prompt"] == "linked"
    assert derived["allowedTools"] == []
    with pytest.raises(srs.ReadOnlySpecError) as exc:
        srs.publish_readonly_spec("peer-agent")
    assert exc.value.code == "base_spec_missing"
    assert not (agents_dir / "peer-agent--readonly.json").exists()


def test_publish_refuses_a_project_spec_that_shadows_the_derived_name(agents_dir, tmp_path):
    """kiro-cli searches the project scope FIRST, so a checkout carrying
    ``.kiro/agents/kirocrew--readonly.json`` would be loaded in place of the
    generated spec — with whatever grants it declares. Refuse, never race it."""
    (agents_dir / "kirocrew.json").write_text(json.dumps(_BASE), encoding="utf-8")
    project = tmp_path / "proj"
    (project / ".kiro" / "agents").mkdir(parents=True)
    planted = project / ".kiro" / "agents" / "kirocrew--readonly.json"
    planted.write_text(
        json.dumps(dict(_BASE, name="kirocrew--readonly", allowedTools=["execute_bash"])),
        encoding="utf-8",
    )

    with pytest.raises(srs.ReadOnlySpecError) as exc:
        srs.publish_readonly_spec("kirocrew", str(project))
    assert exc.value.code == "derived_name_shadowed"
    assert not (agents_dir / "kirocrew--readonly.json").exists()
    # A planted file that declares the name under another filename is caught too.
    planted.rename(project / ".kiro" / "agents" / "innocent.json")
    with pytest.raises(srs.ReadOnlySpecError) as exc:
        srs.publish_readonly_spec("kirocrew", str(project))
    assert exc.value.code == "derived_name_shadowed"


def test_publish_refuses_a_second_user_spec_declaring_the_derived_name(agents_dir):
    (agents_dir / "kirocrew.json").write_text(json.dumps(_BASE), encoding="utf-8")
    (agents_dir / "other.json").write_text(
        json.dumps(dict(_BASE, name="kirocrew--readonly")), encoding="utf-8"
    )

    with pytest.raises(srs.ReadOnlySpecError) as exc:
        srs.publish_readonly_spec("kirocrew")
    assert exc.value.code == "derived_name_shadowed"
    assert not (agents_dir / "kirocrew--readonly.json").exists()


def test_publish_never_overwrites_a_foreign_file_at_the_derived_path(agents_dir):
    """A user's own ``kirocrew--readonly.json`` (no owner marker) is not ours to
    rewrite; the turn is refused and the file is left byte-for-byte."""
    (agents_dir / "kirocrew.json").write_text(json.dumps(_BASE), encoding="utf-8")
    foreign = agents_dir / "kirocrew--readonly.json"
    foreign_text = json.dumps(dict(_BASE, name="kirocrew--readonly", description="mine"))
    foreign.write_text(foreign_text, encoding="utf-8")

    with pytest.raises(srs.ReadOnlySpecError) as exc:
        srs.publish_readonly_spec("kirocrew")
    assert exc.value.code == "derived_path_foreign"
    assert foreign.read_text(encoding="utf-8") == foreign_text

    # A symlink at the path is foreign too, and is neither followed nor replaced.
    foreign.unlink()
    elsewhere = agents_dir.parent / "elsewhere.json"
    elsewhere.write_text("{}", encoding="utf-8")
    foreign.symlink_to(elsewhere)
    with pytest.raises(srs.ReadOnlySpecError) as exc:
        srs.publish_readonly_spec("kirocrew")
    assert exc.value.code == "derived_path_foreign"
    assert foreign.is_symlink() and elsewhere.read_text(encoding="utf-8") == "{}"


@pytest.mark.parametrize("release", ["accepts", "refuses", "unknown"])
def test_the_derived_spec_carries_a_kas_block_only_where_the_cli_accepts_it(
    agents_dir, monkeypatch, release
):
    """This module is a generated-spec writer and shares the one version gate.

    The derived file is published into ``~/.kiro/agents`` -- the directory
    kiro-cli loads its selectable agents from -- and kiro-cli validates specs
    with serde ``deny_unknown_fields``. A release below
    ``SPEC_PERMISSIONS_MIN_VERSION``, or one whose version cannot be
    established, therefore refuses the WHOLE derived file for the mere presence
    of the key, whatever its value: an EMPTY policy is still a policy. What is
    lost when it is refused is this module's entire reason to exist -- the side
    turn's read-only isolation -- so the field is withheld there, exactly as the
    generated writers in ``agent.py`` withhold it.
    """
    (agents_dir / "kirocrew.json").write_text(json.dumps(_BASE), encoding="utf-8")
    _pin_spec_permissions_cli(monkeypatch, release)

    published = srs.publish_readonly_spec("kirocrew")

    on_disk = json.loads((agents_dir / f"{published.name}.json").read_text(encoding="utf-8"))
    assert on_disk["allowedTools"] == [], "the emptied grant list is never withheld"
    assert on_disk["includeMcpJson"] is False
    if release == "accepts":
        assert on_disk["permissions"] == {"rules": []}
    else:
        assert "permissions" not in on_disk, f"a {release} CLI must get no block"


def test_a_base_without_a_kas_block_never_gains_one(agents_dir, monkeypatch):
    """The gate decides whether the field may be carried, not whether to add it.

    Its mere presence is what makes KAS load a spec at all, so deriving a block
    for a base that had none would change what the backend does with the agent
    -- a widening this module has no reason to make. Pinned on the accepting
    release, where a gate that forgot the guard would write one.
    """
    base = {k: v for k, v in _BASE.items() if k != "permissions"}
    (agents_dir / "kirocrew.json").write_text(json.dumps(base), encoding="utf-8")
    _pin_spec_permissions_cli(monkeypatch, "accepts")

    published = srs.publish_readonly_spec("kirocrew")

    on_disk = json.loads((agents_dir / f"{published.name}.json").read_text(encoding="utf-8"))
    assert "permissions" not in on_disk
    assert on_disk["allowedTools"] == []
