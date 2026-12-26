"""Login text from the box carries no terminal control codes into the URL or the CLI.

``parse_login_output`` picks the URL the CLI prints and opens in the local
browser, and ``_box_refusal_error`` is the text the CLI prints when the box
refuses. Both come from the remote box, so a control character there must not
reach the browser launch or the user's terminal. Plain text is unchanged.
"""

from __future__ import annotations

import pytest

from kiro_crew.cloud import login
from kiro_crew.terminal_safe import holds_control

DEVICE = "https://device.sso.us-east-1.amazonaws.com/"
COMPLETE = "https://device.sso.us-east-1.amazonaws.com/?user_code=WXYZ-1234"


@pytest.mark.parametrize(
    "inject",
    ["\x1b]52;c;ZWNobyBwd25lZA==\x07", "\x1b[2J\x1b[H", "\x9b31m", "\x07", "\x7f"],
)
def test_control_codes_inside_the_url_are_not_kept(inject: str) -> None:
    text = (
        f"Open this URL: {DEVICE}\n"
        f"Or go straight to {COMPLETE}{inject}&x=1\n"
        "Code: WXYZ-1234\n"
    )
    prompt = login.parse_login_output(text)
    assert prompt.url == COMPLETE
    assert not holds_control(prompt.url)
    assert prompt.code == "WXYZ-1234"


def test_box_refusal_text_loses_control_codes() -> None:
    out = (
        f"{login.vault.ROUTE_UNKNOWN_SENTINEL}\n"
        "the box could not read its route\x1b]0;owned\x07\n"
        "\x1b[31mrun kirocrew cloud connect\x1b[0m\n"
    )
    error = login._box_refusal_error(out)
    assert not holds_control(error)
    assert error == "the box could not read its route\nrun kirocrew cloud connect"


def test_user_code_url_is_still_preferred() -> None:
    prompt = login.parse_login_output(f"{DEVICE}\n{COMPLETE}\ncode: WXYZ-1234\n")
    assert prompt.url == COMPLETE and prompt.code == "WXYZ-1234"


def test_identity_center_start_url_on_any_host_still_parses() -> None:
    url = "https://my-team.awsapps.com/start/#/device?user_code=ABCD-EFGH"
    prompt = login.parse_login_output(f"Open {url} to sign in.\n")
    assert prompt.url == url


def test_plain_box_refusal_text_is_verbatim() -> None:
    out = (
        "noise before\n"
        f"{login.vault.NO_SIGNIN_PROGRAM_SENTINEL}\n"
        "This box has no kiro-cli and is not on the KAS bundle route.\n"
        "Install kiro-cli, then retry: `kirocrew cloud login`.\n"
    )
    assert login._box_refusal_error(out) == (
        "This box has no kiro-cli and is not on the KAS bundle route.\n"
        "Install kiro-cli, then retry: `kirocrew cloud login`."
    )


def test_url_with_trailing_punctuation_is_unchanged() -> None:
    prompt = login.parse_login_output(f"Visit {COMPLETE}.\n")
    assert prompt.url == COMPLETE
