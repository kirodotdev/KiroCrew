"""The Effect line's owner: its closed words, the downgrade invariant, and the reread.

``effect.py`` is platform-free, so all of this runs on every host. What a real driver
reads back is pinned per driver (``test_computer_use_set_value_macos.py``); where the
line lands in a result is pinned end to end in ``test_mcp_computer_actions.py``.
"""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest
from skill_script_helpers import skill_text

from kiro_crew.computer_use import effect
from kiro_crew.computer_use.types import (
    READBACK_INCONCLUSIVE,
    READBACK_MATCHED,
    READBACK_TIMED_OUT,
    READBACK_UNCHANGED,
    SURFACE_DOCUMENT,
    SURFACE_NATIVE,
    SURFACE_WEB,
    EffectFact,
)
from kiro_crew.testing.clock import ManualClock

_SRC = Path(__file__).resolve().parents[1] / "src" / "kiro_crew"
_EM_DASH = "\u2014"

#: Every code a field can carry, plus one this module has never heard of: an unknown
#: code is the shape a later producer's typo takes, and it must never confirm.
_READBACKS = (
    READBACK_MATCHED,
    READBACK_UNCHANGED,
    READBACK_INCONCLUSIVE,
    READBACK_TIMED_OUT,
    "bogus",
)
_SURFACES = (SURFACE_NATIVE, SURFACE_WEB, SURFACE_DOCUMENT, "bogus")
_FACTS: tuple["EffectFact | None", ...] = (None,) + tuple(
    EffectFact(readback=readback, same_handle=same, surface=surface)
    for readback, same, surface in itertools.product(_READBACKS, (True, False), _SURFACES)
)


def _id(fact: "EffectFact | None") -> str:
    return "none" if fact is None else f"{fact.readback}-{fact.same_handle}-{fact.surface}"


class TestTheVocabularyIsClosed:
    def test_three_values_and_five_reasons(self):
        assert effect.VALUES == (effect.CONFIRMED, effect.NO_CHANGE_SEEN, effect.COULD_NOT_CONFIRM)
        assert len(set(effect.REASONS)) == len(effect.REASONS) == 5

    @pytest.mark.parametrize("fact", _FACTS, ids=_id)
    def test_every_fact_resolves_inside_the_closed_sets(self, fact):
        value, reason = effect.resolve(fact)
        assert value in effect.VALUES
        if value == effect.COULD_NOT_CONFIRM:
            assert reason in effect.REASONS
        else:
            assert reason == ""

    def test_every_fact_renders_one_of_seven_lines(self):
        """Two conclusive lines and one per reason: nothing else ever reaches a result."""
        lines = {effect.line(fact) for fact in _FACTS}
        assert len(lines) == 2 + len(effect.REASONS)
        for text in lines:
            assert text.startswith(effect.EFFECT_PREFIX)
            assert "\n" not in text, "one line"
            assert text.count(effect.EFFECT_PREFIX) == 1
            assert text.endswith(".")
            assert _EM_DASH not in text

    @pytest.mark.parametrize("reason", effect.REASONS)
    def test_a_could_not_confirm_line_names_its_reason(self, reason):
        fact = next(f for f in _FACTS if effect.resolve(f) == (effect.COULD_NOT_CONFIRM, reason))
        assert effect.line(fact).startswith(
            f"{effect.EFFECT_PREFIX}{effect.COULD_NOT_CONFIRM} ({reason}); "
        )

    def test_the_conclusive_lines_name_their_value(self):
        confirmed = EffectFact(readback=READBACK_MATCHED, same_handle=True)
        unchanged = EffectFact(readback=READBACK_UNCHANGED, same_handle=True)
        assert effect.line(confirmed).startswith(effect.EFFECT_PREFIX + effect.CONFIRMED + " (")
        assert effect.line(unchanged).startswith(
            effect.EFFECT_PREFIX + effect.NO_CHANGE_SEEN + " ("
        )

    def test_no_fact_reads_no_readback(self):
        assert effect.resolve(None) == (effect.COULD_NOT_CONFIRM, effect.REASON_NO_READBACK)

    def test_the_refusal_names_the_element_and_the_route_in_order(self):
        text = effect.ERR_WRITE_NOT_APPLIED.format(index=7)
        assert "element 7" in text
        assert text.index("computer_click") < text.index("computer_type_text")
        assert _EM_DASH not in text
        assert effect.EFFECT_PREFIX not in text, "a refusal carries no Effect line"


class TestTheDowngradeInvariant:
    """A producer may only lower certainty: no field can lift what another took away."""

    @pytest.mark.parametrize("fact", _FACTS, ids=_id)
    def test_only_a_bound_native_readback_is_conclusive(self, fact):
        value, _ = effect.resolve(fact)
        bound_native = (
            fact is not None
            and fact.same_handle
            and fact.surface == SURFACE_NATIVE
            and fact.readback in (READBACK_MATCHED, READBACK_UNCHANGED)
        )
        assert (value != effect.COULD_NOT_CONFIRM) == bound_native
        if value == effect.CONFIRMED:
            assert fact is not None and fact.readback == READBACK_MATCHED
        if value == effect.NO_CHANGE_SEEN:
            assert fact is not None and fact.readback == READBACK_UNCHANGED

    @pytest.mark.parametrize(
        ("surface", "reason"),
        [
            (SURFACE_WEB, effect.REASON_WEB_ECHO),
            (SURFACE_DOCUMENT, effect.REASON_DOCUMENT_EDIT),
            ("bogus", effect.REASON_UNREADABLE),
        ],
    )
    def test_a_matching_readback_off_a_native_surface_never_confirms(self, surface, reason):
        fact = EffectFact(readback=READBACK_MATCHED, same_handle=True, surface=surface)
        assert effect.resolve(fact) == (effect.COULD_NOT_CONFIRM, reason)

    def test_a_web_echo_outranks_every_other_readback(self):
        """A web readback is an echo whatever else the fact says, so web is read
        before every readback; only an action that got no answer comes first."""
        readbacks = [r for r in _READBACKS if r != READBACK_TIMED_OUT]
        for readback, same in itertools.product(readbacks, (True, False)):
            fact = EffectFact(readback=readback, same_handle=same, surface=SURFACE_WEB)
            assert effect.resolve(fact) == (effect.COULD_NOT_CONFIRM, effect.REASON_WEB_ECHO)

    def test_a_timed_out_action_outranks_every_other_field(self):
        """Nothing was read back, so no surface or handle can say more than that."""
        for same, surface in itertools.product((True, False), _SURFACES):
            fact = EffectFact(readback=READBACK_TIMED_OUT, same_handle=same, surface=surface)
            assert effect.resolve(fact) == (effect.COULD_NOT_CONFIRM, effect.REASON_TIMED_OUT)

    def test_the_timed_out_line_says_it_may_have_landed_and_where_to_look(self):
        text = effect.line(EffectFact(readback=READBACK_TIMED_OUT, same_handle=False))
        assert text == (
            "Effect: could not confirm (the app did not answer in time; the action may "
            "have landed); check the refreshed state below before you repeat it."
        )
        assert not effect.write_not_applied(
            EffectFact(readback=READBACK_TIMED_OUT, same_handle=True)
        ), "an action that got no answer proves nothing about the old value"

    def test_another_handle_reads_as_no_readback(self):
        fact = EffectFact(readback=READBACK_MATCHED, same_handle=False)
        assert effect.resolve(fact) == (effect.COULD_NOT_CONFIRM, effect.REASON_NO_READBACK)

    @pytest.mark.parametrize("fact", [f for f in _FACTS if f is not None], ids=_id)
    def test_weakening_any_one_field_never_raises_the_value(self, fact):
        """Each weaker spelling of a field resolves to the same value or could not confirm."""
        value, _ = effect.resolve(fact)
        weaker = [
            EffectFact(
                readback=READBACK_INCONCLUSIVE, same_handle=fact.same_handle, surface=fact.surface
            ),
            EffectFact(readback=fact.readback, same_handle=False, surface=fact.surface),
            EffectFact(readback=fact.readback, same_handle=fact.same_handle, surface=SURFACE_WEB),
            EffectFact(
                readback=fact.readback, same_handle=fact.same_handle, surface=SURFACE_DOCUMENT
            ),
        ]
        for weak in weaker:
            assert effect.resolve(weak)[0] in (value, effect.COULD_NOT_CONFIRM), weak


class TestWriteNotApplied:
    @pytest.mark.parametrize("fact", _FACTS, ids=_id)
    def test_only_a_bound_old_value_on_its_own_state_refuses(self, fact):
        expected = (
            fact is not None
            and fact.same_handle
            and fact.readback == READBACK_UNCHANGED
            and fact.surface in (SURFACE_NATIVE, SURFACE_DOCUMENT)
        )
        assert effect.write_not_applied(fact) is expected

    def test_a_web_old_value_proves_nothing(self):
        """The web readback is an echo either way, so its old value is not a refusal."""
        fact = EffectFact(readback=READBACK_UNCHANGED, same_handle=True, surface=SURFACE_WEB)
        assert not effect.write_not_applied(fact)


class TestTheReread:
    """Up to three more reads, 100 ms apart, on the module's own clock."""

    @pytest.fixture
    def clock(self, monkeypatch) -> ManualClock:
        clock = ManualClock()
        clock.install(monkeypatch, effect)
        return clock

    @staticmethod
    def _reader(answers: list[str]):
        reads: list[str] = []

        def read() -> str:
            reads.append(answers[len(reads)])
            return reads[-1]

        return read, reads

    def test_a_settled_first_answer_never_sleeps(self, clock: ManualClock):
        read, reads = self._reader(["new"])
        assert effect.reread(read, lambda a: a == "new") == "new"
        assert reads == ["new"]
        assert clock.sleeps == ()

    def test_it_stops_at_the_first_settled_answer(self, clock: ManualClock):
        read, reads = self._reader(["old", "old", "new", "unused"])
        assert effect.reread(read, lambda a: a == "new") == "new"
        assert reads == ["old", "old", "new"]
        assert clock.sleeps == effect.SOON_WAITS_SECS[:2]

    @pytest.mark.parametrize(
        "takes, looks",
        [
            (0.0, [0.01, 0.03, 0.06, 0.1, 0.2, 0.3]),
            (0.02, [0.1, 0.2, 0.3]),
        ],
        ids=["a quick read", "a slow read"],
    )
    def test_it_looks_soon_and_for_no_longer(
        self, clock: ManualClock, takes: float, looks: "list[float]"
    ):
        """It waits 0.3 s in all, and reads a window that is slow to read three times more."""
        waited: list[float] = []

        def read() -> str:
            waited.append(sum(clock.sleeps))
            clock.advance(takes)
            return "old"

        assert effect.reread(read, lambda a: a == "new") == "old"
        assert waited == pytest.approx([0.0, *looks])


class TestTheLateReread:
    """What an app said yes to and does afterwards is asked again for a second at most."""

    @pytest.fixture
    def clock(self, monkeypatch) -> ManualClock:
        clock = ManualClock()
        clock.install(monkeypatch, effect)
        return clock

    def test_a_settled_first_answer_never_sleeps(self, clock: ManualClock):
        assert effect.reread_late(lambda: "new", lambda a: a == "new") == "new"
        assert clock.sleeps == ()

    def test_it_stops_at_the_first_settled_answer(self, clock: ManualClock):
        answers = iter(["old", "old", "new"])
        assert effect.reread_late(lambda: next(answers), lambda a: a == "new") == "new"
        assert clock.sleeps == (effect.LATE_POLL_SECS,) * 2

    @pytest.mark.parametrize(
        ("takes", "in_all"),
        [(0.0, 1.0), (0.4, 1.26), (5.0, 5.02)],
        ids=["quick reads", "slow reads", "a read that hangs"],
    )
    def test_no_read_starts_after_the_second(self, clock: ManualClock, takes: float, in_all: float):
        """It gives the last answer, and a read that hangs is not made again."""
        start = clock.monotonic()
        began: list[float] = []

        def read() -> int:
            began.append(clock.monotonic() - start)
            clock.advance(takes)
            return len(began)

        assert effect.reread_late(read, lambda a: False) == len(began)
        assert max(began) < effect.LATE_SECS
        assert clock.monotonic() - start == pytest.approx(in_all)


class TestOnlyEffectWordsTheLine:
    """No other computer-use module, and no driver, phrases an Effect line.

    A driver reports an ``EffectFact`` or nothing; the words are ``effect.py``'s alone, so
    a driver cannot claim more than its evidence and the line cannot be written twice.
    """

    _PHRASES = (
        effect.COULD_NOT_CONFIRM,
        effect.NO_CHANGE_SEEN,
        *effect.REASONS,
    )

    @staticmethod
    def _sources() -> dict[str, str]:
        paths = sorted((_SRC / "computer_use").rglob("*.py"))
        paths.append(_SRC / "testing" / "fake_computer_use.py")
        owner = _SRC / "computer_use" / "effect.py"
        return {
            path.relative_to(_SRC).as_posix(): path.read_text(encoding="utf-8")
            for path in paths
            if path != owner
        }

    def test_the_scan_reaches_every_driver(self):
        names = set(self._sources())
        for driver in (
            "computer_use/macos_driver.py",
            "computer_use/windows_driver.py",
            "computer_use/linux_driver.py",
            "computer_use/set_value_macos.py",
            "testing/fake_computer_use.py",
        ):
            assert driver in names

    def test_no_module_but_effect_phrases_the_line(self):
        hits = []
        for name, text in self._sources().items():
            if effect.EFFECT_PREFIX in text:
                hits.append((name, effect.EFFECT_PREFIX))
            folded = text.casefold()
            hits.extend((name, p) for p in self._PHRASES if p.casefold() in folded)
        assert hits == []


def test_a_value_set_in_a_document_window_is_to_be_typed_instead():
    """A toolbar box takes a set value and drops it on return, and it changes the size of
    the selected text only, so the line says both where the model has just set one."""
    fact = EffectFact(readback=READBACK_MATCHED, same_handle=True, surface=SURFACE_DOCUMENT)
    said = effect.line(fact)
    assert "type it with computer_type_text" in said
    assert "only text you selected first" in said
    # Typing adds at the caret, so 32 would become 3232.
    assert "select the old text first" in said


def test_the_skill_explains_every_reason_the_line_can_carry():
    """The model looks the bracketed reason up in the skill's table, so a reason with no
    row there is a line it cannot act on."""
    skill = skill_text(_SRC / "builtin_skills" / "computer-use" / "SKILL.md")
    for reason in effect.REASONS:
        assert f"`{effect.EFFECT_PREFIX}{effect.COULD_NOT_CONFIRM} ({reason}); …`" in skill, reason
