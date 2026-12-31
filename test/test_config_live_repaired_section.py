"""A section repaired after a malformed value applies on the read that repairs it.

The loader keeps every section it has seen malformed in ``degraded_sections`` for the
life of the process, so its gates stay closed. The live appliers and the point-of-use
reads decide on what the snapshot holds (``degraded_now``): while the file holds the
bad value the snapshot keeps the section in force, or what loaded of it when the read
dropped only a part, and the read that repairs it applies, a revocation included. Each case breaks a section on disk through the real
loader and watcher, then repairs it.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from _hot_reload_helpers import write_config as _write
from aiohttp import web
from config_live_helpers import cfg_file_fixture  # noqa: F401 -- fixture used by name

from kiro_crew import approval_mode_live as aml
from kiro_crew.config import live
from kiro_crew.config.live import ConfigChange
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.resolution import DEGRADED_TAILSCALE, degraded_now
from kiro_crew.dashboard import tailnet, tailnet_live
from kiro_crew.dashboard.server import _resolve_tailnet_trust
from kiro_crew.dashboard.tailnet import TailnetTrust
from kiro_crew.safety_override import reset_singleton, safety_override

_YOU = "you@example.com"
_OTHER = "other@example.com"


@pytest.fixture(autouse=True)
def _fresh_override():
    reset_singleton()
    yield
    reset_singleton()


def _tailscale(*logins: str) -> dict:
    return {
        "dashboard": {
            "tailscale": {"enabled": True, "trust_identity": True, "allowed_logins": list(logins)}
        }
    }


@pytest.mark.asyncio
async def test_a_login_removed_with_a_blank_entry_is_refused_at_once_and_the_repair_applies(
    cfg_file: Path,
) -> None:
    _write(cfg_file, _tailscale(_YOU, _OTHER))
    w = live.ConfigWatch()
    w.prime(KiroCrewConfig.load())
    holder = tailnet_live.TailnetTrustHolder(
        TailnetTrust(trust_identity=True, allowed_logins=(_YOU, _OTHER))
    )
    w.subscribe(
        "dashboard.tailscale",
        callback=lambda change: tailnet_live.apply_change(
            {}, holder, _resolve_tailnet_trust, change
        ),
        name="tailnet",
    )

    with patch.object(tailnet, "is_governance_pinned_off", return_value=False):
        _write(cfg_file, _tailscale(_YOU, ""))
        await w.refresh_now()
        assert DEGRADED_TAILSCALE in degraded_now(KiroCrewConfig.load())
        broken = w.snapshot()
        assert broken is not None and DEGRADED_TAILSCALE in degraded_now(broken)
        assert broken.dashboard.tailscale.allowed_logins == [_YOU], "what loaded is live"
        trust = holder.current()
        assert trust.allowed_logins == (_YOU,) and trust.identity_unknown
        assert trust.enforces_identity, "a login the list does not name is refused at once"

        _write(cfg_file, _tailscale(_YOU))
        await w.refresh_now()

    repaired = w.snapshot()
    assert repaired is not None and DEGRADED_TAILSCALE in repaired.degraded_sections
    assert holder.current().allowed_logins == (_YOU,)
    assert not holder.current().identity_unknown, "the repair applies"
    assert not w._stale


@pytest.mark.asyncio
async def test_a_dashboard_section_repaired_after_null_rebuilds_the_tailnet_trust(
    cfg_file: Path,
) -> None:
    _write(cfg_file, {"dashboard": None})
    boot = KiroCrewConfig.load()
    assert "dashboard" in degraded_now(boot)
    w = live.ConfigWatch()
    w.prime(boot)
    with patch.object(tailnet, "is_governance_pinned_off", return_value=False):
        holder = tailnet_live.TailnetTrustHolder(
            await _resolve_tailnet_trust(boot, sections=degraded_now(boot))
        )
        assert holder.current().identity_unknown, "the start could not read the allowlist"
        w.subscribe(
            "dashboard.tailscale",
            callback=lambda change: tailnet_live.apply_change(
                {}, holder, _resolve_tailnet_trust, change
            ),
            name="tailnet",
        )

        # The repair names no login and turns identity trust off: the trust paths
        # hold their defaults before and after, yet the trust must be rebuilt.
        _write(cfg_file, {"dashboard": {"tailscale": {"enabled": True, "trust_identity": False}}})
        await w.refresh_now()

    assert not holder.current().identity_unknown, "the repair applies"
    assert not holder.current().enforces_identity
    assert not w._stale


@pytest.mark.asyncio
async def test_a_tailnet_list_repaired_from_a_non_list_to_empty_empties_the_shared_crew_seed(
    cfg_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both reads hold an empty list, yet the repair is a change and the seed is written."""
    from kiro_crew.dashboard import tailnet_live_allowlist
    from kiro_crew.shared_crew import access_set

    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    tailnet_live_allowlist.reset_for_tests()
    access_set.reset_for_tests()
    try:
        access_set.install(("peer@example.com", "tag:ci"))
        _write(cfg_file, {"dashboard": {"tailscale": {"enabled": True, "allowed_logins": "x"}}})
        boot = KiroCrewConfig.load()
        assert boot.dashboard.tailscale.allowed_logins == []
        w = live.ConfigWatch()
        w.prime(boot)
        with patch.object(tailnet, "is_governance_pinned_off", return_value=False):
            holder = tailnet_live.TailnetTrustHolder(
                await _resolve_tailnet_trust(boot, sections=degraded_now(boot))
            )
            w.subscribe(
                "dashboard.tailscale",
                callback=lambda change: tailnet_live.apply_change(
                    {}, holder, _resolve_tailnet_trust, change
                ),
                name="tailnet",
            )
            _write(cfg_file, {"dashboard": {"tailscale": {"enabled": True, "allowed_logins": []}}})
            await w.refresh_now()

        assert access_set.view()["seeded"] == [], "the repaired list is written"
        assert not tailnet.login_allowed("peer@example.com", ())
        assert tailnet_live_allowlist.snapshot().tags == frozenset()
    finally:
        tailnet_live_allowlist.reset_for_tests()
        access_set.reset_for_tests()


def _tailnet_watch(
    boot: KiroCrewConfig, holder: tailnet_live.TailnetTrustHolder
) -> live.ConfigWatch:
    w = live.ConfigWatch()
    w.prime(boot)
    w.subscribe(
        "dashboard.tailscale",
        callback=lambda change: tailnet_live.apply_change(
            {}, holder, _resolve_tailnet_trust, change
        ),
        name="tailnet",
    )
    return w


@pytest.mark.asyncio
async def test_a_config_file_missing_for_one_poll_keeps_the_tailnet_trust_and_the_seed(
    cfg_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Delete the file, poll, put it back: the login check and the stored seed hold."""
    from kiro_crew.dashboard import tailnet_live_allowlist
    from kiro_crew.shared_crew import access_set

    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    tailnet_live_allowlist.reset_for_tests()
    access_set.reset_for_tests()
    doc = _tailscale("me@example.com", "bob@example.com")
    try:
        _write(cfg_file, doc)
        boot = KiroCrewConfig.load()
        access_set.install(("me@example.com", "bob@example.com"))
        with patch.object(tailnet, "is_governance_pinned_off", return_value=False):
            holder = tailnet_live.TailnetTrustHolder(
                await _resolve_tailnet_trust(boot, sections=degraded_now(boot))
            )
            assert holder.current().enforces_identity
            w = _tailnet_watch(boot, holder)
            cfg_file.unlink()
            await w.refresh_now()
            assert holder.current().enforces_identity, "the login check stays on"
            assert sorted(access_set.view()["seeded"]) == ["bob@example.com", "me@example.com"]
            _write(cfg_file, doc)
            await w.refresh_now()
        assert holder.current().enforces_identity
        assert tailnet.login_allowed("bob@example.com", ()), "the seed admits as before"
    finally:
        tailnet_live_allowlist.reset_for_tests()
        access_set.reset_for_tests()


@pytest.mark.parametrize(
    "logins",
    [["me@example.com", "bob@example.com", ""], "bob@example.com"],
    ids=["blank", "string"],
)
def test_a_tailnet_list_read_in_part_is_recorded_as_unknown_for_shared_crew(
    cfg_file: Path, monkeypatch: pytest.MonkeyPatch, logins: object
) -> None:
    """Shared Crew must not take the Crew for a personal one while the list is not known."""
    from kiro_crew.shared_crew import access

    for name in ("_tailnet_answer", "_forwarded_attribution", "_forwarded_inputs"):
        monkeypatch.setattr(access, name, getattr(access, name))
    monkeypatch.setattr(access, "_identity_config_unreadable", False)
    access.note_tailnet(enabled=False, host="", identity_trust=True)
    tailscale = {"enabled": False, "trust_identity": True, "allowed_logins": logins}
    _write(cfg_file, {"dashboard": {"tailscale": tailscale}})
    part = KiroCrewConfig.load()
    assert DEGRADED_TAILSCALE in degraded_now(part)
    trust = TailnetTrust(trust_identity=True, allowed_logins=("me@example.com",))
    tailnet_live._renote_shared_crew({}, cfg=part, trust=trust)
    assert access.tailnet_identity_config_unreadable()

    _write(
        cfg_file, {"dashboard": {"tailscale": {**tailscale, "allowed_logins": ["me@example.com"]}}}
    )
    tailnet_live._renote_shared_crew({}, cfg=KiroCrewConfig.load(), trust=trust)
    assert not access.tailnet_identity_config_unreadable(), "the repair records the list as read"


@pytest.mark.asyncio
async def test_a_start_on_a_torn_file_rebuilds_the_tailnet_trust_on_the_repair(
    cfg_file: Path,
) -> None:
    cfg_file.write_text("{not json", encoding="utf-8")
    boot = KiroCrewConfig.load()
    with patch.object(tailnet, "is_governance_pinned_off", return_value=False):
        # The start resolves with no *sections* and installs, as both entrypoints do.
        trust = await _resolve_tailnet_trust(boot)
        assert trust.identity_unknown, "the torn start refuses every forwarded peer"
        holder = tailnet_live.install(web.Application(), trust, resolve=_resolve_tailnet_trust)
        w = live.watch()
        w.prime(boot)
        await w.refresh_now()
        assert holder.current().identity_unknown, "still torn: the trust holds"
        # The repair holds the tailnet defaults the torn start loaded: no value changes.
        _write(cfg_file, {"agent": {"max_subagents": 3}})
        await w.refresh_now()
    assert not holder.current().identity_unknown, "the repair rebuilds the trust"


_ME, _BOB = "me@example.com", "bob@example.com"
# The overlay takes bob out of the list config.json gives.
_NARROW = {"dashboard": {"tailscale": {"allowed_logins": [_ME]}}}


def _files(cfg_file: Path) -> dict[str, Path]:
    from kiro_crew.config import loader

    return {"config.json": cfg_file, "config.local.json": loader.config_local_path()}


async def _start(boot: KiroCrewConfig) -> tuple[tailnet_live.TailnetTrustHolder, live.ConfigWatch]:
    """Resolve, install and prime the process watcher, as both entrypoints do."""
    trust = await _resolve_tailnet_trust(boot)
    holder = tailnet_live.install(web.Application(), trust, resolve=_resolve_tailnet_trust)
    w = live.watch()
    w.prime(boot)
    return holder, w


@pytest.mark.asyncio
@pytest.mark.parametrize("torn", ["config.json", "config.local.json"])
async def test_a_start_with_one_torn_file_refuses_until_it_parses(
    cfg_file: Path, torn: str
) -> None:
    files = _files(cfg_file)
    good = {"config.json": _tailscale(_ME, _BOB), "config.local.json": _NARROW}
    for name, path in files.items():
        if name == torn:
            path.write_text("{not json", encoding="utf-8")
        else:
            _write(path, good[name])
    boot = KiroCrewConfig.load()
    with patch.object(tailnet, "is_governance_pinned_off", return_value=False):
        holder, w = await _start(boot)
        assert holder.current().identity_unknown, "the start refuses every forwarded peer"
        await w.refresh_now()
        assert holder.current().identity_unknown, "a file is still torn: the trust holds"
        _write(files[torn], good[torn])
        await w.refresh_now()
    trust = holder.current()
    assert not trust.identity_unknown and trust.allowed_logins == (_ME,), "bob stays out"


@pytest.mark.asyncio
@pytest.mark.parametrize("torn", ["config.json", "config.local.json"])
async def test_a_file_torn_while_running_keeps_the_trust_in_force(
    cfg_file: Path, torn: str
) -> None:
    files = _files(cfg_file)
    good = {"config.json": _tailscale(_ME, _BOB), "config.local.json": _NARROW}
    for name, path in files.items():
        _write(path, good[name])
    boot = KiroCrewConfig.load()
    with patch.object(tailnet, "is_governance_pinned_off", return_value=False):
        holder, w = await _start(boot)
        assert holder.current().allowed_logins == (_ME,)
        files[torn].write_text("{not json", encoding="utf-8")
        await w.refresh_now()
        assert holder.current().allowed_logins == (_ME,), "bob stays out while a file is torn"
        _write(files[torn], good[torn])
        await w.refresh_now()
    assert holder.current().allowed_logins == (_ME,)


@pytest.mark.asyncio
async def test_with_only_the_overlay_a_login_taken_out_applies_at_once(cfg_file: Path) -> None:
    files = _files(cfg_file)
    files["config.json"].unlink()
    _write(files["config.local.json"], _tailscale(_ME, _BOB))
    boot = KiroCrewConfig.load()
    with patch.object(tailnet, "is_governance_pinned_off", return_value=False):
        holder, w = await _start(boot)
        assert holder.current().allowed_logins == (_ME, _BOB)
        _write(files["config.local.json"], _tailscale(_ME))
        await w.refresh_now()
    assert holder.current().allowed_logins == (_ME,), "no file is missing: the change applies"


@pytest.mark.asyncio
async def test_a_config_file_away_for_the_load_and_back_at_the_check_changes_nothing(
    cfg_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read taken while the file was away holds defaults even though the file is back."""
    from kiro_crew.config.live import ConfigDeferred
    from kiro_crew.shared_crew import access_set

    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    access_set.reset_for_tests()
    doc = _tailscale(_ME, _BOB)
    try:
        _write(cfg_file, doc)
        boot = KiroCrewConfig.load()
        access_set.install((_ME, _BOB))
        with patch.object(tailnet, "is_governance_pinned_off", return_value=False):
            holder = tailnet_live.TailnetTrustHolder(await _resolve_tailnet_trust(boot))
            cfg_file.unlink()
            away = KiroCrewConfig.load()
            _write(cfg_file, doc)
            change = ConfigChange(boot, away, frozenset({"dashboard.tailscale.allowed_logins"}))
            with pytest.raises(ConfigDeferred):
                await tailnet_live.apply_change({}, holder, _resolve_tailnet_trust, change)
        assert holder.current().allowed_logins == (_ME, _BOB), "the login check holds"
        assert sorted(access_set.view()["seeded"]) == [_BOB, _ME], "the stored seed holds"
    finally:
        access_set.reset_for_tests()


@pytest.mark.asyncio
async def test_a_missing_file_is_logged_once_while_tailnet_changes_wait(
    cfg_file: Path, caplog: pytest.LogCaptureFixture
) -> None:
    files = _files(cfg_file)
    _write(files["config.json"], _tailscale(_ME, _BOB))
    _write(files["config.local.json"], _NARROW)
    boot = KiroCrewConfig.load()
    with patch.object(tailnet, "is_governance_pinned_off", return_value=False):
        holder, w = await _start(boot)
        files["config.local.json"].unlink()
        with caplog.at_level("WARNING", logger=tailnet_live.__name__):
            for _ in range(3):
                await w.refresh_now()
        assert holder.current().allowed_logins == (_ME,), "bob stays out while it is away"
    lines = [
        r.getMessage()
        for r in caplog.records
        if r.name == tailnet_live.__name__ and "is missing" in r.getMessage()
    ]
    assert len(lines) == 1, lines
    assert str(files["config.local.json"]) in lines[0] and "a restart takes" in lines[0]


@pytest.mark.asyncio
async def test_an_agent_section_repaired_after_a_non_object_applies_its_mode_and_grant(
    cfg_file: Path,
) -> None:
    _write(
        cfg_file, {"agent": {"approval_mode": "interactive", "dangerously_skip_permissions": True}}
    )
    boot = KiroCrewConfig.load()
    w = live.watch()
    w.prime(boot)
    sub = aml.follow_declared_grant()
    callback = sub.callback()
    assert callback is not None
    with patch("kiro_crew.safety_override.sel"):
        # The grant the boot arms from the same file.
        await callback(
            ConfigChange(old=None, new=boot, changed=frozenset({aml.DECLARED_GRANT_PATH}))
        )
        assert safety_override().is_declared

        _write(cfg_file, {"agent": "not an object"})
        await w.refresh_now()
        assert aml.live_agent(boot).approval_mode == "interactive", "kept while the file is bad"
        assert live.section_in_force("agent", boot.agent).approval_mode == "interactive"
        assert safety_override().is_declared

        _write(cfg_file, {"agent": {"approval_mode": "auto"}})
        await w.refresh_now()

        snap = live.snapshot()
        assert snap is not None and "agent" in snap.degraded_sections
        assert aml.live_agent(boot).approval_mode == "auto"
        assert live.section_in_force("agent", boot.agent).approval_mode == "auto"
        assert not safety_override().is_declared, "the repaired section withdraws the grant"
    assert not w._stale


def test_a_config_built_without_a_read_answers_with_its_degraded_sections() -> None:
    built = KiroCrewConfig(_degraded_sections=frozenset({"agent"}))
    assert built._read_degraded_sections is None
    assert degraded_now(built) == frozenset({"agent"})
    read = KiroCrewConfig(
        _degraded_sections=frozenset({"agent", "dashboard"}),
        _read_degraded_sections=frozenset({"dashboard"}),
    )
    assert degraded_now(read) == frozenset({"dashboard"})
