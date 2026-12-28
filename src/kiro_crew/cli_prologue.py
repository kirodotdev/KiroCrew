"""What every ``kirocrew`` command does around reading its arguments.

``kiro_crew.cli.main`` takes these steps for every command, and ``gateway_entry`` for a
gateway start that does not load the other commands, so the two cannot drift apart:
:func:`before_arguments` first, :func:`after_arguments` once the command is known, and
:func:`_exit_on_pending_save` around the whole run.

Split out of ``kiro_crew.cli``, which stays the import path and the patch target: every
name here is reached as ``kiro_crew.cli.<name>``, and a patch through that facade reaches
this module (``kiro_crew._facade_mirror``). Nothing here imports the facade.
"""

from __future__ import annotations

import argparse
import functools
import logging
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import NoReturn

from kiro_crew import console_ascii, platform_compat, sandbox_launch_mark
from kiro_crew.config import config_dir
from kiro_crew.config.loader import PendingEditBlocksSave
from kiro_crew.config.paths import peek_data_home
from kiro_crew.config.superseded_defaults import hold_auto_adoption
from kiro_crew.port_env import refuse_unusable_port
from kiro_crew.project_dir import detect_project_dir


def before_arguments() -> None:
    """The steps ahead of the parser: output, the inherited sandbox marker, the port."""
    # On Windows, force stdout/stderr to UTF-8 BEFORE anything prints: non-ASCII
    # output otherwise raises UnicodeEncodeError under the cp1252 default when
    # stdout is a pipe (a detached gateway). On POSIX, an ASCII-only stdout
    # replaces glyphs instead of raising. Must be the first statement: the
    # KIROCREW_PORT error below prints non-ASCII glyphs.
    platform_compat.ensure_utf8_console()

    # A gateway that another package's entry point starts (an edition's own
    # ``python -m <edition>``) loads the rest of its modules from the boot image too.
    # ``python -m kiro_crew`` and the console script did this before they imported the CLI.
    if sys.argv[1:2] == ["gateway"]:
        from kiro_crew._bootstrap import prepare_gateway_imports

        prepare_gateway_imports()

    # Clear any INHERITED sandbox-active marker before any argv-wrapping path
    # can run. KIROCREW_SANDBOX_ACTIVE tells the sandbox layer that OS isolation
    # is already active, so it skips re-wrapping (nested-sandbox passthrough).
    # Its ONLY legitimate setter is the namespace launcher's in-sandbox main()
    # — a separate process. A real sandboxed child never runs this CLI
    # entrypoint, so a value present here can only be forged/inherited from the
    # gateway's own environment; trusting it would let an operator env-inject a
    # full sandbox bypass for every agent/tool spawn. Drop it so only the
    # launcher's in-namespace set is ever honored. Its companion tier record
    # KIROCREW_SANDBOX_LEVEL gets the same treatment: a stale inherited value
    # would be read as the ACTIVE tier by a descendant's passthrough and
    # corrupt its downgrade audit.
    #
    # Noted first, because the governance tier asks later where this process takes its
    # ceiling from (``sandbox_launch_mark``). That answer picks a source, not a looser one.
    sandbox_launch_mark.note()
    os.environ.pop("KIROCREW_SANDBOX_ACTIVE", None)
    os.environ.pop("KIROCREW_SANDBOX_LEVEL", None)
    # This entrypoint is never the app backend that owns the audit client, so a CLI child
    # of a backend must not claim it (``apps/sel_client.py``, ``_owns_client``): it keeps the
    # real writer. An id that is no process id makes the claim someone else's; a claim a
    # backend already made stays. Not imported from there: that module claims on import.
    os.environ.setdefault("KIROCREW_SEL_CLIENT_PID", "0")

    # Validate KIROCREW_PORT early — fail fast before anything else loads.
    # Range as well as type: an in-range check that lives only in the binder
    # would let `KIROCREW_PORT=70000 kirocrew service install` bake an
    # unbindable port into a service definition and report success, leaving a
    # gateway that dies on every start. Rejecting here keeps ONE policy for
    # every entry point rather than a second one per consumer.
    refuse_unusable_port()


def after_arguments(args: argparse.Namespace) -> None:
    """The steps ahead of the command's own: output, the root refusal, the project folder."""
    # A PowerShell capture decodes with the OEM code page, so off a Windows terminal
    # the symbols are spelled in ASCII instead (no-op on POSIX and on a console).
    # After parsing, so an abbreviated ``--js`` counts as the ``--json`` it resolves to.
    console_ascii.use_ascii_symbols_off_windows_terminal(args, sys.argv[1:])

    # Before anything can write into the data home, project detection included
    # (its saved-path lookup creates the home): a root run aimed at a person's
    # own home would leave files that person cannot read.
    from kiro_crew.data_home_owner import (
        posix_root_allowed_command,
        root_run_refusal,
        set_data_home_create_skipped,
    )

    set_data_home_create_skipped(False)
    refusal = root_run_refusal(peek_data_home(), args.command, sys.argv[1:])
    if refusal:
        print(refusal, file=sys.stderr)
        sys.exit(1)

    # ``stop`` and ``service`` may run as root, but they must not create a
    # missing data home: project detection's saved-path lookup would do that
    # through ``config_dir()``. The same run stays write-blocked on that home
    # even if a gateway it starts creates the home before the command returns.
    root_allowed = posix_root_allowed_command(args.command)
    set_data_home_create_skipped(root_allowed and not peek_data_home().exists())

    if not root_allowed and not os.environ.get("KIROCREW_PROJECT_DIR"):
        detected = _detect_project_dir()
        if detected:
            os.environ["KIROCREW_PROJECT_DIR"] = detected


def refuse_failed_composition(exc: Exception) -> NoReturn:
    """End a run whose platform context could not be composed: nothing runs without it."""
    # LTS build: governance rules that did not load stop Crew here, before any
    # server binds, with what failed and the fix.
    from kiro_crew.lts_boot import refuse_policy_boot

    refuse_policy_boot(exc)
    # Still fail-closed: the command never runs. The error already names what
    # failed and how (e.g. "unknown governed key 'sandbox.enabeld' (fail-closed)"),
    # so print it on one line and exit 1 instead of a traceback; doctor shows the
    # detail.
    logging.getLogger("kiro_crew").debug("platform composition failed", exc_info=exc)
    print(f"❌ {exc}", file=sys.stderr)
    print("   Run `kirocrew doctor` for details.", file=sys.stderr)
    raise SystemExit(1) from None


def _project_dir_file() -> Path:
    """Return the path to the saved project_dir file, respecting KIROCREW_HOME."""
    return config_dir() / "project_dir"


def _detect_project_dir() -> str | None:
    """Find the project root containing agents/ and skills/.

    Search order:
    1. Walk up from CWD
    2. Read saved path from config_dir()/project_dir (respects KIROCREW_HOME)
    """
    return detect_project_dir(_project_dir_file)


def _exit_on_pending_save(entry: Callable[[], None]) -> Callable[[], None]:
    """Turn a save refused for a pending outside change into one line and exit 1.

    Any subcommand can save a protected file; the refusal is expected, so it gets
    its own sentence instead of a traceback. ``functools.wraps`` keeps
    ``inspect.getsource(main)`` reading ``main``'s own body.
    """

    @functools.wraps(entry)
    def run() -> None:
        try:
            entry()
        except PendingEditBlocksSave as exc:
            print(f"❌ {exc}", file=sys.stderr)
            raise SystemExit(1) from None
        finally:
            hold_auto_adoption(False)  # ``config defaults`` holds it for its own run

    return run
