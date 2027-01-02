"""A script cron's output reads as the UTF-8 its launcher writes, whatever the host's code page.

The script child is Kiro Crew's own Python and inherits the ``PYTHONUTF8=1`` that
``ensure_utf8_console`` publishes, so it writes UTF-8. A Windows gateway that runs
outside UTF-8 mode reads a text pipe in the ANSI code page, cp1252 on a Western
European install, which leaves 0x81 undefined: the second byte of the UTF-8 for
hiragana and for "Á". A program the script starts can still write a line in that
code page, and that line reads in it. One test starts a real launcher child and one a
command cron's real shell; the rest drive the decode helper.
"""

from __future__ import annotations

import locale
from unittest.mock import patch

import pytest
from cron_script_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _cron_caller_is_named,
    _crons_dir_tracks_patched_home,
)
from test_cron_script_run_output import (  # noqa: F401 -- the autouse fixture registers by import
    _passthrough_sandbox,
)

from kiro_crew import cron_script
from kiro_crew.testing.wait import default_timeout

# Two cases start a real child: one worker keeps their starts from overlapping (D8).
pytestmark = pytest.mark.xdist_group(name="cron_script_output_encoding")

_TEXTS = ("こんにちは", "Áéñ", "café")


def test_utf8_output_survives_the_windows_ansi_code_page(tmp_path, monkeypatch):
    # The gateway's published contract, which the ungranted child inherits.
    monkeypatch.setenv("PYTHONUTF8", "1")
    # The ANSI code page of that Windows host.
    monkeypatch.setattr(locale, "getencoding", lambda: "cp1252")
    crons = tmp_path / ".kirocrew" / "crons"
    crons.mkdir(parents=True)
    script = crons / "greet.py"
    script.write_text(
        "import sys\n"
        f"TEXTS = {_TEXTS!r}\n"
        "def run(ctx):\n"
        "    for text in TEXTS:\n"
        "        print(text, flush=True)\n"
        # A line a program the script starts writes in the ANSI code page.
        "    sys.stdout.buffer.write(b'caf\\xe9 native\\n')\n"
        # One byte neither reads costs its own place, not the run.
        "    sys.stdout.buffer.write(b'bad \\x81 byte\\n')\n"
        "    sys.stdout.buffer.flush()\n"
        "    print(TEXTS[0], file=sys.stderr)\n",
        newline="\n",
        encoding="utf-8",
    )

    with patch("pathlib.Path.home", return_value=tmp_path):
        result = cron_script.run_script_sandboxed(
            f"{script}:run", "greet1", timeout=default_timeout()
        )

    assert result["status"] == "ok", result
    assert result["output"] == "\n".join(
        (*_TEXTS, "café native", "bad \ufffd byte", "", "stderr:", _TEXTS[0])
    )


@pytest.mark.parametrize(
    ("code_page", "read"),
    [("cp1252", "café\nbad \ufffd\n"), ("utf-8", "caf\ufffd\nbad \ufffd\n")],
)
def test_a_line_that_is_not_utf8_reads_in_the_locale_encoding_or_is_replaced(
    monkeypatch, code_page, read
):
    monkeypatch.setattr(locale, "getencoding", lambda: code_page)
    assert cron_script._script_text(b"caf\xe9\r\nbad \x81\r") == read


@pytest.mark.parametrize("read", ["granted text\n", None])
def test_a_text_pipe_already_read_is_kept(read):
    assert cron_script._script_text(read) == (read or "")


def test_a_command_that_prints_an_unreadable_byte_keeps_its_exit_code(
    monkeypatch, posix_test_shell
):
    monkeypatch.setattr(cron_script, "_resolve_command_shell", lambda: posix_test_shell)
    read = b"caf\xe9".decode(locale.getpreferredencoding(False), "replace")

    run = cron_script.run_command_sandboxed(
        r"printf 'caf\351\n'; printf 'caf\351\n' >&2; exit 7", timeout=default_timeout()
    )

    assert (run["status"], run["exit_code"]) == ("error", 7)
    assert (run["stdout"].strip(), run["stderr"].strip()) == (read, read)
