"""``kas_chat_sharing_ready``: the engine a KAS route WILL run, against the floor.

Engines before 0.66.104 (kiro-agent#3741) queue the custom-agent turns of every
session on one process behind a single model slot, so chats sharing such a
process would wait for each other; sharing is on by default, so the floor is the
engine verified end to end, 0.66.117. Each test below reddens when the gate it
names is removed:

* bundle below the floor refused -- drop the version compare on the bundle arm;
* bundle at the floor allowed -- go back to refusing the bundle route outright;
* relay with a queueing engine refused -- go back to "kiro-cli >= 3.1.0 is enough";
* unknown engine refused -- treat a missing extract or record as ready.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from kiro_crew.acp.chat_runtime_sharing import (
    engine_shares_chats,
    kas_chat_sharing_ready,
    relay_engine_version,
)
from kiro_crew.acp.chat_runtime_sharing_fabric import KAS_CHAT_SHARING_MIN_ENGINE
from kiro_crew.acp.chat_runtime_sharing_fabric import engine_shares_chats as fabric_shares
from kiro_crew.acp.chat_runtime_sharing_fabric import kas_chat_sharing_ready as fabric_ready

#: The head's sharing rules are the runtime fabric's; main's preview answer is
#: pinned by main's own copy of these tests (Guard 3).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


@pytest.fixture
def route(monkeypatch):
    import kiro_crew.acp.kas_route as kas_route

    def set_route(*, bundle: bool) -> None:
        monkeypatch.setattr(
            kas_route,
            "resolve_kas_route",
            lambda **_: kas_route.KasRoute(bundle=bundle, reason="configured" if bundle else ""),
        )

    return set_route


@pytest.fixture
def bundle_engine(monkeypatch):
    import kiro_crew.acp.kas_bundle as kas_bundle

    def set_engine(version: str | None) -> None:
        installed = None if version is None else SimpleNamespace(version=version)
        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: installed)

    return set_engine


@pytest.fixture
def relay(monkeypatch, tmp_path):
    """kiro-cli at a version, with its data dir (and ``kas/`` extracts) under *tmp_path*."""
    import kiro_crew.identity_stores as identity_stores
    import kiro_crew.kiro_cli as kiro_cli

    data_dir = tmp_path / "kiro-cli"
    data_dir.mkdir()
    monkeypatch.setattr(
        identity_stores,
        "state_db_candidates",
        lambda platform, home, environ: (data_dir / "data.sqlite3",),
    )

    def set_cli(
        version: tuple[int, int, int] | None, extracts: dict[str, str], *, layout: str = "kas"
    ) -> None:
        """*extracts* maps a version folder to its engine, in *layout*: ``kas``
        (``kas/<name>/``, through kiro-cli 3.9) or ``runtime``
        (``runtime/<name>/kas/``, from 3.10)."""
        monkeypatch.setattr(kiro_cli, "installed_kiro_cli_version", lambda: version)
        for name, engine in extracts.items():
            if layout == "kas":
                extract = data_dir / "kas" / name
            else:
                extract = data_dir / "runtime" / name / "kas"
            pkg = extract / "node_modules" / "@kiro" / "agent"
            pkg.mkdir(parents=True)
            (pkg / "package.json").write_text(
                json.dumps({"name": "@kiro/agent", "version": engine}), encoding="utf-8"
            )

    return set_cli


def test_the_floor_is_the_engine_verified_end_to_end():
    from kiro_crew.acp.kas_pin import KAS_PIN_VERSION

    assert KAS_CHAT_SHARING_MIN_ENGINE == (0, 66, 117)
    # The stock bundle install must pass, or the preview never shares on it.
    assert engine_shares_chats(KAS_PIN_VERSION)
    assert not engine_shares_chats(None)
    assert not engine_shares_chats("")


@pytest.mark.parametrize(
    "fabric,engine,ready",
    [
        (True, "0.66.117", True),
        (True, "0.67.0", True),
        (True, "0.66.116", False),
        (True, "0.66.104", False),
        # Off, main's floor, 0.66.104.
        (False, "0.66.104", True),
        (False, "0.66.116", True),
        (False, "0.66.103", False),
    ],
)
def test_bundle_route_reads_the_installed_bundle(
    request, route, bundle_engine, fabric, engine, ready
):
    request.getfixturevalue("monkeypatch").setenv("KIROCREW_RUNTIME_FABRIC", "1" if fabric else "0")
    route(bundle=True)
    bundle_engine(engine)
    assert kas_chat_sharing_ready() is ready


def test_bundle_route_with_no_installed_engine_is_refused(route, bundle_engine):
    route(bundle=True)
    bundle_engine(None)
    assert kas_chat_sharing_ready() is False


def test_relay_with_a_queueing_engine_is_refused_whatever_kiro_cli_says(
    route, bundle_engine, relay
):
    """kiro-cli 3.2.1 passes the old ">= 3.1.0" rule but ships 0.66.102, which queues."""
    route(bundle=False)
    bundle_engine("0.66.117")  # the relay must not read the bundle's engine
    relay((3, 2, 1), {"3.2.1-8785b0a4": "0.66.102", "3.0.0-28b8ec0b": "0.66.70"})
    assert kas_chat_sharing_ready() is False


def test_relay_with_a_parallel_engine_is_allowed(route, relay):
    route(bundle=False)
    # Another kiro-cli version's extract is not the one Crew spawns.
    relay((3, 3, 0), {"3.3.0-aaaa": "0.66.117", "3.2.1-bbbb": "0.66.102"})
    assert kas_chat_sharing_ready() is True


def test_relay_answers_the_oldest_of_several_extracts(route, relay):
    route(bundle=False)
    relay((3, 3, 0), {"3.3.0-aaaa": "0.66.117", "3.3.0-bbbb": "0.66.102"})
    assert kas_chat_sharing_ready() is False


@pytest.mark.parametrize(
    "cli,extracts",
    [
        ((3, 3, 0), {}),  # kiro-cli never unpacked its engine here
        (None, {"3.3.0-aaaa": "0.66.117"}),  # kiro-cli version unreadable
        ((3, 3, 0), {"3.3.0-aaaa": "not-a-version"}),
    ],
)
def test_relay_with_an_unknown_engine_is_refused(route, relay, cli, extracts):
    route(bundle=False)
    relay(cli, extracts)
    assert kas_chat_sharing_ready() is False


class TestRuntimeLayout:
    """kiro-cli 3.10 unpacks its engine under ``runtime/<version>-<sha256>/kas/``.

    Reddens when the read goes back to ``kas/`` only (every gated feature then
    reads the engine as unknown on 3.10), or stops answering the oldest across
    both layouts.
    """

    def test_a_runtime_extract_answers_its_engine(self, relay, tmp_path):
        relay((3, 10, 2), {"3.10.2-77722cdcea5849a9": "0.66.159"}, layout="runtime")
        # kiro-cli 3.10 leaves an empty kas/ and a .lock file beside the version folder.
        (tmp_path / "kiro-cli" / "kas").mkdir()
        (tmp_path / "kiro-cli" / "runtime" / "3.10.2-77722cdcea5849a9.lock").touch()
        assert relay_engine_version((3, 10, 2)) == "0.66.159"

    def test_the_oldest_wins_across_both_layouts(self, relay):
        relay((3, 10, 2), {"3.10.2-aaaa": "0.66.159"}, layout="runtime")
        relay((3, 10, 2), {"3.10.2-bbbb": "0.66.103"}, layout="kas")
        assert relay_engine_version((3, 10, 2)) == "0.66.103"

    def test_two_runtime_versions_answer_the_one_crew_spawns(self, relay):
        relay(
            (3, 10, 2),
            {"3.10.1-aaaa": "0.66.150", "3.10.2-bbbb": "0.66.159", "3.10.2-cccc": "0.66.158"},
            layout="runtime",
        )
        assert relay_engine_version((3, 10, 2)) == "0.66.158"
        assert relay_engine_version((3, 10, 1)) == "0.66.150"

    def test_a_bad_runtime_manifest_is_unknown(self, relay, tmp_path):
        relay((3, 10, 2), {"3.10.2-aaaa": "0.66.159"}, layout="runtime")
        broken = tmp_path / "kiro-cli" / "runtime" / "3.10.2-bbbb" / "kas"
        pkg = broken / "node_modules" / "@kiro" / "agent"
        pkg.mkdir(parents=True)
        (pkg / "package.json").write_text("{not json", encoding="utf-8")
        assert relay_engine_version((3, 10, 2)) is None

    def test_a_runtime_folder_without_its_engine_is_unknown(self, relay, tmp_path):
        relay((3, 10, 2), {}, layout="runtime")
        (tmp_path / "kiro-cli" / "runtime" / "3.10.2-aaaa").mkdir(parents=True)
        assert relay_engine_version((3, 10, 2)) is None

    def test_the_sharing_gate_reads_a_runtime_extract(self, route, relay):
        route(bundle=False)
        relay((3, 10, 2), {"3.10.2-aaaa": "0.66.159"}, layout="runtime")
        assert kas_chat_sharing_ready() is True


def test_an_unreadable_route_is_refused(monkeypatch, bundle_engine):
    import kiro_crew.acp.kas_route as kas_route

    def boom():
        raise RuntimeError("config unreadable")

    monkeypatch.setattr(kas_route, "resolve_kas_route", boom)
    bundle_engine("0.66.117")
    assert kas_chat_sharing_ready() is False


def test_the_session_pin_decides_the_route_the_gate_reads(monkeypatch, bundle_engine):
    """A Kiro CLI pin keeps the relay, so the gate must not read the bundle for it."""
    import kiro_crew.acp.kas_route as kas_route

    seen = []

    def route(**kw):
        seen.append(kw.get("pin"))
        return kas_route.KasRoute(bundle=True, reason="configured")

    monkeypatch.setattr(kas_route, "resolve_kas_route", route)
    bundle_engine("0.66.117")
    assert kas_chat_sharing_ready("kiro") is True
    assert seen == ["kiro"]


@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
def test_native_sub_agents_share_only_from_the_measured_engine(request, fabric):
    from kiro_crew.acp.chat_runtime_sharing_fabric import (
        KAS_NATIVE_SUBAGENT_SHARING_MIN_ENGINE as floor,
    )

    request.getfixturevalue("monkeypatch").setenv("KIROCREW_RUNTIME_FABRIC", "1" if fabric else "0")
    assert floor == (0, 66, 117)  # flake-ok: the measured engine floor, pinned on purpose
    # The native floor is 0.66.117 in both switch positions.
    assert fabric_shares("0.66.117", floor)
    assert not fabric_shares("0.66.116", floor)
    # With sharing on by default the chat floor is the same verified engine; off, main's.
    assert engine_shares_chats("0.66.116") is not fabric
    assert engine_shares_chats("0.66.104") is not fabric
    assert not engine_shares_chats("0.66.103")
    assert engine_shares_chats("0.66.117")
    assert not fabric_shares(None, floor)


@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
def test_the_native_floor_holds_on_the_bundle_route_with_the_switch_off(
    request, route, bundle_engine, fabric
):
    """Only the default chat floor follows the switch: a caller that asks for the
    native floor reads 0.66.117 off as on."""
    request.getfixturevalue("monkeypatch").setenv("KIROCREW_RUNTIME_FABRIC", "1" if fabric else "0")
    from kiro_crew.acp.chat_runtime_sharing_fabric import (
        KAS_NATIVE_SUBAGENT_SHARING_MIN_ENGINE as floor,
    )

    route(bundle=True)
    bundle_engine("0.66.110")
    assert fabric_ready("", floor) is False
    assert kas_chat_sharing_ready() is not fabric
