"""A credential given as its own ``args`` element refuses the export.

Two places read an MCP server's ``args`` for a credential: ``mcp_candidates`` when the
plan is written, which marks the server blocked, and ``_clean_mcp_server`` when the bundle
is built, which refuses because that field cannot be stripped without breaking the server.
Both read the JSON text of the list, where a flag and its value are separate strings with
``", "`` between them, and the detectors need the label next to the value. So
``["--token=<value>"]`` is caught, and ``["--token", "<value>"]``, the usual way to write
an argv, needs a second view.

Both places also scan each option together with the word after it. These tests pin both
directions at each place: the two-element form answers like the one-element form, and
args with no credential read exactly as before.

One kind of value is not read with its option: a reference to where the secret lives
(``env:GITHUB_TOKEN``, a keychain item, a secret file, a CI secrets expression). The
refusal asks the owner for exactly that, so the last tests here pin that it exports
split in two, and that a key written after such a prefix does not.
"""

from __future__ import annotations

import json
import os
import pathlib

import pytest

from .test_producer import load_build, make_crew, sign_plan

_posix_only = pytest.mark.skipif(
    os.name != "posix",
    reason="the crew bundle builder is POSIX-only; guarded off on platforms without an "
    "atomic no-follow primitive (Windows). See the POSIX-only entry guard.",
)

# Built at run time and plainly not a real credential: 32 hex characters is the shape of
# the value in the report, and no source line here carries it next to a label.
_DUMMY = "0123456789abcdef" * 2
# A value that holds a space and starts with a short word. The detectors end a value at
# a space, so only the shell-quoted reading of the pair sees it whole.
_SPACED = "ab 12cd34ef56"
# A value with no credential shape of its own. Only its label marks it, and the detector
# for these labels wants ``=`` or ``:`` after the label, never a space.
_UUID = "3f2b8c1e-9a4d-4e7b-8c21-5d6f7a8b9c0d"
# The example secret from AWS's own documentation, so nothing here is a real credential.
_DOC_SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"


def _clean(args: object) -> dict:
    mod = load_build()
    return mod._clean_mcp_server("gh", {"command": "npx", "args": args}, [])


def _refused(args: list) -> bool:
    """Whether the build refuses a server with these ``args``."""
    mod = load_build()
    try:
        mod._clean_mcp_server("gh", {"command": "npx", "args": args}, [])
    except mod.ExportRefused:
        return True
    return False


def _blocked(args: list) -> bool:
    """Whether the plan marks a server with these ``args`` blocked."""
    return bool(_plan_entry(args).blocked)


@pytest.mark.parametrize(
    "args",
    [
        ["-y", "@acme/mcp-server", "--token", _DUMMY],
        ["--password", _DUMMY],
        ["--api-key", _DUMMY],
        ["--user", "someone", "--token", _DUMMY, "--verbose"],
        ["--password", _SPACED],
        ["--SessionToken", _UUID],
    ],
    ids=[
        "token",
        "password",
        "api-key",
        "between-other-flags",
        "value-with-a-space",
        "label-that-needs-an-equals-sign",
    ],
)
def test_a_credential_in_its_own_element_refuses(args: list) -> None:
    mod = load_build()
    with pytest.raises(mod.ExportRefused) as caught:
        mod._clean_mcp_server("gh", {"command": "npx", "args": args}, [])
    message = str(caught.value)
    assert "'gh'" in message and "'args'" in message, message
    assert "env var" in message, message
    assert (
        _DUMMY not in message and _SPACED not in message
    ), "the refusal must not print the value it found"


@pytest.mark.parametrize(
    "value",
    [
        _DUMMY,
        "ab\n12cd34ef56",
        "a\\b12345678cd",
        "`whoami`12345678",
        "caf\u00e9-pass-12345",
    ],
    ids=["hex", "line-break", "backslash", "backtick", "non-ascii"],
)
@pytest.mark.parametrize("flag", ["--password", "--token", "--SessionToken"])
def test_the_two_element_form_is_caught_wherever_the_one_element_form_is(
    flag: str, value: str
) -> None:
    """The rule this change keeps: splitting ``--flag=value`` in two must not hide it.

    Stated against the one-element form rather than as a list of verdicts, because what
    the detectors make of a value is theirs to decide. Each value here is one the
    one-element form refuses, which the first assertion checks so no row passes idly.
    """
    one, two = [f"{flag}={value}"], [flag, value]
    assert _refused(one) and _blocked(one), "the control: the one-element form is caught"
    assert _refused(two), "the build must refuse the two-element form too"
    assert _blocked(two), "the plan must block the two-element form too"


@pytest.mark.parametrize(
    ("flag", "value", "caught"),
    [
        ("--SessionToken", _UUID, True),
        ("--SecretAccessKey", "abc123", True),
        ("--aws_secret_access_key", _DOC_SECRET, True),
        ("--token", _DUMMY, True),
        ("--token", _UUID, True),
        ("--api-key", _UUID, True),
        ("--password", "--verbose", True),
        ("--aws-session-token", _UUID, False),
        ("--token", "${GITHUB_TOKEN}", False),
        ("--token-file", "/run/secrets/token", False),
        ("--token-env", "GITHUB_TOKEN", False),
        ("--secret-name", "prod/db", False),
        ("--key", "/etc/ssl/private/server.key", False),
        ("--auth", "none", False),
        ("--port", "8080", False),
        ("--title", "My Dog Project", False),
        ("--db-path", "/var/lib/x/y.db", False),
        ("--url", "https://api.example.com/v1", False),
        ("--ssh-ed25519", "enabled", False),
        ("--allow-ssh-rsa", "yes", False),
        ("--api-key", "{env:OPENAI_API_KEY}", False),
        ("--password", "getpass()", False),
    ],
)
def test_an_option_and_its_value_answer_as_their_one_element_form(
    flag: str, value: str, caught: bool
) -> None:
    """Both directions, pair by pair: split in two, a pair answers as ``--flag=value`` does.

    ``caught`` is the answer the one-element form gets, which this change does not touch;
    it is asserted so a row cannot agree with itself by being wrong twice. A pair that form
    lets through must stay includable in two elements, and one it refuses must not.
    """
    one, two = [f"{flag}={value}"], [flag, value]
    assert (_refused(one), _blocked(one)) == (caught, caught), "the one-element control"
    assert _refused(two) is caught
    assert _blocked(two) is caught


@pytest.mark.parametrize(
    "args",
    [
        ["SessionToken", _UUID],
        ["token", _DUMMY],
        ["--token=", _DUMMY],
        ["-H", "Authorization", f"Bearer {_DUMMY}"],
    ],
    ids=[
        "first-word-not-an-option",
        "bare-label",
        "flag-ending-in-equals",
        "header-name-split-from-its-value",
    ],
)
def test_only_an_option_is_read_with_the_word_after_it(args: list) -> None:
    """What is not joined: these read as they did, at the plan and at the build."""
    assert _clean(args) == {"command": "npx", "args": args}
    assert _plan_entry(args).blocked == ""


def test_the_one_element_form_still_refuses() -> None:
    """The control from the report: the form the scan already caught."""
    mod = load_build()
    with pytest.raises(mod.ExportRefused, match="carries a credential in 'args'"):
        mod._clean_mcp_server("gh", {"command": "npx", "args": [f"--token={_DUMMY}"]}, [])


@pytest.mark.parametrize(
    "args",
    [
        ["-y", "@acme/mcp-server", "--port", "8080"],
        ["-y", "@modelcontextprotocol/server-filesystem", "/home/someone/project"],
        ["--directory", "/srv/mcp", "run", "server.py"],
        ["--token-file", "/run/secrets/token"],
        ["--token-env", "GITHUB_TOKEN"],
        ["--token", "${GITHUB_TOKEN}"],
        ["--token-file", "/run/my secrets/token"],
        ["--title", "My Dog Project"],
        ["--password", "", "--port=8080"],
        ["-o", "HostKeyAlgorithms=ssh-ed25519", "build-host", "mcp-server"],
        ["--key-type", "ssh-ed25519", "--port", "22"],
        ["--port", 8080],
        "--port 8080",
    ],
    ids=[
        "port",
        "path",
        "subcommand",
        "token-file",
        "token-env",
        "env-reference",
        "token-file-with-a-space",
        "plain-value-with-spaces",
        "empty-value-then-flag",
        "finished-value-then-a-word",
        "key-type-name-then-flag",
        "int-element",
        "string-not-list",
    ],
)
def test_args_with_no_credential_are_kept_as_written(args: object) -> None:
    """Non-vacuity: the second view must not refuse an ordinary server.

    The env reference is the case worth having. The refusal tells the owner to move the
    value into an env var, so the argv that does exactly that has to export.
    """
    assert _clean(args) == {"command": "npx", "args": args}


# Values that say where the secret lives. None holds a secret.
_REFERENCES = [
    "env:GITHUB_TOKEN",
    "env:GITHUB_PERSONAL_ACCESS_TOKEN",
    "keychain:github",
    "keychain:github_token",
    "file:/run/secrets/gh",
    "file:~/.config/gh/hosts.yml",
    "${{ secrets.GITHUB_TOKEN }}",
    "env:S3_BUCKET_KEY_V2",
    "file:/run/secrets/db2_password",
]
# Built at run time, like ``_DUMMY``: 32 hex letters, the shape of a generated key.
_KEYISH = "deadbeef" * 4
# Made-up keys cut into short parts by a separator, so no part is a long run.
_DASHED_HEX = "-".join(_DUMMY[i : i + 8] for i in range(0, 32, 8))
_SEGMENTED = "sk-" + "-".join(["aB3dE6gH9jK2mN"] * 4)
_SLASHED = "/".join(["Ab3dEf6hIj9lMn", "2pQr5tUv8xY", "1aB4cD7eF0gH3"])
# A made-up password a person might choose: short parts, four digits.
_CHOSEN = "Tr0ub4dor" + "-3xQ.zz9"


@pytest.mark.parametrize("value", _REFERENCES)
@pytest.mark.parametrize("flag", ["--token", "--password", "--api-key", "--SessionToken"])
def test_a_reference_to_where_the_secret_lives_exports(flag: str, value: str) -> None:
    """The refusal says to pass a reference, so an option whose value is one must export."""
    args = ["-y", "@acme/mcp-server", flag, value]
    assert _plan_entry(args).blocked == "", "the plan must list it as includable"
    assert not _refused(args), "the build must not refuse it"
    assert _clean(args) == {"command": "npx", "args": args}


@pytest.mark.parametrize(
    "value",
    [
        "env:" + _KEYISH.upper(),
        "env:" + _KEYISH,
        "env:" + _DUMMY,
        "keychain:" + _KEYISH,
        "file:/" + _KEYISH,
        "${{ secrets." + _KEYISH + " }}",
        "env:GITHUB_TOKEN " + _DUMMY,
        "env:GITHUB_TOKEN\n" + _DUMMY,
        "env:GITHUB_TOKEN:" + _DUMMY,
        "${{ secrets.GITHUB_TOKEN }}" + _DUMMY,
        "file:/run/secrets/gh " + _DUMMY,
        "keychain:github " + _DUMMY,
        "pass:" + _DUMMY,
        "env:ANTHROPICAPIKEY",
        "keychain:" + _UUID,
        "file:~/" + _UUID,
        "keychain:Authorization/Bearer/" + _UUID,
        "keychain:" + _DASHED_HEX,
        "keychain:" + _SEGMENTED,
        "keychain:" + _SLASHED,
        "file:/" + _SLASHED,
        "keychain:" + _CHOSEN,
        "file:./" + _CHOSEN,
        "keychain:user@" + _CHOSEN,
        "keychain:user@Pa55-w0rd.x@host",
        "file:/etc/ssl/2026/key",
    ],
    ids=[
        "env-then-upper-hex",
        "env-then-lower-hex",
        "env-then-digits-first",
        "keychain-then-hex",
        "file-then-hex",
        "secrets-then-hex",
        "env-name-space-key",
        "env-name-line-break-key",
        "env-name-colon-key",
        "secrets-expression-then-key",
        "file-path-space-key",
        "keychain-name-space-key",
        "literal-password-prefix",
        "name-of-fifteen-letters-with-no-separator",
        "keychain-then-uuid",
        "file-then-uuid",
        "keychain-path-ending-in-uuid",
        "keychain-then-hex-cut-by-dashes",
        "keychain-then-key-in-segments",
        "keychain-then-key-cut-by-slashes",
        "file-then-key-cut-by-slashes",
        "keychain-then-chosen-password",
        "file-then-chosen-password",
        "keychain-account-then-chosen-password",
        "keychain-account-password-host",
        "name-with-more-than-two-digits",
    ],
)
def test_a_key_written_after_a_reference_prefix_still_refuses(value: str) -> None:
    """A prefix alone does not make a reference: the whole value has to read as a name.

    By form, a run of 15 or more letters and digits cannot be told from a generated key,
    and neither can a value with more than two digits. So a name written with no
    separator, and a path with a year in it, are refused like the keys beside them.
    """
    args = ["--token", value]
    assert _refused(args), "the build must refuse it"
    assert _blocked(args), "the plan must block it"


@pytest.mark.parametrize(
    "args",
    [
        ["--token", "env:GITHUB_TOKEN", "--password", _DUMMY],
        ["--token", _DUMMY, "--password", "env:DB_PASSWORD"],
        ["env:GITHUB_TOKEN", "--token", _DUMMY],
    ],
    ids=["key-after-a-reference", "key-before-a-reference", "reference-as-first-word"],
)
def test_a_reference_does_not_cover_a_key_beside_it(args: list) -> None:
    assert _refused(args) and _blocked(args)


def test_the_one_element_form_of_a_reference_reads_as_it_did() -> None:
    """Not changed here: ``--token=env:NAME`` in one element was refused before, and is."""
    one = ["--token=env:GITHUB_TOKEN"]
    assert _refused(one) and _blocked(one)


def _plan_entry(args: object) -> object:
    mod = load_build()
    (candidate,) = mod.mcp_candidates({"mcpServers": {"gh": {"command": "npx", "args": args}}})
    return candidate


def test_the_plan_blocks_a_credential_in_its_own_element() -> None:
    """The plan must not list as includable a server the build then refuses."""
    candidate = _plan_entry(["-y", "@acme/mcp-server", "--token", _DUMMY])
    assert candidate.blocked.startswith("contains a credential"), candidate.blocked
    assert _DUMMY not in candidate.blocked, "the plan must not print the value it found"
    spaced = _plan_entry(["--password", _SPACED])
    assert spaced.blocked.startswith("contains a credential"), spaced.blocked
    assert _SPACED not in spaced.blocked


def test_the_plan_answer_for_the_other_forms_is_unchanged() -> None:
    """The one-element form reads as it did, and a clean server is still includable."""
    one_element = _plan_entry([f"--token={_DUMMY}"])
    assert one_element.blocked.startswith("contains a credential -- mcp/gh:"), one_element.blocked
    assert _plan_entry(["-y", "@acme/mcp-server", "--port", "8080"]).blocked == ""
    assert _plan_entry(["--token", "${GITHUB_TOKEN}"]).blocked == ""
    assert _plan_entry("--port 8080").blocked == ""
    assert _plan_entry(["--title", "My Dog Project"]).blocked == ""
    assert _plan_entry(["--password", "", "--port=8080"]).blocked == ""
    ssh = ["-o", "HostKeyAlgorithms=ssh-ed25519", "build-host", "mcp-server"]
    assert _plan_entry(ssh).blocked == ""


@_posix_only
def test_the_real_build_refuses_and_ships_nothing(tmp_path: pathlib.Path) -> None:
    """The report's own path: a signed plan that includes the server, then the build.

    The plan check answers first, as it does for the one-element form. The build's own
    guard is then driven without it, so a plan that reaches the build some other way is
    refused there and nothing is written.
    """
    mod = load_build()
    src = make_crew(
        tmp_path / "home",
        mcp_servers={
            "gh": {"command": "npx", "args": ["-y", "@acme/mcp-server", "--token", _DUMMY]}
        },
    )
    work = tmp_path / "work"
    work.mkdir()
    crew = mod.resolve_crew("frontdesk", src)
    spec = mod.read_agent_spec(crew)
    plan_path = sign_plan(mod, crew, spec, work, select={"mcp": {"gh"}})
    plan = mod.merge_plans([plan_path], "frontdesk")
    candidates = mod.enumerate_all(crew, spec)
    with pytest.raises(mod.ExportRefused, match="cannot be included: contains a credential"):
        mod.verify(plan, "frontdesk", candidates)
    with pytest.raises(mod.ExportRefused, match="carries a credential in 'args'"):
        mod.build_bundle(crew, spec, candidates, plan, work / "bundle")
    # Everything the build wrote sits under ``work``: the plan, and any staged or
    # promoted bundle file. None of it may hold the value.
    written = [p for p in work.rglob("*") if p.is_file()]
    assert plan_path in written
    assert not any(_DUMMY in p.read_text(encoding="utf-8") for p in written), written


@_posix_only
def test_the_real_build_ships_a_clean_server_unchanged(tmp_path: pathlib.Path) -> None:
    mod = load_build()
    server = {"command": "npx", "args": ["-y", "@acme/mcp-server", "--port", "8080"]}
    src = make_crew(tmp_path / "home", mcp_servers={"gh": server})
    work = tmp_path / "work"
    work.mkdir()
    out = work / "bundle"
    crew = mod.resolve_crew("frontdesk", src)
    spec = mod.read_agent_spec(crew)
    plan_path = sign_plan(mod, crew, spec, work, select={"mcp": {"gh"}})
    plan = mod.merge_plans([plan_path], "frontdesk")
    mod.build_bundle(crew, spec, mod.enumerate_all(crew, spec), plan, out)
    assert json.loads((out / "mcp.json").read_text(encoding="utf-8")) == {
        "mcpServers": {"gh": server}
    }
    agent = json.loads((out / "agent.json").read_text(encoding="utf-8"))
    assert agent["mcpServers"] == {"gh": server}
