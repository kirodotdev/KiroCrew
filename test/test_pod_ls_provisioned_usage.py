"""``provisioned`` on each ``pod ls --json`` row, and ``usage`` behind ``--usage``.

An app that lists pods must tell a pod whose checkout is built from one that is not
without probing the checkout itself, so every row carries ``provisioned``: the same
``has_venv`` and ``has_dist`` the verbs check, on the checkout the pod's env file pins,
and ``null`` when no checkout is pinned and there. ``usage`` costs a service-manager
query, so only ``--usage`` adds it: on Linux one ``systemctl --user show`` over every
listed unit, ``null`` where a pod has no readout. The bare ``--json`` output stays an
array and the ``--orphans`` document keeps its two keys. The fixtures come from
``pod_helpers.py``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest
from pod_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _cp,
    _fake_node_toolchain,
    _isolate_pod_host_state,
    _ready_worktree,
    _systemd_backend,
)

from kiro_crew.pod import cli as pod_cli
from kiro_crew.pod import provision as prov
from kiro_crew.pod import read_json
from kiro_crew.pod import runtime as rt
from kiro_crew.pod.config import PodConfig

_USAGE_KEYS = {"memory_current", "memory_max", "cpu_usage_nsec", "tasks_current", "invocation_id"}


@pytest.fixture
def plane(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PodConfig:
    """Three running pods: ``alpha`` pinned to a checkout, ``beta`` unpinned and
    ``gamma`` pinned to a checkout that is gone, with every other probe answered."""
    monkeypatch.setenv("KIROCREW_POD_WORKTREES_ROOT", str(tmp_path / "wts"))
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pods"))
    monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(tmp_path / "env"))
    monkeypatch.setattr(rt, "active_names", lambda cfg: {"alpha", "beta", "gamma"})
    monkeypatch.setattr(rt, "derive_port", lambda cfg, n: 7811)
    monkeypatch.setattr(rt, "health", lambda cfg, n, p, timeout=3: 200)
    monkeypatch.setattr(rt, "IS_LINUX", True)
    cfg = PodConfig.load()
    cfg.pods_dir.mkdir(parents=True)
    alpha = _ready_worktree(tmp_path / "wts", "alpha")
    rt.write_env_file(cfg, "alpha", {"CHECKOUT": str(alpha)})
    rt.write_env_file(cfg, "gamma", {"CHECKOUT": str(tmp_path / "wts" / "gamma")})
    return cfg


@pytest.fixture
def probes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Path]]:
    """``has_venv`` and ``has_dist`` as recorders: a venv is built, a dist is not."""
    asked: list[tuple[str, Path]] = []

    def _venv(checkout: Path, **_kw: object) -> bool:
        asked.append(("venv", checkout))
        return True

    def _dist(checkout: Path) -> bool:
        asked.append(("dist", checkout))
        return False

    monkeypatch.setattr(prov, "has_venv", _venv)
    monkeypatch.setattr(prov, "has_dist", _dist)
    return asked


class _Systemctl:
    """``rt.systemctl`` as a recorder answering a fixed ``show``."""

    def __init__(self, result: object = None, error: BaseException | None = None) -> None:
        self.calls: list[tuple[tuple[str, ...], int]] = []
        self.result = result if result is not None else _cp()
        self.error = error

    def __call__(self, *args: str, timeout: int = 15) -> object:
        self.calls.append((args, timeout))
        if self.error is not None:
            raise self.error
        return self.result


def _ls(cfg: PodConfig, capsys, **flags: bool) -> object:
    pod_cli._ls(cfg, argparse.Namespace(json=True, **flags))
    return json.loads(capsys.readouterr().out)


def _show(cfg: PodConfig, **blocks: dict[str, str]) -> str:
    """``systemctl show`` text: one block per pod, in the order given."""
    text = []
    for name, props in blocks.items():
        lines = [f"Id={rt.pod_unit(cfg, name)}"] + [f"{k}={v}" for k, v in props.items()]
        text.append("\n".join(lines))
    return "\n\n".join(text) + "\n"


class TestProvisioned:
    def test_each_row_carries_the_verbs_checks_on_its_pinned_checkout(
        self, plane: PodConfig, probes: list[tuple[str, Path]], tmp_path: Path, capsys
    ) -> None:
        rows = _ls(plane, capsys)
        assert [(r["name"], r["provisioned"]) for r in rows] == [
            ("alpha", {"venv": True, "dist": False}),
            ("beta", None),
            ("gamma", None),
        ]
        checkout = tmp_path / "wts" / "alpha"
        assert probes == [("venv", checkout), ("dist", checkout)]

    def test_a_checkout_that_is_built_reads_built(
        self, plane: PodConfig, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        monkeypatch.setattr(prov, "has_venv", lambda checkout, **_kw: True)
        monkeypatch.setattr(prov, "has_dist", lambda checkout: True)
        rows = _ls(plane, capsys)
        assert rows[0]["provisioned"] == {"venv": True, "dist": True}

    def test_an_unreadable_pin_names_no_checkout(
        self, plane: PodConfig, monkeypatch: pytest.MonkeyPatch, probes: list
    ) -> None:
        monkeypatch.setattr(
            read_json, "pin", lambda cfg, n: {"pin": read_json.PIN_UNREADABLE, "checkout": None}
        )
        assert read_json.provisioned(plane, "alpha") is None
        assert probes == []

    def test_a_probe_that_raises_reads_unknown(
        self, plane: PodConfig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _boom(checkout: Path, **_kw: object) -> bool:
            raise OSError("permission denied")

        monkeypatch.setattr(prov, "has_venv", _boom)
        assert read_json.provisioned(plane, "alpha") is None

    def test_the_real_checks_run_on_a_pinned_checkout(self, plane: PodConfig) -> None:
        """No recorder: the row answers what the provisioning module itself answers."""
        checkout = Path(read_json.pin(plane, "alpha")["checkout"] or "")
        assert read_json.provisioned(plane, "alpha") == {
            "venv": prov.has_venv(checkout),
            "dist": prov.has_dist(checkout),
        }


class TestUsage:
    def test_without_the_flag_no_row_carries_it_and_nothing_is_asked(
        self, plane: PodConfig, monkeypatch: pytest.MonkeyPatch, probes: list, capsys
    ) -> None:
        monkeypatch.setattr(
            rt, "systemctl", lambda *a, **k: pytest.fail("ls --json asked the service manager")
        )
        rows = _ls(plane, capsys)
        assert all("usage" not in r for r in rows)
        assert _ls(plane, capsys, orphans=True)["pods"] == rows

    def test_one_query_pairs_each_block_by_its_unit(
        self, plane: PodConfig, monkeypatch: pytest.MonkeyPatch, probes: list, capsys
    ) -> None:
        """Blocks come back in any order, a foreign one is ignored and a pod that
        printed none reads ``null``; a counter whose accounting is off, ``[not set]``,
        ``infinity`` and the all-ones value are never measurements."""
        text = _show(
            plane,
            beta={
                "MemoryAccounting": "no",
                "MemoryCurrent": "999",
                "MemoryMax": "8589934592",
                "CPUAccounting": "yes",
                "CPUUsageNSec": "[not set]",
                "TasksCurrent": "18446744073709551615",
                "InvocationID": "",
            },
            alpha={
                "MemoryAccounting": "yes",
                "MemoryCurrent": "123456",
                "MemoryMax": "infinity",
                "CPUAccounting": "yes",
                "CPUUsageNSec": "4567",
                "TasksCurrent": "7",
                "InvocationID": "0f3c",
            },
            stranger={"MemoryAccounting": "yes", "MemoryCurrent": "1"},
        )
        show = _Systemctl(_cp(stdout=text))
        monkeypatch.setattr(rt, "systemctl", show)
        rows = {r["name"]: r for r in _ls(plane, capsys, usage=True)}
        assert rows["alpha"]["usage"] == {
            "memory_current": 123456,
            "memory_max": None,
            "cpu_usage_nsec": 4567,
            "tasks_current": 7,
            "invocation_id": "0f3c",
        }
        assert rows["beta"]["usage"] == {
            "memory_current": None,
            "memory_max": 8589934592,
            "cpu_usage_nsec": None,
            "tasks_current": None,
            "invocation_id": None,
        }
        assert rows["gamma"]["usage"] is None
        [(argv, timeout)] = show.calls
        units = [rt.pod_unit(plane, n) for n in ("alpha", "beta", "gamma")]
        assert argv[0] == "show" and list(argv[1:4]) == units
        assert list(argv[4:]) == [x for p in read_json._USAGE_PROPS for x in ("-p", p)]
        assert timeout == read_json._USAGE_TIMEOUT_SECS

    @pytest.mark.parametrize(
        "show",
        [
            _Systemctl(error=rt.PodError("the user manager did not answer")),
            _Systemctl(error=OSError("no such file")),
            _Systemctl(_cp(returncode=1, stderr="Failed to connect to bus")),
        ],
        ids=["refused", "unrunnable", "nonzero"],
    )
    def test_a_query_that_fails_reads_null_on_every_row(
        self,
        plane: PodConfig,
        monkeypatch: pytest.MonkeyPatch,
        probes: list,
        capsys,
        show: _Systemctl,
    ) -> None:
        show.calls.clear()
        monkeypatch.setattr(rt, "systemctl", show)
        rows = _ls(plane, capsys, usage=True)
        assert [r["usage"] for r in rows] == [None, None, None]
        assert len(show.calls) == 1

    @pytest.mark.parametrize("host", ["macos", "windows"])
    def test_off_linux_every_row_reads_null_and_nothing_is_asked(
        self,
        plane: PodConfig,
        monkeypatch: pytest.MonkeyPatch,
        probes: list,
        capsys,
        host: str,
    ) -> None:
        monkeypatch.setattr(rt, "IS_LINUX", False)
        monkeypatch.setattr(rt, "IS_MACOS", host == "macos")
        monkeypatch.setattr(rt, "IS_WINDOWS", host == "windows")
        monkeypatch.setattr(
            rt, "systemctl", lambda *a, **k: pytest.fail("usage asked systemd off Linux")
        )
        assert read_json.usage(plane, ["alpha", "beta"]) == {}

    def test_no_pods_asks_nothing(self, plane: PodConfig, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(rt, "systemctl", lambda *a, **k: pytest.fail("asked for no pod"))
        assert read_json.usage(plane, []) == {}


class TestShape:
    """The bare output is an array of rows, ``--orphans`` the ``{pods, orphans}``
    document, and ``--usage`` changes neither: it only adds a key to each row."""

    @pytest.fixture
    def answered(
        self, plane: PodConfig, monkeypatch: pytest.MonkeyPatch, probes: list
    ) -> PodConfig:
        (plane.pod_root / "left-behind").mkdir(parents=True)
        text = _show(plane, alpha={"MemoryAccounting": "yes", "MemoryCurrent": "42"})
        monkeypatch.setattr(rt, "systemctl", _Systemctl(_cp(stdout=text)))
        return plane

    def test_the_bare_form_is_an_array_with_and_without_usage(
        self, answered: PodConfig, capsys
    ) -> None:
        bare = _ls(answered, capsys)
        with_usage = _ls(answered, capsys, usage=True)
        assert isinstance(bare, list) and isinstance(with_usage, list)
        assert [r["name"] for r in bare] == ["alpha", "beta", "gamma"]
        base = {
            "name",
            "port",
            "health",
            "memory",
            "cpu",
            "unit",
            "home",
            "provisioned",
            "sign_in",
            "sign_in_problem",
        }
        assert all(set(r) == base for r in bare)
        assert all(set(r) == base | {"usage"} for r in with_usage)
        assert [{k: v for k, v in r.items() if k != "usage"} for r in with_usage] == bare
        assert set(with_usage[0]["usage"]) == _USAGE_KEYS
        assert with_usage[0]["usage"]["memory_current"] == 42

    def test_the_orphans_document_keeps_its_keys_with_and_without_usage(
        self, answered: PodConfig, capsys
    ) -> None:
        bare = _ls(answered, capsys)
        doc = _ls(answered, capsys, orphans=True)
        doc_usage = _ls(answered, capsys, orphans=True, usage=True)
        for document in (doc, doc_usage):
            assert isinstance(document, dict) and set(document) == {"pods", "orphans"}
            assert [o["name"] for o in document["orphans"]] == ["left-behind"]
        assert doc["pods"] == bare
        assert [r["name"] for r in doc_usage["pods"]] == ["alpha", "beta", "gamma"]
        assert all("usage" in r for r in doc_usage["pods"])


def test_the_parser_takes_usage() -> None:
    from kiro_crew import cli_parser_admin

    parser = argparse.ArgumentParser()
    cli_parser_admin.register_pod_parser(parser.add_subparsers(dest="command"))
    args = parser.parse_args(["pod", "ls", "--json", "--usage", "--orphans"])
    assert (args.json, args.usage, args.orphans) == (True, True, True)
    assert parser.parse_args(["pod", "ls"]).usage is False
