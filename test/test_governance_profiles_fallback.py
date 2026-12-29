"""Phase 5 — the policy's declared loosened ``fallback`` profile.

Covers: the top-level ``fallback`` key parsed into the ceiling, an unusable
profile FILE resolved to that fallback instead of deny-all, deny-all kept when
none is declared, the fallback picked up once governance composes, and a
substitute's refusal naming the unusable file rather than an allow-list miss.
"""

from __future__ import annotations

import json
import logging

import pytest

from kiro_crew.platform import governance_profiles as gp
from kiro_crew.platform.governance import resolve


@pytest.fixture
def profiles_dir(tmp_path, monkeypatch):
    d = tmp_path / "profiles"
    d.mkdir()
    monkeypatch.setattr(gp, "_PROFILES_DIR", d)
    gp.reset_store()
    yield d
    gp.reset_store()


def _write(d, name, body):
    (d / f"{name}.json").write_text(json.dumps(body))


# ── Configurable loosened fallback (policy top-level ``fallback``): when a
#    profile FILE is unusable, an enterprise ceiling may substitute a looser
#    profile than deny-all — e.g. deny only channels + apps, leave the basic
#    operational planes (subagent/cron/heartbeat, tools, commands, fs, network) to
#    the ceiling. Default (no ``fallback`` declared) stays deny-all. ──


def test_policy_fallback_key_parses_into_ceiling():
    from kiro_crew.platform.context import PlatformCompositionError
    from kiro_crew.platform.governance import parse_policy

    # Absent → None: the deny-all default is preserved (public edition unchanged).
    c0 = parse_policy({"version": 1, "boot": {"fail_closed": True}})
    assert c0.fallback_profile is None

    # Present → a Profile that lists ONLY channels + apps (both denied), leaving
    # every other plane ABSENT so the ceiling alone governs it.
    c1 = parse_policy(
        {
            "version": 1,
            "boot": {"fail_closed": True},
            "fallback": {
                "channels": {"members": {"mode": "allow", "allow": []}},
                "apps": {"mode": "allow", "allow": []},
            },
        }
    )
    assert c1.fallback_profile is not None
    # The two named planes are governed (present) and denied…
    assert "channels" in c1.fallback_profile.controls
    assert "apps" in c1.fallback_profile.controls
    assert not resolve(None, c1.fallback_profile, "apps", "some-app").permitted
    # …every unlisted plane is ABSENT, so the profile does not narrow it (the
    # ceiling governs → permitted at the profile level).
    assert "tools" not in c1.fallback_profile.controls
    assert "capabilities.spawn" not in c1.fallback_profile.controls
    assert resolve(None, c1.fallback_profile, "tools", "read").permitted
    assert resolve(None, c1.fallback_profile, "capabilities.spawn", "researcher").permitted

    # Non-dict fallback → fail closed at boot.
    with pytest.raises(PlatformCompositionError):
        parse_policy({"version": 1, "boot": {"fail_closed": True}, "fallback": []})
    # A STRUCTURAL key inside the fallback (extends/name/bind/updates/fallback/…)
    # would be silently dropped by _parse_controls, so it must fail closed rather
    # than vanish — e.g. `fallback: {"extends": "lockdown"}` losing its intent.
    with pytest.raises(PlatformCompositionError):
        parse_policy(
            {"version": 1, "boot": {"fail_closed": True}, "fallback": {"extends": "lockdown"}}
        )
    # An unknown scope INSIDE the fallback fails closed exactly like a real
    # profile would (the fallback is parsed with the same scope validation).
    with pytest.raises(PlatformCompositionError):
        parse_policy(
            {
                "version": 1,
                "boot": {"fail_closed": True},
                "fallback": {"capabilities": {"zzz_not_a_scope": {"enabled": False}}},
            }
        )


def _install_ceiling(monkeypatch, ceiling):
    """Point governance_profiles' current_context() at a ceiling for the test."""
    import types

    from kiro_crew.platform import context as ctx_mod

    monkeypatch.setattr(
        ctx_mod, "current_context", lambda: types.SimpleNamespace(governance=ceiling)
    )


def test_unusable_profile_uses_declared_loosened_fallback(profiles_dir, monkeypatch):
    # With a ceiling that declares a loosened fallback (deny only channels+apps),
    # an unusable profile FILE falls back to THAT profile, NOT deny-all: the basic
    # operational planes stay permitted, only channels + apps are denied.
    from kiro_crew.platform.governance import parse_policy

    ceiling = parse_policy(
        {
            "version": 1,
            "boot": {"fail_closed": True},
            "fallback": {
                "channels": {"members": {"mode": "allow", "allow": []}},
                "apps": {"mode": "allow", "allow": []},
            },
        }
    )
    _install_ceiling(monkeypatch, ceiling)

    # Schema-invalid profile bound to the cron surface → unusable → fallback.
    _write(
        profiles_dir,
        "cron",
        {"name": "cron", "bind": {"type": "surface", "id": "cron"}, "tools": {"mode": "banana"}},
    )
    prof = gp.resolve_active_scope("cron:job-1:run-1")
    assert prof is not None, "bound surface must resolve to the loosened fallback, not None"
    # Only channels + apps are denied by the fallback…
    assert "channels" in prof.controls and "apps" in prof.controls
    assert not resolve(None, prof, "apps", "some-app").permitted
    # …the basic operational planes are left to the ceiling (NOT deny-all'd).
    assert resolve(
        None, prof, "capabilities.spawn", "researcher"
    ).permitted, "spawn must stay available under the loosened fallback"
    assert resolve(None, prof, "tools", "read").permitted


def test_unusable_profile_defaults_to_deny_all_without_declared_fallback(profiles_dir, monkeypatch):
    # No declared fallback (governance present but fallback_profile is None) →
    # deny-all is preserved: the public/default posture is unchanged.
    from kiro_crew.platform.governance import parse_policy

    _install_ceiling(monkeypatch, parse_policy({"version": 1, "boot": {"fail_closed": True}}))
    _write(
        profiles_dir,
        "cron",
        {"name": "cron", "bind": {"type": "surface", "id": "cron"}, "tools": {"mode": "banana"}},
    )
    prof = gp.resolve_active_scope("cron:job-1:run-1")
    assert prof is not None
    assert not resolve(None, prof, "tools", "read").permitted
    assert not resolve(None, prof, "capabilities.spawn", "researcher").permitted  # deny-all


def test_declared_fallback_applies_after_governance_composes(profiles_dir, monkeypatch):
    # Boot-order race guard: if the store is first touched BEFORE governance
    # composes, an unusable profile bakes deny-all. Once governance composes with a
    # declared fallback, the NEXT resolve must pick it up WITHOUT any file mtime
    # change — the fallback token folded into the freshness key forces one reload.
    # Without that token the baked deny-all would persist until a file changed,
    # silently ignoring the declared fallback (the boot-order race the fix closes).
    import types

    from kiro_crew.platform import context as ctx_mod
    from kiro_crew.platform.governance import parse_policy

    _write(
        profiles_dir,
        "cron",
        {"name": "cron", "bind": {"type": "surface", "id": "cron"}, "tools": {"mode": "banana"}},
    )

    # Phase 1: governance not composed yet → deny-all baked into the snapshot.
    monkeypatch.setattr(ctx_mod, "current_context", lambda: types.SimpleNamespace(governance=None))
    prof1 = gp.resolve_active_scope("cron:job-1:run-1")
    assert prof1 is not None
    assert not resolve(None, prof1, "capabilities.spawn", "researcher").permitted

    # Phase 2: governance composes with a declared loosened fallback. NO file change.
    ceiling = parse_policy(
        {
            "version": 1,
            "boot": {"fail_closed": True},
            "fallback": {
                "channels": {"members": {"mode": "allow", "allow": []}},
                "apps": {"mode": "allow", "allow": []},
            },
        }
    )
    monkeypatch.setattr(
        ctx_mod, "current_context", lambda: types.SimpleNamespace(governance=ceiling)
    )
    prof2 = gp.resolve_active_scope("cron:job-1:run-1")
    assert prof2 is not None
    assert resolve(
        None, prof2, "capabilities.spawn", "researcher"
    ).permitted, "declared fallback must apply once governance composes, without a file change"


_CRON_BIND = {"name": "cron", "bind": {"type": "surface", "id": "cron"}}


def test_a_declared_fallback_standing_in_is_recorded(profiles_dir, monkeypatch):
    # The declared fallback is looser than deny-all, so standing in for a broken
    # profile raises a governance-health incident and a governance_degraded SEL
    # record, once per set of broken profiles. The fallback still applies, and
    # deny-all records neither.
    from unittest import mock

    import kiro_crew.platform.governance_health as gh
    from kiro_crew.platform.governance import parse_policy

    incidents: list = []
    monkeypatch.setattr(
        gh, "mark_governance_incident", lambda k, detail="": incidents.append((k, detail))
    )
    _write(profiles_dir, "cron", {**_CRON_BIND, "tools": {"mode": "banana"}})
    fake_sel = mock.MagicMock()
    with mock.patch("kiro_crew.sel.sel", return_value=fake_sel):
        _install_ceiling(monkeypatch, parse_policy({"version": 1, "boot": {"fail_closed": True}}))
        gp.resolve_active_scope("cron:job-1:run-1")
        assert incidents == [] and not fake_sel.log_governance_degraded.called

        _install_ceiling(
            monkeypatch,
            parse_policy(
                {
                    "version": 1,
                    "boot": {"fail_closed": True},
                    "fallback": {"apps": {"mode": "allow", "allow": []}},
                }
            ),
        )
        prof = gp.resolve_active_scope("cron:job-1:run-1")
        assert resolve(None, prof, "tools", "read").permitted
        assert incidents == [("degraded", "fallback_profile:cron")]
        fake_sel.log_governance_degraded.assert_called_once()
        sel_kwargs = fake_sel.log_governance_degraded.call_args.kwargs
        assert sel_kwargs["chokepoint"] == "fallback_profile"
        assert sel_kwargs["scope"] == "cron"

        # A later reload that substitutes the same profile records nothing new...
        _write(
            profiles_dir, "other", {"name": "other", "bind": {"type": "surface", "id": "heartbeat"}}
        )
        gp.resolve_active_scope("cron:job-1:run-1")
        assert len(incidents) == 1 and fake_sel.log_governance_degraded.call_count == 1
        # ...and once the file is fixed, breaking it again records again.
        _write(profiles_dir, "cron", _CRON_BIND)
        gp.resolve_active_scope("cron:job-1:run-1")
        _write(profiles_dir, "cron", {**_CRON_BIND, "tools": {"mode": "banana"}})
        gp.resolve_active_scope("cron:job-1:run-1")
    assert incidents == [("degraded", "fallback_profile:cron")] * 2
    assert fake_sel.log_governance_degraded.call_count == 2


_LOOKUP_UNAVAILABLE = "fallback profile lookup unavailable"


def _before_install(monkeypatch):
    """The enterprise profile with no context installed yet: the window in which
    boot runs ``assert_profiles_within_ceiling`` before ``set_context``."""
    from kiro_crew.platform.context import PlatformCompositionError, current_context

    monkeypatch.setenv("KIROCREW_PROFILE", "enterprise")
    with pytest.raises(PlatformCompositionError):
        current_context()


def _lookups_unavailable(caplog):
    return [r for r in caplog.records if r.getMessage().startswith(_LOOKUP_UNAVAILABLE)]


def test_the_boot_gate_makes_no_fallback_lookup_when_nothing_falls_back(
    profiles_dir, monkeypatch, caplog
):
    # Boot reloads the profiles before it installs the context. With no broken
    # profile there is nothing a declared fallback could replace, so the lookup is
    # not made, and no PlatformCompositionError traceback is logged on every boot.
    from kiro_crew.platform.governance import parse_policy

    _write(profiles_dir, "cron", _CRON_BIND)
    _before_install(monkeypatch)
    caplog.set_level(logging.DEBUG, logger=gp.__name__)
    gp.assert_profiles_within_ceiling(parse_policy({"version": 1, "boot": {"fail_closed": True}}))
    assert gp.fallback_profile_names() == frozenset()
    assert _lookups_unavailable(caplog) == []


@pytest.mark.parametrize(
    "broken, installed, tools_read, apps, recorded, looked_up",
    [
        (False, False, True, True, False, False),
        (True, True, True, False, True, False),
        (True, False, False, False, False, True),
    ],
    ids=["nothing-falls-back", "falls-back-installed", "falls-back-before-install"],
)
def test_what_a_profile_falls_back_to(
    profiles_dir, monkeypatch, caplog, broken, installed, tools_read, apps, recorded, looked_up
):
    # The outcome in each case: which profiles fall back, what they permit, and
    # whether the declared fallback is recorded. Before the context is installed a
    # broken profile is still deny-all, and the lookup that decided it is still made.
    from kiro_crew.platform.governance import parse_policy

    _write(
        profiles_dir, "cron", {**_CRON_BIND, "tools": {"mode": "banana"}} if broken else _CRON_BIND
    )
    if installed:
        _install_ceiling(
            monkeypatch,
            parse_policy(
                {
                    "version": 1,
                    "boot": {"fail_closed": True},
                    "fallback": {"apps": {"mode": "allow", "allow": []}},
                }
            ),
        )
    else:
        _before_install(monkeypatch)
    caplog.set_level(logging.DEBUG, logger=gp.__name__)
    assert gp.fallback_profile_names() == (frozenset({"cron"}) if broken else frozenset())
    prof = gp._store().get("cron")
    assert resolve(None, prof, "tools", "read").permitted is tools_read
    assert resolve(None, prof, "apps", "some-app").permitted is apps
    assert gp._AUDITED_FALLBACK_STEMS == (frozenset({"cron"}) if recorded else frozenset())
    assert bool(_lookups_unavailable(caplog)) is looked_up


_DASHBOARD = {"type": "surface", "id": "dashboard"}


@pytest.mark.parametrize(
    "files, expected",
    [
        (
            {"broken-chain": {"bind": _DASHBOARD, "extends": "does-not-exist"}},
            ("'broken-chain' is unusable", "extends 'does-not-exist', which does not exist"),
        ),
        (
            {"a": {}, "b": {"extends": "a"}, "c": {"bind": _DASHBOARD, "extends": "b"}},
            ("'c' is unusable", "extends 'b', which extends a profile itself"),
        ),
        (
            {"bad": {"bind": _DASHBOARD, "tools": {"mode": "banana"}}},
            ("'bad' is unusable", "it is not a valid profile"),
        ),
    ],
    ids=["missing-parent", "chained-parent", "invalid-file"],
)
def test_a_substituted_profile_refusal_names_the_broken_file(profiles_dir, files, expected):
    """A substitute's empty allow-sets would refuse ``echo hi`` as an allow-list
    miss, which tells the user to allow the command; the refusal must name the
    unusable profile and why instead, and stay a refusal."""
    from kiro_crew.platform.governance import gate_decision

    for name, body in files.items():
        _write(profiles_dir, name, {"name": name, **body})
    _write(
        profiles_dir,
        "tight",
        {
            "name": "tight",
            "bind": {"type": "surface", "id": "cron"},
            "commands": {"mode": "allow", "allow": ["ls"]},
        },
    )
    refused = gate_decision(None, gp.resolve_active_scope("dashboard:x"), "Running: echo hi")
    assert not refused.permitted
    for words in expected:
        assert words in refused.reason, refused.reason
    assert "allow-set" not in refused.reason, refused.reason
    # An ordinary allow-list miss keeps the rule's own reason.
    miss = gate_decision(None, gp.resolve_active_scope("cron:job-1:run-1"), "Running: echo hi")
    assert not miss.permitted
    assert "'echo hi' not in allow-set" in miss.reason, miss.reason
