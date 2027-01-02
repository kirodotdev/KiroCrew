"""``kas_chat_sharing_ready``: the engine a KAS route WILL run, against the floor.

Engines before 0.66.104 (kiro-agent#3741) queue the custom-agent turns of every
session on one process behind a single model slot, so chats sharing such a
process would wait for each other; sharing is on by default, so the floor is the
engine verified end to end, 0.66.117. Each test below reddens when the gate it
names is removed:

* bundle below the floor refused -- drop the version compare on the bundle arm;
* bundle at the floor allowed -- go back to refusing the bundle route outright;
* unknown engine refused -- treat a missing extract or record as ready.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.acp.chat_runtime_sharing import KAS_CHAT_SHARING_MIN_ENGINE as MAIN_MIN_ENGINE
from kiro_crew.acp.chat_runtime_sharing import (
    engine_shares_chats,
    kas_chat_sharing_ready,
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


def test_the_floor_is_the_engine_verified_end_to_end(fabric_off_and_on):
    from kiro_crew.acp.kas_pin import KAS_PIN_VERSION

    floor = KAS_CHAT_SHARING_MIN_ENGINE if fabric_off_and_on else MAIN_MIN_ENGINE
    assert floor == ((0, 66, 117) if fabric_off_and_on else (0, 66, 104))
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


def test_every_route_answer_reads_crews_engine(route, bundle_engine):
    """Every KAS spawn runs Crew's own engine, so a route answer of "not bundle"
    still reads that engine, never kiro-cli's."""
    route(bundle=False)
    bundle_engine("0.66.117")
    assert kas_chat_sharing_ready() is True
    bundle_engine("0.66.103")
    assert kas_chat_sharing_ready() is False


def test_bundle_route_with_no_installed_engine_is_refused(route, bundle_engine):
    route(bundle=True)
    bundle_engine(None)
    assert kas_chat_sharing_ready() is False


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
