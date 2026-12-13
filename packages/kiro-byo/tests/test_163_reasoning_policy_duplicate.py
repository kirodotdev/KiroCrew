"""Guard against shadowed reasoning policy methods (0.7.3 debloat)."""
from __future__ import annotations

import ast
from pathlib import Path

from kiro_byo.cardinal.reasoning_options import ReasoningOptionsMixin
from kiro_byo.config import ModelSpec


def test_background_type_effort_has_one_canonical_definition():
    source = Path(__file__).resolve().parents[1] / "src/kiro_byo/cardinal/reasoning_options.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "ReasoningOptionsMixin")
    definitions = [node for node in cls.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                   and node.name == "_background_type_effort_default"]
    assert len(definitions) == 1, "Duplicate definitions shadow the earlier method and inflate the runtime"


def test_background_type_effort_retains_selectable_and_fixed_behavior():
    def model(levels: tuple[str, ...], *, mode: str = "auto") -> ModelSpec:
        return ModelSpec(provider_id="test", provider_name="Fixture", model_id="m", name="Fixture",
                         reasoning_mode=mode, effort_supported_levels=levels,
                         effort_default_level=(levels[-1] if levels else ""))

    assert ReasoningOptionsMixin._background_type_effort_default(None) == ""
    assert ReasoningOptionsMixin._background_type_effort_default(model(("low", "high"))) == "low"
    assert ReasoningOptionsMixin._background_type_effort_default(model(("minimal", "high"))) == "minimal"
    assert ReasoningOptionsMixin._background_type_effort_default(model(("medium", "high"))) == "high"
    assert ReasoningOptionsMixin._background_type_effort_default(model(("high",), mode="fixed")) == "high"
