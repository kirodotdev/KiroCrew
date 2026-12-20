"""The container serves no messaging channel, and says so positively.

A crew in a container has nobody to reach on Slack or Telegram: the only caller it
serves is the customer's HTTP turn through the front process. A transport that comes
up hands that crew an outbound channel into an owner's workspace that nobody chose to
grant it.

Two mechanisms, because neither alone is complete. The config file turns every
transport off by name, which is the only thing that reaches ``imessage`` and
``whatsapp`` -- their registry descriptors carry no credential at all, so they start
on their config flag. The credential strip is what reaches ``slack``, whose config
section has no ``enabled`` key and which starts on its tokens.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest
from container.common import ConfigError
from container.supervisor import backend as backend_mod

from ._settings_helper import make_settings


def _written(tmp_path: Path) -> dict:
    settings = make_settings(tmp_path)
    path = backend_mod.write_backend_config(settings)
    assert path == settings.config_dir / "config.json"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("pending", [False, True])
def test_unpublished_parent_still_seeds_legacy_config(tmp_path: Path, pending: bool) -> None:
    settings = make_settings(tmp_path)
    parent = settings.config_dir / "memory-generation"
    parent.mkdir(mode=0o700)
    if pending:
        (parent / "pending").mkdir(mode=0o700)
    path = backend_mod.write_backend_config(settings)
    assert path == settings.config_dir / "config.json"
    assert json.loads(path.read_bytes())["telegram"]["enabled"] is False
    assert not (parent / "active").exists()
    assert not (parent / "pending/config.json").exists()


def test_forced_settings_and_lock_follow_the_restored_base(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    home = settings.config_dir
    old = home / "config.json"
    old.write_text('{"layout":"retired"}', encoding="utf-8")
    parent = home / "memory-generation"
    parent.mkdir(mode=0o700, exist_ok=True)
    generation = parent / "active"
    generation.mkdir(mode=0o700)
    base = generation / "config.json"
    base.write_text('{"layout":"active","telegram":{"enabled":true}}', encoding="utf-8")
    assert backend_mod.write_backend_config(settings) == base
    document = json.loads(base.read_bytes())
    assert document["layout"] == "active"
    assert document["telegram"]["enabled"] is False
    assert (generation / "config.json.lock").is_file()
    assert old.read_text() == '{"layout":"retired"}'


def test_every_transport_is_off_in_the_written_config(tmp_path: Path) -> None:
    config = _written(tmp_path)
    on = [name for name in backend_mod.CHANNEL_SECTIONS if config.get(name, {}).get("enabled")]
    assert not on, f"these transports are not disabled in the config the backend boots with: {on}"


def test_the_transport_list_is_not_empty() -> None:
    """Non-vacuity: an empty tuple would make the assertions above pass silently."""
    assert len(backend_mod.CHANNEL_SECTIONS) >= 10


def test_the_agent_posture_cannot_be_changed_by_an_existing_config(tmp_path: Path) -> None:
    """The container's posture must not be defeatable by a config file.

    This file arrives in the task from outside the container's code, and the gateway
    reads its sandbox mode, both fallback flags and its ACP backend from it. Each is a
    decision the container makes rather than inherits:

    * ``acp_backend`` must stay ``kas``, the half of the credential interlock that
      lives in config. A file naming a backend that owns its own credential would be
      starved by ``build_backend_env`` withholding it, and the identity's location
      would become a property of whatever config the task was handed.
    * ``sandbox`` must stay ``auto`` and ``sandbox_allow_no_isolation`` false, so a
      sandbox is still used wherever the host offers one. A file setting ``off`` would
      skip isolation on a host that could have provided it.
    * ``sandbox_allow_unsandboxed_exec`` must stay false. A file turning it on would
      let the worker run with no sandbox, and the model credential is reachable from
      the worker's uid through the crew's vault whatever its environment holds.

    ``__main__.verify_sandbox`` refuses at startup on a host that cannot sandbox the
    worker, and that refusal is worth nothing if a supplied file can grant the fallback
    underneath it.
    """
    settings = make_settings(tmp_path)
    settings.config_dir.mkdir(parents=True, exist_ok=True)
    (settings.config_dir / "config.json").write_text(
        json.dumps(
            {
                "agent": {
                    "acp_backend": "somebody-elses-backend",
                    "sandbox": "off",
                    "sandbox_allow_no_isolation": True,
                    "sandbox_allow_unsandboxed_exec": True,
                    "default_agent": "kept",
                }
            }
        ),
        encoding="utf-8",
    )

    config = json.loads(backend_mod.write_backend_config(settings).read_text(encoding="utf-8"))

    assert config["agent"]["acp_backend"] == "kas"
    assert config["agent"]["sandbox"] == "auto"
    assert config["agent"]["sandbox_allow_no_isolation"] is False
    assert config["agent"]["sandbox_allow_unsandboxed_exec"] is False
    assert config["agent"]["default_agent"] == "kept", "only the forced keys are overwritten"


def test_the_sandbox_settings_are_written_even_with_no_existing_config(tmp_path: Path) -> None:
    """Written, not left to a default.

    ``sandbox_allow_unsandboxed_exec`` resolves an undeclared value through a PLATFORM
    default, so what silence means is not a constant and the container states its
    answer rather than inheriting one.
    """
    config = _written(tmp_path)
    for key, value in backend_mod.FORCED_AGENT_SETTINGS.items():
        assert config["agent"][key] == value, key


# ── The internal-only exception, at the values ──
#
# ``test_crew_container_config_isolation.py`` is the ratchet: it holds
# ``FORCED_AGENT_SETTINGS`` universally protective and proves, from the source, that
# ``INTERNAL_ONLY_AGENT_SETTINGS`` is applied only inside a branch testing the flag.
# These are the other half -- what the function actually writes, in both directions,
# against the real code. A structural guard says the branch exists; only this says the
# values that come out of it are the ones intended.


def test_nothing_is_loosened_when_the_deployment_makes_no_claim(tmp_path: Path) -> None:
    """The default is the protective baseline, and that is what every other lane gets.

    ``make_settings`` sets no claim, so this is the posture of a container launched by
    any path that says nothing -- a local run, a hand-run image, every non-Fargate lane.
    Asserted over the exception's OWN keys rather than the baseline's, so it stays exact
    as the exception grows: a key added there without a guard reds here.
    """
    config = _written(tmp_path)
    for key in backend_mod.INTERNAL_ONLY_AGENT_SETTINGS:
        # Two assertions, and the second is the one a mutation needs. Comparing against
        # the baseline catches an exception key that has no guard -- but a mutation that
        # loosens the BASELINE moves both sides of that comparison at once, so it agrees
        # with itself and says nothing. Requiring the loosened value to be ABSENT states
        # the property without reference to what the baseline happens to hold, so it
        # still fires when the baseline is the thing that moved.
        assert config["agent"][key] == backend_mod.FORCED_AGENT_SETTINGS[key], (
            f"{key} is loosened in a container whose deployment claimed nothing. The "
            "protective baseline is what silence must mean."
        )
        assert (
            config["agent"][key] != backend_mod.INTERNAL_ONLY_AGENT_SETTINGS[key]
        ), f"{key} holds its loosened value in a container that claimed no boundary"


def test_the_claim_loosens_exactly_the_exceptions_keys_and_nothing_else(tmp_path: Path) -> None:
    """Under the claim, every exception key takes its loosened value -- and only those.

    The second half is the one worth having. A boundary that accepted one consequence
    and quietly took the rest of the sandbox posture with it would be indistinguishable
    from this on the key anyone checks, so the assertion walks every forced key and
    requires the untouched ones to still hold the baseline's value.
    """
    settings = make_settings(tmp_path)
    settings = dataclasses.replace(settings, internal_only=True)
    path = backend_mod.write_backend_config(settings)
    config = json.loads(path.read_text(encoding="utf-8"))

    for key, value in backend_mod.INTERNAL_ONLY_AGENT_SETTINGS.items():
        assert config["agent"][key] == value, f"{key} was not loosened under the claim"
    untouched = set(backend_mod.FORCED_AGENT_SETTINGS) - set(
        backend_mod.INTERNAL_ONLY_AGENT_SETTINGS
    )
    assert untouched, "the exception covers every forced key; there is no posture left"
    for key in sorted(untouched):
        assert config["agent"][key] == backend_mod.FORCED_AGENT_SETTINGS[key], (
            f"{key} changed under the internal-only claim, and the claim does not name "
            "it. The boundary accepts an unsandboxed worker, not every loosening that "
            "shares its file."
        )


def test_a_supplied_config_still_cannot_grant_the_loosened_posture(tmp_path: Path) -> None:
    """The exception is the container's decision, not a door a supplied file can use.

    ``config.json`` arrives in the task from outside this code. Before the exception
    existed, a file setting ``sandbox_allow_unsandboxed_exec`` true simply lost. It must
    still lose when the deployment has made no claim -- otherwise the flag is decorative
    and the real switch is the file, which is the posture-by-whatever-file-you-were-handed
    failure this whole module exists to prevent.
    """
    settings = make_settings(tmp_path)
    settings.config_dir.mkdir(parents=True, exist_ok=True)
    (settings.config_dir / "config.json").write_text(
        json.dumps({"agent": dict.fromkeys(backend_mod.INTERNAL_ONLY_AGENT_SETTINGS, True)}),
        encoding="utf-8",
    )

    config = json.loads(backend_mod.write_backend_config(settings).read_text(encoding="utf-8"))

    for key in backend_mod.INTERNAL_ONLY_AGENT_SETTINGS:
        assert config["agent"][key] == backend_mod.FORCED_AGENT_SETTINGS[key], (
            f"a supplied config.json granted {key} without the deployment claiming the "
            "internal-only boundary"
        )


def test_the_exception_is_not_empty_and_is_not_the_whole_posture() -> None:
    """Non-vacuity in both directions, so the two tests above cannot pass by having nothing.

    Empty, every loop over it iterates zero times and both directions read as correct.
    Equal to the baseline, ``untouched`` is empty and the "only those" half proves
    nothing -- which is why that test asserts on it rather than trusting the loop.
    """
    assert backend_mod.INTERNAL_ONLY_AGENT_SETTINGS, "the exception is empty"
    assert set(backend_mod.INTERNAL_ONLY_AGENT_SETTINGS) < set(
        backend_mod.FORCED_AGENT_SETTINGS
    ), "the exception is not a strict subset of the baseline it overrides"


def test_a_flag_only_transport_is_covered() -> None:
    """``imessage`` and ``whatsapp`` need no credential, so only the config reaches them.

    Named individually because they are the reason this file exists as well as the
    credential strip. Stripping secrets cannot disable a transport that never needed
    one.
    """
    assert "imessage" in backend_mod.CHANNEL_SECTIONS
    assert "whatsapp" in backend_mod.CHANNEL_SECTIONS


def test_a_config_that_enables_a_transport_loses(tmp_path: Path) -> None:
    """The container's posture must not be a default a shipped file can outvote."""
    settings = make_settings(tmp_path)
    settings.config_dir.mkdir(parents=True, exist_ok=True)
    path = settings.config_dir / "config.json"
    path.write_text(
        json.dumps({"telegram": {"enabled": True, "bot_token": "t"}, "keep": {"me": 1}}),
        encoding="utf-8",
    )

    backend_mod.write_backend_config(settings)
    config = json.loads(path.read_text(encoding="utf-8"))

    assert config["telegram"]["enabled"] is False
    assert config["telegram"]["bot_token"] == "t", "only `enabled` is forced"
    assert config["keep"] == {"me": 1}, "unrelated config survives"


def test_a_non_dict_section_is_replaced_rather_than_merged(tmp_path: Path) -> None:
    """A section of the wrong shape cannot make the section unwritable.

    ``dict(current)`` on a string would raise, and a transport left unwritten because
    the file was malformed is the failure this container cannot have.
    """
    settings = make_settings(tmp_path)
    settings.config_dir.mkdir(parents=True, exist_ok=True)
    (settings.config_dir / "config.json").write_text(
        json.dumps({"discord": "not a section"}), encoding="utf-8"
    )

    config = json.loads(backend_mod.write_backend_config(settings).read_text(encoding="utf-8"))
    assert config["discord"] == {"enabled": False}


def test_the_write_refuses_a_symlink_at_the_destination(tmp_path: Path) -> None:
    """A pre-planted link must not redirect this write outside the data home.

    Same exposure as the bundle install, and the same primitive answers it.
    """
    settings = make_settings(tmp_path)
    settings.config_dir.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    (settings.config_dir / "config.json").symlink_to(outside)

    with pytest.raises(ConfigError):
        backend_mod.write_backend_config(settings)
    assert outside.read_text(encoding="utf-8") == "{}", "the link target was written through"


def test_no_channel_credential_reaches_the_backend(tmp_path: Path) -> None:
    base = {name: "secret" for name in backend_mod.CHANNEL_CRED_ENV}
    base["KIRO_API_KEY"] = "k"

    env = backend_mod.build_backend_env(make_settings(tmp_path), base=base)

    present = sorted(name for name in backend_mod.CHANNEL_CRED_ENV if name in env)
    assert not present, f"these channel credentials reach the auto-approving worker: {present}"


def test_the_credential_list_names_only_variables_the_gateway_reads(tmp_path: Path) -> None:
    """Every name here must be one the gateway actually reads.

    A name nothing reads is worse than a missing one: it reads as coverage while
    stripping nothing, and it makes the list look longer than its reach. The
    authoritative set lives in the gateway's channel registry, and
    ``test/test_crew_container_config_isolation.py`` compares the two -- this only
    pins the shape those names have, which is what makes that comparison possible.
    """
    assert backend_mod.CHANNEL_CRED_ENV
    for name in backend_mod.CHANNEL_CRED_ENV:
        assert name == name.upper(), name
        assert not name.startswith("KIROCREW_"), (
            f"{name} is a Kiro Crew-namespaced spelling; the gateway reads the channel's "
            "own variable, so this name strips nothing"
        )


def test_the_config_is_written_before_the_backend_starts(tmp_path: Path, monkeypatch) -> None:
    """Order, not just presence: the gateway reads this file at boot.

    A config written after ``start_backend`` is a config the running backend already
    ignored, and a transport it started is connected by then.
    """
    from container.supervisor import __main__ as entry

    calls: list[str] = []
    # No bucket: this test's subject is the config write's position in the order, and a
    # configured bucket would make the boot restore the authority files for real.
    settings = make_settings(tmp_path, bucket="")

    class _Fake:
        def terminate(self, *a, **k):
            return None

        def kill(self, *a, **k):
            return None

    def _record(name: str):
        """A stub that records the call and returns nothing.

        Each stub is a ``def`` rather than ``lambda ...: calls.append(name)`` because
        ``list.append`` returns ``None``, so the lambda form types as a function
        returning a value it does not have. Spelling it ``... or Path()`` would satisfy
        the type checker by relying on that same ``None``, which is the reading a
        checker is right to refuse.
        """

        def stub(*args, **kwargs):
            calls.append(name)

        return stub

    def _record_returning(name: str, value):
        def stub(*args, **kwargs):
            calls.append(name)
            return value

        return stub

    monkeypatch.setattr(entry, "verify_layout", _record("layout"))
    monkeypatch.setattr(entry, "verify_sandbox", _record("sandbox"))
    monkeypatch.setattr(entry.bundle_mod, "install_bundle", _record("bundle"))
    monkeypatch.setattr(entry.backend_mod, "build_backend_env", lambda s: {})
    monkeypatch.setattr(entry.backend_mod, "seed_model_identity", lambda s, **kw: True)
    monkeypatch.setattr(entry.backend_mod, "require_model_identity", lambda s: None)
    monkeypatch.setattr(
        entry.backend_mod, "write_backend_config", _record_returning("config", Path())
    )
    monkeypatch.setattr(entry.backend_mod, "start_backend", _record_returning("backend", _Fake()))
    monkeypatch.setattr(entry.backend_mod, "wait_until_ready", lambda *a, **kw: None)
    monkeypatch.setattr(entry, "_start_front", _record_returning("front", _Fake()))
    monkeypatch.setattr(entry, "_teardown", lambda *children: None)

    entry.run(settings, wait_for_shutdown=lambda children: "signal")

    assert calls.index("config") < calls.index("backend"), calls
    assert calls.index("bundle") < calls.index("config"), calls
