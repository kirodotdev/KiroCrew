"""With the Runtime Fabric off, every text a model reads is main's; on, the trunk's.

Each consumer renders its text through ``kiro_crew.fabric_texts``: the conductor and
team-lead specs as their installers write them, the worker spec, a Bot conductor's
rules (``context_assembly.member``), the patrol message and the wake line, and the
crewmate pieces the fabric changes. The hashes are of main 7be16d2b480's renderings
(off) and the runtime fabric's (on), taken by the same calls; the conductor, team-lead
and member patrol ones are main 7c8d101d998's and this line's on that main, and the
conductor and team-lead specs' and the member patrol's main add36d38c6d's (its first-step
paragraph in the conductor's, its time sentence and its wake-check wording in all three,
carried as written into the on text too), and every hash main 41b3bb88f3c's (one worker
per independent line, and the plan check when an item closes).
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
        "8ce231f2958db7706f5219c30a80b4ca6c153040247d01e436ba62173d7c8f3c",
        "bec268baede4779d1e443010f2fbf45525a239688ca26e69c3c79619551539a1",
    ),
    "team_lead_spec": (
        "385c19fe4bc85a204e06e7cca809ffecd847de3fcbb71e97d28e44e4115895b0",
        "a1c39bbd8ee0f1d3589470ec80ad2b13b4e14b914a27cbe9bcf1dec75df1411d",
    ),
    "worker_spec": (
        "8e7023576a63cf94097f0a617f8653e58ef2be66a572d567110941346cf7cd65",
        "2663335889c8e3f1840b601094ba8bb1f0d1bc227ce662ed87ebdf0be2d8b2ad",
    ),
    "member:conductor.patrol": (
        "f0fa4e9c3874f278b4b2c56d333be793282641fbe0369600cde4af8cfa5a059f",
        "c1d3dc07c89f6e0ba655a077d3e88bf8cb70884812f5653929ab9ff1bc0cd8b0",
    ),
    "patrol_message": (
        "bcd1933abe1c684ad4d46451ea29b001fdfb2ed5ffdf788913f9c774a8096d3c",
        "3b4c890273571fab4cefbdd87083d354b9864a71b285a017f79dd3d1c9bbfa8f",
    ),
    "wake_line": (
        "16f030f2ae542a12de0dd53ec7bb66847807ec8e8fa90b7defa80e7c76acfb88",
        "ff53f87722fd9a8f0424b9ed27b129d16a3348e5c9c38fce502104a4b12e2831",
    ),
    "crewmate:conductor.patrol": (
        "08e2dbe9dd50736fcc6768896fdda24a8f9da65503b0bfc3a3b8a0c1b53a1a2d",
        "b5789b50ce58f493b8576ca90acce9d60e5481a8793706d8dbefde09596da733",
    ),
    "crewmate:worker.conducts": (
        "a951ae512063b4505490d83959d115b7abe739eae68d0ac2c7ac80380136c63f",
        "a3e9a9cd92aab85695134a7b56436d0b251df8976a6431538474bb94bcdcf966",
    ),
    "crewmate:worker.principles": (
        "19ac466061c0d166ea1c597a71b107cf7ecb6c51faa1bc16a77c8219ff8181f9",
        "06ce5e272eeba7270df3dcb21701c5cadda5f4a554b199257f6f7bff3f44a818",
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
    "crewmate:conductor.patrol": "08e2dbe9dd50736fcc6768896fdda24a8f9da65503b0bfc3a3b8a0c1b53a1a2d",
    "crewmate:worker.conducts": "a951ae512063b4505490d83959d115b7abe739eae68d0ac2c7ac80380136c63f",
    "crewmate:worker.principles": "19ac466061c0d166ea1c597a71b107cf7ecb6c51faa1bc16a77c8219ff8181f9",
    "desc:accept_eval": "3c38025179bfe30893705770309575cbee4ae64f3b764bd18e3e5025cc5231ba",
    "desc:accept_eval.items": "2257dd13ccc70a6bf23b1a8a5270dde6e252377d5229ee9f516d5e5e52b3ebf3",
    "desc:work_dispatch": "762803ac730f1f90cd6f76e6aea51e9418b0e567467a621eb66f67a5741da6d5",
    "desc:work_ledger_read": "06633c2c09c6f4e3c22860d04b65c950afb455cc8bedf01fdada3f42cfd7d738",
    "desc:work_ledger_read.compact": "46083d15808fc81b02c46841250b50224d84b4bf4bccc871da2f513cfc5a78f3",
    "patrol_message": "bcd1933abe1c684ad4d46451ea29b001fdfb2ed5ffdf788913f9c774a8096d3c",
    "rule:act_by_status": "468abab8c4172ba434336495e227005b81db702987cc39ac84e69e4911a17166",
    "rule:read_message_detail": "63188eece1b24ac47f20e84081c5f53fc7eacebdaa536c7dcb53d313f2950a3c",
    "rule:wake_check": "4ac36c3b6fcb1e3c6fcfa8d704f723d94cd08fcb488d0b1572402e46757065ed",
    "section:conductor:act_by_status": "468abab8c4172ba434336495e227005b81db702987cc39ac84e69e4911a17166",
    "section:conductor:dispatch_in_one_call": "55de5d60863bcbf9d58bb9ea084a4ca60a3cc880eb9cdf3b42ac952c56bf0079",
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
    """A patrol reloaded after a switch flip: with the fabric on both texts are shipped
    texts, so the fire-time check (``is_fixed_patrol_payload``) admits either. Off the
    shipped set is main's, so a row holding the on text is not the fixed patrol, as
    main answers for any text it never shipped."""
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
        if armed_on and not fabric:
            assert not conductor_patrol.is_fixed_patrol_payload(stored)
        else:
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


#: Main's rules added to a text the fabric replaces, each carried into the fabric's
#: version: (fabric name, main's sentence). The one deliberate difference is in the
#: same two texts: with the fabric on, many like items also go in ONE ``work_dispatch``
#: with ``items`` (``dispatch_in_one_call``, ``desc:work_dispatch``).
CARRIED_FROM_MAIN = (
    (
        "dispatch_in_one_call",
        "Several items take several `work_dispatch` calls, sent together in one block: "
        "they do not depend on each other.",
    ),
    (
        "patrol_message",
        "When you close an item, check that the plan still holds, read the whole board "
        "with work_ledger_read, and open the plan's next independent line in this turn; "
        "when the board shows the plan is wrong, rewrite the plan first.",
    ),
    ("desc:work_dispatch", "Dispatch one work item per call (several go in one block)"),
    (
        "crewmate:conductor.patrol",
        "Then per item, one call at a time and in this order; another item's calls do not "
        "wait for these, so different items' steps may share a block:",
    ),
    (
        "crewmate:worker.conducts",
        "Then per sub-item, one call at a time and in this order; another sub-item's calls "
        "do not wait for these, so different sub-items' steps may share a block:",
    ),
    ("crewmate:worker.principles", "{split_line}"),
)


def _words(text: str) -> str:
    return " ".join(text.split())


@pytest.mark.parametrize("name, sentence", CARRIED_FROM_MAIN, ids=[n for n, _ in CARRIED_FROM_MAIN])
def test_main_rule_is_in_mains_text_and_in_the_fabrics(name, sentence, monkeypatch):
    monkeypatch.delenv(edition_locks.RUNTIME_FABRIC_ENV, raising=False)
    texts = _mains_text_by_name()
    keys = _main_keys(name, texts)
    assert keys and all(_words(sentence) in _words(texts[key]) for key in keys)
    assert _words(sentence) in _words(fabric_texts._on_text(name) or "")
