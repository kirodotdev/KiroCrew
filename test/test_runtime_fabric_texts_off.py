"""With the Runtime Fabric off, every text a model reads is main's; on, the trunk's.

Each consumer renders its text through ``kiro_crew.fabric_texts``: the conductor and
team-lead specs as their installers write them, the worker spec, a Bot conductor's
rules (``context_assembly.member``), the patrol message and the wake line, and the
crewmate pieces the fabric changes. The hashes are of main 7be16d2b480's renderings
(off) and the runtime fabric's (on), taken by the same calls; the conductor, team-lead
and member patrol ones are main 7c8d101d998's and this line's on that main, and the
conductor and team-lead specs' and the member patrol's main add36d38c6d's (its first-step
paragraph in the conductor's, its time sentence and its wake-check wording in all three,
carried as written into the on text too).
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

import pytest

from kiro_crew import agent, edition_locks, fabric_fields, fabric_texts

#: consumer -> (main's sha256, the trunk's sha256).
HASHES = {
    "conductor_spec": (
        "faa8d9aaafdfc5b98f8f31190c535a3adab0c22a027f84b719ef3e7e7530ad67",
        "73aeaf415c3117d364e7973e75b12f4efe3abe6045333382c814d0a360d2956c",
    ),
    "team_lead_spec": (
        "0edd0ec6061fc730d6a1ac0d558f43278547a883669b165a974a5ff7e1a1b594",
        "5b38efa74c575716ad88f91b8d69a995b5da7fec1cab2a40ad9fc1fbe117b84e",
    ),
    "worker_spec": (
        "05fa964af26c1b65e8f549520ff72bbad1aaf7ea0491062d5fc5eb09c2640e32",
        "4b3066e9fef170fa187a182f40ed5b7825131fb1f6acfe72653bf18c29d6863a",
    ),
    "member:conductor.patrol": (
        "1481e02d6a910a072a98b1a5e243d5fd34809c17bd5b1173667bbef1be4c8ca5",
        "b67e876c9903fc1bdf28a74ae9ed0e4dc3311649371e1ded0e587387f4535261",
    ),
    "patrol_message": (
        "a1ed3519fc118e39c3329f633691a9d424e912083f76a282d4b0ba7199eb47e1",
        "a2d44d14fae34daf6ec08899a1a9ddeabb173943707ff370235228afc8f26373",
    ),
    "wake_line": (
        "16f030f2ae542a12de0dd53ec7bb66847807ec8e8fa90b7defa80e7c76acfb88",
        "ff53f87722fd9a8f0424b9ed27b129d16a3348e5c9c38fce502104a4b12e2831",
    ),
    "crewmate:conductor.patrol": (
        "a1079e7b019f682bc6d79c1073077ecbc7cee31182165a4b6cc11e9ada2a12ab",
        "de10b3f7bfd888f89bc071f6c764d6e9b421ce5af1433e06d13f11d1c08137b7",
    ),
    "crewmate:worker.conducts": (
        "b546d2b7284dab394a542dfcfadacb808ddc8d35050175b1adeb5f6af0e7d3a1",
        "819a6e2e102198239cb3c45b1009786d0c509fd50e13c65aafd90bb13532e13e",
    ),
    "crewmate:worker.principles": (
        "28d9a23e94250493b9fc550c609e72cdd437651149f9bbc4cae3211040c39930",
        "418299c3380ab143f79258126c12b2aeb59f982ef99bc6015a679d20e300ee99",
    ),
}

#: Every name the fabric changes: a test fails when one is added or dropped here
#: without its pin, so the two texts cannot drift apart unseen.
RECORDED = {
    "act_by_status",
    "read_message_detail",
    "wake_check",
    "dispatch_in_one_call",
    "steer",
    "tracker",
    "all_tools",
    "patrol_message",
    "wake_read_pointer",
    "crewmate:conductor.patrol",
    "crewmate:worker.conducts",
    "crewmate:worker.principles",
    # Tool descriptions (``test_runtime_fabric_tools_off`` pins them): no rendering here.
    "desc:work_ledger_read",
    "desc:work_ledger_read.compact",
    "desc:accept_eval",
    "desc:accept_eval.items",
    "desc:work_dispatch",
}


#: Main's own text of each wrapped name, by sha256, as read when its fabric text was
#: last brought up to date (``test_each_wrapped_names_main_text_is_the_one_its_on_text_was_read_against``).
MAINS_TEXT_SHAS = {
    "crewmate:conductor.patrol": "a1079e7b019f682bc6d79c1073077ecbc7cee31182165a4b6cc11e9ada2a12ab",
    "crewmate:worker.conducts": "b546d2b7284dab394a542dfcfadacb808ddc8d35050175b1adeb5f6af0e7d3a1",
    "crewmate:worker.principles": "28d9a23e94250493b9fc550c609e72cdd437651149f9bbc4cae3211040c39930",
    "desc:accept_eval": "3c38025179bfe30893705770309575cbee4ae64f3b764bd18e3e5025cc5231ba",
    "desc:accept_eval.items": "2257dd13ccc70a6bf23b1a8a5270dde6e252377d5229ee9f516d5e5e52b3ebf3",
    "desc:work_dispatch": "90f8ace489143bef4626d14a8c6dfc898d4f0745d7db93ebc01a6185289ff8ea",
    "desc:work_ledger_read": "06633c2c09c6f4e3c22860d04b65c950afb455cc8bedf01fdada3f42cfd7d738",
    "desc:work_ledger_read.compact": "46083d15808fc81b02c46841250b50224d84b4bf4bccc871da2f513cfc5a78f3",
    "patrol_message": "a1ed3519fc118e39c3329f633691a9d424e912083f76a282d4b0ba7199eb47e1",
    "rule:act_by_status": "468abab8c4172ba434336495e227005b81db702987cc39ac84e69e4911a17166",
    "rule:read_message_detail": "63188eece1b24ac47f20e84081c5f53fc7eacebdaa536c7dcb53d313f2950a3c",
    "rule:wake_check": "4ac36c3b6fcb1e3c6fcfa8d704f723d94cd08fcb488d0b1572402e46757065ed",
    "section:conductor:act_by_status": "468abab8c4172ba434336495e227005b81db702987cc39ac84e69e4911a17166",
    "section:conductor:dispatch_in_one_call": "a0c499bbcf956debf9e42acb117e1d2bef5c9cade0ee0f4c1b3822956b2a7af9",
    "section:conductor:read_message_detail": "63188eece1b24ac47f20e84081c5f53fc7eacebdaa536c7dcb53d313f2950a3c",
    "section:conductor:steer": "6d295e2039795ed34331f698c8ebfc1cfd8271711b552e253765587f4fa0fb92",
    "section:conductor:tracker": "3d7205d480b7a02f28d5554f3e6051279a7f19511fbbce55eb4fb0791c4ac4a3",
    "section:conductor:wake_check": "4ac36c3b6fcb1e3c6fcfa8d704f723d94cd08fcb488d0b1572402e46757065ed",
    "section:worker:all_tools": "6ed9f1aac2fbd060d77e5ab3523994922650006f9bb76931b1a058ad3815af7d",
    "wake_read_pointer": "b6c501d7b8b15c7607176db3b20acd5ee6c9398dedfd0d1771c9b3c93a1ac415",
}


@pytest.fixture(params=[False, True], ids=["off", "on"])
def fabric(request) -> bool:
    if request.param:
        request.getfixturevalue("runtime_fabric_on")
    return request.param


def _renderings(tmp_path, monkeypatch) -> dict[str, str]:
    from kiro_crew import conductor_patrol, crewmate_prompts, ledger_wake
    from kiro_crew.agent_files import CONDUCTOR_AGENT_FILENAME, TEAM_LEAD_AGENT_FILENAME
    from kiro_crew.agent_materialization import service_agents
    from kiro_crew.agent_materialization.worker_agent import worker_prompt
    from kiro_crew.context_assembly import member

    specs = tmp_path / "agents"
    specs.mkdir(parents=True)
    monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: specs)
    agent._install_conductor_agent()
    service_agents._install_team_lead_agent()

    def prompt(name: str) -> str:
        return json.loads((specs / name).read_text(encoding="utf-8"))["prompt"]

    out = {
        "conductor_spec": prompt(CONDUCTOR_AGENT_FILENAME),
        "team_lead_spec": prompt(TEAM_LEAD_AGENT_FILENAME),
        "worker_spec": worker_prompt(),
        "member:conductor.patrol": member.ledger_rules_block("conductor.patrol"),
        "patrol_message": fabric_texts.text("patrol_message", conductor_patrol.PATROL_MESSAGE),
        "wake_line": ledger_wake.wake_turn_text("brief"),
    }
    for key in crewmate_prompts.keys():
        out[f"crewmate:{key}"] = crewmate_prompts.text(key)
    return out


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_each_consumer_renders_mains_text_off_and_the_trunks_on(fabric, tmp_path, monkeypatch):
    out = _renderings(tmp_path, monkeypatch)
    for name, (main, trunk) in HASHES.items():
        assert _sha(out[name]) == (trunk if fabric else main), name


def test_only_the_recorded_names_differ_between_the_two_texts(tmp_path, monkeypatch):
    """The on rendering of every consumer is the off one with only the recorded
    blocks swapped (and the one added section inserted)."""
    names = set(fabric_texts.ON_TEXTS) | {
        f"crewmate:{k}" for k in json.loads(_crewmate_fabric_file()) if not k.startswith("_")
    }
    assert names == RECORDED
    off = _renderings(tmp_path / "off", monkeypatch)
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    on = _renderings(tmp_path / "on", monkeypatch)
    from kiro_crew.agent_parts import spec_prompts as sp

    for name, sections in (
        ("conductor_spec", sp._CONDUCTOR_PROMPT_SECTIONS),
        ("worker_spec", sp._WORKER_PROMPT_SECTIONS),
    ):
        expected = off[name]
        for section, text in sections:
            if section in fabric_texts.ON_TEXTS:
                expected = expected.replace(text, fabric_texts.ON_TEXTS[section], 1)
            if section in fabric_texts.ON_INSERTS:
                expected = expected.replace(text, text + fabric_texts.ON_INSERTS[section][1], 1)
        assert expected == on[name], name
    changed = {name for name in off if off[name] != on[name]}
    assert {name for name in changed if name.startswith("crewmate:")} <= RECORDED
    assert changed - {n for n in changed if n.startswith("crewmate:")} == set(HASHES) - {
        n for n in HASHES if n.startswith("crewmate:")
    }


def _crewmate_fabric_file() -> str:
    from pathlib import Path

    return (Path(fabric_texts.__file__).with_name("crewmate_prompts_fabric.json")).read_text(
        encoding="utf-8"
    )


def _gated_patterns() -> list[re.Pattern[str]]:
    """Derived from the validators' own table: an argument set (``name=``, not a quoted
    attribute such as a code block's ``summary="..."``) or a tool by name."""
    fields = sorted({f for names in fabric_fields.FABRIC_FIELDS.values() for f in names})
    return [re.compile(rf"\b{re.escape(f)}=(?!\")") for f in fields] + [
        re.compile(rf"\b{re.escape(t)}\b") for t in sorted(fabric_fields.FABRIC_TOOLS)
    ]


def test_no_off_text_tells_the_model_to_send_a_gated_name(tmp_path, monkeypatch):
    out: dict[str, Any] = _renderings(tmp_path, monkeypatch)
    hits = {
        name: [p.pattern for p in _gated_patterns() if p.search(text)] for name, text in out.items()
    }
    assert {name: found for name, found in hits.items() if found} == {}


def test_an_off_install_replaces_the_prompt_an_on_install_wrote(tmp_path, monkeypatch):
    """A gateway that ran on wrote the trunk's text; the install an off start runs
    (``service_boot`` rebuilds every spec at start) writes main's over it."""
    from kiro_crew.agent_files import CONDUCTOR_AGENT_FILENAME
    from kiro_crew.agent_materialization.worker_agent import worker_prompt

    specs = tmp_path / "agents"
    specs.mkdir()
    monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: specs)
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    agent._install_conductor_agent()
    written = json.loads((specs / CONDUCTOR_AGENT_FILENAME).read_text(encoding="utf-8"))
    assert _sha(written["prompt"]) == HASHES["conductor_spec"][1]
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC")
    agent._install_conductor_agent()
    rewritten = json.loads((specs / CONDUCTOR_AGENT_FILENAME).read_text(encoding="utf-8"))
    assert _sha(rewritten["prompt"]) == HASHES["conductor_spec"][0]
    assert _sha(worker_prompt()) == HASHES["worker_spec"][0]


#: Gated names that are also everyday words in other skills (a `settle` animation, an
#: `items` array field): only their set form (``name=``) or their ``work_dispatch``
#: forms count as a mention.
_COMMON_WORDS = {"items", "summary", "limit", "after", "settle"}


@pytest.mark.parametrize(
    "tree, mains_own", [("builtin_skills", set()), ("docs", {"limit"})], ids=["skills", "docs"]
)
def test_every_skill_line_naming_a_gated_name_carries_the_on_condition(tree, mains_own):
    """The skills and the packaged docs are static files: a paragraph that names a fabric
    argument or tool says it needs the preview (in itself or its section's lead), so off
    it teaches nothing main refuses. Main's name none of them this way, except the docs'
    ``spawn_status(limit=...)``, main's own argument (*mains_own*)."""
    from pathlib import Path

    names = {f for fields in fabric_fields.FABRIC_FIELDS.values() for f in fields}
    names |= set(fabric_fields.FABRIC_TOOLS) | {"mcp_request"}
    plain = sorted(names - _COMMON_WORDS)
    mention = re.compile(
        r"\b(" + "|".join(map(re.escape, sorted(names - mains_own))) + r")=(?!\")"
        r"|`(" + "|".join(map(re.escape, plain)) + r")`"
        r"|\b(" + "|".join(map(re.escape, sorted(fabric_fields.FABRIC_TOOLS))) + r")\b"
        r"|with `items`|Pass `items`|\(`items`\)|`items` and templates"
    )
    condition = re.compile(r"Runtime\s+Fabric")
    root = Path(fabric_fields.__file__).parent / tree
    unconditioned, seen = [], 0
    for path in sorted(root.rglob("*.md")):
        for section in re.split(r"\n(?=#{1,6} )", path.read_text(encoding="utf-8")):
            paragraphs = section.split("\n\n")
            lead = condition.search("\n\n".join(paragraphs[:2]))
            for paragraph in paragraphs:
                if mention.search(paragraph):
                    seen += 1
                    if not (lead or condition.search(paragraph)):
                        unconditioned.append(f"{path.relative_to(root)}: {paragraph[:80]}")
    assert seen and unconditioned == []


@pytest.mark.asyncio
@pytest.mark.parametrize("armed_on", [False, True], ids=["armed-off", "armed-on"])
async def test_a_stored_patrol_survives_a_switch_flip(fabric, armed_on, tmp_path):
    """A patrol armed under one state and reloaded under the other keeps firing: both
    texts are shipped texts (main keeps every earlier text the same way across an
    upgrade), so the fire-time check (``is_fixed_patrol_payload``) admits either."""
    from kiro_crew import conductor_patrol
    from kiro_crew.autonudge import AutoNudgeService

    message = (
        fabric_texts.ON_TEXTS["patrol_message"] if armed_on else conductor_patrol.PATROL_MESSAGE
    )
    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        await svc.add(
            slot_key="dashboard:chat-patrol-1",
            message=message,
            idle_secs=conductor_patrol.PATROL_INTERVAL_SECS,
            max_cycles=conductor_patrol.PATROL_MAX_CYCLES,
            watch=conductor_patrol.PATROL_WATCH,
            gate=True,
            default_patrol=True,
        )
    finally:
        svc.stop()
    reloaded = AutoNudgeService(base_dir=tmp_path)
    try:
        reloaded._load()
        stored = reloaded.get_by_slot("dashboard:chat-patrol-1")
        assert stored is not None and stored.message == message
        assert conductor_patrol.is_fixed_patrol_payload(stored)
    finally:
        reloaded.stop()


def test_rules_block_replaces_each_changed_rule_on(runtime_fabric_on):
    """Per rule: with the fabric on, the team lead's block carries each changed rule's
    fabric text and not main's, so a rule ``str.replace`` misses goes red by name."""
    rules = agent._LEDGER_CONDUCTOR_RULES
    block = fabric_texts.rules_block(agent._SHARED_CONDUCTOR_RULES_BLOCK, rules)
    changed = [name for name in rules if name in fabric_texts.ON_TEXTS]
    assert changed
    for name in changed:
        on = fabric_texts.ON_TEXTS[name].strip()
        assert on in block, name
        # Main's text is gone, unless the fabric's only appends to it.
        assert rules[name].strip() in on or rules[name].strip() not in block, name


def test_the_floor_forgets_the_worker_prompt_a_test_cached(monkeypatch):
    """``mate_worker_prompt`` is cached per process and its text is the switch's, so
    the per-test floor clears it: the next test reads its own switch's prompt."""
    from conftest_resets_crewmate import _forget_runtime_fabric_prompt_cache

    from kiro_crew import mate_worker

    _forget_runtime_fabric_prompt_cache()
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    on = mate_worker.mate_worker_prompt()
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC")
    assert mate_worker.mate_worker_prompt() is on
    _forget_runtime_fabric_prompt_cache()
    off = mate_worker.mate_worker_prompt()
    assert off != on


def _mains_text_by_name() -> dict[str, str]:
    """Main's own text of each name the fabric wraps, read where main keeps it (the
    fabric off): a section or rule by its name, the two constants, a crewmate piece, a
    tool description or one of its argument descriptions."""
    from kiro_crew import (
        conductor_patrol,
        crewmate_prompts,
        ledger_wake,
        mcp_dashboard_tool_list,
        mcp_work_tool_list,
    )
    from kiro_crew.agent_parts import spec_prompts as sp

    texts: dict[str, str] = {}
    for label, sections in (
        ("conductor", sp._CONDUCTOR_PROMPT_SECTIONS),
        ("worker", sp._WORKER_PROMPT_SECTIONS),
    ):
        for name, text in sections:
            texts[f"section:{label}:{name}"] = text
    for name, text in agent._LEDGER_CONDUCTOR_RULES.items():
        texts[f"rule:{name}"] = text
    texts["patrol_message"] = conductor_patrol.PATROL_MESSAGE
    texts["wake_read_pointer"] = ledger_wake.WAKE_READ_POINTER
    for key in crewmate_prompts.keys():
        texts[f"crewmate:{key}"] = crewmate_prompts._table()[key]
    for module in (mcp_work_tool_list, mcp_dashboard_tool_list):
        for tool in module._list_tools():
            texts[f"desc:{tool['name']}"] = tool.get("description", "")
            for arg, schema in tool.get("inputSchema", {}).get("properties", {}).items():
                if "description" in schema:
                    texts[f"desc:{tool['name']}.{arg}"] = schema["description"]
    return texts


def _main_keys(name: str, texts: dict[str, str]) -> list[str]:
    """The keys of *texts* that hold main's text of fabric name *name*."""
    if name.startswith(("crewmate:", "desc:")) or name in ("patrol_message", "wake_read_pointer"):
        return [name]
    return sorted(
        k for k in texts if k.split(":", 2)[-1] == name and k.startswith(("section:", "rule:"))
    )


def test_each_wrapped_names_main_text_is_the_one_its_on_text_was_read_against(monkeypatch):
    """Main's own text of every name the fabric replaces, by sha256, beside the fabric's
    text. A change on main to one of these texts turns this red until someone has
    carried main's change into the fabric's text (``fabric_texts.ON_TEXTS``,
    ``crewmate_prompts_fabric.json``) and recorded main's new sha here."""
    monkeypatch.delenv(edition_locks.RUNTIME_FABRIC_ENV, raising=False)
    texts = _mains_text_by_name()
    found = {}
    for name in sorted(RECORDED):
        keys = _main_keys(name, texts)
        assert keys, f"{name}: main keeps no text by that name"
        for key in keys:
            found[key] = _sha(texts[key])
    stale = {k: v for k, v in found.items() if MAINS_TEXT_SHAS.get(k) != v}
    assert not stale and set(found) == set(MAINS_TEXT_SHAS), (
        "main's text changed under these names; carry the change into the fabric's "
        f"text, then record the new sha: {stale}"
    )
