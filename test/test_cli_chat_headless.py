"""``kirocrew chat --headless``: flags, conductor-agent resolution, the run loop and exit codes.

The run loop is driven against a scripted gateway client, so every way a run ends is
pinned without a gateway; the end-to-end run against a real gateway and the fake ACP
backend is in ``test_e2e_smoke.py``.
"""

from __future__ import annotations

import argparse
import errno
import json
import os
import sys
import time
from types import SimpleNamespace

import pytest

from kiro_crew import cli_chat_headless as h
from kiro_crew import crew_mode
from kiro_crew.cloud import aws as cloud_aws  # loaded so conftest pins its confinement off


def _parse(argv):
    from kiro_crew.cli_parser_agent import register_chat_parser

    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    register_chat_parser(sub, argparse.ArgumentParser(add_help=False))
    return parser.parse_args(["chat", *argv])


# ---------- flags ----------
def test_parser_accepts_every_headless_flag(tmp_path):
    a = _parse(
        [
            "--headless",
            "-m",
            "go",
            "--mode",
            "conductor",
            "--approval-mode",
            "trust",
            "--until-done",
            "--idle-grace",
            "5",
            "--cwd",
            str(tmp_path),
            "--timeout",
            "60",
            "--budget",
            "12.5",
            "--json",
        ]
    )
    o = h.options_from_args(a)
    assert (o.mode, o.approval_mode, o.until_done, o.idle_grace) == (
        "conductor",
        "trust",
        True,
        5.0,
    )
    assert (o.cwd, o.timeout, o.budget, o.json) == (str(tmp_path), 60.0, 12.5, True)


def test_approval_mode_offers_only_trust():
    with pytest.raises(SystemExit):
        _parse(["--headless", "-m", "x", "--approval-mode", "yolo"])


def test_message_file_is_read(tmp_path):
    f = tmp_path / "seed.txt"
    f.write_text("from a file", encoding="utf-8")
    assert (
        h.options_from_args(_parse(["--headless", "--message-file", str(f)])).message
        == "from a file"
    )
    f.write_text("from PowerShell", encoding="utf-16")
    with pytest.raises(h.UsageError, match="UTF-8"):
        h.options_from_args(_parse(["--headless", "--message-file", str(f)]))


def test_message_file_refuses_a_sensitive_path():
    # Refused on the path alone, before any open: no file is needed.
    with pytest.raises(h.UsageError, match="sensitive path"):
        h.options_from_args(_parse(["--headless", "--message-file", "~/.aws/credentials"]))


@pytest.mark.parametrize(
    "argv, why",
    [
        (["--headless"], "needs a seed"),
        (["--headless", "-m", "@task"], "cannot open with / or @"),
        (["--headless", "-m", " /compact"], "cannot open with / or @"),
        (["--headless", "-m", "x", "--mode", "conductor", "--agent", "kirocrew"], "--agent cannot"),
        (["--headless", "-m", "x", "--cwd", "relative/dir"], "--cwd must be"),
        (["--headless", "-m", "x", "--timeout", "-1"], "--timeout must not"),
        (["--headless", "-m", "x", "--budget", "-2"], "--budget must not"),
    ],
)
def test_bad_flag_sets_are_usage_errors(argv, why):
    with pytest.raises(h.UsageError, match=why):
        h.options_from_args(_parse(argv))


@pytest.mark.parametrize("flag", ["--timeout", "--budget", "--idle-grace"])
@pytest.mark.parametrize("value", ["nan", "-nan", "NaN", "inf", "-inf", "infinity"])
def test_a_non_finite_cap_is_a_usage_error(flag, value):
    # `credits >= nan` is always False, so a NaN cap would never fire.
    with pytest.raises(h.UsageError, match=f"{flag} must be a finite number"):
        h.options_from_args(_parse(["--headless", "-m", "x", f"{flag}={value}"]))


@pytest.mark.parametrize("flag", ["timeout", "budget", "idle_grace"])
@pytest.mark.parametrize("value", ["0", "1.5", "3600"])
def test_a_finite_cap_is_kept_as_given(flag, value):
    opt = f"--{flag.replace('_', '-')}={value}"
    o = h.options_from_args(_parse(["--headless", "-m", "x", opt]))
    assert getattr(o, flag) == float(value)


def test_headless_flags_need_headless():
    assert (
        h.refuse_headless_flags_without_headless(_parse(["-m", "x", "--until-done"]))
        == "--until-done"
    )
    assert h.refuse_headless_flags_without_headless(_parse(["-m", "x", "--json"])) == "--json"
    assert h.refuse_headless_flags_without_headless(_parse(["-m", "x"])) == ""


def test_main_usage_error_exits_2(capsys):
    assert h.main(_parse(["--headless"])) == h.EXIT_USAGE


@pytest.mark.parametrize("marker", ["env", "confinement"])
def test_main_refuses_inside_an_agent_session(monkeypatch, capsys, marker):
    def no_sign_in(self):
        raise AssertionError("an agent-session run must not sign in")

    monkeypatch.setattr(h.GatewayClient, "sign_in", no_sign_in)
    if marker == "env":
        monkeypatch.setenv("KIROCREW_SESSION_KEY", "agent-slot")
    else:
        monkeypatch.setattr(cloud_aws, "_agent_confinement", lambda: True)
    argv = ["--headless", "--approval-mode", "trust", "-m", "go", "--json"]
    assert h.main(_parse(argv)) == h.EXIT_USAGE
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "refused inside an agent session" in captured.err
    assert "normal terminal" in captured.err


# ---------- conductor agent ----------
def _cfg(value):
    return SimpleNamespace(agent=SimpleNamespace(crew_mode_agent=value))


def test_conductor_agent_default_when_unset():
    got = h.resolve_conductor_agent(_cfg(""))
    assert got == {
        "name": crew_mode.DEFAULT_CREW_MODE_AGENT,
        "source": "default",
        "configured": crew_mode.DEFAULT_CREW_MODE_AGENT,
    }


def test_conductor_agent_from_config():
    got = h.resolve_conductor_agent(_cfg("kirocrew-ledger-conductor"))
    assert got["name"] == "kirocrew-ledger-conductor" and got["source"] == "config"


def test_conductor_agent_fallback_when_unusable(monkeypatch):
    monkeypatch.setattr(crew_mode, "_unusable", {"no-such-agent": "kirocrew-conductor"})
    got = h.resolve_conductor_agent(_cfg("no-such-agent"))
    assert got == {
        "name": "kirocrew-conductor",
        "source": "fallback",
        "configured": "no-such-agent",
    }


# ---------- reading the run ----------
def _usage_rows(rows, age_days=0.0):
    """Append per-turn usage rows, written *age_days* ago, to that day's shard."""
    from datetime import datetime

    from kiro_crew.dashboard.handlers.usage import _shard_path_for

    now = datetime.fromtimestamp(time.time() - age_days * 86400).astimezone()
    path = _shard_path_for(now)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        for slot, credits in rows:
            row = {"_type": "tokens", "ts": now.isoformat(), "slot": slot, "credits": credits}
            f.write(json.dumps(row) + "\n")
        f.write("not json\n")


def test_run_spend_counts_a_turn_that_left_no_reply(monkeypatch, tmp_path):
    # A conductor turn that ends on tool calls has no reply row, so no turn_stats
    # footer in its transcript; its usage row is the only record of what it cost.
    slot = "chat-6-1800000006"
    monkeypatch.setattr(h, "transcript_path", lambda k: tmp_path / f"dashboard_{k}.jsonl")
    rows = [
        {"_type": "metadata"},
        {"role": "user", "content": "go"},
        {"role": "tool", "content": "autonudge_stop"},
        {"role": "user", "content": "continue"},
        {"role": "assistant", "content": "done", "meta": {"turn_stats": {"credits": 0.25}}},
    ]
    h.transcript_path(slot).write_text("".join(json.dumps(r) + "\n" for r in rows))
    _usage_rows([(slot, 1.5), (slot, 0.25)])

    class Gw:
        def call(self, method, path, body=None, timeout=60):
            return {"agents": []}

    assert h.run_spend(Gw(), {slot}, time.time() - 60, h.Spawns()) == 1.75


def test_usage_credits_sums_each_slots_rows():
    since = time.time() - 60
    _usage_rows([("chat-7-1800000007", 1.5), ("chat-7-1800000007", 0.25)])
    _usage_rows([("chat-8-1800000008", 2.0), ("chat-7-1800000007", True)])
    assert h.usage_credits({"chat-7-1800000007"}, since) == 1.75
    assert h.usage_credits({"chat-7-1800000007", "chat-8-1800000008"}, since) == 3.75
    assert h.usage_credits({"chat-9-1800000009"}, since) == 0.0


def test_usage_credits_keeps_every_turn_of_a_long_run():
    # A run past the Spend view's 7-day window still counts its first turns, so a
    # --budget over a long run is not reset by old turns ageing out.
    slot = "chat-5-1800000005"
    _usage_rows([(slot, 4.0)], age_days=12)
    _usage_rows([(slot, 1.0)], age_days=8)
    _usage_rows([(slot, 0.5)])
    assert h.usage_credits({slot}, time.time() - 10 * 86400) == 1.5
    assert h.usage_credits({slot}, time.time() - 13 * 86400) == 5.5


def test_classify_failure():
    assert (
        h.classify_failure("KAS runs through kiro-cli's relay. Not signed in to Kiro.")
        == "not_signed_in"
    )
    assert h.classify_failure("The sandbox is unavailable on this host") == "sandbox_refused"
    assert h.classify_failure("model unavailable") == "error"


def test_exit_codes_are_distinct():
    # `detached` is a successful start, so it shares done's 0; every other way a
    # run ends has a code of its own.
    ends = {k: v for k, v in h.STATUS_EXIT.items() if k != "detached"}
    assert len(set(ends.values())) == len(ends)
    assert h.STATUS_EXIT["done"] == 0 and h.STATUS_EXIT["asked"] == 3
    assert h.STATUS_EXIT["detached"] == h.EXIT_DONE


# ---------- the run loop ----------
ROOT = "chat-1-1800000000"
WORKER = "chat-2-1800000001"


class FakeGateway:
    """Answers the run's requests from a script of per-poll states.

    Each state: ``row`` (the root's slot row), ``worker`` (a worker's row, listed only
    with ``crew=all``, as the owner's slot list does), ``text`` / ``role`` (the root's
    last turn) and ``cards`` (pending question cards).
    """

    def __init__(self, states, *, slot_extra=None, catalog=None):
        self.states = list(states)
        self.calls = []
        self.slot_extra = slot_extra or {}
        self.catalog = catalog or {}
        self.i = -1

    def sign_in(self):
        self.calls.append(("SIGN_IN", "", None))

    def call(self, method, path, body=None, timeout=60):
        self.calls.append((method, path, body))
        if path == "/api/agents/catalog":
            return self.catalog
        if path == "/api/chat/slots" and method == "POST":
            return {
                "key": ROOT,
                "agent": (body or {}).get("agent", "kirocrew"),
                "trust": (body or {}).get("start_mode") == "trust",
                **self.slot_extra,
            }
        if path.startswith("/api/chat/slots?") and method == "GET":
            self.i = min(self.i + 1, len(self.states) - 1)
            state = self.states[self.i]
            rows = [dict(state.get("row", {}), key=ROOT)]
            if "worker" in state and "crew=all" in path:
                rows.append(dict(state["worker"], key=WORKER))
            return rows
        if path == f"/api/chat/slots/{ROOT}" and method == "GET":
            state = self.states[self.i]
            text = state.get("text", "")
            turn = [{"role": state.get("role", "assistant"), "content": text}] if text else []
            return {
                "messages": [{"role": "user", "content": "go"}] + turn,
                **state.get("detail", {}),
            }
        if path == "/api/ask-question/pending":
            return {"pending": self.states[self.i].get("cards", [])}
        return {}


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += max(s, 1.0)


def _item(state, worker=None, **extra):
    """One board row, as ``GET /api/crew-board`` returns it."""
    return {
        "item_id": "it_00000001",
        "title": "t",
        "state": state,
        "worker_session_key": worker,
        **extra,
    }


def _opts(caps=None, **kw):
    """Options; the duration caps come in one dict, applied as attributes."""
    o = h.Options(message="go", **kw)
    for k, v in (caps or {}).items():
        o.__dict__[k] = v
    return o


def _run(
    opts,
    gw,
    monkeypatch,
    *,
    items=None,
    credits=0.0,
    cfg=None,
    poll_secs=1.0,
    clock=None,
):
    monkeypatch.setattr(
        h, "ledger_items", lambda client, slot: items() if callable(items) else (items or [])
    )
    monkeypatch.setattr(
        h, "usage_credits", lambda slots, since: credits() if callable(credits) else credits
    )
    monkeypatch.setattr(
        h, "transcript_path", lambda slot: __import__("pathlib").Path(f"/x/dashboard_{slot}.jsonl")
    )
    clock = clock if clock is not None else Clock()
    return h.run(opts, gw, cfg or _cfg(""), clock=clock, sleep=clock.sleep, poll_secs=poll_secs)


BUSY = {"row": {"running": True}}
REPLY = {"row": {}, "text": "done, pong"}


def test_single_turn_done(monkeypatch, capsys):
    gw = FakeGateway([BUSY, REPLY])
    r = _run(_opts(), gw, monkeypatch)
    assert (r.status, r.completed, r.asks) == ("done", True, 0)
    seed = {
        "message": "go",
        "slot": ROOT,
        "agent": "kirocrew",
        "unattended": True,
        "run_id": r.run_id,
    }
    assert ("POST", "/api/chat?ws=1", seed) in gw.calls
    assert len(r.run_id) == 16 and r.to_json()["run_id"] == r.run_id
    assert not any(c[1] == "/api/chat/mode" for c in gw.calls)
    assert r.to_json()["exit_code"] == 0 and r.transcript.endswith(f"dashboard_{ROOT}.jsonl")
    assert "headless: poll=2 busy=0" in capsys.readouterr().err


def test_approval_mode_trust_opens_its_chat_on_trust_at_create(monkeypatch):
    gw = FakeGateway([REPLY])
    r = _run(_opts(approval_mode="trust"), gw, monkeypatch)
    (create,) = [c[2] for c in gw.calls if c[:2] == ("POST", "/api/chat/slots")]
    assert create["start_mode"] == "trust"
    # No `/api/chat/mode` at all: on the owner route a pick ends a declared YOLO grant.
    assert not any(c[1] == "/api/chat/mode" for c in gw.calls)
    assert (r.status, r.approval_mode) == ("done", "trust")


@pytest.mark.parametrize(
    "refusal, why",
    [
        ({"default_mode_refused": "policy"}, "the approval_modes policy does not allow it"),
        ({}, "the gateway did not apply it"),
    ],
)
def test_a_chat_that_did_not_open_on_trust_ends_the_run(monkeypatch, refusal, why):
    gw = FakeGateway([REPLY], slot_extra={"trust": False, **refusal})
    r = _run(_opts(approval_mode="trust"), gw, monkeypatch)
    assert r.status == "error" and r.error == f"slot {ROOT} did not open in Trust: {why}"
    assert r.to_json()["exit_code"] == h.EXIT_ERROR
    assert not any(c[1] == "/api/chat?ws=1" for c in gw.calls)
    assert ("DELETE", f"/api/chat/slots/{ROOT}", None) in gw.calls


def test_a_clean_done_disarms_automation_too(monkeypatch):
    class Armed(FakeGateway):
        def call(self, method, path, body=None, timeout=60):
            if path == f"/api/autonudge/slot/{ROOT}":
                self.calls.append((method, path, body))
                return {"enabled": True, "loop": {"id": "loop-9"}}
            return super().call(method, path, body, timeout)

    gw = Armed([REPLY])
    r = _run(_opts(), gw, monkeypatch)
    assert (r.status, r.completed) == ("done", True)
    assert ("DELETE", "/api/autonudge/loop-9", None) in gw.calls


def test_a_refused_seed_is_not_done(monkeypatch):
    gw = FakeGateway(
        [{"row": {}, "role": "system", "text": "🔒 Prompt blocked — size limit (64KB)."}]
    )
    r = _run(_opts(), gw, monkeypatch)
    assert (r.status, r.completed, r.to_json()["exit_code"]) == ("error", False, h.EXIT_ERROR)


def test_cwd_sets_the_chat_project_without_a_folder(monkeypatch, tmp_path):
    gw = FakeGateway([REPLY])
    _run(_opts(cwd=str(tmp_path)), gw, monkeypatch)
    assert ("POST", f"/api/chat/slots/{ROOT}/project", {"project": str(tmp_path)}) in gw.calls
    project_at = gw.calls.index(
        ("POST", f"/api/chat/slots/{ROOT}/project", {"project": str(tmp_path)})
    )
    assert project_at < next(i for i, c in enumerate(gw.calls) if c[1] == "/api/chat?ws=1")
    assert not any(c[1] == "/api/chat/folders" for c in gw.calls)
    create = next(c for c in gw.calls if c[:2] == ("POST", "/api/chat/slots"))
    assert "folder_id" not in create[2] and create[2]["no_session_folder"] is True
    assert create[2]["title"].startswith("headless ")


# ---------- --folder and --title ----------
FOLDERS = [
    {"id": "aaaaaaaaaaaa", "name": "Bots", "parent_id": ""},
    {"id": "bbbbbbbbbbbb", "name": "Slack", "parent_id": "aaaaaaaaaaaa"},
]


class FolderGateway(FakeGateway):
    def call(self, method, path, body=None, timeout=60):
        if path == "/api/chat/folders" and method == "GET":
            self.calls.append((method, path, body))
            return [dict(f) for f in FOLDERS]
        return super().call(method, path, body, timeout)


def _create_body(gw):
    (create,) = [c[2] for c in gw.calls if c[:2] == ("POST", "/api/chat/slots")]
    return create


def test_folder_and_title_parse_and_are_stripped():
    o = h.options_from_args(
        _parse(["--headless", "-m", "x", "--folder", " Bots/Slack ", "--title", " thread 42 "])
    )
    assert (o.folder, o.title) == ("Bots/Slack", "thread 42")
    o = h.options_from_args(_parse(["--headless", "-m", "x"]))
    assert (o.folder, o.title) == ("", "")


@pytest.mark.parametrize(
    "extra, why",
    [
        (["--title", "  "], "--title must not be empty"),
        (["--folder", ""], "--folder must not be empty"),
        (["--title", "x" * 201], "--title must be at most 200"),
        (["--title", "a\nb"], "--title must not contain control"),
        (["--folder", "Bots\tSlack"], "--folder must not contain control"),
        (["--continue-slot", ROOT, "--folder", "Bots"], "--continue-slot takes no --folder"),
        (["--continue-slot", ROOT, "--title", "t"], "--continue-slot takes no --folder"),
    ],
)
def test_bad_folder_or_title_is_a_usage_error(extra, why):
    with pytest.raises(h.UsageError, match=why):
        h.options_from_args(_parse(["--headless", "-m", "x", *extra]))


def test_folder_and_title_need_headless():
    assert h.refuse_headless_flags_without_headless(_parse(["-m", "x", "--folder", "B"])) == (
        "--folder"
    )
    assert h.refuse_headless_flags_without_headless(_parse(["-m", "x", "--title", "t"])) == (
        "--title"
    )


def test_title_replaces_the_fixed_headless_title(monkeypatch):
    gw = FakeGateway([REPLY])
    r = _run(_opts(title="slack thread 42"), gw, monkeypatch)
    assert r.status == "done"
    assert _create_body(gw)["title"] == "slack thread 42"
    assert not any(c[1] == "/api/chat/folders" for c in gw.calls)


@pytest.mark.parametrize("ref", ["Bots/Slack", "bbbbbbbbbbbb", "bots/slack"])
def test_folder_files_the_new_chat_at_create(monkeypatch, ref):
    gw = FolderGateway([REPLY])
    r = _run(_opts(folder=ref), gw, monkeypatch)
    assert r.status == "done"
    assert _create_body(gw)["folder_id"] == "bbbbbbbbbbbb"
    # Read before the create, so an unknown folder can refuse the run first.
    folders_at = gw.calls.index(("GET", "/api/chat/folders", None))
    assert folders_at < next(i for i, c in enumerate(gw.calls) if c[1] == "/api/chat/slots")


def test_folder_still_applies_with_cwd(monkeypatch, tmp_path):
    gw = FolderGateway([REPLY])
    _run(_opts(folder="Bots", cwd=str(tmp_path)), gw, monkeypatch)
    create = _create_body(gw)
    assert (create["folder_id"], create["no_session_folder"]) == ("aaaaaaaaaaaa", True)
    assert ("POST", f"/api/chat/slots/{ROOT}/project", {"project": str(tmp_path)}) in gw.calls


@pytest.mark.parametrize(
    "ref, why",
    [
        ("Bots/Nope", "--folder: folder not found"),
        ("cccccccccccc", "--folder: folder not found"),
        ("root", "--folder names the top level"),
        # The resolver's own length cap applies; the CLI keeps no second one.
        ("Bots/" + "x" * 2100, "--folder: folder path too long"),
    ],
)
def test_an_unknown_folder_ends_the_run_before_a_chat_opens(monkeypatch, ref, why):
    gw = FolderGateway([REPLY])
    r = _run(_opts(folder=ref), gw, monkeypatch)
    assert r.status == "error" and r.error.startswith(why)
    assert r.to_json()["exit_code"] == h.EXIT_ERROR and r.slot == ""
    assert not any(c[:2] == ("POST", "/api/chat/slots") for c in gw.calls)
    # Resolved read-only: a missing folder is never created.
    assert not any(c[:2] == ("POST", "/api/chat/folders") for c in gw.calls)


def test_a_conductor_quiet_with_open_items_is_incomplete(monkeypatch):
    gw = FakeGateway([REPLY], slot_extra={"crew_mode_agent": "kirocrew-conductor"})
    r = _run(
        _opts(mode="conductor", until_done=True, caps={"idle_grace": 1}),
        gw,
        monkeypatch,
        items=[_item("open")],
    )
    assert (r.status, r.completed, r.to_json()["exit_code"]) == (
        "incomplete",
        False,
        h.EXIT_INCOMPLETE,
    )


def test_conductor_mode_opens_on_the_gateway_resolved_agent(monkeypatch):
    gw = FakeGateway(
        [REPLY],
        slot_extra={"crew_mode_agent": "kirocrew-ledger-conductor"},
        catalog={"crew_mode_agent": "kirocrew-ledger-conductor"},
    )
    r = _run(_opts(mode="conductor"), gw, monkeypatch, cfg=_cfg("kirocrew-ledger-conductor"))
    create = next(c for c in gw.calls if c[:2] == ("POST", "/api/chat/slots"))
    assert create[2]["agent"] == "kirocrew-ledger-conductor"
    assert create[2]["agent_kind"] == "template"
    assert r.agent == {
        "name": "kirocrew-ledger-conductor",
        "source": "config",
        "configured": "kirocrew-ledger-conductor",
    }


def test_conductor_mode_takes_the_gateway_fallback(monkeypatch):
    # The configured name is unusable; only the gateway knows the conductor in force.
    gw = FakeGateway(
        [REPLY],
        slot_extra={"crew_mode_agent": "kirocrew-conductor"},
        catalog={"crew_mode_agent": "kirocrew-conductor"},
    )
    r = _run(_opts(mode="conductor"), gw, monkeypatch, cfg=_cfg("no-such-agent"))
    create = next(c for c in gw.calls if c[:2] == ("POST", "/api/chat/slots"))
    assert create[2]["agent"] == "kirocrew-conductor"
    assert r.agent == {
        "name": "kirocrew-conductor",
        "source": "fallback",
        "configured": "no-such-agent",
    }


def test_conductor_mode_refuses_a_slot_not_stamped(monkeypatch):
    gw = FakeGateway([REPLY])  # no crew_mode_agent on the created slot
    r = _run(_opts(mode="conductor"), gw, monkeypatch)
    assert r.status == "error" and "conductor mode" in r.error


def test_until_done_waits_for_every_item(monkeypatch):
    seq = iter([[_item("open")], [_item("open")], [_item("accepted")]])
    last = [[]]

    def items():
        last[0] = next(seq, last[0])
        return last[0]

    gw = FakeGateway([REPLY] * 4, slot_extra={"crew_mode_agent": "kirocrew-conductor"})
    r = _run(
        _opts(mode="conductor", until_done=True, caps={"idle_grace": 100}),
        gw,
        monkeypatch,
        items=items,
    )
    assert (r.status, r.completed) == ("done", True)
    assert r.items == {"total": 1, "terminal": 1, "open": 0}


def test_until_done_survives_a_wake(monkeypatch):
    # idle, then a patrol wake makes it busy again, then idle past the grace window
    gw = FakeGateway([REPLY, BUSY, REPLY, REPLY, REPLY, REPLY])
    r = _run(_opts(until_done=True, caps={"idle_grace": 2}), gw, monkeypatch)
    assert r.status == "done" and gw.i >= 4


def test_a_busy_worker_keeps_the_run_alive(monkeypatch):
    # The worker row only shows with crew=all; while it is busy the run is not done.
    states = [dict(REPLY, worker={"running": True})] * 3 + [dict(REPLY, worker={})]
    gw = FakeGateway(states, slot_extra={"crew_mode_agent": "kirocrew-conductor"})
    seq = iter(
        [[_item("open", f"dashboard:{WORKER}")]] * 3 + [[_item("accepted", f"dashboard:{WORKER}")]]
    )
    r = _run(
        _opts(mode="conductor", until_done=True, caps={"idle_grace": 100}),
        gw,
        monkeypatch,
        items=lambda: next(seq),
    )
    assert r.status == "done" and gw.i == 3
    assert all(
        "crew=all" in c[1]
        for c in gw.calls
        if c[0] == "GET" and c[1].startswith("/api/chat/slots?")
    )


def test_a_worker_approval_is_an_ask(monkeypatch):
    gw = FakeGateway(
        [dict(BUSY, worker={"pending_approval": True, "pending_approval_info": {"tool": "shell"}})],
        slot_extra={"crew_mode_agent": "kirocrew-conductor"},
    )
    r = _run(_opts(mode="conductor"), gw, monkeypatch, items=[_item("open", f"dashboard:{WORKER}")])
    assert r.status == "asked"
    assert r.ask_events[0] | {"t_s": ""} == {
        "kind": "approval",
        "slot": WORKER,
        "text": "shell",
        "t_s": "",
    }
    stops = {c[1] for c in gw.calls if c[1].endswith("/stop")}
    assert stops == {f"/api/chat/slots/{ROOT}/stop", f"/api/chat/slots/{WORKER}/stop"}


def test_a_root_chat_approval_is_an_ask(monkeypatch):
    gw = FakeGateway(
        [
            {
                "row": {
                    "running": True,
                    "pending_approval": True,
                    "pending_approval_info": {"tool": "x"},
                }
            }
        ]
    )
    r = _run(_opts(), gw, monkeypatch)
    assert (r.status, r.ask_events[0]["kind"], r.ask_events[0]["slot"]) == (
        "asked",
        "approval",
        ROOT,
    )


def test_a_run_without_timeout_ends_at_the_default_cap(monkeypatch):
    assert h.options_from_args(_parse(["--headless", "-m", "x"])).timeout == 6 * 3600
    assert h.options_from_args(_parse(["--headless", "-m", "x", "--timeout", "0"])).timeout == 0
    # A run that never ends on its own (a busy turn, no ask) stops at the cap.
    r = _run(_opts(), FakeGateway([BUSY]), monkeypatch, poll_secs=600.0)
    assert r.status == "timeout" and r.wall_s >= h.DEFAULT_TIMEOUT_SECS


def test_ask_by_options_list_ends_the_run(monkeypatch):
    gw = FakeGateway([{"row": {}, "text": "Pick one [OPTIONS: A | B]"}])
    r = _run(_opts(), gw, monkeypatch)
    assert (r.status, r.asks, r.ask_events[0]["kind"]) == ("asked", 1, "options")
    assert r.to_json()["exit_code"] == h.EXIT_ASKED
    assert ("POST", f"/api/chat/slots/{ROOT}/stop", {}) in gw.calls


def test_ask_by_question_card(monkeypatch):
    card = {"slot": ROOT, "questions": [{"question": "which?"}]}
    gw = FakeGateway([{"row": {"running": True}, "cards": [card]}])
    r = _run(_opts(), gw, monkeypatch)
    assert r.status == "asked" and r.ask_events[0]["text"] == "which?"


def test_timeout(monkeypatch):
    gw = FakeGateway([BUSY])
    r = _run(_opts(caps={"timeout": 3}), gw, monkeypatch)
    assert r.status == "timeout" and r.to_json()["exit_code"] == h.EXIT_TIMEOUT


def test_budget(monkeypatch):
    gw = FakeGateway([BUSY])
    r = _run(_opts(caps={"budget": 5}), gw, monkeypatch, credits=6.0)
    assert r.status == "budget" and r.credits == 6.0 and r.to_json()["exit_code"] == h.EXIT_BUDGET


def test_an_error_row_is_a_failure_not_done(monkeypatch):
    gw = FakeGateway([{"row": {}, "role": "error", "text": "model unavailable"}])
    r = _run(_opts(), gw, monkeypatch)
    assert (r.status, r.completed, r.to_json()["exit_code"]) == ("error", False, h.EXIT_ERROR)


def test_a_run_says_whether_the_agent_ever_answered(monkeypatch):
    # An error before any reply or spend: the agent never started.
    gw = FakeGateway([{"row": {}, "role": "error", "text": "agent not found"}])
    r = _run(_opts(), gw, monkeypatch)
    assert (r.status, r.started, r.to_json()["started"]) == ("error", False, False)
    # A conductor chat that did not open in conductor mode never ran a turn either.
    assert _run(_opts(mode="conductor"), FakeGateway([REPLY]), monkeypatch).started is False
    # A reply, or spend with no reply, is an agent that ran.
    assert _run(_opts(), FakeGateway([REPLY]), monkeypatch).started is True
    # Spend counted only once the stopped turn is saved, after the last poll, still counts.
    spend = iter([0.0, 0.4])
    gw = FakeGateway([{"row": {}, "role": "error", "text": "tool crashed"}])
    assert _run(_opts(), gw, monkeypatch, credits=lambda: next(spend)).started is True


def test_a_refused_chat_reports_the_agent_never_started(monkeypatch, capsys):
    class Refusing(FakeGateway):
        def call(self, method, path, body=None, timeout=60):
            if path == "/api/chat/slots" and method == "POST":
                raise RuntimeError("POST /api/chat/slots: HTTP 409 agent_choice_unavailable")
            return super().call(method, path, body, timeout)

    monkeypatch.setattr("kiro_crew.port_resolution.resolve_client_port", lambda port=None: 1)
    monkeypatch.setattr(h, "GatewayClient", lambda port: Refusing([REPLY]))
    monkeypatch.setattr(h, "run_spend", lambda *a, **k: 0.0)
    assert h.main(_parse(["--headless", "-m", "go", "--json"])) == h.EXIT_ERROR
    out = json.loads(capsys.readouterr().out)
    assert (out["status"], out["started"]) == ("error", False) and "409" in out["error"]


def test_not_signed_in_only_from_an_error_row(monkeypatch):
    gw = FakeGateway([{"row": {}, "role": "error", "text": "Not signed in to Kiro."}])
    assert _run(_opts(), gw, monkeypatch).status == "not_signed_in"
    gw = FakeGateway([{"row": {}, "text": "The docs say: not signed in means log in."}])
    assert _run(_opts(), gw, monkeypatch).status == "done"


def test_interrupt_stops_the_run_chats(monkeypatch):
    class Interrupting(FakeGateway):
        def call(self, method, path, body=None, timeout=60):
            if path.startswith("/api/chat/slots?") and self.i < 0:
                self.i = 0
                raise KeyboardInterrupt
            return super().call(method, path, body, timeout)

    gw = Interrupting([BUSY])
    r = _run(_opts(), gw, monkeypatch)
    assert r.status == "interrupted" and r.slot == ROOT
    assert ("POST", f"/api/chat/slots/{ROOT}/stop", {}) in gw.calls
    assert r.to_json()["exit_code"] == h.EXIT_INTERRUPTED


def test_interrupt_during_the_seed_still_stops(monkeypatch):
    class InterruptSeed(FakeGateway):
        def call(self, method, path, body=None, timeout=60):
            if path == "/api/chat?ws=1":
                raise KeyboardInterrupt
            return super().call(method, path, body, timeout)

    gw = InterruptSeed([BUSY])
    r = _run(_opts(approval_mode="trust"), gw, monkeypatch)
    assert r.status == "interrupted"
    assert ("POST", f"/api/chat/slots/{ROOT}/stop", {}) in gw.calls


@pytest.mark.parametrize(
    "exc, status",
    [
        (RuntimeError("GET: HTTP 502"), "error"),
        (h.NoGateway("lost"), "no_gateway"),
        (ValueError("bad json"), "error"),
    ],
)
def test_a_failed_poll_stops_the_run_chats(monkeypatch, exc, status):
    class Failing(FakeGateway):
        def call(self, method, path, body=None, timeout=60):
            if path == f"/api/chat/slots/{ROOT}" and method == "GET":
                raise exc
            return super().call(method, path, body, timeout)

    gw = Failing([BUSY])
    r = _run(_opts(approval_mode="trust"), gw, monkeypatch)
    assert r.status == status and r.error
    assert ("POST", f"/api/chat/slots/{ROOT}/stop", {}) in gw.calls


def test_stop_disarms_automation_and_forces_a_declined_stop(monkeypatch):
    class Compacting(FakeGateway):
        def call(self, method, path, body=None, timeout=60):
            if path == f"/api/autonudge/slot/{ROOT}":
                self.calls.append((method, path, body))
                return {"enabled": True, "loop": {"id": "loop-1"}}
            if path == f"/api/chat/slots/{ROOT}/stop":
                self.calls.append((method, path, body))
                return {"ok": False, "compacting": True}
            return super().call(method, path, body, timeout)

    gw = Compacting([{"row": {}, "text": "Pick [OPTIONS: A | B]"}])
    _run(_opts(), gw, monkeypatch)
    assert ("DELETE", "/api/autonudge/loop-1", None) in gw.calls
    assert ("POST", f"/api/chat/slots/{ROOT}/stop?force=true", {}) in gw.calls


def test_a_literal_options_mention_is_not_an_ask(monkeypatch):
    gw = FakeGateway([{"row": {}, "text": "The literal [OPTIONS: starts a list."}])
    assert _run(_opts(), gw, monkeypatch).status == "done"


def test_a_ledger_ask_is_an_ask(monkeypatch):
    item = _item("open", ask={"what": "approve the deploy?"}, awaits_person=True)
    gw = FakeGateway([REPLY], slot_extra={"crew_mode_agent": "kirocrew-conductor"})
    r = _run(_opts(mode="conductor", until_done=True), gw, monkeypatch, items=[item])
    assert r.status == "asked"
    assert (
        r.ask_events[0]["kind"] == "needs_human"
        and r.ask_events[0]["text"] == "approve the deploy?"
    )


def test_a_chat_created_child_is_part_of_the_run(monkeypatch):
    # chat mode: a session_create child (gateway-minted lineage) keeps the run busy and is stopped.
    child = {"running": True, "created_by": f"dashboard:{ROOT}", "lineage_minted": True}
    gw = FakeGateway([dict(REPLY, worker=child)])
    r = _run(_opts(caps={"timeout": 2}), gw, monkeypatch)
    assert r.status == "timeout"
    assert ("POST", f"/api/chat/slots/{WORKER}/stop", {}) in gw.calls


def test_unminted_lineage_is_not_trusted():
    rows = {WORKER: {"created_by": ROOT, "lineage_minted": False}}
    assert h.descendant_slots(rows, {ROOT}) == {ROOT}


def test_sandbox_producer_text_maps_to_exit_7():
    text = "Sandbox backend unavailable: No OS-level sandbox backend is available"
    assert h.classify_failure(text) == "sandbox_refused"


def test_main_json_reports_no_gateway(monkeypatch, capsys):
    def boom(self):
        raise h.NoGateway("no gateway secret for port 1")

    monkeypatch.setattr(h.GatewayClient, "sign_in", boom)
    monkeypatch.setattr("kiro_crew.port_resolution.resolve_client_port", lambda port=None: 1)
    code = h.main(_parse(["--headless", "-m", "go", "--json"]))
    out = json.loads(capsys.readouterr().out)
    assert code == h.EXIT_NO_GATEWAY == out["exit_code"] and out["status"] == "no_gateway"
    assert {"asks", "wall_s", "credits", "completed", "transcript", "agent", "mode"} <= set(out)


# ---------- gateway client ----------
class _Resp:
    def __init__(self, body=b"{}", cookies=()):
        self._body = body
        self.headers = SimpleNamespace(get_all=lambda name: list(cookies))

    def read(self, n=-1):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _client(monkeypatch, answers, secret="s3cret"):
    import io
    import urllib.error

    monkeypatch.setattr(
        "kiro_crew.config.loader.read_local_secret", lambda port, dial_host=None: secret
    )
    c = h.GatewayClient(4321)
    seen = []

    def fake_open(req, timeout, operation):
        seen.append((req.get_method(), req.full_url, dict(req.header_items())))
        a = answers.pop(0)
        if isinstance(a, int):
            raise urllib.error.HTTPError(req.full_url, a, "x", {}, io.BytesIO(b"denied"))
        if isinstance(a, Exception):
            raise a
        return a

    c._open = fake_open
    return c, seen


def test_client_signs_in_and_sends_the_cookie(monkeypatch):
    c, seen = _client(
        monkeypatch,
        [
            _Resp(b'{"token":"tok"}'),
            _Resp(cookies=["mc_token_4321=sess; Path=/"]),
            _Resp(b'{"ok":1}'),
        ],
    )
    c.sign_in()
    assert c.call("POST", "/api/chat/mode", {"slot": "s", "mode": "trust"}) == {"ok": 1}
    assert (
        seen[0][1].endswith("/api/token/local?ttl=1m") and seen[0][2]["X-local-secret"] == "s3cret"
    )
    assert "token=tok" in seen[1][1]
    method, url, headers = seen[2]
    assert (
        method == "POST"
        and url.endswith("/api/chat/mode")
        and headers["Cookie"] == "mc_token_4321=sess"
    )


def test_client_without_cookie_uses_the_token_and_resigns_on_401(monkeypatch):
    c, seen = _client(
        monkeypatch,
        [_Resp(b'{"token":"t1"}'), _Resp(), 401, _Resp(b'{"token":"t2"}'), _Resp(), _Resp(b"")],
    )
    c.sign_in()
    assert c.call("GET", "/api/chat/slots?x=1") == {}
    assert "?x=1&token=t1" in seen[2][1] and "token=t2" in seen[5][1]


def test_a_run_longer_than_the_sign_in_token_keeps_polling(monkeypatch):
    """The cookie dies with its one-minute token; the gateway then answers 403 with
    ``X-Auth-Required: true``, and each lapse is met with a fresh sign-in."""
    import io
    import urllib.error

    monkeypatch.setattr(
        "kiro_crew.config.loader.read_local_secret", lambda port, dial_host=None: "s3cret"
    )
    c = h.GatewayClient(4321)
    state = {"session": "", "minted": 0, "calls": 0}

    def fake_open(req, timeout, operation):
        url = req.full_url
        if "/api/token/local" in url:
            state["minted"] += 1
            return _Resp(json.dumps({"token": f"t{state['minted']}"}).encode())
        if "/api/status?token=" in url:
            state["session"], state["calls"] = f"sess{state['minted']}", 0
            return _Resp(cookies=[f"mc_token_4321={state['session']}; Path=/"])
        # A session serves three polls, then lapses the way the gateway's auth layer
        # refuses an expired cookie on an /api/ path.
        state["calls"] += 1
        if dict(req.header_items()).get("Cookie") != f"mc_token_4321={state['session']}" or (
            state["calls"] > 3
        ):
            raise urllib.error.HTTPError(
                url,
                403,
                "Forbidden",
                {"X-Auth-Required": "true"},
                io.BytesIO(b'{"code":"forbidden"}'),
            )
        return _Resp(b'{"slots":[]}')

    c._open = fake_open
    c.sign_in()
    for _ in range(10):  # past three lapses
        assert c.call("GET", "/api/chat/slots?crew=all") == {"slots": []}
    assert state["minted"] == 4


def test_sign_in_waits_as_long_as_kirocrew_token(monkeypatch):
    """A busy gateway can take 12-14 s to answer; a shorter wait reads it as down."""
    from kiro_crew.cli_server_requests import _TOKEN_REQUEST_TIMEOUT

    monkeypatch.setattr(
        "kiro_crew.config.loader.read_local_secret", lambda port, dial_host=None: "s3cret"
    )
    c = h.GatewayClient(4321)
    answers = [_Resp(b'{"token":"tok"}'), _Resp(cookies=["mc_token_4321=sess; Path=/"])]
    waits = {}

    def fake_open(req, timeout, operation):
        waits[operation] = timeout
        return answers.pop(0)

    c._open = fake_open
    c.sign_in()
    assert set(waits) == {"cli_headless_token", "cli_headless_session"}
    assert min(waits.values()) >= _TOKEN_REQUEST_TIMEOUT


def test_client_errors(monkeypatch):
    c, _ = _client(monkeypatch, [403])
    with pytest.raises(RuntimeError, match="refused sign-in: HTTP 403"):
        c.sign_in()
    c, _ = _client(monkeypatch, [], secret="")
    with pytest.raises(h.NoGateway):
        c.sign_in()
    c, _ = _client(monkeypatch, [OSError("refused")])
    with pytest.raises(h.NoGateway):
        c.sign_in()
    c, _ = _client(monkeypatch, [403])
    with pytest.raises(RuntimeError, match="HTTP 403"):
        c.call("GET", "/api/chat/slots")
    c, _ = _client(monkeypatch, [OSError("gone")])
    with pytest.raises(h.NoGateway):
        c.call("GET", "/api/chat/slots")


# ---------- ledger read ----------
def test_ledger_items_read_the_owner_board(monkeypatch):
    class Board(FakeGateway):
        def call(self, method, path, body=None, timeout=60):
            if path.startswith("/api/crew-board?conductor="):
                self.calls.append((method, path, body))
                if "chat-0-" in path:
                    raise RuntimeError('GET /api/crew-board: HTTP 404 {"code": "no_ledger"}')
                return {"items": [_item("accepted", "dashboard:chat-10-1"), "junk"]}
            return super().call(method, path, body, timeout)

    gw = Board([REPLY])
    items = h.ledger_items(gw, "chat-9-1800000000")
    assert ("GET", "/api/crew-board?conductor=chat-9-1800000000", None) in gw.calls
    assert h.item_counts(items) == {"total": 1, "terminal": 1, "open": 0}
    assert h.worker_slots(items) == {"chat-10-1"}
    assert h.ledger_items(gw, "chat-0-1") == []
    assert h.transcript_path("chat-9-1800000000").parts[-2:] == (
        "sessions",
        "dashboard_chat-9-1800000000.jsonl",
    )


def test_main_prints_text_and_maps_run_errors(monkeypatch, capsys):
    monkeypatch.setattr("kiro_crew.port_resolution.resolve_client_port", lambda port=None: 1)

    def fail(*a, **k):
        raise RuntimeError("POST /api/chat/slots: HTTP 500")

    monkeypatch.setattr(h, "run", fail)
    assert h.main(_parse(["--headless", "-m", "go"])) == h.EXIT_ERROR
    assert "error: asks=0" in capsys.readouterr().err

    def odd(*a, **k):
        raise ValueError("not json")

    monkeypatch.setattr(h, "run", odd)
    assert h.main(_parse(["--headless", "-m", "go", "--json"])) == h.EXIT_ERROR
    assert json.loads(capsys.readouterr().out)["error"] == "ValueError: not json"

    def interrupted(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(h, "run", interrupted)
    assert h.main(_parse(["--headless", "-m", "go"])) == h.EXIT_INTERRUPTED


def test_cli_dispatch_refuses_headless_flags_without_headless(monkeypatch):
    from kiro_crew import cli

    monkeypatch.setattr(sys, "argv", ["kirocrew", "chat", "-m", "x", "--until-done"])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == h.EXIT_USAGE


def test_spend_counts_a_worker_closed_between_polls(monkeypatch, tmp_path):
    # Its transcript names the run's chat as creator; it is gone from the live list.
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    monkeypatch.setattr(h, "transcript_path", lambda slot: sessions / f"dashboard_{slot}.jsonl")

    def write(key, creator, credits):
        meta = {"_type": "metadata", "created_by": creator}
        (sessions / f"dashboard_{key}.jsonl").write_text(json.dumps(meta) + "\n")
        _usage_rows([(key, credits)])

    write(ROOT, "", 1.0)
    write("chat-3-1", f"dashboard:{ROOT}", 2.0)
    write("chat-4-1", "chat-3-1", 4.0)
    write("chat-9-9", "someone-else", 8.0)
    slots = h.spend_slots({ROOT}, since=0)
    assert slots == {ROOT, "chat-3-1", "chat-4-1"}
    assert h.usage_credits(slots, time.time() - 60) == 7.0


def test_a_child_chat_option_list_is_an_ask(monkeypatch):
    child = {
        "created_by": f"dashboard:{ROOT}",
        "lineage_minted": True,
        "has_options": True,
        "options": ["Retry", "Abort"],
    }
    gw = FakeGateway([dict(REPLY, worker=child)])
    r = _run(_opts(), gw, monkeypatch)
    assert r.status == "asked"
    assert r.ask_events[0] | {"t_s": ""} == {
        "kind": "options",
        "slot": WORKER,
        "text": "Retry | Abort",
        "t_s": "",
    }


def test_a_harness_advisory_row_is_the_turn_answer():
    advisory = {
        "role": "notice",
        "content": "Blocked by hook: tests must pass",
        "meta": {"kind": "harness_advisory"},
    }
    other = {"role": "notice", "content": "Context compacted", "meta": {"kind": "compaction"}}
    user = {"role": "user", "content": "go"}
    assert h.last_agent_turn([user, advisory]) == ("assistant", "Blocked by hook: tests must pass")
    assert h.last_agent_turn([user, other]) == ("", "")


def test_running_subagents_keep_the_run_busy_and_every_exit_closes_the_chats(monkeypatch):
    # The parent turn is idle but a background subagent still runs: not done yet.
    gw = FakeGateway([{"row": {"subagents_running": True}, "text": "spawned"}, REPLY])
    r = _run(_opts(), gw, monkeypatch)
    assert r.status == "done" and gw.i == 1
    assert ("DELETE", f"/api/chat/slots/{ROOT}", None) in gw.calls
    stop_at = gw.calls.index(("POST", f"/api/chat/slots/{ROOT}/stop", {}))
    assert stop_at < gw.calls.index(("DELETE", f"/api/chat/slots/{ROOT}", None))


def test_queued_subagents_keep_the_run_busy(monkeypatch):
    queued = {"row": {"subagents_queued": 1}, "text": "queued"}
    gw = FakeGateway([queued, queued, queued, REPLY])
    r = _run(_opts(until_done=True, caps={"idle_grace": 1}), gw, monkeypatch)
    assert r.status == "done" and gw.i == 3


@pytest.mark.parametrize("kinds", [["subagents"], ["subagents_queued"], ["workflow"], ["unknown"]])
def test_the_slot_reads_activity_keeps_the_run_busy(monkeypatch, kinds):
    # The list row reads idle, as it does for a finished agent whose report has not
    # reached the chat yet, but the slot read says the chat still owns work.
    owns = {"row": {}, "text": "spawned", "detail": {"activity": kinds}}
    loop_only = dict(REPLY, detail={"activity": ["automation"]})
    gw = FakeGateway([owns, owns, loop_only])
    r = _run(_opts(), gw, monkeypatch)
    # One slot read per poll: the run ended at the third poll, the loop-only one.
    polls = sum(1 for call in gw.calls if call[:2] == ("GET", f"/api/chat/slots/{ROOT}"))
    assert (r.status, r.completed, polls) == ("done", True, 3)


def test_an_error_row_ends_the_run_while_the_slot_read_names_work(monkeypatch):
    # The turn failed while a synthesis stays armed: the work holds only the done
    # exits, so the run ends on the error row at the first poll, as on main.
    failed = {
        "row": {},
        "role": "error",
        "text": "Not signed in.",
        "detail": {"activity": ["synthesis"]},
    }
    gw = FakeGateway([failed])
    r = _run(_opts(), gw, monkeypatch)
    polls = sum(1 for call in gw.calls if call[:2] == ("GET", f"/api/chat/slots/{ROOT}"))
    assert (r.status, polls) == ("not_signed_in", 1)


def test_owns_work_reads_only_the_slot_reads_activity():
    assert h.owns_work({"activity": ["subagents"]}) is True
    assert h.owns_work({"activity": ["automation", "turn"]}) is True
    assert h.owns_work({"activity": ["automation"]}) is False
    assert h.owns_work({"activity": []}) is False
    # An older gateway omits the field: the list row and the fixed window still answer.
    assert h.owns_work({"messages": [], "running": False}) is False


def test_stop_reads_the_slot_list_again_for_children_made_since_the_last_poll(monkeypatch):
    # Interrupted before any poll saw the child: the stop re-reads the list and stops it.
    child = {"running": True, "created_by": f"dashboard:{ROOT}", "lineage_minted": True}

    class InterruptFirstPoll(FakeGateway):
        def call(self, method, path, body=None, timeout=60):
            if path.startswith("/api/chat/slots?") and not self.calls_seen:
                self.calls_seen = True
                raise KeyboardInterrupt
            return super().call(method, path, body, timeout)

    gw = InterruptFirstPoll([dict(BUSY, worker=child)])
    gw.calls_seen = False
    r = _run(_opts(), gw, monkeypatch)
    assert r.status == "interrupted"
    root_stop = gw.calls.index(("POST", f"/api/chat/slots/{ROOT}/stop", {}))
    assert root_stop < gw.calls.index(("POST", f"/api/chat/slots/{WORKER}/stop", {}))
    assert ("DELETE", f"/api/chat/slots/{WORKER}", None) in gw.calls


def test_an_error_row_ends_the_run_past_the_row_its_file_changes_ride_on():
    # A turn that changed files and wrote no reply gets a text-less assistant row
    # after its error row.
    user = {"role": "user", "content": "go"}
    error = {
        "role": "error",
        "content": "Not signed in to Kiro.",
        "meta": {"kind": "auth_required"},
    }
    files = {"role": "assistant", "content": "", "meta": {"file_changes": [{"path": "a.py"}]}}
    assert h.last_agent_turn([user, error, files]) == ("error", "Not signed in to Kiro.")
    # A later turn with no opener row that ran tools and only changed files ends on
    # that row, not on an older answer.
    answer = {"role": "assistant", "content": "Pick one [OPTIONS: a | b]"}
    nudge = {"role": "nudge", "content": "[auto-nudge cycle 2]"}
    tool = {"role": "tool", "content": "fs_write a.py"}
    assert h.last_agent_turn([user, answer, nudge, tool, files]) == ("assistant", "")
    # The notice rows a turn ends on read as its error or its answer, past the row.
    gave_up = {"role": "notice", "content": "No response.", "meta": {"kind": "empty_turn"}}
    advisory = {
        "role": "notice",
        "content": "Blocked by hook",
        "meta": {"kind": "harness_advisory"},
    }
    assert h.last_agent_turn([user, tool, gave_up, files]) == ("error", "No response.")
    assert h.last_agent_turn([user, tool, advisory, files]) == ("assistant", "Blocked by hook")


def test_an_empty_turn_notice_ends_the_run_as_error():
    # The runner gave up on an empty reply: no assistant row, only its notice.
    user = {"role": "user", "content": "go"}
    gave_up = {"role": "notice", "content": "No response.", "meta": {"kind": "empty_turn"}}
    assert h.last_agent_turn([user, gave_up]) == ("error", "No response.")


def test_spend_is_counted_again_after_the_chats_close(monkeypatch):
    # The stopped turn's usage lands on disk only when `_stop` closes the chat.
    closed = []

    class Closing(FakeGateway):
        def call(self, method, path, body=None, timeout=60):
            if method == "DELETE" and path == f"/api/chat/slots/{ROOT}":
                closed.append(path)
            return super().call(method, path, body, timeout)

    gw = Closing([BUSY])
    r = _run(_opts(caps={"timeout": 2}), gw, monkeypatch, credits=lambda: 2.5 if closed else 0.0)
    assert r.status == "timeout" and r.credits == 2.5


def test_finished_background_agents_count_toward_the_budget(monkeypatch):
    # A spawn_run agent of the root spent 6 credits; the root's own turn spent 1.
    class Spawning(FakeGateway):
        def call(self, method, path, body=None, timeout=60):
            if path == "/api/spawn":
                self.calls.append((method, path, body))
                return {
                    "agents": [
                        {"id": "sa-1", "done": True, "parent": f"dashboard:{ROOT}"},
                        {"id": "sa-2", "done": True, "parent": "dashboard:chat-other"},
                        {"id": "sa-3", "done": False, "parent": ROOT},
                    ]
                }
            if path.startswith("/api/spawn/"):
                self.calls.append((method, path, body))
                return {"id": path.rsplit("/", 1)[1], "done": True, "credits": 6.0}
            return super().call(method, path, body, timeout)

    gw = Spawning([BUSY])
    r = _run(_opts(budget=5.0), gw, monkeypatch, credits=1.0)
    assert r.status == "budget" and r.credits == 7.0
    reads = [c[1] for c in gw.calls if c[1].startswith("/api/spawn/sa-")]
    assert reads == ["/api/spawn/sa-1"]  # read once, other chats' and running ones skipped


def test_nested_and_closed_chat_background_agents_count_too(monkeypatch):
    # sa-1 is the root's run; sa-2 is sa-1's own run; sa-3 belongs to a worker chat
    # closed between polls (known only from its transcript); sa-4 is someone else's.
    agents = [
        {"id": "sa-1", "done": True, "parent": f"dashboard:{ROOT}"},
        {"id": "sa-2", "done": True, "parent": "subagent:sa-1"},
        {"id": "sa-3", "done": True, "parent": f"dashboard:{WORKER}"},
        {"id": "sa-4", "done": True, "parent": "subagent:sa-9"},
    ]

    class Gw:
        def call(self, method, path, body=None, timeout=60):
            if path == "/api/spawn":
                return {"agents": agents}
            return {"credits": 2.0}

    monkeypatch.setattr(h, "usage_credits", lambda slots, since: 0.0)
    monkeypatch.setattr(h, "spend_slots", lambda roots, since: set(roots) | {WORKER})
    settled = h.Spawns()
    assert h.run_spend(Gw(), {ROOT}, 0.0, settled) == 6.0
    assert sorted(settled.credits) == ["sa-1", "sa-2", "sa-3"]


def test_remote_dispatch_on_refuses_the_run_before_any_chat(monkeypatch):
    # A remote crew's worker could not be stopped by this CLI, so nothing starts.
    cfg = SimpleNamespace(
        agent=SimpleNamespace(crew_mode_agent=""),
        work_ledger=SimpleNamespace(remote_dispatch=True),
    )
    gw = FakeGateway([REPLY])
    r = _run(_opts(), gw, monkeypatch, cfg=cfg)
    assert r.status == "error" and "remote_dispatch" in r.error and not r.slot
    assert gw.calls == []


def test_a_just_finished_background_agent_holds_the_run_open(monkeypatch):
    # The root is idle, but its agent just finished: its result may still be held
    # for the teardown, so the run is not done (here it runs into the timeout).
    class Finished(FakeGateway):
        def call(self, method, path, body=None, timeout=60):
            if path == "/api/spawn":
                return {"agents": [{"id": "sa-1", "done": True, "parent": ROOT}]}
            if path.startswith("/api/spawn/"):
                return {"credits": 0.0}
            return super().call(method, path, body, timeout)

    r = _run(_opts(caps={"timeout": 3}), Finished([REPLY]), monkeypatch)
    assert r.status == "timeout"
    spawns = h.Spawns(done_at={"sa-1": 100.0})
    assert spawns.delivering(130.0, 60.0) and not spawns.delivering(161.0, 60.0)


def test_the_delivery_window_matches_the_gateway_report_wait():
    from kiro_crew.subagent_parts import run_limits

    assert h._DELIVERY_GRACE_SECS == run_limits._RESET_TIMEOUT + run_limits._TEARDOWN_REPORT_GRACE


def test_a_refused_close_still_cancels_agents_and_is_reported(monkeypatch):
    # A pending history write makes the close answer 500; the chat's background
    # agents are cancelled before it, and the result names the chat left open.
    class Refusing(FakeGateway):
        def call(self, method, path, body=None, timeout=60):
            if method == "DELETE" and path == f"/api/chat/slots/{ROOT}":
                self.calls.append((method, path, body))
                raise RuntimeError(f"DELETE {path}: HTTP 500 history_write_running")
            return super().call(method, path, body, timeout)

    gw = Refusing([BUSY])
    r = _run(_opts(caps={"timeout": 2}), gw, monkeypatch)
    assert r.status == "timeout" and r.unclosed == [ROOT] and "not closed" in r.error
    cancel_at = gw.calls.index(("POST", "/api/spawn/stop-all", {"slot": ROOT}))
    assert cancel_at < gw.calls.index(("DELETE", f"/api/chat/slots/{ROOT}", None))
    assert r.to_json()["unclosed"] == [ROOT]


def test_a_trust_chat_left_open_is_reported_as_left_in_trust():
    class Refusing:
        def call(self, method, path, body=None, timeout=60):
            if method == "DELETE":
                raise RuntimeError(f"DELETE {path}: HTTP 500 history_write_running")
            return {}

    res = h.Result(slot=ROOT, approval_mode="trust")
    h._stop(Refusing(), {ROOT}, res, "done")
    assert res.unclosed == [ROOT] and res.error == f"not closed, left in Trust: {ROOT}"


def test_an_already_closed_chat_is_not_reported():
    class Gone:
        def call(self, method, path, body=None, timeout=60):
            if method == "DELETE":
                raise RuntimeError(f"DELETE {path}: HTTP 404 slot not found")
            return {}

    res = h.Result(slot=ROOT)
    h._stop(Gone(), {ROOT}, res, "done")
    assert res.unclosed == [] and res.error == ""


def test_a_choice_list_asks_even_while_a_background_agent_runs(monkeypatch):
    # The root's turn ended on [OPTIONS:] but an agent it started still runs: an ask.
    gw = FakeGateway([{"row": {"subagents_running": True}, "text": "Pick [OPTIONS: A | B]"}])
    r = _run(_opts(caps={"timeout": 5}), gw, monkeypatch)
    assert r.status == "asked" and r.ask_events[0]["kind"] == "options"
    child = {
        "subagents_queued": 1,
        "has_options": True,
        "options": ["A", "B"],
        "created_by": ROOT,
        "lineage_minted": True,
    }
    gw = FakeGateway([dict(BUSY, worker=child)])
    r = _run(_opts(caps={"timeout": 5}), gw, monkeypatch)
    assert r.status == "asked" and r.ask_events[0]["slot"] == WORKER


KEEP_GOING = {"row": {}, "text": "Step B starts after both are done. [OPTIONS: Keep going]"}


def _conductor_run(states, items, monkeypatch, caps=None):
    gw = FakeGateway(states, slot_extra={"crew_mode_agent": "kirocrew-conductor"})
    opts = _opts(mode="conductor", until_done=True, caps=caps or {"idle_grace": 100})
    return _run(opts, gw, monkeypatch, items=items), gw


def test_one_choice_does_not_end_an_until_done_run_whose_items_are_open(monkeypatch):
    # The conductor's turn ended on one choice; its workers run, then sit idle for a
    # read before the wake, and one of them ends on one choice too.
    ended = {"has_options": True, "options": ["Keep going"]}
    states = [dict(KEEP_GOING, worker={"running": True}), dict(KEEP_GOING, worker=ended)]
    seq = iter([[_item("open", f"dashboard:{WORKER}")]] * 3)
    accepted = [_item("accepted", f"dashboard:{WORKER}")]
    r, gw = _conductor_run(states + [BUSY, REPLY], lambda: next(seq, accepted), monkeypatch)
    assert (r.status, r.completed, r.asks) == ("done", True, 0) and gw.i == 3


def test_one_choice_after_the_last_item_is_done(monkeypatch):
    r, _gw = _conductor_run([KEEP_GOING], [_item("accepted")], monkeypatch)
    assert (r.status, r.asks) == ("done", 0)


def test_two_choices_still_ask_while_items_are_open(monkeypatch):
    state = {"row": {}, "text": "Which first? [OPTIONS: A | B]", "worker": {"running": True}}
    r, _gw = _conductor_run([state], [_item("open", f"dashboard:{WORKER}")], monkeypatch)
    assert (r.status, r.asks) == ("asked", 1)


def test_one_choice_asks_once_the_quiet_window_has_passed(monkeypatch):
    # Nothing woke the run, so the choice is what it waits for: asked, not incomplete.
    r, _gw = _conductor_run([KEEP_GOING], [_item("open")], monkeypatch, {"idle_grace": 5})
    assert (r.status, r.asks) == ("asked", 1) and r.wall_s >= 5


def test_a_workers_one_choice_asks_after_the_quiet_window_without_a_root_reply(monkeypatch):
    # The conductor's turn ended without text; the worker's choice still surfaces.
    ended = {"has_options": True, "options": ["Keep going"]}
    caps = {"idle_grace": 5, "timeout": 50}
    items = [_item("open", f"dashboard:{WORKER}")]
    r, _gw = _conductor_run([{"row": {}, "worker": ended}], items, monkeypatch, caps)
    assert (r.status, r.ask_events[0]["slot"]) == ("asked", WORKER) and r.wall_s >= 5


def test_one_choice_asks_at_once_with_no_work_of_the_runs_own(monkeypatch):
    # A plan gate before the first item, and a run without --until-done.
    r, gw = _conductor_run([KEEP_GOING], [], monkeypatch)
    assert r.status == "asked" and gw.i == 0
    working = dict(KEEP_GOING, row={"subagents_running": True})
    assert _run(_opts(), FakeGateway([working]), monkeypatch).status == "asked"
    waits = _run(_opts(until_done=True), FakeGateway([working, BUSY, REPLY]), monkeypatch)
    assert waits.status == "done"


def test_ledger_asks_stops_on_a_wait_or_a_current_record_only():
    """The board sends ``ask`` only while it is current and ``awaits_person`` only for
    a relayed person wait, so a record on a ``done`` item (a ``human_approval`` ask)
    stops the run, and an item the main chat is still checking does not."""
    asked = {"item_id": "it_1", "state": "open", "awaits_person": True, "ask": {"what": "Pick one"}}
    approval = {
        "item_id": "it_2",
        "state": "open",
        "awaits_person": False,
        "ask": {"what": "Ship?"},
    }
    checking = {"item_id": "it_3", "state": "open", "awaits_person": False}
    assert [a["text"] for a in h.ledger_asks([asked, approval, checking])] == ["Pick one", "Ship?"]


# ---------- a later turn on the same chat (--keep-open, --continue-slot) ----------
def test_keep_open_and_continue_slot_parse():
    o = h.options_from_args(_parse(["--headless", "-m", "go", "--keep-open"]))
    assert (o.keep_open, o.continue_slot) == (True, "")
    o = h.options_from_args(_parse(["--headless", "-m", "next", "--continue-slot", ROOT]))
    assert (o.keep_open, o.continue_slot) == (False, ROOT)
    assert (
        h.refuse_headless_flags_without_headless(_parse(["-m", "x", "--continue-slot", ROOT]))
        == "--continue-slot"
    )


@pytest.mark.parametrize(
    "extra, why",
    [
        (["--continue-slot", "../etc"], "must be a slot key"),
        (["--continue-slot", "a b"], "must be a slot key"),
        (["--continue-slot", ROOT, "--approval-mode", "trust"], "the chat keeps its own"),
        (["--continue-slot", ROOT, "--model", "m"], "the chat keeps its own"),
    ],
)
def test_continue_slot_refuses_a_bad_key_or_a_setting_it_would_ignore(extra, why):
    with pytest.raises(h.UsageError, match=why):
        h.options_from_args(_parse(["--headless", "-m", "x", *extra]))


def test_keep_open_disarms_a_done_chat_without_closing_it(monkeypatch):
    class Armed(FakeGateway):
        def call(self, method, path, body=None, timeout=60):
            if path == f"/api/autonudge/slot/{ROOT}":
                self.calls.append((method, path, body))
                return {"loop": {"id": "loop-9"}}
            return super().call(method, path, body, timeout)

    gw = Armed([BUSY, REPLY])
    r = _run(_opts(keep_open=True), gw, monkeypatch)
    assert (r.status, r.completed, r.slot) == ("done", True, ROOT)
    assert ("DELETE", "/api/autonudge/loop-9", None) in gw.calls
    assert not any(c[0] == "DELETE" and c[1].startswith("/api/chat/slots/") for c in gw.calls)
    # Any other ending still closes the chat.
    gw = FakeGateway([BUSY], slot_extra={})
    r = _run(_opts(keep_open=True, caps={"timeout": 1}), gw, monkeypatch)
    assert r.status == "timeout"
    assert ("DELETE", f"/api/chat/slots/{ROOT}", None) in gw.calls


class Continued(FakeGateway):
    """An open chat with an earlier answer; this run's turn shows from state ``marked``."""

    def __init__(self, states, *, spawns=None, **kw):
        super().__init__(states, **kw)
        self.run_id = ""
        self.spawns = spawns or []

    def call(self, method, path, body=None, timeout=60):
        if path == "/api/chat?ws=1":
            self.run_id = body["run_id"]
        if path == "/api/spawn":
            self.calls.append((method, path, body))
            return {"agents": self.spawns}
        if path.startswith("/api/spawn/"):
            self.calls.append((method, path, body))
            return {"credits": 5.0}
        if path == f"/api/chat/slots/{ROOT}" and method == "GET":
            state = self.states[self.i] if self.i >= 0 else {}
            if state.get("marked"):
                user = f"[headless run cli:{self.run_id}]\n\nnext"
                text = state.get("text", "")
                turn = [{"role": "assistant", "content": text}] if text else []
                self.calls.append((method, path, body))
                return {"messages": [{"role": "user", "content": user}] + turn}
            self.calls.append((method, path, body))
            return {
                "messages": [
                    {"role": "user", "content": "[headless run cli:earlier]\n\ngo"},
                    {"role": "assistant", "content": "round one done"},
                ],
                "agent": "kirocrew",
            }
        return super().call(method, path, body, timeout)


def test_continue_slot_sends_the_next_turn_and_waits_for_its_own_answer(monkeypatch):
    gw = Continued([REPLY, REPLY, dict(REPLY, marked=True, text="round two done")])
    r = _run(_opts(continue_slot=ROOT), gw, monkeypatch)
    assert (r.status, r.completed, r.slot) == ("done", True, ROOT)
    # No new chat, and none of the settings an open chat already has.
    assert not any(c[0] == "POST" and c[1] == "/api/chat/slots" for c in gw.calls)
    assert not any(c[1] in ("/api/chat/mode",) or c[1].endswith("/project") for c in gw.calls)
    send = (
        "POST",
        "/api/chat?ws=1",
        {
            "message": "go",
            "slot": ROOT,
            "agent": "",
            "unattended": True,
            "run_id": r.run_id,
        },
    )
    assert send in gw.calls
    # The earlier answer was on screen for two polls; only the marked turn ended the run.
    assert gw.i == 2
    assert r.agent["name"] == "kirocrew"
    assert ("DELETE", f"/api/chat/slots/{ROOT}", None) in gw.calls


def test_continue_slot_does_not_count_an_earlier_finished_agent(monkeypatch):
    earlier = {"id": "sub-1", "done": True, "parent": f"dashboard:{ROOT}"}
    gw = Continued([dict(REPLY, marked=True, text="ok")], spawns=[earlier])
    r = _run(_opts(continue_slot=ROOT), gw, monkeypatch)
    assert r.status == "done" and r.credits == 0.0
    assert not any(c[1] == "/api/spawn/sub-1" for c in gw.calls)


@pytest.mark.parametrize("parent, expected_credits", [(WORKER, 0.0), (ROOT, 3.0)])
def test_continue_slot_counts_new_children_only_for_its_own_agents(
    monkeypatch, parent, expected_credits
):
    earlier = {"id": "A", "done": True, "parent": f"dashboard:{parent}"}
    child = {"id": "B", "done": True, "parent": "subagent:A"}

    class Resumed(Continued):
        def call(self, method, path, body=None, timeout=60):
            if path == "/api/chat?ws=1":
                self.spawns = [earlier, child]
            if path == "/api/spawn/B":
                self.calls.append((method, path, body))
                return {"credits": 3.0}
            return super().call(method, path, body, timeout)

    gw = Resumed([dict(REPLY, marked=True, text="ok")], spawns=[earlier])
    r = _run(_opts(continue_slot=ROOT, budget=2.0), gw, monkeypatch)
    assert r.credits == expected_credits
    assert r.status == ("budget" if expected_credits else "done")
    assert not any(c[1] == "/api/spawn/A" for c in gw.calls)
    assert any(c[1] == "/api/spawn/B" for c in gw.calls) == bool(expected_credits)


def test_a_continued_conductor_is_done_only_after_this_turns_items(monkeypatch):
    # One accepted item from the earlier turn; this turn's reply comes before its new item.
    before = [_item("accepted")]
    seq = iter(
        [before]  # read once at the start: the baseline
        + [before, before]  # answered, no new item yet: not done
        + [before + [_item("open", item_id="it_2")]] * 2
        + [before + [_item("accepted", item_id="it_2")]]
    )
    last = [before]

    def items():
        last[0] = next(seq, last[0])
        return last[0]

    marked = dict(REPLY, marked=True, text="dispatched")
    gw = Continued([marked] * 6, slot_extra={"crew_mode_agent": "kirocrew-conductor"})
    r = _run(
        _opts(mode="conductor", until_done=True, continue_slot=ROOT, caps={"idle_grace": 100}),
        gw,
        monkeypatch,
        items=items,
    )
    assert (r.status, r.completed) == ("done", True)
    assert r.items == {"total": 2, "terminal": 2, "open": 0}
    # Five polls (the fifth sees it accepted), then the stop's own re-read of the list.
    assert gw.i == 5


# ---------- --detach ----------
class DetachGateway(FakeGateway):
    """A detached run reads only the chat's detail: each read is the next state.

    A state's ``rows`` are the rows the seed's turn wrote before its last one, and
    its ``above`` the rows of an earlier turn, above the seed's user row.
    """

    def call(self, method, path, body=None, timeout=60):
        if path == f"/api/chat/slots/{ROOT}" and method == "GET":
            self.i = min(self.i + 1, len(self.states) - 1)
            detail = super().call(method, path, body, timeout)
            user, *turn = detail["messages"]
            state = self.states[self.i]
            rows = [*state.get("above", []), user, *state.get("rows", []), *turn]
            return dict(detail, messages=rows)
        return super().call(method, path, body, timeout)


#: The seed's turn is admitted and the agent ran its first tool step.
RUNNING = {
    "row": {"running": True},
    "detail": {"running": True, "activity": ["turn"]},
    "rows": [{"role": "tool", "content": "read_file"}],
}
#: The slot reads as running, the agent has written nothing yet: the backend spawn,
#: its handshake or the MCP readiness wait.
SPAWNING = {"row": {"running": True}, "detail": {"running": True, "activity": ["turn"]}}


def _owned_run_calls(gw):
    """Every request that would stop, disarm or close a chat."""
    return [c for c in gw.calls if c[0] == "DELETE" or "stop" in c[1] or "autonudge" in c[1]]


def test_detach_parses_and_is_headless_only(monkeypatch):
    monkeypatch.delenv("KIROCREW_HEADLESS_DETACH_START_SECS", raising=False)
    o = h.options_from_args(_parse(["--headless", "-m", "x", "--detach"]))
    assert (o.detach, o.detach_start_secs) == (True, 180.0)
    monkeypatch.setenv("KIROCREW_HEADLESS_DETACH_START_SECS", "0.5")
    assert (
        h.options_from_args(_parse(["--headless", "-m", "x", "--detach"])).detach_start_secs == 0.5
    )
    assert h.options_from_args(_parse(["--headless", "-m", "x"])).detach is False
    assert h.refuse_headless_flags_without_headless(_parse(["-m", "x", "--detach"])) == "--detach"


@pytest.mark.parametrize("value", ["nope", "0", "-1", "nan", "inf", "1e999"])
def test_detach_start_deadline_env_refuses_invalid_values(monkeypatch, value):
    monkeypatch.setenv("KIROCREW_HEADLESS_DETACH_START_SECS", value)
    with pytest.raises(h.UsageError, match="positive finite number"):
        h.options_from_args(_parse(["--headless", "-m", "x", "--detach"]))


@pytest.mark.parametrize(
    "extra, flag",
    [
        (["--until-done"], "--until-done"),
        (["--idle-grace", "5"], "--idle-grace"),
        (["--timeout", "60"], "--timeout"),
        (["--budget", "3"], "--budget"),
        (["--keep-open"], "--keep-open"),
        (["--continue-slot", "chat-1-1"], "--continue-slot"),
        (["--timeout", "0"], "--timeout"),
        (["--budget", "0"], "--budget"),
        (["--idle-grace", "0"], "--idle-grace"),
    ],
)
def test_detach_refuses_the_flags_only_a_watched_run_keeps(extra, flag):
    with pytest.raises(h.UsageError, match=f"--detach takes no {flag}"):
        h.options_from_args(_parse(["--headless", "-m", "x", "--detach", *extra]))


def test_detach_returns_once_the_turn_runs_and_stops_nothing(monkeypatch):
    # The conductor's first turn is running: the run is handed to the gateway.
    gw = DetachGateway([RUNNING], slot_extra={"crew_mode_agent": "kirocrew-conductor"})
    r = _run(_opts(mode="conductor", approval_mode="trust", detach=True), gw, monkeypatch)
    assert (r.status, r.started, r.completed, r.slot) == ("detached", True, False, ROOT)
    assert r.to_json()["exit_code"] == h.EXIT_DONE
    create = next(c[2] for c in gw.calls if c[:2] == ("POST", "/api/chat/slots"))
    assert create["start_mode"] == "trust"
    seed = next(c for c in gw.calls if c[1] == "/api/chat?ws=1")
    assert seed[2]["unattended"] is True and seed[2]["run_id"] == r.run_id
    assert _owned_run_calls(gw) == []
    assert gw.i == 0  # one read after the seed, then out
    assert not any(c[1].startswith("/api/chat/slots?") for c in gw.calls[-2:])


def test_detach_counts_an_answer_already_in_as_started(monkeypatch):
    # A fast turn can finish before the first read: its answer is the start.
    gw = DetachGateway([REPLY])
    r = _run(_opts(detach=True), gw, monkeypatch)
    assert r.status == "detached" and _owned_run_calls(gw) == []


def test_detach_waits_through_a_turn_that_has_not_started_yet(monkeypatch):
    gw = DetachGateway([{"row": {}}, {"row": {}}, RUNNING])
    r = _run(_opts(detach=True), gw, monkeypatch)
    assert r.status == "detached" and gw.i == 2 and _owned_run_calls(gw) == []


def test_detach_start_wait_begins_after_setup(monkeypatch):
    clock = Clock()

    class SlowSignIn(DetachGateway):
        def sign_in(self):
            clock.sleep(8)
            super().sign_in()

    gw = SlowSignIn([SPAWNING, RUNNING])
    r = _run(
        _opts(detach=True, caps={"detach_start_secs": 10}),
        gw,
        monkeypatch,
        poll_secs=5.0,
        clock=clock,
    )
    assert (r.status, r.started, r.wall_s) == ("detached", True, 18.0)
    assert gw.i == 1 and _owned_run_calls(gw) == []


def test_detach_waits_while_the_turn_is_admission_queued(monkeypatch):
    queued = {"row": {}, "detail": {"running": True, "admission_queued": True}}
    gw = DetachGateway([queued, RUNNING])
    r = _run(_opts(detach=True), gw, monkeypatch)
    assert r.status == "detached" and gw.i == 1 and _owned_run_calls(gw) == []


def test_detach_waits_past_a_running_skill_load_until_the_agent_writes(monkeypatch):
    skill_load = {
        "role": "system",
        "content": "Loaded skill(s) via `$`: writing-tests",
        "meta": {"kind": "skill_load"},
    }
    loading = dict(SPAWNING, rows=[skill_load])
    streaming = dict(
        SPAWNING,
        rows=[skill_load, {"role": "streaming", "content": "Reading the repository"}],
    )
    gw = DetachGateway([loading, streaming])
    r = _run(_opts(detach=True), gw, monkeypatch)
    assert (r.status, r.started) == ("detached", True)
    assert gw.i == 1 and _owned_run_calls(gw) == []


def test_detach_closes_a_running_skill_load_at_the_start_deadline(monkeypatch):
    loading = dict(
        SPAWNING,
        rows=[
            {
                "role": "system",
                "content": "Loaded skill(s) via `$`: writing-tests",
                "meta": {"kind": "skill_load"},
            }
        ],
    )
    gw = DetachGateway([loading])
    r = _run(_opts(detach=True), gw, monkeypatch, poll_secs=30.0)
    assert (r.status, r.started) == ("error", False)
    assert r.wall_s >= h._DETACH_START_SECS and "did not start" in r.error
    assert ("POST", f"/api/chat/slots/{ROOT}/stop", {}) in gw.calls
    assert ("DELETE", f"/api/chat/slots/{ROOT}", None) in gw.calls


def test_detach_closes_an_admission_queued_chat_at_the_start_deadline(monkeypatch):
    queued = {"row": {}, "detail": {"running": True, "admission_queued": True}}
    gw = DetachGateway([queued])
    r = _run(_opts(detach=True), gw, monkeypatch, poll_secs=30.0)
    assert r.status == "error" and "did not start" in r.error
    assert ("DELETE", f"/api/chat/slots/{ROOT}", None) in gw.calls


def test_detach_start_deadline_can_be_extended_by_env(monkeypatch):
    monkeypatch.setenv("KIROCREW_HEADLESS_DETACH_START_SECS", "240")
    opts = h.options_from_args(_parse(["--headless", "-m", "x", "--detach"]))
    gw = DetachGateway([SPAWNING])
    r = _run(opts, gw, monkeypatch, poll_secs=30.0)
    assert opts.detach_start_secs == 240
    assert r.wall_s >= 240 and "did not start within 240 s" in r.error
    assert ("DELETE", f"/api/chat/slots/{ROOT}", None) in gw.calls


def test_detach_closes_the_chat_when_the_seed_is_refused(monkeypatch):
    gw = DetachGateway([{"row": {}, "role": "system", "text": "blocked: that prompt is off"}])
    r = _run(_opts(approval_mode="trust", detach=True), gw, monkeypatch)
    assert r.status == "error" and "blocked" in r.error
    assert ("POST", f"/api/chat/slots/{ROOT}/stop", {}) in gw.calls
    assert ("DELETE", f"/api/chat/slots/{ROOT}", None) in gw.calls


def test_detach_trusts_one_read_not_a_stale_running_row(monkeypatch):
    # The slot list still says running, but the chat's own read says the turn was
    # refused and is over: that one read decides, and the chat is closed.
    refused = {
        "row": {"running": True},
        "detail": {"running": False},
        "role": "system",
        "text": "blocked: that prompt is off",
    }
    gw = DetachGateway([refused])
    r = _run(_opts(detach=True), gw, monkeypatch)
    assert r.status == "error" and "blocked" in r.error
    assert ("DELETE", f"/api/chat/slots/{ROOT}", None) in gw.calls


def test_detach_waits_past_a_running_slot_until_the_agent_writes(monkeypatch):
    gw = DetachGateway([SPAWNING, SPAWNING, RUNNING])
    r = _run(_opts(detach=True), gw, monkeypatch)
    assert (r.status, r.started) == ("detached", True)
    assert gw.i == 2 and _owned_run_calls(gw) == []


@pytest.mark.parametrize(
    "first",
    [
        {"rows": [{"role": "tool_call", "content": "shell"}]},
        {"rows": [{"role": "tool_result", "content": "ok"}]},
        {"rows": [{"role": "streaming", "content": "Reading the repo first"}]},
        {"rows": [{"role": "permission", "content": "shell: ls"}]},
        {"rows": [{"role": "elicitation", "content": "Pick a workspace"}]},
        {"detail": {"running": True, "thinking": "reading the repo"}},
    ],
    ids=["tool_call", "tool_result", "streaming", "permission", "elicitation", "thinking"],
)
def test_detach_counts_the_agents_first_output_as_started(monkeypatch, first):
    gw = DetachGateway([dict(SPAWNING, **first)])
    r = _run(_opts(detach=True), gw, monkeypatch)
    assert r.status == "detached" and gw.i == 0 and _owned_run_calls(gw) == []


@pytest.mark.parametrize(
    "text, status, code",
    [
        ("Error: not signed in to the backend", "not_signed_in", h.EXIT_NOT_SIGNED_IN),
        ("Error: sandbox unavailable on this host", "sandbox_refused", h.EXIT_SANDBOX),
        ("mcp_readiness_timeout: the agent's MCP servers did not start", "error", h.EXIT_ERROR),
    ],
)
def test_detach_stops_a_turn_that_fails_before_the_agent_runs(monkeypatch, text, status, code):
    # Running from admission through the backend spawn, then the turn fails there:
    # the error row is the run's result, and the chat is stopped and closed.
    failed = {"row": {}, "role": "error", "text": text}
    gw = DetachGateway([SPAWNING, SPAWNING, failed])
    r = _run(_opts(detach=True), gw, monkeypatch)
    assert (r.status, r.started, r.to_json()["exit_code"]) == (status, False, code)
    assert gw.i == 2 and text in r.error
    assert ("POST", f"/api/chat/slots/{ROOT}/stop", {}) in gw.calls
    assert ("DELETE", f"/api/chat/slots/{ROOT}", None) in gw.calls


def test_detach_hands_over_an_answer_that_streams_past_the_start_deadline(monkeypatch):
    # The first read lands at the start deadline and shows the answer still
    # streaming, with no finished row and no thinking: its live text is the
    # start, so the run detaches and nothing is closed.
    streaming = dict(SPAWNING, rows=[{"role": "streaming", "content": "Step one"}])
    gw = DetachGateway([streaming])
    r = _run(_opts(detach=True), gw, monkeypatch, poll_secs=h._DETACH_START_SECS)
    assert (r.status, r.started) == ("detached", True)
    assert r.wall_s >= h._DETACH_START_SECS
    assert gw.i == 0 and _owned_run_calls(gw) == []


def test_detach_does_not_count_an_empty_streaming_row(monkeypatch):
    gw = DetachGateway([dict(SPAWNING, rows=[{"role": "streaming", "content": ""}])])
    r = _run(_opts(detach=True), gw, monkeypatch, poll_secs=30.0)
    assert r.status == "error" and "did not start" in r.error


def test_detach_reads_only_rows_after_the_seed(monkeypatch):
    # A row above the seed's user row is not this turn's output.
    gw = DetachGateway([dict(SPAWNING, above=[{"role": "tool", "content": "old"}])])
    r = _run(_opts(detach=True), gw, monkeypatch, poll_secs=30.0)
    assert r.status == "error" and "did not start" in r.error


def test_detach_closes_a_running_chat_the_agent_never_writes_to(monkeypatch):
    gw = DetachGateway([SPAWNING])
    r = _run(_opts(detach=True), gw, monkeypatch, poll_secs=30.0)
    assert (r.status, r.started) == ("error", False) and "did not start" in r.error
    assert r.wall_s >= h._DETACH_START_SECS
    assert ("POST", f"/api/chat/slots/{ROOT}/stop", {}) in gw.calls
    assert ("DELETE", f"/api/chat/slots/{ROOT}", None) in gw.calls


def test_detach_closes_the_chat_when_the_turn_never_starts(monkeypatch):
    gw = DetachGateway([{"row": {}}])
    r = _run(_opts(detach=True), gw, monkeypatch, poll_secs=30.0)
    assert r.status == "error" and "did not start" in r.error
    assert r.wall_s >= h._DETACH_START_SECS
    assert ("DELETE", f"/api/chat/slots/{ROOT}", None) in gw.calls


def test_detach_interrupted_before_the_turn_starts_stops_the_chat(monkeypatch):
    class Interrupting(DetachGateway):
        def call(self, method, path, body=None, timeout=60):
            if path == f"/api/chat/slots/{ROOT}" and method == "GET" and self.i < 0:
                self.i = 0  # one Ctrl-C, while the run waits for its turn to start
                raise KeyboardInterrupt
            return super().call(method, path, body, timeout)

    gw = Interrupting([{"row": {}}])
    r = _run(_opts(detach=True), gw, monkeypatch)
    assert r.status == "interrupted"
    assert ("DELETE", f"/api/chat/slots/{ROOT}", None) in gw.calls


def test_detach_is_not_refused_by_remote_dispatch(monkeypatch):
    # The refusal exists because this CLI could not stop a remote worker on a cap;
    # a detached run stops nothing, so it starts.
    cfg = SimpleNamespace(
        agent=SimpleNamespace(crew_mode_agent=""),
        work_ledger=SimpleNamespace(remote_dispatch=True),
    )
    gw = DetachGateway([RUNNING])
    r = _run(_opts(detach=True), gw, monkeypatch, cfg=cfg)
    assert r.status == "detached" and r.slot == ROOT


def test_main_detach_prints_the_slot_and_exits_0(monkeypatch, capsys):
    seen = {}

    def fake_run(opts, client, cfg):
        seen["detach"] = opts.detach
        return h.Result(status="detached", slot=ROOT, started=True, mode=opts.mode)

    monkeypatch.setattr(h, "run", fake_run)
    monkeypatch.setattr("kiro_crew.port_resolution.resolve_client_port", lambda port=None: 1)
    code = h.main(_parse(["--headless", "-m", "go", "--detach", "--json"]))
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert code == 0 and seen["detach"] is True
    assert (out["status"], out["exit_code"], out["slot"]) == ("detached", 0, ROOT)


def _failing_stream(err, tty):
    class Stream:
        def isatty(self):
            return tty

        def write(self, text):
            raise OSError(err, os.strerror(err))

        def flush(self):
            pass

    return Stream()


def test_main_keeps_the_exit_code_when_the_terminal_is_gone(monkeypatch):
    monkeypatch.setattr(h, "run", lambda opts, client, cfg: h.Result(status="interrupted"))
    monkeypatch.setattr("kiro_crew.port_resolution.resolve_client_port", lambda port=None: 1)
    monkeypatch.setattr(sys, "stdout", sys.stdout)
    monkeypatch.setattr(sys, "stderr", _failing_stream(errno.EIO, tty=True))
    try:
        code = h.main(_parse(["--headless", "-m", "go"]))
    except OSError as exc:
        code = exc  # the failed result write escaped main
    assert code == h.EXIT_INTERRUPTED
    sys.stderr.write("x")  # a working stream for the interpreter's exit flush
    sys.stderr.close()


@pytest.mark.parametrize(
    "err, tty", [(errno.ENOSPC, True), (errno.EPIPE, True), (errno.EIO, False)]
)
def test_main_raises_a_result_write_failure_other_than_a_closed_terminal(monkeypatch, err, tty):
    monkeypatch.setattr(h, "run", lambda opts, client, cfg: h.Result(status="done"))
    monkeypatch.setattr("kiro_crew.port_resolution.resolve_client_port", lambda port=None: 1)
    monkeypatch.setattr(sys, "stdout", _failing_stream(err, tty))
    with pytest.raises(OSError):
        h.main(_parse(["--headless", "-m", "go", "--json"]))
