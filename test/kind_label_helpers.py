"""A fake answer to kind routing's label call, for tests that fake ``_call_llm``."""

from __future__ import annotations

import json


def label_answer(prompt: str, kind: str = "fact") -> dict | None:
    """``{"kinds": ...}`` naming every item in a label *prompt* *kind*; ``None`` for any other."""
    if not prompt.startswith("Label stored memory items."):
        return None
    items = json.loads(prompt.split("\nItems: ", 1)[1].split("\nReturn ", 1)[0])
    return {"kinds": {str(item["id"]): kind for item in items}}
