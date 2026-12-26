"""The lend's by-consent check reads a host-owned boot record, and the boot's pod config
write holds the config write lock (#57207).

1. With the preview off the lend answers only a pod whose running gateway booted in
   ``host_login``. That answer comes from ``run/pod-sign-in-<name>`` in the host's data
   home, which the pod's sandbox masks, bound to the gateway's pid and start identity,
   never from ``<pod home>/pod-sign-in``, which code in the pod can rewrite.
2. ``write_pod_config_flags`` / ``clear_pod_config_flags`` read, record and publish the
   pod's ``config.json`` under the sidecar lock ``kirocrew config set`` takes, so a
   ``config set`` cannot land between the read and the publish and be lost.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest

from kiro_crew.config.loader_document import try_config_write_lock
from kiro_crew.dashboard.handlers import pod_host_sign_in as handler
from kiro_crew.pod import sign_in as pod_sign_in

_has_start_id = pytest.mark.skipif(
    pod_sign_in.os.name != "posix", reason="the lend runs on linux and darwin only"
)


@_has_start_id
class TestTheHostOwnedBootRecord:
    def test_the_record_answers_only_the_process_that_wrote_it(self, tmp_path: Path) -> None:
        pod_sign_in.record_boot(str(tmp_path), "demo", "host_login")
        record = tmp_path / "run" / "pod-sign-in-demo"
        assert record.read_text().split()[:2] == ["host_login", str(os.getpid())]
        assert pod_sign_in.booted_mode(tmp_path, "demo", os.getpid()) == "host_login"
        # Another pid (an earlier boot's record after a restart) answers nothing.
        assert pod_sign_in.booted_mode(tmp_path, "demo", os.getpid() + 1) is None
        # The same pid with another start identity (a reused pid) answers nothing.
        mode, pid, _started = record.read_text().split()
        record.write_text(f"{mode} {pid} 1\n")
        assert pod_sign_in.booted_mode(tmp_path, "demo", os.getpid()) is None

    def test_a_withdrawn_or_missing_record_answers_nothing(self, tmp_path: Path) -> None:
        assert pod_sign_in.booted_mode(tmp_path, "demo", os.getpid()) is None
        pod_sign_in.record_boot(str(tmp_path), "demo", "host_login")
        pod_sign_in.withdraw_boot(str(tmp_path), "demo")
        assert pod_sign_in.booted_mode(tmp_path, "demo", os.getpid()) is None

    def test_no_host_home_records_nothing(self, tmp_path: Path) -> None:
        from kiro_crew.pod.runtime import PodError

        with pytest.raises(PodError):
            pod_sign_in.record_boot("", "demo", "host_login")
        with pytest.raises(PodError):
            pod_sign_in.record_boot("relative/home", "demo", "host_login")

    def test_the_lend_ignores_the_record_in_the_pod_home(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Code in the pod rewrote its own record: the lend still answers nothing."""
        host = tmp_path / "host"
        host.mkdir()
        pod_home = tmp_path / "pods" / "demo"
        pod_home.mkdir(parents=True)
        pod_sign_in.record_applied(pod_home, "host_login")
        monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pods"))
        monkeypatch.setattr("kiro_crew.config.paths.config_dir", lambda: host)
        assert handler._booted_mode("demo", os.getpid()) is None
        pod_sign_in.record_boot(str(host), "demo", "host")
        assert handler._booted_mode("demo", os.getpid()) == "host"
        pod_sign_in.record_boot(str(host), "demo", "host_login")
        assert handler._booted_mode("demo", os.getpid()) == "host_login"


def _lock_free_elsewhere(home: Path) -> bool:
    """Whether another thread could take the pod config's write lock right now."""
    taken: list[bool] = []

    def _probe() -> None:
        with try_config_write_lock(home / "config.json") as ok:
            taken.append(ok)

    t = threading.Thread(target=_probe)
    t.start()
    t.join(10)
    return taken == [True]


class TestThePodConfigWriteHoldsTheLock:
    def test_the_read_record_and_publish_happen_under_the_lock(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home = tmp_path / "pod"
        home.mkdir()
        (home / "config.json").write_text(json.dumps({"agent": {"kas_api_key_first": False}}))
        seen: list[tuple[str, bool]] = []
        real_record = pod_sign_in._write_flags_record
        real_publish = pod_sign_in._publish_pod_config

        def _record(*a, **k):
            seen.append(("record", _lock_free_elsewhere(home)))
            return real_record(*a, **k)

        def _publish(*a, **k):
            seen.append(("publish", _lock_free_elsewhere(home)))
            return real_publish(*a, **k)

        monkeypatch.setattr(pod_sign_in, "_write_flags_record", _record)
        monkeypatch.setattr(pod_sign_in, "_publish_pod_config", _publish)
        assert pod_sign_in.write_pod_config_flags(home) is True
        assert pod_sign_in.clear_pod_config_flags(home) is True
        assert seen and all(free is False for _step, free in seen), seen
        assert {step for step, _free in seen} == {"record", "publish"}
        assert _lock_free_elsewhere(home) is True
