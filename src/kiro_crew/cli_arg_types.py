"""argparse ``type=`` callables for the count flags the CLI parsers share.

``type=int`` accepts any integer, and on these flags a negative or zero value is
not merely odd but silently wrong downstream: SQLite reads ``LIMIT -1`` as no
limit at all, ``sel_reader.recent`` answers ``limit <= 0`` with an empty list
that the command prints as "no events recorded", and ``journalctl -n -5`` /
``tail -n -5`` are rejected or reinterpreted by the tool. Raising
``ArgumentTypeError`` puts the refusal on argparse's own path, so the user gets
exit 2 with the option name before any command runs.

This is the one home for these types in the parser modules: a second copy would
reject the same bad count with different wording.
"""

from __future__ import annotations

import argparse


def _parse_int(raw: str) -> int:
    try:
        return int(raw)
    except ValueError:
        raise argparse.ArgumentTypeError(f"must be a whole number, got {raw!r}") from None


def non_negative_int(raw: str) -> int:
    """An integer of 0 or more: a line count where 0 means "none of the backlog"."""
    value = _parse_int(raw)
    if value < 0:
        raise argparse.ArgumentTypeError(f"must be 0 or more, got {value}")
    return value


def port_number(raw: str) -> int:
    """A TCP port a client flag may dial: 1..65535.

    Above 65535 the number does not fail, it wraps: glibc reduces a numeric
    service to 16 bits, so ``--port 113530`` dials 47994 and the command
    vouches for whatever answers there. Refusing at parse time matches the
    range check the environment spelling already gets.
    """
    value = _parse_int(raw)
    if not 1 <= value <= 65535:
        raise argparse.ArgumentTypeError(f"port must be 1-65535, got {value}")
    return value


def positive_int(raw: str) -> int:
    """An integer of 1 or more: a count or number that starts at 1."""
    value = _parse_int(raw)
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be 1 or more, got {value}")
    return value


_INTERVAL_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def interval_secs(raw: str) -> int:
    """An interval in seconds, bare (``3600``) or with a unit (``1h``), as ``cron list`` prints it.

    A bare number keeps ``int``'s meaning, so the value checks the cron handlers
    already apply (``--every 0``, the 60 s minimum) still see what they saw.
    """
    text = raw.strip().lower()
    scale = _INTERVAL_UNITS.get(text[-1:], 0)
    digits = text[:-1] if scale else text
    try:
        value = int(digits)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"must be a number of seconds or a number with s, m, h or d "
            f"(e.g. 3600 or 1h), got {raw!r}"
        ) from None
    return value * (scale or 1)
