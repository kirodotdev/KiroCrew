"""Always allow tiers on a soft-confirm card (``security.soft_confirm``).

The owner's card offers three tiers: this exact command, this root command with any
arguments (``aws s3 rb``), or the whole rule (the row switch, covered in
``test_soft_confirm.py``). Each narrower allow compares the parser's words, never the
raw text, so a global option that takes a value (``--region``, ``--profile``) does not
change a match. The write is the owner-only ``PATCH /api/security/soft-confirm-allows``,
which parses the command itself and stores the parser's words in the keystone
``denied_commands.json``.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew.dashboard.handlers.soft_confirm_rows import (
    api_soft_confirm_allows,
    api_soft_confirm_list,
)
from kiro_crew.security import soft_confirm

_RULE = "aws-s3-rm-rb"


@pytest.fixture(autouse=True)
def _fresh_caches():
    soft_confirm.reset_cache()
    yield
    soft_confirm.reset_cache()


def _shell(command: str) -> SimpleNamespace:
    return SimpleNamespace(is_shell=True, tool_input=json.dumps({"command": command}))


def _allowing(scope: str, command: str) -> soft_confirm.OffState:
    if scope == soft_confirm.SCOPE_ROOT:
        # The card sends a root as its own words.
        (hit,) = soft_confirm.matching_hits(command)
        command = " ".join(hit.root)
    entry = soft_confirm.allow_for(scope, _RULE, command)
    assert entry is not None
    return soft_confirm.OffState(
        all_off=False,
        off_ids=frozenset(),
        on_ids=frozenset(),
        allows=frozenset({(entry["scope"], entry["rule"], tuple(entry["words"]))}),
    )


async def _held(state: soft_confirm.OffState, command: str) -> bool:
    with patch.object(soft_confirm, "off_state", return_value=state):
        return await soft_confirm.held(_shell(command)) == soft_confirm.TERM


# ── the tiers ──


@pytest.mark.asyncio
async def test_an_exact_allow_lets_only_that_command_run() -> None:
    state = _allowing(soft_confirm.SCOPE_EXACT, "aws s3 rb s3://old")
    assert not await _held(state, "aws s3 rb s3://old")
    assert await _held(state, "aws s3 rb s3://other")
    assert await _held(state, "aws s3 rb s3://old --force")
    assert await _held(state, "aws s3 rm s3://old --recursive")


@pytest.mark.asyncio
async def test_a_root_allow_lets_any_arguments_of_that_verb_run() -> None:
    state = _allowing(soft_confirm.SCOPE_ROOT, "aws s3 rb s3://old")
    assert not await _held(state, "aws s3 rb s3://other --force")
    assert not await _held(state, "sudo aws s3 rb s3://x")
    # Another verb of the same rule still asks.
    assert await _held(state, "aws s3 rm s3://old --recursive")
    assert await _held(state, "aws ec2 terminate-instances --instance-ids i-1")


@pytest.mark.asyncio
async def test_an_allow_does_not_hide_a_later_command_of_the_line() -> None:
    state = _allowing(soft_confirm.SCOPE_ROOT, "aws s3 rb s3://old")
    assert await _held(state, "aws s3 rb s3://old; aws s3 rm s3://b --recursive")


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", soft_confirm.SCOPES)
@pytest.mark.parametrize(
    "command",
    [
        "aws --region us-west-2 s3 rb s3://old",
        "aws s3 rb s3://old --profile dev",
        "aws --profile=prod s3 rb s3://old --region=eu-west-1",
    ],
)
async def test_global_value_options_do_not_change_a_match(scope: str, command: str) -> None:
    state = _allowing(scope, "aws s3 rb s3://old")
    assert not await _held(state, command)


def test_the_labels_read_as_the_card_shows_them() -> None:
    (hit,) = soft_confirm.matching_hits("aws --region x s3 rb s3://my-bucket --force")
    assert soft_confirm.allow_label(soft_confirm.SCOPE_EXACT, hit.exact) == (
        "aws s3 rb s3://my-bucket --force"
    )
    assert soft_confirm.allow_label(soft_confirm.SCOPE_ROOT, hit.root) == "aws s3 rb"
    # The exact label parses back to the same words, so the card can send it.
    label = soft_confirm.allow_label(soft_confirm.SCOPE_EXACT, hit.exact)
    entry = soft_confirm.allow_for(soft_confirm.SCOPE_EXACT, _RULE, label)
    assert entry is not None and tuple(entry["words"]) == hit.exact


def test_allow_for_refuses_a_command_that_does_not_run_the_rule() -> None:
    assert soft_confirm.allow_for(soft_confirm.SCOPE_EXACT, _RULE, "aws s3 ls s3://b") is None
    assert soft_confirm.allow_for(soft_confirm.SCOPE_ROOT, _RULE, "echo aws s3 rb s3://b") is None
    assert soft_confirm.allow_for("everything", _RULE, "aws s3 rb s3://b") is None


@pytest.mark.asyncio
async def test_tier_labels_name_the_held_hit() -> None:
    with patch.object(
        soft_confirm,
        "off_state",
        return_value=soft_confirm.OffState(False, frozenset(), frozenset()),
    ):
        labels = await soft_confirm.tier_labels(_shell("aws s3 rb s3://b --region x"))
    assert labels == {
        "soft_confirm": _RULE,
        "soft_confirm_rule": "aws s3 rb, rm",
        "soft_confirm_exact": "aws s3 rb s3://b",
        "soft_confirm_root": "aws s3 rb",
    }


def test_the_rule_label_lists_every_command_of_the_row() -> None:
    row = next(r for r in soft_confirm.catalog().rows if len(r.verbs) > 5)
    label = soft_confirm.rule_label(row)
    assert label.startswith(" ".join([row.cli, *row.service]) + " ")
    assert label.count(", ") == len(row.verbs) + bool(row.verb_prefix) - 1


def test_off_state_reads_allows_and_drops_junk(keystone: Path) -> None:
    keystone.write_text(
        json.dumps(
            {
                soft_confirm.ALLOWS_KEY: [
                    {"scope": "root", "rule": _RULE, "words": ["aws", "s3", "rb"]},
                    {"scope": "any", "rule": _RULE, "words": ["aws"]},
                    {"scope": "exact", "rule": _RULE, "words": []},
                    {"scope": "exact", "rule": _RULE, "words": ["aws", 3]},
                    "aws s3 rb",
                ]
            }
        ),
        encoding="utf-8",
    )
    assert soft_confirm.off_state().allows == frozenset({("root", _RULE, ("aws", "s3", "rb"))})


# ── the owner-only route ──


@pytest.fixture
def keystone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    return tmp_path / "denied_commands.json"


def _client() -> TestClient:
    app = web.Application()
    app.router.add_get("/api/security/soft-confirm", api_soft_confirm_list)
    app.router.add_patch("/api/security/soft-confirm-allows", api_soft_confirm_allows)
    return TestClient(TestServer(as_owner(app)))


@pytest.mark.asyncio
async def test_the_route_stores_the_parsers_words_and_removes_one(keystone: Path) -> None:
    keystone.write_text(json.dumps({"enabled_ids": ["x"]}), encoding="utf-8")
    audit = MagicMock()
    with (
        patch("kiro_crew.dashboard.handlers.security._sel", return_value=MagicMock()),
        patch("kiro_crew.dashboard.handlers.soft_confirm_rows._audit", audit),
    ):
        async with _client() as client:
            add = {"rule": _RULE, "command": "aws --profile p s3 rb s3://b"}
            commands = {"exact": add["command"], "root": "aws s3 rb"}
            for scope in soft_confirm.SCOPES:
                resp = await client.patch(
                    "/api/security/soft-confirm-allows",
                    json={"add": {**add, "scope": scope, "command": commands[scope]}},
                )
                assert resp.status == 200
            body = await resp.json()
            assert [a["label"] for a in body["allows"]] == ["aws s3 rb s3://b", "aws s3 rb"]
            saved = json.loads(keystone.read_text(encoding="utf-8"))
            assert saved["enabled_ids"] == ["x"]
            assert saved[soft_confirm.ALLOWS_KEY] == [
                {"scope": "exact", "rule": _RULE, "words": ["aws", "s3", "rb", "s3://b"]},
                {"scope": "root", "rule": _RULE, "words": ["aws", "s3", "rb"]},
            ]
            # Adding the same allow again keeps one entry.
            await client.patch(
                "/api/security/soft-confirm-allows",
                json={"add": {**add, "scope": "root", "command": "aws s3 rb"}},
            )
            assert (
                len(json.loads(keystone.read_text(encoding="utf-8"))[soft_confirm.ALLOWS_KEY]) == 2
            )
            resp = await client.patch(
                "/api/security/soft-confirm-allows",
                json={"remove": {"scope": "root", "rule": _RULE, "words": ["aws", "s3", "rb"]}},
            )
            assert resp.status == 200
            assert [a["scope"] for a in (await resp.json())["allows"]] == ["exact"]
    outcomes = [(c.kwargs["outcome"], c.kwargs["resources"]) for c in audit.call_args_list]
    assert ("ok", f"add:{_RULE}:exact") in outcomes
    assert ("ok", f"remove:{_RULE}:root") in outcomes
    # The audit line never carries the command's own arguments.
    assert not any("s3://b" in res for _o, res in outcomes)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {"add": {"scope": "exact", "rule": _RULE, "command": "aws s3 ls s3://b"}},
        {"add": {"scope": "all", "rule": _RULE, "command": "aws s3 rb s3://b"}},
        {"add": {"scope": "exact", "rule": _RULE}},
        {"remove": {"scope": "root", "rule": _RULE, "words": "aws s3 rb"}},
        {"add": {"scope": "exact", "rule": _RULE, "command": "aws s3 rb s3://b"}, "remove": {}},
        ["add"],
    ],
)
async def test_the_route_refuses_a_bad_body(keystone: Path, body) -> None:
    with patch("kiro_crew.dashboard.handlers.security._sel", return_value=MagicMock()):
        async with _client() as client:
            resp = await client.patch("/api/security/soft-confirm-allows", json=body)
            assert resp.status == 400
    assert not keystone.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [{"X-Test-App": "some-app"}, {"X-Test-User": "teammate"}])
async def test_the_route_is_owner_only(keystone: Path, headers: dict) -> None:
    body = {"add": {"scope": "root", "rule": _RULE, "command": "aws s3 rb"}}
    with patch("kiro_crew.dashboard.handlers.security._sel", return_value=MagicMock()):
        async with _client() as client:
            resp = await client.patch(
                "/api/security/soft-confirm-allows", json=body, headers=headers
            )
            assert resp.status == 403
    assert not keystone.exists()


# ── review findings: words that do not pin what runs ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "first, second",
    [
        ('aws s3 rb "$(printf s3://a)"', 'aws s3 rb "$(printf s3://b)"'),
        ("aws s3 rb `echo s3://a`", "aws s3 rb `echo s3://b`"),
        ("aws s3 rb s3://$A", "aws s3 rb s3://$A"),
    ],
)
async def test_an_expansion_gets_no_exact_allow(first: str, second: str) -> None:
    assert soft_confirm.allow_for(soft_confirm.SCOPE_EXACT, _RULE, first) is None
    with patch.object(
        soft_confirm,
        "off_state",
        return_value=soft_confirm.OffState(False, frozenset(), frozenset()),
    ):
        labels = await soft_confirm.tier_labels(_shell(first))
    # Only the whole-rule tier is offered: it names the catalog's words, not the call's.
    assert labels == {
        "soft_confirm": _RULE,
        "soft_confirm_rule": "aws s3 rb, rm",
        "soft_confirm_root": "aws s3 rb",
    }
    # A hand-written entry with no words never matches either.
    state = soft_confirm.OffState(
        False, frozenset(), frozenset(), allows=frozenset({("exact", _RULE, ())})
    )
    assert await _held(state, second)


@pytest.mark.parametrize(
    "command",
    [
        "gsutil rsync -d -r ./dist gs://site",
        "gsutil -u billing-proj rm -r gs://b",
        "bq rm -f -t ds.t",
        "bq --bigqueryrc=/tmp/rc rm -f -t ds.t",
        "bq --flagfile=f rm -f -t ds.t",
    ],
)
def test_bq_and_gsutil_pin_no_exact_allow(command: str) -> None:
    """Both read flags from places their words do not show, wherever the flag
    stands, so a line of theirs gets the root and whole-rule tiers only."""
    (hit,) = soft_confirm.matching_hits(command)
    assert hit.exact == () and hit.root


@pytest.mark.parametrize(
    "allowed, other",
    [
        (
            "gcloud compute instances delete vm1 --zone z",
            "gcloud compute instances delete vm1 --zone z --flags-file=f.yaml",
        ),
        (
            "oci os bucket delete --bucket-name b --force",
            "oci os bucket delete --bucket-name b --force --defaults-file d",
        ),
        (
            "aws s3 rb s3://b",
            "aws s3 rb s3://b --endpoint-url https://other.example",
        ),
    ],
)
def test_an_option_that_changes_what_runs_stays_in_the_exact_words(
    allowed: str, other: str
) -> None:
    (hit,) = soft_confirm.matching_hits(other)
    entry = soft_confirm.allow_for(soft_confirm.SCOPE_EXACT, hit.row.id, allowed)
    assert entry is not None
    assert tuple(entry["words"]) != hit.exact


def test_an_empty_word_in_a_stored_allow_is_kept() -> None:
    entry = {"scope": "exact", "rule": _RULE, "words": ["aws", "s3", "rm", "s3://b", ""]}
    assert soft_confirm.allow_entries([entry]) == [entry]


@pytest.mark.asyncio
async def test_turn_all_on_drops_the_narrower_allows(keystone: Path) -> None:
    from kiro_crew.dashboard.handlers.soft_confirm_rows import api_soft_confirm_all

    app = web.Application()
    app.router.add_patch("/api/security/soft-confirm-allows", api_soft_confirm_allows)
    app.router.add_patch("/api/security/soft-confirm-all", api_soft_confirm_all)
    with patch("kiro_crew.dashboard.handlers.security._sel", return_value=MagicMock()):
        async with TestClient(TestServer(as_owner(app))) as client:
            add = {"scope": "exact", "rule": _RULE, "command": "aws s3 rb s3://old"}
            await client.patch("/api/security/soft-confirm-allows", json={"add": add})
            assert soft_confirm.off_state().allows
            resp = await client.patch("/api/security/soft-confirm-all", json={"enabled": True})
            assert (await resp.json())["allows"] == []
    assert soft_confirm.off_state().allows == frozenset()
    assert await soft_confirm.held(_shell("aws s3 rb s3://old")) == soft_confirm.TERM


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "headers",
    [{"X-Test-User": "kiro-user.teammate-ana"}, {"X-Kirocrew-Pane-Relay": "1"}],
)
async def test_a_teammate_or_a_relayed_pane_cannot_allow(
    keystone: Path, monkeypatch: pytest.MonkeyPatch, headers: dict
) -> None:
    """A Shared Crew teammate passes the dashboard owner gate, and a relayed pane
    carries the owner's session; neither may choose what runs with no card."""
    from kiro_crew.shared_crew import teammate_access

    monkeypatch.setattr(teammate_access, "teammate_passes_owner_gate", lambda r: True)
    body = {"add": {"scope": "root", "rule": _RULE, "command": "aws s3 rb"}}
    with patch("kiro_crew.dashboard.handlers.security._sel", return_value=MagicMock()):
        async with _client() as client:
            resp = await client.patch(
                "/api/security/soft-confirm-allows", json=body, headers=headers
            )
            assert resp.status == 403
            assert (await resp.json())["code"] == "owner_only"
            # The machine owner's own write still lands.
            resp = await client.patch("/api/security/soft-confirm-allows", json=body)
            assert resp.status == 200
    assert soft_confirm.off_state().allows


@pytest.mark.parametrize(
    "command, pinned",
    [
        ("aws s3 rm s3://b/ --recursive --exclude *", False),
        ("aws ec2 terminate-instances --instance-ids i-{1,2}", False),
        ("aws s3 rb s3://b?", False),
        ("aws s3 rm s3://b/ --recursive --exclude '*'", False),
        ('aws s3 rm s3://b/ --recursive --exclude "*.log"', False),
        ("aws s3 rm s3://b/ --recursive --exclude \\*", False),
        ("aws s3 rm s3://b/ --recursive --exclude ~", False),
        ("env -S 'aws s3 rm s3://b/ --recursive'", False),
        ("echo i-1 | aws ec2 terminate-instances --instance-ids file:///dev/stdin", False),
        ("exec 3<ids; aws ec2 terminate-instances --instance-ids file:///dev/fd/3", False),
        ("aws ec2 terminate-instances --instance-ids file:///dev/fd/3", False),
        ("aws ec2 terminate-instances --instance-ids file://ids.txt", False),
        ("aws ec2 terminate-instances --instance-ids fileb://ids.bin", False),
        ("aws ec2 terminate-instances --cli-input-json file://x.json", False),
        ("aws ec2 terminate-instances --cli-input-yaml=x.yaml", False),
        ("aws ec2 terminate-instances --instance-ids @ids.txt", False),
        ("aws ec2 terminate-instances --instance-ids https://h/x", False),
        ("aws ec2 terminate-instances --instance-ids=http://h/x", False),
        ("aws s3 rb --flagfile=f s3://b", False),
        ("aws s3 rb s3://b --endpoint-url=https://e", False),
        ("aws s3 rb s3://my-bucket --force", True),
        ("aws cloudformation delete-stack --stack-name %STACK%", False),
        ("aws s3 rm s3://b/ --recursive --exclude logs/a.txt", True),
        ("aws --region us-west-2 s3 rb s3://b --force", True),
    ],
)
def test_only_a_plain_command_pins_an_exact_allow(command: str, pinned: bool) -> None:
    """An exact allow names words only when they are what runs: one command typed
    directly, every word plain text. Anything else (quotes, globs, ``~``, a
    wrapper, a pipe, a list, a stream) still asks and offers the wider tiers."""
    (hit,) = [h for h in soft_confirm.matching_hits(command) if h.row.cli == "aws"]
    assert bool(hit.exact) is pinned
    assert hit.root


@pytest.mark.parametrize(
    "command",
    [
        "aws ec2 terminate-instances --instance-ids file://<(echo i-1)",
        "aws s3 rb <(echo s3://x)",
        "aws s3 rb s3://b > out.txt",
        "aws s3 rb s3://b 2>&1",
    ],
)
def test_a_command_the_reader_cut_up_pins_no_exact_allow(command: str) -> None:
    """A process substitution or a redirect leaves part of the line out of the
    words read, so no exact allow names it; the root tier still works."""
    (hit,) = [h for h in soft_confirm.matching_hits(command) if h.row.cli == "aws"]
    assert hit.exact == ()
    assert hit.root
    assert soft_confirm.allow_for(soft_confirm.SCOPE_EXACT, hit.row.id, command) is None


def test_a_plain_command_still_pins_its_exact_words() -> None:
    (hit,) = soft_confirm.matching_hits("aws s3 rb s3://b --force")
    assert hit.exact == ("aws", "s3", "rb", "s3://b", "--force")


@pytest.mark.parametrize(
    "command, ok",
    [
        ("aws s3 rb", True),
        ("aws s3 rm", True),
        ("aws s3 ls", False),
        ("aws s3 rb s3://b", False),
        ("aws ec2 terminate-instances", False),
        ("az s3 rb", False),
        ("", False),
    ],
)
def test_a_root_allow_is_checked_against_the_rows_own_words(command: str, ok: bool) -> None:
    entry = soft_confirm.allow_for(soft_confirm.SCOPE_ROOT, _RULE, command)
    assert (entry is not None) is ok
    if ok:
        assert entry["words"] == command.split()


def test_a_long_chain_is_matched_in_linear_work() -> None:
    # A hit that rescanned the whole line to decide its exact tier would make a
    # long `;` chain cost the square of its length before any card is shown. The
    # reads of each command's words are counted, the same on every runner.
    from kiro_crew.security import shell_commands

    real = shell_commands.read_commands
    argv_of = shell_commands.ShellCommand.argv.fget
    reads = 0

    class Counted(shell_commands.ShellCommand):
        __slots__ = ()

        @property
        def argv(self):  # type: ignore[no-untyped-def, override]
            nonlocal reads
            reads += 1
            return argv_of(self)

    def counted(*args, **kwargs):  # type: ignore[no-untyped-def]
        return [Counted._make(c) for c in real(*args, **kwargs)]

    n = 300
    line = "; ".join(["aws s3 rb s3://review-example"] * n)
    with patch.object(shell_commands, "read_commands", counted):
        hits = soft_confirm._match(line, 0)
    assert len(hits) == n
    assert reads <= 4 * n, reads
