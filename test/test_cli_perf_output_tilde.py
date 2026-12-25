"""RED on main: `kirocrew perf sample --output ~/sub/x.folded` does not expand `~`.

`cli_perf._write_artifact(output, text)` is handed `args.output` verbatim as a
`Path`, and `--output` is `type=Path` with no `expanduser()`. So a `~`-prefixed
output path is written to a LITERAL directory named `~` under the process CWD
instead of the operator's home. Every other caller-supplied path in the CLI
(`cli_commands_app`, `cli_config`, `cli_commands_gateway_api`, ...) calls
`Path(...).expanduser()`; this one is the outlier.

How it is hit: an operator (or an agent, which can run any CLI command) runs
`KIROCREW_DEBUG=1 kirocrew perf sample --call m:f --output ~/profiles/p.folded`
and the profile silently lands in `./~/profiles/p.folded`, not `~/profiles/`.

Smallest fix: `_write_artifact` (or the two call sites) expands the path:
`output = output.expanduser()` before `output.parent.mkdir(...)`.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from kiro_crew import cli_perf, platform_compat
from kiro_crew.testing.links import make_dir_link


def test_write_artifact_expands_leading_tilde(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # Windows home
    # Run from a scratch CWD so a literal "~" dir, if created, is visible here.
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)

    # The exact shape argparse hands _write_artifact for `--output ~/prof/p.folded`.
    out = Path("~/prof/p.folded")
    ok = cli_perf._write_artifact(out, "folded-stacks-body")
    assert ok, "write should succeed"

    expanded = home / "prof" / "p.folded"
    literal = cwd / "~" / "prof" / "p.folded"

    # RED on main: the profile lands under a literal "~" in CWD, not in $HOME.
    assert (
        not literal.exists()
    ), f"profile was written to a literal '~' dir: {literal} — `~` was not expanded"
    assert expanded.exists(), f"profile should have been written under $HOME at {expanded}"
    assert expanded.read_text(encoding="utf-8") == "folded-stacks-body"


def test_write_artifact_unresolvable_tilde_user_does_not_crash(tmp_path, monkeypatch, capsys):
    # A `~user` naming no account makes Path.expanduser() raise RuntimeError on
    # POSIX (Windows ntpath builds a sibling profile path instead, so the raise
    # is stubbed rather than provoked by a real username -- the test must get the
    # same verdict on every platform). The expansion runs inside _write_artifact's
    # write-error handler, so this returns False with a diagnostic rather than a
    # traceback over an already-collected profile.
    monkeypatch.chdir(tmp_path)

    def _raise(_self):
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(Path, "expanduser", _raise)

    ok = cli_perf._write_artifact(Path("~nosuchuser/prof/p.folded"), "folded-stacks-body")

    assert ok is False, "an unresolvable ~user must be reported, not raised"
    err = capsys.readouterr().err
    assert "Could not write the profile" in err
    # Nothing is written under a literal "~nosuchuser..." dir either.
    assert not (tmp_path / "~nosuchuser").exists()


def test_write_artifact_requests_owner_only_lockdown(tmp_path, monkeypatch):
    # `mode=0o600` alone is a no-op on Windows (fchmod_safe), so the profile would
    # keep the DACL its folder grants by inheritance. The write must ask for
    # restrict_to_owner, which applies the owner-only DACL there and chmod 0o600
    # on POSIX. Spy on the call so the check runs on every platform.
    seen: dict = {}
    real = cli_perf.atomic_write

    def _spy(path, text, **kwargs):
        seen.update(kwargs)
        return real(path, text, **kwargs)

    monkeypatch.setattr(cli_perf, "atomic_write", _spy)
    out = tmp_path / "p.folded"

    assert cli_perf._write_artifact(out, "folded-stacks-body") is True
    assert seen.get("restrict_to_owner") is True
    assert out.read_text(encoding="utf-8") == "folded-stacks-body"
    if os.name != "nt":
        assert out.stat().st_mode & 0o777 == 0o600


def test_write_artifact_keeps_the_profile_when_lockdown_fails(tmp_path, monkeypatch, caplog):
    # Where owner-only permissions cannot be applied (a POSIX mount whose chmod
    # fails), the collected profile is still written, as before, and the failure
    # is logged. The real atomic_write runs; only the platform lockdown fails.
    def _fail(path):
        raise OSError("cannot restrict")

    monkeypatch.setattr(platform_compat, "restrict_to_owner", _fail)
    out = tmp_path / "p.folded"

    with caplog.at_level(logging.WARNING, logger="kiro_crew.atomic_write"):
        assert cli_perf._write_artifact(out, "x") is True
    assert out.read_text(encoding="utf-8") == "x"
    assert "could not apply owner-only permissions" in caplog.text


def test_write_artifact_accepts_linked_parent(tmp_path):
    # restrict_to_owner refuses a parent that is a link, but the operator names
    # --output, and macOS ``/tmp`` is a symlink to ``/private/tmp``. The write
    # must land in the link's target instead of throwing the profile away.
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    linked = tmp_path / "linked"
    # A junction on Windows (no privilege needed), a symlink elsewhere.
    make_dir_link(linked, real_dir)

    assert cli_perf._write_artifact(linked / "p.folded", "body") is True
    assert (real_dir / "p.folded").read_text(encoding="utf-8") == "body"
