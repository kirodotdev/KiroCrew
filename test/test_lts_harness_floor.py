"""LTS edition: KAS is the default harness and the ``agent_backend`` floor.

RFC ``docs/request-for-change/rfc-crew-lts-edition.md`` D6. In an LTS
build the floor no policy can remove is KAS, the baseline minimal set is ``kas``, the
Kiro CLI harness needs a remote rule, and a KAS that cannot start refuses the start
instead of falling back to the Kiro CLI harness. The ``oss`` edition is unchanged.
"""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import pytest

from kiro_crew import agent_backend_governance as abg
from kiro_crew import lts_boot
from kiro_crew.agent_sdk import backends as acp_backends
from kiro_crew.platform import context as ctx_mod
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.platform.bootstrap import build_default_context
from kiro_crew.platform.governance import parse_policy
from kiro_crew.platform.governance_parts.baseline import BASELINE_CONTROLS

KIRO = acp_backends.ACP_BACKEND_KIRO
KAS = acp_backends.ACP_BACKEND_KAS
CLAUDE = acp_backends.ACP_BACKEND_CLAUDE


@pytest.fixture(autouse=True)
def _isolate(tmp_path, _floor_monkeypatch):
    d = tmp_path / "profiles"
    d.mkdir()
    _floor_monkeypatch.setattr(gp, "_PROFILES_DIR", d)
    gp.reset_store()
    baseline = set(acp_backends._baseline)
    selectable = set(acp_backends._selectable)
    unservable = dict(acp_backends._host_unservable)
    yield
    acp_backends._baseline.clear()
    acp_backends._baseline.update(baseline)
    acp_backends._selectable.clear()
    acp_backends._selectable.update(selectable)
    acp_backends._host_unservable.clear()
    acp_backends._host_unservable.update(unservable)
    gp.reset_store()
    ctx_mod.reset_context()


@pytest.fixture
def lts(monkeypatch):
    monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")


def _registered(monkeypatch, *backends):
    monkeypatch.setattr(acp_backends, "_baseline", set(backends))
    monkeypatch.setattr(acp_backends, "_selectable", set(backends))
    monkeypatch.setattr(acp_backends, "_host_unservable", {})


def _install(policy_body):
    """Install *policy_body* as the ceiling. The context is composed as ``oss``.

    An LTS build's boot fetches its policy (RFC D2); a test composes the
    default context on the ``oss`` path and installs the ceiling itself, then
    restores the edition the test asked for, which is what the evaluator reads.
    """
    from kiro_crew import edition
    from kiro_crew.config.loader import KiroCrewConfig

    asked = edition.EDITION
    edition.EDITION = "oss"
    try:
        base = build_default_context(KiroCrewConfig.load())
    finally:
        edition.EDITION = asked
    ceiling = parse_policy(policy_body) if policy_body is not None else None
    ctx_mod.set_context(dataclasses.replace(base, governance=ceiling))


def _policy(rule=None):
    body = {"version": 1, "boot": {"fail_closed": True}}
    if rule is not None:
        body["agent_backend"] = rule
    return body


class TestFloorByEdition:
    def test_oss_floor_is_kas(self):
        assert acp_backends.governance_floor_backend() == KAS

    def test_lts_floor_is_kas(self, lts):
        assert acp_backends.governance_floor_backend() == KAS

    def test_lts_baseline_minimal_set_is_kas(self):
        assert BASELINE_CONTROLS["agent_backend"] == {"mode": "allow", "allow": ["kas"]}


class TestLtsSelectableSet:
    def test_default_is_kas_only(self, lts, monkeypatch):
        # A remote policy that does not name agent_backend: the baseline answers.
        _registered(monkeypatch, KIRO, KAS, CLAUDE)
        _install(_policy())
        abg.narrow_selectable_backends()
        assert acp_backends.selectable_backends() == frozenset({KAS})

    def test_strands_and_its_provider_list_stay_off(self, lts, monkeypatch):
        # rfc-strands-user-providers.md "LTS stays off": user providers ride the
        # Strands harness, which the LTS baseline never offers.
        strands = acp_backends.ACP_BACKEND_STRANDS
        _registered(monkeypatch, KIRO, KAS, CLAUDE, strands)
        _install(_policy())
        abg.narrow_selectable_backends()
        assert strands not in acp_backends.selectable_backends()

    def test_policy_allowing_kiro_allows_kas(self, lts, monkeypatch):
        _registered(monkeypatch, KAS, CLAUDE)
        _install(_policy({"mode": "allow", "allow": ["kiro"]}))
        abg.narrow_selectable_backends()
        assert acp_backends.selectable_backends() == frozenset({KAS})

    def test_policy_denying_kas_leaves_kas(self, lts, monkeypatch):
        _registered(monkeypatch, KIRO, KAS)
        _install(_policy({"mode": "deny", "deny": ["kas"]}))
        abg.narrow_selectable_backends()
        assert KAS in acp_backends.selectable_backends()

    def test_an_empty_allow_list_still_leaves_kas(self, lts, monkeypatch):
        _registered(monkeypatch, KIRO, KAS, CLAUDE)
        _install(_policy({"mode": "allow", "allow": []}))
        abg.narrow_selectable_backends()
        assert acp_backends.selectable_backends() == frozenset({KAS})

    def test_denials_force_keep_kas(self, lts, monkeypatch):
        _registered(monkeypatch, KIRO, KAS)
        acp_backends.apply_selectable_denials({KIRO, KAS})
        assert acp_backends.selectable_backends() == frozenset({KAS})

    def test_kas_is_never_marked_unservable(self, lts, monkeypatch):
        _registered(monkeypatch, KIRO, KAS)
        acp_backends.mark_backend_unservable(KAS, "too old")
        assert KAS in acp_backends.selectable_backends()
        assert acp_backends.host_unservable_reason(KAS) is None


class TestLtsResolve:
    @pytest.mark.parametrize("value", [None, KIRO, CLAUDE, "nonsense", 7])
    def test_every_unselectable_value_resolves_to_kas(self, lts, monkeypatch, value):
        _registered(monkeypatch, KIRO, KAS, CLAUDE)
        acp_backends.apply_selectable_denials({KIRO, CLAUDE})
        assert acp_backends.resolve_selected_backend(value) == KAS

    def test_the_warning_names_the_kas_floor(self, lts, monkeypatch, caplog):
        _registered(monkeypatch, KAS, CLAUDE)
        acp_backends.apply_selectable_denials({CLAUDE})
        acp_backends.resolve_selected_backend(CLAUDE)
        assert "using the KAS floor" in caplog.text


class TestOssUnchanged:
    def test_oss_empty_allow_list_keeps_the_kas_floor(self, monkeypatch):
        _registered(monkeypatch, KAS, CLAUDE)
        _install(_policy({"mode": "allow", "allow": []}))
        abg.narrow_selectable_backends()
        assert acp_backends.selectable_backends() == frozenset({KAS})

    def test_oss_unselectable_value_takes_the_kas_floor(self, monkeypatch, caplog):
        _registered(monkeypatch, KAS, CLAUDE)
        acp_backends.apply_selectable_denials({CLAUDE})
        assert acp_backends.resolve_selected_backend(CLAUDE) == KAS
        assert "using the KAS floor" in caplog.text

    def test_a_denied_floor_names_the_harness_the_gate_returns(self, monkeypatch, caplog):
        """With KAS denied, a saved 'kiro' runs on what the policy left; the log says so."""
        _registered(monkeypatch, KAS, CLAUDE)
        acp_backends.apply_selectable_denials({KAS})
        assert KAS not in acp_backends.selectable_backends()
        assert acp_backends.resolve_selected_backend("kiro") == CLAUDE
        assert "using 'claude' (the floor is denied by policy)" in caplog.text
        assert "using the KAS floor" not in caplog.text

    def test_oss_never_marks_kas_unservable(self, monkeypatch):
        _registered(monkeypatch, KAS, CLAUDE)
        acp_backends.mark_backend_unservable(KAS, "too old")
        assert KAS in acp_backends.selectable_backends()

    def test_oss_boot_check_does_nothing(self, monkeypatch):
        def _boom(**_kw):
            raise AssertionError("must not run in oss")

        monkeypatch.setattr(lts_boot, "kas_unrunnable", _boom)
        monkeypatch.setattr(lts_boot, "_kas_refusal", ("stale", "stale"))
        assert lts_boot.require_kas_harness(_cfg(KAS)) is None
        # Each boot judges afresh, in oss too: a stale record never refuses a session.
        assert lts_boot.kas_refusal() is None


def _cfg(main, member=None, *, kas_bundle=False):
    """A loaded config: an unset member backend holds its field default, KAS."""
    return SimpleNamespace(
        agent=SimpleNamespace(
            acp_backend=main, member_acp_backend=member or KAS, kas_bundle=kas_bundle
        )
    )


def _verdict(monkeypatch, offers, reason):
    from kiro_crew import agent_sdk

    monkeypatch.setattr(agent_sdk, "kas_engine_verdict", lambda: (offers, reason))


def _bundle(monkeypatch, *, installed, installable):
    from kiro_crew.agent_sdk import backend_install, kas_bundle

    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: object() if installed else None)
    monkeypatch.setattr(backend_install, "_engine_installable_here", lambda: installable)


class TestKasUnrunnable:
    """KAS runs only Crew's own engine: whether it can start is the engine's answer."""

    def test_an_installed_engine_runs(self, monkeypatch):
        _bundle(monkeypatch, installed=True, installable=False)
        assert lts_boot.kas_unrunnable() is None

    def test_an_installable_engine_runs(self, monkeypatch):
        _bundle(monkeypatch, installed=False, installable=True)
        assert lts_boot.kas_unrunnable() is None

    def test_an_engine_that_cannot_run_is_refused_with_the_engine_fix(self, monkeypatch):
        _bundle(monkeypatch, installed=False, installable=False)
        failed, fix = lts_boot.kas_unrunnable()
        assert "engine is not installed" in failed
        assert fix == lts_boot.KAS_FIX_ENGINE_UNAVAILABLE
        assert "kiro-cli" not in fix

    def test_an_uninstalled_version_override_names_the_override_not_the_machine(self, monkeypatch):
        from kiro_crew.agent_sdk import kas_bundle

        _bundle(monkeypatch, installed=False, installable=False)
        monkeypatch.setattr(kas_bundle, "pinned_version", lambda: "9.9.9")
        failed, fix = lts_boot.kas_unrunnable()
        assert "selected engine version is not installed" in failed
        assert "--version 9.9.9 --unpinned" in fix

    def test_kiro_clis_relay_answer_changes_nothing(self, monkeypatch):
        """A kiro-cli that cannot run v3 neither refuses KAS nor makes it runnable."""
        _verdict(monkeypatch, False, "this kiro-cli has no --agent-engine flag")
        _bundle(monkeypatch, installed=True, installable=False)
        assert lts_boot.kas_unrunnable() is None
        _verdict(monkeypatch, True, None)
        _bundle(monkeypatch, installed=False, installable=False)
        refusal = lts_boot.kas_unrunnable()
        assert refusal is not None and refusal[1] == lts_boot.KAS_FIX_ENGINE_UNAVAILABLE


class TestRequireKasHarness:
    """Fix 1: only the MAIN backend decides the gateway start."""

    @pytest.fixture(autouse=True)
    def _clean(self, _floor_monkeypatch):
        _floor_monkeypatch.setattr(lts_boot, "_kas_refusal", None)

    def test_main_on_kas_is_refused_with_the_fix(self, lts, monkeypatch, capsys):
        _registered(monkeypatch, KAS, CLAUDE)
        monkeypatch.setattr(
            lts_boot, "kas_unrunnable", lambda **_kw: ("KAS cannot start: x", "do y")
        )
        with pytest.raises(SystemExit) as exc:
            lts_boot.require_kas_harness(_cfg(KAS))
        assert exc.value.code == lts_boot.EXIT_CODE
        err = capsys.readouterr().err
        assert "KAS cannot start: x" in err and "do y" in err

    def test_a_policy_denied_main_backend_runs_kas_and_is_refused(self, lts, monkeypatch):
        _registered(monkeypatch, KIRO, KAS, CLAUDE)
        acp_backends.apply_selectable_denials({KIRO, CLAUDE})
        monkeypatch.setattr(lts_boot, "kas_unrunnable", lambda **_kw: ("f", "x"))
        with pytest.raises(SystemExit):
            lts_boot.require_kas_harness(_cfg(CLAUDE))

    def test_a_runnable_kas_starts(self, lts, monkeypatch):
        _registered(monkeypatch, KAS, CLAUDE)
        monkeypatch.setattr(lts_boot, "kas_unrunnable", lambda **_kw: None)
        lts_boot.require_kas_harness(_cfg(KAS))
        assert lts_boot.kas_refusal() is None

    @pytest.mark.parametrize("member", [None, KAS], ids=["member-unset", "member-declared-kas"])
    def test_a_non_kas_main_starts_and_records_the_verdict(self, lts, monkeypatch, member):
        # The member backend never decides the start, declared or not.
        _registered(monkeypatch, KAS, CLAUDE)
        monkeypatch.setattr(
            lts_boot, "kas_unrunnable", lambda **_kw: ("KAS cannot start: x", "do y")
        )
        lts_boot.require_kas_harness(_cfg(CLAUDE, member))
        assert lts_boot.kas_refusal() == ("KAS cannot start: x", "do y")

    def test_a_non_kas_main_with_an_unknown_verdict_records_nothing(self, lts, monkeypatch):
        _registered(monkeypatch, KAS, CLAUDE)
        monkeypatch.setattr(lts_boot, "kas_unrunnable", lambda **_kw: None)
        lts_boot.require_kas_harness(_cfg(CLAUDE, KAS))
        assert lts_boot.kas_refusal() is None

    def test_a_check_that_raises_refuses_a_kas_main(self, lts, monkeypatch, capsys):
        _registered(monkeypatch, KAS, CLAUDE)

        def _raise(**_kw):
            raise RuntimeError("probe broke")

        monkeypatch.setattr(lts_boot, "kas_unrunnable", _raise)
        with pytest.raises(SystemExit):
            lts_boot.require_kas_harness(_cfg(KAS))
        assert "kirocrew doctor" in capsys.readouterr().err

    def test_a_check_that_raises_records_nothing_for_a_non_kas_main(self, lts, monkeypatch):
        _registered(monkeypatch, KAS, CLAUDE)

        def _raise(**_kw):
            raise RuntimeError("probe broke")

        monkeypatch.setattr(lts_boot, "kas_unrunnable", _raise)
        lts_boot.require_kas_harness(_cfg(CLAUDE))
        assert lts_boot.kas_refusal() is None


class TestEachBootJudgesAfresh:
    """Fix 3: the record is cleared at every boot check, and test mode skips it."""

    def test_the_record_is_cleared_first(self, lts, monkeypatch):
        _registered(monkeypatch, KAS, CLAUDE)
        monkeypatch.setattr(lts_boot, "_kas_refusal", ("stale", "stale"))

        def _raise(**_kw):
            raise RuntimeError("probe broke")

        monkeypatch.setattr(lts_boot, "kas_unrunnable", _raise)
        lts_boot.require_kas_harness(_cfg(CLAUDE))
        assert lts_boot.kas_refusal() is None

    def test_test_mode_probes_nothing_and_starts(self, lts, monkeypatch):
        _registered(monkeypatch, KIRO, KAS)
        monkeypatch.setattr(lts_boot, "_kas_refusal", ("stale", "stale"))

        def _boom(**_kw):
            raise AssertionError("test mode must not probe kiro-cli")

        monkeypatch.setattr(lts_boot, "kas_unrunnable", _boom)
        lts_boot.require_kas_harness(_cfg(KAS), test_mode=True)
        assert lts_boot.kas_refusal() is None


REFUSAL = (
    "KAS cannot start: its engine is not installed and this machine cannot run it",
    lts_boot.KAS_FIX_ENGINE_UNAVAILABLE,
)


class TestASessionOnAnUnstartableKasIsRefused:
    """Fix 2: every session whose backend is KAS, refused before any process."""

    def test_the_refusal_names_the_fix(self, lts, monkeypatch):
        from kiro_crew.crewmate_harness import (
            HARNESS_UNAVAILABLE_CODE,
            CrewmateHarnessUnavailable,
            KasUnavailable,
        )

        monkeypatch.setattr(lts_boot, "_kas_refusal", REFUSAL)
        with pytest.raises(KasUnavailable) as exc:
            lts_boot.refuse_unstartable_kas()
        # The same refusal every caller already handles for an unstartable pin.
        assert isinstance(exc.value, CrewmateHarnessUnavailable)
        assert exc.value.code == HARNESS_UNAVAILABLE_CODE
        message = str(exc.value)
        assert "its engine is not installed" in message
        assert "`kirocrew doctor`" in message
        assert "Nothing runs on another harness" in message

    def test_nothing_recorded_refuses_nothing(self, lts, monkeypatch):
        monkeypatch.setattr(lts_boot, "_kas_refusal", None)
        factory, built = self._factory(monkeypatch, KAS)
        factory(session_key="dashboard:chat-1", agent="kirocrew")
        assert [kw["acp_backend"] for kw in built] == [KAS]

    def test_oss_refuses_nothing(self, monkeypatch):
        monkeypatch.setattr(lts_boot, "_kas_refusal", REFUSAL)
        factory, built = self._factory(monkeypatch, KAS)
        factory(session_key="dashboard:chat-1", agent="kirocrew")
        assert [kw["acp_backend"] for kw in built] == [KAS]

    def _factory(self, monkeypatch, selected):
        from kiro_crew import members
        from kiro_crew.agent_sdk.drivers import acp
        from kiro_crew.config.loader import KiroCrewConfig

        monkeypatch.setattr(members, "select_provider_backend", lambda *a, **k: selected)
        built: list[dict] = []
        monkeypatch.setattr(acp, "build_acp_provider", lambda **kw: built.append(kw) or kw)
        cfg = KiroCrewConfig()
        # This line stubs Kiro Crew's own servers by default, which makes the factory
        # read main's MCP confinement rule (the governance floor, which needs a
        # composed context). These tests pin the KAS refusal, so nothing is stubbed.
        cfg.mcp_gateway.stub_servers = []
        return cfg.create_provider_factory(), built

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"session_key": "dashboard:chat-1"},
            {"session_key": "dashboard:member-atlas-0123456789ab"},
            {"session_key": "dashboard:sub-1", "backend_override": "kas"},
        ],
        ids=["main-switched-to-kas", "crewmate-dm", "spawn-run-override"],
    )
    def test_the_factory_refuses_a_kas_session_before_building_it(self, lts, monkeypatch, kwargs):
        from kiro_crew.crewmate_harness import KasUnavailable

        monkeypatch.setattr(lts_boot, "_kas_refusal", REFUSAL)
        factory, built = self._factory(monkeypatch, KAS)
        with pytest.raises(KasUnavailable):
            factory(agent="kirocrew", **kwargs)
        assert built == [], "a provider was built for a KAS that cannot start"

    @pytest.mark.parametrize("selected", [KIRO, CLAUDE], ids=["kiro-cli", "claude"])
    def test_the_factory_never_checks_a_non_kas_session(self, lts, monkeypatch, selected):
        monkeypatch.setattr(lts_boot, "_kas_refusal", REFUSAL)

        def _boom():
            raise AssertionError("the check must run only for a KAS session (H13)")

        monkeypatch.setattr(lts_boot, "refuse_unstartable_kas", _boom)
        factory, built = self._factory(monkeypatch, selected)
        factory(session_key="dashboard:chat-1", agent="kirocrew")
        assert built and built[0]["acp_backend"] == selected


class TestBackgroundRuntimeFloor:
    """The background runtime's backend for an unreadable config is the build floor."""

    @pytest.mark.parametrize("edition_name, expected", [("lts", KAS), ("oss", KAS)])
    def test_the_unreadable_backend_fallback(self, monkeypatch, edition_name, expected):
        from types import SimpleNamespace

        from kiro_crew.session_background import BackgroundSessionRuntime

        monkeypatch.setattr("kiro_crew.edition.EDITION", edition_name)
        runtime = object.__new__(BackgroundSessionRuntime)
        runtime._deps = SimpleNamespace(acp_backend_kiro=KIRO)
        assert runtime._unreadable_backend() == expected

    def test_the_background_spawn_refuses_an_unstartable_kas(self):
        # Pinned on the source: the background runtime builds its AcpRuntime directly,
        # so the KAS refusal must sit right before that build, for KAS only.
        import inspect

        from kiro_crew import session_background

        src = inspect.getsource(session_background)
        check = src.index("if configured_backend == ACP_BACKEND_KAS:")
        refuse = src.index("refuse_unstartable_kas()", check)
        build = src.index("replacement = build_runtime(", check)
        assert check < refuse < build


class TestFailoverNeverPicksKiroCliInLts:
    """``agent.acp_failover`` never hands a run to the Kiro CLI harness in LTS."""

    def _run(self, monkeypatch, chain, available):
        import asyncio

        from kiro_crew.config import KiroCrewConfig
        from kiro_crew.dashboard.messaging_api import spawn as spawn_mod

        cfg = SimpleNamespace(agent=SimpleNamespace(acp_failover={"enabled": True, "chain": chain}))
        monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls, *a, **k: cfg))
        return asyncio.run(
            spawn_mod._failover_backend("codex", "backend_not_installed", frozenset(available))
        )

    def test_lts_reads_kiro_in_a_chain_as_kas(self, lts, monkeypatch):
        backend, _tried = self._run(monkeypatch, ["codex", "kiro"], {KAS})
        assert backend == KAS

    def test_lts_takes_a_later_non_kiro_successor(self, lts, monkeypatch):
        backend, _tried = self._run(monkeypatch, ["codex", "kiro", "claude"], {KIRO, CLAUDE})
        assert backend == CLAUDE

    def test_oss_reads_kiro_in_a_chain_as_kas(self, monkeypatch):
        backend, _tried = self._run(monkeypatch, ["codex", "kiro"], {KAS})
        assert backend == KAS
