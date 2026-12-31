"""A cron run's failure paths, the secret a script run is handed, and each run's sandbox tier.

This file pins, for ``kiro_crew.cron_script``, the redaction of a failed script's output
and stderr before either is cut to size, the timeout handler that reaps the child, the
guard that keeps a kill from becoming ``kill(-1)`` and the pipe drain after a kill, plus
the internal secret a script child is handed and the sandbox tier both cron spawn paths
request. The other files of this split are described in ``test_cron_script.py``.
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
import tempfile
from unittest.mock import MagicMock, patch

import pytest
from cron_script_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _cron_caller_is_named,
    _crons_dir_tracks_patched_home,
)
from own_thread_patch_helpers import patch_on_this_thread
from redaction_structured_cases import github_classic

from kiro_crew import cron_script as cron_facade
from kiro_crew import platform_compat as pc
from kiro_crew import sandbox_windows_launcher as launcher
from kiro_crew.cron_script import (
    _MAX_BAD_OUTPUT_HEAD,
    _MAX_SCRIPT_OUTPUT_TAIL,
    _MAX_SCRIPT_STDERR_TAIL,
    _REDACT_STRADDLE_MARGIN,
    _SCRIPT_EXIT_NEXT_STEP,
    _resolve_internal_secret,
    run_command_sandboxed,
    run_script_sandboxed,
)


class TestRunScriptSandboxedErrorPaths:
    """Tests for run_script_sandboxed subprocess error paths (lines 333, 337-338)."""

    def _write_script(self, tmp_path, code):
        crons_dir = tmp_path / ".kirocrew" / "crons"
        crons_dir.mkdir(parents=True)
        script = crons_dir / "err_test.py"
        script.write_text(code)
        return str(script)

    @pytest.mark.parametrize(
        "returncode, stdout, stderr, error",
        [
            # the subprocess fails with no stdout
            pytest.param(1, "", "segfault", "segfault", id="nonzero_exit_no_stdout"),
            # stdout is not valid JSON
            pytest.param(0, "not json at all\n", "", "Bad output", id="bad_json_output"),
        ],
    )
    def test_a_failed_run_is_an_error(self, tmp_path, returncode, stdout, stderr, error):
        mock_proc = MagicMock()
        mock_proc.returncode = returncode
        mock_proc.communicate.return_value = (stdout, stderr)
        with (
            patch("kiro_crew.cron_script.resolve_script_path", return_value=("/f.py", "run")),
            patch("kiro_crew.cron_script.wrap_argv", return_value=(["true"], None)),
            patch("subprocess.Popen", return_value=mock_proc),
        ):
            result = run_script_sandboxed("/f.py:run", "j1", "")
        assert result["status"] == "error"
        assert error in result.get("error", "")

    @staticmethod
    def _exit_2(stderr_text):
        mock_proc = MagicMock()
        mock_proc.returncode = 2
        mock_proc.communicate.return_value = ("", stderr_text)
        with (
            patch("kiro_crew.cron_script.resolve_script_path", return_value=("/f.py", "run")),
            patch("kiro_crew.cron_script.wrap_argv", return_value=(["true"], None)),
            patch("subprocess.Popen", return_value=mock_proc),
        ):
            result = run_script_sandboxed("/f.py:run", "j1", "")
        assert result["status"] == "error"
        assert result["exit_code"] == 2
        assert "RuntimeError" not in result["error"]
        assert len(result["error"]) <= _MAX_SCRIPT_STDERR_TAIL
        assert result["error"].endswith(_SCRIPT_EXIT_NEXT_STEP)
        return result["error"]

    def test_nonzero_exit_names_its_code_and_starts_its_output_at_a_line(self):
        warnings = "".join(f"warning line {i}: something looks off\n" for i in range(1, 61))
        error = self._exit_2(warnings)
        assert error.startswith("Script exited with code 2. The end of its error output:\n")
        output = error.split("output:\n", 1)[1].split("\n\nNext: ", 1)[0]
        lines = output.split("\n")
        assert lines[-1] == "warning line 60: something looks off"
        assert all(line.startswith("warning line ") for line in lines)

    @pytest.mark.parametrize("before", ["", "short line\n" * 5])
    def test_a_last_line_longer_than_the_budget_is_shown_from_its_start(self, before):
        error = self._exit_2(before + "START" + "L" * 1000)
        assert error.startswith("Script exited with code 2. The end of its error output:\nSTARTLLL")
        assert "LLL...\n\nNext: " in error

    def test_bad_json_output_redacts_before_truncating(self, tmp_path):
        """A credential straddling the 200-char boundary must not leak its head.

        Redaction must run on the WHOLE stdout before the head slice: slicing
        first can cut a secret mid-pattern, so redaction does not match and
        the raw head reaches the diagnostic.
        """
        # Built at runtime so no credential-shaped literal lands in the repo. A
        # GitHub token with a valid checksum is redacted; an AWS key ID would stay
        # visible as an identifier.
        fake_key = github_classic(seed=61)
        # Sized so the 200-char head window ends 10 chars into the credential:
        # a slice-then-redact order keeps its first 10 chars -- too short for the
        # pattern to match, so the raw head leaks into the diagnostic.
        padding = "p" * 190
        stdout_text = padding + fake_key + "e" * 50
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_proc.communicate.return_value = (stdout_text, "")
        with (
            patch("kiro_crew.cron_script.resolve_script_path", return_value=("/f.py", "run")),
            patch("kiro_crew.cron_script.wrap_argv", return_value=(["true"], None)),
            patch("subprocess.Popen", return_value=mock_proc),
        ):
            result = run_script_sandboxed("/f.py:run", "j1", "")
        assert result["status"] == "error"
        assert fake_key[:10] not in result["error"]
        assert fake_key not in result["error"]
        # Positive proof the payload flowed through redaction (not a vacuous
        # pass on an empty diagnostic): the 200-char head window ends 10 chars
        # into the replacement marker, so its head survives the slice.
        assert "[REDACTED:" in result["error"]
        assert padding in result["error"]

    def test_stderr_redaction_input_is_bounded_to_a_window(self, tmp_path, monkeypatch):
        """The stderr-tail redaction must not copy an unbounded capture.

        ``redact_credentials`` copies its input several times, so redacting a
        gigabyte stderr could OOM the gateway. It reads only the kept 500 chars plus
        ``_REDACT_STRADDLE_MARGIN``.

        Asserted on redact's INPUT: the output cannot show whether truncated text
        was scanned. A credential straddling -500 proves the overshoot still works.
        """
        from kiro_crew import cron_script

        # Each redaction is filed by its caller: the failure reason, or the
        # run's kept output tail, so each is held to its own bound.
        seen: list[int] = []
        kept: list[int] = []
        in_output = [False]
        real_redact = cron_script.redact
        real_tail = cron_script._output_tail

        def _spy(text: str, **kw: bool) -> str:
            (kept if in_output[0] else seen).append(len(text))
            return real_redact(text, **kw)

        def _tail_spy(text: str) -> str:
            in_output[0] = True
            try:
                return real_tail(text)
            finally:
                in_output[0] = False

        monkeypatch.setattr(cron_script, "redact", _spy)
        monkeypatch.setattr(cron_script, "_output_tail", _tail_spy)
        fake_key = github_classic(seed=62)  # 40 chars, redacted by the plan
        # The key sits on a whole line inside the tail the reason shows, so its
        # mask must be shown and no part of it. A key the reason's own cut
        # severs is on a line the reason drops whole.
        # Newline-separated filler: the window then starts inside an ordinary
        # short line, so only that line's severed remainder is masked. The
        # last three lines keep the 801 chars the window's alignment needs.
        stderr_text = ("n" * 100 + "\n") * 200 + "W" * 659 + "\n" + fake_key + "\n" + "X" * 100
        mock_proc = MagicMock()
        mock_proc.returncode = 1
        mock_proc.communicate.return_value = ("", stderr_text)
        with (
            patch("kiro_crew.cron_script.resolve_script_path", return_value=("/f.py", "run")),
            patch("kiro_crew.cron_script.wrap_argv", return_value=(["true"], None)),
            patch("subprocess.Popen", return_value=mock_proc),
        ):
            result = run_script_sandboxed("/f.py:run", "j1", "")
        assert result["status"] == "error"
        assert fake_key not in result["error"]
        assert fake_key[1:] not in result["error"]
        assert "credential]\nXXXX" in result["error"]
        assert fake_key not in result["output"]
        assert seen, "redact was never called on the captured stderr"
        assert max(seen) <= _MAX_SCRIPT_STDERR_TAIL + _REDACT_STRADDLE_MARGIN
        assert kept, "redact was never called on the kept output"
        assert max(kept) <= _MAX_SCRIPT_OUTPUT_TAIL + _REDACT_STRADDLE_MARGIN

    def test_bad_output_redaction_input_is_bounded_to_a_window(self, tmp_path, monkeypatch):
        """The bad-stdout redaction must not copy an unbounded capture either.

        Same denial-of-service shape as the stderr tail, on the ``Bad output``
        diagnostic path: this cut keeps the HEAD, so its window reaches
        ``_REDACT_STRADDLE_MARGIN`` PAST the first 200 chars instead of back
        before them. A credential straddling the 200-char boundary proves the
        overshoot still lets the pattern see it whole.
        """
        from kiro_crew import cron_script

        seen: list[int] = []
        real_redact = cron_script.redact

        def _spy(text: str, **kw: bool) -> str:
            seen.append(len(text))
            return real_redact(text, **kw)

        monkeypatch.setattr(cron_script, "redact", _spy)
        fake_key = github_classic(seed=63)  # 40 chars, redacted by the plan
        # The 200-char head cut lands 10 chars into the key; the trailing run
        # pushes the capture far past the window so the bound is discriminating.
        stdout_text = "p" * 190 + fake_key + "e" * 30000
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_proc.communicate.return_value = (stdout_text, "")
        with (
            patch("kiro_crew.cron_script.resolve_script_path", return_value=("/f.py", "run")),
            patch("kiro_crew.cron_script.wrap_argv", return_value=(["true"], None)),
            patch("subprocess.Popen", return_value=mock_proc),
        ):
            result = run_script_sandboxed("/f.py:run", "j1", "")
        assert result["status"] == "error"
        assert fake_key not in result["error"]
        # No part of the straddling key survives the slice, which shows it was
        # whole inside the window when redaction ran.
        assert not any(fake_key[i : i + 8] in result["error"] for i in range(len(fake_key) - 7))
        assert seen, "redact was never called on the captured stdout"
        assert max(seen) <= _MAX_BAD_OUTPUT_HEAD + _REDACT_STRADDLE_MARGIN

    def test_grant_value_longer_than_the_margin_is_still_scrubbed(self, tmp_path):
        """The grant scrub must read the WHOLE capture, not the redact window.

        ``_scrub_grant_values`` matches a vault value only whole, so on the window a
        value longer than ``_REDACT_STRADDLE_MARGIN`` straddling its edge would leak
        its tail into ``last_error``. Exact-substring replacement does not amplify
        memory, so the whole capture is safe to scan.
        """
        # Longer than the margin, and shaped like nothing redact recognises,
        # so only the scrub stands between it and the diagnostic.
        # Multi-line, so its last lines are whole lines in the tail the reason shows.
        secret_value = ("grantval-" * 7 + "\n") * 100  # 6400 chars
        assert len(secret_value) > _REDACT_STRADDLE_MARGIN
        # Ends 100 chars before the capture's end: it STARTS well before the
        # stderr window's far edge (window = last 4596 chars), so a scrub that
        # only saw the window would see a headless fragment and skip it, and
        # the fragment's last lines would be shown.
        stderr_text = "n" * 2000 + "\n" + secret_value + "X" * 100
        mock_proc = MagicMock()
        mock_proc.returncode = 1
        mock_proc.communicate.return_value = ("", stderr_text)
        with (
            patch(
                "kiro_crew.cron_script._read_script_body",
                return_value=b"def run(ctx):\n    return None\n",
            ),
            patch(
                "kiro_crew.cron_script._secret_env_precheck",
                return_value=({"TOKEN": secret_value}, None),
            ),
            patch("kiro_crew.cron_script.resolve_script_path", return_value=("/f.py", "run")),
            patch("kiro_crew.cron_script.wrap_argv", return_value=(["true"], None)),
            patch("subprocess.Popen", return_value=mock_proc),
        ):
            result = run_script_sandboxed(
                "/f.py:run",
                "j1",
                "",
                secret_env={"TOKEN": "vault:t"},
                secret_env_pin="pin",
            )
        assert result["status"] == "error"
        # No recognisable run of the value survives -- neither the whole value
        # nor the fragment a window-scoped scrub would have left in the tail.
        assert "grantval-" not in result["error"]
        assert "[redacted-grant-value]XXXX" in result["error"]

    def test_pem_opened_before_the_tail_window_is_still_masked(self, tmp_path):
        """A PEM block spanning the whole tail window must not leak body lines.

        A PEM block has no length ceiling, so its ``-----BEGIN `` anchor can fall
        before the window. ``_pem_state_before`` finds the block still open across
        the discarded prefix, so the retained bytes are masked through the END line.
        """
        label = "OPENSSH PRIVATE" + " KEY"
        # Body lines deliberately lowercase-only: they trip neither the
        # base64-run pass nor any anchored pattern, so ONLY the open-block
        # tracking stands between them and the diagnostic.
        body = ("keybodyline" * 5 + "\n") * 120  # ~6.7KB > 500 + margin
        pem = f"-----BEGIN {label}-----\n{body}-----END {label}-----\n"
        stderr_text = pem + "trailing diagnostic context"
        mock_proc = MagicMock()
        mock_proc.returncode = 1
        mock_proc.communicate.return_value = ("", stderr_text)
        with (
            patch("kiro_crew.cron_script.resolve_script_path", return_value=("/f.py", "run")),
            patch("kiro_crew.cron_script.wrap_argv", return_value=(["true"], None)),
            patch("subprocess.Popen", return_value=mock_proc),
        ):
            result = run_script_sandboxed("/f.py:run", "j1", "")
        assert result["status"] == "error"
        assert "keybodyline" not in result["error"]
        assert "credential]" in result["error"]
        # Post-block content survives: the mask reaches the END line, not the
        # whole report.
        assert "trailing diagnostic context" in result["error"]

    def test_pem_that_never_closes_masks_the_whole_tail(self, tmp_path):
        """An unterminated over-window PEM yields the tag, not body lines."""
        label = "RSA PRIVATE" + " KEY"
        body = ("keybodyline" * 5 + "\n") * 120
        stderr_text = f"-----BEGIN {label}-----\n{body}"  # no END marker
        mock_proc = MagicMock()
        mock_proc.returncode = 1
        mock_proc.communicate.return_value = ("", stderr_text)
        with (
            patch("kiro_crew.cron_script.resolve_script_path", return_value=("/f.py", "run")),
            patch("kiro_crew.cron_script.wrap_argv", return_value=(["true"], None)),
            patch("subprocess.Popen", return_value=mock_proc),
        ):
            result = run_script_sandboxed("/f.py:run", "j1", "")
        assert result["status"] == "error"
        assert "keybodyline" not in result["error"]
        assert "credential]" in result["error"]

    def test_closed_pem_before_the_window_does_not_mask_the_tail(self, tmp_path):
        """A block that CLOSED in the discarded prefix must not cost the tail.

        The open-block test is last-BEGIN vs last-END order; a closed block
        followed by ordinary diagnostics is the common case and must report
        those diagnostics whole.
        """
        label = "EC PRIVATE" + " KEY"
        pem = f"-----BEGIN {label}-----\nshortbody\n-----END {label}-----\n"
        stderr_text = pem + ("n" * 80 + "\n") * 75 + "REAL_TERMINAL_DIAGNOSIS"
        mock_proc = MagicMock()
        mock_proc.returncode = 1
        mock_proc.communicate.return_value = ("", stderr_text)
        with (
            patch("kiro_crew.cron_script.resolve_script_path", return_value=("/f.py", "run")),
            patch("kiro_crew.cron_script.wrap_argv", return_value=(["true"], None)),
            patch("subprocess.Popen", return_value=mock_proc),
        ):
            result = run_script_sandboxed("/f.py:run", "j1", "")
        assert result["status"] == "error"
        assert "REAL_TERMINAL_DIAGNOSIS" in result["error"]

    def test_foreign_end_marker_does_not_close_an_open_key_block(self, tmp_path):
        """A certificate footer inside an open key block must not close it.

        END markers pair by LABEL: ``-----END CERTIFICATE-----`` interleaved
        inside an open ``RSA PRIVATE KEY`` block is body text. A tracker that
        paired any BEGIN with any END would treat the key as closed and hand
        its remaining body lines to the pattern pass anchor-less.
        """
        label = "RSA PRIVATE" + " KEY"
        stderr_text = (
            f"-----BEGIN {label}-----\n"
            + ("keybodyline\n" * 30)
            + "-----END CERTIFICATE-----\n"
            + ("keybodyline" * 5 + "\n") * 120  # pushes the window inside the block
            + f"-----END {label}-----\n"
            + "trailing diagnostic context"
        )
        mock_proc = MagicMock()
        mock_proc.returncode = 1
        mock_proc.communicate.return_value = ("", stderr_text)
        with (
            patch("kiro_crew.cron_script.resolve_script_path", return_value=("/f.py", "run")),
            patch("kiro_crew.cron_script.wrap_argv", return_value=(["true"], None)),
            patch("subprocess.Popen", return_value=mock_proc),
        ):
            result = run_script_sandboxed("/f.py:run", "j1", "")
        assert result["status"] == "error"
        assert "keybodyline" not in result["error"]
        assert "trailing diagnostic context" in result["error"]

    def test_severed_single_line_run_is_masked_not_reported(self, tmp_path):
        """A single-line token severed by the window start leaks no suffix.

        All-same-letter content trips no pattern, so only the severed-run rule
        keeps it out of the persisted ``last_error``.
        """
        stderr_text = "warmup line\n" + "Z" * 6000 + "\n" + ("post-token diagnostic\n" * 10)
        mock_proc = MagicMock()
        mock_proc.returncode = 1
        mock_proc.communicate.return_value = ("", stderr_text)
        with (
            patch("kiro_crew.cron_script.resolve_script_path", return_value=("/f.py", "run")),
            patch("kiro_crew.cron_script.wrap_argv", return_value=(["true"], None)),
            patch("subprocess.Popen", return_value=mock_proc),
        ):
            result = run_script_sandboxed("/f.py:run", "j1", "")
        assert result["status"] == "error"
        assert "Z" * 40 not in result["error"]
        assert "credential]" in result["error"]
        assert "post-token diagnostic" in result["error"]

    def test_whitespace_after_the_cut_does_not_unmask_the_severed_line(self, tmp_path):
        """A severed line is masked whole, wherever the credential sits on it.

        The cut can land in whitespace before the credential (an indented value, a
        wrapped ``Authorization:`` header), so masking only a leading non-whitespace
        run would pass the token through.
        """
        stderr_text = (
            ("n" * 100 + "\n") * 2
            + "authheader:"
            + " " * 60
            + "Z" * 4200
            + "\n"
            + ("post diagnostic\n" * 22)
        )
        # Geometry check: the cut lands INSIDE the whitespace run that
        # precedes the token, the exact shape a leading-run rule misses.
        window_span = 500 + _REDACT_STRADDLE_MARGIN
        cut = len(stderr_text.rstrip()) - window_span
        ws_start = stderr_text.index("authheader:") + len("authheader:")
        assert ws_start <= cut < ws_start + 60
        mock_proc = MagicMock()
        mock_proc.returncode = 1
        mock_proc.communicate.return_value = ("", stderr_text)
        with (
            patch("kiro_crew.cron_script.resolve_script_path", return_value=("/f.py", "run")),
            patch("kiro_crew.cron_script.wrap_argv", return_value=(["true"], None)),
            patch("subprocess.Popen", return_value=mock_proc),
        ):
            result = run_script_sandboxed("/f.py:run", "j1", "")
        assert result["status"] == "error"
        assert "Z" * 40 not in result["error"]
        assert "post diagnostic" in result["error"]

    def test_begin_marker_straddling_the_cut_fails_closed(self, tmp_path):
        """A BEGIN marker split by the cut must not leak the block body.

        The prefix scan cannot see the marker (incomplete before the cut) and
        the window's pattern pass cannot either (its anchor is destroyed), so
        the label is unknowable from either side; the window fails closed to
        the tag alone.
        """
        label = "RSA PRIVATE" + " KEY"
        key_open = f"-----BEGIN {label}-----"
        body = ("b" * 64 + "\n") * 68  # ~4.4KB: END stays inside the window
        stderr_text = (
            ("n" * 100 + "\n") * 50
            + key_open
            + "\n"
            + body
            + f"-----END {label}-----\n"
            + ("c" * 11 + "\n") * 10
        )
        # Geometry check: the cut lands INSIDE the BEGIN marker line.
        window_span = 500 + _REDACT_STRADDLE_MARGIN
        cut = len(stderr_text.rstrip()) - window_span
        marker_at = stderr_text.index(key_open)
        assert marker_at <= cut < marker_at + len(key_open)
        mock_proc = MagicMock()
        mock_proc.returncode = 1
        mock_proc.communicate.return_value = ("", stderr_text)
        with (
            patch("kiro_crew.cron_script.resolve_script_path", return_value=("/f.py", "run")),
            patch("kiro_crew.cron_script.wrap_argv", return_value=(["true"], None)),
            patch("subprocess.Popen", return_value=mock_proc),
        ):
            result = run_script_sandboxed("/f.py:run", "j1", "")
        assert result["status"] == "error"
        assert "b" * 40 not in result["error"]
        assert "credential]" in result["error"]

    def test_begin_marker_after_the_cut_on_the_severed_line_keeps_its_block_masked(self, tmp_path):
        """Masking the severed line must not delete a BEGIN anchor it carries.

        An inline key (``Error: ... -----BEGIN ...``) puts BEGIN after the cut on
        the severed line; deleting that line whole would leave the key body
        unmatched. The marker walk continues through it and masks through END.
        """
        label = "RSA PRIVATE" + " KEY"
        key_open = f"-----BEGIN {label}-----"
        body = ("b" * 64 + "\n") * 68
        stderr_text = (
            ("n" * 100 + "\n") * 44
            + "Error: dumping key "
            + key_open
            + "\n"
            + body
            + f"-----END {label}-----\n"
            + ("c" * 11 + "\n") * 9
        )
        # Geometry check: the cut lands inside the prose BEFORE the marker.
        window_span = 500 + _REDACT_STRADDLE_MARGIN
        cut = len(stderr_text.rstrip()) - window_span
        assert stderr_text.index("Error:") <= cut < stderr_text.index(key_open)
        mock_proc = MagicMock()
        mock_proc.returncode = 1
        mock_proc.communicate.return_value = ("", stderr_text)
        with (
            patch("kiro_crew.cron_script.resolve_script_path", return_value=("/f.py", "run")),
            patch("kiro_crew.cron_script.wrap_argv", return_value=(["true"], None)),
            patch("subprocess.Popen", return_value=mock_proc),
        ):
            result = run_script_sandboxed("/f.py:run", "j1", "")
        assert result["status"] == "error"
        assert "b" * 40 not in result["error"]
        assert "c" * 11 in result["error"]

    def test_inline_prefixed_begin_marker_split_by_the_cut_fails_closed(self, tmp_path):
        """Inline prose before a marker must not defeat the severed-BEGIN rule.

        With the cut inside the marker and prose before it, neither side holds a
        complete marker, so the rule checks the pre-cut line's suffix and fails
        closed to the tag.
        """
        label = "RSA PRIVATE" + " KEY"
        key_open = f"-----BEGIN {label}-----"
        body = ("b" * 64 + "\n") * 68
        stderr_text = (
            ("n" * 100 + "\n") * 44
            + "Error: dumping key "
            + key_open
            + "\n"
            + body
            + f"-----END {label}-----\n"
            + ("c" * 11 + "\n") * 10
        )
        # Geometry check: the cut lands INSIDE the marker, after inline prose.
        window_span = 500 + _REDACT_STRADDLE_MARGIN
        cut = len(stderr_text.rstrip()) - window_span
        marker_at = stderr_text.index(key_open)
        assert marker_at < cut < marker_at + len(key_open)
        mock_proc = MagicMock()
        mock_proc.returncode = 1
        mock_proc.communicate.return_value = ("", stderr_text)
        with (
            patch("kiro_crew.cron_script.resolve_script_path", return_value=("/f.py", "run")),
            patch("kiro_crew.cron_script.wrap_argv", return_value=(["true"], None)),
            patch("subprocess.Popen", return_value=mock_proc),
        ):
            result = run_script_sandboxed("/f.py:run", "j1", "")
        assert result["status"] == "error"
        assert "b" * 40 not in result["error"]
        assert "credential]" in result["error"]


class TestRunScriptSandboxedTimeout:
    """Test for run_script_sandboxed TimeoutExpired handler."""

    def test_script_timeout_returns_error(self):
        import subprocess as sp

        mock_proc = MagicMock()
        # CRITICAL: a bare MagicMock pid coerces to 1 via __index__, and the
        # timeout cleanup path would then run os.killpg(1, SIGKILL) ==
        # kill(-1, SIGKILL) — SIGKILLing every process this uid owns.
        # Always give mocked Popen objects a real, nonexistent int pid.
        # nosemgrep: kirocrew.mock-pid-allocatable -- pre-existing literal pid on a mocked process moved verbatim; tracked for a de-flake pass
        mock_proc.pid = 2**22 + 12345  # > PID_MAX default, never a real pid
        mock_proc.communicate.side_effect = [sp.TimeoutExpired("cmd", 30), ("", "")]
        with (
            patch("kiro_crew.cron_script.resolve_script_path", return_value=("/f.py", "run")),
            patch("kiro_crew.cron_script.wrap_argv", return_value=(["true"], None)),
            patch("subprocess.Popen", return_value=mock_proc),
            patch(
                # Stub the reap at the shim: on Windows it runs `taskkill` through
                # subprocess.run, which the Popen patch above would hijack. The kill
                # itself is covered in TestKillBroadcastGuard.
                "kiro_crew.platform_compat.kill_process_tree",
                return_value=True,
            ) as mock_tree,
        ):
            result = run_script_sandboxed("/f.py:run", "j1", "", timeout=30)
        assert result["status"] == "error"
        assert "timed out" in result["error"]
        assert "30s" in result["error"]
        # communicate() does not kill the child on timeout, so the handler MUST
        # reap it — otherwise a timed-out cron leaks a live subprocess tree.
        if pc.IS_POSIX:
            # POSIX takes the os.killpg branch when a pgid resolves; the mocked
            # pid does not exist, so _resolve_safe_pgid returns None and the
            # shim is the fallback. Either way the process must be signalled.
            assert mock_tree.called or mock_proc.kill.called
        else:
            mock_tree.assert_called_once_with(mock_proc.pid, pc.SIGKILL)


class TestKillBroadcastGuard:
    """_resolve_safe_pgid must never let a kill path degenerate into kill(-1)."""

    def test_mock_pid_refused(self):
        from kiro_crew.cron_script import _resolve_safe_pgid

        assert _resolve_safe_pgid(MagicMock()) is None  # MagicMock pid -> not int

    def test_pid_one_refused(self):
        from kiro_crew.cron_script import _resolve_safe_pgid

        proc = MagicMock()
        # nosemgrep: kirocrew.mock-pid-allocatable -- pre-existing pid the broadcast guard must refuse moved verbatim; only the pgid resolver reads it
        proc.pid = 1
        assert _resolve_safe_pgid(proc) is None

    def test_negative_pid_refused(self):
        from kiro_crew.cron_script import _resolve_safe_pgid

        proc = MagicMock()
        # nosemgrep: kirocrew.mock-pid-allocatable -- pre-existing pid the broadcast guard must refuse moved verbatim; only the pgid resolver reads it
        proc.pid = -1
        assert _resolve_safe_pgid(proc) is None

    def test_bool_pid_refused(self):
        from kiro_crew.cron_script import _resolve_safe_pgid

        proc = MagicMock()
        proc.pid = True  # bool is an int subclass; type() check must reject it
        assert _resolve_safe_pgid(proc) is None

    def test_own_pgid_refused(self):
        import os

        from kiro_crew.cron_script import _resolve_safe_pgid

        proc = MagicMock()
        proc.pid = os.getpid()  # our own group -> must refuse (self-kill)
        assert _resolve_safe_pgid(proc) is None

    def test_kill_proc_group_never_calls_killpg_for_mock(self):
        """A bare-mock pid must never reach a group kill — the original footgun.

        ``os.killpg`` does not exist on Windows, so patching it by name raises
        AttributeError there. Use ``create=True``: the assertion we care about
        is that the attribute is never *called*, which holds on both platforms
        (on Windows ``_resolve_safe_pgid`` returns None so the killpg branch is
        unreachable, and ``kill_process_tree`` takes the taskkill path).
        """
        from kiro_crew.cron_script import _kill_proc_group

        proc = MagicMock()  # bare mock pid — the original footgun
        with (
            patch_on_this_thread("os.killpg", create=True) as mock_killpg,
            patch(
                # Windows: _kill_proc_group reaps via taskkill before the
                # single-process fallback. Stub it so the test never shells out.
                "kiro_crew.platform_compat.kill_process_tree",
                side_effect=OSError("stubbed"),
            ),
        ):
            _kill_proc_group(proc)
        mock_killpg.assert_not_called()
        proc.kill.assert_called_once()

    @pytest.mark.skipif(
        not pc.IS_POSIX,
        reason="POSIX broadcast guard (killpg/getpgid); Windows takes the taskkill path",
    )
    def test_shim_kill_process_tree_refuses_mock_pid(self):
        """platform_compat.kill_process_tree: non-int pid must raise, never killpg."""
        import pytest as _pytest

        from kiro_crew import platform_compat

        with (
            patch_on_this_thread("os.killpg") as mock_killpg,
            patch_on_this_thread("os.kill") as mock_kill,
        ):
            with _pytest.raises(ValueError):
                platform_compat.kill_process_tree(MagicMock(), platform_compat.SIGKILL)
        mock_killpg.assert_not_called()
        mock_kill.assert_not_called()

    @pytest.mark.skipif(
        not pc.IS_POSIX,
        reason="POSIX broadcast guard (killpg/getpgid); Windows takes the taskkill path",
    )
    def test_shim_kill_process_tree_broadcast_pgid_degrades_to_pid_kill(self):
        """platform_compat.kill_process_tree: pgid<=1 degrades to scoped os.kill."""
        from kiro_crew import platform_compat

        target = 2**22 + 31337
        with (
            patch_on_this_thread("os.getpgid", return_value=1),
            patch_on_this_thread("os.killpg") as mock_killpg,
            patch_on_this_thread("os.kill") as mock_kill,
        ):
            assert platform_compat.kill_process_tree(target, platform_compat.SIGKILL) is True
        mock_killpg.assert_not_called()
        mock_kill.assert_called_once_with(target, platform_compat.SIGKILL)

    @pytest.mark.skipif(pc.IS_POSIX, reason="Windows taskkill /T branch of kill_process_tree")
    def test_shim_kill_process_tree_uses_taskkill_on_windows(self):
        """Windows has no process groups: the shim must reap via ``taskkill /T``.

        This is the Windows counterpart to the two POSIX broadcast-guard tests
        above — same invariant (kill the whole tree, never broadcast), different
        mechanism, so it needs its own coverage rather than a bare skip.
        """
        import ntpath

        from kiro_crew import platform_compat

        target = 2**22 + 31337
        completed = MagicMock(returncode=0, stdout=b"", stderr=b"")
        with patch("subprocess.run", return_value=completed) as mock_run:
            assert platform_compat.kill_process_tree(target, platform_compat.SIGKILL) is True
        argv = mock_run.call_args.args[0]
        # argv[0] may be a bare name or an absolute trusted-system path
        # (kill_process_tree resolves taskkill from GetSystemDirectoryW rather
        # than trusting %PATH%), so match on the basename and its .exe suffix.
        assert ntpath.basename(argv[0]).lower() in ("taskkill", "taskkill.exe")
        assert "/T" in argv and "/F" in argv  # whole tree, forced
        assert str(target) in argv

    def test_cancel_flag_cleared_when_terminate_fails(self):
        """kill_running_process: signal never delivered -> flag must not leak.

        Otherwise a later natural completion would be misreported as cancelled
        by _unregister_proc.
        """
        from kiro_crew.cron_script import (
            _CANCELLED_PROC_JOBS,
            _RUNNING_PROCS,
            kill_running_process,
        )

        proc = MagicMock()
        # nosemgrep: kirocrew.mock-pid-allocatable -- pre-existing literal pid on a mocked process moved verbatim; tracked for a de-flake pass
        proc.pid = 2**22 + 54321  # nonexistent real int pid
        proc.poll.return_value = None  # "still running"
        proc.returncode = None
        proc.terminate.side_effect = OSError("terminate failed")
        _RUNNING_PROCS["flagleak"] = proc
        try:
            # No group and no tree to signal, so terminate() is what is left to try.
            with (
                patch("kiro_crew.cron_script._resolve_safe_pgid", return_value=None),
                patch.object(pc, "kill_process_tree", side_effect=ProcessLookupError),
            ):
                assert kill_running_process("flagleak") is False
            proc.terminate.assert_called_once_with()
            assert "flagleak" not in _CANCELLED_PROC_JOBS
        finally:
            _RUNNING_PROCS.pop("flagleak", None)
            _CANCELLED_PROC_JOBS.discard("flagleak")


class TestResolveInternalSecret:
    """Secret resolution falls back to .local_secret when env is unset."""

    def test_uses_env_when_set(self, tmp_path):
        with (
            patch.dict(os.environ, {"KIROCREW_INTERNAL_SECRET": "fromenv"}),
            patch("kiro_crew.config.loader.config_dir", return_value=tmp_path),
        ):
            (tmp_path / ".local_secret").write_text("fromfile")
            assert _resolve_internal_secret(5476) == "fromenv"

    def test_falls_back_to_local_secret_file(self, tmp_path):
        (tmp_path / ".local_secret").write_text("filesecret\n")
        env = {k: v for k, v in os.environ.items() if k != "KIROCREW_INTERNAL_SECRET"}
        with (
            patch.dict(os.environ, env, clear=True),
            patch("kiro_crew.config.loader.config_dir", return_value=tmp_path),
        ):
            assert _resolve_internal_secret(5476) == "filesecret"

    def test_empty_when_neither_present(self, tmp_path):
        env = {k: v for k, v in os.environ.items() if k != "KIROCREW_INTERNAL_SECRET"}
        with (
            patch.dict(os.environ, env, clear=True),
            patch("kiro_crew.config.loader.config_dir", return_value=tmp_path),
        ):
            assert _resolve_internal_secret(5476) == ""

    def test_env_empty_string_falls_back_to_file(self, tmp_path):
        (tmp_path / ".local_secret").write_text("filesecret")
        with (
            patch.dict(os.environ, {"KIROCREW_INTERNAL_SECRET": ""}),
            patch("kiro_crew.config.loader.config_dir", return_value=tmp_path),
        ):
            assert _resolve_internal_secret(5476) == "filesecret"

    def test_run_script_writes_local_secret_to_sandbox_when_env_unset(self, tmp_path):
        """End-to-end: run_script_sandboxed hands the sandbox the .local_secret value."""
        (tmp_path / ".local_secret").write_text("realsecret\n")
        captured = {}

        def fake_popen(argv, **kwargs):
            sf = kwargs.get("env", {}).get("_KIROCREW_SECRET_FILE")
            captured["secret"] = open(sf).read() if sf else None
            proc = MagicMock()
            proc.returncode = 0
            proc.communicate.return_value = ('{"status": "ok"}', "")
            return proc

        env = {k: v for k, v in os.environ.items() if k != "KIROCREW_INTERNAL_SECRET"}
        with (
            patch.dict(os.environ, env, clear=True),
            patch("kiro_crew.config.loader.config_dir", return_value=tmp_path),
            patch("kiro_crew.cron_script.resolve_script_path", return_value=("/f.py", "run")),
            patch("kiro_crew.cron_script.wrap_argv", return_value=(["true"], None)),
            patch("subprocess.Popen", side_effect=fake_popen),
        ):
            run_script_sandboxed("/f.py:run", "j1", "", timeout=30)
        assert captured["secret"] == "realsecret"


def _secret_file_seen_by_the_child(tmp_path) -> dict:
    """Run a script cron and report the secret file as the child finds it at spawn."""
    (tmp_path / ".local_secret").write_text("realsecret\n")
    seen: dict = {}

    def fake_popen(argv, **kwargs):
        seen["path"] = kwargs["env"]["_KIROCREW_SECRET_FILE"]
        seen["secret"] = open(seen["path"]).read()
        if sys.platform == "win32":
            advapi32, kernel32 = launcher._win()
            handle, _is_dir = launcher.open_entry(kernel32, seen["path"])
            try:
                seen["label"] = launcher.read_label(advapi32, handle)
            finally:
                launcher.close_entry(kernel32, handle)
        proc = MagicMock()
        proc.returncode = 0
        proc.communicate.return_value = ('{"status": "ok"}', "")
        return proc

    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_INTERNAL_SECRET"}
    with (
        patch.dict(os.environ, env, clear=True),
        patch("kiro_crew.config.loader.config_dir", return_value=tmp_path),
        patch("kiro_crew.cron_script.resolve_script_path", return_value=("/f.py", "run")),
        patch("kiro_crew.cron_script.wrap_argv", return_value=(["true"], None)),
        patch("subprocess.Popen", side_effect=fake_popen),
    ):
        run_script_sandboxed("/f.py:run", "j1", "")
    return seen


class TestTheSecretFileIsOutOfLowIntegrityReach:
    """On Windows a Low-integrity process of the same account cannot read the secret file."""

    @pytest.mark.skipif(sys.platform != "win32", reason="integrity labels are Windows only")
    def test_the_file_is_born_under_the_harness_mask_s_hide_label(self, tmp_path):
        seen = _secret_file_seen_by_the_child(tmp_path)
        assert seen["secret"] == "realsecret"
        assert launcher.label_matches(seen["label"], launcher.HIDE, False)
        assert not os.path.exists(os.path.dirname(seen["path"]))

    @pytest.mark.skipif(sys.platform == "win32", reason="the path every other platform keeps")
    def test_elsewhere_the_file_stays_in_the_temp_dir(self, tmp_path):
        seen = _secret_file_seen_by_the_child(tmp_path)
        assert os.path.dirname(seen["path"]) == tempfile.gettempdir()
        assert not os.path.exists(seen["path"])

    def test_a_folder_that_cannot_be_labelled_is_used_as_it_is(self, monkeypatch, caplog):
        def refuse():
            raise OSError(5, "the Win32 calls are not available")

        monkeypatch.setattr(pc, "IS_WINDOWS", True)
        monkeypatch.setattr(launcher, "_win", refuse)
        with caplog.at_level(logging.WARNING, logger=cron_facade.logger.name):
            folder = cron_facade._secret_file_dir()
        assert folder is not None
        try:
            assert os.path.isdir(folder)
            assert "could not label the script cron's secret folder" in caplog.text
        finally:
            shutil.rmtree(folder, ignore_errors=True)


class TestPostKillDrainTimeoutHardening:
    """The post-kill drain must not leak pipes or mislabel the kill-path result.

    The bounded ``communicate(timeout=5)`` after the group SIGKILL can itself raise
    ``TimeoutExpired`` when the pipes never reach EOF. The ``PIPE`` fds must still
    close (``Popen._communicate`` closes them only at EOF), and
    ``run_command_sandboxed`` must still report a timeout, not "Command failed".
    """

    def test_script_drain_timeout_closes_pipes_and_keeps_contract(self):
        import subprocess as sp

        mock_proc = MagicMock()
        # A bare MagicMock pid coerces to 1 via __index__, and os.killpg(1, sig)
        # is kill(-1, sig) — see TestKillBroadcastGuard.
        # nosemgrep: kirocrew.mock-pid-allocatable -- pre-existing literal pid on a mocked process moved verbatim; tracked for a de-flake pass
        mock_proc.pid = 2**22 + 12345  # > PID_MAX default, never a real pid
        # BOTH the initial read and the post-kill drain time out.
        mock_proc.communicate.side_effect = sp.TimeoutExpired("cmd", 30)
        with (
            patch("kiro_crew.cron_script.resolve_script_path", return_value=("/f.py", "run")),
            patch("kiro_crew.cron_script.wrap_argv", return_value=(["true"], None)),
            # This thread's spawn only: the path resolver's pool spawns its children on
            # its own thread, and a mock there would count their pipe closes here.
            patch_on_this_thread("subprocess.Popen", return_value=mock_proc),
            patch(
                # Stub the reap at the shim, NOT via the subprocess.Popen patch above:
                # same reason as TestRunScriptSandboxedTimeout.
                "kiro_crew.platform_compat.kill_process_tree",
                return_value=True,
            ),
        ):
            result = run_script_sandboxed("/f.py:run", "j1", "", timeout=30)
        # The drain's own timeout must neither escape nor alter the contract.
        assert result == {"status": "error", "error": "Script timed out after 30s"}
        # The fd-leak assertion: both pipes closed even though EOF never came.
        mock_proc.stdout.close.assert_called_once()
        mock_proc.stderr.close.assert_called_once()

    def test_a_timed_out_script_keeps_what_it_printed(self):
        import subprocess as sp

        mock_proc = MagicMock()
        # nosemgrep: kirocrew.mock-pid-allocatable -- literal pid above PID_MAX on a mocked process, as the test above
        mock_proc.pid = 2**22 + 12345  # > PID_MAX default, never a real pid
        # The run's read times out; the post-kill drain returns what was printed.
        mock_proc.communicate.side_effect = [
            sp.TimeoutExpired("cmd", 30),
            ("step 1 done\nwaiting on the API\n", "slow\n"),
        ]
        with (
            patch("kiro_crew.cron_script.resolve_script_path", return_value=("/f.py", "run")),
            patch("kiro_crew.cron_script.wrap_argv", return_value=(["true"], None)),
            patch("subprocess.Popen", return_value=mock_proc),
            patch("kiro_crew.platform_compat.kill_process_tree", return_value=True),
        ):
            result = run_script_sandboxed(
                "/f.py:run", "j1", "", timeout=30
            )  # flake-ok: mocked wait
        assert result == {
            "status": "error",
            "error": "Script timed out after 30s",
            "output": "step 1 done\nwaiting on the API\n\nstderr:\nslow",
        }

    def test_command_drain_timeout_closes_pipes_and_keeps_contract(self, monkeypatch):
        import subprocess as sp

        # See TestRunCommandSandboxed._passthrough_sandbox: bypass the OS-sandbox
        # wrap and the runtime shell probe so this exercises only the kill path.
        monkeypatch.setattr("kiro_crew.cron_script.wrap_argv", lambda argv, **k: (list(argv), None))
        monkeypatch.setattr("kiro_crew.cron_script._resolve_command_shell", lambda: "sh")
        mock_proc = MagicMock()
        # nosemgrep: kirocrew.mock-pid-allocatable -- pre-existing literal pid on a mocked process moved verbatim; tracked for a de-flake pass
        mock_proc.pid = 2**22 + 12345  # > PID_MAX default, never a real pid
        mock_proc.communicate.side_effect = sp.TimeoutExpired("cmd", 30)
        with (
            # This thread's spawn only, as in the script test above.
            patch_on_this_thread("subprocess.Popen", return_value=mock_proc),
            patch("kiro_crew.platform_compat.kill_process_tree", return_value=True),
        ):
            result = run_command_sandboxed("sleep 30", timeout=30)
        # A timed-out command must report the timeout, not "Command failed".
        assert result == {
            "status": "error",
            "output": "Error: Command timed out after 30s",
            "exit_code": -1,
            "timed_out": True,
        }
        mock_proc.stdout.close.assert_called_once()
        mock_proc.stderr.close.assert_called_once()


class TestCronSpawnTiersAreAligned:
    """The two cron spawn paths must ask for the SAME sandbox tier.

    A weaker script tier would leave ``~/.aws/credentials``, ``~/.kube``,
    ``~/.netrc`` and similar files readable by agent-written code. The tests pin
    the alignment, not the literal, so moving ONE path fails here.
    """

    def _capture_mode(self, monkeypatch):
        """Record the ``mode`` each wrap_argv call asks for."""
        seen: list[str] = []

        def _fake(argv, **kwargs):
            seen.append(kwargs.get("mode", "<default>"))
            return (list(argv), None)

        monkeypatch.setattr("kiro_crew.cron_script.wrap_argv", _fake)
        return seen

    def test_an_ungranted_script_asks_for_the_same_tier_as_a_command(
        self, tmp_path, monkeypatch, posix_test_shell
    ):
        """The alignment itself: neither path may be wider than the other."""
        monkeypatch.setattr(
            "kiro_crew.cron_script._resolve_command_shell", lambda: posix_test_shell
        )
        monkeypatch.setattr("kiro_crew.cron_script.Path.home", lambda: tmp_path)
        crons_dir = tmp_path / ".kirocrew" / "crons"
        crons_dir.mkdir(parents=True)
        script = crons_dir / "aligned.py"
        script.write_text("def run(ctx):\n    return None\n")

        script_modes = self._capture_mode(monkeypatch)
        run_script_sandboxed(f"{script}:run", job_id="job-align", timeout=10)

        command_modes = self._capture_mode(monkeypatch)
        run_command_sandboxed("true", timeout=10)

        assert script_modes, "the script path never reached wrap_argv"
        assert command_modes, "the command path never reached wrap_argv"
        # The ungranted script spawn is the LAST wrap_argv call the script path
        # makes (a shell probe may precede it); same for the command path.
        assert script_modes[-1] == command_modes[-1]

    def test_an_ungranted_script_is_not_handed_the_wide_profile(self, tmp_path, monkeypatch):
        """``standard`` leaves every credential store open — never the default here."""
        monkeypatch.setattr("kiro_crew.cron_script.Path.home", lambda: tmp_path)
        crons_dir = tmp_path / ".kirocrew" / "crons"
        crons_dir.mkdir(parents=True)
        script = crons_dir / "narrow.py"
        script.write_text("def run(ctx):\n    return None\n")

        modes = self._capture_mode(monkeypatch)
        run_script_sandboxed(f"{script}:run", job_id="job-narrow", timeout=10)

        assert modes[-1] == "cc"
        assert "standard" not in modes

    def test_a_secret_granted_script_still_takes_the_narrowest_tier(self, tmp_path, monkeypatch):
        """A grant is the operator-approved route, and it tightens rather than widens.

        A grant puts the approved secrets in the child's environment, so it
        must keep running ``strict`` — the alignment above must not have
        widened the granted branch to ``cc``.
        """
        monkeypatch.setattr("kiro_crew.cron_script.Path.home", lambda: tmp_path)
        crons_dir = tmp_path / ".kirocrew" / "crons"
        crons_dir.mkdir(parents=True)
        script = crons_dir / "granted.py"
        script.write_text("def run(ctx):\n    return None\n")

        modes = self._capture_mode(monkeypatch)
        monkeypatch.setattr(
            "kiro_crew.cron_script._secret_env_precheck",
            lambda *a, **k: ({"TOKEN": "v"}, ""),
        )
        run_script_sandboxed(
            f"{script}:run",
            job_id="job-granted",
            timeout=10,
            secret_env={"TOKEN": "vault:t"},
            secret_env_pin="pin",
        )

        assert modes[-1] == "strict"
