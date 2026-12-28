"""An ``aws login`` profile (an AWS project): what Kiro Crew knows about it and says.

AWS's new sign-up signs a local tool in with ``aws login``, which writes a
``login_session`` line into the profile. Kiro Crew's own side of that:

* an app may read that setting's name and still no key;
* every sign-in hint names ``aws login`` beside SSO and ada;
* the ``[AWS ACCESS]`` note tells an agent to hand the command over and never to
  ask for the sign-in code in a chat;
* the user docs say the same.

The project pill's word for a sign-in that ran out is pinned in
``test_aws_project_profile_api.py``. Nothing here runs the AWS CLI.
"""

from __future__ import annotations

from pathlib import Path

from kiro_crew import deny_guidance as dg
from kiro_crew.apps import aws_cli_sdk
from kiro_crew.aws_vend import identity, resolve
from kiro_crew.context_assembly import aws_access

_DOCS = Path(__file__).resolve().parents[1] / "src" / "kiro_crew" / "docs"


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
