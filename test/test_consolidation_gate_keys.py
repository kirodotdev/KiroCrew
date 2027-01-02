"""``consolidation_gate.keys()``: main's one consolidation key off, every lane's on.

Each reader of a consolidation key (the telemetry label, the audit source, the
unattended governance check) answers main's value for a lane key with the runtime
fabric off, and treats it as the consolidation session with it on.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

import kiro_crew
from kiro_crew import consolidation_gate
from kiro_crew.messaging.link import telemetry_channel_of
from kiro_crew.platform.governance_profiles import resolve_active_scope
from kiro_crew.sel import _infer_source
from kiro_crew.testing.wait import default_timeout

#: One worker runs the module: its cases share one child interpreter (``fresh_readers``).
pytestmark = pytest.mark.xdist_group("consolidation_gate_keys")

_LANES = ("_consolidate-2", "_consolidate-8")
_SRC = os.path.dirname(os.path.dirname(os.path.abspath(kiro_crew.__file__)))


def test_off_there_is_main_s_one_key(monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    assert consolidation_gate.keys() == ("_consolidate",)


def test_on_every_lane_has_a_key(monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    assert consolidation_gate.keys() == consolidation_gate.CONSOLIDATE_KEYS
    assert len(consolidation_gate.keys()) == consolidation_gate.CONSOLIDATION_LANES


@pytest.mark.parametrize("key", _LANES)
def test_off_a_lane_key_reads_as_on_main(monkeypatch, key) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    # MAIN_BASE value: [telemetry_channel_of(k), _infer_source(k)] for _consolidate-2/-8
    assert [telemetry_channel_of(key), _infer_source(key)] == ["other", "slack"]
    # MAIN_BASE value: governance_profiles.resolve_active_scope(k) is None
    assert resolve_active_scope(key) is None


@pytest.mark.parametrize("key", _LANES)
def test_on_a_lane_key_is_the_consolidation_session(monkeypatch, key) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    assert telemetry_channel_of(key) == "consolidation"
    assert _infer_source(key) == "background"
    profile = resolve_active_scope(key)
    assert profile is not None and profile.name == "_deny_all:background"


def test_the_first_key_reads_the_same_either_way(monkeypatch) -> None:
    off = [telemetry_channel_of("_consolidate"), _infer_source("_consolidate")]
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    assert [telemetry_channel_of("_consolidate"), _infer_source("_consolidate")] == off
    assert off == ["consolidation", "background"]


@pytest.mark.parametrize("fabric", ["0", "1"])
def test_the_lane_keys_are_stateless_only_on(monkeypatch, fabric) -> None:
    """On, every consolidation lane's key keeps no conversation, as ``_consolidate``
    does; off the set is main's ``{"_consolidate"}``."""
    from unittest.mock import MagicMock

    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.session import SessionManager

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    mgr = SessionManager(KiroCrewConfig(), provider_factory=MagicMock())
    allocation = mgr._allocation_deps().constants.stateless_keys
    lifecycle = mgr._lifecycle_deps().constants().stateless_keys
    want = (
        frozenset(consolidation_gate.CONSOLIDATE_KEYS)
        if fabric == "1"
        else frozenset({"_consolidate"})
    )
    assert allocation == lifecycle == want


# Each reader called once for a lane key with no gate loaded; the child notes its answer
# and whether ``consolidation_gate`` got loaded.
_READERS = {
    "sel._infer_source": "from kiro_crew.sel import _infer_source as f; a = f(k)",
    "link.telemetry_channel_of": "from kiro_crew.messaging.link import telemetry_channel_of as f; a = f(k)",
    "governance_profiles.resolve_active_scope": (
        "from kiro_crew.platform.governance_profiles import resolve_active_scope as f; "
        "p = f(k); a = None if p is None else p.name"
    ),
}
# MAIN_BASE value: [_infer_source(k), telemetry_channel_of(k), resolve_active_scope(k)]
# for k = "_consolidate-2", each in a fresh interpreter
_MAIN_ANSWER = {
    "sel._infer_source": "slack",
    "link.telemetry_channel_of": "other",
    "governance_profiles.resolve_active_scope": None,
}


# Off first: nothing has loaded the gate yet. Then each case starts with the gate's module
# and its name on the package gone, as in an interpreter that never imported it.
_CHILD = """
import json, os, sys
import kiro_crew
gate, k, got = "kiro_crew.consolidation_gate", "_consolidate-2", {}
for fabric in "01":
    os.environ["KIROCREW_RUNTIME_FABRIC"] = fabric
    for name, code in json.loads(sys.argv[1]).items():
        sys.modules.pop(gate, None)
        vars(kiro_crew).pop("consolidation_gate", None)
        ns = {"k": k}
        exec(code, ns)
        got[f"{name} {fabric}"] = {"answer": ns["a"], "gate": gate in sys.modules}
print(json.dumps(got))
"""


@pytest.fixture(scope="module")
def fresh_readers(tmp_path_factory) -> dict:
    """What each reader answered with the fabric off (``0``) and on (``1``)."""
    home = tmp_path_factory.mktemp("home")
    env = {**os.environ, "KIROCREW_HOME": str(home), "KIROCREW_RUNTIME_FABRIC": "0"}
    # The child imports the same tree this test imported, never an installed copy.
    env["PYTHONPATH"] = os.pathsep.join([_SRC, env.get("PYTHONPATH", "")])
    done = subprocess.run(
        [sys.executable, "-c", _CHILD, json.dumps(_READERS)],
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=default_timeout(),
        check=True,
    )
    return json.loads(done.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("reader", sorted(_READERS))
def test_off_a_lane_key_reader_does_not_load_the_gate(fresh_readers, reader) -> None:
    """Off, the switch is read before the gate is imported: main's answer, and
    ``consolidation_gate`` stays unloaded, as on main."""
    assert fresh_readers[f"{reader} 0"] == {"answer": _MAIN_ANSWER[reader], "gate": False}


_ON_ANSWER = {
    "sel._infer_source": "background",
    "link.telemetry_channel_of": "consolidation",
    "governance_profiles.resolve_active_scope": "_deny_all:background",
}


@pytest.mark.parametrize("reader", sorted(_READERS))
def test_on_a_lane_key_reader_answers_the_consolidation_session(fresh_readers, reader) -> None:
    assert fresh_readers[f"{reader} 1"] == {"answer": _ON_ANSWER[reader], "gate": True}
