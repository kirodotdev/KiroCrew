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
per independent line, and the plan check when an item closes), and the worker spec's
and ``crewmate:worker.principles`` main d4fa08b4e84's (report-and-end-the-turn
rule, carried as written into the on text too), and the conductor and team-lead
specs' and the member patrol's main a3ac3685ab4's (its parallel-lines paragraph
in all three and its agent-table row in the conductor's, carried as written into
the on text too).
"""

from __future__ import annotations

import hashlib
import inspect
import json
import re
from typing import Any

import pytest

from kiro_crew import (
    agent,
    edition_locks,
    fabric_fields,
    fabric_fields_on,
    fabric_texts,
    fabric_texts_on,
)

#: consumer -> (main's sha256, the trunk's sha256). Every main column equals main
#: a0c32180523's (worker_spec main f746b2b2d63's; conductor_spec, team_lead_spec and
#: member:conductor.patrol main 3b6a41bc3d2's); in CI's merge into main the off side is compared with main's rendering
#: at that first parent instead (``_mains_rendering_shas``).
HASHES = {
    "conductor_spec": (
        "3988e9d9a85736d7c2de08f169e42c4365724d24dbdfe99bb19c729a130fd4aa",
        "185331ecc7d52f4981c7db06b9e7cad41d6b567437348f9bf5688d5586b038b4",
    ),
    "team_lead_spec": (
        "ca5962a3766cc576adf4d7e6392f15d481e5dc39519546252d011b987f4fbc1c",
        "b6d79ca60db68c67549e5bc1ec73910cab9f7f15bd9435a4dc9964c6832745db",
    ),
    "worker_spec": (
        "efde2c2b6f35a4a1f651822a0811b59dcd2921ccedcc044abfa0936f3f7baa91",
        "4615bcea53fc7bbbbf86bf4f3bd563c5089af0395ae4d056b6d5163c30ac41c8",
    ),
    "member:conductor.patrol": (
        "29f939816b29f62e49cfda63d5459e08272444a2975926db7d3066aeaa63bb47",
        "923ef905f28c0b3aea90073a03928dbef1f146266b32269c6c17f0ef72c1fa31",
    ),
    "patrol_message": (
        "49163b5d44afeb7c5bda46e2d2bc2d7634665697b607c58cf03772a1a938a50e",
        "46e56c74c9ad5351c27fb86b329a0d722105fb89122803e7e7038553fe00ad28",
    ),
    "wake_line": (
        "16f030f2ae542a12de0dd53ec7bb66847807ec8e8fa90b7defa80e7c76acfb88",
        "ff53f87722fd9a8f0424b9ed27b129d16a3348e5c9c38fce502104a4b12e2831",
    ),
    "crewmate:conductor.patrol": (
        "851f0a2ebce43a89bb371580642dc9e7378fbe488f206ce700c76b47783e3675",
        "7216592d8e6ab4c425ce21003f89603055a53cf9273537dbb3c22a26fe79baa0",
    ),
    "crewmate:worker.conducts": (
        "a9b96f9359892b2cf027e05d4f916b87bf2f9f4de6640df50059e23b80ee1bd8",
        "b149995e7932d2e5bcd1c6848c4f58ad385abe4c0260574038bd54a0d982b38e",
    ),
    "crewmate:worker.principles": (
        "4bc312745a65044ed3f14597b3ad2012189b226f974a63e9ecf03a893466a506",
        "c5c0e500bfaa97dd1e47d70b06f5519a9cf1fe3c35bc6b9045a73dc563612818",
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
    "crewmate:conductor.patrol": "851f0a2ebce43a89bb371580642dc9e7378fbe488f206ce700c76b47783e3675",
    "crewmate:worker.conducts": "a9b96f9359892b2cf027e05d4f916b87bf2f9f4de6640df50059e23b80ee1bd8",
    "crewmate:worker.principles": "4bc312745a65044ed3f14597b3ad2012189b226f974a63e9ecf03a893466a506",
    "desc:accept_eval": "3c38025179bfe30893705770309575cbee4ae64f3b764bd18e3e5025cc5231ba",
    "desc:accept_eval.items": "2257dd13ccc70a6bf23b1a8a5270dde6e252377d5229ee9f516d5e5e52b3ebf3",
    "desc:work_dispatch": "762803ac730f1f90cd6f76e6aea51e9418b0e567467a621eb66f67a5741da6d5",
    "desc:work_ledger_read": "06633c2c09c6f4e3c22860d04b65c950afb455cc8bedf01fdada3f42cfd7d738",
    "desc:work_ledger_read.compact": "46083d15808fc81b02c46841250b50224d84b4bf4bccc871da2f513cfc5a78f3",
    "patrol_message": "49163b5d44afeb7c5bda46e2d2bc2d7634665697b607c58cf03772a1a938a50e",
    "rule:act_by_status": "20f744daba4fce4067eb5051937230fd650e9f37062c21b28e9df6a9df9da33e",
    "rule:read_message_detail": "63188eece1b24ac47f20e84081c5f53fc7eacebdaa536c7dcb53d313f2950a3c",
    "rule:wake_check": "4ac36c3b6fcb1e3c6fcfa8d704f723d94cd08fcb488d0b1572402e46757065ed",
    "section:conductor:act_by_status": "20f744daba4fce4067eb5051937230fd650e9f37062c21b28e9df6a9df9da33e",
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
    else:
        request.getfixturevalue("monkeypatch").setenv("KIROCREW_RUNTIME_FABRIC", "0")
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


#: Main's renderings of ``_renderings``' consumers, by sha256, run as a fresh process on a
#: fresh home (main has no ``fabric_texts``: its patrol message is the constant itself).
_MAINS_RENDERINGS_SCRIPT = """
import hashlib, json, sys
from pathlib import Path
from kiro_crew import agent, conductor_patrol, crewmate_prompts, ledger_wake
from kiro_crew.agent_files import CONDUCTOR_AGENT_FILENAME, TEAM_LEAD_AGENT_FILENAME
from kiro_crew.agent_materialization import service_agents
from kiro_crew.agent_materialization.worker_agent import worker_prompt
from kiro_crew.context_assembly import member
specs = Path(sys.argv[1])
specs.mkdir(parents=True)
agent.kiro_agents_dir_path = lambda: specs
agent._install_conductor_agent()
service_agents._install_team_lead_agent()
def prompt(name):
    return json.loads((specs / name).read_text(encoding="utf-8"))["prompt"]
out = {
    "conductor_spec": prompt(CONDUCTOR_AGENT_FILENAME),
    "team_lead_spec": prompt(TEAM_LEAD_AGENT_FILENAME),
    "worker_spec": worker_prompt(),
    "member:conductor.patrol": member.ledger_rules_block("conductor.patrol"),
    "patrol_message": conductor_patrol.PATROL_MESSAGE,
    "wake_line": ledger_wake.wake_turn_text("brief"),
}
for key in crewmate_prompts.keys():
    out[f"crewmate:{key}"] = crewmate_prompts.text(key)
for k, v in sorted(out.items()):
    print(k, hashlib.sha256(v.encode("utf-8")).hexdigest())
"""


@pytest.fixture(scope="module")
def mains_at_parent(tmp_path_factory) -> tuple[str | None, dict[str, str], dict[str, str]]:
    """``(rev, renderings, texts)``: in CI's merge into main, main's sha and, by sha256,
    its renderings of the consumers and its text of each wrapped name, run once at that
    first parent; ``(None, {}, {})`` elsewhere, where the pins hold."""
    from runtime_fabric_main_parent import main_parent, main_src, run_python

    rev = main_parent()
    if rev is None:
        return None, {}, {}
    tmp = tmp_path_factory.mktemp("mains_at_parent")
    src = main_src(rev, tmp / "main_tree")
    out = run_python(src, tmp / "r", _MAINS_RENDERINGS_SCRIPT, str(tmp / "specs"))
    texts = run_python(src, tmp / "t", _MAINS_TEXTS_SRC + _MAINS_TEXTS_PRINT)
    return rev, dict(line.split() for line in out.splitlines()), json.loads(texts)


def _skip_where_main_moved(rev: str | None, what: str, at_parent: list[str], pins: list[str]):
    """An on pin carries main's text as pinned: where main's text at the parent differs,
    the pin is carried at our next merge with main, so CI skips it (never on the branch)."""
    if rev is not None and at_parent != pins:
        pytest.skip(
            f"main {rev} moved the text of {what}: carried into the fabric's text at our "
            "next merge with main"
        )


@pytest.mark.parametrize("name", sorted(HASHES))
def test_each_consumer_renders_mains_text_off_and_the_trunks_on(
    fabric, name, tmp_path, monkeypatch, mains_at_parent
):
    from runtime_fabric_main_parent import static_pin

    rev, renderings, _texts = mains_at_parent
    main, trunk = HASHES[name]
    out = _renderings(tmp_path, monkeypatch)
    got = _sha(out[name])
    if not fabric:
        assert got == (renderings[name] if rev else static_pin(got, main, f"{name} off")), name
        return
    _skip_where_main_moved(rev, name, [renderings.get(name, "")], [main])
    assert got == static_pin(got, trunk, f"{name} on"), name


def test_only_the_recorded_names_differ_between_the_two_texts(tmp_path, monkeypatch):
    """The on rendering of every consumer is the off one with only the recorded
    blocks swapped (and the one added section inserted)."""
    names = set(fabric_texts_on.ON_TEXTS) | {
        f"crewmate:{k}" for k in json.loads(_crewmate_fabric_file()) if not k.startswith("_")
    }
    assert names == RECORDED
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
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
            if section in fabric_texts_on.ON_TEXTS:
                expected = expected.replace(text, fabric_texts_on.ON_TEXTS[section], 1)
            if section in fabric_texts_on.ON_INSERTS:
                expected = expected.replace(text, text + fabric_texts_on.ON_INSERTS[section][1], 1)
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
    fields = sorted({f for names in fabric_fields_on.FABRIC_FIELDS.values() for f in names})
    return [re.compile(rf"\b{re.escape(f)}=(?!\")") for f in fields] + [
        re.compile(rf"\b{re.escape(t)}\b") for t in sorted(fabric_fields.FABRIC_TOOLS)
    ]


def test_no_off_text_tells_the_model_to_send_a_gated_name(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    out: dict[str, Any] = _renderings(tmp_path, monkeypatch)
    hits = {
        name: [p.pattern for p in _gated_patterns() if p.search(text)] for name, text in out.items()
    }
    assert {name: found for name, found in hits.items() if found} == {}


def test_an_off_install_replaces_the_prompt_an_on_install_wrote(
    tmp_path, monkeypatch, mains_at_parent
):
    """A gateway that ran on wrote the trunk's text; the install an off start runs
    (``service_boot`` rebuilds every spec at start) writes main's over it."""
    from runtime_fabric_main_parent import static_pin

    from kiro_crew.agent_files import CONDUCTOR_AGENT_FILENAME
    from kiro_crew.agent_materialization.worker_agent import worker_prompt

    specs = tmp_path / "agents"
    specs.mkdir()
    monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: specs)
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    agent._install_conductor_agent()
    written = json.loads((specs / CONDUCTOR_AGENT_FILENAME).read_text(encoding="utf-8"))
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC")
    agent._install_conductor_agent()
    rewritten = json.loads((specs / CONDUCTOR_AGENT_FILENAME).read_text(encoding="utf-8"))
    rev, renderings, _texts = mains_at_parent
    mains = renderings if rev else {name: pins[0] for name, pins in HASHES.items()}
    off = {"conductor_spec": _sha(rewritten["prompt"]), "worker_spec": _sha(worker_prompt())}
    if not rev:
        static_pin(off, {k: mains[k] for k in off}, "the off install's prompts")
    assert off["conductor_spec"] == mains["conductor_spec"]
    assert off["worker_spec"] == mains["worker_spec"]
    _skip_where_main_moved(
        rev, "conductor_spec", [renderings.get("conductor_spec", "")], [HASHES["conductor_spec"][0]]
    )
    on = _sha(written["prompt"])
    assert on == static_pin(on, HASHES["conductor_spec"][1], "conductor_spec on install")


#: The model-read files a person or the Guide reads in either state, by sha256 of
#: main's copy: a static file cannot follow the switch, so each is main's, byte for
#: byte, and the fabric's guidance rides the texts above (``fabric_texts_on``).
# Each value is sha256 of `git show <rev>:src/kiro_crew/<path>`. docs/agent-spec-fields.md
# is main 70091b30253's; docs/work-ledger.md main f746b2b2d63's; docs/subagents.md main 684531414b5's;
# docs/configuration.md is main 70091b30253's; docs/memory-and-learning.md is main 77474d3d2ba's;
# goal-conductor/references/patrol-statuses.md is bbada8bc9ac0's (main 50336802860);
# config/prompt.md is main 7aa5310e3fc's; docs/session-control.md is main 4240bfcd4aa's;
# builtin_skills/goal-conductor/SKILL.md is main f746b2b2d63's;
# the other files are a0c32180523's.
# In CI's merge into main each file is compared with main's copy at that first parent.
MAINS_STATIC_FILE_SHAS = {
    "config/prompt.md": "8b6a4748ad0bc09be40d5917b7d9ad214e556f5891915019c6196e3adb895670",
    "builtin_skills/goal-conductor/SKILL.md": "015f37fed50921340ce004e5e7fa5d3c66c69c685b91e11e7d358477e5e2566e",
    "builtin_skills/goal-conductor/references/dispatch.md": "31eb1701c9cddb7317f30340110e0ec8de96c267a0bd0185f9f433427c97ec57",
    "builtin_skills/goal-conductor/references/patrol-statuses.md": "f997b166408cfa52c630f2c42a68addc45e614cb092cfb1c5efba0ef84d1b42f",
    "builtin_skills/goal-conductor/references/round-close.md": "edf4fa2683813f1cd5cc5d3b482e85562c4876454ebb70c5fc63a3b9250f2e93",
    "builtin_skills/goal-conductor/references/tools-and-evaluator.md": "012debbef55ede2e709de7bed9bcf8e8ecdb6ea73884b0c815873bc10f00a656",
    "builtin_skills/kirocrew-dev/writing-tests/references/memory.md": "b60f89c71328cdf8064dbdd2eb01bbb9c9556bb53561e5f8cca6af02221e8808",
    "docs/agent-spec-fields.md": "a278609341dbb651a26b913963d71f5f21c31f69a76a455f854ca9f883fdc0a1",
    "docs/configuration.md": "fec5bb93545de64f32ffb6d3a16bfaf23a6e951df1a9450dc783d7662dea972b",
    "docs/dynamic-subagent-sizing.md": "536006674d26ee91cffb6620ae2ce4379de14df98516c592d47f54cd6a16e485",
    "docs/memory-and-learning.md": "1868db80e26b0827e9a22d3e9847b60a44d3966327b1b59bf408e8a42061583c",
    "docs/session-control.md": "b9e02c47c1fa5fc6ab28226eabc8fcaf445810e5aea2792b77fabd4b01ad1828",
    "docs/subagents.md": "d9f3516290796528f37f13bf5e50e78c81b7c48b90a5d4e86360a7cc3d39f0f0",
    "docs/work-ledger.md": "f0ece293d2ea5c9702d923ded63681c40503e4e3351bf9089c74ee47b2307d8f",
}


@pytest.mark.parametrize("rel", sorted(MAINS_STATIC_FILE_SHAS))
def test_the_prompt_skills_and_docs_are_mains_byte_for_byte(rel):
    from pathlib import Path

    path = Path(fabric_fields.__file__).parent / rel
    # A Windows checkout writes these with CRLF (no ``.gitattributes`` row keeps them LF);
    # the digest is of git's LF bytes, which every other byte must still match.
    data = path.read_bytes().replace(b"\r\n", b"\n")
    from runtime_fabric_main_parent import main_file, main_parent, static_pin

    rev = main_parent()
    if rev is None:
        got = hashlib.sha256(data).hexdigest()
        assert got == static_pin(got, MAINS_STATIC_FILE_SHAS[rel], f"{rel} sha256")
    else:
        assert data == main_file(rev, f"src/kiro_crew/{rel}"), rev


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
        fabric_texts_on.ON_TEXTS["patrol_message"] if armed_on else conductor_patrol.PATROL_MESSAGE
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
    changed = [name for name in rules if name in fabric_texts_on.ON_TEXTS]
    assert changed
    for name in changed:
        on = fabric_texts_on.ON_TEXTS[name].strip()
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


#: Main's own text of each name, read where main keeps it. The same function runs here
#: and, in CI's merge into main, on main's ``src`` at the first parent, sent there as its
#: own source (``_MAINS_TEXTS_SRC``).
def _mains_text_by_name() -> dict[str, str]:
    """Main's own text of each name the fabric wraps, read where main keeps it (the
    fabric off): a section or rule by its name, the two constants, a crewmate piece, a
    tool description or one of its argument descriptions."""
    from kiro_crew import (
        agent,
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


_MAINS_TEXTS_SRC = inspect.getsource(_mains_text_by_name)
_MAINS_TEXTS_PRINT = """
import hashlib, json
print(json.dumps({k: hashlib.sha256(v.encode("utf-8")).hexdigest()
                  for k, v in _mains_text_by_name().items()}))
"""


def _main_keys(name: str, texts: dict[str, str]) -> list[str]:
    """The keys of *texts* that hold main's text of fabric name *name*."""
    if name.startswith(("crewmate:", "desc:")) or name in ("patrol_message", "wake_read_pointer"):
        return [name]
    return sorted(
        k for k in texts if k.split(":", 2)[-1] == name and k.startswith(("section:", "rule:"))
    )


def test_the_wrapped_names_pinned_are_the_recorded_ones(monkeypatch):
    monkeypatch.delenv(edition_locks.RUNTIME_FABRIC_ENV, raising=False)
    texts = _mains_text_by_name()
    keys = {key for name in RECORDED for key in _main_keys(name, texts)}
    assert all(_main_keys(name, texts) for name in RECORDED)
    assert keys == set(MAINS_TEXT_SHAS)


@pytest.mark.parametrize("name", sorted(RECORDED))
def test_each_wrapped_names_main_text_is_the_one_its_on_text_was_read_against(
    name, monkeypatch, mains_at_parent
):
    """Main's own text of every name the fabric replaces, by sha256, beside the fabric's
    text. A change on main to one of these texts turns this red until someone has
    carried main's change into the fabric's text (``fabric_texts_on.ON_TEXTS``,
    ``crewmate_prompts_fabric.json``) and recorded main's new sha here."""
    from runtime_fabric_main_parent import static_pin

    monkeypatch.delenv(edition_locks.RUNTIME_FABRIC_ENV, raising=False)
    rev, _renderings_at_parent, at_parent = mains_at_parent
    texts = _mains_text_by_name()
    keys = _main_keys(name, texts)
    assert keys, f"{name}: main keeps no text by that name"
    pins = [MAINS_TEXT_SHAS.get(k, "") for k in keys]
    _skip_where_main_moved(rev, name, [at_parent.get(k, "") for k in keys], pins)
    found = [_sha(texts[k]) for k in keys]
    assert found == static_pin(found, pins, f"main's text of {name}"), (
        "main's text changed under this name; carry the change into the fabric's "
        f"text, then record the new sha: {dict(zip(keys, found))}"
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
    assert _words(sentence) in _words(fabric_texts_on.on_text(name) or "")
