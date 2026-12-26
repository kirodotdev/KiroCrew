"""What the startup skill index lists and what it leaves to ``skill_search``.

A whole-catalog index (an agent with no ``skill://`` mapping) leaves out the rows of a
few packaged skills: the two fixed sets in ``delivery``, and the skills the session's own
contract names in an off-block. Each test here pins one half of that bargain: the row is
gone, and the skill is still reached the way the gate promises.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from skills_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _close_skills_loaders,
    _isolate_extra_paths,
    _settled,
)
from test_builtin_skill_index_line import _SHIPPED_DESC_TARGET, OVER_THE_TARGET_BASELINE

import kiro_crew
from kiro_crew import context as ctx
from kiro_crew.config.loader import KiroCrewConfig, SkillsConfig
from kiro_crew.context import ContextBuilder
from kiro_crew.context_assembly import agent_spec, inclusion, sections
from kiro_crew.memory import MemoryStore
from kiro_crew.skill_runtime import delivery
from kiro_crew.skills import _PROVENANCE_MARKER, SkillsLoader

_PKG = Path(kiro_crew.__file__).resolve().parent
_BUILTIN = _PKG / "builtin_skills"
_SHIPPED_PROMPT = _PKG / "config" / "prompt.md"
_BUDGET = 50_000
#: The skills the shipped contract's off-blocks leave out of the index, and the one the
#: Browser block names that stays listed: it works without a browser engine.
_FEATURE_SKILLS = ("computer-use", "web-browse", "browser-auth")
_STAYS = "web-preview"
_ROWLESS = delivery._ROWLESS_SKILLS
_MACOS = delivery._MACOS_SKILLS


def _desc(key: str) -> str:
    """A description no other row or line of the rendered block can hold."""
    return f"Procedure for {key.replace('-', ' ')} work."


def _skill(root: Path, key: str) -> Path:
    path = root / key / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\nname: {key}\ndescription: {_desc(key)}\n---\n# {key}\nBody of {key}.\n",
        encoding="utf-8",
    )
    return path


def _packaged(root: Path, key: str) -> Path:
    """The packaged ``SKILL.md`` of *key* in *root*, as the builtin sync lays it."""
    path = root / key / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(_BUILTIN / key / "SKILL.md", path)
    return path


def _listed(text: str, keys: tuple[str, ...] | list[str]) -> set[str]:
    """The *keys* with a row of their own: bold in the full index, plain in the pointer."""
    return {key for key in keys if f"\n- **{key}**: " in text or f"\n- {key}: " in text}


def _loader(root: Path, opened, extra: Path | None = None) -> SkillsLoader:
    config = KiroCrewConfig(skills=SkillsConfig(extra_paths=[str(extra)] if extra else []))
    return _settled(opened(SkillsLoader(skills_path=root, install_builtins=False, config=config)))


def _rows(text: str) -> dict[str, str]:
    """Each row of a full index by the key it names; footer lines are not rows."""
    return {m[1]: m[0] for m in re.finditer(r"^- \*\*([^*]+)\*\*.*$", text, re.M)}


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The host the macOS gate reads, which a test moves."""
    state = SimpleNamespace(platform="linux")
    monkeypatch.setattr(delivery, "sys", state)
    return state


class TestPackagedGates:
    _KEYS = ("plain", *_ROWLESS, *_MACOS, "web-browse")

    @pytest.fixture
    def loader(self, tmp_path: Path, opened) -> SkillsLoader:
        root = tmp_path / "skills"
        _skill(root, "plain")
        for key in self._KEYS[1:]:
            _packaged(root, key)
        return _loader(root, opened)

    @pytest.mark.parametrize("discovery_only", [False, True])
    def test_a_gated_row_leaves_both_renders(
        self, loader: SkillsLoader, host: SimpleNamespace, discovery_only: bool
    ) -> None:
        text = loader.get_context(budget=_BUDGET, discovery_only=discovery_only)
        assert _listed(text, self._KEYS) == {"plain", "web-browse"}
        host.platform = "darwin"
        text = loader.get_context(budget=_BUDGET, discovery_only=discovery_only)
        assert _listed(text, self._KEYS) == {"plain", *_MACOS, "web-browse"}

    def test_the_pointer_still_counts_a_gated_row(
        self, loader: SkillsLoader, host: SimpleNamespace
    ) -> None:
        counts: dict[str, int] = {}
        text = loader.get_context(budget=_BUDGET, discovery_only=True, index_counts_out=counts)
        assert counts == {"listed": 2, "total": 5}
        assert "2 of 5 skills listed here; skill_search reaches the rest." in text

    def test_a_gated_skill_is_still_searched_listed_and_read(
        self, loader: SkillsLoader, host: SimpleNamespace
    ) -> None:
        for key in (*_ROWLESS, *_MACOS):
            assert key in {m["key"] for m in loader.search_skills_report(key).matches}
            assert key in {m["key"] for m in loader.search_skills_report("", browse=True).matches}
            content = loader.read_scoped_skill(key)
            assert content is not None and f"name: {key}" in content

    def test_a_mapped_render_lists_its_whole_mapping(
        self, loader: SkillsLoader, host: SimpleNamespace, tmp_path: Path
    ) -> None:
        only = [str(tmp_path / "skills" / key / "SKILL.md") for key in self._KEYS]
        text = loader.get_context(budget=_BUDGET, only=only, unlisted=("web-browse",))
        assert _listed(text, self._KEYS) == set(self._KEYS)

    def test_the_caller_can_leave_a_packaged_skill_out(
        self, loader: SkillsLoader, host: SimpleNamespace
    ) -> None:
        counts: dict[str, int] = {}
        text = loader.get_context(
            budget=_BUDGET, unlisted=("web-browse", "plain"), index_counts_out=counts
        )
        assert _listed(text, self._KEYS) == {"plain"}
        assert counts == {"listed": 1, "total": 5}

    @pytest.mark.parametrize("discovery_only", [False, True])
    def test_a_users_own_skill_in_a_packaged_folder_keeps_its_row(
        self, tmp_path: Path, opened, host: SimpleNamespace, discovery_only: bool
    ) -> None:
        """The sync keeps a skill written in that folder, and an edit to the installed copy."""
        root = tmp_path / "skills"
        own, edited = ("browser-auth", _ROWLESS[0], *_MACOS), ("computer-use", _ROWLESS[1])
        for key in own:
            _skill(root, key)
        for key in (*edited, "web-browse"):
            # The marker says what the sync installed, not what the file holds now.
            marker = _packaged(root, key).parent / _PROVENANCE_MARKER
            marker.write_text("2:recorded", encoding="utf-8")
        for key in edited:
            with (root / key / "SKILL.md").open("a", encoding="utf-8") as body:
                body.write("\nA step of my own.\n")
        loader = _loader(root, opened)
        text = loader.get_context(
            budget=_BUDGET, discovery_only=discovery_only, unlisted=_FEATURE_SKILLS
        )
        assert _listed(text, (*own, *edited, "web-browse")) == {*own, *edited}


def test_listed_gated_and_budget_hidden_rows_add_up_to_the_total(
    tmp_path: Path, opened, host: SimpleNamespace
) -> None:
    """The footer counts what the budget hid, never a gated row, and the total counts both."""
    root = tmp_path / "skills"
    keys = [f"step-{n:02d}" for n in range(40)]
    for key in keys:
        _skill(root, key)
    gated = [*_ROWLESS, *_MACOS, "web-browse"]
    for key in gated:
        _packaged(root, key)
    keys += gated
    loader = _loader(root, opened)
    counts: dict[str, int] = {}
    text = loader.get_context(budget=1_500, unlisted=("web-browse",), index_counts_out=counts)
    found = re.search(r"\.\.\.and (\d+) more skill\(s\) not shown here", text)
    assert found is not None
    hidden = int(found.group(1))
    assert counts["total"] == len(keys)
    assert counts["listed"] == len(_listed(text, keys)) > 0
    assert counts["listed"] + len(gated) + hidden == counts["total"]
    assert not _listed(text, gated)


class TestTheContractsOffBlocks:
    """The feature gates follow the contract the session's own render produced."""

    _KEYS = (*_FEATURE_SKILLS, _STAYS, "plain")

    @pytest.fixture
    def gates(self, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
        state = SimpleNamespace(computer_use=False, browser=False)
        monkeypatch.setattr("kiro_crew.agent._computer_use_spec_gate", lambda: state.computer_use)
        monkeypatch.setattr(
            "kiro_crew.browser_harness.ops.browsing_available", lambda home: state.browser
        )
        return state

    @pytest.fixture
    def builder(self, tmp_path: Path, opened, monkeypatch: pytest.MonkeyPatch) -> ContextBuilder:
        # The SHIPPED contract, not a data-home override a host may carry.
        monkeypatch.setattr("kiro_crew.context._prompt_path", lambda **_kw: _SHIPPED_PROMPT)
        root = tmp_path / "skills"
        _skill(root, "plain")
        for key in (*_FEATURE_SKILLS, _STAYS):
            _packaged(root, key)
        return ContextBuilder(
            memory=MemoryStore(workspace=tmp_path / "ws"), skills=_loader(root, opened)
        )

    @staticmethod
    def _contract(builder: ContextBuilder, key: str, agent: str | None = None) -> str:
        return builder._resolve_agent_prompt(
            agent,
            project=None,
            mode="",
            session_key=key,
            private_owner=False,
            session_start=True,
        )

    @staticmethod
    def _index(builder: ContextBuilder, key: str | None, agent: str | None = None) -> str:
        _required, text = inclusion.skill_parts(
            builder,
            globs=[],
            project=None,
            caps=ctx._resolve_caps(None),
            lazy_skills=True,
            agent=agent,
            session_key=key,
        )
        return text

    def test_the_off_blocks_name_the_skills_they_leave_out(self) -> None:
        marked = f"{sections.BROWSER_BEGIN}\nX\n{sections.BROWSER_END}"
        cu = sections.computer_use_block(False)
        browser = sections.browser_section(marked, False)
        assert agent_spec.contract_unlisted(cu) == ("computer-use",)
        assert agent_spec.contract_unlisted(browser) == ("web-browse", "browser-auth")
        on = sections.computer_use_block(True) + sections.browser_section(marked, True)
        assert agent_spec.contract_unlisted(on) == ()
        # Each block names the skill it leaves out, and the one it keeps listed.
        assert "`computer-use` skill" in cu
        assert "`web-browse` skill" in browser and f"`{_STAYS}` skill" in browser

    def test_off_blocks_leave_their_rows_out(self, gates, builder) -> None:
        contract = self._contract(builder, "dashboard:off")
        assert sections.computer_use_block(False) in contract
        text = self._index(builder, "dashboard:off")
        assert _listed(text, self._KEYS) == {_STAYS, "plain"}

    def test_open_gates_keep_every_row(self, gates, builder) -> None:
        gates.computer_use = gates.browser = True
        self._contract(builder, "dashboard:on")
        assert _listed(self._index(builder, "dashboard:on"), self._KEYS) == set(self._KEYS)

    def test_a_contract_without_the_blocks_keeps_every_row(
        self, gates, builder, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A custom agent's own prompt carries no off-block, so nothing is left out."""
        custom = tmp_path / "custom.md"
        custom.write_text("You are {bot_name}, a custom agent.", encoding="utf-8")
        monkeypatch.setattr("kiro_crew.context._prompt_path", lambda **_kw: custom)
        self._contract(builder, "dashboard:custom")
        assert _listed(self._index(builder, "dashboard:custom"), self._KEYS) == set(self._KEYS)

    def test_the_worker_with_browsing_off_still_lists_web_browse(
        self, gates, builder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``kirocrew-worker`` has a prompt of its own, with neither block in it."""
        from kiro_crew.agent_materialization.worker_agent import worker_prompt

        monkeypatch.setattr(builder, "_load_agent_prompt", lambda *_a, **_kw: worker_prompt())
        contract = self._contract(builder, "dashboard:worker", agent="kirocrew-worker")
        assert contract.strip()
        assert agent_spec.contract_unlisted(contract) == ()
        text = self._index(builder, "dashboard:worker", agent="kirocrew-worker")
        assert _listed(text, self._KEYS) == set(self._KEYS)

    def test_a_record_for_another_agent_or_no_session_keeps_every_row(self, gates, builder) -> None:
        self._contract(builder, "dashboard:switch")
        text = self._index(builder, "dashboard:switch", agent="kirocrew-worker")
        assert _listed(text, self._KEYS) == set(self._KEYS)
        assert _listed(self._index(builder, None), self._KEYS) == set(self._KEYS)
        assert _listed(self._index(builder, "dashboard:never"), self._KEYS) == set(self._KEYS)

    @pytest.mark.parametrize("restore", [False, True])
    def test_session_start_and_compaction_render_the_contract_first(
        self, gates, builder, restore: bool
    ) -> None:
        key = f"dashboard:turn-{restore}"
        message, _ = builder.build_message("first turn", is_new_session=True, session_key=key)
        if restore:
            message, _ = builder.build_message(
                "carry on", is_new_session=False, needs_reinjection=True, session_key=key
            )
        # The delivered block is the record's reading: each pointer it keeps is there.
        for key in ("computer-use", "web-browse", _STAYS):
            assert f"read the `{key}` skill" in message
        assert _listed(message, self._KEYS) == {_STAYS, "plain"}

    @pytest.mark.parametrize("restore", [False, True])
    def test_a_slack_turn_on_the_default_agent_leaves_the_same_rows_out(
        self, gates, builder, restore: bool
    ) -> None:
        """Slack names the contract's agent on a turn that itself names none."""

        def turn(fresh: bool) -> str:
            return builder.build_message(
                "look into it",
                is_new_session=fresh,
                needs_reinjection=not fresh,
                session_key=f"slack:C1:{restore}",
                agent=None,
                prompt_agent="kirocrew",
            )[0]

        message = turn(True)
        if restore:
            message = turn(False)
        assert "read the `web-browse` skill" in message
        assert _listed(message, self._KEYS) == {_STAYS, "plain"}

    def test_the_dashboard_count_reads_the_default_contract(
        self, gates, builder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard.handlers.skill_budget import _startup_index

        assert inclusion.default_session_unlisted() == _FEATURE_SKILLS
        counts = _startup_index(builder.skills)
        assert (counts["index_listed"], counts["index_total"]) == (2, len(self._KEYS))
        gates.computer_use = gates.browser = True
        assert inclusion.default_session_unlisted() == ()
        counts = _startup_index(builder.skills)
        assert (counts["index_listed"], counts["index_total"]) == (len(self._KEYS),) * 2


def _shipped_frontmatter() -> dict[str, dict[str, str]]:
    found: dict[str, dict[str, str]] = {}
    for md in sorted(_BUILTIN.rglob("SKILL.md")):
        key = md.parent.relative_to(_BUILTIN).as_posix()
        found[key] = SkillsLoader._parse_frontmatter_text(md.read_text(encoding="utf-8"))
    return found


def _names(text: str, key: str) -> bool:
    return re.search(rf"(?<![\w/-]){re.escape(key)}(?![\w-])", text) is not None


def test_a_gated_skills_own_line_says_why_it_has_no_row() -> None:
    """Search and list still show that line: it names a listed skill, or says macOS."""
    shipped = _shipped_frontmatter()
    listed = set(shipped) - {*_ROWLESS, *_MACOS}
    for key in _ROWLESS:
        assert any(_names(shipped[key]["description"], other) for other in listed), key
    for key in _MACOS:
        assert "macOS" in shipped[key]["description"], key


@pytest.fixture
def shipped_root(tmp_path: Path) -> Path:
    """Every packaged ``SKILL.md`` at its key under one skills folder, as the sync lays them."""
    root = tmp_path / "skills"
    for md in sorted(_BUILTIN.rglob("SKILL.md")):
        dest = root / md.parent.relative_to(_BUILTIN) / "SKILL.md"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(md, dest)
    return root


def test_a_packaged_row_costs_its_key_its_path_and_a_held_description(
    shipped_root: Path, opened, host
) -> None:
    """A row's own words are the description, held to the packaged target."""
    text = _loader(shipped_root, opened).get_context(budget=_BUDGET)
    rows = _rows(text)
    assert "kirocrew-dev/babysit" in rows and len(rows) > 30
    for key, row in rows.items():
        path = shipped_root.joinpath(*key.split("/"), "SKILL.md")
        meta = SkillsLoader._parse_frontmatter_text(path.read_text(encoding="utf-8"))
        said = SkillsLoader._short_desc(meta["description"])
        assert row == f"- **{key}**: {said} -> `{path}`"
        assert len(said) <= OVER_THE_TARGET_BASELINE.get(key, _SHIPPED_DESC_TARGET), key


def test_an_index_with_every_row_gated_still_says_how_to_search(
    tmp_path: Path, opened, host
) -> None:
    """No row is left to size the header by, and the skills are still reached by search."""
    root = tmp_path / "skills"
    for key in (*_ROWLESS, *_MACOS):
        _packaged(root, key)
    counts: dict[str, int] = {}
    text = _loader(root, opened).get_context(budget=_BUDGET, index_counts_out=counts)
    assert "skill_search(query) searches" in text
    assert not _rows(text)
    assert counts == {"listed": 0, "total": 3}
