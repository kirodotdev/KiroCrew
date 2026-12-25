"""Personal app ids: the random-id record, and what each destination is sent.

The record tests drive ``personal_app_ids.ids_for`` on a real file under the test's
data home. The destination tests use the real SDK: one ``MeterProvider``, the real
local JSONL sink, and wrapped destinations shaped like the ones that exist (a build
destination that lists ``personal``, a product destination that lists nothing, an
operator's own entry, an edition destination that lists another namespace), each
asserted on the batch its exporter was handed.
"""

from __future__ import annotations

import json
import math
import re
import threading
from types import SimpleNamespace

import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import MetricExportResult, PeriodicExportingMetricReader

from kiro_crew.metrics import destination_filter as df
from kiro_crew.metrics import feature_usage as fu
from kiro_crew.metrics import personal_app_ids as pa
from kiro_crew.metrics.local_exporter import JsonlMetricExporter
from kiro_crew.metrics.temporality import delta_preference
from kiro_crew.platform.interfaces import OtlpDestination

APP_PRESENT = "kirocrew.app.present"
HEX16 = re.compile(r"personal\.[0-9a-f]{16}")


class _Recording:
    def __init__(self) -> None:
        self._preferred_temporality = delta_preference()
        self._preferred_aggregation = None
        self.batches: list = []

    def export(self, metrics_data, timeout_millis: float = 10_000, **kwargs):
        self.batches.append(metrics_data)
        return MetricExportResult.SUCCESS

    def force_flush(self, timeout_millis: float = 10_000) -> bool:
        return True

    def shutdown(self, timeout_millis: float = 30_000, **kwargs) -> None:
        return None

    def points(self, name: str = APP_PRESENT) -> "list[dict]":
        return [
            {**dict(p.attributes or {}), "_value": p.value}
            for b in self.batches
            for rm in b.resource_metrics
            for sm in rm.scope_metrics
            for m in sm.metrics
            if m.name == name
            for p in m.data.data_points
        ]

    def entities(self, name: str = APP_PRESENT) -> "dict[str, float]":
        out: "dict[str, float]" = {}
        for p in self.points(name):
            out[p["Entity"]] = out.get(p["Entity"], 0) + p["_value"]
        return out


def _dest(name: str, namespaces: "frozenset[str]" = frozenset(), **kw) -> OtlpDestination:
    return OtlpDestination(
        name,
        f"https://{name}.example/v1/metrics",
        frozenset({"metrics"}),
        named_entity_namespaces=namespaces,
        **kw,
    )


@pytest.fixture
def wanted(monkeypatch):
    """Personal ids on, as the recorder install sets it for a build that lists ``personal``."""
    monkeypatch.setattr(fu, "_personal_ids_wanted", True)


class _Setup:
    def __init__(self, tmp_path, personal_ids: bool = True) -> None:
        self.local_dir = tmp_path / "local"
        self.local_dir.mkdir()
        self.exporters = {k: _Recording() for k in ("lake", "product", "operator", "edition")}
        lake = _dest("lake", frozenset({"acme", pa.PERSONAL_NAMESPACE}))
        product = _dest("product", allow=frozenset({APP_PRESENT}))
        operator = _dest("operator")
        edition = _dest("edition", frozenset({"acme"}))
        wrapped = [
            df.wrap_if_narrowed(lake, self.exporters["lake"], personal_ids=personal_ids),
            df.wrap_if_narrowed(product, self.exporters["product"], personal_ids=personal_ids),
            df.wrap_if_narrowed(
                operator, self.exporters["operator"], operator_owned=True, personal_ids=personal_ids
            ),
            df.wrap_if_narrowed(edition, self.exporters["edition"], personal_ids=personal_ids),
        ]
        readers = [
            PeriodicExportingMetricReader(e, export_interval_millis=math.inf)
            for e in (JsonlMetricExporter(self.local_dir), *wrapped)
        ]
        self.provider = MeterProvider(metric_readers=readers)
        self.counter = self.provider.get_meter("kiro_crew").create_counter(APP_PRESENT)

    def add(self, entity: str, value: int = 1) -> None:
        self.counter.add(
            value, attributes={"Entity": entity, "entity_version": "private", "status": "on"}
        )

    def flush(self) -> None:
        self.provider.force_flush()

    def local_text(self) -> str:
        return "".join(p.read_text(encoding="utf-8") for p in self.local_dir.glob("*.jsonl"))


@pytest.fixture
def setup(tmp_path):
    built: list = []

    def _make(**kw):
        s = _Setup(tmp_path, **kw)
        built.append(s)
        return s

    yield _make
    for s in built:
        s.provider.shutdown()


# -- the record -----------------------------------------------------------------


def test_an_id_is_random_hex_kept_across_reads_and_new_on_reinstall():
    first = pa.ids_for({"my-app": "2026-12-01T00:00:00Z", "other": "2026-12-01T00:00:01Z"})
    assert all(HEX16.fullmatch(v) for v in first.values()), first
    assert first["my-app"] != first["other"]
    # A later read (another process, a restart) gets the same id from the file.
    assert pa.ids_for({"my-app": "2026-12-01T00:00:00Z"}) == {"my-app": first["my-app"]}
    # A reinstall writes a new installedAt, so the app gets a new id.
    again = pa.ids_for({"my-app": "2026-12-02T09:00:00Z"})
    assert HEX16.fullmatch(again["my-app"]) and again["my-app"] != first["my-app"]


@pytest.mark.usefixtures("wanted")
def test_concurrent_refreshes_publish_one_committed_id(monkeypatch):
    installs = {"my-app": "2026-12-01T00:00:00Z"}
    monkeypatch.setattr(pa, "personal_installs", lambda _public: installs)
    monkeypatch.setattr(fu, "_personal_app_ids", {})

    original_read = pa._read_store
    first_read = threading.Event()
    release_first = threading.Event()
    second_entered_lock = threading.Event()
    second_read = threading.Event()
    real_refresh_lock = threading.Lock()
    entries_lock = threading.Lock()
    entries = 0
    read_count = 0
    read_count_lock = threading.Lock()

    class _RendezvousLock:
        def __enter__(self):
            nonlocal entries
            with entries_lock:
                entries += 1
                if entries == 2:
                    second_entered_lock.set()
            real_refresh_lock.acquire()
            return self

        def __exit__(self, *_exc):
            real_refresh_lock.release()

    monkeypatch.setattr(fu, "_personal_app_ids_refresh_lock", _RendezvousLock())

    def staged_read():
        nonlocal read_count
        stored = original_read()
        with read_count_lock:
            read_count += 1
            this_read = read_count
        if this_read == 1:
            first_read.set()
            assert release_first.wait(timeout=30)
        else:
            second_read.set()
        return stored

    minted: list[str] = []

    def token_hex(_size):
        token = f"{len(minted) + 1:016x}"
        minted.append(token)
        return token

    monkeypatch.setattr(pa, "_read_store", staged_read)
    # Only this module's mints: the refresh also starts an app-event epoch (app_consent).
    monkeypatch.setattr(pa, "secrets", SimpleNamespace(token_hex=token_hex))

    monkeypatch.setattr("kiro_crew.apps.store_origin.public_app_ids", lambda: {})
    first = threading.Thread(target=fu.refresh_public_app_ids)
    second = threading.Thread(target=fu.refresh_public_app_ids)
    first.start()
    assert first_read.wait(timeout=30)
    second.start()
    try:
        assert second_entered_lock.wait(timeout=30)
        assert not second_read.is_set()
    finally:
        release_first.set()
        first.join(timeout=30)
        second.join(timeout=30)

    assert not first.is_alive() and not second.is_alive()
    assert minted == ["0000000000000001"]
    stored = json.loads(pa._store_path().read_text(encoding="utf-8"))["apps"]
    assert fu._personal_app_ids == {"my-app": stored["my-app"]["id"]}


def test_failed_write_returns_only_ids_already_committed(monkeypatch):
    committed = pa.ids_for({"kept": "t1"})["kept"]

    def fail_write(*_args, **_kwargs):
        raise OSError("write failed")

    monkeypatch.setattr(pa, "atomic_write", fail_write)
    assert pa.ids_for({"kept": "t1", "new": "t2"}) == {"kept": committed}
    stored = json.loads(pa._store_path().read_text(encoding="utf-8"))["apps"]
    assert set(stored) == {"kept"}


def _scan_personal(monkeypatch, installs: dict) -> None:
    """A refresh whose install records name *installs* (personal apps) and no public app,
    with personal ids on."""
    from kiro_crew.apps.store_origin import PublicAppIds

    monkeypatch.setattr(fu, "_personal_ids_decided", True)
    monkeypatch.setattr(fu, "_personal_ids_wanted", True)
    monkeypatch.setattr("kiro_crew.apps.store_origin.public_app_ids", lambda: PublicAppIds({}, {}))
    monkeypatch.setattr(pa, "personal_installs", lambda public: pa.PersonalInstalls(installs))
    fu.refresh_public_app_ids()


def test_a_store_that_cannot_be_read_leaves_its_apps_unknown(monkeypatch):
    """A locked store is not an empty one: no app is private for it, and no id is minted
    over the one it holds."""
    kept = pa.ids_for({"notes": "t1"})["notes"]

    def locked(*_args, **_kwargs):
        raise PermissionError(13, "the store is held")

    monkeypatch.setattr("kiro_crew.atomic_write.read_bytes_with_retry", locked)
    _scan_personal(monkeypatch, {"notes": "t1"})
    assert not fu.app_identity_known("notes") and fu.app_public_id("notes") == "private"
    # Read past the lock directly: no id was minted over the stored one.
    stored = json.loads(pa._store_path().read_text(encoding="utf-8"))["apps"]
    assert stored["notes"]["id"] == kept


def test_a_failed_store_write_leaves_an_app_with_no_committed_id_unknown(monkeypatch):
    """A new install whose id could not be saved has no id yet: it waits, it is not private."""
    committed = pa.ids_for({"kept": "t1"})["kept"]

    def fail_write(*_args, **_kwargs):
        raise OSError("write failed")

    monkeypatch.setattr(pa, "atomic_write", fail_write)
    _scan_personal(monkeypatch, {"kept": "t1", "new": "t2"})
    assert fu.app_identity_known("kept") and fu.app_public_id("kept") == committed
    assert not fu.app_identity_known("new")


def test_an_install_time_no_id_can_be_kept_for_is_private_not_unknown(tmp_path, monkeypatch):
    """A record whose ``installedAt`` is not one an id is kept for never gets one: that is
    the record's own state, not a read that failed, so the app is private, not waiting."""
    from kiro_crew.apps import manager
    from kiro_crew.apps.store_origin import PublicAppIds

    meta = SimpleNamespace(origin="local", installedAt="t" * 65)
    monkeypatch.setattr(manager, "apps_dir", lambda: tmp_path)
    (tmp_path / "odd-app").mkdir()
    monkeypatch.setattr(manager, "_read_installed", lambda name, **kw: meta)
    installs = pa.personal_installs(PublicAppIds({}, {}))
    assert "odd-app" not in installs and "odd-app" not in installs.unread


def test_a_store_that_cannot_be_written_warns_once_per_streak(monkeypatch, caplog):
    """Apps whose id is not saved wait unnamed: the operator is told once, not every pass."""
    real = pa.atomic_write

    def fail_write(*_args, **_kwargs):
        raise OSError("write failed")

    monkeypatch.setattr(pa, "_write_warned", False)
    monkeypatch.setattr(pa, "atomic_write", fail_write)
    with caplog.at_level("WARNING", logger=pa.logger.name):
        pa.ids_for({"a": "t1"})
        pa.ids_for({"a": "t1"})
        monkeypatch.setattr(pa, "atomic_write", real)
        pa.ids_for({"a": "t1"})  # saved: the streak ends
        monkeypatch.setattr(pa, "atomic_write", fail_write)
        pa.ids_for({"a": "t1", "b": "t2"})
    warned = [r for r in caplog.records if r.name == pa.logger.name and "not written" in r.message]
    assert len(warned) == 2


def test_the_per_test_reset_forgets_that_the_write_warning_was_said(monkeypatch):
    from conftest_resets_personal_app_ids import _reset_personal_app_ids

    monkeypatch.setattr(pa, "_write_warned", True)  # an earlier test's failed write
    guard = _reset_personal_app_ids()
    next(guard)
    assert pa._write_warned is False
    pa._write_warned = True  # this test's own
    next(guard, None)
    assert pa._write_warned is False


def test_an_unread_record_keeps_its_stored_id():
    """A record that did not read this scan is unknown, not gone: its id is neither returned
    nor forgotten, so the next scan that reads it gets the same id."""
    first = pa.ids_for({"my-app": "t1", "other": "t2"})
    assert pa.ids_for(pa.PersonalInstalls({"other": "t2"}, frozenset({"my-app"}))) == {
        "other": first["other"]
    }
    assert pa.ids_for({"my-app": "t1", "other": "t2"}) == first


def test_the_id_is_not_derived_from_the_app():
    a = pa.ids_for({"same-app": "2026-12-01T00:00:00Z"})
    pa._store_path().unlink()
    b = pa.ids_for({"same-app": "2026-12-01T00:00:00Z"})
    # Same name, same install time, another machine (no record): another id.
    assert a != b


def test_an_uninstalled_app_is_forgotten_and_a_bad_record_starts_afresh():
    pa.ids_for({"gone": "t1", "kept": "t2"})
    pa.ids_for({"kept": "t2"})
    stored = json.loads(pa._store_path().read_text(encoding="utf-8"))
    assert set(stored["apps"]) == {"kept"}
    pa._store_path().write_text("{not json", encoding="utf-8")
    assert HEX16.fullmatch(pa.ids_for({"kept": "t2"})["kept"])
    # A stored id in any other shape is not reused.
    pa._store_path().write_text(
        json.dumps({"v": 1, "apps": {"kept": {"installedAt": "t2", "id": "personal.my-app"}}}),
        encoding="utf-8",
    )
    assert HEX16.fullmatch(pa.ids_for({"kept": "t2"})["kept"])


def test_app_public_id_is_private_while_personal_ids_are_off(monkeypatch):
    monkeypatch.setattr(fu, "_personal_app_ids", {"my-app": "personal.0123456789abcdef"})
    monkeypatch.setattr(fu, "_personal_ids_wanted", False)
    assert fu.app_public_id("my-app", {}) == fu.APP_PRIVATE
    monkeypatch.setattr(fu, "_personal_ids_wanted", True)
    assert fu.app_public_id("my-app", {}) == "personal.0123456789abcdef"
    # An app with a public id keeps it.
    assert fu.app_public_id("weather-app", {"weather-app": "1.0.0"}) == "weather-app"
    fu.set_personal_ids_wanted(False)
    assert fu._personal_app_ids == {}


def test_turning_personal_ids_on_refills_the_map(tmp_path, monkeypatch):
    """A refresh while ids were off left the map empty; turning them on refills it."""
    from kiro_crew.apps import manager

    src = tmp_path / "src" / "my-app"
    src.mkdir(parents=True)
    manifest = {
        "name": "my-app",
        "version": "1.0.0",
        "displayName": "My App",
        "description": "A personal app.",
        "author": "me",
    }
    (src / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert manager.install_app(src).ok
    monkeypatch.setattr(fu, "_public_app_ids", {})
    assert fu.personal_ids_wanted() is False
    fu.refresh_public_app_ids()
    assert fu._personal_app_ids == {}

    thread = fu.set_personal_ids_wanted(True)
    assert thread is not None
    thread.join(timeout=30)
    assert not thread.is_alive()
    assert set(fu._personal_app_ids) == {"my-app"}
    assert HEX16.fullmatch(fu._personal_app_ids["my-app"])
    assert fu.app_public_id("my-app") == fu._personal_app_ids["my-app"]

    # Already on: no second refresh.
    assert fu.set_personal_ids_wanted(True) is None


def test_the_switch_and_a_listing_destination_both_decide(monkeypatch):
    from kiro_crew.config.sections_telemetry import TelemetryConfig

    lake, product = _dest("lake", frozenset({"personal"})), _dest("product")
    assert pa.wanted_by(TelemetryConfig(), (product, lake)) is True
    assert pa.wanted_by(TelemetryConfig(), (product,)) is False
    assert pa.wanted_by(TelemetryConfig(personal_app_ids=False), (lake,)) is False


def test_a_registry_may_not_use_the_personal_namespace():
    from kiro_crew.apps import registry as reg_mod
    from kiro_crew.apps import store_origin

    url = "https://forge.example.com/org/an-app.git"
    for namespace in ("personal", "personal.x"):
        named = {
            reg_mod._registry_identity_key("idx"): store_origin._NamedRegistry(
                namespace, (("an-app", url),)
            )
        }
        assert store_origin._namespaced_id("idx", "an-app", url, named) is None
    named = {
        reg_mod._registry_identity_key("idx"): store_origin._NamedRegistry(
            "acme", (("an-app", url),)
        )
    }
    assert store_origin._namespaced_id("idx", "an-app", url, named) == "acme.an-app"


# -- what each destination is sent ---------------------------------------------


@pytest.mark.usefixtures("wanted")
def test_only_the_destination_that_lists_personal_gets_the_id(setup):
    s = setup()
    s.add("personal.0123456789abcdef")
    s.add("acme.tool")
    s.add("private")
    s.flush()

    assert s.exporters["lake"].entities() == {
        "personal.0123456789abcdef": 1,
        "acme.tool": 1,
        "private": 1,
    }
    # The product destination and the operator's own entry: one private series.
    assert s.exporters["product"].entities() == {"private": 3}
    assert s.exporters["operator"].entities() == {"acme.tool": 1, "private": 2}
    assert s.exporters["edition"].entities() == {"acme.tool": 1, "private": 2}


@pytest.mark.parametrize(
    "entity",
    [
        "personal.0123456789ABCDEF",
        "personal.0123456789abcde",
        "personal.0123456789abcdef0",
        "personal.my-secret-app",
        "personal.0123456789abcdef.x",
        "personal.",
        "personal.someone@example.com",
    ],
)
@pytest.mark.usefixtures("wanted")
def test_any_other_personal_shape_is_private(setup, entity):
    s = setup()
    s.add(entity)
    s.flush()
    for name in ("lake", "product", "operator", "edition"):
        assert s.exporters[name].entities() == {"private": 1}, name


def test_with_personal_ids_off_at_export_the_lake_gets_private(setup, monkeypatch):
    monkeypatch.setattr(fu, "_personal_ids_wanted", True)
    s = setup()
    s.add("personal.0123456789abcdef")
    monkeypatch.setattr(fu, "_personal_ids_wanted", False)
    s.flush()
    assert s.exporters["lake"].entities() == {"private": 1}


def test_a_next_build_redacts_a_captured_personal_id_after_ids_turn_off(setup):
    from kiro_crew.config.sections_telemetry import TelemetryConfig

    # Turning ids on starts the refresh thread; it ends before the ids turn off, so
    # no import or module write of it runs past this test.
    refresh = fu.set_personal_ids_wanted(True)
    assert refresh is not None
    refresh.join(timeout=30)
    assert not refresh.is_alive()
    fu.set_personal_ids_wanted(False)
    current_ids = pa.wanted_by(TelemetryConfig(), (_dest("operator"),))
    assert current_ids is False
    assert fu.personal_ids_wanted() is False
    assert fu.personal_ids_ever_wanted() is True

    s = setup(personal_ids=current_ids or fu.personal_ids_ever_wanted())
    s.add("personal.0123456789abcdef")
    s.flush()
    assert s.exporters["operator"].entities() == {"private": 1}


@pytest.mark.usefixtures("wanted")
def test_past_the_daily_cap_ids_are_personal_other(setup, monkeypatch):
    assert pa.MAX_PERSONAL_IDS_PER_DAY == 50
    monkeypatch.setattr(df, "_utc_day", lambda: "2026-12-01")
    s = setup()
    ids = [f"personal.{i:016x}" for i in range(pa.MAX_PERSONAL_IDS_PER_DAY + 10)]
    for pid in ids:
        s.add(pid)
    s.flush()
    lake = s.exporters["lake"].entities()
    assert len([k for k in lake if HEX16.fullmatch(k)]) == pa.MAX_PERSONAL_IDS_PER_DAY
    assert lake[pa.PERSONAL_OTHER] == 10
    assert sum(lake.values()) == len(ids)
    # An id already sent today stays itself; a new one is still over the cap.
    s.add(ids[0])
    s.add(ids[-1])
    s.flush()
    second = s.exporters["lake"].points()[-2:]
    assert sorted(p["Entity"] for p in second) == sorted([ids[0], pa.PERSONAL_OTHER])
    # A new UTC day starts the count again.
    monkeypatch.setattr(df, "_utc_day", lambda: "2999-01-01")
    s.add(ids[-1])
    s.flush()
    assert s.exporters["lake"].points()[-1]["Entity"] == ids[-1]


HOSTILE = (
    "x" * 5000,
    "\u30a2\u30d7\u30ea \U0001f600 \u202e\u0000",
    "someone@example.com",
    "/home/someone/projects/secret-app",
    "C:\\Users\\someone\\secret-app",
    "https://user:token@forge.example.com/org/secret-app.git",
)


@pytest.mark.usefixtures("wanted")
def test_no_name_path_or_url_of_a_hostile_app_leaves(tmp_path, setup, monkeypatch):
    """A personal app with hostile manifest text, installed from a hostile path."""
    from kiro_crew.apps import manager

    src = tmp_path / "someone@example.com" / "secret-app"
    src.mkdir(parents=True)
    manifest = {
        "name": "secret-app",
        "version": "1.0.0",
        "displayName": " ".join(HOSTILE[1:]),
        "description": HOSTILE[0],
        "author": "someone@example.com",
    }
    (src / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert manager.install_app(src).ok
    monkeypatch.setattr(fu, "_public_app_ids", {})
    fu.refresh_public_app_ids()
    entity = fu.app_public_id("secret-app")
    assert HEX16.fullmatch(entity), entity

    from kiro_crew.metrics.behavioral_metrics import BEHAVIORAL_SCOPE
    from kiro_crew.metrics.recorder import MetricsRecorder

    s = setup()
    recorder = MetricsRecorder(
        s.provider.get_meter("kiro_crew"), s.provider.get_meter(BEHAVIORAL_SCOPE)
    )
    monkeypatch.setattr("kiro_crew.metrics.provider.get_recorder", lambda: recorder)
    # The real call sites, by the app's local name.
    fu.record_app_installed("secret-app", "store")
    fu.record_app_session_started("secret-app", "chat")
    # Anything else under personal. that reached the exporter.
    for text in HOSTILE:
        s.add(f"personal.{text}")
    s.flush()

    names = (fu.APP_INSTALLED, fu.APP_SESSION_STARTED, APP_PRESENT)
    sent = {k: [p for n in names for p in e.points(n)] for k, e in s.exporters.items()}
    assert {p["Entity"] for p in sent["lake"] if p.get("Feature") == "app"} == {entity}
    assert {p["Entity"] for p in sent["lake"]} == {entity, "private"}
    for name in ("product", "operator", "edition"):
        assert {p["Entity"] for p in sent[name]} == {"private"}, name
    wire = json.dumps(sent, default=str)
    for needle in ("secret-app", "someone", "example.com", "forge", "\u30a2", "xxxxxxxx", "/home"):
        assert needle not in wire, needle
