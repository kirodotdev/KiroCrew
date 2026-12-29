"""One table of what the gate sends, for the Decisions card's own test to read.

The line under the main switch and the note about the small model each say what is sent or
who answers. They are written on the page, from the consent GET and the sampled share, so
a condition of the gate the page leaves out makes them false. This builds every record,
address, browser choice, policy and share, asks the gate (``gate.provider_supports``,
``_consented_for``, ``_judge_authority`` and ``_sampled``, which ``decide`` runs in turn),
and the provider registry who then gets the text, and holds ``website/src/test/fixtures/decisionsGateTable.json`` to the answers.
``decisionsCard.browserLine.test.tsx`` holds each sentence to that file.

After a change to the gate or to the GET, write the file again and read what changed::

    python test/test_decisions_gate_table.py
"""

from __future__ import annotations

import json
import tempfile
from hashlib import sha256
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.dashboard.handlers import decisions as handler
from kiro_crew.dashboard.handlers import decisions_offers
from kiro_crew.decisions import capability, consent, gate, impl_llm, local_models, provider

TABLE = Path(__file__).resolve().parents[1] / "website/src/test/fixtures/decisionsGateTable.json"

HOSTED = "https://api.typesafe.ai/v1/systemone"
OTHER = "https://decision-model.invalid/v1/systemone"
SAGEMAKER = "sagemaker://decisions?region=us-west-2"
PRESET = local_models.LOCAL_MODELS[0]
LOCAL = local_models.endpoint_for(PRESET.default_port)

STARTS = ("off", "on", "moved")
SHARES = (0, 50, 100)
#: What the administrator's policy says: nothing, no decision model at all, or not the one
#: the config names; or nothing, in a build that locks the hosted model off. The last two
#: leave the small model judging.
PERMITTED, ALL_REFUSED, MODEL_REFUSED = "permitted", "all refused", "model refused"
LOCKED = "locked by the build"
POLICIES = (PERMITTED, ALL_REFUSED, MODEL_REFUSED, LOCKED)
#: The points that carry the owner's message on the main switch alone.
MESSAGES = ("skills.select", "message.steer", "model.route")


def _session_at(place: int) -> str:
    """A session key whose place among the hundred that a share admits from 0 up is *place*."""
    return next(
        key
        for key in (f"dashboard:session-{n}" for n in range(10_000))
        if int.from_bytes(sha256(key.encode()).digest()[:4], "big") % 100 == place
    )


#: The first and the last session a share can admit, and the two on either side of 50.
SESSIONS = tuple(_session_at(place) for place in (0, 49, 50, 99))
IMAGES = ("browser_images",)

#: What the card reads of the GET to write the browser line.
BROWSER_FIELDS = ("enabled", "permits", "withdrawn", "browser", "browser_images", "browser_sends")


class World:
    """One config, one policy and one record, patched in for the GET and the gate alike."""

    def __init__(self, patch: pytest.MonkeyPatch, folder: Path) -> None:
        self._patch = patch
        self.record = folder / "decisions_consent.json"
        self.refused = PERMITTED
        #: The points the policy refuses on their own (its ``points`` list).
        self.refused_points: tuple[str, ...] = ()
        #: Whether a local model's server answers yet.
        self.serving = True
        self.runner = True
        patch.setattr("kiro_crew.config.loader.decisions_consent_path", lambda: self.record)
        patch.setattr(capability, "is_decisions_denied", self._denied)
        # The runtime attests the preset while it prepares it, and as serving once it runs.
        patch.setattr(
            capability,
            "is_local_preset",
            lambda endpoint, model, serving=True: capability.names_local_preset(endpoint, model)
            and (self.serving or not serving),
        )
        # The record is written thousands of times here, and read back in this process.
        patch.setattr("kiro_crew.atomic_write.os.fsync", lambda _fd: None)
        patch.setattr(
            capability,
            "edition_refuses",
            lambda name: self.refused == LOCKED and name in ("jev", "custom"),
        )
        patch.setattr(
            capability, "targets_denied", lambda *_a, point, **_kw: point in self.refused_points
        )
        patch.setattr(impl_llm, "has_runner", lambda: self.runner)

    def _denied(self, *_surface: Any, provider: str | None = None, **_kw: Any) -> bool:
        asks_the_model = provider not in (None, capability.PROVIDER_NONE)
        if capability.edition_refuses(provider):
            return True
        return self.refused == ALL_REFUSED or (self.refused == MODEL_REFUSED and asks_the_model)

    def configure(self, endpoint: str, share: int, judge: str = "auto") -> SimpleNamespace:
        model = PRESET.model if endpoint == LOCAL else ""
        address = SimpleNamespace(endpoint=endpoint, model=model)
        decisions = SimpleNamespace(
            bucket=share, provider=address, nudge_wake=SimpleNamespace(provider=judge)
        )
        config = SimpleNamespace(decisions=decisions)
        self._patch.setattr(gate, "_snapshot", lambda: config)
        self._patch.setattr("kiro_crew.config.loader.KiroCrewConfig.load", lambda *_a: config)
        return config

    def save(self, start: str, endpoint: str, **answers: Any) -> None:
        """The owner's answers, given while Decisions was on, then the switch's own state."""
        self.record.unlink(missing_ok=True)
        address = OTHER if start == "moved" else endpoint
        given = {name: value for name, value in answers.items() if value is not None}
        consent.save_enabled(True, endpoint=address, **given)
        if start == "off":
            consent.save_enabled(False, endpoint=endpoint)

    def turn_on(self, endpoint: str, **answers: Any) -> None:
        """What the page tells the owner to do: turn it on, or off and on after a move."""
        if not consent.permits(endpoint):
            if consent.is_enabled():
                consent.save_enabled(False, endpoint=endpoint)
            consent.save_enabled(True, endpoint=endpoint)
        if answers:
            consent.save_enabled(consent.KEEP_ENABLED, endpoint=endpoint, **answers)

    def body(self) -> dict:
        return handler._payload(
            consent.load_state(),
            denied=handler._seam_withdrawn(),
            judge_denied=handler._judge_withdrawn(),
        )


def _let(config: Any, session: str, point: str, lane: str = gate.LANE_ENDPOINT) -> bool:
    """Whether the policy's lists let *point*'s request go, the last thing ``decide`` asks."""
    return not gate._targets_denied(config, session, point, "a-model", lane)


def _asked(config: Any, scopes: tuple[str, ...], needs: frozenset[str]) -> bool:
    """Whether the gate lets any session's browser step through, as ``decide`` asks it."""
    return gate.provider_supports(needs, config) and any(
        gate._sampled(
            "browser.step",
            session,
            config,
            consented=gate._consented_for(config, session, "browser.step", scopes),
        )
        and _let(config, session, "browser.step")
        for session in SESSIONS
    )


def _sent(config: Any) -> list[bool]:
    """``[outlines, screenshots]``."""
    return [_asked(config, (), frozenset()), _asked(config, IMAGES, frozenset({"image"}))]


def _judged_by(world: World, config: Any) -> dict:
    """Who judges a loop with conditions of its own, and one that names none."""

    def lane(session: str) -> str | None:
        if not gate.is_enabled(gate.JUDGE_POINT, session_key=session, config=config):
            return None
        armed = gate._consented_for(config, session, gate.JUDGE_POINT)
        name = gate._judge_authority(config, session, endpoint_consented=armed)[0]
        if not _let(config, session, gate.JUDGE_POINT, name):
            return None
        return None if name == gate.LANE_LLM and not world.runner else name

    lanes = {session: lane(session) for session in SESSIONS}
    briefless = {
        name
        for session, name in lanes.items()
        if name and gate.judge_evidence_scope_granted(session_key=session, config=config)
    }
    named = {name for name in lanes.values() if name}
    assert len(named) <= 1
    return {"own": next(iter(named), None), "none": next(iter(briefless), None)}


def _recipient(config: Any, point: str) -> str | None:
    """Who gets *point*'s text for any session: the spec ``decide`` builds, by its egress."""
    found = set()
    for session in SESSIONS:
        if not gate.is_enabled(point, session_key=session, config=config):
            continue
        lane = gate.LANE_ENDPOINT
        if point == gate.JUDGE_POINT:
            armed = gate._consented_for(config, session, point)
            lane = gate._judge_authority(config, session, endpoint_consented=armed)[0]
        if not _let(config, session, point, lane):
            continue
        egress = gate._select_spec(lane, config.decisions.provider).egress
        session_provider = egress == provider.EGRESS_SESSION_PROVIDER
        found.add("session_provider" if session_provider else "decision_model")
    assert len(found) <= 1
    return next(iter(found), None)


def _add(rows: dict[str, dict], seen: dict, answer: dict) -> None:
    """One row per state the page can tell apart. Two that read the same must send the same."""
    key = json.dumps(seen, sort_keys=True)
    assert rows.setdefault(key, {**seen, **answer}) == {**seen, **answer}, seen


def _browser_rows(world: World) -> list[dict]:
    rows: dict[str, dict] = {}
    choices = product(STARTS, (HOSTED, LOCAL, SAGEMAKER), (None, False), (None, True, False))
    policies = (*((policy, ()) for policy in POLICIES), (PERMITTED, ("browser.step",)))
    for (start, endpoint, browser, images), share, (refused, points) in product(
        choices, SHARES, policies
    ):
        config = world.configure(endpoint, share)
        world.refused, world.refused_points = refused, points
        world.save(start, endpoint, browser=browser, browser_images=images)
        body = world.body()
        row = next(row for row in body["points"] if row["id"] == "browser.step")
        seen = {
            "body": {name: body[name] for name in BROWSER_FIELDS},
            "share": share,
            "refused": row["status"] == "refused",
        }
        now = _sent(config)
        world.turn_on(endpoint)
        _add(rows, seen, {"now": now, "turned_on": _sent(config)})
    world.refused_points = ()
    return list(rows.values())


def _judge_rows(world: World) -> list[dict]:
    """Who judges, and whether the decision model gets anything, with and without a model."""
    rows: dict[str, dict] = {}
    policies = (
        *((policy, (), runner) for policy, runner in product(POLICIES, (True, False))),
        *((PERMITTED, points, True) for points in ((gate.JUDGE_POINT,), MESSAGES)),
    )
    for start, chosen, judge, granted, share, (refused, points, runner) in product(
        STARTS, (True, False), ("auto", "llm", "jev"), (False, True), SHARES, policies
    ):
        config = world.configure(HOSTED if chosen else local_models.ENDPOINT_NONE, share, judge)
        world.refused, world.refused_points, world.runner = refused, points, runner
        world.save(start, HOSTED, nudge_evidence=granted)
        body = world.body()
        row = next(row for row in body["points"] if row["id"] == gate.JUDGE_POINT)
        seen = {
            "provider": judge,
            "share": share,
            "model_chosen": chosen,
            "body": {name: body[name] for name in ("enabled", "permits", "withdrawn")},
            "granted": body["nudge_evidence"],
            "messages_refused": all(
                row["status"] == "refused" for row in body["points"] if row["id"] in MESSAGES
            ),
            "row": {name: row[name] for name in ("status", "lane", "every_loop")},
        }
        now = _judged_by(world, config)
        now["messages"] = next(
            (who for point in MESSAGES if (who := _recipient(config, point))), None
        )
        both_on = None
        if chosen and not body["withdrawn"]:  # Else the card offers no switch to turn on.
            world.turn_on(HOSTED, nudge_evidence=True)
            both_on = _judged_by(world, config)
        _add(rows, seen, {"now": now, "both_on": both_on})
    world.refused_points = ()
    return list(rows.values())


def _recipient_rows(world: World) -> list[dict]:
    """For each switch that sends free text: who gets it now, and once it is turned on."""
    rows: dict[str, dict] = {}
    world.runner = True
    for scope, start, endpoint, judge, granted, share, (refused, own) in product(
        ("compaction", "memory_text", "nudge_evidence", "browser"),
        STARTS,
        (HOSTED, LOCAL, SAGEMAKER),
        ("auto", "llm", "jev"),
        (False, True),
        SHARES,
        (*((policy, False) for policy in POLICIES), (PERMITTED, True)),
    ):
        point = next(name for name, key in gate.POINT_SCOPE_KEYS.items() if key == scope)
        config = world.configure(endpoint, share, judge)
        world.refused, world.refused_points = refused, (point,) if own else ()
        world.save(start, endpoint, **{scope: granted})
        body = world.body()
        row = next(row for row in body["points"] if row["id"] == point)
        seen = {
            "scope": scope,
            "provider": judge if point == gate.JUDGE_POINT else None,
            "share": share,
            "body": {name: body[name] for name in ("enabled", "permits", "withdrawn")},
            "granted": body[scope],
            "row": {"status": row["status"], "lane": row.get("lane")},
        }
        now = _recipient(config, point)
        world.turn_on(endpoint, **{scope: True})
        _add(rows, seen, {"recipient": now, "recipient_turned_on": _recipient(config, point)})
    world.refused_points = ()
    return list(rows.values())


#: What can happen after a yes with no new question asked: a config write (the CLI, an
#: editor or an agent's shell), the model picker, which carries a standing consent to a
#: model on this machine and to no other, and an update to a build that locks some models
#: off. ``off_on`` is the owner turning Decisions off and on: it clears what must be asked
#: again.
LATER: tuple[tuple[str, Any], ...] = (
    *(("judge", judge) for judge in ("auto", "llm", "jev")),
    *(("endpoint", address) for address in (HOSTED, SAGEMAKER, LOCAL)),
    ("picker", LOCAL),
    ("picker", HOSTED),
    ("share", 0),
    ("off_on", None),
    ("lts", True),
)
#: Each stored yes, and the point (with a request scope of its own) it lets through.
YESES: dict[str, tuple[str, tuple[str, ...]]] = {
    "main": ("skills.select", ()),
    "tool_args": ("model.route", ("tool_args",)),
    "compaction": ("compaction.keep", ()),
    "memory_text": ("memory.recall", ()),
    "nudge_evidence": (gate.JUDGE_POINT, ()),
    "desktop_text": ("voice.addressed", ()),
    "desktop_app_text": ("computer.task", ()),
    "browser": ("browser.step", ()),
    "browser_images": ("browser.step", IMAGES),
}


def _who(lane: str, config: Any) -> str:
    egress = gate._select_spec(lane, config.decisions.provider).egress
    return {
        provider.EGRESS_SESSION_PROVIDER: "session_provider",
        provider.EGRESS_LOOPBACK: "decision_model_here",
    }.get(egress, "decision_model")


def _receivers(config: Any, switch: str) -> set[tuple[str, str]]:
    """``(which loops, who)`` for every text the gate lets through in this state."""
    point, scopes = YESES[switch]
    session = SESSIONS[0]
    consented = gate._consented_for(config, session, point, scopes)
    if point != gate.JUDGE_POINT:
        sampled = gate._sampled(point, session, config, consented=consented)
        return {("any", _who(gate.LANE_ENDPOINT, config))} if sampled else set()
    lane, authorized = gate._judge_authority(config, session, endpoint_consented=consented)
    if not gate._sampled(point, session, config, consented=authorized):
        return set()
    found = {("own", _who(lane, config))}
    if gate.judge_evidence_scope_granted(session_key=session, config=config):
        found.add(("none", _who(lane, config)))
    return found


def _after(world: World, switch: str, yes: bool, start: tuple[str, str], events: tuple) -> set:
    """Who gets text once *events* followed the answer *yes* given in the state *start*."""
    judge, endpoint = start
    share, world.refused = 100, PERMITTED
    world.configure(endpoint, share, judge)
    if switch == "main":
        world.save("on" if yes else "off", endpoint)
    else:
        world.save("on", endpoint, **{switch: yes})
    config = world.configure(endpoint, share, judge)
    for what, value in events:
        if what == "judge":
            judge = value
        elif what == "share":
            share = value
        elif what in ("endpoint", "picker"):
            endpoint = value
        elif what == "lts":
            world.refused = LOCKED
        config = world.configure(endpoint, share, judge)
        if what == "picker":
            handler._carry_consent(endpoint, config.decisions.provider.model)
        elif what == "off_on":
            consent.save_enabled(False, endpoint=endpoint)
            consent.save_enabled(True, endpoint=endpoint)
    return _receivers(config, switch)


def _later_rows(world: World) -> list[dict]:
    """For each yes, every recipient it can reach by later changes that ask nothing."""
    rows = []
    for switch, address, judge in product(YESES, (HOSTED, LOCAL), ("auto", "llm", "jev")):
        judged = switch == "nudge_evidence"
        if not judged and judge != "auto":
            continue
        events = [e for e in LATER if judged or e[0] != "judge"]
        # Turning Decisions on is itself the main switch's yes, given anew.
        events = [e for e in events if switch != "main" or e[0] != "off_on"]
        last = [(), *((e,) for e in events if e[0] == "judge")]
        reached: set[tuple[str, str]] = set()
        for length in range(3):
            for before, closing in product(product(events, repeat=length), last):
                if before and before[-1][0] == "judge" and closing:
                    continue
                steps = (*before, *closing)
                start = (judge, address)
                # What goes without this yes is not under it.
                reached |= _after(world, switch, True, start, steps) - _after(
                    world, switch, False, start, steps
                )
        rows.append(
            {
                "switch": switch,
                "given": {
                    "judge": judge if judged else None,
                    "address": "this machine" if address == LOCAL else "internet",
                },
                "recipients": [list(pair) for pair in sorted(reached)],
            }
        )
    world.refused = PERMITTED
    return rows


def _build() -> dict:
    with tempfile.TemporaryDirectory() as folder, pytest.MonkeyPatch.context() as patch:
        world = World(patch, Path(folder))
        return {
            "grant_fields": consent.GRANT_FIELDS,
            "browser": _browser_rows(world),
            "judge": _judge_rows(world),
            "recipients": _recipient_rows(world),
            "later": _later_rows(world),
        }


def _written(table: dict) -> str:
    """One row on a line, so a change to the gate reads as the states it changed."""
    parts = [f' "grant_fields": {json.dumps(table["grant_fields"])}']
    for name in ("browser", "judge", "recipients", "later"):
        rows = ",\n".join("  " + json.dumps(row) for row in table[name])
        parts.append(f' "{name}": [\n{rows}\n ]')
    return "{\n" + ",\n".join(parts) + "\n}\n"


@pytest.fixture(scope="module")
def built() -> dict:
    return _build()


def test_the_page_reads_the_table_the_gate_gives(built):
    assert TABLE.read_text(encoding="utf-8") == _written(built), "write the table again"


def test_a_local_model_that_is_still_starting_leaves_the_loops_to_the_small_model(
    tmp_path, monkeypatch
):
    """The row names the judge the gate gives a loop now, and again once the server answers."""
    world = World(monkeypatch, tmp_path)
    # A pinned judge has no other, and no other point is asked: their rows read off meanwhile.
    config = world.configure(LOCAL, 100, "jev")
    world.save("on", LOCAL, nudge_evidence=True)
    for world.serving, status in ((False, "off"), (True, "active")):
        rows = {row["id"]: row["status"] for row in world.body()["points"]}
        assert (rows[gate.JUDGE_POINT], rows["skills.select"]) == (status, status)
        assert (_judged_by(world, config)["own"] is not None) is world.serving
        assert (_recipient(config, "skills.select") is not None) is world.serving
    config = world.configure(LOCAL, 100)
    for world.serving, lane in ((False, gate.LANE_LLM), (True, gate.LANE_JEV)):
        row = next(row for row in world.body()["points"] if row["id"] == gate.JUDGE_POINT)
        assert (row["status"], row["lane"]) == ("active", lane)
        every = lane if world.serving else None  # A loop with no conditions waits for it.
        assert _judged_by(world, config) == {"own": lane, "none": every}
        assert row["every_loop"] is False  # Said of the small model alone.


def test_nothing_goes_at_a_share_of_zero_and_something_at_the_others(built):
    for name, sent in (
        ("browser", lambda row: row["now"][0]),
        ("judge", lambda r: r["now"]["own"]),
    ):
        for share in SHARES:
            answers = [bool(sent(row)) for row in built[name] if row["share"] == share]
            assert answers and any(answers) is (share > 0), (name, share)


def test_a_yes_reaches_only_these_and_no_other_address(built):
    """The record binds the decision model to its address, so a yes never follows an
    address written to the config, and one given for a model here never leaves for another."""
    for row in built["later"]:
        assert row["recipients"], row
        if row["given"]["address"] == "this machine" and row["switch"] == "main":
            assert row["recipients"] == [["any", "decision_model_here"]]
        if row["switch"] != "nudge_evidence":
            assert "session_provider" not in {who for _loops, who in row["recipients"]}


@pytest.mark.parametrize("share", SHARES)
def test_no_surface_is_said_to_send_at_zero(monkeypatch, tmp_path, share):
    """``still_sending`` names the surfaces a refused model still gets messages from."""
    world = World(monkeypatch, tmp_path)
    config = world.configure(HOSTED, share)
    world.save("on", HOSTED)
    reading = {"surfaces": ["slack"], "unbound": False}
    monkeypatch.setattr(capability, "still_sending", lambda **_kw: reading)
    assert decisions_offers.still_sending(config) == (reading if share else None)


if __name__ == "__main__":
    TABLE.write_text(_written(_build()), encoding="utf-8")
