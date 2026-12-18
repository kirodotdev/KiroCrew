"""``connections_ui`` must survive load() -> masked GET -> frontend predicate.

The Connections gallery is held for a later release and is reachable only when
``connections_ui: true`` is set as a TOP-LEVEL key in the running instance's
``config.json``. The frontend reads that flag live off ``GET
/api/config/kirocrew`` (``website/src/hooks/useConnectionsUi.ts``:
``connectionsUiEnabled`` requires the value to be exactly ``true``), so the
whole feature turns on the key reaching the browser in that response body.

Nothing but a real, schema-known config value gets there. An unmodelled
top-level key is captured into ``KiroCrewConfig._extra_sections`` at load and
then dropped wholesale by ``_masked_config_dict`` — a deliberate guard, because
an edition-contributed section is absent from the schema and the sensitivity
walk cannot know which of its values are secrets. These tests pin the flag on
the modelled side of that line while keeping the guard itself intact: a
genuinely unknown key must still never reach the browser.
"""

from __future__ import annotations

import argparse
import json
from unittest.mock import MagicMock

import pytest

from kiro_crew import cli_config
from kiro_crew.config import loader as L
from kiro_crew.config import migration as M
from kiro_crew.config.loader import KiroCrewConfig

# The one spelling the frontend, the docs and existing user configs all use.
FLAG = "connections_ui"


def _point_loader_at(tmp_path, monkeypatch, data: dict) -> None:
    """Write *data* as the instance config and aim the loader at it."""
    cfgp = tmp_path / "config.json"
    cfgp.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(L, "config_path", lambda: cfgp)
    monkeypatch.setattr(L, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(L, "config_local_path", lambda: tmp_path / "config.local.json")


def _masked(cfg: KiroCrewConfig) -> dict:
    from kiro_crew.dashboard.handlers.core import _masked_config_dict

    return _masked_config_dict(cfg)


def _frontend_says_enabled(masked: dict) -> bool:
    """Mirror of ``connectionsUiEnabled`` — strict ``=== true``, nothing else."""
    return masked.get(FLAG) is True


def test_flag_set_true_reaches_the_masked_get(tmp_path, monkeypatch):
    """The launch blocker: ``true`` on disk must arrive in the browser's copy."""
    _point_loader_at(tmp_path, monkeypatch, {FLAG: True})
    cfg = KiroCrewConfig.load()

    assert cfg.connections_ui is True
    # Modelled, therefore NOT swept up as an unknown section...
    assert FLAG not in cfg._extra_sections
    # ...and therefore present in the browser-facing view.
    assert _frontend_says_enabled(_masked(cfg))


def test_flag_absent_defaults_the_gallery_on(tmp_path, monkeypatch):
    """Launch posture: a config that never mentions the flag ships the gallery.

    The N8 flip is only real if the BACKEND defaults the field on: the loader
    materializes ``connections_ui`` into every masked GET, so a frontend that
    tolerates an absent key still reads a confirmed ``false`` from a default-off
    backend and the launch never fires on a real install.
    """
    _point_loader_at(tmp_path, monkeypatch, {"agent": {"provider": "acp"}})
    masked = _masked(KiroCrewConfig.load())

    assert masked.get(FLAG) is True
    assert _frontend_says_enabled(masked)


def test_flag_set_false_leaves_the_gallery_off(tmp_path, monkeypatch):
    """The deliberate opt-out: ``false`` with the migration marker present, the
    state every install reaches after its first post-launch boot. Before the
    marker exists a ``false`` is honoured too unless a pre-launch build wrote it
    (pinned with the launch migration below)."""
    _point_loader_at(tmp_path, monkeypatch, {FLAG: False})
    (tmp_path / L.CONNECTIONS_UI_MIGRATION_MARKER).write_text("{}", encoding="utf-8")
    masked = _masked(KiroCrewConfig.load())

    assert masked.get(FLAG) is False
    assert not _frontend_says_enabled(masked)


def test_a_non_bool_value_falls_back_to_the_default(tmp_path, monkeypatch):
    """``"true"`` is not ``true``: an unparseable value falls back to the default.

    Pre-launch this pinned fail-CLOSED, because the flag revealed a
    held-for-release surface. Default-on inverts the safety direction: the flag
    is now an opt-OUT, and the only honest reading of a value Kiro Crew cannot
    parse is the same fallback every other ``_safe_bool`` field takes — the
    default — never a guess at operator intent. An explicit boolean ``false``
    remains the one way to hide the gallery (pinned separately below), and the
    frontend still receives a real boolean either way.
    """
    _point_loader_at(tmp_path, monkeypatch, {FLAG: "true"})
    cfg = KiroCrewConfig.load()

    assert cfg.connections_ui is True
    assert _frontend_says_enabled(_masked(cfg))


def test_flag_survives_a_config_write(tmp_path, monkeypatch):
    """load() -> save() must not destroy the operator's opt-in.

    A key the core does not model would be re-emitted from
    ``_extra_sections``; a key it models must be emitted from its own field.
    Either way the operator's ``true`` has to still be on disk afterwards, and
    still reach the browser on the next read.
    """
    _point_loader_at(tmp_path, monkeypatch, {FLAG: True, "timezone": "UTC"})
    KiroCrewConfig.load().save()

    written = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert written[FLAG] is True

    assert _frontend_says_enabled(_masked(KiroCrewConfig.load()))


def test_flag_is_schema_known_so_load_does_not_warn_about_it():
    """Registered in the schema, so validation stops calling it unrecognized.

    ``validation.validate_config`` derives its known top-level keys from
    ``SCHEMA_REGISTRY``, so an unmodelled flag makes every load of a
    Connections-enabled config log "unrecognized top-level keys:
    connections_ui" — the same missing-citizenship as the stripped GET.
    """
    from kiro_crew.config.schema import SCHEMA_REGISTRY

    top_level = {e.path for e in SCHEMA_REGISTRY if "." not in e.path}
    assert FLAG in top_level


def test_flag_set_in_the_local_overlay_also_reaches_the_browser(tmp_path, monkeypatch):
    """``config.local.json`` is the documented survives-upgrades place to set it.

    The overlay is deep-merged at load, so the flag has to work from there too —
    and ``save()`` must keep it overlay-owned rather than copying it into the
    base file.
    """
    cfgp = tmp_path / "config.json"
    cfgp.write_text(json.dumps({"agent": {"provider": "acp"}}), encoding="utf-8")
    localp = tmp_path / "config.local.json"
    localp.write_text(json.dumps({FLAG: True}), encoding="utf-8")
    monkeypatch.setattr(L, "config_path", lambda: cfgp)
    monkeypatch.setattr(L, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(L, "config_local_path", lambda: localp)

    cfg = KiroCrewConfig.load()
    assert _frontend_says_enabled(_masked(cfg))

    cfg.save()
    base = json.loads(cfgp.read_text(encoding="utf-8"))
    assert FLAG not in base  # overlay-owned, not leaked into config.json
    assert _frontend_says_enabled(_masked(KiroCrewConfig.load()))


def test_the_unknown_extras_guard_is_not_weakened(tmp_path, monkeypatch):
    """Making ONE key known must not open the browser view to unknown keys.

    The strip exists because an unmodelled value can be a secret and the
    schema-driven sensitivity walk cannot see it. That reasoning covers a
    top-level scalar exactly as much as a section, so both must still be gone
    from the masked response.
    """
    _point_loader_at(
        tmp_path,
        monkeypatch,
        {
            FLAG: True,
            "amazon": {"api_token": "SECRET-section-value"},
            "some_vendor_token": "SECRET-scalar-value",
        },
    )
    cfg = KiroCrewConfig.load()
    masked = _masked(cfg)

    assert _frontend_says_enabled(masked)
    assert "amazon" not in masked
    assert "some_vendor_token" not in masked
    body = json.dumps(masked)
    assert "SECRET-section-value" not in body
    assert "SECRET-scalar-value" not in body
    # The save() path still carries them — only the browser-facing view drops them.
    assert cfg.to_dict()["some_vendor_token"] == "SECRET-scalar-value"


@pytest.mark.asyncio
async def test_the_wire_response_carries_the_flag(tmp_path, monkeypatch):
    """End to end over HTTP, because the wire is what the hook actually reads.

    ``_masked_config_dict`` is one step of the GET; this drives the real route
    so the assertion covers the whole path the frontend depends on.
    """
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.handlers import core as core_mod

    _point_loader_at(tmp_path, monkeypatch, {FLAG: True})

    app = web.Application()
    app.router.add_route("*", "/api/config/kirocrew", core_mod.api_kirocrew_config)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/api/config/kirocrew")
        assert resp.status == 200
        assert _frontend_says_enabled(await resp.json())


# The launch migration: pre-launch builds (0.6.x) materialized ``connections_ui:
# false`` into every config they saved (the key was the opt-in gate then, so a
# stored false was the default's noise, never a choice). Post-launch that same
# byte pattern is the deliberate opt-out. The migration strips exactly the noise,
# once: on the first load that finds no marker file, a stored ``false`` whose
# writer stamp (``meta.lastTouchedVersion``) names 0.6.x or older is removed (the
# launch default then applies) and the marker is recorded; every later load
# honours ``false`` as the opt-out it now is. ``true`` — the only deliberate
# pre-launch act — is never touched, and neither is a ``false`` that a later
# build or a person wrote before the first load (a fresh home).

#: The writer stamp of a config.json a pre-launch build saved.
_PRE_LAUNCH_META = {
    "meta": {"lastTouchedVersion": "0.6.0", "lastTouchedAt": "2026-09-01T00:00:00+00:00"}
}


def _marker_path(tmp_path):
    return tmp_path / L.CONNECTIONS_UI_MIGRATION_MARKER


def _on_disk(tmp_path) -> dict:
    return json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))


def _stripped_stale_false(tmp_path) -> bool:
    return json.loads(_marker_path(tmp_path).read_text(encoding="utf-8"))["stripped_stale_false"]


def test_materialized_false_is_stripped_once_and_the_gallery_turns_on(tmp_path, monkeypatch):
    """The upgrade trap: pre-launch noise must not read as an opt-out."""
    _point_loader_at(tmp_path, monkeypatch, {**_PRE_LAUNCH_META, FLAG: False, "auto_update": True})
    cfg = KiroCrewConfig.load()

    assert cfg.connections_ui is True, "stale materialized false still wins the load"
    on_disk = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert FLAG not in on_disk, "the stale key must be stripped from the document"
    assert on_disk.get("auto_update") is True, "the delta must not touch other keys"
    assert _marker_path(tmp_path).exists(), "the one-shot boundary must be recorded"


def test_false_after_the_marker_is_a_deliberate_opt_out(tmp_path, monkeypatch):
    """Post-migration, explicit false is the honoured opt-out — forever."""
    _point_loader_at(tmp_path, monkeypatch, {FLAG: False})
    _marker_path(tmp_path).write_text("{}", encoding="utf-8")
    cfg = KiroCrewConfig.load()

    assert cfg.connections_ui is False
    on_disk = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert on_disk.get(FLAG) is False, "a marked config is never rewritten"


def test_true_is_never_touched_and_still_records_the_marker(tmp_path, monkeypatch):
    """Pre-launch true was the one deliberate act; it survives, marker lands."""
    _point_loader_at(tmp_path, monkeypatch, {FLAG: True})
    cfg = KiroCrewConfig.load()

    assert cfg.connections_ui is True
    on_disk = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert on_disk.get(FLAG) is True
    assert _marker_path(tmp_path).exists()


def test_absent_key_records_the_marker_without_touching_the_flag(tmp_path, monkeypatch):
    """Nothing to migrate: no flag key materializes, only the marker is written."""
    _point_loader_at(tmp_path, monkeypatch, {"auto_update": True})
    cfg = KiroCrewConfig.load()

    assert cfg.connections_ui is True
    # Other one-shot migrations (agents seeding) may rewrite the document; the
    # contract HERE is only that the flag key is not invented on disk.
    on_disk = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert FLAG not in on_disk
    assert _marker_path(tmp_path).exists()


def test_second_load_after_migration_is_a_no_op(tmp_path, monkeypatch):
    """Idempotency: the marker makes the migration one-shot."""
    _point_loader_at(tmp_path, monkeypatch, {**_PRE_LAUNCH_META, FLAG: False})
    KiroCrewConfig.load()
    migrated = (tmp_path / "config.json").read_text(encoding="utf-8")
    marker_stat = _marker_path(tmp_path).stat().st_mtime_ns

    cfg = KiroCrewConfig.load()
    assert cfg.connections_ui is True
    assert (tmp_path / "config.json").read_text(encoding="utf-8") == migrated
    assert _marker_path(tmp_path).stat().st_mtime_ns == marker_stat


def test_a_deferred_strip_defers_the_marker_too(tmp_path, monkeypatch):
    """Lock contention: ``_persist_config_migration`` swallows a contended lock
    and returns False — the strip is deferred to the next load. The marker MUST
    defer with it: marker-without-strip freezes the stale ``false`` as a
    deliberate opt-out forever (the next load sees marker present and honours
    it). Pins that the marker write is gated on the persist outcome."""
    _point_loader_at(tmp_path, monkeypatch, {**_PRE_LAUNCH_META, FLAG: False})
    calls: list[frozenset] = []

    def contended(path, pending, **kwargs):
        calls.append(pending)
        return False  # what a BlockingIOError-swallowing persist returns

    monkeypatch.setattr(L, "_persist_config_migration", contended)
    cfg = KiroCrewConfig.load()

    # This boot still serves the launch default in memory...
    assert cfg.connections_ui is True
    # ...but on disk NOTHING moved: false still present, marker absent,
    # so the next (uncontended) load retries the whole migration.
    on_disk = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert on_disk.get(FLAG) is False
    assert not _marker_path(tmp_path).exists()
    assert any(L.MIGRATE_CONNECTIONS_UI in p for p in calls)


# ``config.local.json`` is user-owned and never migrated: the noise only ever
# landed in ``config.json``, so the strip is owed only for a ``false`` the base
# file itself stores, and a ``false`` the overlay pins is the operator's choice,
# served on every load, before the marker exists as after it.

#: A current base (a crew and a template pin), so no other migration is due.
_CURRENT_BASE = {
    "agents": {"a": {"kiro_agent": "kirocrew", "workspace": "default"}},
    "default_agent": "a",
    "agent": {"default_agent": "kirocrew"},
}


def _with_overlay(tmp_path, monkeypatch, base: dict, overlay: dict, persist=None) -> list:
    """Write both files, aim the loader at them, and record each write-back's pending set.

    *persist* stands in for the write-back; the real one runs when it is ``None``.
    """
    _point_loader_at(tmp_path, monkeypatch, base)
    (tmp_path / "config.local.json").write_text(json.dumps(overlay), encoding="utf-8")
    write = persist or L._persist_config_migration
    attempts: list[frozenset] = []

    def recording(path, pending, **kwargs):
        attempts.append(frozenset(pending))
        return write(path, pending, **kwargs)

    monkeypatch.setattr(L, "_persist_config_migration", recording)
    return attempts


def test_a_false_pinned_in_the_overlay_hides_the_gallery_and_settles(tmp_path, monkeypatch):
    attempts = _with_overlay(tmp_path, monkeypatch, _CURRENT_BASE, {FLAG: False})

    served = [KiroCrewConfig.load().connections_ui for _ in range(3)]

    assert served == [False, False, False], "the overlay's false must hide the gallery"
    assert attempts == [], "config.json stores no connections_ui, so no strip is owed"
    on_disk = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert on_disk == _CURRENT_BASE
    assert _marker_path(tmp_path).exists(), "the one-shot boundary must be recorded"


def test_an_overlay_false_wins_while_the_base_noise_is_stripped(tmp_path, monkeypatch):
    base = {**_CURRENT_BASE, **_PRE_LAUNCH_META, FLAG: False}
    attempts = _with_overlay(tmp_path, monkeypatch, base, {FLAG: False})

    served = [KiroCrewConfig.load().connections_ui for _ in range(3)]

    assert served == [False, False, False], "the overlay's false wins on every load"
    assert [L.MIGRATE_CONNECTIONS_UI in p for p in attempts] == [True]
    on_disk = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert FLAG not in on_disk, "the base's materialized false is still stripped once"
    assert _marker_path(tmp_path).exists()


def test_a_cached_load_before_the_marker_still_serves_the_overlay_false(tmp_path, monkeypatch):
    """A deferred write-back records no marker, so the next loads are cache hits before
    the marker, and they decide from the overlay keys the first load's read recorded."""
    attempts = _with_overlay(
        tmp_path,
        monkeypatch,
        {"auto_update": True},  # no crew yet, so a write-back is due on every load
        {FLAG: False},
        persist=lambda path, pending, **kwargs: False,  # a contended lock
    )
    real_read = L.read_config_document
    disk_reads: list[bool] = []

    def recording_read():
        doc = real_read()
        disk_reads.append(doc.disk_read)
        return doc

    monkeypatch.setattr(L, "read_config_document", recording_read)

    served = [KiroCrewConfig.load().connections_ui for _ in range(3)]

    assert disk_reads == [True, False, False], "loads 2 and 3 must be cache hits"
    assert served == [False, False, False]
    assert len(attempts) == 3
    assert not any(L.MIGRATE_CONNECTIONS_UI in p for p in attempts)
    assert not _marker_path(tmp_path).exists()


def test_an_overlay_written_after_the_read_leaves_the_base_noise_to_strip(tmp_path, monkeypatch):
    """The overlay's keys and the base copy come from the same read, so an overlay that
    appears after it does not stop this load from stripping config.json's pre-launch
    false before the marker lands."""
    _point_loader_at(tmp_path, monkeypatch, {**_CURRENT_BASE, **_PRE_LAUNCH_META, FLAG: False})
    real_read = L.read_config_document

    def read_then_pin():
        doc = real_read()
        overlay = tmp_path / "config.local.json"
        overlay.write_text(json.dumps({FLAG: False}), encoding="utf-8")
        return doc

    monkeypatch.setattr(L, "read_config_document", read_then_pin)

    KiroCrewConfig.load()

    on_disk = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert FLAG not in on_disk, "the pre-launch false must not outlive the marker"
    assert _marker_path(tmp_path).exists()
    assert KiroCrewConfig.load().connections_ui is False, "then the overlay's pin is served"


# The boundary is the writer stamp, not the marker alone: before the marker exists, a
# ``false`` is stripped only where a pre-launch build wrote it.


def _config_set(tmp_path, monkeypatch, key: str, value: str) -> None:
    """``kirocrew config set KEY VALUE`` on the data home *tmp_path* (and nothing else)."""
    monkeypatch.setattr(L, "config_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(L, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(L, "config_local_path", lambda: tmp_path / "config.local.json")
    monkeypatch.setattr(cli_config, "config_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(cli_config, "config_local_path", lambda: tmp_path / "config.local.json")
    monkeypatch.setattr(cli_config, "sel", MagicMock())
    args = argparse.Namespace(config_action="set", key=key, value=value, file=None, local=False)
    cli_config._config_cmd(args)


def test_a_false_set_on_a_fresh_home_survives_every_load(tmp_path, monkeypatch):
    """The documented opt-out, run before the first load: the person's ``false`` stays."""
    _config_set(tmp_path, monkeypatch, FLAG, "false")
    assert _on_disk(tmp_path)[FLAG] is False

    served = []
    for _ in range(2):
        L._invalidate_config_cache()
        served.append(KiroCrewConfig.load().connections_ui)

    assert served == [False, False]
    assert _on_disk(tmp_path)[FLAG] is False, "config.json must keep the person's false"
    assert _stripped_stale_false(tmp_path) is False


@pytest.mark.parametrize(
    "meta",
    [
        {},
        {"meta": {"lastTouchedVersion": "0.7.0-insider.1"}},
        {"meta": {"lastTouchedVersion": "0.17.0"}},
        {"meta": {"lastTouchedVersion": "banana"}},
        {"meta": {"lastTouchedVersion": 6}},
        {"meta": "0.6.0"},
    ],
    ids=["unstamped", "0.7.0-insider.1", "0.17.0", "unparsable", "not-a-string", "not-an-object"],
)
def test_a_false_no_pre_launch_build_wrote_is_kept(tmp_path, monkeypatch, meta):
    """A hand-written file, and one a launch build wrote, were never pre-launch noise."""
    _point_loader_at(tmp_path, monkeypatch, {**_CURRENT_BASE, **meta, FLAG: False})

    assert KiroCrewConfig.load().connections_ui is False
    assert _on_disk(tmp_path)[FLAG] is False
    assert _stripped_stale_false(tmp_path) is False
    L._invalidate_config_cache()
    assert KiroCrewConfig.load().connections_ui is False


@pytest.mark.parametrize("stamp", ["0.5.0", "0.6.0", "0.6.0-insider.3", "0.6.0rc1"])
def test_every_pre_launch_stamp_still_strips_its_false(tmp_path, monkeypatch, stamp):
    _point_loader_at(
        tmp_path, monkeypatch, {**_CURRENT_BASE, "meta": {"lastTouchedVersion": stamp}, FLAG: False}
    )

    assert KiroCrewConfig.load().connections_ui is True
    assert FLAG not in _on_disk(tmp_path)
    assert _stripped_stale_false(tmp_path) is True


def test_a_false_written_between_the_read_and_the_write_back_is_kept(tmp_path, monkeypatch):
    """The strip a load decided is re-checked inside the write lock, where the fresh
    stamp of a write since the read (``config set``) shows the false is a choice."""
    _point_loader_at(tmp_path, monkeypatch, {**_CURRENT_BASE, **_PRE_LAUNCH_META, FLAG: False})
    real_read = L.read_config_document
    written = {**_CURRENT_BASE, "meta": {"lastTouchedVersion": L.__version__}, FLAG: False}

    def read_then_write():
        doc = real_read()
        (tmp_path / "config.json").write_text(json.dumps(written), encoding="utf-8")
        return doc

    monkeypatch.setattr(L, "read_config_document", read_then_write)
    KiroCrewConfig.load()
    monkeypatch.setattr(L, "read_config_document", real_read)

    assert _on_disk(tmp_path) == written
    assert KiroCrewConfig.load().connections_ui is False


@pytest.mark.parametrize("first_load", ["degraded", "contended"])
def test_the_gateway_restamp_keeps_the_proof_until_a_clean_load(tmp_path, monkeypatch, first_load):
    """A first load that wrote nothing leaves the strip due, and its proof is the stamp:
    ``refresh_config_meta_stamp`` (once per gateway start) must not replace it."""
    _point_loader_at(tmp_path, monkeypatch, {**_CURRENT_BASE, **_PRE_LAUNCH_META, FLAG: False})
    real_persist = L._persist_config_migration
    contended = [first_load == "contended"]

    def persist(path, pending, **kwargs):
        return False if contended[0] else real_persist(path, pending, **kwargs)

    monkeypatch.setattr(L, "_persist_config_migration", persist)
    if first_load == "degraded":
        (tmp_path / "config.local.json").write_text("{not json", encoding="utf-8")
    L._invalidate_config_cache()

    assert KiroCrewConfig.load().connections_ui is True
    assert not _marker_path(tmp_path).exists()
    assert L.refresh_config_meta_stamp() is False, "the old stamp is the pending strip's proof"
    assert _on_disk(tmp_path)["meta"]["lastTouchedVersion"] == "0.6.0"
    assert _on_disk(tmp_path)[FLAG] is False

    (tmp_path / "config.local.json").unlink(missing_ok=True)
    contended[0] = False
    L.reset_degraded_observations()  # what the restart does
    L._invalidate_config_cache()
    assert KiroCrewConfig.load().connections_ui is True
    assert FLAG not in _on_disk(tmp_path)
    assert _stripped_stale_false(tmp_path) is True


@pytest.mark.parametrize(
    ("document", "marked"),
    [
        ({**_PRE_LAUNCH_META, FLAG: False}, True),
        ({**_PRE_LAUNCH_META, FLAG: True}, False),
        ({**_PRE_LAUNCH_META}, False),
        ({"meta": {"lastTouchedVersion": "0.7.0-insider.1"}, FLAG: False}, False),
        ({FLAG: False}, False),
    ],
    ids=["marked", "true", "absent", "launch-stamp", "unstamped"],
)
def test_the_gateway_restamp_runs_outside_the_pre_launch_cohort(
    tmp_path, monkeypatch, document, marked
):
    _point_loader_at(tmp_path, monkeypatch, {**_CURRENT_BASE, **document})
    if marked:
        _marker_path(tmp_path).write_text("{}", encoding="utf-8")

    assert L.refresh_config_meta_stamp() is True
    assert _on_disk(tmp_path)["meta"]["lastTouchedVersion"] == L.__version__


@pytest.mark.parametrize(
    ("meta", "stripped"),
    [({"lastTouchedVersion": "0.6.0"}, True), ({"lastTouchedVersion": L.__version__}, False)],
    ids=["pre-launch-stamp", "this-build"],
)
def test_the_strip_re_checks_the_stamp_inside_the_lock(meta, stripped):
    """``config set`` and a settings save since the load's read re-stamp the file, so a
    ``false`` they wrote is the person's and the pending strip leaves it."""
    doc = {"meta": meta, FLAG: False}

    changed = M.apply_document_migrations(
        doc,
        frozenset({M.MIGRATE_CONNECTIONS_UI}),
        overlay_kiro_agent=None,
        default_kiro_agent="kirocrew",
        record_adoptions=lambda record: None,
    )

    assert changed is stripped
    assert (FLAG in doc) is not stripped
