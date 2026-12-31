"""The CLI spells its symbols in ASCII when Windows stdout is not a terminal."""

from __future__ import annotations

import argparse
import ast
import io
import json
import sys
import unicodedata
from pathlib import Path

import pytest

from kiro_crew import console_ascii, platform_compat


class _Stream(io.StringIO):
    def __init__(self, tty: bool) -> None:
        super().__init__()
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


class _ClosedStream(io.StringIO):
    def isatty(self) -> bool:
        raise ValueError("I/O operation on closed file")


def _attach(monkeypatch: pytest.MonkeyPatch, name: str, stream: object) -> None:
    """``stream`` as the process's own ``sys.<name>``, as a real run has it."""
    monkeypatch.setattr(sys, name, stream)
    monkeypatch.setattr(sys, f"__{name}__", stream)


def test_a_stream_a_caller_swapped_in_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = _Stream(False)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    _attach(monkeypatch, "stderr", _Stream(False))
    monkeypatch.setattr(sys, "stderr", captured)

    console_ascii.use_ascii_symbols_off_windows_terminal(_status())
    print("❌ refused", file=sys.stderr)

    assert sys.stderr is captured
    assert captured.getvalue() == "❌ refused\n"


def test_symbols_are_spelled_in_ascii() -> None:
    text = "⚠️  3 suspicious entries\n  ✗ a → b ← c ─ ✓ ✔ ✅ ✘ ❌ ⏭ ⚠"
    assert console_ascii.to_ascii_symbols(text) == (
        "[!]  3 suspicious entries\n  X a -> b <- c - OK OK OK X X >> [!]"
    )


def test_the_doctor_lines_a_capture_garbled_are_spelled_in_ascii() -> None:
    text = (
        "Kiro Crew Doctor 👻\n  kas auth:    ⏹ vault; not signed in\n  pi auth: ➖ not checked\n"
        "  note: ℹ️  agents cannot read it\n🛡️ Doctor"
    )
    assert console_ascii.to_ascii_symbols(text) == (
        "Kiro Crew Doctor \n  kas auth:    - vault; not signed in\n  pi auth: - not checked\n"
        "  note: [i]  agents cannot read it\nDoctor"
    )


@pytest.mark.parametrize("folder", ["📁 Crew", "My 📁 Crew", "My 📁", "a 👻"])
def test_an_emoji_in_a_path_stays(folder: str) -> None:
    path = f"C:\\Users\\a\\{folder}"
    text = f"  config dir:  📁 {path} (will be created)\n  📂 {path}\n  home: {path}\n{path}\n"
    assert console_ascii.to_ascii_symbols(text) == (
        f"  config dir:  {path} (will be created)\n  {path}\n  home: {path}\n{path}\n"
    )


def test_an_emoji_that_starts_a_printed_value_stays() -> None:
    line = "source: 📁 Crew.json\n"
    assert console_ascii.to_ascii_symbols(line) == line


def test_every_decoration_the_cli_prints_is_dropped() -> None:
    text = (
        "Kiro Crew v0.18.0rc3.dev1 👻\n\n🔑 Sign in\n  🛡️  Update blocked\n"
        "  @srv/tool: 🔒 auto-approve withheld by x\n  janitor:     🧹 3 stale file(s)\nBye! 👻"
    )
    assert console_ascii.to_ascii_symbols(text) == (
        "Kiro Crew v0.18.0rc3.dev1 \n\nSign in\n   Update blocked\n"
        "  @srv/tool: auto-approve withheld by x\n  janitor:     3 stale file(s)\nBye! "
    )


def test_every_symbol_the_doctor_prints_has_an_ascii_spelling() -> None:
    package = Path(console_ascii.__file__).parent
    sources = [*package.glob("cli_doctor*.py"), *package.glob("cli_doctor_parts/*.py")]
    sources += package.glob("doctor_checks/*.py")
    assert len(sources) > 5
    left = {
        (path.name, char)
        for path in sources
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        for char in console_ascii.to_ascii_symbols(node.value)
        if ord(char) > 127 and unicodedata.category(char) in {"So", "Sm"}
    }
    assert not left


def test_a_symbol_takes_its_own_variation_selector_with_it() -> None:
    assert console_ascii.to_ascii_symbols("✔️ ⏭️ ❌️ ✓") == "OK >> X OK"


def _status(**options: object) -> argparse.Namespace:
    return argparse.Namespace(command="security", **options)


@pytest.mark.parametrize(
    ("args", "argv"),
    [
        (_status(), ["security", "--json"]),
        (_status(json_ready=True), ["doctor", "--json-r"]),
        (_status(json=True), ["security", "events", "--js"]),
        (_status(format="csv"), ["security", "events", "--form", "csv"]),
        (_status(), ["security", "events", "--format", "csv"]),
        (_status(), ["security", "events", "--format=jsonl"]),
    ],
)
def test_a_json_run_keeps_every_symbol(
    monkeypatch: pytest.MonkeyPatch, args: argparse.Namespace, argv: list
) -> None:
    out = _Stream(False)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    _attach(monkeypatch, "stdout", out)
    _attach(monkeypatch, "stderr", _Stream(False))
    payload = {"entry": "a → b ✓ ⚠️ “q”"}

    console_ascii.use_ascii_symbols_off_windows_terminal(args, argv)
    print(json.dumps(payload, ensure_ascii=False))

    assert sys.stdout is out
    assert json.loads(out.getvalue()) == payload


def test_an_abbreviated_json_flag_the_parser_accepts_keeps_every_symbol(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import cli

    seen = {}
    err = _Stream(False)
    _attach(monkeypatch, "stderr", err)
    monkeypatch.setattr(sys, "argv", ["kirocrew", "memory", "dream", "list", "--js"])
    monkeypatch.setattr(
        "kiro_crew.cli_commands._memory_cmd", lambda ns: seen.update(json=ns.json, err=sys.stderr)
    )
    monkeypatch.setattr(cli.console_ascii, "platform_compat", _WindowsOnly())

    cli.main()

    assert seen == {"json": True, "err": err}


@pytest.mark.parametrize(
    "args",
    [_status(), _status(format="text"), argparse.Namespace(command="doctor", format="md")],
)
def test_a_human_readable_status_run_is_wrapped(
    monkeypatch: pytest.MonkeyPatch, args: argparse.Namespace
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    _attach(monkeypatch, "stdout", _Stream(False))
    _attach(monkeypatch, "stderr", _Stream(False))

    console_ascii.use_ascii_symbols_off_windows_terminal(args, [args.command])

    assert isinstance(sys.stdout, console_ascii.AsciiSymbolStream)
    assert isinstance(sys.stderr, console_ascii.AsciiSymbolStream)


@pytest.mark.parametrize("command", ["artifact", "memory", "chat", None])
def test_a_command_that_prints_stored_content_keeps_its_stdout(
    monkeypatch: pytest.MonkeyPatch, command: object
) -> None:
    out, err = _Stream(False), _Stream(False)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    _attach(monkeypatch, "stdout", out)
    _attach(monkeypatch, "stderr", err)

    console_ascii.use_ascii_symbols_off_windows_terminal(
        argparse.Namespace(command=command, format="md"), ["artifact", "show", "x"]
    )
    print("a → b ✅ ─")
    print("⚠️ c", file=sys.stderr)

    assert sys.stdout is out
    assert out.getvalue() == "a → b ✅ ─\n"
    assert err.getvalue() == "[!] c\n"


def test_config_get_keeps_the_stored_value(monkeypatch: pytest.MonkeyPatch) -> None:
    out = _Stream(False)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    _attach(monkeypatch, "stdout", out)
    _attach(monkeypatch, "stderr", _Stream(False))

    console_ascii.use_ascii_symbols_off_windows_terminal(
        argparse.Namespace(command="config", config_action="get"), ["config", "get", "k"]
    )
    print("C:/backups/✓ crew → ✅")

    assert sys.stdout is out
    assert out.getvalue() == "C:/backups/✓ crew → ✅\n"
    assert isinstance(sys.stderr, console_ascii.AsciiSymbolStream)


def test_other_characters_are_kept() -> None:
    text = "café 日本 — – … ‘q’ “q” ☀️"
    assert console_ascii.to_ascii_symbols(text) == text


def test_json_with_quotes_and_dashes_still_parses() -> None:
    payload = {"entry": "“q” — ‘a’ … done"}
    out = _Stream(False)
    console_ascii.AsciiSymbolStream(out).write(json.dumps(payload, ensure_ascii=False))
    assert json.loads(out.getvalue()) == payload


def test_cli_main_installs_the_wrapper(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew import cli

    seen = {}
    _attach(monkeypatch, "stdout", _Stream(False))
    monkeypatch.setattr(sys, "argv", ["kirocrew", "security", "events"])
    monkeypatch.setattr(
        "kiro_crew.cli_commands._security", lambda _ns: seen.setdefault("stdout", sys.stdout)
    )
    # The rest of main() keeps the real platform; only the wrapper's check sees Windows.
    monkeypatch.setattr(cli.console_ascii, "platform_compat", _WindowsOnly())

    cli.main()

    assert isinstance(seen["stdout"], console_ascii.AsciiSymbolStream)


class _WindowsOnly:
    IS_WINDOWS = True


@pytest.mark.parametrize("tty", [False, True])
def test_windows_wraps_only_a_stream_that_is_not_a_terminal(
    monkeypatch: pytest.MonkeyPatch, tty: bool
) -> None:
    out, err = _Stream(tty), _Stream(tty)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    _attach(monkeypatch, "stdout", out)
    _attach(monkeypatch, "stderr", err)

    console_ascii.use_ascii_symbols_off_windows_terminal(_status())
    print("⚠️  a → b")
    print("✗ c", file=sys.stderr)
    sys.stdout.writelines(["✓\n"])
    sys.stdout.flush()

    if tty:
        assert sys.stdout is out and sys.stderr is err
        assert out.getvalue() == "⚠️  a → b\n✓\n"
        assert err.getvalue() == "✗ c\n"
    else:
        assert isinstance(sys.stdout, console_ascii.AsciiSymbolStream)
        assert sys.stdout.isatty() is False
        assert out.getvalue() == "[!]  a -> b\nOK\n"
        assert err.getvalue() == "X c\n"


def test_windows_wraps_a_stream_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    _attach(monkeypatch, "stdout", _ClosedStream())
    _attach(monkeypatch, "stderr", None)

    console_ascii.use_ascii_symbols_off_windows_terminal(_status())
    wrapped = sys.stdout
    console_ascii.use_ascii_symbols_off_windows_terminal(_status())

    assert isinstance(wrapped, console_ascii.AsciiSymbolStream)
    assert sys.stdout is wrapped
    assert sys.stderr is None
    assert wrapped.write("→") == 1


def test_posix_keeps_the_symbols(monkeypatch: pytest.MonkeyPatch) -> None:
    out = _Stream(False)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    _attach(monkeypatch, "stdout", out)

    console_ascii.use_ascii_symbols_off_windows_terminal(_status())

    assert sys.stdout is out
