"""The INTERNALERROR report for an xdist run abandoned after crashed workers.

``test/conftest.py``'s ``pytest_internalerror`` prints it; the name stays importable
from ``conftest``.
"""

from __future__ import annotations


def _format_abandoned_run_report(crashes: list[tuple[str, str]], victims: list[str]) -> str:
    """Build the terminal report for a run abandoned after worker crashes.

    Wording is deliberately non-causal: worker replacement is routine here
    (``--max-worker-restart=2`` exists because workers die under memory
    pressure), so a later INTERNALERROR is not necessarily caused by the
    recorded crashes. The block replays what was RECORDED earlier in this
    run and leaves attribution to the reader.
    """
    lines = [
        "",
        "=" * 72,
        f"xdist run ABANDONED: INTERNALERROR after {len(crashes)} crashed-worker "
        f"replacement{'s' if len(crashes) != 1 else ''}",
        "=" * 72,
        "pytest hit an INTERNALERROR after replacing crashed workers, so the",
        "normal 'short test summary info' section was never written. The worker",
        "crashes recorded earlier in this run are replayed here so this red",
        "stays diagnosable:",
        "",
        "Crashed workers:",
    ]
    for worker_id, error in crashes:
        # The error is commonly a remote traceback: its FIRST line is the
        # constant "Traceback (most recent call last):", so the last
        # non-empty line (the exception itself) is the informative one.
        stripped = [ln for ln in error.strip().splitlines() if ln.strip()]
        summary = stripped[-1].strip() if stripped else error
        lines.append(f"    {worker_id}: {summary}")
    if victims:
        lines.append("")
        lines.append("Tests running when their worker died (recorded earlier in this run):")
        for victim in victims:
            lines.append(f"    {victim}")
    else:
        lines.append("")
        lines.append("No in-flight test was recorded for the crashed workers.")
    lines.append("")
    lines.append("The run still fails (INTERNALERROR, non-zero exit); this block only")
    lines.append("preserves the report that the crash would otherwise erase.")
    lines.append("=" * 72)
    return "\n".join(lines)
