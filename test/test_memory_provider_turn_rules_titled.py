"""A titled rule a replacing provider's session start showed is not sent again per message.

``render.session_parts`` renders a rule with a title as ``- <title>: <rule>`` in
``[Learned corrections]``, and the session's shown-lesson record starts from that
block. The per-message lessons block (``render.turn_lessons_block``, under
``memory.inject_lessons_per_turn``) reads that line as the rule shown, so the rule
does not come back under "relevant to this message", and a ``shadow`` receipt does
not count it as one ``enforce`` would add. A rule the start did not show is still
chosen, and sent untitled, as before.
"""

from __future__ import annotations

from kiro_crew import injection_receipts
from kiro_crew.config import loader
from kiro_crew.context import ContextBuilder
from kiro_crew.context_assembly import budget as _budgets
from kiro_crew.context_assembly import store_admission
from kiro_crew.context_assembly.store_admission import _ShownLessons
from kiro_crew.learn import LessonStore
from kiro_crew.memory import MemoryStore
from kiro_crew.memory_provider import chokepoints, render
from kiro_crew.memory_provider.contract import MemoryItem, ProviderScope
from kiro_crew.memory_provider.resolver import MemoryRoute
from kiro_crew.skills import SkillsLoader

SESSION = "dashboard:titled"
# The session start shows these three; the search also answers LATER.
STARTUP = [
    MemoryItem(id="r1", kind="rule", text="Run the formatter before committing.", title="Git"),
    MemoryItem(
        id="r2",
        kind="rule",
        text="Never force-push a shared branch.",
        title="Git safety",
        meta={"negative": "not even to fix a commit message"},
    ),
    MemoryItem(id="r3", kind="rule", text="Prefer tabs in Makefiles."),
]
LATER = MemoryItem(id="r4", kind="rule", text="Sign every commit you push.", title="Signing")


class _Provider:
    def blocking_context(self, scope, query, budget_chars):
        return list(STARTUP)

    def blocking_search(self, scope, query, limit, kinds):
        return [*STARTUP, LATER]


ROUTE = MemoryRoute("replace", "app:fake/fake", provider=_Provider(), display_name="Fake")
SCOPE = ProviderScope("default", None, "persistent", SESSION)


def _startup_block() -> str:
    caps = _budgets._ResolvedCaps(**{f: 4_000 for f in _budgets._ResolvedCaps.__dataclass_fields__})
    blocks = _budgets.ContextParts()
    placed = render.session_parts(
        blocks,
        ROUTE,
        scope=SCOPE,
        query_text="commit",
        caps=caps,
        include_memory=False,
        include_lessons=True,
        session_key=None,
    )
    assert placed.rules_index is not None
    return blocks.parts[placed.rules_index]


def test_rules_the_start_showed_are_not_chosen_again() -> None:
    startup = _startup_block()
    assert "- Git: Run the formatter before committing.\n" in startup
    assert "- Prefer tabs in Makefiles.\n" in startup
    record = _ShownLessons(startup_block=startup)

    chosen = render.turn_lessons_block(ROUTE, scope=SCOPE, text="commit", shown=record.shown)

    assert chosen == [("r4", LATER.text)]
    record.add(rule for _, rule in chosen)
    assert render.turn_lessons_block(ROUTE, scope=SCOPE, text="commit", shown=record.shown) == []


def test_a_blank_message_chooses_no_rule() -> None:
    # A turn the person did not write, in a session with no request kept, ranks by "".
    assert render.turn_lessons_block(ROUTE, scope=SCOPE, text="", shown=lambda _rule: False) == []


def test_a_shadow_receipt_counts_only_the_rule_the_start_did_not_show(
    monkeypatch, tmp_path
) -> None:
    def shadow(document: dict) -> dict:
        document.setdefault("memory", {})["inject_lessons_per_turn"] = "shadow"
        return document

    loader.config_path().parent.mkdir(parents=True, exist_ok=True)
    loader.update_config_locked(mutate=shadow)
    monkeypatch.setattr(chokepoints, "session_route", lambda memory_store, session_key: ROUTE)
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "workspace"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        lessons=LessonStore(base_dir=tmp_path),
    )
    # Session start's own seeding: the record holds the rules block as sent.
    builder._remember_startup_lessons(SESSION, _startup_block(), shadow=True)

    with injection_receipts.collect() as sink:
        added = store_admission.turn_lessons_block(
            builder,
            "commit",
            SESSION,
            workspace=None,
            memory_store=None,
            project=None,
            member="",
            execution_context=None,
            context_groups=None,
        )

    assert added == ""
    assert sink[injection_receipts.INJECT_LESSONS_PER_TURN]["would_add"] == [LATER.id]
