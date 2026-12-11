"""Tests for the boot_platform call in the cron child launcher preamble.

The preamble in ``cron_script.run_script_sandboxed`` must install a ``PlatformContext``;
without one a non-standalone child fails closed at its first platform-aware call.

Every test drives the REAL launcher: a child script calling ``boot_platform`` itself
would only re-prove library behavior pinned elsewhere.

Must be runnable with ``--noconftest`` (no hypothesis dependency).
"""

from __future__ import annotations

import importlib.metadata
import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from governance_distribution_helpers import _doc, _sign

from kiro_crew.cron_script import run_script_sandboxed
from kiro_crew.platform import PROFILE_ENTERPRISE
from kiro_crew.platform.discovery import PLUGIN_GROUP
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# Four cases start a real launcher interpreter (D8). Each launch is the subject,
# so it cannot share one child; keep them on one worker so the cold starts never
# overlap, like the other cron-child spawn suites.
pytestmark = pytest.mark.xdist_group(name="subprocess_spawn")


@pytest.fixture(autouse=True)
def _cron_home(tmp_path, monkeypatch):
    """Point ``config_dir()`` at a test-owned home.

    ``config_dir()`` resolves from ``KIROCREW_HOME``, not ``Path.home``. Set here so
    that under ``--noconftest`` it is not the developer's real ``~/.kiro``.
    """
    home = tmp_path / "kirocrew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    crons = home / "crons"
    crons.mkdir()
    return crons


def _write_cron_script(crons_dir: Path, code: str) -> str:
    script = crons_dir / "boot_probe.py"
    script.write_text(code, newline="\n")
    return str(script)


@pytest.fixture
def _spawns_real_child(monkeypatch):
    """Let the two end-to-end cases actually spawn, on any host.

    ``wrap_argv`` fails closed on hosts with no OS sandbox backend, which is every CI
    runner. Bypass it, and put ``src/`` on ``PYTHONPATH`` so the child can import
    ``kiro_crew`` from a checkout.
    """
    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    existing = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv("PYTHONPATH", src_dir + (os.pathsep + existing if existing else ""))
    monkeypatch.setattr("kiro_crew.cron_script.wrap_argv", lambda argv, **k: (list(argv), None))


_STOP = "stop before spawn"


def _capture_launcher(script_path: str) -> str:
    """Return the launcher source ``run_script_sandboxed`` would have spawned.

    Intercepts at ``wrap_argv``, the last seam before the spawn, and raises to stop
    there; only ``SandboxUnavailableError`` is special-cased, so this one propagates.
    """
    captured: dict[str, str] = {}

    def _capture(argv, **kwargs):
        captured["launcher"] = Path(argv[1]).read_text()
        raise RuntimeError(_STOP)

    with patch("kiro_crew.cron_script.wrap_argv", _capture):
        with pytest.raises(RuntimeError, match=_STOP):
            run_script_sandboxed(script_path + ":run", "job-id")

    assert "launcher" in captured, "wrap_argv was never reached"
    return captured["launcher"]


def _child_profile(monkeypatch, profile: str) -> None:
    """Resolve ``profile`` in the CHILD only.

    Setting ``KIROCREW_PROFILE`` on the test process itself would make the
    PARENT's own ``current_context()`` fail closed long before it spawns
    anything, so the override goes on the child env the launcher builds.
    """
    from kiro_crew import cron_script

    real = cron_script._clean_cron_env

    def _with_profile() -> dict[str, str]:
        env = real()
        env["KIROCREW_PROFILE"] = profile
        return env

    monkeypatch.setattr(cron_script, "_clean_cron_env", _with_profile)


class TestLauncherPreambleOrdering:
    """The boot must be in the launcher, and ordered against its neighbours.

    After the ``ScriptContext`` import, its import-time platform touches are unbooted;
    before the ``sys.path`` strip, a stray module in the temp dir could shadow stdlib.
    """

    def _launcher(self, crons_dir) -> str:
        script_path = _write_cron_script(crons_dir, "def run(ctx):\n    pass\n")
        return _capture_launcher(script_path)

    def test_launcher_boots_the_platform(self, _cron_home):
        launcher = self._launcher(_cron_home)
        assert "from kiro_crew.platform.bootstrap import boot_platform" in launcher
        assert "boot_platform(KiroCrewConfig.load())" in launcher

    def test_boot_is_after_syspath_strip_and_before_scriptcontext(self, _cron_home):
        launcher = self._launcher(_cron_home)
        strip = launcher.index("sys.path[:] = [p for p in sys.path")
        boot = launcher.index("boot_platform(KiroCrewConfig.load())")
        script_context = launcher.index("from kiro_crew.cron_script import ScriptContext")
        assert strip < boot < script_context, (
            "boot_platform must run after the sys.path strip and before the "
            f"ScriptContext import (strip={strip}, boot={boot}, ctx={script_context})"
        )


class TestChildArrivesBooted:
    """End-to-end through the launcher: the child must arrive BOOTED.

    ``current_context()`` lazily composes a standalone default, so a context always
    exists; ``_BOOTED`` is set only by a real ``boot_platform``.
    """

    PROBE = (
        "import json\n"
        "def run(ctx):\n"
        "    from kiro_crew.platform import bootstrap\n"
        "    from kiro_crew.platform.context import current_context\n"
        "    raise SystemExit(\n"
        "        json.dumps(\n"
        "            {'booted': bootstrap._BOOTED, 'profile': current_context().profile}\n"
        "        )\n"
        "    )\n"
    )

    def test_user_code_sees_a_booted_platform(self, _cron_home, _spawns_real_child):
        script_path = _write_cron_script(_cron_home, self.PROBE)
        result = run_script_sandboxed(script_path + ":run", "job-id", timeout=60)

        # SystemExit(str) exits non-zero with the payload on stderr, which is the
        # one channel the launcher does not reshape into its own JSON envelope.
        assert result["status"] == "error"
        # The reason ends with its stderr tail, a blank line, then a ``Next:`` step.
        output = result["error"].split("\n\nNext: ", 1)[0]
        payload = json.loads(output.strip().splitlines()[-1])
        assert payload["booted"] is True, (
            "the cron child reached user code with an un-booted platform: the "
            "context was lazily defaulted, not composed by boot_platform"
        )
        assert payload["profile"] == "standalone"


class TestNonStandaloneFailsAtLaunchNotMidScript:
    """WHERE a non-standalone child fails: in the preamble, before user code runs.

    With no companion installed, enterprise composition fails closed either way. The
    sentinel is a FILE: a child failing inside user code exits 0 and drops stderr.
    """

    def test_boot_failure_precedes_user_code(
        self, _cron_home, _spawns_real_child, monkeypatch, tmp_path
    ):
        _child_profile(monkeypatch, PROFILE_ENTERPRISE)
        # The child reads the host's real entry points, so a companion installed on
        # this host would compose there. An empty allowlist admits none, so the
        # enterprise boot fails closed on every host. Exactly one companion reaches
        # admission and raises the PluginAdmissionError subclass; none, or more
        # than one, raises PlatformCompositionError before admission runs.
        (_cron_home.parent / "admission_policy.json").write_text(
            json.dumps({"mode": "enforce", "approved": []}), encoding="utf-8"
        )
        expected = (
            "PluginAdmissionError"
            if len(importlib.metadata.entry_points(group=PLUGIN_GROUP)) == 1
            else "PlatformCompositionError"
        )
        sentinel = tmp_path / "user-code-ran"
        script_path = _write_cron_script(
            _cron_home,
            "def run(ctx):\n"
            f"    open({str(sentinel)!r}, 'w').close()\n"
            "    from kiro_crew.platform.context import current_context\n"
            "    current_context()\n",
        )
        result = run_script_sandboxed(script_path + ":run", "job-id", timeout=60)

        assert result["status"] == "error"
        assert not sentinel.exists(), (
            "user code ran before the platform was composed -- the child reached "
            "the script body and only then failed closed, so the failure is "
            "blamed on the script instead of the missing platform"
        )
        assert expected in result["error"], (
            "expected the preamble's fail-closed traceback; the class name only "
            f"reaches the operator via stderr. Got: {result['error'][:300]!r}"
        )


@pytest.mark.parametrize("profile", ["standalone", PROFILE_ENTERPRISE])
def test_launcher_is_profile_independent(_cron_home, monkeypatch, profile):
    """The preamble boots unconditionally -- the profile only decides the outcome.

    A conditional boot would miss every profile its predicate failed to name.
    """
    _child_profile(monkeypatch, profile)
    script_path = _write_cron_script(_cron_home, "def run(ctx):\n    pass\n")
    assert "boot_platform(KiroCrewConfig.load())" in _capture_launcher(script_path)


def test_launcher_restores_only_gateway_policy_markers(_cron_home, monkeypatch):
    from kiro_crew.platform import policy_distribution as pd
    from kiro_crew.platform.enterprise_policy_fetch import PROFILE_PIN_ENV

    monkeypatch.setattr(pd, "central_ceiling_installed", lambda: True)
    monkeypatch.setattr(pd, "effective_max_cache_age", lambda: 3600)
    monkeypatch.setenv(PROFILE_PIN_ENV, "test-profile")
    monkeypatch.setenv(pd.POLICY_URL_ENV, "https://policy.example/source")
    monkeypatch.setenv(pd.POLICY_HEADERS_ENV, "test-policy-header")
    script = _write_cron_script(_cron_home, "def run(ctx):\n    pass\n")

    launcher = _capture_launcher(script)

    assert "'KIROCREW_POLICY_CACHE_ONLY': '1'" in launcher
    assert "'KIROCREW_POLICY_MAX_CACHE_AGE_SECS': '3600'" in launcher
    assert "'KIROCREW_POLICY_PROFILE_PIN': 'test-profile'" in launcher
    assert "policy.example" not in launcher
    assert "test-policy-header" not in launcher


def test_launcher_does_not_invent_a_central_policy(_cron_home, monkeypatch):
    from kiro_crew.platform import policy_distribution as pd

    monkeypatch.setattr(pd, "central_ceiling_installed", lambda: False)
    script = _write_cron_script(_cron_home, "def run(ctx):\n    pass\n")

    assert "KIROCREW_POLICY_CACHE_ONLY" not in _capture_launcher(script)


@pytest.mark.parametrize("cache_present", [True, False])
def test_centrally_governed_script_boots_from_cache(
    _cron_home, _spawns_real_child, monkeypatch, cache_present
):
    """The real cron launcher must carry the gateway's ceiling into its child."""
    from kiro_crew.platform import policy_distribution as pd

    monkeypatch.setattr(pd, "central_ceiling_installed", lambda: True)
    monkeypatch.setattr(pd, "effective_max_cache_age", lambda: 3600)
    monkeypatch.setenv(pd.POLICY_URL_ENV, "https://policy.example/source")
    admission = _cron_home.parent / "admission_policy.json"
    admission.write_text(
        json.dumps(
            {"require_policy_signature": True, "trust_keys": {"fleet-control": "trust-key"}}
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("KIROCREW_ADMISSION_POLICY", str(admission))
    if cache_present:
        doc = _sign(_doc("fleet-control"), "trust-key")
        pd.write_cache(json.dumps(doc).encode("utf-8"), source="https://policy.example/source")
    script = _write_cron_script(
        _cron_home,
        "import os\n"
        "def run(ctx):\n"
        "    from kiro_crew.platform.context import current_context\n"
        "    from kiro_crew.cron_script import Report\n"
        "    assert current_context().governance.signature_state == 'verified'\n"
        "    assert 'KIROCREW_POLICY_URL' not in os.environ\n"
        "    raise Report('signed policy loaded')\n",
    )

    result = run_script_sandboxed(script + ":run", "job-policy", timeout=FALLBACK_TIMEOUT_SECS)

    if cache_present:
        assert result == {"status": "report", "message": "signed policy loaded"}
    else:
        assert result["status"] == "error"
        assert "cache-only policy resolution found no cached ceiling" in result["error"]
