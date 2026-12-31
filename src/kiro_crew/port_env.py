"""The ``KIROCREW_PORT`` check, run before the CLI import's heal: stdlib-only at module scope."""

from __future__ import annotations

import os
import sys


def refuse_unusable_port() -> None:
    """Exit 1 with a plain refusal when ``KIROCREW_PORT`` is set but unusable."""
    raw = os.environ.get("KIROCREW_PORT")
    if raw is None:
        return
    try:
        if 1 <= int(raw) <= 65535:
            return
        problem, port = "is outside the valid port range 1-65535", "a bindable"
    except ValueError:
        problem, port = "is not a valid integer", "a numeric"
    from kiro_crew.platform_compat import ensure_utf8_console

    ensure_utf8_console()  # for the glyph: an entry runs this before cli.main()'s console set-up
    print(
        f"❌ KIROCREW_PORT={raw!r} {problem}.\n"
        f"   Unset it or provide {port} port (e.g. KIROCREW_PORT=6777).",
        file=sys.stderr,
    )
    sys.exit(1)
