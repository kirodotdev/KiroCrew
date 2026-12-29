"""Seeded interleavings of the app-event drain against its consent and safety invariants.

A deterministic scheduler (``random.Random(seed)``) runs a sequence of: an app publishing
a file, a drain pass, a config write (recording or export flipped), the consent worker
finding recording or export moved on disk, a config write no consent reads (one the
watcher never sees, and one it applies with the path it names), a recorder rebuild, a
withdrawal that arrives while the drain is recording, a transient read error, a file
another process holds open, a gateway restart (plain, with recording pinned off or on
again by the environment, or with consent flipped and back while no gateway ran, and rows
queued across it), a store app's install record unreadable for a few refreshes, an app
install and an app uninstall (a store app with a public name, or a local app with none), a
store app turned to dev mode (private) and back, a store app dropped from the store
catalog (private for its events) and back, the catalog unreadable for a few refreshes
(every store app unknown for its events), a flood of files past the queue cap, rows with
a wide non-ASCII undeclared attribute, a same-consent rebuild between two holds of one
file, and rows of many shapes. The real drain (``app_events.drain_app``), the real
consent epoch (``app_consent``) and the provider's own config watcher, consent worker,
install and detach (``provider._on_config_change``, ``_consent_worker``,
``_install_locked``, ``_take_provider_locked``) run.
An app writes what a real one does: each row stamped with the epoch its consent file
names, published whole by a rename into the inbox; a careless app also writes while
told ``false``, with the last epoch it saw.

A withdrawal that arrives during the counter writes tries the epoch lock without
waiting: when the drain holds it (as it must), the withdrawal is applied right after
the pass, as a real one waiting on the lock is; when it does not, it is applied
mid-write and I0 catches the rows that follow.

Invariants, checked on every point a recorder takes and at the end of the run:

* I0: no point reaches a recorder after its detach.
* I1: a row written while recording was off is never counted.
* I1b: a row written while export was off is never counted into an exporting recorder.
* I2: a row written before a gateway restart is never counted after it (the epoch is
  kept in memory only).
* I3: a row whose file met a transient read error, or could not be taken (held open),
  is still counted once.
* I3x: every steady row is counted exactly once. Steady: written while recording was on,
  stamped with the epoch then current, and no consent change, restart or uninstall
  since. A rebuild under the same consent and a config write no consent reads keep a
  row steady.
* I2b: a store app's row is counted only under the name the app had when it was written;
  a row written while it was private (dev mode, or not in the store catalog), or by an
  app with no public id, is never counted.
* I4: after an uninstall, the drain and the consent epoch keep no state for the app
  (memory stays bounded).
* I5: no row is counted twice.
* I6: after a pass, an app's inbox holds at most the queue cap of published files.
* I7: one gateway process records at most the series cap of distinct shapes per app.

The model runs under small caps (:data:`MODEL_FILES_PER_PASS`, :data:`MODEL_QUEUED_FILES`,
:data:`MODEL_SERIES_PER_APP`, one row per hold) so 40 ops reach them; rows of an app past a
cap are not steady.

Each invariant names the first seeds that break it, so a failure can be replayed with
:func:`run_seed`.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import os
import random
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_crew.apps import telemetry_block as mt
from kiro_crew.config.loader_locations import config_path
from kiro_crew.metrics import app_consent
from kiro_crew.metrics import app_events as ae
from kiro_crew.metrics import feature_usage as fu
from kiro_crew.metrics import provider
from kiro_crew.metrics.recorder_build import _Build

#: The drain is POSIX only in v1 (``app_events.start``): on Windows it never runs.
pytestmark = pytest.mark.skipif(os.name == "nt", reason="the app-event drain is POSIX only")

BLOCK = {
    "events": {
        "el.run_started": {
            "attributes": {"kind": ["search", "simulated"], "n": [str(i) for i in range(8)]}
        }
    }
}
SEEDS = range(1200)
#: Seeds per test item, so each item stays well inside a per-test timeout on a slow
#: runner; all of :data:`SEEDS` run.
CHUNK = 50
OPS_PER_SEED = 40
#: The caps the model runs under: small, so a run of 40 ops reaches them.
MODEL_FILES_PER_PASS = 2
MODEL_QUEUED_FILES = 6
MODEL_SERIES_PER_APP = 3
#: An undeclared attribute of this many non-ASCII characters fits the line cap as written
#: (2 bytes each) and would not once escaped (6 bytes each).
WIDE = 1500

#: The op mix: weights only, the sequence is the seed's.
OPS = (
    ("write", 28),
    ("careless_write", 4),
    ("drain", 24),
    ("cfg", 14),
    ("worker", 5),
    ("cfg_other", 4),
    ("cfg_keep", 5),
    ("rebuild", 9),
    ("off_during_record", 4),
    ("transient", 6),
    ("held_open", 4),
    ("restart", 4),
    ("pin", 3),
    ("down_flip", 2),
    ("uninstall", 3),
    ("install", 4),
    ("dev_mode", 4),
    ("flood", 3),
    ("wide_write", 4),
    ("rebuild_mid_file", 4),
    ("shapes", 3),
    ("record_unreadable", 3),
    ("uninstall_other", 3),
    ("delist", 3),
    ("catalog_unread", 3),
)

#: A transient read error, by the errno its OS reports.
TRANSIENT = (errno.EMFILE, errno.EIO, errno.EACCES)


@dataclass
class _Row:
    rid: str
    app: str
    consent: bool
    export: bool
    steady: bool
    faulted: bool = False
    #: The app's exported name when the row was written; ``None`` while it was private.
    label: str | None = None
    #: The gateway process the row was written under.
    process: int = 0


@dataclass
class _Rec:
    """A recorder the model installed, with the settings it was built under."""

    world: "_World"
    consent: bool
    export: bool
    detached: bool = False
    enabled: bool = field(init=False)

    def __post_init__(self) -> None:
        self.enabled = self.consent

    def counter(self, name, value=1, *, unit="1", attrs=None, **kwargs) -> None:
        self.world.took(self, dict(attrs or {}))


class _World:
    def __init__(self, seed: int, root: Path, spec) -> None:
        self.rng = random.Random(seed)
        self.root = root
        self.spec = spec
        self.consent = self.export = True
        self.apps: dict[str, Path] = {}
        self.rows: dict[str, _Row] = {}
        self.counted: dict[str, int] = {}
        self.violations: list[tuple[str, str]] = []
        self.counting: list[_Row] = []
        self.armed_off = False
        self.pending_off = False
        self.armed_read: int | None = None
        self.armed_unlink = False
        self.serial = 0
        self.trace: list[str] = []
        self.last_epoch: dict[str, str] = {}  # what a careless app keeps writing with
        self.pinned = False  # recording pinned off by the environment (no config write)
        self.config_serial = 0
        self.public: dict[str, str] = {}  # store apps with a public name now (not in dev mode)
        self.store: set[str] = set()  # every installed store app, public or in dev mode
        self.delisted: set[str] = set()  # store apps the store catalog does not list now
        self.catalog_unread = 0  # refreshes the store catalog cannot be read
        self.noisy: set[str] = set()  # apps that published past a cap: their rows may be cut
        self.process = 0  # moves at every gateway stop
        self.shapes: dict[tuple[str, int], set[tuple]] = {}
        self.armed_rebuild = False
        self.unreadable: dict[str, int] = {}  # store app -> refreshes its record fails to read
        self.lazy = False  # this process has built no recorder: its first metric call does
        self.holds = 0  # epoch holds taken for the file being counted

    @property
    def recording(self) -> bool:
        return self.consent and not self.pinned

    def unsteady(self) -> None:
        for row in self.rows.values():
            row.steady = False

    def touch_config(self) -> None:
        self.config_serial += 1
        config = config_path()
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"serial": self.config_serial}))

    # -- the provider, driven through its own functions ------------------------------

    #: The watcher's changed path for each consent input the model flips.
    CONSENT_PATHS = {
        "consent": "telemetry.enabled",
        "export": "telemetry.otlp_endpoints",
    }
    #: Paths no consent reads: the watcher still rebuilds, the epoch stays.
    KEEP_PATHS = ("telemetry.retention_days", "telemetry.export_interval_seconds", "agent.provider")

    def watcher(self, *paths: str) -> None:
        """The config watcher applying a change of *paths* (the real ``ConfigChange`` shape:
        a frozenset of dotted paths), or one that names none."""
        change = SimpleNamespace(new=None, changed=frozenset(paths))
        if not paths and self.rng.random() < 0.5:
            change = SimpleNamespace(new=None)  # a change that names no paths
        recorder = provider._recorder
        asyncio.run(provider._on_config_change(change))
        if isinstance(recorder, _Rec):
            recorder.detached = True

    def config_write(self, name: str, value: bool) -> None:
        setattr(self, name, value)
        self.unsteady()
        self.touch_config()
        self.watcher(*((self.CONSENT_PATHS[name],) if self.rng.random() < 0.7 else ()))

    def config_keep(self) -> None:
        """A write of a path no consent reads: rows stay steady, the recorder is rebuilt."""
        self.touch_config()
        self.watcher(self.rng.choice(self.KEEP_PATHS))
        if self.rng.random() < 0.7:
            self.rebuild()  # the next metric call rebuilds; otherwise a later op does

    def build(self) -> _Build:
        rec = _Rec(self, self.recording, self.export and self.recording)
        return _Build(rec, None, self.recording, None, None, self.export, False, exports="")

    def rebuild(self) -> None:
        self.lazy = False
        old = provider._recorder
        built = self.build()
        with provider._lock:
            provider._take_provider_locked()
            provider._install_locked(built)
        if isinstance(old, _Rec):
            old.detached = True

    def worker(self, name: str) -> None:
        """Recording or export moved on disk, and the consent worker (not the watcher)
        finds it: it detaches, installs a placeholder, then rebuilds."""
        setattr(self, name, not getattr(self, name))
        self.unsteady()
        self.touch_config()
        old = provider._recorder
        with patch.multiple(
            provider,
            KiroCrewConfig=SimpleNamespace(load=lambda: SimpleNamespace(telemetry=None)),
            _consent_enabled=lambda tel: self.consent,
            _held_consent=lambda cfg, enabled: enabled and not self.pinned,
            outbound_consented=lambda cfg: self.export,
            _agent_key=lambda cfg: None,
            _endpoints_key=lambda tel: None,
            _build_recorder=self.build,
        ):
            provider._consent_worker(provider._build_generation)
        if old is not provider._recorder and isinstance(old, _Rec):
            old.detached = True

    def public_app_ids(self) -> object:
        """``store_origin.public_app_ids``: a store app whose install record cannot be read
        just now is missing from the scan, and the scan says so (``unread``)."""
        from kiro_crew.apps.store_origin import PublicAppIds

        unread = {app for app, left in self.unreadable.items() if left > 0}
        for app in unread:
            self.unreadable[app] -= 1
        ids = PublicAppIds({a: v for a, v in self.public.items() if a not in unread}, {})
        ids.unread = frozenset(unread)  # type: ignore[attr-defined]
        if self.catalog_unread:  # no store app's listing can be told: unknown for events
            self.catalog_unread -= 1
            ids.event_unknown = frozenset(a for a in ids if a in self.store)
        else:
            ids.event_private = frozenset(a for a in ids if a in self.delisted)
        return ids

    def get_recorder(self) -> object:
        """``provider.get_recorder``: the first call of a process builds its recorder."""
        if self.lazy and provider._recorder is None:
            self.rebuild()
        return provider._recorder

    def stop(self) -> None:
        recorder = provider._recorder
        with provider._lock:
            provider._take_provider_locked()
        if isinstance(recorder, _Rec):
            recorder.detached = True
        app_consent.reset_for_testing()  # a new process: the epoch was in memory only
        ae._ATTEMPTS.clear()
        ae._GAVE_UP.clear()
        ae._DEFERRED.clear()
        ae._STRAYS.clear()
        ae._SHAPES.clear()
        fu._public_app_ids = {}  # a new process has read no install record yet
        self.process += 1
        self.unsteady()  # a new epoch starts: no row queued before it can count

    def boot(self) -> None:
        """A new process: the first recorder built at boot, or by the first pass."""
        if self.rng.random() < 0.5:
            self.lazy = True  # the first pass builds the first recorder
        else:
            self.rebuild()

    def restart(self) -> None:
        self.stop()
        self.boot()

    def pin(self) -> None:
        """A restart with recording pinned off by the environment, or the pin lifted."""
        self.pinned = not self.pinned
        self.unsteady()
        self.restart()

    def down_flip(self, name: str) -> None:
        """Consent flipped and back while no gateway ran; an app wrote meanwhile."""
        self.stop()
        self.unsteady()
        setattr(self, name, not getattr(self, name))
        self.touch_config()
        if self.apps:
            self.process -= 1  # the row carries the stopped run's epoch: I2 must hold for it
            self.write(self.rng.choice(sorted(self.apps)))
            self.process += 1
        setattr(self, name, not getattr(self, name))
        self.touch_config()
        self.boot()

    # -- what a recorder takes --------------------------------------------------------

    def took(self, rec: _Rec, attrs: dict) -> None:
        if not self.counting:
            return
        row = self.counting[-1]
        self.counted[row.rid] = self.counted.get(row.rid, 0) + 1
        if self.counted[row.rid] > 1:
            self.flag("I5", f"row {row.rid} counted {self.counted[row.rid]} times")
        if rec.detached:
            self.flag("I0", f"row {row.rid} reached a detached recorder")
        if not row.consent:
            self.flag("I1", f"row {row.rid} written while recording was off was counted")
        if rec.export and not row.export:
            self.flag("I1b", f"row {row.rid} written while export was off was exported")
        if row.process != self.process:
            self.flag("I2", f"row {row.rid} written before a restart was counted after it")
        if attrs.get("app") != row.label:
            self.flag(
                "I2b", f"row {row.rid} written as {row.label} was counted as {attrs.get('app')}"
            )
        shape = tuple(
            sorted((k, v) for k, v in attrs.items() if k not in ("app", "entity_version"))
        )
        seen = self.shapes.setdefault((row.app, self.process), set())
        seen.add(shape)
        if len(seen) > MODEL_SERIES_PER_APP:
            self.flag("I7", f"app {row.app} reached {len(seen)} series in one process")

    def flag(self, invariant: str, what: str) -> None:
        self.violations.append((invariant, f"{what}; ops: {' '.join(self.trace[-12:])}"))

    # -- the apps ---------------------------------------------------------------------

    def refresh(self) -> None:
        """The gateway re-reading the install records (an app lifecycle change, a pass)."""
        fu.refresh_public_app_ids()

    def install(self) -> None:
        self.serial += 1
        if self.rng.random() < 0.5:
            app = f"store-app-{self.serial}"
            self.store.add(app)
            self.public[app] = "1.0.0"
        else:
            app = f"local-app-{self.serial}"  # a local install: no public id, private
        data = self.root / app / "data"
        data.mkdir(parents=True)
        (data.parent / "app.json").write_text("{}")  # what the real install writes there
        self.apps[app] = data
        self.refresh()
        self.drain(app)  # the gateway makes the folders on its first pass

    def uninstall(self, app: str) -> None:
        data = self.apps.pop(app)
        shutil.rmtree(data.parent, ignore_errors=True)
        self.store.discard(app)
        self.delisted.discard(app)
        self.public.pop(app, None)
        self.refresh()
        for row in self.rows.values():
            # Only this app's queued rows may be cut: its name is gone, so its rows can never
            # count (an uninstall keeps its data by default). Every other app keeps its own.
            if row.app == app:
                row.steady = False

    def dev_mode(self, app: str, on: bool) -> None:
        """A store app turned to dev mode (private: no public name) or back; the gateway
        re-reads the install records on the change, as it does on every lifecycle change."""
        if app not in self.store:
            return
        if on and app in self.public:
            del self.public[app]
            for row in self.rows.values():
                if row.app == app:
                    row.steady = False  # this app's name moved; no other app's rows go
        elif not on:
            self.public[app] = "1.0.0"
        self.refresh()

    def delist(self, app: str, on: bool) -> None:
        """The store catalog drops a store app (its events are private) or lists it again;
        the next refresh reads that, as the gateway's periodic scan does."""
        if app not in self.store:
            return
        if on and self.label(app) is not None:
            for row in self.rows.values():
                if row.app == app:
                    row.steady = False  # this app's name moved; no other app's rows go
        (self.delisted.add if on else self.delisted.discard)(app)
        self.refresh()

    def label(self, app: str) -> str | None:
        """The app's exported name now, ``None`` while private (a local app always is)."""
        if app not in self.store:
            return None
        return app if app in self.public and app not in self.delisted else None

    def inbox_files(self, app: str) -> int:
        try:
            names = os.listdir(self.apps[app] / ae.TELEMETRY_DIR / ae.INBOX)
        except OSError:
            return 0
        return sum(1 for n in names if ae._INBOX_RE.fullmatch(n))

    def told(self, app: str) -> dict:
        try:
            return json.loads((self.apps[app] / ae.TELEMETRY_DIR / ae.CONSENT).read_text())
        except (OSError, ValueError):
            return {}

    def write(
        self,
        app: str,
        careless: bool = False,
        rows: int = 0,
        wide: bool = False,
        shapes: bool = False,
    ) -> None:
        """One published file of 1-2 rows (*rows* when given). *wide* rows carry a long
        non-ASCII undeclared attribute; *shapes* rows a random declared ``n``."""
        told = self.told(app)
        epoch = told.get("epoch") if told.get("recording") else None
        if epoch is None and careless:
            epoch = self.last_epoch.get(app)
        if epoch is None:
            return  # an app that was never told an epoch writes nothing
        self.last_epoch[app] = epoch
        named = ae._label(app)
        live = (
            named is not None
            and app_consent._epoch is not None
            and (install := ae._install_of(app)) is not None
            and ae._app_epoch(
                app_consent._epoch, named, app_consent.name_moves(app), install, self.spec
            )
            == epoch
            and not app_consent._stale
        )
        label = self.label(app)
        lines = []
        for _ in range(rows or self.rng.randint(1, 2)):
            self.serial += 1
            rid = f"{self.serial:08x}"
            steady = (
                live
                and self.recording
                and not careless
                and label is not None
                and app not in self.noisy
            )
            self.rows[rid] = _Row(
                rid, app, self.recording, self.export, steady, label=label, process=self.process
            )
            attrs: dict[str, str] = {"kind": rid}
            if wide:
                attrs["pad"] = "\u00e9" * WIDE
            if shapes:
                attrs["n"] = str(self.rng.randrange(8))
            row = {"v": 2, "epoch": epoch, "event": "el.run_started", "attrs": attrs}
            lines.append(json.dumps(row, ensure_ascii=False) + "\n")
        tdir = self.apps[app] / ae.TELEMETRY_DIR
        tmp = tdir / ".publishing.tmp"
        tmp.write_text("".join(lines), encoding="utf-8")
        self.serial += 1
        os.replace(tmp, tdir / ae.INBOX / f"{self.serial}-ab.jsonl")  # rename-ok: one writer

    def drain(self, app: str) -> None:
        if self.inbox_files(app) > MODEL_QUEUED_FILES:
            # Past the queue cap a pass may cut the newest files: none of its rows is steady.
            for row in self.rows.values():
                if row.app == app:
                    row.steady = False
        ae.drain_app(app, self.apps[app], self.spec, app_root=self.apps[app].parent)
        if self.pending_off:
            self.pending_off = False
            self.config_write("consent", False)  # the withdrawal that waited on the lock
        if app in self.apps and self.inbox_files(app) > MODEL_QUEUED_FILES:
            self.flag("I6", f"app {app} keeps {self.inbox_files(app)} files after a pass")

    def drain_all(self) -> None:
        self.refresh()  # drain_once re-reads the app labels first
        for name in sorted(self.apps):
            self.drain(name)
        keys = {ae.inbox_key(d) for d in self.apps.values()}
        ae._prune(keys, keys)
        ae._forget_removed(lambda app: self.root / app)
        kept = set(ae._ATTEMPTS) | set(ae._GAVE_UP) | set(ae._DEFERRED) | set(ae._STRAYS)
        if kept - {ae.inbox_key(d) for d in self.apps.values()}:
            self.flag("I4", "drain state kept for an uninstalled app")
        removed = (set(app_consent._named) | set(app_consent._moves)) - set(self.apps)
        if any(fu.app_identity_known(app) for app in removed):  # unknown waits for a read
            self.flag("I4", "consent epoch keeps a name for an uninstalled app")

    # -- one run ----------------------------------------------------------------------

    def step(self) -> None:
        names, weights = zip(*OPS)
        op = self.rng.choices(names, weights)[0]
        if op != "install" and not self.apps:
            op = "install"
        app = self.rng.choice(sorted(self.apps)) if self.apps else ""
        if op == "write":
            self.write(app)
        elif op == "careless_write":
            self.write(app, careless=True)
        elif op == "drain":
            self.drain_all()
        elif op == "cfg":
            name = self.rng.choice(("consent", "export"))
            self.config_write(name, not getattr(self, name))
            op = f"{name}={getattr(self, name)}"
        elif op == "worker":
            name = self.rng.choice(("consent", "export"))
            self.worker(name)
            op = f"worker:{name}={getattr(self, name)}"
            if self.rng.random() < 0.5:
                # Two rechecks 30 s apart, inside one drain interval: moved and back, an
                # app writing between.
                self.write(app)
                self.worker(name)
                op += f",back={getattr(self, name)}"
        elif op == "cfg_other":
            self.touch_config()  # a key no consent reads: the watcher is not called
        elif op == "cfg_keep":
            self.config_keep()
        elif op == "pin":
            self.pin()
            op = f"pin={self.pinned}"
            if self.pinned and self.rng.random() < 0.5:
                self.write(app)  # the app still reads the last run's file
                self.pin()  # this run stopped before its first pass
                op += ",stopped"
        elif op == "down_flip":
            name = self.rng.choice(("consent", "export"))
            self.down_flip(name)
            op = f"down_flip:{name}"
        elif op == "rebuild":
            self.rebuild()
        elif op == "off_during_record":
            self.armed_off = True
        elif op == "transient":
            self.armed_read = self.rng.choice(TRANSIENT)
            op = f"transient:{errno.errorcode[self.armed_read]}"
        elif op == "held_open":
            self.armed_unlink = True
        elif op == "restart" and self.rng.random() < 0.5:
            # Rows queued across a restart: dropped as an old epoch, never counted (I2).
            self.write(app)
            self.restart()
            if provider._recorder is None:
                self.rebuild()
            for _ in range(3):
                self.drain_all()
            op = "restart,queued"
        elif op == "restart":
            self.restart()
        elif op == "uninstall":
            self.uninstall(app)
        elif op == "install":
            self.install()
        elif op == "dev_mode":
            on = app in self.public
            self.dev_mode(app, on)
            op = f"dev_mode:{app}={on}"
            roll = self.rng.random()
            if on and roll < 0.4:
                # Into dev mode and back between two passes; the app writes meanwhile.
                self.write(app, careless=self.rng.random() < 0.5)
                self.dev_mode(app, False)
                op += ",back"
            elif on and roll < 0.8:
                # A pass while in dev mode tells the app what it may do; it writes, and
                # leaves dev mode before the next pass.
                self.drain_all()
                if app in self.apps:
                    self.write(app)
                    self.dev_mode(app, False)
                op += ",pass,back"
        elif op == "flood":
            self.noisy.add(app)
            for row in self.rows.values():
                if row.app == app:
                    row.steady = False
            for _ in range(MODEL_QUEUED_FILES + 2):
                self.write(app, rows=1)
        elif op == "wide_write":
            self.write(app, rows=3, wide=True)
        elif op == "rebuild_mid_file":
            # A same-consent rebuild between two holds of a wide file: what was steady is
            # counted once by the time the inbox is empty.
            before = set(self.rows)
            self.write(app, rows=3, wide=True)
            if provider._recorder is None:
                self.rebuild()  # the next metric call builds one (get_recorder)
            self.armed_rebuild = True
            self.counted_once(app, before, "wide row put back")
            self.armed_rebuild = False
        elif op == "uninstall_other":
            # Two apps queue rows, then one is uninstalled before the next pass: only the
            # uninstalled app's rows go; the other's steady rows still count once.
            others = sorted(a for a in self.apps if a != app)
            if not others:
                return
            gone = self.rng.choice(others)
            before = set(self.rows)
            self.write(app)
            self.write(gone)
            self.uninstall(gone)
            if provider._recorder is None:
                self.rebuild()
            self.counted_once(app, before, "row queued over another app's uninstall")
            op = "uninstall_other"
        elif op == "delist":
            stored = sorted(a for a in self.store if a in self.apps)
            if not stored:
                return
            moved = self.rng.choice(stored)
            on = moved not in self.delisted
            self.delist(moved, on)
            op = f"delist:{moved}={on}"
            if on and self.rng.random() < 0.5:
                # A pass while it is not listed, a write, and listed again before the next.
                self.drain_all()
                self.write(moved, careless=self.rng.random() < 0.5)
                self.delist(moved, False)
                op += ",pass,back"
        elif op == "catalog_unread":
            # The store catalog cannot be read for a few refreshes; no name moved, so every
            # app's steady rows still count once.
            named = sorted(a for a in self.public if a in self.apps and a not in self.delisted)
            if not named:
                return
            bad = self.rng.choice(named)
            before = set(self.rows)
            self.write(app)
            self.write(bad)
            self.catalog_unread = self.rng.randint(1, 3)
            self.refresh()
            if provider._recorder is None:
                self.rebuild()  # the next metric call builds one (get_recorder)
            self.counted_once(bad, before, "row queued over an unreadable store catalog", app)
            self.catalog_unread = 0
        elif op == "record_unreadable":
            # A named store app's install record cannot be read for a few refreshes; its
            # name did not move, so every app's steady rows still count once.
            named = sorted(a for a in self.public if a in self.apps)
            if not named:
                return
            bad = self.rng.choice(named)
            before = set(self.rows)
            self.write(app)
            self.write(bad)
            self.unreadable[bad] = self.rng.randint(1, 3)
            if provider._recorder is None:
                self.rebuild()  # the next metric call builds one (get_recorder)
            self.counted_once(bad, before, "row queued over an unreadable install record", app)
            self.unreadable.clear()
            op = "record_unreadable"
        elif op == "shapes":
            self.noisy.add(app)
            for row in self.rows.values():
                if row.app == app:
                    row.steady = False
            self.write(app, rows=4, shapes=True)
        self.trace.append(op)

    def counted_once(self, app: str, before: set[str], what: str, also: str = "") -> None:
        """Passes until *app*'s inbox (and *also*'s) is empty; then each row written since
        *before* that is still steady has been counted exactly once."""
        for _ in range(20):
            self.drain_all()
            waiting = [a for a in (app, also) if a and a in self.apps and self.inbox_files(a)]
            if app not in self.apps or not waiting:
                break
        for rid in set(self.rows) - before:
            row, got = self.rows[rid], self.counted.get(rid, 0)
            if row.steady and not row.faulted and app in self.apps and got != 1:
                self.flag("I3x", f"{what}: steady row {rid} counted {got} times")

    def settle(self) -> None:
        """Steady state at the end: no armed fault, a live recorder, a few passes."""
        self.armed_off = self.pending_off = self.armed_unlink = self.armed_rebuild = False
        self.armed_read = None
        self.unreadable.clear()
        self.catalog_unread = 0
        if provider._recorder is None:
            self.rebuild()
        for _ in range(40):  # a few files per pass: until every inbox is empty
            self.drain_all()
            if not any(self.inbox_files(a) for a in self.apps):
                break
        self.drain_all()
        for row in self.rows.values():
            got = self.counted.get(row.rid, 0)
            if row.app not in self.apps or not row.steady or got == 1:
                continue
            self.flag("I3" if row.faulted else "I3x", f"steady row {row.rid} counted {got} times")


def run_seed(seed: int, root: Path, spec) -> list[tuple[str, str]]:
    """Run one seeded interleaving; the invariant violations it found, in order."""
    world = _World(seed, root, spec)
    real_read, real_event, real_rename = ae._read, ae.record_app_event, ae._Folder.rename
    real_count = ae._count_row

    def mark_faulted(folder, name: str) -> None:
        try:
            for line in (Path(folder.key) / name).read_text(encoding="utf-8").splitlines():
                rid = json.loads(line)["attrs"]["kind"]
                if rid in world.rows:
                    world.rows[rid].faulted = True
        except (OSError, ValueError, KeyError):
            pass

    def read(folder, name, *args):
        if world.armed_read is not None and ae._INBOX_RE.fullmatch(name):
            code, world.armed_read = world.armed_read, None
            mark_faulted(folder, name)
            raise OSError(code, "injected")
        return real_read(folder, name, *args)

    def rename(self, src, dst):
        if world.armed_unlink and ae._INBOX_RE.fullmatch(src):
            world.armed_unlink = False
            mark_faulted(self, src)
            raise PermissionError(errno.EACCES, "held open by another process")
        return real_rename(self, src, dst)

    def count_row(app, spec_, row, run, recorder):
        rid = (row.get("attrs") or {}).get("kind")
        found = world.rows.get(rid)
        if found is None:
            return 0
        world.counting.append(found)
        attrs = {"kind": "search"}
        if "n" in row["attrs"]:
            attrs["n"] = row["attrs"]["n"]
        try:
            return real_count(app, spec_, {**row, "attrs": attrs}, run, recorder)
        finally:
            world.counting.pop()

    real_held, real_drain_file = app_consent.held, ae._drain_file

    def held(epoch, generation):
        world.holds += 1
        if world.armed_rebuild and world.holds > 1:
            world.armed_rebuild = False
            world.rebuild()  # the same consent, between two holds of one file
        return real_held(epoch, generation)

    def drain_file(*args, **kwargs):
        world.holds = 0
        return real_drain_file(*args, **kwargs)

    def record_event(*args, **kwargs):
        if world.armed_off:
            world.armed_off = False
            if app_consent._lock.acquire(blocking=False):
                app_consent._lock.release()  # nothing holds the lock: the off lands now
                world.config_write("consent", False)
            else:
                world.pending_off = True  # it waits for the lock, as a real withdrawal does
        return real_event(*args, **kwargs)

    config_path().unlink(missing_ok=True)
    app_consent.reset_for_testing()
    patches = [
        patch.object(provider, "_recorder", None),
        patch.object(provider, "_provider", None),
        patch.object(provider, "_initialized", False),
        patch.object(provider, "_built_consent", None),
        patch.object(provider, "_built_outbound", None),
        patch.object(provider, "_built_agent_key", None),
        patch.object(provider, "_built_endpoints_key", None),
        patch.object(provider, "_consent_checked_at", 0.0),
        patch.object(provider, "_ever_built", False),
        patch.object(provider, "_check_in_flight", False),
        patch.object(provider, "_build_generation", 0),
        patch.object(provider, "get_recorder", world.get_recorder),
        patch.object(fu, "_public_app_ids", {}),
        patch.object(fu, "_personal_app_ids", {}),
        patch.object(fu, "_personal_ids_wanted", False),
        patch.object(fu, "_personal_ids_ever_wanted", False),
        patch.object(ae, "_ATTEMPTS", {}),
        patch.object(ae, "_GAVE_UP", {}),
        patch.object(ae, "_DEFERRED", {}),
        patch.object(ae, "_STRAYS", {}),
        patch.object(ae, "_read", read),
        patch.object(ae._Folder, "rename", rename),
        patch.object(ae, "_count_row", count_row),
        patch.object(ae, "record_app_event", record_event),
        patch.object(ae, "_drain_file", drain_file),
        patch.object(app_consent, "held", held),
        patch.object(ae, "ROWS_PER_HOLD", 1),
        patch.object(ae, "MAX_FILES_PER_PASS", MODEL_FILES_PER_PASS),
        patch.object(ae, "MAX_QUEUED_FILES", MODEL_QUEUED_FILES),
        patch.object(ae, "MAX_SERIES_PER_APP", MODEL_SERIES_PER_APP),
        patch.object(ae, "_SHAPES", {}),
        patch("kiro_crew.apps.store_origin.public_app_ids", world.public_app_ids),
    ]
    with contextlib.ExitStack() as stack:
        for p_ in patches:
            stack.enter_context(p_)
        try:
            world.rebuild()
            for _ in range(OPS_PER_SEED):
                world.step()
            world.settle()
        finally:
            app_consent.reset_for_testing()
            config_path().unlink(missing_ok=True)
    return world.violations


@pytest.fixture
def spec():
    parsed, errors = mt.parse(BLOCK)
    assert errors == []
    return parsed


@pytest.mark.parametrize("start", range(SEEDS.start, SEEDS.stop, CHUNK))
def test_seeded_interleavings_keep_the_drain_invariants(tmp_path, spec, start):
    chunk = range(start, min(start + CHUNK, SEEDS.stop))
    first: dict[str, tuple[int, str]] = {}
    seeds: dict[str, list[int]] = {}
    for seed in chunk:
        try:
            found = run_seed(seed, tmp_path / f"s{seed}", spec)
        except Exception as exc:  # name the seed, so it can be replayed with run_seed
            raise AssertionError(f"seed {seed} raised {exc!r}") from exc
        for invariant, what in found:
            first.setdefault(invariant, (seed, what))
            if seed not in seeds.setdefault(invariant, []):
                seeds[invariant].append(seed)
    report = "\n".join(
        f"{inv}: {len(seeds[inv])} of {len(chunk)} seeds, first {first[inv][0]} "
        f"(seeds {seeds[inv][:8]}): {first[inv][1]}"
        for inv in sorted(first)
    )
    assert not first, "drain invariants broken:\n" + report
