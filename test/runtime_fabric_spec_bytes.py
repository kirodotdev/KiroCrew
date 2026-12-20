"""The runtime fabric's part of the spec files, taken out so main's goldens can judge the rest.

``test_agent_refactor_spec_bytes`` pins the bytes every agent-spec writer puts on disk
(``GOLDEN``, main's). With the fabric on, a few specs differ by the fabric's part only:
a prompt text the fabric's chooser gives in place of main's, and the ``work_grant_mcp``
grant on the goal conductors. :func:`mains_bytes` takes that part out of one spec file,
so the on check is main's own golden, never a second pin: a main change to a spec
moves both states' expectations, and any change the fabric makes beyond its declared
part fails. What each fabric text says is pinned by ``test_runtime_fabric_texts_off.py``.

Called with the fabric on. Plain module, never collected.
"""

from __future__ import annotations

import json
import string
from collections.abc import Callable

import pytest

from kiro_crew import agent, crewmate_prompts, fabric_texts

#: The grant the fabric adds to the goal conductors' specs, and the one it follows.
GRANT = "@kirocrew-dashboard/work_grant_mcp"
GRANT_AFTER = "@kirocrew-dashboard/worker_capabilities"

#: Each prompt text the fabric changes, by the name its spec writer chooses it under: the
#: chooser call, which gives the fabric's text on and main's off. A ``crewmate:<key>``
#: name is a ``crewmate_prompts`` piece, whose fields the writer fills.
_TEXTS: dict[str, Callable[[], str]] = {
    "conductor": lambda: fabric_texts.joined(agent._CONDUCTOR_PROMPT_SECTIONS),
    "shared_rules": lambda: fabric_texts.rules_block(
        agent._SHARED_CONDUCTOR_RULES_BLOCK, agent._LEDGER_CONDUCTOR_RULES
    ),
    "worker": lambda: fabric_texts.joined(agent._WORKER_PROMPT_SECTIONS),
}

#: Each spec file the fabric changes: the texts in its prompt, and whether it carries
#: the grant. Every other file, and every byte not named here, is main's.
FABRIC_SPECS: dict[str, tuple[tuple[str, ...], bool]] = {
    "kirocrew-conductor.json": (("conductor",), True),
    "kirocrew-ledger-conductor.json": (("conductor",), True),
    "kirocrew-team-lead.json": (("shared_rules",), True),
    "kirocrew-worker.json": (("worker",), False),
    "kirocrew-mate-worker.json": (("crewmate:worker.principles",), False),
}


def _parsed(template: str) -> tuple[list[str], list[str | None]]:
    """*template*'s literal runs and its fields, in order."""
    parts = list(string.Formatter().parse(template))
    return [literal for literal, *_ in parts], [field for _lit, field, *_ in parts]


def _swaps(name: str) -> list[tuple[str, str]]:
    """``(the fabric's, main's)`` spans that put text *name* back to main's.

    A whole text, read on and then off; for a crewmate piece, each literal run the
    fabric's template changes, since the writer fills the fields between them. The
    fabric's template must have main's fields, in main's order.
    """
    if name.startswith("crewmate:"):
        mains_template = crewmate_prompts._table()[name.partition(":")[2]]
        fabric_runs, fabric_fields = _parsed(fabric_texts.text(name, mains_template))
        mains_runs, mains_fields = _parsed(mains_template)
        assert fabric_fields == mains_fields, f"{name}: the fabric's fields are not main's"
        pairs = list(zip(fabric_runs, mains_runs))
    else:
        fabric = _TEXTS[name]()
        with pytest.MonkeyPatch.context() as patch:
            patch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
            pairs = [(fabric, _TEXTS[name]())]
    swaps = [(on.strip(), off.strip()) for on, off in pairs if on != off]
    assert swaps and all(on for on, _off in swaps), f"the fabric no longer changes {name!r}"
    return swaps


def mains_bytes(name: str, text: str) -> str:
    """*text* (spec file *name* written with the fabric on) with the fabric's part
    taken out: each declared prompt text put back to main's, and the grant removed.

    Raises ``AssertionError`` when a declared part is not where the fabric puts it,
    so a declaration that no longer holds fails instead of passing unchecked.
    """
    if name not in FABRIC_SPECS:
        return text
    texts, grant = FABRIC_SPECS[name]
    spec = json.loads(text)
    assert json.dumps(spec, indent=2) + "\n" == text, f"{name} is not written as indent=2 JSON"
    prompt = spec["prompt"]
    for key in texts:
        for fabric, mains in _swaps(key):
            assert prompt.count(fabric) == 1, f"{name}: its prompt does not carry {key!r} once"
            prompt = prompt.replace(fabric, mains)
    spec["prompt"] = prompt
    if grant:
        tools = spec["allowedTools"]
        assert tools.count(GRANT) == 1, f"{name}: {GRANT} is not granted once"
        assert tools[tools.index(GRANT) - 1] == GRANT_AFTER, f"{name}: {GRANT} moved"
        tools.remove(GRANT)
        matched = [r for r in spec["permissions"]["rules"] if GRANT[1:] in r.get("match", ())]
        assert len(matched) == 1, f"{name}: {GRANT} is not in exactly one permission rule"
        matched[0]["match"].remove(GRANT[1:])
    return json.dumps(spec, indent=2) + "\n"
