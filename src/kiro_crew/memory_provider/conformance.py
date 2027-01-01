"""The memory provider conformance kit.

Runs the contract against one provider and says, check by check, what holds:

- ``connect`` answers a valid capability set for API version 1;
- ``health`` answers;
- ``context`` answers valid items within the item and size caps;
- ``search`` and ``list`` answer valid items, and a listed id can be read back
  with ``get``;
- ``list`` pages to the end (the cursor runs out within 50 pages), and a provider
  that says it keeps retired items answers ``status=all``;
- with ``write``: ``put`` returns a contract outcome; the text reads back exactly
  as written when the provider says ``verbatim``; the timestamps read back when it
  says ``preserves_timestamps``; the same idempotency key sent twice does not store
  a second item; ``delete`` takes what ``put`` stored out of use (when the provider
  serves ``get``, the item does not read back ``active`` afterwards); a read-only
  provider refuses ``put`` with ``read_only``.
- with ``write`` and a ``bench`` section: ``reset`` on a live scope is refused;
  ``reset`` leaves a bench store's ``list`` empty; two bench stores do not see
  each other's items; ``as_of`` before an item's time hides it when claimed;
  ``settle`` answers.

Every check runs under the contract's own deadlines; a check that cannot run says
so. Write checks use their own scope (store ``conformance``, session
``conformance``), so they never touch a store a person uses.

From a terminal, against a provider an installed app serves::

    python -m kiro_crew.memory_provider.conformance --app <app id>[/<provider id>]

The terminal run is read-only (it asks the running gateway); the write checks run
from the owner's Settings or from a test that holds the provider.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import uuid
from typing import Any

from kiro_crew.memory_provider.contract import (
    KINDS,
    MAX_REASON,
    Capabilities,
    MemoryProvider,
    NewItem,
    Origin,
    ProviderError,
    ProviderReadOnly,
    ProviderScope,
    ProviderUnavailable,
    WriteResult,
    bench_scope,
)

CONFORMANCE_SCOPE = ProviderScope(
    store_id="conformance",
    member_id=None,
    memory_mode="persistent",
    session_id="conformance",
)


async def run(provider: MemoryProvider, *, write: bool = False) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def record(name: str, ok: bool, detail: str = "", started: float | None = None) -> None:
        row: dict[str, Any] = {"name": name, "ok": ok, "detail": detail}
        if started is not None:
            row["ms"] = round((time.monotonic() - started) * 1000.0, 1)
        checks.append(row)

    scope = CONFORMANCE_SCOPE
    started = time.monotonic()
    connect = getattr(provider, "connect", None)
    try:
        caps = await asyncio.to_thread(connect if callable(connect) else provider.capabilities)
        record("connect", True, f"egress={caps.egress} ingest={caps.ingest}", started)
    except ProviderError as exc:
        record("connect", False, _reason(exc), started)
        return {"provider": provider.provider_id, "passed": False, "checks": checks}

    started = time.monotonic()
    try:
        health = await provider.health()
        record("health", bool(health.ok), health.detail, started)
    except ProviderError as exc:
        record("health", False, _reason(exc), started)

    for name, call in (
        ("context", lambda: provider.context(scope, "conformance check", 2_000)),
        ("search", lambda: provider.search(scope, "conformance", 5, None)),
    ):
        started = time.monotonic()
        try:
            answer = await call()
            bad = [i.id for i in answer if i.kind not in KINDS]
            record(name, not bad, f"{len(answer)} items", started)
        except ProviderError as exc:
            supported = name != "search" or caps.supports_search
            ok = not supported and exc.code == "not_supported"
            record(name, ok, exc.code if ok else _reason(exc), started)

    listed_id = None
    if caps.supports_list:
        started = time.monotonic()
        try:
            page = await provider.list(scope, None, None, None)
            listed_id = page.items[0].id if page.items else None
            ok = len(page.items) <= caps.max_page
            record("list", ok, f"{len(page.items)} items, cursor={bool(page.cursor)}", started)
        except ProviderError as exc:
            record("list", False, _reason(exc), started)
        await _paging_checks(provider, caps, record)
    if listed_id is not None:
        started = time.monotonic()
        try:
            item = await provider.get(scope, listed_id)
            record("get", item is not None and item.id == listed_id, "", started)
        except ProviderError as exc:
            record("get", False, _reason(exc), started)

    if write:
        await _write_checks(provider, caps, record)
        if caps.bench.scratch and caps.has("put"):
            await _bench_checks(provider, caps, record)

    return {
        "provider": provider.provider_id,
        "passed": all(c["ok"] for c in checks),
        "checks": checks,
    }


def _reason(exc: ProviderError) -> str:
    """A failed read row's detail: the error's message exactly as raised.

    The message names what the code cannot: the deadline a call ran past, the field the
    contract refused in an answer, or the provider's own reason, which ``error_from_wire``
    has already cut to ``MAX_REASON`` characters. An error raised with no message carries
    its code as the message. It is the text the ``connect`` row records, with nothing put
    before it, so a provider's message that is a JSON document reaches the route's
    redaction as one, and the redaction scans the decoded document.

    A message ``error_from_wire`` cut reads as the error's code and a note that the
    provider's message is not shown: a cut JSON document does not decode, so the
    redaction could only scan it as plain text.
    """
    if exc.truncated:
        return (
            f"{exc.code} (the provider's message ran past {MAX_REASON} characters and is not shown)"
        )
    return exc.message


#: ``list`` must end within this many pages of the conformance store.
MAX_PAGES_WALKED = 50
#: A backdated time the timestamp check writes and expects back.
_BACKDATED = 1_700_000_000.0
#: The probe's ``updated_at``, apart from ``_BACKDATED`` so a provider that stores one
#: timestamp in place of the other fails the check.
_BACKDATED_EDIT = _BACKDATED + 60.0


async def _bench_checks(provider: MemoryProvider, caps: Capabilities, record: Any) -> None:
    """The benchmark ops, each on its own throwaway stores, reset at the end."""
    run = f"conformance{time.time_ns()}"
    one, two = bench_scope(run, "a"), bench_scope(run, "b")
    reset = getattr(provider, "reset", None)
    if caps.bench.reset and callable(reset):
        started = time.monotonic()
        try:
            await reset(CONFORMANCE_SCOPE)
            record("reset refuses a live store", False, "a live store was reset", started)
        except ProviderError as exc:
            record("reset refuses a live store", exc.code == "refused", exc.code, started)
    started = time.monotonic()
    probe: str | None = None
    try:
        item = NewItem(
            kind=caps.kind_for("fact"), text="conformance bench item", created_at=_BACKDATED
        )
        probe = (await provider.put(one, item, f"{run}:a")).id
        other = await provider.list(two, None, None, None)
        # An empty page that still has a cursor is not an empty store.
        apart = not other.items and not other.cursor
        record("bench stores are apart", apart, f"{len(other.items)} seen", started)
        if caps.bench.as_of:
            # A context-only provider answers a timed query through ``context_as_of``.
            if caps.supports_search:
                search_as_of = getattr(provider, "search_as_of")
                before = await search_as_of(one, "conformance bench", 5, None, _BACKDATED - 86_400)
                after = await search_as_of(one, "conformance bench", 5, None, _BACKDATED + 86_400)
            else:
                context_as_of = getattr(provider, "context_as_of")
                before = await context_as_of(one, "conformance bench", 16_000, _BACKDATED - 86_400)
                after = await context_as_of(one, "conformance bench", 16_000, _BACKDATED + 86_400)
            record("as_of hides a later item", not before and bool(after), "", started)
        settle = getattr(provider, "settle", None)
        if caps.bench.settle and callable(settle):
            answer = await settle(one)
            record("settle answers", answer.pending >= 0, f"pending={answer.pending}", started)
        if caps.bench.reset and callable(reset):
            await reset(one)
            left = await provider.list(one, None, None, "all")
            record(
                "reset empties a bench store",
                not left.items and not left.cursor,
                f"{len(left.items)} left",
                started,
            )
    except ProviderError as exc:
        record("bench ops", False, exc.code, started)
    finally:
        if caps.bench.reset and callable(reset):
            for scope in (one, two):
                try:
                    await reset(scope)
                except ProviderError:
                    pass
        elif probe is not None and caps.has("delete"):
            # No reset: the probe is deleted by id so no run leaves an item behind.
            try:
                await provider.delete(one, probe)
            except ProviderError:
                pass


async def _paging_checks(provider: MemoryProvider, caps: Capabilities, record: Any) -> None:
    scope = CONFORMANCE_SCOPE
    started = time.monotonic()
    cursor: str | None = None
    pages = 0
    try:
        while True:
            page = await provider.list(scope, cursor, None, None)
            pages += 1
            cursor = page.cursor
            if not cursor or pages >= MAX_PAGES_WALKED:
                break
        record("list pages to the end", not cursor, f"{pages} pages", started)
    except ProviderError as exc:
        record("list pages to the end", False, _reason(exc), started)
    if caps.retired:
        started = time.monotonic()
        try:
            await provider.list(scope, None, None, "all")
            record("list status=all", True, "", started)
        except ProviderError as exc:
            record("list status=all", False, _reason(exc), started)


async def _write_checks(provider: MemoryProvider, caps: Capabilities, record: Any) -> None:
    scope = CONFORMANCE_SCOPE
    run_id = uuid.uuid4().hex
    key = f"conformance:{run_id}"
    # The run's own id leads the text: a provider that dedupes by content never answers
    # with a probe an earlier run left behind, which would skip the delete check. The
    # text is cut to the provider's max_text, so any limit it advertises takes it.
    text = f"{run_id} Kiro Crew probe: keep  these   *marks*."[: caps.max_text]
    item = NewItem(
        kind=caps.kind_for("note"),
        text=text,
        created_at=_BACKDATED,
        updated_at=_BACKDATED_EDIT,
        # Three different values, so a provider that swaps two fails "origin kept", and the
        # run's own id, so one that keeps an item per origin stores this run's probe anew.
        origin=Origin("conformance", "conformance-store", run_id),
    )
    started = time.monotonic()
    if caps.read_only:
        try:
            await provider.put(scope, item, key)
            record("put refused on read-only", False, "the write was accepted", started)
        except ProviderReadOnly:
            record("put refused on read-only", True, "", started)
        except ProviderError as exc:
            record("put refused on read-only", False, exc.code, started)
        return
    if not caps.has("delete"):
        # Nothing could remove the probe again, so it would stay in live memory.
        record("put", False, "the provider cannot delete, so no probe item is written", started)
        return
    inserted: list[str] = []
    put_ok = False
    first: WriteResult | None = None
    try:
        first = await provider.put(scope, item, key)
        if first.outcome == "inserted" and first.id:
            inserted.append(first.id)
        put_ok = first.outcome in ("inserted", "enriched", "unchanged")
        record("put", put_ok, first.outcome, started)
        started = time.monotonic()
        second = await provider.put(scope, item, key)
        if second.outcome == "inserted" and second.id and second.id not in inserted:
            inserted.append(second.id)
        # A replayed key answers the first application's outcome and id.
        same = second.outcome == first.outcome and second.id == first.id and second.replayed
        record("put idempotent", same, f"{first.outcome} then {second.outcome}", started)
        if first.id and caps.has("get"):
            await _read_back_checks(provider, caps, first.id, item, record)
    except ProviderError as exc:
        record("put", False, exc.code, started)
        if first is None and isinstance(exc, ProviderUnavailable):
            # The first write may have landed before its answer was lost: the same key
            # answers with that application's id, so its probe can still be deleted.
            try:
                again = await provider.put(scope, item, key)
                if again.outcome == "inserted" and again.id:
                    inserted.append(again.id)
            except Exception:  # noqa: BLE001 - a broken resend leaves the failed put row as it is
                pass
    finally:
        # The provider is asked to delete every probe a put answered as inserted, whichever
        # check failed. A put that passed with no new probe leaves no delete to check, so the
        # run fails; a put that failed or raised has failed its own row already.
        if put_ok and not inserted:
            record("delete", False, "put answered with no new probe, so no delete was checked")
        for n, item_id in enumerate(inserted):
            started = time.monotonic()
            try:
                gone = await provider.delete(scope, item_id)
                ok, detail = gone.outcome == "deleted", gone.outcome
            except ProviderError as exc:
                ok, detail = False, exc.code
            except Exception as exc:  # noqa: BLE001 - a broken delete fails its row, never the next
                ok, detail = False, f"delete raised {type(exc).__name__}"
            if ok and caps.has("get"):
                ok, detail = await _read_back_after_delete(provider, item_id)
            record("delete" if n == 0 else "delete second copy", ok, detail, started)


async def _read_back_after_delete(provider: MemoryProvider, item_id: str) -> tuple[bool, str]:
    """``(ok, detail)`` for a probe whose delete answered ``deleted``.

    The answer is only a claim, so the item is read back: it must be gone or not
    ``active``, and an answer naming another item proves nothing about this one. A read
    that fails fails the row and never stops the next probe's delete.
    """
    try:
        back = await provider.get(CONFORMANCE_SCOPE, item_id)
    except ProviderError as exc:
        return False, f"read-back {exc.code}"
    except Exception as exc:  # noqa: BLE001 - a broken get fails its row, never the cleanup
        return False, f"read-back raised {type(exc).__name__}"
    if back is not None and back.id != item_id:
        return False, f"read-back answered another item, {back.id}"
    if back is not None and back.status == "active":
        return False, "deleted, but the item still reads back active"
    return True, "deleted"


async def _read_back_checks(
    provider: MemoryProvider, caps: Capabilities, item_id: str, sent: NewItem, record: Any
) -> None:
    started = time.monotonic()
    try:
        back = await provider.get(CONFORMANCE_SCOPE, item_id)
    except ProviderError as exc:
        record("get after put", False, exc.code, started)
        return
    if back is None:
        record("get after put", False, "the stored item was not found", started)
        return
    if back.id != item_id:
        record("get after put", False, f"answered another item, {back.id}", started)
        return
    if caps.verbatim:
        record("verbatim round-trip", back.text == sent.text, "", started)
    if caps.preserves_timestamps:
        kept = back.created_at == sent.created_at and back.updated_at == sent.updated_at
        detail = f"created_at={back.created_at} updated_at={back.updated_at}"
        record("timestamps kept", kept, detail, started)
    if caps.keeps_origin:
        came = back.origin
        detail = "none"
        if came is not None:
            detail = f"provider={came.provider} store={came.store} id={came.id}"
        record("origin kept", came == sent.origin, detail, started)


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m kiro_crew.memory_provider.conformance",
        description="Check a memory provider an installed app serves against the contract.",
    )
    parser.add_argument("--app", required=True, help="<app id> or <app id>/<provider id>")
    parser.add_argument("--port", type=int, default=None, help="the gateway's port")
    args = parser.parse_args(argv)
    from kiro_crew.memory_provider.app_client import make_id

    app, _, provider = args.app.partition("/")
    provider_id = make_id(app, provider) if provider else ""
    if not provider_id:
        from kiro_crew.apps.manager import get_app_manifest
        from kiro_crew.apps.manifest_names import is_app_dir_name

        # ``app_dir`` raises on an id that is not one plain folder name; no app has one.
        try:
            manifest = get_app_manifest(app) if is_app_dir_name(app) else None
        except OSError:
            # An app folder this account cannot open: its app.json cannot be read.
            manifest = None
        if manifest is None:
            print(f"app {app!r} is not installed, or its app.json cannot be read", file=sys.stderr)
            return 2
        declared = manifest.contributes.memoryProviders.usable()
        if not declared:
            print(
                f"app {app!r} declares no usable memory provider (contributes.memoryProviders)",
                file=sys.stderr,
            )
            return 2
        if len(declared) != 1:
            print(f"name the provider: --app {app}/<provider id>", file=sys.stderr)
            return 2
        provider_id = make_id(app, declared[0].id)
    try:
        report = _ask_gateway(provider_id, args.port)
    except OSError as exc:
        print(
            f"The gateway is not reachable ({exc}). Start it with `kirocrew gateway`.",
            file=sys.stderr,
        )
        return 2
    print(json.dumps(report, indent=2))
    return 0 if report.get("passed") else 1


def _ask_gateway(provider_id: str, port: int | None) -> dict[str, Any]:
    import urllib.request

    from kiro_crew.cli_commands_gateway_api import _client_port, _internal_secret
    from kiro_crew.loopback_http import gateway_socket_kwargs, loopback_url_host, loopback_urlopen

    resolved = _client_port(port)
    request = urllib.request.Request(
        f"http://{loopback_url_host(resolved)}:{resolved}/api/memory/provider/conformance",
        data=json.dumps({"provider": provider_id}).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "X-Internal-Secret": _internal_secret(resolved),
        },
        method="POST",
    )
    with loopback_urlopen(request, timeout=120, **gateway_socket_kwargs(resolved)) as response:
        return json.loads(response.read().decode("utf-8"))


if __name__ == "__main__":
    raise SystemExit(_main())
