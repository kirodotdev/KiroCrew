"""Labelled values after a listed credential name, the command-line and ``.netrc``
readers, and private keys masked body only (synthetic values only)."""

from __future__ import annotations

import base64
import json
import shlex
from collections.abc import Iterator
from typing import Any

import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st
from named_cases_helpers import named_cases
from redaction_structured_cases import (
    COMMAND_PAST_A_QUOTE,
    HEX,
    PEM_BEGIN,
    PEM_BODY,
    PEM_END,
    assert_linear_work,
    escaped_quote_values,
    escaped_quotes,
)

from kiro_crew import security
from kiro_crew.security.redaction_structured import (
    TAG,
    StreamRedactor,
    TableError,
    build_table,
    redact,
)
from kiro_crew.security.redaction_structured.table import ROWS, TABLE
from kiro_crew.testing.synthetic_credentials import (
    ALNUM,
    aws_secret,
    github_classic,
    synth,
)

LABELLED = next(r for r in TABLE.known_keys if r.id == "labelled.secret")


def _secret_rules(text: str) -> list[str]:
    return [rule for _, _, rule, tier in redact(text)[1] if tier == "secret"]


# ── The listed names ──

#: Common credential names the ``labelled.secret`` row lists, each read in four spellings.
_LISTED = """PASSWORD DB_PASSWORD DATABASE_PASSWORD POSTGRES_PASSWORD MYSQL_PASSWORD REDIS_PASSWORD
ADMIN_PASSWORD SMTP_PASSWORD MYSQL_PWD PASSWD SECRET SECRET_KEY CLIENT_SECRET APP_SECRET
JWT_SECRET API_SECRET API_KEY OPENAI_API_KEY ANTHROPIC_API_KEY ACCESS_TOKEN REFRESH_TOKEN
AUTH_TOKEN GITHUB_TOKEN GH_TOKEN NPM_TOKEN SLACK_BOT_TOKEN SENTRY_AUTH_TOKEN TWILIO_AUTH_TOKEN
PGPASSWORD AUTHORIZATION_TOKEN TOKEN""".split()
#: Known gaps: credential names the row does not list. An opaque value after one stays
#: visible; a value of a published format is still masked by its format row.
_UNLISTED = """EMAIL_PASSWORD LDAP_PASSWORD RABBITMQ_PASSWORD KEYSTORE_PASSWORD DB_PASS SMTP_PASS
SESSION_SECRET COOKIE_SECRET WEBHOOK_SECRET SIGNING_SECRET SENDGRID_API_KEY STRIPE_SECRET_KEY
ACCESS_KEY STORAGE_ACCESS_KEY PRIVATE_KEY API_TOKEN BEARER_TOKEN GITLAB_TOKEN DB_CREDENTIALS
BASIC_AUTH""".split()


def test_the_row_lists_the_names_these_tests_read() -> None:
    keys = {k.replace(".", "").replace("_", "").lower() for k in LABELLED.keys}
    assert {n.replace("_", "").lower() for n in _LISTED} <= keys
    assert not {n.replace("_", "").lower() for n in _UNLISTED} & keys


def _spellings(name: str) -> list[str]:
    words = name.lower().split("_")
    camel = words[0] + "".join(w.title() for w in words[1:])
    return [name, name.lower(), camel, "-".join(words)]


@pytest.mark.parametrize("name", _LISTED)
def test_an_opaque_value_after_a_listed_name_is_masked_in_every_spelling(name: str) -> None:
    value = synth(32, ALNUM, 70)
    for spelling in _spellings(name):
        for text in (
            f"{spelling}={value}\n",
            f"  {spelling}: {value}\n",
            f'{{"{spelling}": "{value}"}}',
        ):
            assert redact(text)[0] == text.replace(value, TAG), text
    flag = "--" + "-".join(name.lower().split("_"))
    assert redact(f"tool {flag} {value} x")[0] == f"tool {flag} {TAG} x"


@pytest.mark.parametrize("name", _UNLISTED)
def test_stays_visible_known_gap_an_opaque_value_after_an_unlisted_name(name: str) -> None:
    value = synth(32, ALNUM, 70)
    for spelling in _spellings(name):
        for text in (
            f"{spelling}={value}\n",
            f"  {spelling}: {value}\n",
            f'{{"{spelling}": "{value}"}}',
        ):
            assert redact(text)[0] == text, text
    flag = "--" + "-".join(name.lower().split("_"))
    assert redact(f"tool {flag} {value} x")[0] == f"tool {flag} {value} x"


@pytest.mark.parametrize(
    "key",
    ["author", "AUTHOR_NAME", "NextToken", "nextPageToken", "csrf_token", "PASSWORD_FILE"],
)
def test_a_name_that_is_no_credential_name_stays(key: str) -> None:
    text = f"{key}={synth(32, ALNUM, 69)}\n"
    assert redact(text)[0] == text


def test_stays_visible_known_gap_a_name_that_only_holds_the_aws_words() -> None:
    """``MyAppSecretAccessKey`` is neither the AWS label nor a listed name."""
    text = f"MyAppSecretAccessKey={aws_secret()}"
    assert redact(text)[0] == text


def test_the_aws_names_keep_their_own_value_gate() -> None:
    # Owner decision O1b: the AWS label rows read the AWS value shapes only, so another
    # value after an exact AWS name stays.
    value = synth(32, ALNUM, 71)
    for text in (f"AWS_SECRET_ACCESS_KEY={value}", f'{{"SessionToken": "{value}"}}'):
        assert redact(text)[0] == text


def test_a_listed_credential_name_beats_the_git_row() -> None:
    # Owner ruling R4: a label is the evidence; the object-name row is only an alphabet
    # and a length. A webhook or JWT secret is often 40 or 64 hex characters.
    sha = synth(40, HEX, 72)
    assert redact(f"JWT_SECRET={sha}\n")[0] == f"JWT_SECRET={TAG}\n"


def test_a_yaml_value_and_a_code_name() -> None:
    assert redact("  password: hunter2hunter2\n")[0] == f"  password: {TAG}\n"
    assert redact("db_password = abc123XYZ789\n")[0] == f"db_password = {TAG}\n"
    for text in (
        "    password: SecretStr\n",
        "    token: Optional[str] = None\n",
        "password = user_password\n",
    ):
        assert redact(text)[0] == text


@pytest.mark.parametrize(
    "lead", ["q ", "line\nq ", "'", '"', "[", "{", "x,", "q export ", "WARNING:root:"]
)
def test_an_assignment_after_a_word_or_an_opener_is_masked(lead: str) -> None:
    # The same pair the line-start reader masks, later on a line.
    value = "FAKEfake0000TESTtest1111"
    assert redact(f"{lead}password={value}")[0] == f"{lead}password={TAG}"
    if lead.endswith(" "):
        assert redact(f"{lead}secret = {value}")[0] == f"{lead}secret = {TAG}"
    # A bare name with no digit still reads as a code variable there.
    for text in (f"{lead}password=user_password", f"{lead}password=pw"):
        assert redact(text)[0] == text


@pytest.mark.parametrize(
    ("lead", "close"), [("{", "}"), ("[", "]"), ("{u=b, ", "}"), ("request failed (", ") at 3")]
)
def test_an_assignment_inside_closed_brackets_is_masked(lead: str, close: str) -> None:
    value = "FAKEfake0000TESTtest1111"
    assert redact(f"{lead}password={value}{close}")[0] == f"{lead}password={TAG}{close}"
    # A call or an index there is still code.
    for text in (f"{lead}password=getpass(){close}", f"{lead}password=x[0]{close}"):
        assert redact(text)[0] == text


def test_after_a_colon_only_an_unquoted_value_is_read_up_to_a_colon() -> None:
    value = "FAKEfake0000TESTtest1111"
    assert redact(f"WARNING:root:password={value}:x")[0] == f"WARNING:root:password={TAG}:x"
    # A ``sed`` body with ``:`` as its delimiter, a quoted binding, a Ruby hash key, a regex
    # group and a search for the log lines stay.
    for text in (
        "sed -i 's:password=.*:password=REDACTED:' app.conf",
        'sed -E \'s:api_key="[A-Za-z0-9]+":api_key="REDACTED":\' cfg',
        '<GoogleMap :api-key="apiKey" />',
        "User.new(:login=>login, :password=>password)",
        r"re.compile(r'(?:password=|token=)(\S+)')",
        "(?i:password=.*?|pwd=.*?)",
        "grep -E 'WARNING:root:password=|WARNING:root:api_key=' app.log",
    ):
        assert redact(text)[0] == text


@pytest.mark.parametrize("drive", ["$env:", "$Env:", "$ENV:"])
def test_a_quoted_value_set_on_the_environment_drive_is_masked(drive: str) -> None:
    value = "FAKEfake0000TESTtest1111"
    # Read as after ``export``: only the value is masked, a blank-led one too.
    for quote in ("'", '"'):
        for written in (value, f" {value}"):
            text = f"{drive}API_KEY={quote}{written}{quote}; ./deploy.ps1"
            assert redact(text)[0] == f"{drive}API_KEY={quote}{TAG}{quote}; ./deploy.ps1"
    args = json.dumps({"command": f'{drive}API_KEY="{value}"'})
    assert redact(args)[0] == json.dumps({"command": f'{drive}API_KEY="{TAG}"'})
    # A ``$`` that is not a whole reference is part of a written value.
    for written in (
        "'$3cr!tPa55w0rdFAKE'",
        '"$-Zq9vLm2Rt7XwFAKE"',
        '"$!Zq9vLm2Rt7XwFAKE"',
        '"$PREFIX-Zq9vLm2Rt7XwFAKE"',
    ):
        quote = written[0]
        text = f"{drive}DB_PASSWORD={written}"
        assert redact(text)[0] == f"{drive}DB_PASSWORD={quote}{TAG}{quote}"
    # An assignment inside a command string is read, a ``\"``-quoted one too.
    nested = f"pwsh -Command \"{drive}API_KEY='{value}'; ./run.ps1\""
    assert redact(nested)[0] == f"pwsh -Command \"{drive}API_KEY='{TAG}'; ./run.ps1\""
    for written in (value, f" {value}"):
        text = f'pwsh -Command "{drive}API_KEY=\\"{written}\\"; ./run.ps1"'
        assert redact(text)[0] == f'pwsh -Command "{drive}API_KEY=\\"{TAG}\\"; ./run.ps1"'
    # A whole reference is not a written value.
    for text in (
        f'{drive}API_KEY="$secret"',
        f'{drive}API_KEY="${{token}}"',
        f'{drive}API_KEY="$(Get-Secret)"',
        f'{drive}API_KEY="$_"',
        f'{drive}GH_TOKEN="$env:GITHUB_TOKEN"',
        f'{drive}API_KEY="$global:apiKey"',
        json.dumps({"command": f'{drive}GH_TOKEN="$env:GITHUB_TOKEN"'}),
    ):
        assert redact(text)[0] == text
    # An empty string clears the variable.
    for text in (
        f"{drive}API_KEY=''; {drive}TOKEN=''",
        f"{drive}API_KEY=''; Write-Output 'ready to go now'",
        f"& {{{drive}GITHUB_TOKEN=''}}; gh auth status; Write-Host ''",
        json.dumps({"command": f"{drive}GITHUB_TOKEN=''\n{drive}NPM_TOKEN=''"}),
    ):
        assert redact(text)[0] == text
    # The drive's string closing right after the ``=`` or the value's opening quote: no value.
    closing = f'lines.append("{drive}GITHUB_TOKEN=" + token + ";")'
    opening = f'lines.append("{drive}GITHUB_TOKEN=\'" + token + "\'")'
    for text in (
        f'Write-Host "{drive}PASSWORD=" + $pw + " done"',
        f"Write-Output '{drive}API_KEY='; Write-Output 'ready'",
        closing,
        json.dumps({"command": closing}),
        f'cmd = "{drive}API_KEY=\'" + api_key + "\'"',
        f"cmd = '{drive}API_KEY=\"' + key + '\"'",
        opening,
        json.dumps({"command": opening}),
    ):
        assert redact(text)[0] == text


#: Values set on the drive: closed ones, and ones main reads after a glued ``=`` its own way
#: (a doubled quote, a lookup, a line break, a scoped variable, an empty string).
_DRIVE_VALUES = (
    "'FAKEfake0000TESTtest1111'",
    '"FAKEfake0000TESTtest1111"',
    "'ab''cdEFGH12'",
    '"abc`"defghi"',
    '"$(Get-Date)Suffix12"',
    "'FAKEfake0000\nTESTtest1111'",
    '"$env:OTHER"',
    "''",
)
_DRIVE_KEYS = ("API_KEY", "DB_PASSWORD", "GITHUB_TOKEN")
_CONTAINERS = {
    "plain": lambda line: line,
    "json": lambda line: json.dumps({"command": line, "error": "It's done"}),
    "json2": lambda line: json.dumps({"name": "shell", "arguments": json.dumps({"command": line})}),
}


def _drive_readings(text: str, cuts: range) -> list[set[str]]:
    """*text* as each surface masks it: the whole-text calls, then each stream cut once at
    every point of *cuts*."""
    out = [
        {redact(text)[0]},
        {security.redact_credentials(text)[0]},
        {security.redact(text, escaped_quotes=True)},
    ]
    for stream in (StreamRedactor, security.StreamRedactor):
        pieces = set()
        for cut in cuts:
            s = stream()
            pieces.add(s.feed(text[:cut]) + s.feed(text[cut:]) + s.flush())
        out.append(pieces)
    return out


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    st.lists(
        st.tuples(
            st.sampled_from(_DRIVE_VALUES),
            st.text(" \t", max_size=64),
            st.text(" \t", max_size=64),
        ),
        min_size=1,
        max_size=3,
    ),
    st.sampled_from(sorted(_CONTAINERS)),
)
def test_a_value_with_blanks_around_the_drives_equals_is_masked_as_its_glued_twin(
    sets: list[tuple[str, str, str]], container: str
) -> None:
    # A JSON string writes a tab as ``\t``: as written that is no blank.
    if container != "plain":
        sets = [(v, a.replace("\t", " "), b.replace("\t", " ")) for v, a, b in sets]
    assume(any(a or b for _, a, b in sets))
    wrap = _CONTAINERS[container]
    keys = _DRIVE_KEYS[: len(sets)]
    spaced = wrap("; ".join(f"$env:{k}{a}={b}{v}" for k, (v, a, b) in zip(keys, sets)) + "; run")
    glued = wrap("; ".join(f"$env:{k}={v}" for k, (v, _, _) in zip(keys, sets)) + "; run")
    readings = _drive_readings(spaced, range(len(spaced) + 1))
    for k, (_, a, b) in zip(keys, sets):
        readings = [{r.replace(f"{k}{a}={b}", f"{k}=", 1) for r in group} for group in readings]
    assert readings == _drive_readings(glued, range(1))


def test_the_drives_blanks_are_read_up_to_64_on_each_side_of_the_equals() -> None:
    value = "FAKEfake0000TESTtest1111"
    for left, right, masked in ((64, 64, True), (65, 0, False), (0, 65, False)):
        head = f"$env:API_KEY{' ' * left}={' ' * right}'"
        text = f"{head}{value}'; run"
        want = f"{head}{TAG}'; run" if masked else text
        assert _drive_readings(text, range(0, len(text) + 1, 7)) == [{want}] * 5


@pytest.mark.parametrize(
    ("inner", "masked"),
    [
        ('echo "password={v}"', 'echo "password={t}"'),
        ('curl -d "user=x password={v}"', 'curl -d "user=x password={t}"'),
        ('run "a=1;password={v}"', 'run "a=1;password={t}"'),
        # A backslash written after the value is masked with it, as on main.
        ("q password={v}\\", "q password={t}"),
        ("q password={v}\\'s", "q password={t}'s"),
    ],
)
def test_an_assignment_in_a_quoted_string_stays_inside_it(inner: str, masked: str) -> None:
    value = "FAKEfake0000TESTtest1111"
    out = redact(json.dumps({"cmd": inner.format(v=value)}))[0]
    assert json.loads(out) == {"cmd": masked.format(t=TAG)}
    # The quote after the ``=`` ends the string the key sits in: no value there.
    code = 'log("password=" + pass_v2 + "!")'
    for text in (code, json.dumps({"c": code})):
        assert redact(text)[0] == text


@pytest.mark.parametrize(
    "value", ["my-secret-pw", "see the vault", "${DB_PASSWORD}", "$db_password"]
)
def test_words_and_references_after_a_label_stay(value: str) -> None:
    for text in (f"DB_PASSWORD={value}", f'{{"password": "{value}"}}'):
        assert redact(text)[0] == text


@pytest.mark.parametrize(
    "value", ["kerberos", "see-the-vault", "shortvalue", "correct-horse-battery"]
)
def test_plain_words_after_a_password_label_are_masked(value: str) -> None:
    """One word, or words naming nothing an example names, can be a real password."""
    assert redact(f"DB_PASSWORD={value}\n")[0] == f"DB_PASSWORD={TAG}\n"


def test_stays_visible_known_gap_a_listed_name_inside_a_longer_one() -> None:
    """``9DB_PASSWORD`` and ``MY_DB_PASSWORD`` are not ``DB_PASSWORD``: names are equal or
    not read."""
    for text in ("9DB_PASSWORD=ordinary", "MY_DB_PASSWORD=ordinary"):
        assert redact(text)[0] == text


def test_a_long_lower_case_value_is_generated_and_masked() -> None:
    assert redact("SMTP_PASSWORD=qwhzkxmvbnlptrsd")[0] == f"SMTP_PASSWORD={TAG}"


_DOCUMENTED_TOKEN_EXAMPLE = named_cases(
    "test_a_documented_token_example_stays",
    "text",
    [
        "SLACK_BOT_TOKEN=xoxb-your-bot-token",
        "xoxb-slack-bot-token-goes-here",
        "GITHUB_TOKEN=ghp_" + "x" * 36,
        "sk_live_" + "x" * 24,
        "STRIPE_SECRET_KEY=sk_test_YOUR_KEY_HERE",
    ],
)


def test_an_unlisted_name_in_a_url_query_stays() -> None:
    url = f"https://h.example.test/x?a=1&X-Amz-Credential={synth(30, ALNUM, 73)}&b=2"
    assert redact(url)[0] == url


# ── Command lines and .netrc ──


@pytest.mark.parametrize(
    ("text", "expected", "rule"),
    [
        ("mysql -u root -pS3cretPass1 db", f"mysql -u root -p{TAG} db", "cli.mysql_password"),
        (
            "mysqldump --password=S3cretPass1 db",
            f"mysqldump --password={TAG} db",
            "cli.mysql_password",
        ),
        (
            "kubectl exec -it db -- mysql -uroot -p'S3cret Pass1'",
            f"kubectl exec -it db -- mysql -uroot -p'{TAG}'",
            "cli.mysql_password",
        ),
        (
            "docker login -u bot --password S3cretPass1 r.example.test",
            f"docker login -u bot --password {TAG} r.example.test",
            "cli.docker_login_password",
        ),
        (
            "sudo docker login -u bot -p=S3cretPass1 r.example.test",
            f"sudo docker login -u bot -p={TAG} r.example.test",
            "cli.docker_login_password",
        ),
    ],
)
def test_a_command_line_password(text: str, expected: str, rule: str) -> None:
    assert redact(text)[0] == expected
    assert _secret_rules(text) == [rule]


_FLAG_THAT_IS_NO_PASSWORD = named_cases(
    "test_a_flag_that_is_no_password_stays",
    "text",
    [
        "mysql -u root -p mydb",
        "mysql -u root -p",
        "mysql -P3306 -h db.example.test",
        "ssh -p2222 host.example.test",
        "echo -pS3cretPass1",
        "mkdir -pS3cretPass1 && mysql -u root -p db",
        "docker run -p 8080:80 nginx",
        "docker push -p S3cretPass1",
        "docker login --password-stdin r.example.test",
    ],
)


def test_a_netrc_default_entry() -> None:
    text = "default login anonymous password S3cretPass1"
    assert redact(text)[0] == f"default login anonymous password {TAG}"
    assert _secret_rules(text) == ["netrc.password"]


_TEXT_THAT_IS_NO_NETRC_PASSWORD = named_cases(
    "test_text_that_is_no_netrc_password_stays",
    "text",
    [
        "machine h.example.test login bob password",
        "password S3cretPass1 alone",
        "the host login is bob, password S3cretPass1",
        "machine h.example.test login bob password your-password",
    ],
)


def test_a_basic_value_with_a_placeholder_password_stays() -> None:
    for pair in (b"username:password", b"user:password", b"admin:changeme"):
        text = "Authorization: Basic " + base64.b64encode(pair).decode()
        assert redact(text)[0] == text
    value = base64.b64encode(b"svc:Xy7abQ29zzLL").decode()
    assert redact(f"Authorization: Basic {value}")[0] == f"Authorization: Basic {TAG}"


# ── Private keys: the body only ──


def test_a_private_key_keeps_its_armour_lines_and_stays_a_fixed_point() -> None:
    once = redact(f"{PEM_BEGIN}\n{PEM_BODY}\n{PEM_END}")[0]
    assert once == f"{PEM_BEGIN}\n{TAG}\n{PEM_END}"
    assert redact(once)[0] == once
    assert _secret_rules(once) == []


def test_an_empty_block_has_no_body_to_mask() -> None:
    text = f"{PEM_BEGIN}\n{PEM_END}"
    assert redact(text)[0] == text


def test_a_text_cut_inside_the_end_line_masks_the_body_alone() -> None:
    text = f"{PEM_BEGIN}\n{PEM_BODY}\n{PEM_END[:12]}"
    assert redact(text)[0] == f"{PEM_BEGIN}\n{TAG}\n{PEM_END[:12]}"
    assert _secret_rules(text) == ["pem.private_key_unterminated"]


# ── The table ──


def test_the_loader_refuses_a_name_shape() -> None:
    """A known-key row lists its names; a field that reads a name's words is refused."""
    base = dict(next(r for r in ROWS if r["id"] == "labelled.secret"))
    for extra in (
        {"name_words": ["pass"]},
        {"name_pairs": [["api", "key"]]},
        {"not_secret_before": {"token": ["next"]}},
        {"path_words": ["pwd"]},
    ):
        with pytest.raises(TableError, match="unknown field"):
            build_table([{**base, **extra}])
    netrc = dict(next(r for r in ROWS if r["id"] == "netrc.password"))
    with pytest.raises(TableError, match="reads no names"):
        build_table([{**netrc, "names": ["password"]}])


# ── Short values, a short curl password ──


@pytest.mark.parametrize("name", ["password", "secret"])
def test_a_short_value_after_a_listed_name_is_masked(name: str) -> None:
    assert redact(f"{name}=FAKEpw1")[0] == f"{name}={TAG}"


def test_a_four_character_curl_user_password_is_masked() -> None:
    assert redact("curl -u u:Zx9a http://h/")[0] == f"curl -u u:{TAG} http://h/"


_ORDINARY_TEXT = named_cases(
    "test_ordinary_text_is_not_masked",
    "text",
    [
        "token count=5",
        "password=x1",
        "tokenizer=fast",
        "token=words like this",
    ],
)


@pytest.mark.parametrize(
    "text",
    [
        *_DOCUMENTED_TOKEN_EXAMPLE,
        *_FLAG_THAT_IS_NO_PASSWORD,
        *_TEXT_THAT_IS_NO_NETRC_PASSWORD,
        *_ORDINARY_TEXT,
    ],
)
def test_text_that_holds_no_credential_stays(text: str) -> None:
    assert redact(text)[0] == text


def test_a_short_token_value_is_masked() -> None:
    assert redact("token=FAKEpw1")[0] == f"token={TAG}"


@pytest.mark.parametrize("name", ["password", "token"])
def test_a_short_elided_example_stays(name: str) -> None:
    assert redact(f"{name}=sk-...")[0] == f"{name}=sk-..."


_SHORT_REAL_LOOKING_HEAD = named_cases(
    "test_a_short_real_looking_value_cut_by_an_ellipsis_is_masked",
    "head",
    ["hunter2", "Ab3xY9q", "Zq81Lm"],
)

_VERY_SHORT_HEAD = named_cases(
    "test_a_very_short_value_cut_by_an_ellipsis_is_masked", "head", ["lemon", "abc12", "a.b.c"]
)

_SHORT_WORD_AND_SEPARATOR_HEAD = named_cases(
    "test_a_short_word_and_separator_cut_by_an_ellipsis_is_masked",
    "head",
    [
        "lemon-",
        "lemon_",
        "lemon=",
        "Ab3xY9-",
        "sk-ant-lemon",  # a vendor stub, then a word
        "sk-proj-lemon",
        "sk--lemon",  # a doubled separator after the stub
    ],
)


@pytest.mark.parametrize("ellipsis", ["...", "\u2026"])
@pytest.mark.parametrize("name", ["password", "secret"])
@pytest.mark.parametrize(
    "head", [*_SHORT_REAL_LOOKING_HEAD, *_VERY_SHORT_HEAD, *_SHORT_WORD_AND_SEPARATOR_HEAD]
)
def test_a_short_head_cut_by_an_ellipsis_is_masked(name: str, head: str, ellipsis: str) -> None:
    assert redact(f"{name}={head}{ellipsis}")[0] == f"{name}={TAG}"


@pytest.mark.parametrize("ellipsis", ["...", "\u2026"])
@pytest.mark.parametrize("name", ["password", "secret"])
def test_an_empty_head_before_an_ellipsis_stays(name: str, ellipsis: str) -> None:
    text = f"{name}={ellipsis}"
    assert redact(text)[0] == text


@pytest.mark.parametrize("ellipsis", ["...", "\u2026"])
@pytest.mark.parametrize(
    "stub",
    ["sk-", "sk-ant-", "sk-proj-", "ghp_", "hf_", "npm_", "AKIA", "github_pat_", "AROA"],
)
def test_a_vendor_prefix_stub_stays(stub: str, ellipsis: str) -> None:
    text = f"password={stub}{ellipsis}"
    assert redact(text)[0] == text


def test_the_elided_stub_set_is_read_from_the_prefix_table() -> None:
    from kiro_crew.security.redaction_structured.known_key import (
        _ELIDED_STUB_SEPARATORS,
        _ELIDED_VENDOR_PREFIXES,
    )

    expected = set()
    for row in ROWS:
        for prefix in row.get("prefixes", ()):
            if len(prefix) < 3:
                continue
            if prefix.endswith(tuple(_ELIDED_STUB_SEPARATORS)):
                prefix = prefix[:-1]
            expected.add(prefix.lower())
    assert expected
    assert _ELIDED_VENDOR_PREFIXES == expected


@pytest.mark.parametrize("ellipsis", ["...", "\u2026"])
def test_a_long_token_cut_by_an_ellipsis_is_masked(ellipsis: str) -> None:
    cut = github_classic()[:20] + ellipsis
    assert redact(f"token={cut}")[0] == f"token={TAG}"


def _repeat(unit: str) -> object:
    return lambda n: (unit * (n // len(unit) + 1))[:n]


@pytest.mark.parametrize(
    "unit",
    [
        "the author said token auth pass api access private key_id=x\n",
        "MY_TOKEN=abc123XYZ789qq DB_PASSWORD: Xk29aLmQ0pZr7Tb\n",
        "mysql -p -pS3cretPass1 docker login -p S3cretPass1 password S3cretPass1\n",
        "machine h login u password S3cretPass1 ",
    ],
)
def test_the_new_anchors_stay_linear(unit: str) -> None:
    assert_linear_work(_repeat(unit), redact)  # type: ignore[arg-type]


@pytest.mark.parametrize("lead", ["query,", "q ", "q;", "q("])
def test_a_fixed_shape_key_after_an_opener_with_a_blank_after_the_equals_is_masked(
    lead: str,
) -> None:
    secret = aws_secret(1)
    out = redact(f"{lead}SecretAccessKey= {secret}")[0]
    assert secret not in out


# ── A quoted value holding a quote its quoting escapes ──


def _read_on(text: str) -> tuple[str, list[Any]]:
    """*text* read as a cron's run text is read."""
    with escaped_quotes():
        return redact(text)


@pytest.mark.parametrize("head", ["a", "ab", "abcdef"])
def test_a_quoted_value_is_masked_through_a_quote_its_quoting_escapes(head: str) -> None:
    for text, written in escaped_quote_values(head, synth(14, ALNUM, 71)):
        assert _read_on(text)[0] == text.replace(written, TAG), text


@pytest.mark.parametrize("head,tail", [("+" + synth(6, ALNUM, 74), synth(8, ALNUM, 75) + "&")])
def test_an_operator_at_a_values_own_quote_is_no_code(head: str, tail: str) -> None:
    for text, written in escaped_quote_values(head, tail):
        assert _read_on(text)[0] == text.replace(written, TAG), text


@pytest.mark.parametrize("text,shown,logged", COMMAND_PAST_A_QUOTE)
def test_a_value_is_read_past_its_escaped_quote_only_where_it_is_asked(
    text: str, shown: str | None, logged: str
) -> None:
    # By default a quoted value ends at its first quote, as before, so what the shell runs past
    # that quote stays visible; a cron's run text (``escaped_quotes=True``) reads the value on
    # past the escaped quote and masks it whole.
    assert security.redact(text) == (text if shown is None else shown)
    assert security.redact(text, escaped_quotes=True) == logged


_ENDS = synth(14, ALNUM, 72)


@pytest.mark.parametrize(
    "text,masked",
    [
        # An escaped backslash before the closing quote: in JSON, one level down, in a shell.
        (
            json.dumps({"password": _ENDS + "\\", "user": "bob"}),
            json.dumps({"password": "#", "user": "bob"}).replace("#", TAG),
        ),
        (
            json.dumps(json.dumps({"password": _ENDS + "\\", "user": "bob"})),
            json.dumps(json.dumps({"password": "#", "user": "bob"})).replace("#", TAG),
        ),
        (f'DB_PASSWORD="{_ENDS}\\\\" next=1', f'DB_PASSWORD="{TAG}" next=1'),
        # Read as an escape, a backslash before a single quote leaves no close before the line
        # end, or puts it on the next string's opening quote, which ends no value.
        (f"PASSWORD='{_ENDS}\\'", f"PASSWORD='{TAG}'"),
        (f"password='{_ENDS}\\' && echo 'x'", f"password='{TAG}' && echo 'x'"),
        (
            f"PGPASSWORD='{_ENDS}\\' psql -h db -U app -c 'select 1'",
            f"PGPASSWORD='{TAG}' psql -h db -U app -c 'select 1'",
        ),
        (f"PASSWORD='{_ENDS}\\' USER='bob'", f"PASSWORD='{TAG}' USER='bob'"),
        # No closing quote after an escaped one: the value ends at its first quote, as on
        # main, and so does one the gate refuses read to its escaped closer, or one a
        # command or the next attribute follows (a backslash escapes nothing in cmd.exe or
        # an XML attribute).
        (
            f'<user name="tomcat" password="{_ENDS}\\" roles="admin"/>',
            f'<user name="tomcat" password="{TAG}" roles="admin"/>',
        ),
        (f'<user password="{_ENDS}\\" id="5"/>', f'<user password="{TAG}" id="5"/>'),
        # The next attribute stays as written whatever characters its name holds.
        (
            f'<user password="{_ENDS}\\" alias·name="example"/>',
            f'<user password="{TAG}" alias·name="example"/>',
        ),
        (f'<input password="{_ENDS}\\" @click="go"/>', f'<input password="{TAG}" @click="go"/>'),
        (f'<input password="{_ENDS}\\" [value]="v"/>', f'<input password="{TAG}" [value]="v"/>'),
        (
            f'<user password="{_ENDS}\\" \u0663x="example"/>',
            f'<user password="{TAG}" \u0663x="example"/>',
        ),
        (
            f'**password="{_ENDS}\\"** and **user="bob"**',
            f'**password="{TAG}"** and **user="bob"**',
        ),
        (
            f'<user password="{_ENDS}\\" ne\u0301e="example"/>',
            f'<user password="{TAG}" ne\u0301e="example"/>',
        ),
        (
            f'<user password="{_ENDS}\\" a\u20acb="example"/>',
            f'<user password="{TAG}" a\u20acb="example"/>',
        ),
        (f'PASSWORD="{_ENDS}\\",USER="bob"', f'PASSWORD="{TAG}",USER="bob"'),
        (f'<user password="{_ENDS}\\"\tid = "5"/>', f'<user password="{TAG}"\tid = "5"/>'),
        (f'set PASSWORD="{_ENDS}\\"', f'set PASSWORD="{TAG}"'),
        (f'set PASSWORD="{_ENDS}\\" & echo "x"', f'set PASSWORD="{TAG}" & echo "x"'),
        # A line ``set`` or ``setx`` leads, also after a diff marker or with the key glued
        # after a ``;``.
        (f'set PASSWORD="{_ENDS}\\"&echo "x"', f'set PASSWORD="{TAG}"&echo "x"'),
        (f'+set PASSWORD="{_ENDS}\\"|echo "x"', f'+set PASSWORD="{TAG}"|echo "x"'),
        (
            f'setx CONN=db;PASSWORD="{_ENDS}\\";echo "x"',
            f'setx CONN=db;PASSWORD="{TAG}";echo "x"',
        ),
        (
            f'set PASSWORD="{_ENDS}\\"&curl -s https://example.test/x|cmd&x"',
            f'set PASSWORD="{TAG}"&curl -s https://example.test/x|cmd&x"',
        ),
        (
            f"set PASSWORD='{_ENDS}''&curl -s https://example.test/x|cmd&x'",
            f"set PASSWORD='{TAG}''&curl -s https://example.test/x|cmd&x'",
        ),
        (f'secret="{_ENDS}\\"/>text "here"', f'secret="{TAG}"/>text "here"'),
        (f'DB_PASSWORD="{_ENDS}\\" xxxxxxxx"', f'DB_PASSWORD="{TAG}" xxxxxxxx"'),
        # A shell line whose rest leaves a quote open after the quote read on to.
        (
            f'DB_PASSWORD="{_ENDS}\\" ./run --msg=" it\'s done"',
            f'DB_PASSWORD="{TAG}" ./run --msg=" it\'s done"',
        ),
        (
            f'DB_PASSWORD="{_ENDS}\\" echo --tag=" ok" done',
            f'DB_PASSWORD="{TAG}" echo --tag=" ok" done',
        ),
        # An attribute alone on an indented line of a multi-line tag.
        (
            f'<user name="tomcat"\n      password="{_ENDS}\\" roles="admin"/>',
            f'<user name="tomcat"\n      password="{TAG}" roles="admin"/>',
        ),
        (
            f'      password="{_ENDS}\\" roles="admin"/>',
            f'      password="{TAG}" roles="admin"/>',
        ),
        # A line cmd.exe's ``^`` continues, where a backslash escapes nothing.
        (
            f'myapp.exe --conn ^\nPASSWORD="{_ENDS}\\" & echo x"',
            f'myapp.exe --conn ^\nPASSWORD="{TAG}" & echo x"',
        ),
        (
            f'SET CONN=Server=db;Password="{_ENDS}\\"&echo "done"',
            f'SET CONN=Server=db;Password="{TAG}"&echo "done"',
        ),
        (
            f'<user password="{_ENDS}\\" title=\'"Save"\'/>',
            f'<user password="{TAG}" title=\'"Save"\'/>',
        ),
    ]
    + [
        # The next attribute opens with ``" `` or ``",`` on a line a shell assignment's lead
        # could start: one blank, none, or a diff's ``+`` or ``+ ``.
        (
            f'<user name="x"\n{lead}password="{_ENDS}\\" title=\'"{rest}\'/>',
            f'<user name="x"\n{lead}password="{TAG}" title=\'"{rest}\'/>',
        )
        for lead in (" ", "", "+", "+ ")
        for rest in (" a", ", note")
    ]
    + [
        # A ``>`` at the line's end, after the next attribute's quote, is no redirection, and
        # a quote opened inside a word does not run on to a later line.
        (
            f'<user name="x"\n{lead}password="{_ENDS}\\" {rest}',
            f'<user name="x"\n{lead}password="{TAG}" {rest}',
        )
        for lead in (" ", "", "+", "+ ")
        for rest in ("note='a\">\nb'/>", "note=\" it's\"/>\n<!-- don't -->")
    ],
)
def test_a_quoted_value_ending_in_a_backslash_keeps_its_mask(text: str, masked: str) -> None:
    assert _read_on(text)[0] == masked


_MEMBER = synth(12, ALNUM, 78)


@pytest.mark.parametrize(
    "value",
    [_MEMBER[:3] + '"' + sep + _MEMBER[3:] for sep in (";", "&", "|", "<", ">", ' id="')]
    + ['abcd"efgh', 'ab"cd"ef']
    # A short head and words after the quote: the pieces are not read for words.
    + ['ab"cd ef']
    + [_MEMBER[:6] + '"(' + _MEMBER[6:] + ")", _MEMBER[:3] + '"&"' + _MEMBER[3:]]
    + [_MEMBER[:6] + '" ' + _MEMBER[6:] + " "]
    + [_MEMBER[:2] + "'kP\"" + _MEMBER[2:], _MEMBER[:8] + "'k\"" + _MEMBER[8:], _ENDS + "'"]
    + [_MEMBER + "\\"],
)
def test_a_json_member_is_masked_whole_past_an_escaped_quote(value: str) -> None:
    # A backslash always escapes a JSON string's quote, so only a value wrapped in
    # escaped quotes is read for code that joins strings, and the value is measured as
    # written. In a single-quoted
    # dict member (Python, JS) an odd run of backslashes escapes a ``'`` too; an even
    # run is the value's own backslashes.
    plain = json.dumps(value)[1:-1]
    single = value.replace("\\", "\\\\").replace("'", "\\'")
    texts = [
        (json.dumps({"password": value}), plain),
        (json.dumps(json.dumps({"password": value})), json.dumps(plain)[1:-1]),
        (f"{{'password': '{single}', 'user': 'bob'}}", single),
    ]
    for text, written in texts:
        assert _read_on(text)[0] == text.replace(written, TAG), text


_PW = synth(12, ALNUM, 79)


@pytest.mark.parametrize(
    "text,written",
    [
        # A ``key:`` line: a backslash escapes in double quotes, and a doubled ``''`` is
        # one quote in single quotes, also after a backslash, which escapes nothing there.
        (f'password: "{_PW[:3]}\\";{_PW[3:]}"', f'{_PW[:3]}\\";{_PW[3:]}'),
        (f"password: '{_PW[:3]}'';{_PW[3:]}'", f"{_PW[:3]}'';{_PW[3:]}"),
        (f"password: '{_PW[:3]}\\'';{_PW[3:]}'", f"{_PW[:3]}\\'';{_PW[3:]}"),
        (f"password: '{_PW[:3]}'';{_PW[3:]}' # note", f"{_PW[:3]}'';{_PW[3:]}"),
        # No piece has 6 characters: the value is measured whole.
        (f'DB_PASSWORD="{_PW[:4]}\\"{_PW[4:9]}"', f'{_PW[:4]}\\"{_PW[4:9]}'),
        (f"password: '{_PW[:4]}''{_PW[4:9]}'", f"{_PW[:4]}''{_PW[4:9]}"),
        # A shell line: the splice ``'\''`` and a doubled ``''`` join two strings, also
        # after a backslash; the line may be a unified diff's, or an indented one led by
        # ``export``.
        (f"DB_PASSWORD='{_PW[:3]}'\\'';{_PW[3:]}'", f"{_PW[:3]}'\\'';{_PW[3:]}"),
        (f"PASSWORD='{_PW[:3]}\\'';{_PW[3:]}'", f"{_PW[:3]}\\'';{_PW[3:]}"),
        (f'-DB_PASSWORD="{_PW[:3]}\\"&{_PW[3:]}"', f'{_PW[:3]}\\"&{_PW[3:]}'),
        (f'    export DB_PASSWORD="{_PW[:3]}\\";{_PW[3:]}"', f'{_PW[:3]}\\";{_PW[3:]}'),
        (f'DB_PASSWORD="{_PW[:3]}\\";{_PW[3:]}" && run', f'{_PW[:3]}\\";{_PW[3:]}'),
        # A shell trace (``set -x``) writes an assignment after ``+ ``.
        (f"+ DB_PASSWORD='{_PW[:3]}'\\'';{_PW[3:]}'", f"{_PW[:3]}'\\'';{_PW[3:]}"),
    ]
    + [
        (f'{lead}"{_PW[:n]}\\"{sep}{_PW[n:]}{end}"', f'{_PW[:n]}\\"{sep}{_PW[n:]}{end}')
        for lead in ("DB_PASSWORD=", "export DB_PASSWORD=", "declare DB_PASSWORD=")
        for sep, end in ((";", ""), ("&", ""), ("|", ""), ("(", ")"))
        for n in (2, 8)
    ]
    + [
        (f'{lead}"{_PW[:n]}\\"{sep}{_PW[n:]}"', f'{_PW[:n]}\\"{sep}{_PW[n:]}')
        for lead in ("DB_PASSWORD=", "export DB_PASSWORD=")
        for sep in ("<", ">", "/>")
        for n in (2, 8)
    ],
)
def test_a_value_whose_quote_can_only_be_escaped_is_masked_whole(text: str, written: str) -> None:
    assert _read_on(text)[0] == text.replace(written, TAG)


@pytest.mark.parametrize(
    "text",
    [
        '{"password": "\\"${DB_PASSWORD}\\""}',
        'DB_PASSWORD="\\"$(cat pw.txt)\\""',
        'secret = "\\"%s\\"" % value',
        "DB_PASSWORD='${PW}'\\''${SUFFIX}'",
        "export PASSWORD='it'\\''s a secret value'",
        "ssh host 'export PASSWORD='\\''${PW}'\\'' && run'",
        "token = '\\'' + token + '\\''",
        'password="a\\" + b + \\"c"',
        '{"password": "\\" + getpass() + \\""}',
        "api_key = ''' + key + '''",
        "password = '\\'' . $pw . '\\'';",
        "password = '\\'' .. pw .. '\\''",
        "password = '\\''.$pw.'\\'';",
        "password = '\\'' .. pw .. '\\'' .. 'x'",
        "password = '\\'' .. pw .. '\\'' -- don't",
        '{"password": "\\" . $pw . \\""}',
        "ssh host 'mysql --password='\\''\"${DB_PASSWORD}\"'\\'' -e x'",
        "ssh host 'mysql --password='\\''\"$(cat /run/pw)\"'\\'' -e x'",
        "$cmd = \"ssh db 'mysql --password='\\''\" . $password . \"'\\'' -e x'\";",
        "cmd = f\"ssh db 'mysql --password='\\''{shlex.quote(pw)}'\\'' -e x'\"",
        "password='\\''\"%-8s\"'\\''",
        "ssh db 'mysql --password='\\''\"abcd\"'\\'' -e x'",
        "password='x'\\''\"#{pw}\"'\\''y'",
        "ssh host 'mysql --password='\\'' . $pw . '\\'' -e x'",
        'secret = "\\"%-10s\\"" % pw',
        '{"password": "\\"[REDACTED: credential]\\""}',
        'password: "\\"%-10s\\""',
        '{"secret": "use \\"kirocrew secret set\\" to add one"}',
    ],
)
def test_a_placeholder_words_a_command_or_a_mask_between_escaped_quotes_stays(text: str) -> None:
    assert _read_on(text)[0] == text


# ── A shell word is read whole ──

_SHELL_SPECIALS = "'\"\\$` "
_PRINTABLE = "".join(chr(c) for c in range(0x20, 0x7F))


def _single(text: str) -> str:
    return "'" + text.replace("'", "'\\''") + "'"


def _double(text: str) -> str:
    return '"' + "".join("\\" + c if c in '"\\$`' else c for c in text) + '"'


_WRITERS = {"shlex": shlex.quote, "single": _single, "double": _double}


@st.composite
def _shell_words(draw: st.DrawFn) -> tuple[str, str]:
    """A password of 6 to 64 printable ASCII characters holding each of ``' " \\ $ ` `` and a
    blank, and a shell word that writes it: ``shlex.quote``, single quotes with ``'\\''``,
    double quotes with a backslash before ``" \\ $ ` ``, or three pieces each written one of
    those ways (or bare when it is alphanumeric and not the first)."""
    rest = draw(st.lists(st.sampled_from(_PRINTABLE), max_size=58))
    for ch in _SHELL_SPECIALS:
        rest.insert(draw(st.integers(0, len(rest))), ch)
    password = "".join(rest)
    form = draw(st.sampled_from((*_WRITERS, "pieces")))
    if form != "pieces":
        return password, _WRITERS[form](password)
    a, b = sorted(draw(st.sets(st.integers(1, len(password) - 1), min_size=2, max_size=2)))
    word = ""
    for i, piece in enumerate((password[:a], password[a:b], password[b:])):
        if i and piece.isascii() and piece.isalnum() and draw(st.booleans()):
            word += piece
        else:
            written = draw(st.sampled_from(tuple(_WRITERS.values())))(piece)
            word += _single(piece) if written == piece else written
    return password, word


@settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    _shell_words(),
    st.sampled_from(("export DB_PASSWORD=", "DB_PASSWORD=")),
    st.sampled_from(("", " # note", "; echo ok", " && run")),
)
def test_a_shell_word_is_masked_whole_however_it_is_quoted(
    word: tuple[str, str], lead: str, tail: str
) -> None:
    from kiro_crew.security.redaction_structured.known_key import _reads_on, _written

    password, written = word
    quote = next(ch for ch in written if ch in "'\"")
    # The gate's own reading of the value: a password that reads as a placeholder, words, a
    # template or code that joins strings between the quotes its word opens with is no
    # written value however it is quoted.
    assume(_written(password))
    assume(_reads_on(password.split(quote), True, quote == "'", literal=True))
    text = lead + written + tail
    start = len(lead) + (written[0] in "'\"")
    end = len(lead) + len(written) - (written[-1] in "'\"")
    assert _read_on(text)[0] == text[:start] + TAG + text[end:], text


_WORD_TAIL = synth(14, ALNUM, 76)


@pytest.mark.parametrize(
    "text,masked",
    [
        # An expansion outside single quotes writes no written value: the word is read as it
        # is without the shell reading, to its first quote.
        (f"DB_PASSWORD=\"ab$X\"'{_WORD_TAIL}'", f"DB_PASSWORD=\"ab$X\"'{_WORD_TAIL}'"),
        (f"export DB_PASSWORD='ab'\"${{SUFFIX}}\"'{_WORD_TAIL}'", None),
        (f"DB_PASSWORD='ab'`id`'{_WORD_TAIL}'", None),
        (f"DB_PASSWORD='{_WORD_TAIL}'\"$X\"", f"DB_PASSWORD='{TAG}'\"$X\""),
        # Inside single quotes ``$`` and a backquote are written as they are.
        (f"DB_PASSWORD='ab'\"'\"'$X`{_WORD_TAIL}'", f"DB_PASSWORD='{TAG}'"),
    ],
)
def test_a_shell_word_holding_an_expansion_or_code_keeps_its_reading(
    text: str, masked: str | None
) -> None:
    assert _read_on(text)[0] == (text if masked is None else masked)


@pytest.mark.parametrize(
    "text,masked",
    [
        # In double quotes a backslash escapes only ``$ ` " \`` and a line end: before ``q``
        # the shell keeps it, so ``a\q"z7`` is six characters and ``a\q"z`` five.
        ('password="a\\q\\""\'z7\'', f"password=\"{TAG}'"),
        ('password="a\\qq\\""\'z7\'', f"password=\"{TAG}'"),
        ('password="a\\q\\""\'z\'', None),
        # In ``$'...'`` it keeps one before what starts no escape there, an ``x`` with no hex
        # digit after it and a ``c`` ending the string; ``\x41`` writes ``A`` (``abA``).
        ("password='ab'$'c\\qd'", f"password='{TAG}'"),
        ("password='abc'$'\\xg'", f"password='{TAG}'"),
        ("password='abcd'$'\\c'", f"password='{TAG}'"),
        ("password='ab'$'\\x41'", None),
    ],
)
def test_a_backslash_the_shell_keeps_counts_in_the_value(text: str, masked: str | None) -> None:
    assert _read_on(text)[0] == (text if masked is None else masked)


#: A word in each quoting state and the value it writes, as bash 5.2 printed it in a UTF-8
#: locale: a ``$`` that starts no expansion is written, and each ``$'...'`` escape is read
#: with its operand.
SHELL_WRITES = [
    ('"ab$"', "ab$"),
    ("'ab'$", "ab$"),
    ('"a$\'b"', "a$'b"),
    ("'ab'$%", "ab$%"),
    ('"$\\"abcd"', '$"abcd'),
    ('"a\\q\\""\'z7\'', 'a\\q"z7'),
    ("'abc'$'\\x41'", "abcA"),
    ("'a'$'\\101\\x42\\u0043\\U00000044'", "aABCD"),
    ("'a'$'\\ca\\c\\\\\\\\'", "a\x01\x1c\\"),
    ("'a'$'\\xg\\ug\\c'", "a\\xg\\ug\\c"),
    ("'a'$'\\xc3\\xa9'", "a\u00e9"),
    ("'a'$'\\e\\q\\''", "a\x1b\\q'"),
    ("'ab'$\"cd\"", "abcd"),
    ("ab\\'c\\ d", "ab'c d"),
    ("$'a\\tb'c", "a\tbc"),
]


def _shell_word_value(word: str) -> str | None:
    from kiro_crew.security.redaction_structured.known_key import _Reader, _shell_word

    read = _shell_word(_Reader(word, True), 0)
    return None if read is None else read[2]


@pytest.mark.parametrize("word,value", SHELL_WRITES)
def test_a_shell_word_reads_as_the_value_bash_writes(word: str, value: str) -> None:
    assert _shell_word_value(word) == value


@pytest.mark.parametrize(
    "word,value",
    [
        # An expansion writes no written value.
        *((w, None) for w in ('"ab$X"', "'ab'$1", "'ab'\"$-\"", "'ab'${X}", "'ab'$(x)")),
        *((w, None) for w in ("'ab'`x`", "'ab'$[X]")),
        # What the shell's version or the locale decides is read as the longer value: a
        # ``\u`` or ``\U`` from U+0080 up as the escape a C locale writes back.
        ("'ab'$'\\uD800'", "ab\\uD800"),
        ("'a'$'\\u00e9'", "a\\u00E9"),
        ("'a'$'\\U0001F600'", "a\\U0001F600"),
        ("'ab'$'\\x{41}'", "ab\\x{41}"),
        ("'a'$'b\\x00c'", "ab\x00c"),
    ],
)
def test_a_shell_word_the_shell_does_not_settle_keeps_its_reading(
    word: str, value: str | None
) -> None:
    assert _shell_word_value(word) == value


@pytest.mark.parametrize(
    "text,masked",
    [
        # A ``$`` that starts no expansion is a character of the value, also at a piece's start.
        ('password="ab\\"cd$"\'efgh\'', f"password=\"{TAG}'"),
        ('password="ab\\"cd"ef$', f'password="{TAG}'),
        ('password="ab\\"$"\'cd\'', f"password=\"{TAG}'"),
        ("DB_PASSWORD='$PW'\\''$X'", f"DB_PASSWORD='{TAG}'"),
        # An escape counts as the character it writes: ``abcA`` is short.
        ("password='abc'$'\\x41'", None),
        ("password='abcde'$'\\101'", f"password='{TAG}'"),
        # A C locale writes ``abcd\u00E9`` (ten characters) where a UTF-8 one writes five.
        ("password='abcd'$'\\u00e9'", f"password='{TAG}'"),
        # The 512 bounds the word as written, never a locale's longer reading of it.
        ("password='ab'$'" + "\\uE9" * 100 + "'", f"password='{TAG}'"),
    ],
)
def test_a_shell_value_is_judged_on_what_the_shell_writes(text: str, masked: str | None) -> None:
    assert _read_on(text)[0] == (text if masked is None else masked)


def _ansi_c_quoted(text: str) -> str:
    return "$'" + "".join({"\\": "\\\\", "'": "\\'", "\t": "\\t"}.get(c, c) for c in text) + "'"


_ASSIGNMENT_WRITERS = (*_WRITERS.values(), _ansi_c_quoted)

#: A password, the word bash 5.2 ``printf 'password=%q'`` writes for it (``$'...'`` when it
#: holds a control character, else a backslash before each character the shell reads), and
#: whether the gate takes the value: 6 characters or more that read as written.
PRINTF_Q = [
    ("Tr0ub4dor's\tHorseBattery9", "$'Tr0ub4dor\\'s\\tHorseBattery9'", True),
    ("xK9mq2Lz\tVb7Qw", "$'xK9mq2Lz\\tVb7Qw'", True),
    ("Zq8v'Lm5 Px", "Zq8v\\'Lm5\\ Px", True),
    ('"Tr0ub4dor', '\\"Tr0ub4dor', True),
    ("Zq8v$Lm5`Px\\", "Zq8v\\$Lm5\\`Px\\\\", True),
    # A bracket or parenthesis after the shell's backslash is a character of the value.
    ("Tr0ub(4dor)9", "Tr0ub\\(4dor\\)9", True),
    ("Zq8v[Lm5]Px", "Zq8v\\[Lm5\\]Px", True),
    ("a'b\tc", "$'a\\'b\\tc'", False),
    ("ab'cd", "ab\\'cd", False),
    ("changeme", "changeme", False),
]


@pytest.mark.parametrize(
    "word,taken",
    [
        (word, taken)
        for password, printf_q, taken in PRINTF_Q
        for word in dict.fromkeys((printf_q, *(q(password) for q in _ASSIGNMENT_WRITERS)))
    ],
)
def test_an_assignment_is_masked_whole_however_its_value_is_quoted(word: str, taken: bool) -> None:
    # Whatever starts the word (``$'``, a backslash, a bare character, a quote), the value it
    # writes is masked inside the quote it opens with, or whole when none does.
    text = "password=" + word
    lead = 2 if word.startswith("$'") else int(word[0] in "'\"")
    masked = "password=" + word[:lead] + TAG + (word[-1] if lead else "")
    assert _read_on(text)[0] == (masked if taken else text)


@pytest.mark.parametrize(
    "value",
    [
        # Code, as every caller reads an unquoted value: a call, an index, a dotted name.
        "getpass()",
        'settings["demo"]',
        "os.environ['X']",
        "Zq8v.Lm5Px",
        # A word holding no quote and no backslash writes itself.
        "Zq8v,Lm5Px",
        "Zq8vLm5Px,user=bob",
    ],
)
def test_an_unquoted_value_that_is_code_or_writes_itself_keeps_every_callers_reading(
    value: str,
) -> None:
    text = "password=" + value
    assert _read_on(text)[0] == redact(text)[0]


@pytest.mark.parametrize(
    "text,masked",
    [
        # A dotenv value reads on past the ``|``, ``<`` or ``>`` that ends a shell word.
        ("DB_PASSWORD=Zq8vLm|5Px", f"DB_PASSWORD={TAG}"),
        ("DB_PASSWORD=Zq8vLm>5Px", f"DB_PASSWORD={TAG}"),
        ("DB_PASSWORD=Zq8vLm<5Px # c", f"DB_PASSWORD={TAG} # c"),
        # The default reading closes ``\"`` on ``\"``; the shell word ends at the blank.
        ('password=\\"Tr0ub4dor Px\\"', f'password={TAG}\\"'),
    ],
)
def test_a_shell_word_is_masked_as_far_as_the_default_reading_masks(text: str, masked: str) -> None:
    assert TAG in redact(text)[0]
    assert _read_on(text)[0] == masked


@pytest.mark.parametrize(
    "text,masked",
    [
        # A rest that leaves a quote open reads ``$'...'`` and ``$"..."`` as a quoted value:
        # to the first quote after the opening one.
        ("DB_PASSWORD=$'xK9mq2Lz\\tVb7Qw' isn't valid", f"DB_PASSWORD=$'{TAG}' isn't valid"),
        ('DB_PASSWORD=$"xK9mq2LzVb7Qw" isn\'t valid', f'DB_PASSWORD=$"{TAG}" isn\'t valid'),
        ("DB_PASSWORD=$'Tr0ub4dor\\'s\\tHorse9' isn't", f"DB_PASSWORD=$'{TAG}'s\\tHorse9' isn't"),
        # A bare-led word holding no quote the shell reads ends where the shell ends it.
        ("DB_PASSWORD=Zq8v\\'Lm5\\ Px won't rotate", f"DB_PASSWORD={TAG} won't rotate"),
        ("DB_PASSWORD=\\\"Tr0ub4dor won't", f"DB_PASSWORD={TAG} won't"),
        ("password=$'ab\\tc' isn't", None),
    ],
)
def test_a_shell_word_before_an_open_quote_is_read_to_its_first_quote(
    text: str, masked: str | None
) -> None:
    assert _read_on(text)[0] == (text if masked is None else masked)


@pytest.mark.parametrize("lead", ["", "\\'"])
def test_a_shell_word_that_opens_with_no_quote_runs_at_most_512_characters(lead: str) -> None:
    for size, masked in ((512, True), (513, False)):
        text = "password=" + lead + synth(size - len(lead), ALNUM, 80)
        assert _read_on(text)[0] == (f"password={TAG}" if masked else text), size


@pytest.mark.parametrize(
    "text,masked",
    [
        ('password="",user="admin",host="db.internal"', None),
        ('DB_PASSWORD="<password>",DB_USER=app', None),
        ('token=""#notacomment', None),
        (f'password="{_WORD_TAIL}",user="bob"', f'password="{TAG}",user="bob"'),
        (f'PASSWORD="{_WORD_TAIL}",', f'PASSWORD="{TAG}",'),
        (f"DB_PASSWORD='{_WORD_TAIL}'}}", f"DB_PASSWORD='{TAG}'}}"),
    ],
)
def test_a_list_after_a_shell_value_s_closing_quote_is_not_part_of_its_word(
    text: str, masked: str | None
) -> None:
    # A ``,``, ``]``, ``}`` or ``#`` right after the closing quote starts a list or a comment:
    # the value is the quoted piece, read as it is without the shell reading.
    assert _read_on(text)[0] == (text if masked is None else masked)


@pytest.mark.parametrize(
    "text,masked",
    [
        # CJK punctuation or a CJK blank ends the word, as it ends an unquoted value.
        (f"DB_PASSWORD='{_WORD_TAIL}'，然后运行", f"DB_PASSWORD='{TAG}'，然后运行"),
        (f"DB_PASSWORD='{_WORD_TAIL}'\u3000备注 x", f"DB_PASSWORD='{TAG}'\u3000备注 x"),
        # An earlier mask glued to the value is not read into the word.
        (f"DB_PASSWORD='ab'{TAG}", None),
        (f"DB_PASSWORD='{_WORD_TAIL}'{TAG}", f"DB_PASSWORD='{TAG}'{TAG}"),
        ('DB_PASSWORD="x":password=Zq8v$Lm5PxR2t', f'DB_PASSWORD="x":password={TAG}'),
        # A mask later on the line reads as a quote left open, as the value it stands for did.
        ("PASSWD='''cJMu'|apikey=NVTmi$'\\'", f"PASSWD='''cJMu'|apikey={TAG}'\\'"),
    ],
)
def test_a_shell_word_s_neighbours_keep_their_reading(text: str, masked: str | None) -> None:
    once = _read_on(text)[0]
    assert once == (text if masked is None else masked)
    assert _read_on(once)[0] == once
    assert redact(once)[0] == once


def test_a_string_run_on_across_lines_is_walked_once_per_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.security.redaction_structured import known_key

    walk: Any = getattr(known_key, "_iter_shell_chars", None)
    steps = 0

    def counted(*args: Any) -> Iterator[Any]:
        nonlocal steps
        for step in walk(*args):
            steps += 1
            yield step

    # A tree that reads no shell word has no walk to count: zero steps.
    monkeypatch.setattr(known_key, "_iter_shell_chars", counted, raising=False)
    line = "token='abcdefgh\\' '\n"
    body = (line * (100_000 // len(line) + 1))[:100_000]
    # Every line's string runs on to the next: a walk of 512 characters ahead per key would
    # draw about 26 steps a character.
    for text in (body, '"\n' + body):
        steps = 0
        _read_on(text)
        assert steps <= 3 * len(text), steps


_WALKED = 'export DB_PASSWORD="ab\\"Zq7Wm2Kp9Rt4Vx8Ns3Lc6Hb1Jd5Fg0"'
_LATER_LINE = " -c 'one\ntwo'"


@pytest.mark.parametrize(
    "text,expected",
    [
        (_WALKED + rest, f'export DB_PASSWORD="{TAG}"' + rest)
        for rest in (
            # The rest of the value's own line: a comment right after each operator the walk
            # starts at, after an opening bracket, and after a blank.
            *(f"{op}# don't retry" for op in (";", "&&", "||", "|", "&", ")", ">", ";(", "; ")),
            # A string opened right after ``;``, or in a word led by ``-``, runs on.
            ";'line one\nline two'",
            ";-c'one\ntwo'",
            # The later line a string runs on to, after that string closes.
            _LATER_LINE + ";# don't retry",
            _LATER_LINE + "&&# it's fine",
            _LATER_LINE + ";'three\nfour'",
            _LATER_LINE + ";-c'three\nfour'",
        )
    ],
)
def test_a_shell_word_starts_after_an_operator_as_after_a_blank(text: str, expected: str) -> None:
    assert security.redact(text, escaped_quotes=True) == expected
    assert security.redact(expected, escaped_quotes=True) == expected
