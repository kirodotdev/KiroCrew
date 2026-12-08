"""The harness help the dashboard translates matches the English the server sends.

``website/src/components/agentHarness/serverCopy.ts`` translates a server sentence
only when it matches a catalog row's English exactly, so a reworded sentence here
silently falls back to English on every translated screen. These tests turn that
drift red instead.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from kiro_crew.acp.harness import antigravity as antigravity_mod
from kiro_crew.agent_sdk.backends import ACP_BACKEND_ANTIGRAVITY
from kiro_crew.agent_sdk.host_auth import sign_in_remedy

_CATALOG = Path(__file__).resolve().parents[1] / "website/src/i18n/locales/en.manual.json"
_GROUP = "components.kiroPrerequisiteGate."


def _english(key: str) -> str:
    node = json.loads(_CATALOG.read_text(encoding="utf-8"))
    for part in (_GROUP + key).split("."):
        node = node[part]
    assert isinstance(node, str)
    return node


def _pattern(template: str) -> re.Pattern[str]:
    """The catalog English as the regex ``serverCopy.ts`` builds from it."""
    parts = re.split(r"\{\{(\w+)\}\}", template)
    regex = ""
    for i, part in enumerate(parts):
        if i % 2 == 0:
            regex += re.escape(part)
        elif part == "productName":
            regex += re.escape("Kiro Crew")
        else:
            regex += "(.+?)"
    return re.compile(regex, re.DOTALL)


@pytest.mark.parametrize(
    ("system", "machine"),
    [("Linux", "x86_64"), ("Darwin", "arm64"), ("Windows", "AMD64"), ("Linux", "aarch64")],
)
def test_host_install_steps_match_the_catalog(system: str, machine: str) -> None:
    hint = antigravity_mod.antigravity_install_hint(system, machine)
    assert _pattern(_english("server_copy_antigravity_install")).fullmatch(hint)


def test_any_host_install_steps_match_the_catalog() -> None:
    hint = antigravity_mod.antigravity_install_hint("Plan9", "mips")
    assert hint == antigravity_mod.ANTIGRAVITY_INSTALL_HINT
    assert _pattern(_english("server_copy_antigravity_install_any_host")).fullmatch(hint)


def test_sign_in_remedy_matches_the_catalog() -> None:
    remedy = sign_in_remedy(ACP_BACKEND_ANTIGRAVITY)
    assert _pattern(_english("server_copy_antigravity_sign_in")).fullmatch(remedy)
