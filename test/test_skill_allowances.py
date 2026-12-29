"""Operator skill allowances: ``skills.index_budget_chars``, ``skills.project_always_budget_chars``
and the security policy's ``skill_budgets``.

Unset keeps the built-in 24,750 on every window; a config value replaces it; a
policy value replaces the config's; each is clamped to 5% of the model window
in characters, never below the default.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from skills_helpers import _settled

from kiro_crew import context as ctx
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.memory_sections import SkillsConfig
from kiro_crew.context_assembly import budget
from kiro_crew.platform import context as platform_context
from kiro_crew.platform import governance
from kiro_crew.platform.context import PlatformCompositionError
from kiro_crew.skills_body_reads import PROJECT_SKILL_BODY_CAP


def _use_config(monkeypatch, **skills: int) -> None:
    monkeypatch.setattr(
        KiroCrewConfig,
        "load",
        classmethod(lambda cls: KiroCrewConfig(skills=SkillsConfig(**skills))),
    )


def _use_policy(monkeypatch, **skill_budgets: int) -> None:
    ceiling = governance.parse_policy(
        {"version": 1, "boot": {"fail_closed": True}, "skill_budgets": skill_budgets}
    )
    monkeypatch.setattr(
        platform_context, "current_context", lambda: SimpleNamespace(governance=ceiling)
    )


def _no_policy(monkeypatch) -> None:
    monkeypatch.setattr(
        platform_context, "current_context", lambda: SimpleNamespace(governance=None)
    )


class TestUnsetIsToday:
    @pytest.mark.parametrize("window", [None, 32_000, 200_000, 1_000_000])
    def test_unset_keeps_the_built_in_allowances(self, monkeypatch, window):
        _use_config(monkeypatch)
        _no_policy(monkeypatch)
        caps = ctx._resolve_caps(window)
        assert caps.skills == ctx._SKILLS_CAP == 24_750
        assert caps.project_skill_bodies == PROJECT_SKILL_BODY_CAP == 24_750
        # Nothing set: the cached derivation itself, not a copy of it.
        assert caps is ctx._resolve_caps_cached(ctx._effective_window(window))
        index, project = budget.skill_allowances(window)
        assert (index.source, project.source) == ("default", "default")

    @pytest.mark.parametrize("raw", [0, -5, True, "60000", 1.5])
    def test_a_non_positive_or_mis_typed_value_counts_as_unset(self, monkeypatch, raw):
        monkeypatch.setattr(
            KiroCrewConfig,
            "load",
            classmethod(
                lambda cls: SimpleNamespace(
                    skills=SimpleNamespace(index_budget_chars=raw, project_always_budget_chars=raw)
                )
            ),
        )
        _no_policy(monkeypatch)
        index, project = budget.skill_allowances(None)
        assert (index.chars, index.source) == (24_750, "default")
        assert (project.chars, project.source) == (24_750, "default")

    def test_an_unreadable_config_keeps_the_defaults(self, monkeypatch):
        def _boom(cls):
            raise OSError("config unreadable")

        monkeypatch.setattr(KiroCrewConfig, "load", classmethod(_boom))
        _no_policy(monkeypatch)
        assert ctx._resolve_caps(None).skills == 24_750


class TestTheClamp:
    @pytest.mark.parametrize(
        ("window", "ceiling"),
        [(None, 200_000), (1_000_000, 200_000), (200_000, 40_000), (32_000, 24_750)],
    )
    def test_the_index_grows_up_to_the_window_ceiling_and_no_further(
        self, monkeypatch, window, ceiling
    ):
        _no_policy(monkeypatch)
        _use_config(monkeypatch, index_budget_chars=30_000)
        assert ctx._resolve_caps(window).skills == min(30_000, ceiling)
        _use_config(monkeypatch, index_budget_chars=ceiling)
        assert ctx._resolve_caps(window).skills == ceiling
        _use_config(monkeypatch, index_budget_chars=ceiling + 1)
        index, _project = budget.skill_allowances(window)
        assert (index.chars, index.requested, index.ceiling) == (ceiling, ceiling + 1, ceiling)
        assert ctx._resolve_caps(window).skills == ceiling

    def test_a_lower_value_is_honoured(self, monkeypatch):
        _no_policy(monkeypatch)
        _use_config(monkeypatch, index_budget_chars=5_000, project_always_budget_chars=6_000)
        caps = ctx._resolve_caps(None)
        assert (caps.skills, caps.project_skill_bodies) == (5_000, 6_000)

    def test_the_project_budget_is_clamped_like_the_index(self, monkeypatch):
        _no_policy(monkeypatch)
        _use_config(monkeypatch, project_always_budget_chars=10_000_000)
        assert ctx._resolve_caps(200_000).project_skill_bodies == 40_000

    def test_the_allowances_do_not_change_the_shared_pool(self, monkeypatch):
        _no_policy(monkeypatch)
        _use_config(monkeypatch, index_budget_chars=100_000)
        assert ctx._resolve_caps(None).max_context == ctx._CONTEXT_BUDGET_BASE


class TestPolicyWins:
    def test_policy_overrides_config(self, monkeypatch):
        _use_config(monkeypatch, index_budget_chars=30_000, project_always_budget_chars=30_000)
        _use_policy(monkeypatch, index_budget_chars=50_000, project_always_budget_chars=45_000)
        index, project = budget.skill_allowances(None)
        assert (index.chars, index.source) == (50_000, "policy")
        assert (project.chars, project.source) == (45_000, "policy")
        caps = ctx._resolve_caps(None)
        assert (caps.skills, caps.project_skill_bodies) == (50_000, 45_000)

    def test_a_key_the_policy_leaves_out_falls_to_the_config(self, monkeypatch):
        _use_config(monkeypatch, project_always_budget_chars=30_000)
        _use_policy(monkeypatch, index_budget_chars=50_000)
        index, project = budget.skill_allowances(None)
        assert (index.source, project.source) == ("policy", "config")
        assert project.chars == 30_000

    def test_the_policy_value_is_clamped_too(self, monkeypatch):
        _use_config(monkeypatch)
        _use_policy(monkeypatch, index_budget_chars=10_000_000)
        assert ctx._resolve_caps(200_000).skills == 40_000

    def test_an_unreadable_ceiling_leaves_the_config_to_decide(self, monkeypatch):
        def _boom():
            raise PlatformCompositionError("no context")

        _use_config(monkeypatch, index_budget_chars=30_000)
        monkeypatch.setattr(platform_context, "current_context", _boom)
        index, _project = budget.skill_allowances(None)
        assert (index.chars, index.source) == (30_000, "config")


class TestPolicyParsing:
    def _parse(self, skill_budgets: object):
        return governance.parse_policy(
            {"version": 1, "boot": {"fail_closed": True}, "skill_budgets": skill_budgets}
        )

    def test_both_keys_parse(self):
        ceiling = self._parse({"index_budget_chars": 60_000, "project_always_budget_chars": 40_000})
        assert ceiling.skill_index_budget_chars == 60_000
        assert ceiling.skill_project_always_budget_chars == 40_000

    def test_absent_is_unset(self):
        ceiling = governance.parse_policy({"version": 1, "boot": {"fail_closed": True}})
        assert ceiling.skill_index_budget_chars == 0
        assert ceiling.skill_project_always_budget_chars == 0

    @pytest.mark.parametrize(
        "raw",
        [
            [],
            "60000",
            {"index_budget_char": 60_000},
            {"index_budget_chars": 0},
            {"index_budget_chars": -1},
            {"index_budget_chars": True},
            {"index_budget_chars": "60000"},
            {"project_always_budget_chars": 1.5},
        ],
    )
    def test_anything_else_fails_closed(self, raw):
        with pytest.raises(PlatformCompositionError, match="skill_budgets"):
            self._parse(raw)

    def test_a_profile_may_not_set_it(self):
        assert "skill_budgets" in governance._STRUCTURAL_KEYS
        with pytest.raises(PlatformCompositionError, match="policy-only"):
            governance.parse_profile({"name": "app-x", "skill_budgets": {"index_budget_chars": 1}})


class TestSessionStartUsesTheAllowances:
    @staticmethod
    def _seed(skills_root: Path, count: int) -> None:
        for n in range(count):
            d = skills_root / f"procedure-{n:03d}"
            d.mkdir(parents=True)
            (d / "SKILL.md").write_text(
                f"---\nname: procedure-{n:03d}\ndescription: synthetic procedure number {n} "
                "that does a specific thing in a specific place\n---\n\nbody\n",
                encoding="utf-8",
            )

    def test_raising_the_setting_lists_more_skills_up_to_the_clamp(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard.handlers.skill_budget import _startup_index
        from kiro_crew.skills import SkillsLoader

        skills_root = tmp_path / "skills"
        self._seed(skills_root, 1_500)
        loader = _settled(SkillsLoader(skills_path=skills_root, install_builtins=False))
        _no_policy(monkeypatch)

        _use_config(monkeypatch)
        unset = _startup_index(loader)
        _use_config(monkeypatch, index_budget_chars=60_000)
        raised = _startup_index(loader)
        _use_config(monkeypatch, index_budget_chars=200_000)
        at_ceiling = _startup_index(loader)
        _use_config(monkeypatch, index_budget_chars=10_000_000)
        past_ceiling = _startup_index(loader)

        assert unset["index_total"] == 1_500
        assert unset["index_budget_chars"] == 24_750
        assert unset["index_budget_source"] == "default"
        assert unset["index_listed"] < raised["index_listed"] < at_ceiling["index_listed"] < 1_500
        assert raised["index_budget_source"] == "config"
        # Past the clamp the index is the clamp's: no further growth.
        assert past_ceiling["index_budget_chars"] == at_ceiling["index_budget_chars"] == 200_000
        assert past_ceiling["index_listed"] == at_ceiling["index_listed"]

    def test_the_panel_names_the_policy_as_the_source(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard.handlers.skill_budget import _startup_index
        from kiro_crew.skills import SkillsLoader

        skills_root = tmp_path / "skills"
        self._seed(skills_root, 3)
        loader = _settled(SkillsLoader(skills_path=skills_root, install_builtins=False))
        _use_config(monkeypatch, index_budget_chars=30_000, project_always_budget_chars=30_000)
        _use_policy(monkeypatch, project_always_budget_chars=45_000)

        result = _startup_index(loader)

        assert (result["index_budget_chars"], result["index_budget_source"]) == (30_000, "config")
        assert result["project_always_budget_chars"] == 45_000
        assert result["project_always_budget_source"] == "policy"

    def _panel(self, tmp_path, monkeypatch, effective_model: str) -> dict:
        from kiro_crew.config import loader as config_loader
        from kiro_crew.dashboard.handlers.skill_budget import _startup_index
        from kiro_crew.skills import SkillsLoader

        skills_root = tmp_path / "skills"
        self._seed(skills_root, 3)
        loader = _settled(SkillsLoader(skills_path=skills_root, install_builtins=False))
        _no_policy(monkeypatch)
        _use_config(monkeypatch, index_budget_chars=200_000, project_always_budget_chars=200_000)
        monkeypatch.setattr(config_loader, "resolve_effective_model", lambda cfg: effective_model)
        monkeypatch.setattr(
            budget,
            "resolve_model_window",
            lambda model: 200_000 if model == "pinned-small-window" else None,
        )
        return _startup_index(loader)

    def test_the_panel_clamps_to_the_effective_models_window(self, tmp_path, monkeypatch):
        result = self._panel(tmp_path, monkeypatch, "pinned-small-window")

        ceiling = 40_000  # 5% of a 200K-token window at four characters a token
        assert result["index_budget_chars"] == ceiling
        assert result["project_always_budget_chars"] == ceiling
        assert result["index_budget_source"] == "config"

    def test_the_panel_keeps_the_reference_window_when_no_model_is_pinned(
        self, tmp_path, monkeypatch
    ):
        result = self._panel(tmp_path, monkeypatch, "")

        assert result["index_budget_chars"] == 200_000
        assert result["project_always_budget_chars"] == 200_000

    def test_skill_parts_hands_the_loader_both_allowances(self, monkeypatch):
        from kiro_crew.context_assembly import inclusion

        seen: dict[str, object] = {}

        class _Skills:
            def get_context(self, **kwargs):
                seen.update(kwargs)
                return ""

        _no_policy(monkeypatch)
        _use_config(monkeypatch, index_budget_chars=40_000, project_always_budget_chars=35_000)
        inclusion.skill_parts(
            SimpleNamespace(skills=_Skills()),  # type: ignore[arg-type]
            globs=[],
            project=None,
            caps=ctx._resolve_caps(None),
            lazy_skills=True,
        )
        assert (seen["budget"], seen["project_body_budget"]) == (40_000, 35_000)
