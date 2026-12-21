"""Record, per server, the moments a shared backend betrayed per-client state.

The gateway already detects two behaviours that PROVE a server is not safe to
share, and today it only debug-logs them:

* a server-initiated request with no ``relatedRequestId`` while more than one
  stub is attached — unroutable without a cross-tenant leak, so the server is
  answered with an error and each connection moves to a private backend;
* a request-scoped notification that cannot be attributed to a pending call —
  dropped rather than broadcast.

Both are observations of real traffic, which makes them the strongest evidence
this system can have, and strictly better than any declaration a server makes
about itself. This ledger is what carries them out of gatewayd's memory so the
dashboard can withdraw a recommendation it previously made.

Design constraints this shape satisfies
---------------------------------------
* **Cross-process.** The observer is gatewayd; the reader is the dashboard, a
  different process. A file is the only channel they already share, and
  ``hot-keys.json`` in this same directory is the precedent.
* **Never blocks the loop.** Callers record into memory synchronously and flush
  off-loop. A hazard that is only in memory is still correct for the current
  process; losing the last flush costs a recommendation withdrawal, never
  correctness of routing.
* **Bounded, and invalidated by change rather than by age.** The per-server
  record collapses to a set of codes plus a count and a last-seen wall clock, so
  the file cannot grow with traffic. Each record is stamped with the launch
  identity it was observed under, and observations made under a different
  identity are discarded: upgrading or reconfiguring a server clears its
  history, because the evidence described the program it replaced. Age alone
  never clears anything — a server that personalises state per caller does not
  become safe because time passed, so expiry would manufacture a safety nothing
  observed. ``clear`` is the separate, explicit path for an observation this
  gateway recorded in error.
* **Never fabricates.** A missing or corrupt file reads as "no hazards
  observed", which is the truth: we have not seen one. It does NOT read as
  "safe" — safety is decided by ``shareability.assess``, which treats absence
  of hazards as absence of evidence.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import atomic_write
from kiro_crew.mcp_gateway.record_json import finite_float

logger = logging.getLogger(__name__)

HAZARDS_FILENAME = "observed-hazards.json"

# Stable codes. These are the vocabulary the UI translates, so they are part of
# the contract and must not be renamed without updating the catalogs.
HAZARD_UNROUTABLE_SERVER_REQUEST = "unroutable_server_request"
HAZARD_UNATTRIBUTABLE_NOTIFICATION = "unattributable_notification"
#: The server asked its client for the chat's roots (``roots/list``): it works on
#: the project folder, so one copy for every chat would mix projects. Unlike the
#: two above it is recorded with a single client attached too, because the request
#: itself, not a second tenant, is the evidence (``mcp_gateway.folder_use``).
HAZARD_ROOTS_REQUESTED = "roots_requested"
#: The server drives ONE browser page for the whole process and offers no tab a
#: caller could own (``tab_tenancy.single_page_browser``): another chat's call
#: moves that page, so it runs one copy per chat. Recorded from its tool list,
#: with a single client attached too.
HAZARD_SINGLE_PAGE_BROWSER = "single_page_browser"

_KNOWN_HAZARDS = frozenset(
    {
        HAZARD_UNROUTABLE_SERVER_REQUEST,
        HAZARD_UNATTRIBUTABLE_NOTIFICATION,
        HAZARD_ROOTS_REQUESTED,
        HAZARD_SINGLE_PAGE_BROWSER,
    }
)

# Deliberately NOT bumped for the per-identity shape. A reader that does not know
# ``identities`` must still see something, because this product can put an older
# build back in front of the same data home — Make Live switches the gateway to
# an arbitrary worktree, including an earlier one. A bumped schema would read as
# "future, ignore" there and silently drop every observation, so the writer emits
# BOTH shapes under one version instead: the nested map for readers that
# understand it, plus the flat union a v1 reader already knows how to parse.
_SCHEMA = 1


def launch_identity(command_args_hash: str, env_hash: str, binary_version: str) -> str:
    """Stable string for what a launch actually ran.

    Built from fields ``PoolKey`` already carries, so the recording site can
    stamp an observation without doing any IO on the event loop.

    Deliberately NOT ``verdict_cache.Identity.as_str()``, which folds in the
    pre-flight schema. The two stores invalidate for different reasons: a
    measurement is void when the way we measure changes, but a hazard is an
    observation of real traffic that stays true however the prober evolves.
    Sharing that field would let a pre-flight schema bump erase evidence the
    gateway actually witnessed.
    """
    return "\u0000".join((command_args_hash, env_hash, binary_version))


@dataclass
class _Record:
    codes: set[str] = field(default_factory=set)
    count: int = 0
    last_seen: float = 0.0


class HazardLedger:
    """Per-server hazard observations, persisted as one small JSON object.

    ``record``/``clear`` run on gatewayd's event loop; ``flush`` runs on a
    worker thread and reads the same state. So that the loop never waits on a
    lock, ``_records`` and every ``_Record`` are copy-on-write: writers build
    new objects and swap ``self._records`` in one assignment (atomic under the
    GIL), and ``flush`` reads ``self._records`` ONCE and iterates that
    snapshot. Never mutate an existing dict, set or ``_Record`` in place.

    ``_flush_lock`` only serializes concurrent flushers (periodic sweep vs
    shutdown flush). The persisted file is written atomically.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        # name -> launch identity -> record. Nested rather than one row per
        # server because two backends for the same NAME can be live at once: a
        # blue/green drain keeps the old build serving its attached stubs while
        # the new one starts, so both can record. Collapsing them into one row
        # let a late frame from the draining backend overwrite the new build's
        # evidence, which reads as "nothing observed" for the build actually
        # being kept — the permissive direction.
        #
        # Copy-on-write: record()/clear() never mutate this dict, any
        # per-identity dict inside it, or any _Record's `codes` set in place
        # -- see the class docstring. Only ever reassign the whole attribute.
        self._records: dict[str, dict[str, _Record]] = {}
        self._dirty = False
        # Bumped by every ``record``. ``flush`` captures it alongside the payload
        # so a concurrent observation cannot be marked persisted.
        self._generation = 0
        # Serializes flush() against ANOTHER flush() (the periodic sweep and
        # the shutdown path both run in worker threads and can overlap) --
        # see the class docstring for why record()/clear() need no lock at
        # all and never touch this one.
        self._flush_lock = threading.Lock()

    # -- writer side (gatewayd) ------------------------------------------

    def record(self, server_name: str, code: str, identity: str = "") -> bool:
        """Note that *server_name* exhibited *code* under *identity*. True if new.

        Unknown codes are refused rather than stored: the vocabulary is a
        contract with the UI, and a typo that silently became a permanent
        "hazard" would disqualify a server forever with no way to read why.

        *identity* fingerprints what was actually launched, and each identity
        accumulates independently. Observations are never moved or discarded
        across identities: two backends for one NAME can be live at once during
        a drain, so a write that replaced another identity's row would let a
        late frame from the outgoing build erase what the incoming one observed.

        Invalidation therefore happens on the READ, not here — a launch whose
        identity has no record of its own reads as unobserved, which is what
        makes an upgrade or a config edit clear the verdict.
        """
        if code not in _KNOWN_HAZARDS:
            logger.warning("hazards: refusing unknown code %r for %r", code, server_name)
            return False
        if not server_name:
            return False
        # Copy-on-write, not an in-place mutation: build a new record, a new
        # per-identity dict, and a new top-level dict, then swap the whole
        # attribute in one atomic assignment. Lets this run lock-free on the
        # event loop -- see the class docstring for why that matters.
        records = self._records
        per_identity = records.get(server_name, {})
        old_rec = per_identity.get(identity)
        is_new = old_rec is None or code not in old_rec.codes
        new_rec = _Record(
            codes=(old_rec.codes | {code}) if old_rec else {code},
            count=(old_rec.count if old_rec else 0) + 1,
            last_seen=time.time(),
        )
        new_per_identity = {**per_identity, identity: new_rec}
        self._records = {**records, server_name: new_per_identity}
        self._dirty = True
        self._generation += 1
        return is_new

    def clear(self, server_name: str) -> bool:
        """Forget every observation for *server_name*. True if anything went.

        The identity check on read cannot cover one case: an observation this
        gateway recorded in error. A misattributed frame is a defect on OUR side,
        so fixing it changes nothing about the server's identity and the evidence
        would otherwise stand for ever against a server that never misbehaved.
        This is the deliberate operator escape hatch for that, and the only way
        to drop evidence that is still current.

        Note what is NOT offered: expiry by age. A server that personalises
        state per caller does not become safe because a month passed, so ageing
        an observation out would manufacture a "safe to share" that nothing
        observed. Every invalidation here is tied to something real changing —
        the program, or a human saying the record is wrong.
        """
        records = self._records
        if server_name not in records:
            return False
        new_records = dict(records)
        del new_records[server_name]
        self._records = new_records
        self._dirty = True
        self._generation += 1
        return True

    def retract(self, server_name: str, code: str, identity: str = "") -> bool:
        """Forget *code* for *server_name* under *identity* only. True if it was there.

        For an observation that stopped being evidence because the gateway now
        handles the behaviour itself (``roots_requested`` once the gateway
        answers the server's roots). Copy-on-write like :meth:`record`.
        """
        records = self._records
        per_identity = records.get(server_name, {})
        old_rec = per_identity.get(identity)
        if old_rec is None or code not in old_rec.codes:
            return False
        new_per_identity = dict(per_identity)
        codes = old_rec.codes - {code}
        if codes:
            new_per_identity[identity] = _Record(
                codes=codes, count=old_rec.count, last_seen=old_rec.last_seen
            )
        else:
            del new_per_identity[identity]
        new_records = dict(records)
        if new_per_identity:
            new_records[server_name] = new_per_identity
        else:
            del new_records[server_name]
        self._records = new_records
        self._dirty = True
        self._generation += 1
        return True

    def flush(self) -> None:
        """Persist if anything changed. Safe to call often; cheap when clean.

        Serialized end to end (via ``_flush_lock``, held across the disk write
        too), because there is more than one flush caller and they run in
        worker threads. The periodic sweep and the shutdown flush can overlap
        — cancellation starts the second while the first is mid-write — and
        each builds its payload from the in-memory records before writing.
        Two unsynchronised flushes therefore race, and the one that happens to
        write last wins even if it read an OLDER snapshot, silently reverting
        an observation that was already on disk. Holding ``_flush_lock``
        across build AND write makes the last writer the last reader too.
        This is the ONLY lock ``flush`` takes -- ``self._records`` is read
        into ``records`` below with a single attribute access, safe without
        any lock against a concurrent ``record``/``clear`` because of the
        copy-on-write discipline described in the class docstring.

        The generation guard inside handles the other direction: ``record`` runs
        ON the event loop while this runs off it, so an observation can land
        between the payload being built and the dirty flag being cleared.
        Clearing unconditionally would mark it persisted and lose it for good, so
        dirty is cleared only when nothing moved in between.
        """
        with self._flush_lock:
            if not self._dirty:
                return
            generation = self._generation
            records = self._records  # frozen snapshot; see class docstring
            payload: dict[str, Any] = {
                "schema": _SCHEMA,
                "servers": {
                    name: {
                        "identities": {
                            identity: {
                                "codes": sorted(rec.codes),
                                "count": rec.count,
                                "lastSeen": rec.last_seen,
                            }
                            for identity, rec in sorted(per_identity.items())
                        },
                        # Flat union of the same records, for a reader that
                        # predates ``identities``. Derived here from the very
                        # records above, in the same payload, so the two cannot
                        # disagree; a reader that understands ``identities``
                        # ignores these three.
                        "codes": sorted({c for rec in per_identity.values() for c in rec.codes}),
                        "count": sum(rec.count for rec in per_identity.values()),
                        "lastSeen": max(
                            (rec.last_seen for rec in per_identity.values()),
                            default=0.0,
                        ),
                    }
                    for name, per_identity in sorted(records.items())
                },
            }
            try:
                atomic_write(self._path, json.dumps(payload, indent=2) + "\n")
            except OSError as exc:
                # A ledger we cannot persist must not take the daemon down: the
                # in-memory copy still guards this process, and the cost of the
                # failure is a stale recommendation, not a routing error.
                logger.warning("hazards: could not write %s: %s", self._path, exc)
                return
            if self._generation == generation:
                self._dirty = False

    # -- reader side (dashboard) -----------------------------------------

    def load(self) -> None:
        """Read the file into memory. Absence and corruption both mean empty.

        Conforms to the copy-on-write discipline in the class docstring: the
        result is built into a local dict and swapped in with one attribute
        assignment at the end, never merged into the live ``self._records``
        in place -- so even a future caller that reloads a live sink cannot
        mutate a dict a concurrent ``flush`` snapshotted by reference.
        """
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            # Same gap as the verdict cache, but this loader runs from
            # ``install_sink`` during gatewayd startup, so an uncaught decode
            # error keeps the daemon from binding at all.
            logger.warning("hazards: ignoring unreadable %s: %s", self._path, exc)
            return
        if not isinstance(raw, dict) or raw.get("schema") != _SCHEMA:
            # A future schema is not an error and not a hazard — a newer writer
            # simply knows more than this reader. Reading it as "no hazards"
            # loses a withdrawal; guessing at its shape would invent one.
            return
        servers = raw.get("servers")
        if not isinstance(servers, dict):
            return
        records: dict[str, dict[str, _Record]] = {}
        for name, entry in servers.items():
            if not isinstance(name, str) or not isinstance(entry, dict):
                continue
            # ``identities`` is the authoritative shape. Its absence means a
            # writer that predates it — including an older build put back in
            # front of this data home — so the flat fields are all there is, and
            # they land under the empty identity: still visible to the name-only
            # read, matching no launch for the identity-checked one, which is the
            # honest reading of evidence that cannot be attributed.
            raw_identities = entry.get("identities")
            if not isinstance(raw_identities, dict):
                raw_identities = {"": entry}
            per_identity: dict[str, _Record] = {}
            for identity, sub in raw_identities.items():
                if not isinstance(identity, str) or not isinstance(sub, dict):
                    continue
                codes = sub.get("codes")
                if not isinstance(codes, list):
                    continue
                kept = {c for c in codes if isinstance(c, str) and c in _KNOWN_HAZARDS}
                if not kept:
                    continue
                count = sub.get("count")
                per_identity[identity] = _Record(
                    codes=kept,
                    count=count if isinstance(count, int) and count >= 0 else len(kept),
                    last_seen=finite_float(sub.get("lastSeen")),
                )
            if per_identity:
                records[name] = per_identity
        self._records = records

    def codes_for(self, server_name: str, identity: str) -> tuple[str, ...]:
        """Hazard codes observed for *server_name* under *identity*, sorted.

        Returns empty when this identity has no record of its own, which reads as
        "nothing observed about THIS program" rather than "safe": absence of
        hazards is absence of evidence, and ``shareability.assess`` treats it
        that way. Another identity's record is never consulted, so a hazard on
        the build being replaced cannot answer for the build replacing it.

        This is the read a caller that acts on the verdict wants — refusing to
        pool, most of all — because it is the one that cannot strand a server on
        evidence about a version it no longer runs.
        """
        rec = self._records.get(server_name, {}).get(identity)
        return tuple(sorted(rec.codes)) if rec else ()

    def codes_for_name(self, server_name: str) -> tuple[str, ...]:
        """Every code stored under *server_name*, across all identities, sorted.

        For the dashboard row builder, which knows a name and deliberately does
        no IO, so it cannot fingerprint a binary to compare identities. The
        consequence is bounded and in the safe direction: a row can show a
        withdrawal that the next probe clears, never a recommendation that the
        evidence contradicts.
        """
        codes: set[str] = set()
        for rec in self._records.get(server_name, {}).values():
            codes |= rec.codes
        return tuple(sorted(codes))

    def as_dict(self) -> dict[str, tuple[str, ...]]:
        """Every stored code by name, identity-blind like ``codes_for_name``.

        The dashboard's bulk read. Not identity-checked, for the same reason:
        resolving an identity means fingerprinting a binary, which this caller
        deliberately does not do.
        """
        return {name: self.codes_for_name(name) for name in self._records}


def ledger_path(runtime_dir: Path) -> Path:
    """Sibling of ``hot-keys.json`` in the gateway runtime directory."""
    return runtime_dir / HAZARDS_FILENAME


def load_ledger(runtime_dir: Path) -> HazardLedger:
    """Read-only convenience for the dashboard side."""
    ledger = HazardLedger(ledger_path(runtime_dir))
    ledger.load()
    return ledger


# -- process-wide sink (gatewayd) ----------------------------------------
#
# The observation sites sit deep in per-request routing, where threading a
# ledger handle through every frame would touch code that has nothing to do
# with this feature. A process-global sink is the same ownership shape the
# daemon already uses for its hot-key store, and the default is a no-op so
# unit tests and the stub process never need to install anything.

_sink: HazardLedger | None = None


def install_sink(runtime_dir: Path) -> HazardLedger:
    """Bind the process-wide sink. Called once by gatewayd at startup."""
    global _sink
    _sink = HazardLedger(ledger_path(runtime_dir))
    _sink.load()  # keep prior observations; a restart must not forget them
    return _sink


def record_observed(server_name: str, code: str, identity: str = "") -> bool:
    """Note a hazard on the process sink. In-memory only; never touches disk.

    Safe to call from the event loop precisely because it does no IO — the
    flush is a separate, off-loop step, and *identity* is read off the pool key
    the caller already holds rather than computed here. Returns True when this
    is the first time *code* was seen for *server_name*, so a caller can log it
    once at a louder level than the per-occurrence debug line.
    """
    if _sink is None:
        return False
    return _sink.record(server_name, code, identity)


def observed_codes(server_name: str, identity: str = "") -> tuple[str, ...]:
    """Codes observed for *server_name* under *identity*, off the process sink.

    The read half of ``record_observed``, and the reason :meth:`codes_for` had no
    caller on the serve path: the observation sites reach the sink through these
    module functions, and until now only the writers existed. Recording a hazard
    could therefore change a label on the MCP page and nothing else.

    Identity-checked deliberately -- see :meth:`HazardLedger.codes_for`. A caller
    that ACTS on this (refusing to pool) must not strand a server on evidence
    about the build it replaced, so an upgrade or a config edit reads as
    unobserved and re-earns pooling.

    In-memory and IO-free, so it is safe on the event loop. Returns empty when no
    sink is installed, which is the truth for a process that never observes
    anything (the stub, and unit tests).
    """
    if _sink is None:
        return ()
    return _sink.codes_for(server_name, identity)


def retreat_codes(server_name: str, identity: str = "") -> tuple[str, ...]:
    """Observed hazards that require a private backend for this launch.

    Roots alone follow ``folder_use.roots_keeps_per_chat``, including its saved
    answer and declaration exceptions. An unroutable request still retreats.
    """
    return tuple(
        code for code in observed_codes(server_name, identity) if code != HAZARD_ROOTS_REQUESTED
    )


def retract_observed(server_name: str, code: str, identity: str = "") -> bool:
    """Forget *code* for one launch of *server_name* on the process sink.

    Only ``roots_requested`` is retractable: every other code stays until the
    launch changes or an operator clears it.
    """
    if _sink is None or code != HAZARD_ROOTS_REQUESTED:
        return False
    return _sink.retract(server_name, code, identity)


def clear_observed(server_name: str) -> bool:
    """Drop every observation for *server_name* from the process sink.

    In-memory like ``record_observed``; the caller flushes. Returns False when
    there was nothing to forget, so an operator surface can say so instead of
    reporting a clear that changed nothing.
    """
    if _sink is None:
        return False
    return _sink.clear(server_name)


def flush_sink() -> None:
    """Persist the sink. Blocking IO — call via ``asyncio.to_thread``."""
    if _sink is not None:
        _sink.flush()
