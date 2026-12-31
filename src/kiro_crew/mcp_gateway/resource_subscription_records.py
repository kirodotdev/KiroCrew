"""Whole-record helpers of the resource subscription service: which backend a holder
pins, and a private copy of a record. The service module re-exports them."""

from __future__ import annotations

from kiro_crew.mcp_gateway.pool import PoolKey
from kiro_crew.mcp_gateway.resource_subscription_store import HolderRecord


def pin_id(record: HolderRecord) -> str:
    """The backend a holder for *record* keeps resident (§4.6).

    Holders on one pool key share one backend, so they pin it once. A stub the
    daemon served privately -- no ``poolable``, or a hazard retreat -- means the
    holder gets a backend of its own as well. Remote holders on one url share
    one upstream session (§4.11.3), which counts once.
    """
    if record.remote:
        from kiro_crew.mcp_gateway.resource_holder_http import link_key

        return "remote:" + link_key(record.url, record.sign_in)
    if not record.private_backend and record.register.get("poolable") is True:
        try:
            return "pool:" + PoolKey.from_register(record.register).stable_hash()
        except ValueError:
            pass
    return f"private:{record.session_key}\x00{record.server}"


def _copy_record(record: HolderRecord) -> HolderRecord:
    copied = HolderRecord.from_json(record.to_json())
    if copied is None:  # pragma: no cover - HolderRecord always serializes to its own schema
        raise ValueError("could not copy a resource subscription record")
    copied.dormant_reason = record.dormant_reason
    return copied


def _unshared(record: HolderRecord) -> HolderRecord:
    """*record* registering for a backend of its own, as it must while sharing is off.

    A stored register keeps the ``poolable`` its stub carried at subscribe time,
    and the daemon pools whatever register asks for it, so replaying it would
    share a backend the operator has since stopped sharing.
    """
    if record.remote or "poolable" not in record.register:
        return record
    unshared = _copy_record(record)
    unshared.register.pop("poolable", None)
    return unshared
