"""An ``aws login`` profile (an AWS project): what Kiro Crew knows about it and says.

AWS's new sign-up signs a local tool in with ``aws login``, which writes a
``login_session`` line into the profile. Such a profile is kind ``login``:

* AWS Control's Reconnect offers ``aws login --profile <name>``, as display text;
* the project pill says ``expired`` when its sign-in ran out;
* every sign-in hint names ``aws login`` beside SSO and ada;
* the ``[AWS ACCESS]`` note tells an agent to hand the command over and never to
  ask for the sign-in code in a chat;
* the user docs say the same.

A profile that was ``sso``, ``credential-process`` or ``other``, and a name outside
the profile charset, keep the answers they had.

Nothing here runs the AWS CLI: ``engine.run_aws`` is a fake that answers
``aws configure get <setting>`` from a table, and the identity probe is a stub.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest import mock
from unittest.mock import AsyncMock

import pytest
from aws_control_app_helpers import (  # noqa: F401 -- fixtures are used by name
    _fresh_snapshot,
    _payload,
    _registered,
    _request,
)

from kiro_crew import aws_consent
from kiro_crew import deny_guidance as dg
from kiro_crew.apps import aws_cli_sdk
from kiro_crew.apps.builtins.aws_control.backend import accounts as accounts_mod
from kiro_crew.apps.builtins.aws_control.backend import routes as routes_mod
from kiro_crew.aws_vend import identity, resolve
from kiro_crew.context_assembly import aws_access
from kiro_crew.dashboard.handlers import aws_project_profile as pill

PROFILE = "proj"
_DOCS = Path(__file__).resolve().parents[1] / "src" / "kiro_crew" / "docs"

LOGIN = {"login_session": "arn:aws:iam::111122223333:user/someone", "region": "us-east-2"}
SSO = {"sso_session": "my-sso"}
LEGACY_SSO = {"sso_start_url": "https://example-org.awsapps.com/start"}
PROCESS = {"credential_process": "/usr/local/bin/tool"}
STATIC_KEYS = {"region": "us-east-1"}


def _fake_cli(settings: dict[str, str]):
    """A ``run_aws`` that answers ``configure get`` from *settings*, and what it was asked."""
    asked: list[tuple[str, str]] = []

    def run_aws(args: list[str], profile: str, timeout: int = 30):
        assert args[:2] == ["configure", "get"] and len(args) == 3, args
        asked.append((profile, args[2]))
        value = settings.get(args[2], "")
        return (0, f"{value}\n", "") if value else (1, "", "not set")

    return mock.patch.object(accounts_mod.engine, "run_aws", side_effect=run_aws), asked


def _kind(settings: dict[str, str], name: str = PROFILE) -> str:
    cli, _asked = _fake_cli(settings)
    with cli:
        return asyncio.run(accounts_mod.classify_profile(name))


def _pill_status(settings: dict[str, str]) -> str:
    """The pill's word for a bound profile whose identity probe fails."""
    cli, _asked = _fake_cli(settings)
    probe = AsyncMock(return_value=aws_consent.Identity(ok=False, detail="expired"))
    with cli, mock.patch.object(aws_consent, "probe_identity", probe):
        return asyncio.run(pill._profile_status(PROFILE))


def _reconnect_plan_route(settings: dict[str, str]) -> tuple[dict, list[tuple[str, str]]]:
    """What ``GET /profiles/proj/reconnect-plan`` answers the owner, and the CLI asks."""
    registry = {
        "version": 2,
        "default": "",
        "profiles": [
            {"name": PROFILE, "region": "us-east-2", "account": "", "verified_at": "", "note": ""}
        ],
    }
    cli, asked = _fake_cli(settings)
    with (
        mock.patch.object(routes_mod, "is_app_enabled", return_value=True),
        mock.patch.object(routes_mod.deploy_profiles, "load_registry", return_value=registry),
        cli,
    ):
        resp = asyncio.run(
            _registered()[("GET", "/profiles/{name}/reconnect-plan")](  # type: ignore[operator]
                _request("GET", f"/profiles/{PROFILE}/reconnect-plan", match_info={"name": PROFILE})
            )
        )
    assert resp.status == 200
    return _payload(resp), asked


# The profile kind, Reconnect and the pill


def test_an_aws_login_profile_is_kind_login_with_its_command_and_an_expired_pill():
    """The named case: ``configure get login_session`` answers for ``proj``."""
    plan, asked = _reconnect_plan_route(LOGIN)

    assert plan == {"method": "terminal", "kind": "login", "command": "aws login --profile proj"}
    # Setting names only, under the profile's own name: the value is never kept.
    assert asked == [
        (PROFILE, "sso_session"),
        (PROFILE, "sso_start_url"),
        (PROFILE, "credential_process"),
        (PROFILE, "login_session"),
    ]
    assert _pill_status(LOGIN) == "expired"


@pytest.mark.parametrize(
    ("settings", "kind", "command", "status"),
    [
        (SSO, "sso", "aws sso login --profile proj", "expired"),
        (LEGACY_SSO, "sso", "aws sso login --profile proj", "expired"),
        (
            PROCESS,
            "credential-process",
            "aws sts get-caller-identity --profile proj",
            "unavailable",
        ),
        (STATIC_KEYS, "other", "aws configure --profile proj", "unavailable"),
        # A profile that holds an earlier kind's setting as well keeps that kind.
        ({**SSO, **LOGIN}, "sso", "aws sso login --profile proj", "expired"),
        (
            {**PROCESS, **LOGIN},
            "credential-process",
            "aws sts get-caller-identity --profile proj",
            "unavailable",
        ),
    ],
    ids=["sso", "legacy-sso", "credential-process", "static-keys", "sso+login", "process+login"],
)
def test_every_other_profile_keeps_its_answer(settings, kind, command, status):
    assert _kind(settings) == kind
    assert accounts_mod.reconnect_plan(kind, PROFILE)["command"] == command
    assert _pill_status(settings) == status


@pytest.mark.parametrize("name", ["bad name", "a;b", "$(id)", ""])
def test_a_name_outside_the_profile_charset_is_never_asked_about_or_shown(name):
    cli, asked = _fake_cli(LOGIN)
    with cli:
        kind = asyncio.run(accounts_mod.classify_profile(name))

    assert kind == "other"
    assert asked == []
    assert accounts_mod.reconnect_plan("login", name) == {
        "method": "terminal",
        "kind": "other",
        "command": "",
    }


def test_a_profile_named_like_a_secret_is_redacted_in_the_login_command():
    """The charset admits the shape of a token; the command is display text."""
    from redaction_structured_cases import github_classic

    named_like_a_key = github_classic(seed=131)
    assert aws_consent._PROFILE_RE.match(named_like_a_key), "the name must pass the charset"
    command = accounts_mod.reconnect_plan("login", named_like_a_key)["command"]

    assert command.startswith("aws login --profile ")
    assert named_like_a_key not in command


def test_an_app_may_read_the_login_session_setting_and_still_no_key():
    """The App Kit AWS CLI seam lets the app repository's copy make the same read."""
    assert aws_cli_sdk.args_refusal(["configure", "get", "login_session"]) == ""
    for key in ("aws_secret_access_key", "aws_session_token", "aws_access_key_id"):
        assert (
            aws_cli_sdk.args_refusal(["configure", "get", key]) == aws_cli_sdk.OPERATION_NOT_ALLOWED
        )


# The sign-in hints


def test_every_sign_in_hint_names_aws_login(tmp_path, monkeypatch, capsys):
    from kiro_crew import cli_doctor

    assert "`aws login`" in resolve.OWNER_STEP
    assert "ada, SSO or" in resolve.OWNER_STEP
    # The card is plain text, so the command is named without code marks.
    assert "ada, SSO or aws login" in identity.SIGN_IN_STEP
    assert "`" not in identity.SIGN_IN_STEP

    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(cli_doctor, "_credential_vendor_line", lambda: "")
    issues: list[str] = []
    cli_doctor._doctor_credentials(issues)
    out = " ".join(capsys.readouterr().out.split())
    assert "no ~/.aws config" in out
    assert "`aws configure sso`, `aws login`" in out
    assert "`aws configure` in your own terminal" in out
    assert issues == []


# What an agent is told


def test_the_note_tells_an_agent_to_hand_the_sign_in_over_and_ask_for_no_code():
    line = dg.AWS_PROJECT_LOGIN_LINE
    note = aws_access.note_text()

    assert "`aws login`" in line
    assert "```run-yourself" in line
    # The flag follows the profile that ran out: the owner's terminal has no
    # AWS_PROFILE of the chat's, so a bare command would sign the default one in.
    assert "the profile flag naming the profile that needs the sign-in" in line
    assert "unless it is the default one" in line
    assert "`--remote` when this host has no browser" in line
    assert "never ask for it in a chat" in line
    # It follows the hand-out line, and the bound-folder sentence still comes last,
    # in the whole note and in the one a chat with the access tool gets.
    assert note.index(dg.AWS_HANDOUT_LINE) < note.index(line)
    for text in (aws_access.note_text, aws_access.chat_note):
        assert text().rstrip("\n").endswith(line)
        assert text(bound_folders=True).startswith(text().rstrip("\n"))


def test_the_sign_in_line_reaches_only_the_note_and_the_conductor_line():
    """A Bot's own chat hands AWS work to its worker; a refusal is about a file read.

    A dispatch-only conductor talks to the owner, so it hands the sign-in over too.
    """
    line = dg.AWS_PROJECT_LOGIN_LINE

    assert line in aws_access.conductor_note()
    assert line not in aws_access.bot_note()
    assert line not in aws_access.subagent_line()
    assert all(line not in text for text in dg.REMEDIATION.values())
    assert dg.REMEDIATION[dg.DENY_CLASS_AWS_CREDENTIAL].endswith(dg.AWS_HANDOUT_LINE)


# The user docs


def test_the_docs_name_aws_login_and_say_who_types_the_code():
    config = " ".join((_DOCS / "configuration.md").read_text(encoding="utf-8").split())
    blocked = " ".join((_DOCS / "blocked-commands.md").read_text(encoding="utf-8").split())

    assert "IAM keys, SSO, `credential_process` or `aws login`" in config
    assert "**AWS project login.**" in config
    for said in (
        "`aws login --profile <name>`",
        "add `--remote`",
        "`aws configure set region <region> --profile <name>`",
        "One profile per project",
        "at most 12 hours",
        "After 90 days",
        "never to ask for the code in a chat",
    ):
        assert said in config, said
    assert "never to ask for the sign-in code in a chat" in blocked
    assert "(configuration.md#an-aws-profile-per-project)" in blocked
    assert "### An AWS profile per project" in (_DOCS / "configuration.md").read_text("utf-8")
