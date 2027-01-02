"""The steps of a Kiro Agent recipe definition, for the dashboard's recipe detail view.

Read by ``KasWorkflowRouter.recipe_detail``, which redacts and caps each prompt where
it builds its answer (``router._redact_plan``), so the text here is the definition's
own, cut only to bound the redaction's window.
"""

from __future__ import annotations

from typing import Any, Mapping

from kiro_crew.kas_workflows import wire
from kiro_crew.kas_workflows.router_base import MAX_PATHS_PER_DEFINITION, MAX_PROMPT_CHARS


def definition_steps(definition: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Every step of *definition* with its agent and its prompt, in plan order.

    Each entry is ``{"nodeId", "agent", "prompt"}``; ``prompt`` is the step's raw text
    cut to twice ``MAX_PROMPT_CHARS``, or None for a step with none. At most
    ``MAX_PATHS_PER_DEFINITION`` steps, read no deeper than ``wire.MAX_PLAN_DEPTH``.
    """
    out: list[dict[str, Any]] = []

    def walk(nodes: Any, depth: int) -> None:
        if depth > wire.MAX_PLAN_DEPTH or len(out) >= MAX_PATHS_PER_DEFINITION:
            return
        for raw in wire.as_list(nodes):
            node = wire.as_mapping(raw)
            if node is None:
                continue
            node_id = wire.as_str(node.get("id")) or wire.as_str(node.get("nodeId"))
            if wire.as_str(node.get("type")) == wire.NODE_TYPE_STEP and node_id:
                prompt = wire.as_str(node.get("prompt"))
                out.append(
                    {
                        "nodeId": node_id,
                        "agent": wire.as_str(node.get("agent")),
                        "prompt": prompt[: MAX_PROMPT_CHARS * 2] if prompt else None,
                    }
                )
            for key in ("steps", "children", "branches"):
                walk(node.get(key), depth + 1)

    walk(definition.get("steps"), 0)
    return out
