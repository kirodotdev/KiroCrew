"""Switch-off pins for the tool-texts lane's seams: off is main's answer.

Each pins the value main (41b3bb88f3c) gives, so a seam whose switch read is lost
(forced on) turns red here. The fabric's own branch is made observable where its
answer could equal main's by chance: a stand-in that would differ, or raise.
"""

from __future__ import annotations

import hashlib
import importlib
from types import SimpleNamespace

import pytest
from test_conductor_allowed_tools_survive import _edit_allowed, _read, agents_dir  # noqa: F401


@pytest.fixture(autouse=True)
def _switch_off(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


def _stand_in(monkeypatch, module: str, name: str, value) -> None:
    """Replace *module*.*name* when the module exists (main has no fabric module)."""
    try:
        mod = importlib.import_module(module)
    except ImportError:
        return
    monkeypatch.setattr(mod, name, value)


def _refuse(*args, **kwargs):
    raise AssertionError("the fabric's branch ran with the switch off")


def test_off_a_hand_added_grant_main_never_shipped_is_the_users(agents_dir):  # noqa: F811
    """Main's history does not name ``work_grant_mcp``, so a hand-added one is kept."""
    from kiro_crew import agent
    from kiro_crew.agent_files import CONDUCTOR_AGENT_FILENAME

    grant = "@kirocrew-dashboard/work_grant_mcp"
    assert agent._install_conductor_agent() is True
    _edit_allowed(agents_dir, CONDUCTOR_AGENT_FILENAME, lambda lst: lst.append(grant))
    assert agent._install_conductor_agent() is True
    assert _read(agents_dir, CONDUCTOR_AGENT_FILENAME)["allowedTools"][-1] == grant


def test_off_a_prompt_build_embeds_at_mains_priority(monkeypatch):
    from kiro_crew.context_assembly import budget
    from kiro_crew.embeddings import embedding_work

    _stand_in(monkeypatch, "kiro_crew.cpu_lane", "embed_priority", lambda: 99)
    with budget._prompt_build_embedding_deadline(True):
        # B=41b3bb88f3c value: embeddings.PRIORITY_INTERACTIVE
        assert embedding_work.get().priority == 0


def test_off_the_rail_reads_mains_probe_and_adds_no_queued_line(monkeypatch):
    from kiro_crew import resource_status
    from kiro_crew.context_assembly import turn

    line = "[RESOURCES] memory tight"
    status = SimpleNamespace(
        pressure_gb=0, posture="tight", available_gb=1.0, context_line=lambda **kw: line
    )
    monkeypatch.setattr(resource_status, "probe", lambda: status)
    _stand_in(monkeypatch, "kiro_crew.context_turn_fabric", "Rail", _refuse)
    parts = turn.rail_parts(
        project=None,
        context_groups=None,
        board_tags=None,
        minimal_context=False,
        folder_path=None,
        session_key=None,
        agent=None,
        request_prefix_context=None,
    )
    assert parts == [line + "\n\n"]


def test_off_no_fabric_schema_is_offered():
    """Main's registries hold no ``work_grant_mcp`` schema, and off none is added."""
    from kiro_crew import fabric_fields

    assert fabric_fields.schema_of("work_grant_mcp") is None


def test_off_the_ledger_conductor_rules_are_mains_block(monkeypatch, tmp_path):
    from runtime_fabric_main_parent import main_value

    from kiro_crew import agent, fabric_texts

    monkeypatch.setattr(fabric_texts, "text", _refuse)
    block = fabric_texts.rules_block(
        agent._SHARED_CONDUCTOR_RULES_BLOCK, agent._LEDGER_CONDUCTOR_RULES
    )
    # main bc9af61eb559 value: sha256(agent._SHARED_CONDUCTOR_RULES_BLOCK), the text main 143afb2af24 sets
    pin = "d2bbe1a3b2dd01f37aeb0987119167ca0fbf8601b21cbbc7c96d2296179c2260"
    script = (
        "import hashlib\nfrom kiro_crew import agent\n"
        "print(hashlib.sha256(agent._SHARED_CONDUCTOR_RULES_BLOCK.encode()).hexdigest())"
    )
    ours = hashlib.sha256(block.encode()).hexdigest()
    assert ours == main_value(tmp_path, script, pin, ours=ours, what="conductor rules block")
