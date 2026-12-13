"""Provider-returned usage facts and receipt accumulation, not billing estimates.

Used by execution and accounting without loading the Account projection layer.
"""
from __future__ import annotations

TOKEN_FIELDS = ("input_tokens", "output_tokens", "cached_tokens", "cache_write_tokens", "reasoning_tokens")
TRACE_FLAGS = {"cached_tokens": "cached_tokens_reported", "cache_write_tokens": "cache_write_tokens_reported", "reasoning_tokens": "reasoning_tokens_reported"}


def _count(n):
    return n if type(n) is int and 0 <= n <= 10**12 else 0


def _stamp(n):
    return n if type(n) in (int, float) and 0 < n < 1e12 else None


def usage_receipt(usage):
    """A returned adapter result, with no invented zero for absent counters."""
    if usage is None:
        return {}
    read = usage.get if isinstance(usage, dict) else lambda key, default=None: getattr(usage, key, default)
    out = {"completed_rounds": 1, "reported_rounds": {}}
    for k in TOKEN_FIELDS:
        n = read(k)
        if type(n) is int and 0 <= n <= 10**12 and (n > 0 or (k in TRACE_FLAGS and read(TRACE_FLAGS[k]) is True)):
            out[k] = n
            out["reported_rounds"][k] = 1
    from .base import cache_observation
    eligible, cached = cache_observation(usage)
    out.update(cache_observed_input_tokens=eligible, cache_observed_read_tokens=cached)
    return out


def merge_receipt(target, row):
    """Merge bounded facts; the count refers to returned calls, not turns."""
    target["completed_rounds"] = target.get("completed_rounds", 0) + _count(row.get("completed_rounds"))
    coverage = target.setdefault("reported_rounds", {})
    supplied = row.get("reported_rounds")
    supplied = supplied if isinstance(supplied, dict) else {}
    for k in (*TOKEN_FIELDS, "cache_observed_input_tokens", "cache_observed_read_tokens"):
        n = row.get(k)
        if type(n) is int and 0 <= n <= 10**12:
            target[k] = target.get(k, 0) + n
        if k in TOKEN_FIELDS:
            c = _count(supplied.get(k))
            if c:
                coverage[k] = coverage.get(k, 0) + c
    for k in ("from", "to"):
        stamp = _stamp(row.get(k))
        if stamp is not None:
            target[k] = (min if k == "from" else max)(target.get(k, stamp), stamp)



def usage_facts(usage):
    """Only returned counters, not messages, credentials or model content.

    The raw diagnostics projection keeps absent counters as None and report
    flags explicit; unlike usage_receipt it does not aggregate or normalize.
    """
    if usage is None:
        return {}
    return {**{k: getattr(usage, k, None) for k in TOKEN_FIELDS},
            **{k: getattr(usage, k, False) is True for k in TRACE_FLAGS.values()}}
