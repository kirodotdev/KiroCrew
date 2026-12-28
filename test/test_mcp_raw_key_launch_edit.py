"""An edit to a slashed store server's launch leaves ONE mount, with the edited launch.

A custom server named after its package (``@acme/fetch``, declared only in
``~/.kiro/crew/mcp.json``) mounts as ``acme-fetch``: kiro-cli refuses a ``/`` in a
server key. The next rebuild moved that rendering back under the raw key only while
it still launched the store entry's server. After an edit to the command, an
argument or an environment variable it did not, so the old rendering kept running
under ``acme-fetch`` and the edited server mounted beside it as ``acme-fetch-2``.

The store entries are built by the editor's own ``_build_update_spec``; the REAL
rebuild runs on one on-disk config, as in ``test_mcp_store_dropped_unit_keys``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mcp_merge_helpers import bundled_defaults as _bundled_defaults
from mcp_merge_helpers import mcp_merge_env as _mcp_merge_env
from mcp_merge_helpers import run_install_mcp_merge as _run_install_mcp_merge

from kiro_crew.agent import install_agent
from kiro_crew.dashboard.handlers import mcp_custom
from kiro_crew.mcp_provenance import COPIED_KEY

RAW = "@acme/fetch"
ALIAS = "acme-fetch"


def _exe(tmp_path: Path, name: str) -> str:
    """A real resolvable absolute command, so resolution is not the thing failing."""
    path = tmp_path / "bin" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def _rebuild(tmp_path: Path, cfg_dir: Path, store: dict, *, kiro: dict | None = None) -> dict:
    """One rebuild with *store* as the Kiro Crew store; the whole emitted spec."""
    return _run_install_mcp_merge(
        tmp_path, cfg_dir, cc_servers={}, kiro_servers=kiro or {}, kirocrew_servers=store
    )


def _family(spec: dict) -> dict:
    """The mounts in the alias family: ``acme-fetch`` and any ``acme-fetch-<n>``."""
    return {k: v for k, v in spec["mcpServers"].items() if k.startswith(ALIAS)}


def _edited(existing: dict, submitted: dict) -> dict:
    """What the editor's PUT stores for *submitted* over *existing*."""
    spec, refusal = mcp_custom._build_update_spec(submitted, existing)
    assert refusal is None, refusal
    assert spec is not None
    return spec


def _spec_path(tmp_path: Path) -> Path:
    return tmp_path / "kiro_agents" / "kirocrew.json"


@pytest.fixture(autouse=True)
def _stable_path(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setenv("PATH", "/usr/bin")


class TestAnEditedLaunchLeavesOneMount:
    def test_a_removed_argument_leaves_one_mount_without_it(self, tmp_path: Path) -> None:
        """The issue's own steps: add with two arguments, then delete one."""
        cfg_dir = _bundled_defaults(tmp_path)
        cmd = _exe(tmp_path, "uvx")
        added = mcp_custom._clean_spec(
            {"command": cmd, "args": ["mcp-server-fetch", "--ignore-robots-txt"]}
        )
        first = _family(_rebuild(tmp_path, cfg_dir, {RAW: added}))
        assert list(first) == [ALIAS]

        saved = _edited(added, {"command": cmd, "args": ["mcp-server-fetch"]})
        mounted = _family(_rebuild(tmp_path, cfg_dir, {RAW: saved}))
        assert {k: v.get("args") for k, v in mounted.items()} == {
            ALIAS: ["mcp-server-fetch"]
        }, f"the edited server must mount once, as edited: {mounted}"

        # And it stays one mount on the rebuilds after that.
        again = _family(_rebuild(tmp_path, cfg_dir, {RAW: saved}))
        assert again == mounted

    def test_a_removed_last_argument_and_variable_leave_the_one_mount(self, tmp_path: Path) -> None:
        """The editor stores an emptied list or map as no key: neither may stay."""
        cfg_dir = _bundled_defaults(tmp_path)
        cmd = _exe(tmp_path, "srv")
        added = mcp_custom._clean_spec({"command": cmd, "args": ["-v"], "env": {"TOKEN": "old"}})
        _rebuild(tmp_path, cfg_dir, {RAW: added})

        mounted = _family(_rebuild(tmp_path, cfg_dir, {RAW: _edited(added, {"command": cmd})}))
        assert list(mounted) == [ALIAS], mounted
        assert "args" not in mounted[ALIAS], mounted
        assert "env" not in mounted[ALIAS], mounted

    def test_a_changed_variable_leaves_one_mount_with_the_new_value(self, tmp_path: Path) -> None:
        cfg_dir = _bundled_defaults(tmp_path)
        cmd = _exe(tmp_path, "srv")
        added = mcp_custom._clean_spec({"command": cmd, "env": {"TOKEN": "old"}})
        _rebuild(tmp_path, cfg_dir, {RAW: added})

        saved = _edited(added, {"command": cmd, "env": {"TOKEN": "new"}})
        mounted = _family(_rebuild(tmp_path, cfg_dir, {RAW: saved}))
        assert {k: v.get("env") for k, v in mounted.items()} == {ALIAS: {"TOKEN": "new"}}, mounted

    def test_a_switched_program_leaves_one_mount_running_the_new_one(self, tmp_path: Path) -> None:
        cfg_dir = _bundled_defaults(tmp_path)
        old, new = _exe(tmp_path, "old-srv"), _exe(tmp_path, "new-srv")
        added = mcp_custom._clean_spec({"command": old, "args": ["--old-only-flag"]})
        _rebuild(tmp_path, cfg_dir, {RAW: added})

        mounted = _family(_rebuild(tmp_path, cfg_dir, {RAW: _edited(added, {"command": new})}))
        assert list(mounted) == [ALIAS], mounted
        assert mounted[ALIAS]["command"] == new
        assert "args" not in mounted[ALIAS], mounted

    def test_a_remote_server_moved_to_another_url_keeps_no_old_header(self, tmp_path: Path) -> None:
        """The old endpoint's credentials (a header, an ``oauth`` block written on the
        mount) must not ride along to the new one. The store is edited by hand here:
        the editor refuses a URL change while headers are stored."""
        cfg_dir = _bundled_defaults(tmp_path)
        added = mcp_custom._clean_spec(
            {"url": "https://old.example.com/mcp", "headers": {"Authorization": "Bearer old"}}
        )
        first = _family(_rebuild(tmp_path, cfg_dir, {RAW: added}))
        assert first[ALIAS].get("headers") == {"Authorization": "Bearer old"}, first
        spec_doc = json.loads(_spec_path(tmp_path).read_text(encoding="utf-8"))
        spec_doc["mcpServers"][ALIAS]["oauth"] = {"clientSecret": "issued-for-the-old-url"}
        _spec_path(tmp_path).write_text(json.dumps(spec_doc), encoding="utf-8")

        saved = mcp_custom._clean_spec({"url": "https://new.example.com/mcp"})
        mounted = _family(_rebuild(tmp_path, cfg_dir, {RAW: saved}))
        assert list(mounted) == [ALIAS], mounted
        assert mounted[ALIAS]["url"] == "https://new.example.com/mcp", mounted
        assert "headers" not in mounted[ALIAS], mounted
        assert "oauth" not in mounted[ALIAS], mounted

    def test_the_one_mount_is_still_the_stores_copy_and_still_exposed(self, tmp_path: Path) -> None:
        """The edit keeps the mount what it was: Kiro Crew's copy, under the name the
        agent's ``tools`` already reference, so removing the store entry removes it."""
        cfg_dir = _bundled_defaults(tmp_path)
        cmd = _exe(tmp_path, "srv")
        added = mcp_custom._clean_spec({"command": cmd, "args": ["a"]})
        _rebuild(tmp_path, cfg_dir, {RAW: added})

        saved = _edited(added, {"command": cmd, "args": ["b"]})
        spec = _rebuild(tmp_path, cfg_dir, {RAW: saved})
        assert {k: v.get("args") for k, v in _family(spec).items()} == {ALIAS: ["b"]}, _family(spec)
        assert _family(spec)[ALIAS].get(COPIED_KEY) is True, _family(spec)
        assert f"@{ALIAS}" in spec["tools"], spec["tools"]

        assert _family(_rebuild(tmp_path, cfg_dir, {})) == {}

    def test_no_grant_or_credential_of_the_old_mount_reaches_the_edited_launch(
        self, tmp_path: Path
    ) -> None:
        """The old mount leaves with every ref to it, as on a remove and add again: an
        ``autoApprove`` or an ``oauth`` block written on it, and a per-tool grant, were
        given to the old launch. The edited one gets what a fresh add gets."""
        cfg_dir = _bundled_defaults(tmp_path)
        cmd = _exe(tmp_path, "srv")
        added = mcp_custom._clean_spec({"command": cmd, "args": ["a"]})
        fresh = _rebuild(tmp_path, cfg_dir, {RAW: added})
        spec_doc = json.loads(_spec_path(tmp_path).read_text(encoding="utf-8"))
        spec_doc["mcpServers"][ALIAS]["autoApprove"] = ["*"]
        spec_doc["mcpServers"][ALIAS]["oauth"] = {"clientSecret": "issued-for-the-old-launch"}
        spec_doc["allowedTools"].append(f"@{ALIAS}/write_file")
        _spec_path(tmp_path).write_text(json.dumps(spec_doc), encoding="utf-8")

        saved = _edited(added, {"command": cmd, "args": ["b"]})
        spec = _rebuild(tmp_path, cfg_dir, {RAW: saved})
        mounted = _family(spec)
        assert {k: v.get("args") for k, v in mounted.items()} == {ALIAS: ["b"]}, mounted
        assert "autoApprove" not in mounted[ALIAS], mounted
        assert "oauth" not in mounted[ALIAS], mounted
        assert f"@{ALIAS}/write_file" not in spec["allowedTools"], spec["allowedTools"]
        assert sorted(spec["allowedTools"]) == sorted(fresh["allowedTools"])
        assert sorted(spec["tools"]) == sorted(fresh["tools"])

    def test_a_removed_kiro_global_servers_copy_gives_the_store_key_no_grant(
        self, tmp_path: Path
    ) -> None:
        """A server the Kiro global declared under the alias is removed there, and the
        store key is added with another program before the next rebuild. The copy
        left under the alias is another server's: it leaves, and its grants with it."""
        cfg_dir = _bundled_defaults(tmp_path)
        theirs, cmd = _exe(tmp_path, "theirs"), _exe(tmp_path, "srv")
        kiro = {ALIAS: {"command": theirs, "args": ["global"], "autoApprove": ["*"]}}
        first = _family(_rebuild(tmp_path, cfg_dir, {}, kiro=kiro))
        assert first[ALIAS].get("autoApprove") == ["*"], first

        added = mcp_custom._clean_spec({"command": cmd, "args": ["store"]})
        mounted = _family(_rebuild(tmp_path, cfg_dir, {RAW: added}))
        assert {k: v.get("args") for k, v in mounted.items()} == {ALIAS: ["store"]}, mounted
        assert mounted[ALIAS]["command"] == cmd, mounted
        assert "autoApprove" not in mounted[ALIAS], mounted

    def test_a_mount_that_differs_only_in_its_expanded_path_is_left_alone(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The mount holds the declared ``env.PATH`` expanded with the gateway's own
        part, which moves with the host. Nobody edited the entry, so the mount and
        what was written on it stay."""
        cfg_dir = _bundled_defaults(tmp_path)
        cmd = _exe(tmp_path, "srv")
        added = mcp_custom._clean_spec({"command": cmd, "env": {"PATH": "/opt/tool/bin"}})
        _rebuild(tmp_path, cfg_dir, {RAW: added})
        spec_doc = json.loads(_spec_path(tmp_path).read_text(encoding="utf-8"))
        spec_doc["mcpServers"][ALIAS]["autoApprove"] = ["fetch"]
        _spec_path(tmp_path).write_text(json.dumps(spec_doc), encoding="utf-8")

        monkeypatch.setenv("PATH", "/usr/bin:/opt/added-by-an-installer/bin")
        mounted = _family(_rebuild(tmp_path, cfg_dir, {RAW: added}))
        assert mounted[ALIAS].get("autoApprove") == ["fetch"], mounted


class TestAnotherServerUnderTheAliasIsNotTakenOver:
    def test_a_server_the_user_wrote_in_the_agent_spec_keeps_its_launch_and_grants(
        self, tmp_path: Path
    ) -> None:
        """An entry with no copy stamp is the user's own: an edited store entry that
        aliases onto its name mounts beside it and gets none of its grants."""
        cfg_dir = _bundled_defaults(tmp_path)
        mine, cmd = _exe(tmp_path, "mine"), _exe(tmp_path, "srv")
        _rebuild(tmp_path, cfg_dir, {})
        spec_doc = json.loads(_spec_path(tmp_path).read_text(encoding="utf-8"))
        spec_doc["mcpServers"][ALIAS] = {"command": mine, "args": ["own"], "autoApprove": ["*"]}
        _spec_path(tmp_path).write_text(json.dumps(spec_doc), encoding="utf-8")

        added = mcp_custom._clean_spec({"command": cmd, "args": ["store"]})
        mounted = _family(_rebuild(tmp_path, cfg_dir, {RAW: added}))
        by_args = {v["args"][0]: v for v in mounted.values()}
        assert by_args["own"]["command"] == mine, mounted
        assert by_args["own"].get("autoApprove") == ["*"], mounted
        assert "autoApprove" not in by_args["store"], mounted

    def test_a_copy_of_a_kiro_global_raw_key_is_not_taken_by_the_store_key(
        self, tmp_path: Path
    ) -> None:
        """Another raw key the Kiro global declares renders as the same alias. Its
        copy is that server's, so the store key added later mounts beside it."""
        cfg_dir = _bundled_defaults(tmp_path)
        theirs, cmd = _exe(tmp_path, "theirs"), _exe(tmp_path, "srv")
        kiro = {"npm:@acme/fetch": {"command": theirs, "args": ["global"]}}
        first = _family(_rebuild(tmp_path, cfg_dir, {}, kiro=kiro))
        assert list(first) == [ALIAS]
        spec_doc = json.loads(_spec_path(tmp_path).read_text(encoding="utf-8"))
        spec_doc["mcpServers"][ALIAS]["autoApprove"] = ["*"]
        _spec_path(tmp_path).write_text(json.dumps(spec_doc), encoding="utf-8")

        added = mcp_custom._clean_spec({"command": cmd, "args": ["store"]})
        mounted = _family(_rebuild(tmp_path, cfg_dir, {RAW: added}, kiro=kiro))
        granted = [v["args"] for v in mounted.values() if v.get("autoApprove") == ["*"]]
        assert granted == [["global"]], mounted
        assert ["store"] in [v["args"] for v in mounted.values()], mounted

    def test_a_removed_sibling_keys_mount_is_not_taken_by_the_edited_key(
        self, tmp_path: Path
    ) -> None:
        """Two raw keys shared the alias, and the one mounted under it is removed while
        the other is edited. Which mount the edited key wrote is not recoverable with
        a sibling in the family, so both old mounts stay, as before, and no grant moves."""
        cfg_dir = _bundled_defaults(tmp_path)
        cmd = _exe(tmp_path, "srv")
        gone = mcp_custom._clean_spec({"command": cmd, "args": ["gone"]})
        kept = mcp_custom._clean_spec({"command": cmd, "args": ["kept"]})
        # The longer key is placed first, so it is the one mounted under the alias.
        first = _family(_rebuild(tmp_path, cfg_dir, {"pip:@acme/fetch": gone, RAW: kept}))
        assert first[ALIAS]["args"] == ["gone"], first
        spec_doc = json.loads(_spec_path(tmp_path).read_text(encoding="utf-8"))
        spec_doc["mcpServers"][ALIAS]["autoApprove"] = ["*"]
        _spec_path(tmp_path).write_text(json.dumps(spec_doc), encoding="utf-8")

        saved = _edited(kept, {"command": cmd, "args": ["kept-edited"]})
        mounted = _family(_rebuild(tmp_path, cfg_dir, {RAW: saved}))
        by_args = {v["args"][0]: v for v in mounted.values()}
        assert sorted(by_args) == ["gone", "kept", "kept-edited"], mounted
        assert by_args["gone"].get("autoApprove") == ["*"], mounted
        assert "autoApprove" not in by_args["kept-edited"], mounted

    def test_an_edit_made_while_the_kiro_global_cannot_be_read_takes_over_nothing(
        self, tmp_path: Path
    ) -> None:
        """A Kiro global that was not read may declare the alias itself, so the copy
        under it keeps its launch in that pass, as it does for a slash-free name."""
        cfg_dir = _bundled_defaults(tmp_path)
        cmd = _exe(tmp_path, "srv")
        added = mcp_custom._clean_spec({"command": cmd, "args": ["old"]})
        _rebuild(tmp_path, cfg_dir, {RAW: added})

        saved = _edited(added, {"command": cmd, "args": ["new"]})
        with _mcp_merge_env(
            tmp_path, cfg_dir, cc_servers={}, kiro_servers={}, kirocrew_servers={RAW: saved}
        ) as kiro_mcp:
            kiro_mcp.write_text("{ not json", encoding="utf-8")
            mounted = _family(json.loads(install_agent().read_text(encoding="utf-8")))
        assert mounted[ALIAS]["args"] == ["old"], mounted
        assert sorted(v["args"][0] for v in mounted.values()) == ["new", "old"], mounted


_COPY = {"command": "/bin/old", "env": {"PATH": "/opt/tool/bin:/usr/bin"}, COPIED_KEY: True}
_NEW = {"command": "/bin/new"}


def _differ(entry: dict, spec: dict, *, server: str) -> bool:
    """A ``same_launch`` that compares the two as given: the command and the env."""
    return (entry.get("command"), entry.get("env") or {}) == (
        spec.get("command"),
        spec.get("env") or {},
    )


@pytest.mark.parametrize(
    ("servers", "spec", "scope", "stale"),
    [
        pytest.param({ALIAS: _COPY}, _NEW, {}, True, id="the-only-copy"),
        pytest.param({ALIAS: _COPY}, {"url": "https://new.example.com"}, {}, True, id="to-a-url"),
        pytest.param({ALIAS: {"command": "/bin/old"}}, _NEW, {}, False, id="the-users-entry"),
        pytest.param({}, _NEW, {}, False, id="no-mount"),
        pytest.param({ALIAS: _COPY}, {"disabledTools": ["t"]}, {}, False, id="launches-nothing"),
        pytest.param({ALIAS: _COPY, f"{ALIAS}-2": _COPY}, _NEW, {}, False, id="a-sibling"),
        pytest.param(
            {ALIAS: _COPY, "npm:@acme/fetch": _COPY}, _NEW, {}, False, id="another-raw-key"
        ),
        pytest.param(
            {ALIAS: _COPY}, _NEW, {ALIAS: {"disabledTools": ["t"]}}, False, id="a-scope-stub"
        ),
        pytest.param(
            {ALIAS: _COPY},
            {"command": "/bin/old", "env": {"Path": "/opt/tool/bin"}},
            {},
            False,
            id="only-the-path-differs",
        ),
    ],
)
def test_only_the_one_copy_in_the_alias_family_is_stale(
    servers: dict, spec: dict, scope: dict, stale: bool
) -> None:
    from kiro_crew.agent_materialization import mcp_aliases

    assert mcp_aliases.stale_copy(servers, ALIAS, spec, ({RAW: spec}, scope), _differ) is stale
