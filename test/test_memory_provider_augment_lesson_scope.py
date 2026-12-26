"""An augmenting provider's block leaves out lessons scoped to another repository.

``render.session_parts`` (``replace`` mode) admits a provider ``rule`` or ``finding``
only when its ``repo:`` scopes admit the session's project (``render.lesson_applies``),
as Crew's own lessons are admitted. ``render.augment_part`` renders the same
provider's items into ``[Memory from <name> (read-only)]`` and applies the same rule
to those two kinds, so a correction written for one repository does not reach a
session in another. Every other kind is rendered whatever its scopes, as in
``replace`` mode.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from kiro_crew.context_assembly import budget as _budgets
from kiro_crew.memory_provider import render
from kiro_crew.memory_provider.contract import MemoryItem, ProviderScope
from kiro_crew.memory_provider.resolver import MemoryRoute

# A ``repo:`` scope names a path fragment its repository holds (``project_scope``).
API = "services/billing_api"
WEB = "apps/storefront_web"
ITEMS = [
    MemoryItem(id="f1", kind="fact", text="The team ships on Thursdays."),
    MemoryItem(
        id="f2", kind="fact", text="The storefront runs on Node 22.", scopes=(f"repo:{WEB}",)
    ),
    MemoryItem(id="r1", kind="rule", text="Use yarn, never npm.", scopes=(f"repo:{WEB}",)),
    MemoryItem(id="r2", kind="finding", text="The api tests need Docker.", scopes=(f"repo:{API}",)),
    MemoryItem(id="r3", kind="rule", text="Write commit subjects in the imperative."),
    MemoryItem(
        id="r4", kind="finding", text="The web build caches in .turbo.", scopes=(f"repo:{WEB}",)
    ),
]


class _Provider:
    def blocking_context(self, scope, query, budget_chars):
        return list(ITEMS)


def _route(mode: str) -> MemoryRoute:
    return MemoryRoute(mode, "app:fake/fake", provider=_Provider(), display_name="Fake")


def _scope(project: str | None) -> ProviderScope:
    return ProviderScope("default", None, "persistent", "dashboard:augment", project=project)


def _ids(text: str, *kinds: str) -> list[str]:
    return [i.id for i in ITEMS if i.text in text and (not kinds or i.kind in kinds)]


def _augment_block(project: str | None) -> str:
    blocks = _budgets.ContextParts()
    render.augment_part(
        blocks,
        _route("augment"),
        scope=_scope(project),
        query_text="build",
        caps=SimpleNamespace(max_context=8_000),
    )
    return "".join(blocks.parts)


def _replace_lessons(project: str | None) -> str:
    caps = _budgets._ResolvedCaps(**{f: 4_000 for f in _budgets._ResolvedCaps.__dataclass_fields__})
    blocks = _budgets.ContextParts()
    placed = render.session_parts(
        blocks,
        _route("replace"),
        scope=_scope(project),
        query_text="build",
        caps=caps,
        include_memory=False,
        include_lessons=True,
        session_key=None,
    )
    return "".join(blocks.parts[index] for index in placed.lessons)


def _repositories(tmp_path: Path) -> tuple[str, str]:
    api, web = tmp_path / "api", tmp_path / "web"
    (api / API).mkdir(parents=True)
    (web / WEB).mkdir(parents=True)
    return str(api), str(web)


def test_each_session_gets_its_own_repositorys_and_unscoped_lessons(tmp_path) -> None:
    api, web = _repositories(tmp_path)

    assert _ids(_augment_block(api)) == ["f1", "f2", "r2", "r3"]
    assert _ids(_augment_block(web)) == ["f1", "f2", "r1", "r3", "r4"]
    # No project: a scoped lesson fails closed.
    assert _ids(_augment_block(None)) == ["f1", "f2", "r3"]


def test_the_block_admits_the_lessons_replace_mode_admits(tmp_path) -> None:
    for project in (*_repositories(tmp_path), None):
        lessons = _ids(_replace_lessons(project))
        assert lessons, project
        assert _ids(_augment_block(project), "rule", "finding") == lessons
