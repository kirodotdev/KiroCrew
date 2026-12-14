"""After a compaction, a replacing provider's session gets the rules its latest start showed.

``render.session_parts`` keeps the ``[Learned corrections]`` block a session start
shows, and ``chokepoints.compaction_rules`` sends that copy again on the first turn
after a compaction. When the same session starts again (Reset conversation, a
respawn) and that start shows no rules block, because the person removed the rules
or the provider did not answer, the earlier start's block must not come back.
"""

from __future__ import annotations

from kiro_crew.context_assembly import budget as _budgets
from kiro_crew.memory_provider import chokepoints, render
from kiro_crew.memory_provider.contract import MemoryItem, ProviderScope, ProviderUnavailable
from kiro_crew.memory_provider.resolver import MemoryRoute

RULE = MemoryItem(id="r1", kind="rule", text="Always deploy from the release branch.")


class _Provider:
    """A replacing provider whose rules and health the test changes between starts."""

    def __init__(self) -> None:
        self.items: list[MemoryItem] = [RULE]
        self.down = False
        self.context_calls = 0

    def blocking_context(self, scope, query, budget_chars):
        self.context_calls += 1
        if self.down:
            raise ProviderUnavailable("the provider is restarting")
        return list(self.items)


def _caps():
    return _budgets._ResolvedCaps(**{f: 4_000 for f in _budgets._ResolvedCaps.__dataclass_fields__})


def _start(route: MemoryRoute, session_key: str) -> str:
    blocks = _budgets.ContextParts()
    render.session_parts(
        blocks,
        route,
        scope=ProviderScope("default", None, "persistent", session_key),
        query_text="deploy",
        caps=_caps(),
        include_memory=False,
        include_lessons=True,
        session_key=session_key,
    )
    return "".join(blocks.parts)


def _copy(route: MemoryRoute, session_key: str) -> str:
    return chokepoints.compaction_rules(route, session_key, caps=_caps(), query_text="deploy")


def test_a_rule_removed_before_the_session_starts_again_stays_out_of_the_copy() -> None:
    provider = _Provider()
    route = MemoryRoute("replace", "app:fake/fake", provider=provider, display_name="Fake")
    key = "dashboard:rules-copy-removed"
    assert RULE.text in _start(route, key)
    provider.items = []
    assert "[Learned corrections" not in _start(route, key)
    calls = provider.context_calls

    assert _copy(route, key) == ""
    # Read again, as for a chat this process never started.
    assert provider.context_calls == calls + 1


def test_a_start_the_provider_did_not_answer_leaves_no_earlier_copy() -> None:
    provider = _Provider()
    route = MemoryRoute("replace", "app:fake/fake", provider=provider, display_name="Fake")
    key = "dashboard:rules-copy-down"
    assert RULE.text in _start(route, key)
    provider.down = True
    started = _start(route, key)
    assert "[Memory unavailable]" in started and RULE.text not in started

    # Still down at the compaction: no rules, rather than the earlier start's block.
    assert _copy(route, key) == ""
