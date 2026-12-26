"""Per-turn, per-broadcast and per-boot work answered from a memo, without changing an answer.

Each memo below sits on a path that runs several times a turn or on every slots
broadcast with the GIL held (on the event loop, for the preview): the skills off
switch rebuilt the whole config per catalog read, the disabled-app filter resolved
real paths for every skill per read, and every slot's last-message preview hashed
the whole message. Gateway boot rebuilt it once per builtin app for the adoption
markers and once per clone-host check for the registry list. Each test pins both
halves: the repeated call skips the work, and a change to any input the answer
depends on is still seen.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from redaction_structured_cases import github_classic
from skills_helpers import _settled

from conftest import make_dir_link
from kiro_crew import platform_compat, skill_trust
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config import paths
from kiro_crew.config.loader import KiroCrewConfig

# A GitHub token with a valid checksum, which the plan redacts. An AWS key ID
# stays visible as an identifier, so it cannot show that a value is redacted.
_SECRET_TOKEN = github_classic(seed=37)


@pytest.fixture
def data_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    home = tmp_path / "data-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(paths, "_resolved_home", None, raising=False)
    from kiro_crew.config import load_memo

    load_memo.forget()
    yield home
    load_memo.forget()


def _write_switch(home: Path, enabled: bool) -> None:
    config = home / "config.json"
    data = json.loads(config.read_text()) if config.exists() else {}
    data.setdefault("skills", {})["project_skills_enabled"] = enabled
    staged = home / "config.json.tmp"
    staged.write_text(json.dumps(data))
    replace_with_retry(staged, config)


def _count_rebuilds(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Count full config rebuilds, leaving the real ``load`` bound (the memo only
    answers for the real loader; a replaced one is called every time)."""
    rebuilds: list[int] = []
    real = KiroCrewConfig._load_resolved.__func__

    def counting(cls):
        rebuilds.append(1)
        return real(cls)

    monkeypatch.setattr(KiroCrewConfig, "_load_resolved", classmethod(counting))
    return rebuilds


class TestProjectSkillsSwitch:
    def test_an_unchanged_config_is_read_once(self, data_home, monkeypatch):
        _write_switch(data_home, True)
        # The first load may write normalized fields back, which is a change to the
        # file; from then on the file is what this memo sees on every ask.
        assert skill_trust._project_skills_enabled() is True
        assert skill_trust._project_skills_enabled() is True
        rebuilds = _count_rebuilds(monkeypatch)
        assert [skill_trust._project_skills_enabled() for _ in range(5)] == [True] * 5
        assert rebuilds == []

    def test_a_replaced_loader_is_called_every_time(self, data_home, monkeypatch):
        calls = []

        def double(cls):
            calls.append(1)
            config = KiroCrewConfig()
            config.skills.project_skills_enabled = len(calls) % 2 == 1
            return config

        monkeypatch.setattr(KiroCrewConfig, "load", classmethod(double))
        assert [skill_trust._project_skills_enabled() for _ in range(3)] == [True, False, True]

    def test_an_edited_config_is_read_again(self, data_home):
        _write_switch(data_home, True)
        assert skill_trust._project_skills_enabled() is True
        _write_switch(data_home, False)
        assert skill_trust._project_skills_enabled() is False

    def test_a_failed_read_is_not_remembered(self, data_home, monkeypatch):
        _write_switch(data_home, True)

        def broken(cls):
            raise OSError("unreadable")

        with monkeypatch.context() as mp:
            mp.setattr(KiroCrewConfig, "load", classmethod(broken))
            assert skill_trust._project_skills_enabled() is False
        assert skill_trust._project_skills_enabled() is True

    def test_defaults_from_a_partial_read_are_not_remembered(self, data_home, monkeypatch):
        """A present file that did not read whole falls back to defaults with
        an unchanged stat fingerprint; that answer must not outlive the fault."""
        _write_switch(data_home, True)
        assert skill_trust._project_skills_enabled() is True
        from kiro_crew.config import load_memo, loader
        from kiro_crew.config.validation import _CONFIG_CACHE

        load_memo.forget()
        _CONFIG_CACHE.clear()
        real_read = loader.read_config_text

        def flaky(path, *a, **k):
            raise OSError("sharing violation")

        # Through the facade, which carries the patch to every owner that binds it.
        with monkeypatch.context() as mp:
            mp.setattr(loader, "read_config_text", flaky)
            # An unreadable file leaves the switch off: the load fails closed.
            assert skill_trust._project_skills_enabled() is False
        assert loader.read_config_text is real_read
        assert skill_trust._project_skills_enabled() is True


def _write_agent(home: Path, **fields: float) -> None:
    config = home / "config.json"
    data = json.loads(config.read_text()) if config.exists() else {}
    data.setdefault("agent", {}).update(fields)
    staged = home / "config.json.tmp"
    staged.write_text(json.dumps(data))
    replace_with_retry(staged, config)


class TestTurnTimeouts:
    """The three config reads every turn dispatch makes, two of them on the loop."""

    def test_repeated_dispatch_reads_do_not_rebuild_the_config(self, data_home, monkeypatch):
        from kiro_crew.acp.client_timeouts import resolve_prompt_timeout
        from kiro_crew.dashboard import turn_dispatch

        _write_agent(data_home, chat_turn_timeout_secs=3600, soft_stop_budget_secs=5)
        # The first load may write normalized fields back (a change to the file);
        # after the file settles, every read is answered from the memo.
        for _ in range(2):
            first = (
                turn_dispatch.chat_turn_timeout_secs(),
                turn_dispatch.native_cancel_ack_timeout_secs(),
                resolve_prompt_timeout(),
            )
        loads = _count_rebuilds(monkeypatch)
        for _ in range(5):
            assert (
                turn_dispatch.chat_turn_timeout_secs(),
                turn_dispatch.native_cancel_ack_timeout_secs(),
                resolve_prompt_timeout(),
            ) == first
        assert loads == []
        assert first[:2] == (3600.0, 5.0)

    def test_an_edited_turn_ceiling_is_read_again(self, data_home):
        from kiro_crew.dashboard import turn_dispatch

        _write_agent(data_home, chat_turn_timeout_secs=3600)
        assert turn_dispatch.chat_turn_timeout_secs() == 3600.0
        _write_agent(data_home, chat_turn_timeout_secs=1800)
        assert turn_dispatch.chat_turn_timeout_secs() == 1800.0

    def test_an_unreadable_config_falls_back_every_time(self, data_home, monkeypatch):
        from kiro_crew.constants import CHAT_TURN_TIMEOUT
        from kiro_crew.dashboard import turn_dispatch

        def broken(cls):
            raise OSError("unreadable")

        monkeypatch.setattr(KiroCrewConfig, "load", classmethod(broken))
        assert turn_dispatch.chat_turn_timeout_secs() == CHAT_TURN_TIMEOUT
        assert turn_dispatch.chat_turn_timeout_secs() == CHAT_TURN_TIMEOUT


def _set_remote_dispatch(on: bool) -> None:
    """Write the switch the way the gateway's own config writers do."""
    from kiro_crew.config.loader_document import update_config_locked

    def mutate(doc: dict) -> dict:
        doc.setdefault("work_ledger", {})["remote_dispatch"] = on
        return doc

    update_config_locked(mutate=mutate)


class TestRemoteDispatchSwitch:
    """The work tool server reads it on every ``work_report``; the gateway on every
    report, ledger write, wake push and patrol tick."""

    def test_repeated_reads_do_not_rebuild_the_config(self, data_home, monkeypatch):
        from kiro_crew import mcp_work, work_preview

        _set_remote_dispatch(False)
        report = {"status": "progress", "summary": "step 2 of 5 done"}
        for _ in range(2):
            mcp_work._validate_args("work_report", dict(report))
        rebuilds = _count_rebuilds(monkeypatch)
        for _ in range(5):
            mcp_work._validate_args("work_report", dict(report))
            assert work_preview.remote_dispatch() is False
        assert rebuilds == []

    def test_a_changed_switch_is_seen_on_the_next_read(self, data_home):
        from kiro_crew import work_preview

        _set_remote_dispatch(False)
        assert work_preview.remote_dispatch() is False
        _set_remote_dispatch(True)
        assert work_preview.remote_dispatch() is True
        _set_remote_dispatch(False)
        assert work_preview.remote_dispatch() is False


def _write_file(path: Path, data: dict) -> None:
    staged = path.with_name(path.name + ".tmp")
    staged.write_text(json.dumps(data))
    replace_with_retry(staged, path)


def _marker(state: str) -> dict:
    return {
        "state": state,
        "repository": "https://github.com/example/app-one.git",
        "commit": "a" * 40,
        "addedName": False,
        "setRepository": False,
        "removedLocal": False,
    }


class TestBootPathReads:
    """Gateway boot asks these once per builtin app and once per clone-host check."""

    def test_adoption_markers_are_built_once_per_config_change(self, data_home, monkeypatch):
        from kiro_crew.apps.builtin_adoption_state import read_adoption_markers

        # Overlay only, so the marker comes from the effective config, not the base file.
        overlay = data_home / "config.local.json"
        _write_file(overlay, {"agent": {"apps_builtin_adoption": {"app-one": _marker("granting")}}})
        for _ in range(2):
            assert read_adoption_markers()["app-one"]["state"] == "granting"
        rebuilds = _count_rebuilds(monkeypatch)
        for _ in range(5):
            markers = read_adoption_markers()
            assert markers["app-one"]["state"] == "granting"
            markers["app-one"]["state"] = "adopted"  # a caller's edit stays its own
        assert rebuilds == []
        _write_file(overlay, {"agent": {"apps_builtin_adoption": {"app-one": _marker("adopted")}}})
        assert read_adoption_markers()["app-one"]["state"] == "adopted"

    def test_registries_are_built_once_per_config_change(self, data_home, monkeypatch):
        from kiro_crew.apps.registry_pipeline.sources import _effective_registries

        repo = "https://git.example.com/team/apps.git"
        _write_file(data_home / "config.json", {"registries": [{"name": "team", "repo": repo}]})
        for _ in range(2):
            assert [reg.repo for reg in _effective_registries()] == [repo]
        rebuilds = _count_rebuilds(monkeypatch)
        for _ in range(5):
            rows = _effective_registries()
            assert [reg.repo for reg in rows] == [repo]
            rows[0].repo = "https://git.example.com/other/apps.git"  # stays this caller's
        assert rebuilds == []
        moved = "https://git.example.com/moved/apps.git"
        _write_file(data_home / "config.json", {"registries": [{"name": "team", "repo": moved}]})
        assert [reg.repo for reg in _effective_registries()] == [moved]

    def test_execution_grants_are_built_once_per_config_change(self, data_home, monkeypatch):
        from kiro_crew.apps import execution

        repo = "https://github.com/example/app-one.git"
        grants = {
            "apps_allow_third_party": True,
            "apps_trusted": ["app-one", "app-two"],
            "apps_trusted_repositories": {"app-one": repo},
            "apps_trusted_local": ["app-two"],
        }
        _write_file(data_home / "config.json", {"agent": grants})

        def answers() -> tuple:
            return (
                execution.third_party_execution_allowed(),
                execution.trusted_app_names(),
                execution.trusted_app_repository("app-one"),
                execution.trusted_local_app_names(),
            )

        expected = (True, frozenset({"app-one", "app-two"}), repo, frozenset({"app-two"}))
        for _ in range(2):
            assert answers() == expected
        rebuilds = _count_rebuilds(monkeypatch)
        for _ in range(5):
            assert answers() == expected
        assert rebuilds == []
        execution._trust_settings()["names"].clear()  # stays this caller's
        assert answers() == expected
        _write_file(data_home / "config.json", {"agent": {"apps_trusted": ["app-two"]}})
        assert answers() == (False, frozenset({"app-two"}), "", frozenset())


def _skill(root: Path, key: str, *, body: str = "body") -> None:
    path = root / key / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nname: {key}\ndescription: d\n---\n{body}\n", encoding="utf-8")


class TestVisibleRows:
    def _loader(self, tmp_path, monkeypatch, opened):
        from kiro_crew.skills import SkillsLoader

        root = tmp_path / "skills"
        _skill(root, "app-one/kept")
        _skill(root, "app-two/hidden")
        # Settled: a cold catalog answers [] once its 2 s budget runs out, which a
        # loaded Windows runner can reach before these two skills are listed.
        loader = _settled(opened(SkillsLoader(skills_path=root, install_builtins=False)))
        monkeypatch.setattr(loader, "_get_disabled_app_names", lambda: frozenset({"app-two"}))
        resolved = []
        real = loader._owning_app

        def counting(name, skill_file, within=None):
            resolved.append(name)
            return real(name, skill_file, within)

        monkeypatch.setattr(loader, "_owning_app", counting)
        return loader, resolved

    def test_the_rows_are_listed_however_slow_the_first_walk(self, tmp_path, monkeypatch, opened):
        from kiro_crew import skills as sk

        # A walk that outlasts the cold budget, as on a loaded Windows runner.
        monkeypatch.setattr(sk, "_COLD_CATALOG_WAIT_SECS", 0.0)
        loader, _resolved = self._loader(tmp_path, monkeypatch, opened)
        assert [name for name, _p, _w in loader._iter_visible()] == ["app-one/kept"]

    def test_the_same_catalog_is_filtered_once(self, tmp_path, monkeypatch, opened):
        loader, resolved = self._loader(tmp_path, monkeypatch, opened)
        first = loader._iter_visible()
        assert [name for name, _p, _w in first] == ["app-one/kept"]
        resolved.clear()
        assert loader._iter_visible() == first
        assert resolved == []

    def test_a_changed_disabled_set_filters_again(self, tmp_path, monkeypatch, opened):
        loader, _resolved = self._loader(tmp_path, monkeypatch, opened)
        assert [name for name, _p, _w in loader._iter_visible()] == ["app-one/kept"]
        monkeypatch.setattr(loader, "_get_disabled_app_names", lambda: frozenset({"app-one"}))
        assert [name for name, _p, _w in loader._iter_visible()] == ["app-two/hidden"]

    def test_a_superseded_catalog_list_is_not_kept(self, tmp_path, monkeypatch, opened):
        loader, _resolved = self._loader(tmp_path, monkeypatch, opened)
        old = list(loader._iter())
        new = list(old)
        served = [old]
        monkeypatch.setattr(loader, "_iter", lambda project_dir=None: served[0])
        monkeypatch.setattr(loader, "_iter_cache", {"": (float("inf"), old)})
        loader._iter_visible()
        assert [entry[0] for entry in loader._visible_memo.values()] == [old]
        # A revalidation publishes a new list for the same scope.
        served[0] = new
        loader._iter_cache[""] = (float("inf"), new)
        loader._iter_visible()
        assert [entry[0] for entry in loader._visible_memo.values()] == [new]

    def test_an_oversized_catalog_is_filtered_uncached(self, tmp_path, monkeypatch, opened):
        from kiro_crew.skill_runtime import catalog

        loader, resolved = self._loader(tmp_path, monkeypatch, opened)
        monkeypatch.setattr(catalog, "_VISIBLE_MEMO_MAX_ROWS", 1)
        first = loader._iter_visible()
        assert [name for name, _p, _w in first] == ["app-one/kept"]
        assert loader._visible_memo == {}
        resolved.clear()
        assert loader._iter_visible() == first
        assert resolved, "an uncached catalog is filtered again on each read"

    def test_a_skill_mutation_drops_the_memo(self, tmp_path, monkeypatch, opened):
        loader, resolved = self._loader(tmp_path, monkeypatch, opened)
        loader._iter_visible()
        loader._invalidate_iter_cache()
        assert loader._visible_memo == {}

    def test_the_apps_root_is_resolved_once_for_many_skills(self, tmp_path, monkeypatch, opened):
        from kiro_crew.apps import manager
        from kiro_crew.skills import SkillsLoader

        apps_root = tmp_path / "apps"
        monkeypatch.setattr(manager, "apps_dir", lambda: apps_root)
        skills = apps_root / "tool" / "skills"
        for key in ("one", "two", "three"):
            _skill(skills, key)
        rows = [(key, skills / key / "SKILL.md") for key in ("one", "two", "three")]
        loader = opened(SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False))
        real = os.path.realpath
        resolved: list[str] = []

        def counting(path, *args, **kwargs):
            if os.fspath(path) == str(apps_root):
                resolved.append(os.fspath(path))
            return real(path, *args, **kwargs)

        monkeypatch.setattr(os.path, "realpath", counting)
        assert [loader._owning_app(*row) for row in rows] == ["tool"] * 3
        assert len(resolved) == 1, "the apps root was resolved again for every skill"
        moved = tmp_path / "moved-apps"
        _skill(moved / "other" / "skills", "four")
        monkeypatch.setattr(manager, "apps_dir", lambda: moved)
        assert (
            loader._owning_app("four", moved / "other" / "skills" / "four" / "SKILL.md") == "other"
        )


class TestScopedListMemo:
    """A mapped turn resolves each catalog path once per catalog list, not once per turn.

    App skills are linked into the skills tree from the data home's apps root, the
    one place outside it a catalog link may point, so every target lives there.
    """

    def _loader(self, tmp_path, monkeypatch, opened):
        from kiro_crew.apps import manager
        from kiro_crew.skills import SkillsLoader

        apps = manager.apps_dir()
        root = tmp_path / "skills"
        for key in ("plain-one", "plain-two"):
            _skill(root, key)
        for app, key in (
            ("tool", "app-owned"),
            ("tool", "linked"),
            ("alpha", "linked"),
            ("beta", "linked"),
        ):
            _skill(apps / app / "skills", key)
            skill_file = apps / app / "skills" / key / "SKILL.md"
            skill_file.write_text(skill_file.read_text(encoding="utf-8") + f"{app} body\n")
        make_dir_link(root / "app-owned", apps / "tool" / "skills" / "app-owned")
        make_dir_link(root / "linked", apps / "alpha" / "skills" / "linked")
        loader = _settled(opened(SkillsLoader(skills_path=root, install_builtins=False)))
        monkeypatch.setattr(loader, "_get_disabled_app_names", lambda: frozenset({"tool"}))
        return loader, root, apps

    @staticmethod
    def _keys(loader, only):
        return sorted(entry.key for entry in loader._scoped_entries(None, only))

    @staticmethod
    def _relink(link: Path, target: Path) -> None:
        if platform_compat.IS_WINDOWS:
            os.rmdir(link)
        else:
            link.unlink()
        make_dir_link(link, target)

    @staticmethod
    def _rebuild(loader):
        loader._invalidate_iter_cache()
        _settled(loader)

    def test_a_rejected_copy_falls_through_before_taking_the_key(
        self, tmp_path, monkeypatch, opened
    ):
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.skills import SkillsLoader

        primary = tmp_path / "primary"
        first = tmp_path / "first"
        second = tmp_path / "second"
        outside = tmp_path / "outside"
        for root in (primary, first, second, outside):
            root.mkdir()
        _skill(primary, "shared", body="primary body")
        _skill(first, "shared", body="first body")
        _skill(second, "shared", body="second body")
        _skill(outside, "shared", body="outside body")
        config = KiroCrewConfig()
        config.skills.extra_paths = [str(first), str(second)]
        loader = _settled(
            opened(SkillsLoader(skills_path=primary, install_builtins=False, config=config))
        )
        only = [
            str(first / "*" / "SKILL.md"),
            str(second / "*" / "SKILL.md"),
        ]
        assert next(entry for entry in loader._scoped_entries(None, only)).path == (
            first / "shared" / "SKILL.md"
        )
        first_skill = first / "shared" / "SKILL.md"
        first_skill.unlink()
        first_skill.parent.rmdir()
        make_dir_link(first_skill.parent, outside / "shared")

        [selected] = loader._scoped_entries(None, only)
        assert selected.path == second / "shared" / "SKILL.md"
        assert "second body" in (loader.read_scoped_skill("shared", only=only) or "")

    def test_mapping_inputs_are_computed_once_for_many_selected_keys(
        self, tmp_path, monkeypatch, opened
    ):
        from kiro_crew.skill_runtime import catalog

        loader, root, _apps = self._loader(tmp_path, monkeypatch, opened)
        only = [str(root / "*" / "SKILL.md")]
        assert len(self._keys(loader, only)) == 3
        calls: list[str] = []
        real = catalog._canonical_prefix

        def counting(pattern, project_dir):
            calls.append(pattern)
            return real(pattern, project_dir)

        monkeypatch.setattr(catalog, "_canonical_prefix", counting)
        assert len(self._keys(loader, only)) == 3
        assert calls == only, "mapping inputs were recomputed for each selected key"

    def test_a_repeated_turn_resolves_no_catalog_path(self, tmp_path, monkeypatch, opened):
        loader, root, apps = self._loader(tmp_path, monkeypatch, opened)
        only = [str(apps / "alpha" / "*" / "*" / "SKILL.md")]
        assert "linked" in self._keys(loader, only)
        seen: list[str] = []
        real_realpath, real_resolve = os.path.realpath, Path.resolve

        def realpath(path, *args, **kwargs):
            seen.append(os.fspath(path))
            return real_realpath(path, *args, **kwargs)

        def resolve(self, *args, **kwargs):
            seen.append(str(self))
            return real_resolve(self, *args, **kwargs)

        monkeypatch.setattr(os.path, "realpath", realpath)
        monkeypatch.setattr(Path, "resolve", resolve)
        for _ in range(3):
            assert "linked" in self._keys(loader, only)
        selected = str(root / "linked" / "SKILL.md")
        catalog_resolves = [path for path in seen if path.startswith(str(root) + os.sep)]
        assert (
            catalog_resolves.count(selected) == 9
        ), "the selected row resolves three times per turn"
        assert set(catalog_resolves) == {selected}, "an unselected catalog row was resolved"

    def test_a_mapped_body_rechecks_a_retargeted_link(self, tmp_path, monkeypatch, opened):
        from kiro_crew.context_assembly.turn_message_skills import _mapped_trigger_keys

        loader, root, apps = self._loader(tmp_path, monkeypatch, opened)
        via_alpha = [str(apps / "alpha" / "*" / "*" / "SKILL.md")]
        assert "linked" in self._keys(loader, via_alpha)
        assert _mapped_trigger_keys(loader, None, via_alpha) == {"linked"}
        assert "alpha body" in (loader.read_scoped_skill("linked", only=via_alpha) or "")

        self._relink(root / "linked", apps / "beta" / "skills" / "linked")

        assert "linked" not in self._keys(loader, via_alpha)
        assert _mapped_trigger_keys(loader, None, via_alpha) == set()
        assert loader.read_scoped_skill("linked", only=via_alpha) is None

    def test_a_mapped_body_rechecks_the_app_gate(self, tmp_path, monkeypatch, opened):
        from kiro_crew.context_assembly.turn_message_skills import _mapped_trigger_keys

        loader, root, apps = self._loader(tmp_path, monkeypatch, opened)
        every = [str(root / "*" / "SKILL.md")]
        assert "linked" in self._keys(loader, every)
        assert "linked" in _mapped_trigger_keys(loader, None, every)
        assert "alpha body" in (loader.read_scoped_skill("linked", only=every) or "")

        self._relink(root / "linked", apps / "tool" / "skills" / "linked")

        assert "linked" not in self._keys(loader, every)
        assert "linked" not in _mapped_trigger_keys(loader, None, every)
        assert loader.read_scoped_skill("linked", only=every) is None

    def test_an_unscoped_body_rechecks_the_app_gate(self, tmp_path, monkeypatch, opened):
        loader, root, apps = self._loader(tmp_path, monkeypatch, opened)
        assert "linked" in self._keys(loader, None)
        assert "alpha body" in (loader.read_scoped_skill("linked") or "")

        self._relink(root / "linked", apps / "tool" / "skills" / "linked")

        assert "linked" not in self._keys(loader, None)
        assert loader.read_scoped_skill("linked") is None

    def test_an_unscoped_body_restores_after_the_app_gate_reopens(
        self, tmp_path, monkeypatch, opened
    ):
        loader, root, apps = self._loader(tmp_path, monkeypatch, opened)
        assert "linked" in self._keys(loader, None)
        assert "alpha body" in (loader.read_scoped_skill("linked") or "")

        self._relink(root / "linked", apps / "tool" / "skills" / "linked")
        assert "linked" not in self._keys(loader, None)
        assert loader.read_scoped_skill("linked") is None

        self._relink(root / "linked", apps / "alpha" / "skills" / "linked")
        assert "linked" in self._keys(loader, None)
        assert "alpha body" in (loader.read_scoped_skill("linked") or "")

    def test_unscoped_windows_identity_screens_a_link_before_stat(self, tmp_path, monkeypatch):
        from types import SimpleNamespace

        from kiro_crew import skills as sk
        from kiro_crew.skill_runtime import catalog

        _skill(tmp_path, "linked")
        skill_file = tmp_path / "linked" / "SKILL.md"
        statted: list[str] = []
        real_stat = os.stat

        def guarded_stat(path, *args, **kwargs):
            statted.append(os.fspath(path))
            return real_stat(path, *args, **kwargs)

        nt_os = SimpleNamespace(**{**vars(os), "name": "nt", "stat": guarded_stat})
        monkeypatch.setattr(catalog, "os", nt_os)
        refused_decline = sk.hooks_module.PathDecline.REFUSED
        monkeypatch.setattr(sk.hooks_module, "screen_file_path", lambda _p, **_kw: refused_decline)
        refused = catalog._visible_identities([("linked", skill_file, None)])
        assert statted == []

        monkeypatch.setattr(sk.hooks_module, "screen_file_path", lambda path, **_kw: path)
        admitted = catalog._visible_identities([("linked", skill_file, None)])
        assert statted == [str(skill_file)]
        assert refused != admitted

    def test_unscoped_windows_refused_row_skips_priming_and_app_gate(
        self, tmp_path, monkeypatch, opened
    ):
        from types import SimpleNamespace

        from kiro_crew import skills as sk
        from kiro_crew.skill_runtime import catalog

        loader, root, _apps = self._loader(tmp_path, monkeypatch, opened)
        refused_path = root / "plain-one" / "SKILL.md"
        primed: list[str] = []
        gated: list[str] = []
        resolved: list[str] = []
        real_prime = catalog._prime_gate_frontmatter
        real_owner = catalog._owner_and_source
        real_realpath = os.path.realpath

        def prime(loader_arg, rows):
            primed.extend(os.fspath(path) for _name, path, _within in rows)
            return real_prime(loader_arg, rows)

        def owner(loader_arg, name, skill_file, within=None):
            gated.append(os.fspath(skill_file))
            return real_owner(loader_arg, name, skill_file, within)

        def realpath(path, *args, **kwargs):
            resolved.append(os.fspath(path))
            return real_realpath(path, *args, **kwargs)

        nt_path = SimpleNamespace(**{**vars(os.path), "realpath": realpath})
        nt_os = SimpleNamespace(**{**vars(os), "name": "nt", "path": nt_path})
        monkeypatch.setattr(catalog, "os", nt_os)
        refused = sk.hooks_module.PathDecline.REFUSED
        monkeypatch.setattr(
            sk.hooks_module,
            "screen_file_path",
            lambda path, **_kw: refused if path == str(refused_path) else path,
        )
        monkeypatch.setattr(catalog, "_prime_gate_frontmatter", prime)
        monkeypatch.setattr(catalog, "_owner_and_source", owner)
        loader._visible_memo = {}

        visible = loader._iter_visible()

        visible_paths = [os.fspath(path) for _name, path, _within in visible]
        assert str(refused_path) not in primed
        assert str(refused_path) not in gated
        assert str(refused_path) not in resolved
        assert str(refused_path) not in visible_paths
        assert str(root / "plain-two" / "SKILL.md") in primed
        assert str(root / "plain-two" / "SKILL.md") in gated
        assert str(root / "plain-two" / "SKILL.md") in visible_paths

        primed.clear()
        gated.clear()
        resolved.clear()
        monkeypatch.setattr(sk.hooks_module, "screen_file_path", lambda path, **_kw: path)

        admitted_paths = [os.fspath(path) for _name, path, _within in loader._iter_visible()]

        assert str(refused_path) in primed
        assert str(refused_path) in gated
        assert str(refused_path) in resolved
        assert str(refused_path) in admitted_paths

    def test_unscoped_windows_unchecked_screen_fails_closed_until_it_completes(
        self, tmp_path, monkeypatch, opened
    ):
        from types import SimpleNamespace

        from kiro_crew import hooks
        from kiro_crew.skill_runtime import catalog

        loader, root, _apps = self._loader(tmp_path, monkeypatch, opened)
        unchecked_path = root / "plain-one" / "SKILL.md"
        screens: list[tuple[str, dict]] = []
        primed: list[str] = []
        real_screen = hooks.screen_file_path
        real_prime = catalog._prime_gate_frontmatter
        completes = False

        def screen(raw, **kwargs):
            screens.append((raw, kwargs))
            if raw == str(unchecked_path) and not completes:
                return hooks.PathDecline.UNCHECKED
            return real_screen(raw, **kwargs)

        def prime(loader_arg, rows):
            primed.extend(os.fspath(path) for _name, path, _within in rows)
            return real_prime(loader_arg, rows)

        nt_os = SimpleNamespace(**{**vars(os), "name": "nt"})
        monkeypatch.setattr(catalog, "os", nt_os)
        monkeypatch.setattr(hooks, "screen_file_path", screen)
        monkeypatch.setattr(catalog, "_prime_gate_frontmatter", prime)
        loader._visible_memo = {}

        row = ("plain-one", unchecked_path, None)
        assert catalog._visible_identities([row]) == (catalog._REFUSED_VISIBLE_IDENTITY,)
        assert (
            str(unchecked_path),
            {"canonical_gate": True, "classify_sensitive": True},
        ) in screens
        visible = [os.fspath(path) for _name, path, _within in loader._iter_visible()]
        assert str(unchecked_path) not in visible
        assert str(unchecked_path) not in primed

        completes = True
        visible = [os.fspath(path) for _name, path, _within in loader._iter_visible()]
        assert str(unchecked_path) in visible

    def test_unscoped_windows_identity_never_submits_to_the_path_pool(self, tmp_path, monkeypatch):
        from types import SimpleNamespace

        from kiro_crew import hooks
        from kiro_crew.security import paths as security_paths
        from kiro_crew.skill_runtime import catalog

        _skill(tmp_path, "plain")
        skill_file = tmp_path / "plain" / "SKILL.md"
        pooled: list[str] = []

        def pooled_gate(path, *args, **kwargs):
            pooled.append(os.fspath(path))
            return True

        def pool():
            pooled.append("mc-pathres")
            raise AssertionError("the identity read submitted to the path-resolution pool")

        nt_os = SimpleNamespace(**{**vars(os), "name": "nt"})
        monkeypatch.setattr(catalog, "os", nt_os)
        monkeypatch.setattr(hooks, "is_sensitive_path", pooled_gate)
        monkeypatch.setattr(security_paths, "path_resolve_executor", pool)

        identities = catalog._visible_identities([("plain", skill_file, None)])

        assert pooled == []
        assert identities != (catalog._REFUSED_VISIBLE_IDENTITY,)
        assert identities[0] is not None

    @pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="a file symlink needs privilege")
    def test_an_unscoped_body_rechecks_a_retargeted_skill_file_link(
        self, tmp_path, monkeypatch, opened
    ):
        loader, root, apps = self._loader(tmp_path, monkeypatch, opened)
        (root / "filed").mkdir()
        for app in ("alpha", "tool"):
            _skill(apps / app / "skills", "filed", body=f"{app} filed body")
        (root / "filed" / "SKILL.md").symlink_to(apps / "alpha" / "skills" / "filed" / "SKILL.md")
        self._rebuild(loader)
        assert "filed" in self._keys(loader, None)
        assert "alpha filed body" in (loader.read_scoped_skill("filed") or "")

        (root / "filed" / "SKILL.md").unlink()
        (root / "filed" / "SKILL.md").symlink_to(apps / "tool" / "skills" / "filed" / "SKILL.md")

        assert "filed" not in self._keys(loader, None)
        assert loader.read_scoped_skill("filed") is None

    def test_an_alias_selected_row_validates_the_loader_roots_once_per_turn(
        self, tmp_path, monkeypatch, opened
    ):
        from kiro_crew import skills as sk

        loader, root, apps = self._loader(tmp_path, monkeypatch, opened)
        # Each skill is linked twice, flat and under `zgroup/`, which sorts after them, as an app's skills
        # are: the flat rows miss `zgroup/*/SKILL.md` and are selected through
        # their `zgroup/<skill>` alias.
        (root / "zgroup").mkdir()
        for key in ("one", "two", "three", "linked"):
            if key != "linked":
                _skill(apps / "alpha" / "skills", key)
                make_dir_link(root / key, apps / "alpha" / "skills" / key)
            make_dir_link(root / "zgroup" / key, apps / "alpha" / "skills" / key)
        self._rebuild(loader)
        via_group = [str(root / "zgroup" / "*" / "SKILL.md")]
        expected = ["linked", "one", "three", "two"]
        assert [key for key in self._keys(loader, via_group) if "/" not in key] == expected
        validated: list[str] = []
        real = sk.validate_file_path

        def counting(path, *args, **kwargs):
            validated.append(os.fspath(path))
            return real(path, *args, **kwargs)

        monkeypatch.setattr(sk, "validate_file_path", counting)
        assert [key for key in self._keys(loader, via_group) if "/" not in key] == expected
        root_checks = [path for path in validated if path == str(root)]
        assert len(root_checks) == 1, "the loader roots were validated again for each row"

    def test_a_retargeted_pinned_skill_does_not_fail_the_turn(self, tmp_path, monkeypatch, opened):
        loader, root, apps = self._loader(tmp_path, monkeypatch, opened)
        for app in ("alpha", "beta"):
            path = apps / app / "skills" / "linked" / "SKILL.md"
            body = path.read_text(encoding="utf-8")
            path.write_text(body.replace("description: d\n", "description: d\nalways: true\n"))
        self._rebuild(loader)
        via_alpha = [str(apps / "alpha" / "*" / "*" / "SKILL.md")]
        assert "linked" in self._keys(loader, via_alpha)

        self._relink(root / "linked", apps / "beta" / "skills" / "linked")

        context = loader.get_context(budget=1000, only=via_alpha)
        assert "### Skill: linked\n" not in context

    def test_a_stale_copy_falls_through_to_the_next_live_copy(self, tmp_path, monkeypatch, opened):
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.skills import SkillsLoader

        _loader, _root, apps = self._loader(tmp_path, monkeypatch, opened)
        first = tmp_path / "first"
        second = tmp_path / "second"
        first.mkdir()
        second.mkdir()
        fallback = apps / "alpha" / "other"
        _skill(fallback, "linked")
        make_dir_link(first / "linked", apps / "alpha" / "skills" / "linked")
        make_dir_link(second / "linked", fallback / "linked")
        config = KiroCrewConfig()
        config.skills.extra_paths = [str(second)]
        loader = _settled(
            opened(
                SkillsLoader(
                    skills_path=first,
                    install_builtins=False,
                    config=config,
                )
            )
        )
        via_alpha = [str(apps / "alpha" / "*" / "*" / "SKILL.md")]
        [selected] = [
            entry for entry in loader._scoped_entries(None, via_alpha) if entry.key == "linked"
        ]
        assert selected.path == first / "linked" / "SKILL.md"

        self._relink(first / "linked", apps / "beta" / "skills" / "linked")

        [selected] = [
            entry for entry in loader._scoped_entries(None, via_alpha) if entry.key == "linked"
        ]
        assert selected.path == fallback / "linked" / "SKILL.md"

    def test_an_external_mapping_skips_the_catalog_app_gate(self, tmp_path, monkeypatch, opened):
        from kiro_crew.skills import SkillsLoader

        external = tmp_path / "external"
        _skill(external, "solo")
        loader = _settled(
            opened(
                SkillsLoader(
                    skills_path=tmp_path / "empty",
                    install_builtins=False,
                )
            )
        )
        monkeypatch.setattr(loader, "_get_disabled_app_names", lambda: frozenset({"mapped"}))
        only = [str(external / "*" / "SKILL.md")]
        [entry] = loader._scoped_entries(None, only)
        assert entry.key.startswith("mapped/")
        assert "body" in (loader.read_scoped_skill(entry.key, only=only) or "")

    def test_a_retargeted_link_is_seen_after_the_rebuild(self, tmp_path, monkeypatch, opened):
        loader, root, apps = self._loader(tmp_path, monkeypatch, opened)
        via_alpha = [str(apps / "alpha" / "*" / "*" / "SKILL.md")]
        via_beta = [str(apps / "beta" / "*" / "*" / "SKILL.md")]
        assert "linked" in self._keys(loader, via_alpha)
        assert "linked" not in self._keys(loader, via_beta)
        self._relink(root / "linked", apps / "beta" / "skills" / "linked")
        self._rebuild(loader)
        assert "linked" not in self._keys(loader, via_alpha)
        assert "linked" in self._keys(loader, via_beta)

    def test_a_link_moved_out_of_a_disabled_app_is_seen_after_the_rebuild(
        self, tmp_path, monkeypatch, opened
    ):
        loader, root, apps = self._loader(tmp_path, monkeypatch, opened)
        every = [str(root / "*" / "SKILL.md")]
        assert self._keys(loader, every) == ["linked", "plain-one", "plain-two"]
        _skill(apps / "other" / "skills", "app-owned")
        self._relink(root / "app-owned", apps / "other" / "skills" / "app-owned")
        self._rebuild(loader)
        assert self._keys(loader, every) == ["app-owned", "linked", "plain-one", "plain-two"]

    def test_a_changed_disabled_set_is_applied_on_the_same_list(
        self, tmp_path, monkeypatch, opened
    ):
        loader, root, _apps = self._loader(tmp_path, monkeypatch, opened)
        every = [str(root / "*" / "SKILL.md")]
        assert self._keys(loader, every) == ["linked", "plain-one", "plain-two"]
        monkeypatch.setattr(loader, "_get_disabled_app_names", lambda: frozenset({"alpha"}))
        assert self._keys(loader, every) == ["app-owned", "plain-one", "plain-two"]

    def test_a_removed_skill_leaves_after_the_rebuild(self, tmp_path, monkeypatch, opened):
        loader, root, _apps = self._loader(tmp_path, monkeypatch, opened)
        every = [str(root / "*" / "SKILL.md")]
        assert "plain-two" in self._keys(loader, every)
        (root / "plain-two" / "SKILL.md").unlink()
        (root / "plain-two").rmdir()
        self._rebuild(loader)
        assert self._keys(loader, every) == ["linked", "plain-one"]

    def test_only_the_served_list_is_kept(self, tmp_path, monkeypatch, opened):
        loader, root, _apps = self._loader(tmp_path, monkeypatch, opened)
        every = [str(root / "*" / "SKILL.md")]
        self._keys(loader, every)
        first = [memo.rows for memo in loader._scoped_memo.values()]
        self._rebuild(loader)
        self._keys(loader, every)
        kept = [memo.rows for memo in loader._scoped_memo.values()]
        assert len(first) == len(kept) == 1 and kept[0] is not first[0]

    def test_an_oversized_catalog_is_scoped_uncached(self, tmp_path, monkeypatch, opened):
        from kiro_crew.skill_runtime import catalog

        loader, root, _apps = self._loader(tmp_path, monkeypatch, opened)
        monkeypatch.setattr(catalog, "_VISIBLE_MEMO_MAX_ROWS", 1)
        every = [str(root / "*" / "SKILL.md")]
        assert self._keys(loader, every) == ["linked", "plain-one", "plain-two"]
        assert loader._scoped_memo == {}


class TestLastMessagePreview:
    @pytest.fixture(autouse=True)
    def _clean(self):
        from kiro_crew.dashboard import chat_utils_display as cud

        cud._clear_display_redaction_cache()
        yield
        cud._clear_display_redaction_cache()

    def test_the_same_message_object_is_not_hashed_again(self, monkeypatch):
        from kiro_crew.dashboard import chat_utils_display as cud

        text = "a reply that is long enough to be cut " * 20
        first = cud._redacted_preview(text, 80)
        keys = []
        real = cud._display_redaction_cache_key
        monkeypatch.setattr(
            cud, "_display_redaction_cache_key", lambda *a, **k: keys.append(1) or real(*a, **k)
        )
        assert cud._redacted_preview(text, 80) == first
        assert keys == []

    def test_an_equal_string_in_another_object_answers_the_same(self):
        from kiro_crew.dashboard import chat_utils_display as cud

        text = f"token {_SECRET_TOKEN} in a message " * 3
        twin = "".join(list(text))
        assert twin is not text
        assert cud._redacted_preview(text, 80) == cud._redacted_preview(twin, 80)
        assert _SECRET_TOKEN not in cud._redacted_preview(twin, 80)

    def test_a_changed_token_parameter_exemption_is_seen(self, monkeypatch):
        from kiro_crew.dashboard import chat_utils_display as cud

        text = "see https://tenant.example.com/view and more"
        cud._redacted_preview(text, 80)
        keys = []
        real = cud._display_redaction_cache_key
        monkeypatch.setattr(
            cud, "_display_redaction_cache_key", lambda *a, **k: keys.append(1) or real(*a, **k)
        )
        monkeypatch.setattr(
            cud, "_token_param_exempt_prefixes", lambda: ("https://tenant.example.com/",)
        )
        cud._redacted_preview(text, 80)
        assert keys, "a new token-parameter exemption must miss the object memo"

    def test_retained_text_is_bounded_by_characters(self, monkeypatch):
        from kiro_crew.dashboard import chat_utils_display as cud

        monkeypatch.setattr(cud, "_DISPLAY_PREVIEW_BY_OBJECT_MAX_CHARS", 1_000)
        oversized = "x" * 1_001
        cud._redacted_preview(oversized, 80)
        assert id(oversized) not in cud._display_preview_by_object
        held = ["msg %d " % i + "y" * 290 for i in range(8)]
        for text in held:
            cud._redacted_preview(text, 80)
            assert cud._display_preview_by_object_chars <= 1_000
        assert cud._display_preview_by_object_chars == sum(
            len(entry[0]) for entry in cud._display_preview_by_object.values()
        )
        assert id(held[-1]) in cud._display_preview_by_object

    def test_the_redaction_context_is_held_once(self, monkeypatch):
        from kiro_crew.dashboard import chat_utils_display as cud

        # A fresh prefix tuple per call, as the policy reader builds one.
        monkeypatch.setattr(
            cud, "_token_param_exempt_prefixes", lambda: ("https://a.example.com/",)
        )
        texts = [f"message number {i}" for i in range(50)]
        for text in texts:
            cud._redacted_preview(text, 80)
        assert len(cud._display_preview_by_object) == 50
        assert cud._display_preview_by_object_context is not None
        # Entries hold only the text, the limit, the preview and the reading it was
        # made in, never a context.
        assert all(
            len(entry) == 4 and isinstance(entry[1], int) and isinstance(entry[3], bool)
            for entry in cud._display_preview_by_object.values()
        )
        monkeypatch.setattr(
            cud, "_token_param_exempt_prefixes", lambda: ("https://b.example.com/",)
        )
        cud._redacted_preview(texts[0], 80)
        assert len(cud._display_preview_by_object) == 1, "a new context empties the map"

    def test_a_different_limit_is_its_own_answer(self):
        from kiro_crew.dashboard import chat_utils_display as cud

        text = "word " * 100
        assert len(cud._redacted_preview(text, 10)) == 11
        assert len(cud._redacted_preview(text, 80)) == 81
