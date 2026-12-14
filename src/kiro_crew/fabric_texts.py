"""The one chooser for the texts a model reads that the runtime fabric changes.

With the fabric off a model is told what main tells it: each text has main's
original in its own module, byte for byte, in main's place (``agent_parts.spec_prompts``
sections and rules, ``conductor_patrol.PATROL_MESSAGE``,
``ledger_wake.WAKE_READ_POINTER``), and every chooser here returns it without loading
the fabric's texts. With it on, they come from :mod:`kiro_crew.fabric_texts_on`, by
the same name. The switch is the gateway's frozen value, read when the text is used,
never at import. Every consumer goes through :func:`text`, :func:`sections`,
:func:`joined`, :func:`rules` or :func:`rules_block`.

shortcut: two texts per changed block until the fabric is on by default; that step
deletes the off ones and this module.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from kiro_crew.edition_locks import runtime_fabric_on


def __getattr__(name: str) -> Any:
    """``ON_TEXTS`` and ``ON_INSERTS``, read from :mod:`kiro_crew.fabric_texts_on`.

    shortcut: kept for the callers that still read them here; delete once each
    imports them from ``fabric_texts_on``.
    """
    if name in ("ON_TEXTS", "ON_INSERTS"):
        from kiro_crew import fabric_texts_on

        return getattr(fabric_texts_on, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _on_text(name: str) -> str | None:
    """The fabric's version of *name*, or ``None`` (``fabric_texts_on.on_text``)."""
    from kiro_crew.fabric_texts_on import on_text

    return on_text(name)


def text(name: str, main_text: str) -> str:
    """*main_text* (main's text of *name*) off; the fabric's version on."""
    if not runtime_fabric_on():
        return main_text
    on = _on_text(name)
    return main_text if on is None else on


def sections(base: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
    """A prompt's named *base* sections, main's off; on, each chosen as :func:`text`
    does, with the fabric's added sections after the one they follow."""
    if not runtime_fabric_on():
        return list(base)
    from kiro_crew import fabric_texts_on

    return fabric_texts_on.sections(base)


def joined(base: Iterable[tuple[str, str]]) -> str:
    """The prompt :func:`sections` gives, joined."""
    return "".join(section for _name, section in sections(base))


def rules_block(block: str, main_rules: Mapping[str, str]) -> str:
    """*block*, which quotes each of *main_rules* stripped, with each chosen as
    :func:`text` does."""
    if not runtime_fabric_on():
        return block
    for name, rule in main_rules.items():
        block = block.replace(rule.strip(), text(name, rule).strip())
    return block


def rules(main_rules: Mapping[str, str]) -> dict[str, str]:
    """*main_rules* (a rule dict, by name) with each rule chosen as :func:`text` does."""
    return {name: text(name, rule) for name, rule in main_rules.items()}
