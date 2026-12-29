"""The Strands preset flag table and the gate module read the same names and values."""

from __future__ import annotations

import json
import re
from pathlib import Path

from kiro_crew.acp.harness import strands_presets as presets

GATE = (
    Path(__file__).resolve().parent.parent
    / "src"
    / "kiro_crew"
    / "agent_sdk"
    / "gate_extensions"
    / "strands"
    / "kiro_crew_strands_gate.py"
)


def test_the_gate_reads_every_flag_name_the_table_writes() -> None:
    # The gate imports nothing of Kiro Crew, so it spells the names itself.
    spelled = set(re.findall(r'"(KIROCREW_STRANDS_[A-Z_]+)"', GATE.read_text(encoding="utf-8")))
    assert presets.STRANDS_PRESET_FLAG_NAMES <= spelled


def test_every_row_uses_known_flags_and_values() -> None:
    for preset, flags in presets.STRANDS_PRESET_FLAGS.items():
        assert set(flags) <= presets.STRANDS_PRESET_FLAG_NAMES, preset
        assert flags.get(presets.OPENAI_WIRE_FLAG, "chat") == "chat", preset
        assert flags.get(presets.ANTHROPIC_AUTH_FLAG, "bearer") == "bearer", preset
        assert flags.get(presets.ANTHROPIC_THINKING_FLAG, "extended") == "extended", preset
        drops = flags.get(presets.RESPONSES_DROP_FLAG, "")
        assert set(filter(None, drops.split(","))) <= set(presets.RESPONSES_DROPPABLE), preset
        if presets.CHAT_THINKING_FLAG in flags:
            assert isinstance(json.loads(flags[presets.CHAT_THINKING_FLAG]), dict), preset


def test_the_vendor_thinking_fields_are_the_vendors_own() -> None:
    def thinking(preset: str) -> object:
        return json.loads(presets.strands_preset_flags(preset)[presets.CHAT_THINKING_FLAG])

    assert thinking("moonshot") == {"type": "enabled", "keep": "all"}
    assert thinking("zhipu") == {"type": "enabled", "clear_thinking": False}


def test_a_lookup_is_a_copy_and_an_unknown_preset_has_no_flags() -> None:
    flags = presets.strands_preset_flags("moonshot")
    flags.clear()
    assert presets.strands_chat_wire(presets.strands_preset_flags("moonshot"))
    assert presets.strands_preset_flags("") == {}
    assert presets.strands_preset_flags("no-such-preset") == {}
    assert not presets.strands_chat_wire({})
