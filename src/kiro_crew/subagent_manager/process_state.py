"""Retire the process identity and RSS samples of a sub-agent attempt."""

from __future__ import annotations

from typing import Any


def forget_run_process(info: Any) -> None:
    """Clear the process identity and samples of this run's completed attempt.

    Generation FIRST: a sweep whose off-loop read is in flight rechecks it
    before publishing. Clear identity before sharing flags change, and samples
    before another attempt is priced. The run's peak remains a high-water mark.
    """
    info._rss_generation = getattr(info, "_rss_generation", 0) + 1
    info._pid = None
    info._rss_samples = 0
    info.last_rss_gb = 0.0
