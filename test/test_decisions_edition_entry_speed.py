"""An edition's decision model declares its own speed, as a built-in provider does.

``DecisionModelEntry.latency_ms`` and ``max_in_flight`` are what a caller that paces
itself reads through ``gate.capabilities()`` (the browser's step loop, the desktop
agent's addressee check). Boot bounds both, ``entry_spec`` carries both to the
provider spec, and an entry that declares neither keeps the values every entry was
taken to declare before the fields existed.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import decision_models
from kiro_crew.decisions import provider as provider_mod
from kiro_crew.platform.context import PlatformCompositionError
from kiro_crew.platform.interfaces import DecisionModelEntry, DecisionModelOffer


async def _offered() -> DecisionModelOffer:
    return DecisionModelOffer("offered")


def _entry(**overrides: Any) -> DecisionModelEntry:
    fields: dict[str, Any] = {
        "id": "acme",
        "label": "Acme decision model",
        "description": "The acme model, hosted by its vendor.",
        "consent_text": "Decision text is sent to acme's service.",
        "policy_endpoint": "https://decide.acme.example/v1",
        "model": "acme-decider-1",
        "provider": lambda _config, _model: None,
        "check": _offered,
    }
    fields.update(overrides)
    return DecisionModelEntry(**fields)


class _Registry:
    def __init__(self, *entries: DecisionModelEntry) -> None:
        self._entries = entries

    def entries(self) -> tuple[DecisionModelEntry, ...]:
        return self._entries


def test_an_entry_that_declares_no_speed_keeps_the_values_entries_had() -> None:
    caps = provider_mod.entry_spec(_entry()).capabilities()
    assert (caps.latency_ms, caps.max_in_flight) == (1000, 1)


@pytest.mark.parametrize("omitted", ["left-out", "no-such-field"])
def test_an_entry_with_a_short_timeout_and_no_speed_still_boots(omitted: str) -> None:
    """An edition written before the fields existed, with a budget under the 1000 ms an
    omitted speed is read as."""
    entry: Any = _entry(timeout_ms=500)  # flake-ok: a registry field under test, not a wait
    if omitted == "no-such-field":
        fields = {k: v for k, v in vars(entry).items() if k not in ("latency_ms", "max_in_flight")}
        entry = SimpleNamespace(**fields)
    decision_models.validate_registry(_Registry(entry))
    caps = provider_mod.entry_spec(entry).capabilities()
    assert (caps.latency_ms, caps.max_in_flight) == (1000, 1)


def test_the_declared_speed_reaches_the_provider_spec() -> None:
    entry = _entry(latency_ms=150, max_in_flight=4)
    decision_models.validate_registry(_Registry(entry))
    caps = provider_mod.entry_spec(entry).capabilities()
    assert (caps.latency_ms, caps.max_in_flight) == (150, 4)


@pytest.mark.parametrize(
    ("overrides", "words"),
    [
        ({"latency_ms": 0}, "latency_ms"),
        ({"latency_ms": True}, "latency_ms"),
        ({"latency_ms": 150.0}, "latency_ms"),
        ({"timeout_ms": 800, "latency_ms": 801}, "latency_ms"),
        ({"max_in_flight": 0}, "max_in_flight"),
        ({"max_in_flight": 9}, "max_in_flight"),
        ({"max_in_flight": True}, "max_in_flight"),
        ({"max_in_flight": "2"}, "max_in_flight"),
    ],
    ids=[
        "latency-zero",
        "latency-bool",
        "latency-float",
        "latency-past-its-timeout",
        "in-flight-zero",
        "in-flight-past-the-ceiling",
        "in-flight-bool",
        "in-flight-string",
    ],
)
def test_boot_refuses_a_speed_outside_its_bounds(overrides: dict, words: str) -> None:
    with pytest.raises(PlatformCompositionError, match=words):
        decision_models.validate_registry(_Registry(_entry(**overrides)))


def test_boot_takes_each_bound_itself() -> None:
    decision_models.validate_registry(
        _Registry(
            _entry(
                id="fast",
                timeout_ms=800,  # flake-ok: a registry field under test, not a wait
                latency_ms=800,
                max_in_flight=8,
            ),
            _entry(id="slow", latency_ms=1, max_in_flight=1),
        )
    )
    assert decision_models.MAX_IN_FLIGHT == 8
