"""Tests for ``scripts/check_min_text_size.py``: the 10px floor on dashboard text."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_min_text_size.py"


def _load():
    spec = importlib.util.spec_from_file_location("check_min_text_size", _SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_min_text_size"] = module
    spec.loader.exec_module(module)
    return module


gate = _load()


def test_self_test_probes_agree():
    assert gate.self_test() == 0


def test_only_the_added_lines_are_judged():
    src = "const old = 'text-[9px]'\nconst added = 'text-[8.5px]'\nconst fine = 'text-[10px]'\n"
    assert gate.scan_source(src, {2, 3}) == [(2, "text-[8.5px]")]
