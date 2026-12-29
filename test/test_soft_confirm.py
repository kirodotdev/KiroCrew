"""Soft confirm: irreversible cloud CLI commands ask a person once (``security.soft_confirm``).

Covers the matcher against the shipped catalog's own examples, the read verbs that
must never match, the ``person_ask`` source and its YOLO opt-out, the unattended
audit row, and the owner-only Settings route that turns a row off in the keystone
``denied_commands.json`` without touching the deny-rule keys.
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

from kiro_crew import person_ask
from kiro_crew.dashboard.handlers.soft_confirm_rows import (
    api_soft_confirm_all,
    api_soft_confirm_list,
    api_soft_confirm_toggle,
)
from kiro_crew.security import soft_confirm

_REPO_CATALOG = Path(soft_confirm.__file__).with_name("soft_confirm_catalog.json")
_EXAMPLES = Path(__file__).parent / "fixtures" / "soft_confirm_catalog_examples.json"
_READ_VERBS = ("describe", "get", "list", "show", "ls")


def _off(ids=(), *, all_off=False, on=()):
    return soft_confirm.OffState(all_off=all_off, off_ids=frozenset(ids), on_ids=frozenset(on))


@pytest.fixture(autouse=True)
def _fresh_caches():
    soft_confirm.reset_cache()
    yield
    soft_confirm.reset_cache()


def _rows(path: Path) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["rows"]


def _cases() -> list[tuple[str, str, bool]]:
    rows = json.loads(_EXAMPLES.read_text(encoding="utf-8"))["rows"]
    return [
        (row["id"], example, want)
        for row in rows
        for key, want in (("match", True), ("nomatch", False))
        for example in row[key]
    ]


def test_catalog_examples() -> None:
    """Every example the catalog ships with: a match names its row, a non-match does not."""
    wrong = []
    for rid, command, want in _cases():
        row = soft_confirm.matching_row(command)
        if want != (row is not None and row.id == rid):
            wrong.append((rid, command, row and row.id))
    assert not wrong, wrong[:20]


def test_an_excluded_flag_turns_every_example_off() -> None:
    """Each row's ``exclude_flags`` (a dry run, a help page) stop every one of its matches."""
    rows = {row.id: row for row in soft_confirm.catalog().rows}
    wrong = []
    for example in json.loads(_EXAMPLES.read_text(encoding="utf-8"))["rows"]:
        for flag in rows[example["id"]].exclude_flags:
            if "=" in flag or "*" in flag:
                continue
            wrong += [
                f"{m} {flag}" for m in example["match"] if soft_confirm.matching_row(f"{m} {flag}")
            ]
    assert not wrong, wrong[:20]


def test_every_row_has_examples() -> None:
    rows = json.loads(_EXAMPLES.read_text(encoding="utf-8"))["rows"]
    assert {row["id"] for row in rows} == {row.id for row in soft_confirm.catalog().rows}
    assert all(row["match"] and row["nomatch"] for row in rows)


def test_catalog_rows_are_well_formed() -> None:
    raw = _rows(_REPO_CATALOG)
    rows = soft_confirm.catalog().rows
    assert len(rows) == len(raw)
    assert len({row.id for row in rows}) == len(raw)
    for row in rows:
        assert row.why and row.source.startswith("https://"), row.id
        assert "{service" not in row.why + row.source, row.id
        assert row.verbs or row.verb_prefix, row.id


def test_a_row_field_wins_over_its_cli_default() -> None:
    document = {
        "defaults": {"aws": {"why": "Gone: {service}.", "source": "https://x/{service_path}"}},
        "rows": [
            {"id": "a", "cli": "aws", "service": "s3", "verbs": ["rb"]},
            {"id": "b", "cli": "aws", "service": "ec2", "verbs": ["x"], "why": "Own."},
        ],
    }
    a, b = soft_confirm._build(document).rows
    assert (a.why, a.source, b.why) == ("Gone: s3.", "https://x/s3", "Own.")


@pytest.mark.parametrize(
    "command",
    [
        "az lock delete --name maintenance --resource-group example-rg",
        "az group lock delete --name maintenance --resource-group example-rg",
    ],
)
def test_a_reversible_guard_removal_is_not_held(command: str) -> None:
    """Removing a lock leaves the resource in place and can be put back, so no card."""
    assert soft_confirm.matching_row(command) is None


def test_no_row_holds_a_read_verb() -> None:
    for row in soft_confirm.catalog().rows:
        for verb in (*row.verbs, (row.verb_prefix,)):
            assert not verb[-1].lower().startswith(_READ_VERBS), (row.id, verb)
        for read in ("describe-stacks", "get-object", "list-buckets", "describe", "list", "show"):
            command = " ".join([row.cli, *row.service, read, "x"])
            assert soft_confirm.matching_row(command) is None, command


@pytest.mark.parametrize(
    "command",
    [
        'grep -r "terminate-instances" docs',
        "cat <<'EOF'\naws s3 rb s3://bucket\nEOF",
        "git commit -m 'aws s3 rb s3://bucket'",
        "aws s3 rb --help",
        "aws ec2 terminate-instances --dry-run=true --instance-ids i-1",
        "echo aws cloudformation delete-stack --stack-name web",
        "aws cloudformation delete-stack help",
        "gcloud help compute instances delete",
        "gcloud topic compute instances delete",
    ],
)
def test_text_that_only_mentions_a_command_is_not_held(command: str) -> None:
    assert soft_confirm.matching_row(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "x=$(aws s3 rb s3://bucket)",
        "nice -n 5 aws s3 rb s3://bucket",
        "env AWS_PROFILE=p aws s3 rb s3://bucket",
        "/usr/local/bin/aws s3 rb s3://bucket",
        "cd /tmp && aws s3 rb s3://bucket",
        "bash -lc 'aws s3 rb s3://bucket'",
        "cat <<'EOF'\nnote\nEOF\naws s3 rb s3://bucket",
        "aws \\\n  s3 rb s3://bucket",
        "A=`aws s3 rb s3://bucket`",
        "A=$(aws s3 rb s3://bucket)",
        'A="$(aws s3 rb s3://bucket)"; echo $A',
        "if true; then aws s3 rb s3://bucket; fi",
        "for b in a; do aws s3 rb s3://$b; done",
        "env -S 'aws s3 rb s3://bucket'",
        "bash -o pipefail -c 'aws s3 rb s3://bucket'",
        "bash -eo pipefail -c 'aws s3 rb s3://bucket'",
        "bash -O extglob -c 'aws s3 rb s3://bucket'",
        "bash +O extglob -c 'aws s3 rb s3://bucket'",
        "bash --rcfile rc.sh -c 'aws s3 rb s3://bucket'",
        "bash --norc -o pipefail -lc 'aws s3 rb s3://bucket'",
        "bash -oc pipefail 'aws s3 rb s3://bucket'",
        "bash -c -o pipefail 'aws s3 rb s3://bucket'",
        "zsh -oerrexit -o pipefail -c 'aws s3 rb s3://bucket'",
        "zsh --emulate sh -c 'aws s3 rb s3://bucket'",
        "ksh -oerrexit -c 'aws s3 rb s3://bucket'",
    ],
)
def test_wrapped_forms_are_held(command: str) -> None:
    row = soft_confirm.matching_row(command)
    assert row is not None and row.id == "aws-s3-rm-rb"


@pytest.mark.parametrize(
    ("cli", "args", "payloads"),
    [
        ("bash", ["-o", "pipefail", "script.sh"], ()),
        ("bash", ["script.sh", "-c", "x"], ()),
        ("bash", ["-o", "pipefail", "--", "-c", "x"], ()),
        ("zsh", ["-O", "script.sh", "-c", "x"], ()),
        ("bash", ["-o", "-c", "x"], ("x",)),
        ("bash", ["--", "-c", "x"], ("x",)),
        ("bash", ["--init-file", "rc.sh", "-ec", "x"], ("x",)),
        ("bash", ["-co", "pipefail", "x"], ("pipefail", "x")),
    ],
)
def test_the_shell_payloads_step_over_option_values_only(cli, args, payloads) -> None:
    """Main's reading is kept first, so every line main held stays held."""
    assert soft_confirm._shell_payloads(cli, args) == payloads


@pytest.mark.parametrize(
    "command",
    [
        """run(){ echo "\\$ $*"; "$@" 2>&1; echo; }\nrun aws s3 rb s3://bucket --force""",
        """function run { "$@"; }; run aws s3 rb s3://bucket""",
        """function run() { "$@"; }; run aws s3 rb s3://bucket""",
        """a() { aws --region us-west-2 "$@"; }; a s3 rb s3://bucket""",
        """step() {\n  local why="$1"; shift\n  if "$@"; then echo ok; fi\n}\n"""
        """step "drop it" aws s3 rb s3://bucket""",
        """run() { eval "$1"; }; run "aws s3 rb s3://bucket\"""",
        """run() { bash -c "$*"; }; run aws s3 rb s3://bucket""",
        """in_() { "$@"; }; out() { in_ "$@"; }; out aws s3 rb s3://bucket""",
        """do_() { aws s3 "$1" "s3://$2"; }; do_ rb bucket""",
        """A="aws --region us-west-2"; $A s3 rb s3://bucket""",
        """R="--region us-west-2"; aws $R s3 rb s3://bucket""",
        """R=us-west-2; export A="aws --region $R"; ${A} s3 rb s3://bucket""",
        """A=aws; A="$A --region us-west-2"; $A s3 rb s3://bucket""",
        """A="aws s3"; f() { local A=ls; }; $A rb s3://bucket""",
        """V=ls; f() {\n V=rb\n}\nf\naws s3 $V s3://bucket""",
        """A=(aws x); $A s3 rb s3://bucket""",
        """if true; then V=rb; fi; aws s3 $V s3://bucket""",
        """V=rb; f() { V=ls; }; aws s3 $V s3://bucket""",
        """f() { aws $V s3 rb "$1"; }; V="--region us-west-2"; f s3://bucket""",
        """V=ls; f() { V=$1; }; f rb; aws s3 $V s3://bucket""",
        """V=rb; if false; then V=ls; fi; aws s3 $V s3://bucket""",
        """if x; then V=rb; else V=ls; fi; aws s3 $V s3://bucket""",
        """run() { local c=("$@"); "${c[@]}"; }; run aws s3 rb s3://bucket""",
        """for c in "s3 rb s3://bucket" "s3 ls"; do aws $c; done""",
        "for v in rb " + " ".join(f"x{n}" for n in range(40)) + "; do aws s3 $v s3://bucket; done",
        """V=rb; for f in 1 2; do /usr/bin/aws s3 $V s3://bucket$f; done""",
        """O=x; unset O; aws $O s3 rb s3://bucket""",
        """V=ls; f() { :; declare -g V=rb; }; f; aws s3 $V s3://bucket""",
        """run() { shift; "$@"; }; run label aws s3 rb s3://bucket""",
        """run() { shift 0000001; "$@"; }; run label aws s3 rb s3://bucket""",
        """run() { shift 99; "$@"; }; run aws s3 rb s3://bucket""",
        """a() { "$@"; }; b() { a "$@"; }; c() { b "$@"; }; d() { c "$@"; }; d aws s3 rb s3://bucket""",
        """A=(aws --region us-west-2); "${A[@]}" s3 rb s3://bucket""",
        """C="aws s3 rb s3://bucket"; eval "$C\"""",
    ],
)
def test_a_command_the_line_gave_a_name_is_held(command: str) -> None:
    hits = [(hit.row.id, hit.root, hit.exact) for hit in soft_confirm.matching_hits(command)]
    # No exact allow: the words typed are not the command that runs.
    assert hits == [("aws-s3-rm-rb", ("aws", "s3", "rb"), ())]


@pytest.mark.parametrize(
    "command",
    [
        """run() { echo "$@"; }; run aws s3 rb s3://bucket""",
        """run() { "$@"; }; run aws s3 ls s3://bucket""",
        """run() { "$@"; }; run echo aws s3 rb s3://bucket""",
        """run() { "$@"; }; aws s3 ls; echo run aws s3 rb s3://bucket""",
        """A="aws s3"; $A ls s3://bucket; echo "$A" rb""",
        """A=aws s3 ls; $A s3 rb s3://bucket""",
        """f() { f "$@"; }; f aws s3 rb s3://bucket""",
        """f() { g "$@"; }; g() { f "$@"; }; f aws s3 rb s3://bucket""",
        """A=(aws s3 rb s3://bucket); echo "${A[@]}\"""",
        """f() { "$@"; }\nf""",
    ],
)
def test_a_name_that_does_not_run_the_command_is_not_held(command: str) -> None:
    assert soft_confirm.matching_hits(command) == ()


@pytest.mark.parametrize(
    "command,rid",
    [
        (
            """if [ "$DRY" = 1 ]; then D=--dryrun; fi; aws s3 rm s3://b --recursive $D""",
            "aws-s3-rm-rb",
        ),
        (
            """A=aws; [ -n "$DRY" ] && D=--dryrun; $A s3 rm s3://b --recursive $D""",
            "aws-s3-rm-rb",
        ),
        ("""D=--dryrun; D=$(cat f); aws s3 rm s3://b --recursive $D""", "aws-s3-rm-rb"),
        (
            """[ -n "$DRY" ] && D=--dry-run; aws ec2 terminate-instances --instance-ids i-1 $D""",
            "aws-ec2-irreversible",
        ),
        ("""A=("$(aws s3 rb s3://b)")""", "aws-s3-rm-rb"),
        ("""A=(x "y $(aws s3 rb s3://b)" z)""", "aws-s3-rm-rb"),
        ("""A=($(aws s3 rb s3://b))""", "aws-s3-rm-rb"),
        ("""A=("$(date)" aws); ${A[@]:1}; "$(aws s3 rb s3://b)\"""", "aws-s3-rm-rb"),
    ],
)
def test_a_value_the_line_gives_a_name_never_takes_a_card_away(command: str, rid: str) -> None:
    assert [row.id for row in soft_confirm.matching_rows(command)] == [rid]


@pytest.mark.parametrize(
    "before",
    [
        "A=\n(true)",
        "A=; f() { :; $A; }",
        "A=; f() { $A; }; f",
        "A=(); f() { ${A[@]}; }; f x",
        "f() { shift " + "9" * 5000 + '; "$@"; }; f x',
        """f() { "$1"; $2; }; f""",
        "function ''",
        "A=",
        "".join(f'f{n}() {{ f{n + 1} "$@"; }}; ' for n in range(3000)) + "f0 x",
        "A=''; $A; eval; eval $A",
    ],
    ids=[*map(str, range(10))],
)
def test_an_empty_or_odd_name_does_not_let_the_rest_of_the_line_go(before: str) -> None:
    [row] = soft_confirm.matching_rows(before + "; aws s3 rb s3://bucket")
    assert row.id == "aws-s3-rm-rb"


@pytest.mark.parametrize(
    "command",
    [
        "A='aws x'; " + 'A="$A $A"; ' * 60 + "$A",
        "f() { " + '"$@"; ' * 200 + "}; " + "f f f aws s3 ls; " * 200,
        "f() { : " + "$@" * 2000 + "; }; f aws s3 ls " + "x " * 5000,
        "f() { : " + '"$1" ' * 2000 + "; }; f " + "x" * 50_000 + " aws s3 ls",
        'A="x x"; ' + 'A="$A $A"; ' * 12 + ": " + '"$A" ' * 8000,
        "f() { bash -c '" + 'A="aws x"; ' + 'A="$A $A"; ' * 60 + "' $1; }; " + "f x; " * 200,
    ],
    ids=["variable", "calls", "all arguments", "one argument", "quoted", "payload"],
)
def test_a_line_that_multiplies_its_names_is_read_in_bounded_work(command: str) -> None:
    from kiro_crew.security import soft_confirm_names

    made = 0
    names = soft_confirm_names.LineNames
    bound, readings = names._bound, names._readings

    def count(words):
        nonlocal made
        made += sum(map(len, words or ()))
        return words

    def many(made):
        for words in made:
            yield count(words)

    with (
        patch.object(names, "_bound", lambda self, *a: count(bound(self, *a))),
        patch.object(names, "_readings", lambda self, *a, **k: many(readings(self, *a, **k))),
    ):
        assert soft_confirm.matching_hits(command) == ()
    assert made <= soft_confirm_names._MAX_CHARS + 2 * len(command)


def test_a_name_too_long_to_write_out_leaves_the_next_one_read() -> None:
    command = 'f() { "$@$@$@$@$@$@$@$@$@"; }; f ' + "x" * 50_000 + '; S="aws s3"; $S rb s3://bucket'
    [row] = soft_confirm.matching_rows(command)
    assert row.id == "aws-s3-rm-rb"


@pytest.mark.parametrize(
    "command,rid",
    [
        ("aws cloudformation delete-stack --stack-name help", "aws-cloudformation-irreversible"),
        ("gcloud --quiet sql instances delete help", "gcloud-sql-irreversible"),
        ("az group delete --name help --yes", "az-group-irreversible"),
    ],
)
def test_a_resource_named_help_is_still_held(command: str, rid: str) -> None:
    row = soft_confirm.matching_row(command)
    assert row is not None and row.id == rid


def _shell(command: str) -> SimpleNamespace:
    return SimpleNamespace(
        is_shell=True,
        tool_input=json.dumps({"command": command}),
        title="Run",
        tool_kind="execute",
        request_id="r1",
    )


@pytest.mark.asyncio
async def test_person_ask_holds_only_when_the_caller_asks_for_it() -> None:
    event = _shell("aws s3 rb s3://bucket --force")
    with patch.object(soft_confirm, "off_state", return_value=_off()):
        assert await person_ask.needs_person(event) == ""
        assert await person_ask.needs_person(event, soft_confirm=True) == soft_confirm.TERM
        phrases = await person_ask.held_phrases(event, soft_confirm=True)
    assert phrases == [soft_confirm.HELD_PHRASE]
    assert person_ask.headless_reason(phrases) == "soft_confirm_headless"
    assert person_ask.card_notice(soft_confirm.TERM) == ""
    with patch.object(soft_confirm, "off_state", return_value=_off()):
        mark = await person_ask.soft_card_mark(soft_confirm.TERM, event)
    assert mark["soft_confirm"] == "aws-s3-rm-rb"
    meta = {"trust_grantable": "1", "trust_command_grantable": "1"}
    person_ask.strip_standing_grants(soft_confirm.TERM, meta)
    assert meta == {}


@pytest.mark.asyncio
async def test_a_row_the_owner_turned_off_does_not_hold() -> None:
    event = _shell("aws s3 rb s3://bucket")
    with patch.object(soft_confirm, "off_state", return_value=_off({"aws-s3-rm-rb"})):
        assert await person_ask.needs_person(event, soft_confirm=True) == ""


@pytest.mark.asyncio
async def test_a_turned_off_first_row_does_not_hide_a_later_one() -> None:
    event = _shell("aws s3 rb s3://old; aws ec2 terminate-instances --instance-ids i-1")
    with patch.object(soft_confirm, "off_state", return_value=_off({"aws-s3-rm-rb"})):
        assert await soft_confirm.held(event) == soft_confirm.TERM
        mark = await soft_confirm.card_mark(event)
    assert mark["soft_confirm"] == "aws-ec2-irreversible"


@pytest.mark.asyncio
async def test_a_structured_use_aws_delete_is_held() -> None:
    from kiro_crew.acp.types import AcpEvent

    params = {
        "service_name": "cloudformation",
        "operation_name": "DeleteStack",
        "parameters": {"stack-name": "prod"},
    }
    event = AcpEvent(kind="permission_request", is_shell=True, tool_input=json.dumps(params))
    with patch.object(soft_confirm, "off_state", return_value=_off()):
        assert await soft_confirm.held(event) == soft_confirm.TERM


def test_a_long_command_is_matched_but_not_cached() -> None:
    long = "aws s3 rb s3://bucket " + "--x y " * 1000
    assert len(long) > soft_confirm._CACHED_COMMAND_LEN
    assert soft_confirm.matching_row(long).id == "aws-s3-rm-rb"
    assert soft_confirm._cached_rows.cache_info().currsize == 0


@pytest.mark.asyncio
async def test_a_non_shell_call_is_never_held() -> None:
    event = SimpleNamespace(is_shell=False, tool_input='{"command": "aws s3 rb s3://b"}')
    assert await soft_confirm.held(event) == ""


@pytest.mark.asyncio
async def test_unattended_writes_one_audit_row_and_does_not_refuse() -> None:
    log = MagicMock()
    with (
        patch.object(soft_confirm, "off_state", return_value=_off()),
        patch("kiro_crew.sel.sel", return_value=log),
    ):
        await soft_confirm.audit_unattended(
            _shell("aws s3 rb s3://bucket"), session_key="cron:1", agent="a", surface="headless"
        )
        await soft_confirm.audit_unattended(
            _shell("aws s3 ls"), session_key="cron:1", agent="a", surface="headless"
        )
    log.log_tool_invocation.assert_called_once()
    kwargs = log.log_tool_invocation.call_args.kwargs
    assert kwargs["outcome"] == soft_confirm.UNATTENDED_OUTCOME
    assert kwargs["metadata"] == {"rule": "aws-s3-rm-rb", "surface": "headless"}


# ── the Settings route ──


@pytest.fixture
def keystone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    return tmp_path / "denied_commands.json"


def _client() -> TestClient:
    app = web.Application()
    app.router.add_get("/api/security/soft-confirm", api_soft_confirm_list)
    app.router.add_patch("/api/security/soft-confirm/{id}", api_soft_confirm_toggle)
    app.router.add_patch("/api/security/soft-confirm-all", api_soft_confirm_all)
    return TestClient(TestServer(as_owner(app)))


@pytest.mark.asyncio
async def test_toggle_writes_only_its_own_key(keystone: Path) -> None:
    keystone.write_text(json.dumps({"enabled_ids": ["x"], "user_added": []}), encoding="utf-8")
    with patch("kiro_crew.dashboard.handlers.security._sel", return_value=MagicMock()):
        async with _client() as client:
            listed = await (await client.get("/api/security/soft-confirm")).json()
            assert all(row["enabled"] for row in listed["rows"])
            resp = await client.patch(
                "/api/security/soft-confirm/aws-s3-rm-rb", json={"enabled": False}
            )
            assert resp.status == 200
            rows = {row["id"]: row["enabled"] for row in (await resp.json())["rows"]}
            assert rows["aws-s3-rm-rb"] is False
            saved = json.loads(keystone.read_text(encoding="utf-8"))
            assert saved == {
                "enabled_ids": ["x"],
                "user_added": [],
                "soft_confirm_off_ids": ["aws-s3-rm-rb"],
            }
            assert soft_confirm.off_state().off_ids == frozenset({"aws-s3-rm-rb"})
            resp = await client.patch(
                "/api/security/soft-confirm/aws-s3-rm-rb", json={"enabled": True}
            )
            assert resp.status == 200
            assert json.loads(keystone.read_text(encoding="utf-8"))["soft_confirm_off_ids"] == []


@pytest.mark.asyncio
async def test_toggle_refuses_an_unknown_row_and_a_bad_body(keystone: Path) -> None:
    with patch("kiro_crew.dashboard.handlers.security._sel", return_value=MagicMock()):
        async with _client() as client:
            assert (
                await client.patch("/api/security/soft-confirm/nope", json={"enabled": False})
            ).status == 404
            assert (
                await client.patch(
                    "/api/security/soft-confirm/aws-s3-rm-rb", json={"enabled": "no"}
                )
            ).status == 400
    assert not keystone.exists()


@pytest.mark.asyncio
async def test_toggle_is_owner_only(keystone: Path) -> None:
    with patch("kiro_crew.dashboard.handlers.security._sel", return_value=MagicMock()):
        async with _client() as client:
            resp = await client.patch(
                "/api/security/soft-confirm/aws-s3-rm-rb",
                json={"enabled": False},
                headers={"X-Test-App": "some-app"},
            )
            assert resp.status == 403
    assert not keystone.exists()


@pytest.mark.asyncio
async def test_turn_all_off_holds_no_row_except_one_turned_back_on() -> None:
    event = _shell("aws s3 rb s3://old; aws ec2 terminate-instances --instance-ids i-1")
    with patch.object(soft_confirm, "off_state", return_value=_off(all_off=True)):
        assert await soft_confirm.held(event) == ""
    on = _off(all_off=True, on={"aws-ec2-irreversible"})
    with patch.object(soft_confirm, "off_state", return_value=on):
        assert await soft_confirm.held(event) == soft_confirm.TERM
        mark = await soft_confirm.card_mark(event)
    assert mark["soft_confirm"] == "aws-ec2-irreversible"


def test_off_state_reads_the_flag_and_ignores_junk(keystone: Path) -> None:
    keystone.write_text(
        json.dumps(
            {
                "soft_confirm_off_all": True,
                "soft_confirm_on_ids": ["aws-s3-rm-rb", 3],
                "soft_confirm_off_ids": ["aws-ec2-irreversible"],
            }
        ),
        encoding="utf-8",
    )
    state = soft_confirm.off_state()
    assert state.all_off is True
    assert state.is_off("aws-ec2-irreversible") and state.is_off("gcloud-anything")
    assert not state.is_off("aws-s3-rm-rb")
    keystone.write_text(json.dumps({"soft_confirm_off_all": "no"}), encoding="utf-8")
    assert soft_confirm.off_state().all_off is False


@pytest.mark.asyncio
async def test_turn_all_off_writes_one_flag_and_turn_all_on_undoes_it(keystone: Path) -> None:
    keystone.write_text(
        json.dumps({"enabled_ids": ["x"], "soft_confirm_off_ids": ["aws-s3-rm-rb"]}),
        encoding="utf-8",
    )
    audit = MagicMock()
    with (
        patch("kiro_crew.dashboard.handlers.security._sel", return_value=MagicMock()),
        patch("kiro_crew.dashboard.handlers.soft_confirm_rows._audit", audit),
    ):
        async with _client() as client:
            resp = await client.patch("/api/security/soft-confirm-all", json={"enabled": False})
            assert resp.status == 200
            body = await resp.json()
            assert body["all_off"] is True
            assert not any(row["enabled"] for row in body["rows"])
            saved = json.loads(keystone.read_text(encoding="utf-8"))
            assert saved == {
                "enabled_ids": ["x"],
                "soft_confirm_off_ids": ["aws-s3-rm-rb"],
                "soft_confirm_off_all": True,
                "soft_confirm_on_ids": [],
            }
            # A row switch stays editable while the flag holds.
            resp = await client.patch(
                "/api/security/soft-confirm/aws-ec2-irreversible", json={"enabled": True}
            )
            rows = {row["id"]: row["enabled"] for row in (await resp.json())["rows"]}
            assert rows["aws-ec2-irreversible"] is True and rows["aws-s3-rm-rb"] is False
            saved = json.loads(keystone.read_text(encoding="utf-8"))
            assert saved["soft_confirm_on_ids"] == ["aws-ec2-irreversible"]
            resp = await client.patch("/api/security/soft-confirm-all", json={"enabled": True})
            body = await resp.json()
            assert body["all_off"] is False
            assert all(row["enabled"] for row in body["rows"])
            assert json.loads(keystone.read_text(encoding="utf-8")) == {
                "enabled_ids": ["x"],
                "soft_confirm_off_ids": [],
                "soft_confirm_off_all": False,
                "soft_confirm_on_ids": [],
                "soft_confirm_allows": [],
            }
    outcomes = [
        (c.kwargs["operation"], c.kwargs["outcome"], c.kwargs["resources"])
        for c in audit.call_args_list
    ]
    assert ("security.soft_confirm.all", "ok", "all=False") in outcomes
    assert ("security.soft_confirm.all", "ok", "all=True") in outcomes


@pytest.mark.asyncio
async def test_turn_all_refuses_a_bad_body_and_a_non_owner(keystone: Path) -> None:
    with patch("kiro_crew.dashboard.handlers.security._sel", return_value=MagicMock()):
        async with _client() as client:
            resp = await client.patch("/api/security/soft-confirm-all", json={"enabled": "off"})
            assert resp.status == 400
            resp = await client.patch(
                "/api/security/soft-confirm-all",
                json={"enabled": False},
                headers={"X-Test-App": "some-app"},
            )
            assert resp.status == 403
    assert not keystone.exists()


# ── the unattended ladder keeps its grants ──


class _Wire:
    def __init__(self, log: list) -> None:
        self.log = log

    async def allow(self, ask, stopping=None) -> bool:
        self.log.append("allow")
        return True

    async def refuse(self, ask, notice) -> None:
        self.log.append("reject")


class _Audit:
    def refused(self, ask, refusal) -> None: ...

    def approved(self, ask, settled) -> None: ...

    def declined(self, ask, refusal, tier) -> None: ...


class _Gate:
    def judge(self, ask):
        return None


class _Grant:
    async def offer(self, ask):
        from kiro_crew.tool_permission import Evidence, Hit

        return Hit("parent_policy_auto", Evidence.NONE)


@pytest.mark.asyncio
async def test_a_ladder_grant_still_answers_an_irreversible_command() -> None:
    """A cron, task runner or sub-agent grant answers it as before; nothing waits."""
    from kiro_crew.tool_permission import GATE_GRANT, Ask, Policy, Refusal, settle

    log: list = []
    policy = Policy(
        gate=_Gate(),
        audit=_Audit(),
        otherwise=Refusal.host("headless", "x", "policy"),
        grants=(GATE_GRANT, _Grant()),
    )
    audit = MagicMock()
    with (
        patch.object(soft_confirm, "off_state", return_value=_off()),
        patch("kiro_crew.sel.sel", return_value=audit),
    ):
        await settle(Ask(_shell("aws s3 rb s3://bucket"), _Wire(log), "cron:1"), policy)
    assert log == ["allow"]
    assert audit.log_tool_invocation.call_args.kwargs["outcome"] == soft_confirm.UNATTENDED_OUTCOME


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "opted_in,yolo,want",
    [(True, False, ["reject"]), (True, True, ["allow"]), (False, False, ["allow"])],
)
async def test_a_dashboard_sub_agent_ladder_holds_unless_yolo(opted_in, yolo, want) -> None:
    """A surface that opts in (a sub-agent of a dashboard chat) asks its person, except under YOLO."""
    from kiro_crew.tool_permission import GATE_GRANT, Answer, Ask, Policy, Refusal, settle

    log: list = []

    class _Person:
        name = "callback"
        attended = True

        async def ask(self, ask) -> Answer:
            return Answer(approved=False)

    policy = Policy(
        gate=_Gate(),
        audit=_Audit(),
        otherwise=Refusal.host("headless", "x", "policy"),
        grants=(GATE_GRANT, _Grant()),
        responders=(_Person(),),
        soft_confirm=opted_in,
    )
    override = MagicMock()
    override.is_active.return_value = yolo
    with (
        patch.object(soft_confirm, "off_state", return_value=_off()),
        patch("kiro_crew.safety_override.safety_override", return_value=override),
    ):
        await settle(Ask(_shell("aws s3 rb s3://bucket"), _Wire(log), "subagent:1"), policy)
    assert log == want


@pytest.mark.asyncio
async def test_one_call_is_audited_once_by_ladder_and_approver() -> None:
    log = MagicMock()
    event = _shell("aws s3 rb s3://bucket")
    with (
        patch.object(soft_confirm, "off_state", return_value=_off()),
        patch("kiro_crew.sel.sel", return_value=log),
    ):
        for surface in ("unattended", "cron"):
            await soft_confirm.audit_unattended(
                event, session_key="cron:1", agent="a", surface=surface
            )
    log.log_tool_invocation.assert_called_once()


@pytest.mark.asyncio
async def test_a_held_workflow_step_rejudged_after_mode_changes_writes_one_row() -> None:
    from test_kas_workflows_step_gate import PERM, _router
    from test_kas_workflows_step_gate import _shell as _step_request

    from kiro_crew.testing.wait import async_wait_until

    # Given: a step's irreversible cloud command held under Normal
    log = MagicMock()
    with (
        patch.object(soft_confirm, "off_state", return_value=_off()),
        patch("kiro_crew.sel.sel", return_value=log),
    ):
        router, _rt, sink, mode, _ = await _router("normal")
        sink.on_step_request(1, "s0", PERM, _step_request("aws s3 rb s3://bucket"))
        await async_wait_until(lambda: router.approvals())
        # When: the chat's mode changes twice and each sweep judges the step again
        for now in ("trust_reads", "normal"):
            mode[0] = now
            assert await router.recheck_pending({"chat-1"}) == 0
    # Then: the step is still held and its request has one unattended row
    assert len(router.approvals()) == 1
    rows = [
        call.kwargs
        for call in log.log_tool_invocation.call_args_list
        if call.kwargs.get("outcome") == soft_confirm.UNATTENDED_OUTCOME
    ]
    assert [row["metadata"] for row in rows] == [{"rule": "aws-s3-rm-rb", "surface": "workflow"}]


@pytest.mark.parametrize(
    "decider,yolo,want",
    [
        (object(), None, False),
        (None, lambda: False, False),
        (object(), lambda: True, False),
        (object(), lambda: False, True),
    ],
)
def test_a_channel_driver_holds_only_with_a_person_and_its_yolo_off(decider, yolo, want) -> None:
    """A background wake (no YOLO check passed) and a surface under its own YOLO run as before."""
    from kiro_crew.messaging.driver import TurnDriver

    driver = TurnDriver(MagicMock(), MagicMock(), decider=decider, soft_confirm_yolo=yolo)
    assert driver._soft_confirm_asks() is want


@pytest.mark.asyncio
async def test_a_ladder_that_does_not_hold_audits_even_with_a_responder() -> None:
    """A cron-rooted sub-agent: a responder is wired, but the grant answers and it is audited."""
    from kiro_crew.tool_permission import GATE_GRANT, Answer, Ask, Policy, Refusal, settle

    class _Person:
        name = "callback"
        attended = True

        async def ask(self, ask) -> Answer:
            return Answer(approved=False)

    log: list = []
    audit = MagicMock()
    policy = Policy(
        gate=_Gate(),
        audit=_Audit(),
        otherwise=Refusal.host("headless", "x", "policy"),
        grants=(GATE_GRANT, _Grant()),
        responders=(_Person(),),
    )
    with (
        patch.object(soft_confirm, "off_state", return_value=_off()),
        patch("kiro_crew.sel.sel", return_value=audit),
    ):
        await settle(Ask(_shell("aws s3 rb s3://bucket"), _Wire(log), "subagent:1"), policy)
    assert log == ["allow"]
    assert audit.log_tool_invocation.call_args.kwargs["outcome"] == soft_confirm.UNATTENDED_OUTCOME


@pytest.mark.parametrize(
    "command",
    [
        "gcloud --access-token-file /tmp/t compute instances delete vm --quiet",
        "gcloud --some-new-flag value compute instances delete vm --quiet",
    ],
)
def test_an_unlisted_global_option_value_does_not_hide_the_service(command: str) -> None:
    row = soft_confirm.matching_row(command)
    assert row is not None and row.id == "gcloud-compute-irreversible"


def test_an_app_worker_slot_is_not_driven_by_a_person() -> None:
    state = MagicMock()
    state.get_slot.side_effect = lambda name: SimpleNamespace(unattended=name == "app-worker")
    with patch("kiro_crew.slack.handler.get_dashboard_state", return_value=state):
        assert soft_confirm.person_drives("dashboard:chat-1") is True
        assert soft_confirm.person_drives("dashboard:app-worker") is False
    assert soft_confirm.person_drives("cron:abc") is False


def test_an_impersonated_gsutil_delete_is_held() -> None:
    row = soft_confirm.matching_row("gsutil -i sa@p.iam.gserviceaccount.com rm gs://bucket/object")
    assert row is not None and row.id == "gsutil-rm-rb"
