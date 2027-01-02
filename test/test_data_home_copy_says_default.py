"""UI copy that names the data home says ``~/.kiro/crew`` is only its default.

The data home follows ``KIROCREW_HOME`` (``config_dir()``), so a string that sends the
reader to a literal ``~/.kiro/crew/...`` points a relocated install at another
instance's files. Each occurrence says "by default" right after the path, or comes
after "(default ", the form ``README.md`` and the catalog already use.
"""

from __future__ import annotations

import json
from pathlib import Path

from kiro_crew.config.schema import SCHEMA_REGISTRY

ROOT = Path(__file__).resolve().parents[1]
LOCALES = ROOT / "website" / "src" / "i18n" / "locales"
HOME = "~/.kiro/crew"

# The values website/src/lib/workerGuidance.ts passes into the worker-guidance copy.
GUIDANCE_VALUES = {"global": "~/.kiro/crew/workers/", "rulesGlobal": "~/.kiro/crew/"}

# This help lists examples from the sensitive-path denylist, not a folder to open.
EXEMPT_HELPS = {"publish.relocate_roots"}


def _says_default(text: str, at: int) -> bool:
    if text[:at].endswith("(default "):
        return True
    end = at
    while end < len(text) and not text[end].isspace():
        end += 1
    return text.startswith((" by default", " (by default"), end)


def _names_bare_home(text: str) -> bool:
    at = text.find(HOME)
    while at != -1:
        if not _says_default(text, at):
            return True
        at = text.find(HOME, at + len(HOME))
    return False


def _catalog_strings(node: object, path: str) -> list[tuple[str, str]]:
    if isinstance(node, str):
        return [(path, node)]
    if isinstance(node, dict):
        return [
            pair
            for key, value in node.items()
            for pair in _catalog_strings(value, f"{path}.{key}" if path else key)
        ]
    return []


def test_every_data_home_path_in_ui_copy_says_it_is_the_default() -> None:
    guidance = (ROOT / "website" / "src" / "lib" / "workerGuidance.ts").read_text(encoding="utf-8")
    for name, value in GUIDANCE_VALUES.items():
        assert f"{name}: '{value}'" in guidance

    bare = []
    for catalog in ("en.json", "en.manual.json"):
        tree = json.loads((LOCALES / catalog).read_text(encoding="utf-8"))
        for key, text in _catalog_strings(tree, ""):
            for name, value in GUIDANCE_VALUES.items():
                text = text.replace("{{" + name + "}}", value)
            if _names_bare_home(text):
                bare.append(f"{catalog}: {key}")
    for entry in SCHEMA_REGISTRY:
        if entry.path not in EXEMPT_HELPS and _names_bare_home(entry.help):
            bare.append(f"help: {entry.path}")

    assert bare == []
