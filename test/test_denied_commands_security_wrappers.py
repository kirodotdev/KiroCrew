"""The self-protection floor reads the line that ``cmd /c``, PowerShell and ``script -c`` run.

Each wrapper below runs its payload as a command line, so a floor verb inside it is the
same action as the verb typed bare. The floor reads those payloads through the shared
nested-payload walk (``shell_normalizer_wrappers``), so every floor verb gains the
coverage at once; one test per wrapper and per verb family pins it.
"""

from __future__ import annotations

import pytest

from kiro_crew.security import is_denied
from kiro_crew.security.shell_normalizer import _program_basename

_CLI = "kirocrew"

# (verb words, rule id the floor names)
_VERB_FAMILIES = [
    ("restart", "self-protection-restart"),
    ("update", "self-protection-update"),
    ("gateway restart", "self-protection-gateway-restart"),
    ("stop", "self-protection-stop"),
    ("cron remove job1", "self-protection-cron-remove"),
]

# Each wrapper as a template around the command line it runs.
_WRAPPERS = [
    'cmd.exe /c "{line}"',
    'cmd /C "{line}"',
    'cmd /k "{line}"',
    'cmd /r "{line}"',
    'cmd /c"{line}"',
    'powershell -Command "{line}"',
    'powershell.exe -NoProfile -ExecutionPolicy Bypass -command "{line}"',
    "pwsh -c '{line}'",
    "pwsh -NoProfile -NonInteractive -Com '{line}'",
    "pwsh /c '{line}'",
    "pwsh -c & {line}",
    "script -c '{line}'",
    "script -qc '{line}' /dev/null",
    "script -qec '{line}' /dev/null",
    "script --command '{line}' /dev/null",
    'script --command="{line}"',
    "script -c'{line}'",
]


def wrapper_payloads(tokens: "list[str]", **kwargs: object) -> "list[str]":
    """The owner's payloads for *tokens*, with no word read as data."""
    from kiro_crew.security.shell_normalizer_wrappers import wrapper_payloads as payloads

    return payloads(tokens, _program_basename, lambda _i: False, **kwargs)  # type: ignore[arg-type]


def _rule_of(cmd: str) -> "str | None":
    verdict = is_denied(cmd)
    if verdict is None:
        return None
    head = verdict.splitlines()[0]
    return head.partition("Blocked by security policy: ")[2] or head


@pytest.mark.parametrize("verb, rule", _VERB_FAMILIES)
@pytest.mark.parametrize("wrapper", _WRAPPERS)
def test_a_wrapped_floor_verb_is_refused_as_typed_bare(wrapper: str, verb: str, rule: str) -> None:
    line = f"{_CLI} {verb}"
    assert _rule_of(line) == rule  # the bare command, for reference
    assert _rule_of(wrapper.format(line=line)) == rule


@pytest.mark.parametrize("verb, rule", _VERB_FAMILIES)
def test_start_process_runs_its_program_with_the_argument_list(verb: str, rule: str) -> None:
    words = verb.split()
    comma_list = ",".join(f"'{w}'" for w in words)
    spaced = " ".join(words)
    for cmd in (
        f"Start-Process {_CLI} -ArgumentList {comma_list}",
        f"Start-Process -FilePath {_CLI} -ArgumentList '{spaced}'",
        f"Start-Process -ArgumentList {comma_list} -FilePath {_CLI}",
        f"Start-Process -WindowStyle Hidden {_CLI} -Args {comma_list}",
        f"Start-Process -FilePath {_CLI} -WorkingDirectory . -ArgumentList '{spaced}'",
        f"pwsh -c \"Start-Process -FilePath {_CLI} -WorkingDirectory . -ArgumentList '{spaced}'\"",
        f"Start-Process {_CLI} -Verb RunAs -ArgumentList '{spaced}'",
        f"Start-Process -Wait -PassThru {_CLI} -ArgumentList '{spaced}'",
        f"Start-Process -Confirm -Verbose {_CLI} -ArgumentList '{spaced}'",
        f"Start-Process {_CLI} -Wait -PassThru -ArgumentList '{spaced}'",
        f"Start-Process {_CLI} -RedirectStandardOutput:out.txt -ArgumentList '{spaced}'",
        f"saps {_CLI} {comma_list}",
        f"Start-Process -FilePath:{_CLI} -ArgumentList {comma_list}",
        f"Start-Process {_CLI} -ArgumentList:{','.join(words)}",
        f"Start-Process notepad; Start-Process -FilePath {_CLI} -ArgumentList '{spaced}'",
        f"cmd /c x y; Start-Process {_CLI} -ArgumentList {comma_list}",
        f"yarn start --port 3000 && Start-Process {_CLI} -ArgumentList {comma_list}",
        f'pwsh -c "Start-Process {_CLI} -ArgumentList {",".join(words)}"',
    ):
        assert _rule_of(cmd) == rule, cmd


@pytest.mark.parametrize(
    "cmd",
    [
        "cmd /c dir",
        'cmd /c "git status"',
        "cmd /c dir /s",
        "powershell -Command Get-ChildItem",
        "pwsh -c 'Get-Process | Select-Object -First 3'",
        f"pwsh -c '{_CLI} doctor'",
        f'cmd /c "{_CLI} status"',
        "Start-Process notepad -ArgumentList foo.txt",
        f"Start-Process {_CLI} -ArgumentList doctor",
        "npm start",
        'script -qc "ls -la" /dev/null',
        f"script -qc '{_CLI} doctor' /dev/null",
        "grep -c restart notes.txt",
        f"printf '%s\\n' script -c '{_CLI} restart'",
        f"echo cmd /k '{_CLI} restart'",
        f"echo start {_CLI} restart",
    ],
)
def test_ordinary_wrapper_calls_stay_allowed(cmd: str) -> None:
    assert is_denied(cmd) is None


def test_payloads_are_the_words_each_wrapper_runs() -> None:
    assert wrapper_payloads(["cmd", "/c", "a b"]) == ["a b"]
    assert wrapper_payloads(["cmd", "/c", "a", "b"]) == ["a", "a b"]
    assert wrapper_payloads(["pwsh", "-noprofile", "-c", "a b"]) == ["a b"]
    assert wrapper_payloads(["script", "-qc", "a b", "/dev/null"]) == ["a b"]
    assert wrapper_payloads(["script", "--command=a b"]) == ["a b"]
    assert wrapper_payloads(["start-process", "p", "-argumentlist", "x,y"]) == ["p x y"]


@pytest.mark.parametrize(
    "parameter",
    [
        "-WorkingDirectory",
        "-Work",
        "-Verb",
        "-WindowStyle",
        "-Credential",
        "-RedirectStandardInput",
        "-RedirectStandardOutput",
        "-RedirectStandardError",
        "-Environment",
        "-UnknownLauncherParameter",
    ],
)
@pytest.mark.parametrize("colon", [False, True])
@pytest.mark.parametrize("before_program", [False, True])
def test_start_process_discards_launcher_values(
    parameter: str, colon: bool, before_program: bool
) -> None:
    launcher = [f"{parameter}:value"] if colon else [parameter, "value"]
    program = ["-FilePath", "p"]
    words = launcher + program if before_program else program + launcher
    assert wrapper_payloads(["start-process", *words, "-ArgumentList", "x,y"]) == ["p x y"]


@pytest.mark.parametrize(
    "switch",
    ["-NoNewWindow", "-PassThru", "-Wait", "-UseNewEnvironment", "-LoadUserProfile", "-Lup", "-Wa"],
)
@pytest.mark.parametrize("colon", [False, True])
def test_start_process_switches_do_not_consume_positional_words(switch: str, colon: bool) -> None:
    option = f"{switch}:$false" if colon else switch
    assert wrapper_payloads(["start-process", option, "p", option, "x,y"]) == ["p x y"]


@pytest.mark.parametrize(
    "words",
    [
        ["-FilePath:p", "-ArgumentList:x,y"],
        ["-File", "p", "-Arg", "x,y"],
        ["-p", "p", "-args", "x,y"],
        ["p", "x,y"],
        ["-WorkingDirectory:", "p", "x,y"],
        ["-filepath", "start-process", "p", "x,y"],
        ["p", "-argumentlist", "start-process,x,y"],
        ["p", "-argumentlist", "Start-Process.exe,saps.cmd,start.bat,x,y"],
    ],
)
def test_start_process_keeps_child_words_without_launchers(words: "list[str]") -> None:
    assert wrapper_payloads(["start-process", *words]) == ["p x y"]


def test_start_process_launcher_value_ends_its_own_command() -> None:
    assert wrapper_payloads(["start-process", "p", "-verb", "runas;", "saps", "q"]) == ["p", "q"]


def test_a_joined_frame_does_not_join_again() -> None:
    # The walk marks a joined payload so its own frame reads no join: see eval's join.
    joined: "set[str]" = set()
    assert wrapper_payloads(["cmd", "/c", "a", "b"], joined_out=joined) == ["a", "a b"]
    assert joined == {"a b"}
    assert wrapper_payloads(["cmd", "/c", "a", "b"], allow_join=False) == ["a"]
    # A launcher reads its own command in any frame; its payload holds no launcher.
    assert wrapper_payloads(["start-process", "p", "x"], allow_join=False) == ["p x"]
    assert wrapper_payloads(["start-process", "start-process", "p"]) == ["p"]
    assert wrapper_payloads(["saps", "a;", "saps", "b"]) == ["a", "b"]
    assert wrapper_payloads(["start-process", "-filepath:p", "-argumentlist:x,y"]) == ["p x y"]


def test_cmd_switches_glued_together_still_name_the_line() -> None:
    # cmd.exe reads ``/s/c"x"`` as ``/s /c "x"``; one parser reads cmd's switches.
    assert _rule_of(f'cmd /s/c"{_CLI} restart"') == "self-protection-restart"
    assert _rule_of(f'cmd /d/q/c "{_CLI} restart"') == "self-protection-restart"
    assert wrapper_payloads(["cmd", "/s/ca", "b"]) == ["a", "a b"]


def test_the_join_ends_with_the_command_that_owns_it() -> None:
    # The words after ``&&`` / ``;`` / ``|`` are the next command, not cmd's line.
    assert is_denied(f'cmd /c "npm run build" && git commit -m "fix {_CLI} restart loop"') is None
    assert wrapper_payloads(["cmd", "/c", "a", "b;", "c", "d"]) == ["a", "a b"]
    assert wrapper_payloads(["cmd", "/c", "a", ";", "c"]) == ["a"]
    assert wrapper_payloads(["pwsh", "-c", "a", "b", "|", "c"]) == ["a", "a b"]
    # The next command is still read on its own.
    assert _rule_of(f"cmd /c dir; {_CLI} restart") == "self-protection-restart"


def test_a_grep_count_flag_is_not_a_wrapper_flag() -> None:
    # ``-c`` and ``/c`` count only after their own wrapper program.
    assert wrapper_payloads(["grep", "-c", "a b", "f"]) == []
    assert wrapper_payloads(["ls", "/c", "a b"]) == []
