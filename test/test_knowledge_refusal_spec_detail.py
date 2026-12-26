"""The text of a refused knowledge worker names the spec file it loaded and the keys it sets.

``llm_pool_refusals._unconfirmed_spec_detail`` reads the file again after the refusal, so
these tests put real files in an agents folder and stub only which folder and which file
the resolver answers.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import agent as agent_mod
from kiro_crew.agent_files import KNOWLEDGE_AGENT_FILENAME
from kiro_crew.knowledge.llm_pool import AGENT_NAME, _unconfirmed_spec_detail
from kiro_crew.knowledge.llm_pool_refusals import _mounting_keys

#: A spec that mounts nothing.
_EMPTY: dict[str, Any] = {"name": AGENT_NAME, "tools": [], "includeMcpJson": False}
_NO_CLIENT_VIEW = SimpleNamespace(_native_skill_projection=None)


@pytest.fixture
def agents_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(agent_mod, "kiro_agents_dir_path", lambda: tmp_path)
    return tmp_path


def _resolves_to(monkeypatch: pytest.MonkeyPatch, answer: Path | None | Exception) -> None:
    def _resolve(_name: str) -> Path | None:
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(agent_mod, "session_agent_spec_path", _resolve)


def _write(path: Path, spec: object) -> Path:
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


def _with_view(view: object, alias: str | None) -> SimpleNamespace:
    return SimpleNamespace(
        _native_skill_projection=SimpleNamespace(
            specs={AGENT_NAME: view}, aliases={AGENT_NAME: alias} if alias else {}
        )
    )


@pytest.mark.parametrize(
    ("spec", "keys"),
    [
        (_EMPTY, []),
        ({**_EMPTY, "mcpServers": {}, "hooks": {}, "includePowers": False}, []),
        ([], ["(not a JSON object)"]),
        ({"includeMcpJson": False}, ["tools (missing)"]),
        ({"tools": []}, ["includeMcpJson"]),
        ({**_EMPTY, "tools": ["*"], "allowedTools": ["read"]}, ["tools", "allowedTools"]),
        ({**_EMPTY, "mcpServers": {"srv": {"command": "secret"}}}, ["mcpServers"]),
        ({**_EMPTY, "tools": None}, ["tools"]),
        ({**_EMPTY, "includePowers": []}, ["includePowers"]),
        ({**_EMPTY, "includeMcpJson": 0}, ["includeMcpJson"]),
    ],
)
def test_the_keys_that_mount_something_are_named_without_their_values(
    spec: object, keys: list[str]
) -> None:
    assert _mounting_keys(spec) == keys


def test_the_installed_spec_is_named_with_its_keys(
    agents_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write(
        agents_dir / KNOWLEDGE_AGENT_FILENAME,
        {**_EMPTY, "mcpServers": {"srv": {"command": "secret-command"}}},
    )
    _resolves_to(monkeypatch, path)
    assert _unconfirmed_spec_detail(_NO_CLIENT_VIEW) == f"the installed spec {path} sets mcpServers"


def test_a_pinned_spec_is_not_called_the_installed_one(
    agents_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write(agents_dir / "pinned.json", {**_EMPTY, "tools": ["*"]})
    _resolves_to(monkeypatch, path)
    assert _unconfirmed_spec_detail(_NO_CLIENT_VIEW) == f"the spec {path} sets tools"


def test_a_spec_file_that_is_gone_reads_as_missing(
    agents_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = agents_dir / KNOWLEDGE_AGENT_FILENAME
    _resolves_to(monkeypatch, path)
    detail = _unconfirmed_spec_detail(_NO_CLIENT_VIEW)
    assert detail == f"the installed spec {path} is missing or unreadable"


def test_a_resolver_error_or_no_answer_is_the_detail(
    agents_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _resolves_to(monkeypatch, ValueError("two specs share the name"))
    assert _unconfirmed_spec_detail(_NO_CLIENT_VIEW) == "two specs share the name"
    _resolves_to(monkeypatch, None)
    detail = _unconfirmed_spec_detail(_NO_CLIENT_VIEW)
    assert detail == f"no readable spec resolves to {AGENT_NAME!r}"


def test_a_file_that_mounts_nothing_when_read_again_was_rewritten(
    agents_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _resolves_to(monkeypatch, _write(agents_dir / KNOWLEDGE_AGENT_FILENAME, _EMPTY))
    detail = _unconfirmed_spec_detail(_NO_CLIENT_VIEW)
    assert detail.startswith("no file mounts anything when read again")


def test_with_a_view_the_alias_file_is_judged_and_not_the_authored_spec(
    agents_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _resolves_to(monkeypatch, AssertionError("the authored spec was not loaded"))
    path = _write(agents_dir / "crew-view.json", {**_EMPTY, "tools": ["*"]})
    detail = _unconfirmed_spec_detail(_with_view(_EMPTY, "crew-view"))
    assert detail.startswith(f"the published skill-view alias {path} sets tools; ")
    assert "rewritten after Kiro Crew published it" in detail


def test_a_view_that_mounts_something_itself_blames_no_other_tool(agents_dir: Path) -> None:
    _write(agents_dir / "crew-view.json", {**_EMPTY, "tools": ["*"]})
    detail = _unconfirmed_spec_detail(_with_view({**_EMPTY, "hooks": {"a": 1}}, "crew-view"))
    installed = agents_dir / KNOWLEDGE_AGENT_FILENAME
    assert detail.startswith(f"the skill view Kiro Crew prepared from {installed} sets hooks; ")
    assert "rewritten after" not in detail


def test_a_view_with_no_published_alias_says_so(agents_dir: Path) -> None:
    detail = _unconfirmed_spec_detail(_with_view(_EMPTY, None))
    assert detail == "the projection published no skill-view alias for it"


def test_an_unexpected_error_still_gives_a_text(monkeypatch: pytest.MonkeyPatch) -> None:
    def _broken() -> Path:
        raise OSError("no agents folder")

    monkeypatch.setattr(agent_mod, "kiro_agents_dir_path", _broken)
    detail = _unconfirmed_spec_detail(_NO_CLIENT_VIEW)
    assert detail.startswith("no file mounts anything when read again")
