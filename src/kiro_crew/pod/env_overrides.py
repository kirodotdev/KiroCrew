"""Per-pod environment overrides for test doubles: the allowlist and its checks.

A booted pod starts from the service manager's clean environment, so nothing a
caller exports reaches its gateway. ``pod up --env KEY=VALUE`` (and the Dev Fleet
``pod_up`` tool's ``env`` field) is how one pod is pointed at a test double, such
as a fake KAS engine root (``kiro_crew.testing.fake_kas_engine``) whose chats
answer from a reply script, so an error state can be reproduced and screenshotted
inside a pod.

Only the keys in :data:`ALLOWED_KEYS` are accepted. Each one names a test seam,
never a credential, so nothing secret can travel this way. Every other inherited
variable goes through the scrub in ``build_pod_env``, which drops named channel
prefixes, the loader's credential roster and non-AWS names ending in ``_TOKEN``,
``_API_KEY``, ``_SECRET``, ``_PASSWORD`` or ``_PAT`` (bar a short pass-through
list); a secret whose name matches none of those is not caught. The values are recorded
in the pod's env file under the same names, beside ``PORT=`` and ``SEED=``, and
every ``pod up`` rewrites all of them: a key the command does not name is
cleared, so a double never outlives the ``up`` that asked for it. ``pod restart``
keeps them, because it reboots the same pod.

The env file is hand-editable, so the boot path re-checks every value with
:func:`overrides_from_env_data` instead of trusting what ``pod up`` wrote.

Leaf module: imported by the boot path, the CLI and the Dev Fleet API, so it pulls
in nothing from :mod:`kiro_crew.pod.runtime`. Errors are :class:`EnvOverrideError`,
a ``ValueError``, which callers convert to their own refusal type.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew import usage_limit_dev_fakes
from kiro_crew.constants import BUNDLED_KAS_DIR_ENV
from kiro_crew.testing import fake_acp_backend

if TYPE_CHECKING:
    from kiro_crew.pod.config import PodConfig

#: The KAS engine root a pod's KAS chats run from (``acp.kas_bundle`` reads it
#: after the installed package and the data home, and a pod's fresh home has no
#: engine of its own). The test seam for agent turns: a root written by
#: ``kiro_crew.testing.fake_kas_engine`` runs the packaged fake ACP backend.
KAS_ENGINE_DIR_KEY = BUNDLED_KAS_DIR_ENV

#: Keys ``--env`` refuses with what to use instead. Every KAS chat
#: runs Kiro Crew's own engine, so a fake kiro-cli never reaches a chat and a pod
#: booted with it would only look overridden.
RETIRED_KEYS: dict[str, str] = {
    "KIROCREW_KIRO_BIN": (
        "chats no longer run kiro-cli, so this launcher is never started; write a fake "
        "engine root with `python -m kiro_crew.testing.fake_kas_engine DIR` and pass "
        f"--env {KAS_ENGINE_DIR_KEY}=<the printed path>"
    ),
}

#: Data files for test doubles: the fake ACP backend's reply script
#: (``kiro_crew.testing.scripted_replies``) and the fake usage answer
#: (``kiro_crew.usage_limit_dev_fakes``).
FAKE_FILE_KEYS: tuple[str, ...] = (
    fake_acp_backend.SCRIPT_ENV,
    usage_limit_dev_fakes.ENV_FAKE_USAGE_FILE,
)

#: Every key ``--env`` accepts. Each must name a path to a test double and never
#: a secret; a key added here gets a check in :func:`_check_value`.
ALLOWED_KEYS: tuple[str, ...] = (KAS_ENGINE_DIR_KEY, *FAKE_FILE_KEYS)

#: Bound on one value, so an unbounded string never reaches argv or the env file.
MAX_VALUE_LEN = 1024


class EnvOverrideError(ValueError):
    """A ``--env`` entry named an unknown key or carried an unusable value."""


def is_single_line_env_value(value: str) -> bool:
    """Accept empty or NUL-free values that the env parser keeps on one line."""
    return "\x00" not in value and value.splitlines() in ([], [value])


def _check_value(key: str, value: str) -> str:
    """The value to record for *key*, or :class:`EnvOverrideError`.

    An empty value is accepted and means "no override", so callers drop it. A
    non-empty engine root must be an absolute directory here; whether the pod's
    gateway would run it is :func:`engine_root_refusal`'s question, asked with the
    pod's checkout and home.
    """
    if len(value) > MAX_VALUE_LEN:
        raise EnvOverrideError(f"--env {key}: value is longer than {MAX_VALUE_LEN} characters")
    if not is_single_line_env_value(value):
        raise EnvOverrideError(f"--env {key}: value must be a single line")
    if not value:
        return value
    if key == KAS_ENGINE_DIR_KEY:
        path = os.path.expanduser(value)
        if not os.path.isabs(path) or not os.path.isdir(path):
            raise EnvOverrideError(f"--env {key}: {value!r} is not an absolute path to a directory")
        return path
    if key in FAKE_FILE_KEYS:
        path = os.path.expanduser(value)
        if not os.path.isabs(path) or not os.path.isfile(path):
            raise EnvOverrideError(f"--env {key}: {value!r} is not an absolute path to a file")
        return path
    return value


def parse_assignments(entries: Iterable[str]) -> dict[str, str]:
    """``KEY=VALUE`` strings from ``--env`` (or the ``pod_up`` tool) as a checked mapping.

    Raises :class:`EnvOverrideError` for a missing ``=``, a key outside
    :data:`ALLOWED_KEYS`, a key given twice, or a value :func:`_check_value`
    refuses. An empty value is dropped: it asks for no override.
    """
    out: dict[str, str] = {}
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, str):
            raise EnvOverrideError("--env entries must be KEY=VALUE strings")
        key, sep, value = entry.partition("=")
        key = key.strip()
        if not sep or not key:
            raise EnvOverrideError(f"--env {entry!r}: expected KEY=VALUE")
        if key in RETIRED_KEYS:
            raise EnvOverrideError(f"--env {key}: {RETIRED_KEYS[key]}")
        if key not in ALLOWED_KEYS:
            allowed = ", ".join(ALLOWED_KEYS)
            raise EnvOverrideError(f"--env {key}: not an allowed key (allowed: {allowed})")
        if key in seen:
            raise EnvOverrideError(f"--env {key}: given more than once")
        seen.add(key)
        checked = _check_value(key, value)
        if checked:
            out[key] = checked
    return out


def env_file_updates(overrides: Mapping[str, str], current: Mapping[str, str]) -> dict[str, str]:
    """The env-file writes for one ``pod up``: each named key, and a clear for the rest.

    *current* is the pod's env file as it stands. A key it holds that this ``up``
    does not name is written empty, which reads as no override (the file's merge
    has no delete). A pod that never had an override gets no new line.
    """
    updates = dict(overrides)
    for key in (*ALLOWED_KEYS, *RETIRED_KEYS):
        if key not in updates and current.get(key):
            updates[key] = ""
    return updates


#: The question :func:`engine_root_refusal` asks the pod checkout's own interpreter:
#: which engine its resolver picks with the pod's home and the override set.
_ENGINE_PROBE = (
    "import json\n"
    "from kiro_crew.acp import kas_bundle\n"
    "found = kas_bundle.installed_bundle()\n"
    "print(json.dumps({'version': kas_bundle.pinned_version(),"
    " 'root': None if found is None else str(found.root),"
    " 'launcher': None if found is None else str(found.node_bin),"
    " 'bundled': bool(found is not None and found.bundled)}))\n"
)
_ENGINE_PROBE_TIMEOUT_SECS = 60
_FAKE_ENGINE_HINT = "write one with `python -m kiro_crew.testing.fake_kas_engine DIR`"


def engine_root_refusal(
    root: str, checkout: Path, home: Path, base_env: Mapping[str, str] | None = None
) -> str:
    """Why the pod's gateway would not run the engine at *root*, or ``""`` when it would.

    Asked through the pod checkout's own interpreter and resolver
    (``acp.kas_bundle.installed_bundle``), so its pin, its packaged engine and the
    pod home's ``engines/kas`` are judged exactly as the gateway judges them: a
    root the resolver skips (no complete engine for that pin) or one a
    higher-priority engine shadows is refused rather than recorded as applied.
    *home* is the pod's data home; one that does not exist yet holds no engine, so
    an empty stand-in is asked instead and nothing is created there. Blocking.
    """
    import json
    import subprocess
    import tempfile

    from kiro_crew.pod import provision

    python = provision.venv_bin_dir(checkout) / ("python.exe" if os.name == "nt" else "python")
    env = dict(os.environ if base_env is None else base_env)
    env.pop("PYTHONPATH", None)
    env[KAS_ENGINE_DIR_KEY] = root
    prefix = f"--env {KAS_ENGINE_DIR_KEY}: {root!r}"
    with tempfile.TemporaryDirectory(prefix="kirocrew-pod-engine-") as empty:
        env["KIROCREW_HOME"] = str(home) if home.is_dir() else empty
        try:
            done = subprocess.run(
                [str(python), "-c", _ENGINE_PROBE],
                env=env,
                cwd=str(checkout),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_ENGINE_PROBE_TIMEOUT_SECS,
                check=False,
            )
            answer = json.loads(done.stdout.strip().splitlines()[-1])
        except (OSError, subprocess.SubprocessError, ValueError, IndexError) as exc:
            return f"{prefix} could not be checked with {python} ({type(exc).__name__})"
    if not isinstance(answer, dict):
        return f"{prefix} could not be checked with {python}"
    version = answer.get("version")
    picked = answer.get("root")
    if picked is None:
        return (
            f"{prefix} holds no complete engine {version} for this checkout ({_FAKE_ENGINE_HINT})"
        )
    if not answer.get("bundled") or Path(picked).parent != Path(root):
        return (
            f"{prefix} would not run: the pod's gateway picks engine {version} at {picked} "
            "first (remove it, or use a fresh pod)"
        )
    # A checkout from before its resolver refused an empty engine file takes any
    # executable one; an empty one cannot start a chat.
    launcher = answer.get("launcher")
    try:
        unusable = not isinstance(launcher, str) or os.path.getsize(launcher) == 0
    except OSError:
        unusable = True
    if unusable:
        return f"{prefix} names an empty or unreadable launcher {launcher} ({_FAKE_ENGINE_HINT})"
    return ""


#: The engine-pin variables a caller's shell can export. A booted pod gets none of
#: them from that shell (the service manager's environment starts it), so a caller
#: drops them and takes only what the service manager and the plane pin
#: (:func:`pod_engine_env`).
_ENGINE_PIN_ENV: tuple[str, ...] = ("KIROCREW_KAS_VERSION", KAS_ENGINE_DIR_KEY)


def share_host_kas_engines(env: dict[str, str]) -> None:
    """Let the pod run a KAS engine the host already installed, instead of fetching it.

    The pod's data home starts with no ``engines/kas``, so its first KAS chat would
    download the pinned engine again (hundreds of MB). ``KIROCREW_BUNDLED_KAS_DIR``
    is the root ``acp.kas_bundle.installed_bundle`` asks after the pod's own, so
    pointing it at the host's ``engines/kas`` lets a pod whose pin the host has
    installed run that copy; any other pin is fetched into the pod's home as before.
    A root the environment already names (the desktop app's staged engine) is kept.

    This saves a download and is not a boundary: the pod's gateway runs the
    worktree's code as the operator outside the agent sandbox, so it can write
    that directory like any other. Only the sandboxed agents inside the pod see
    the root read-only (``sandbox_tiers``).
    """
    if (env.get(KAS_ENGINE_DIR_KEY) or "").strip():
        return
    from kiro_crew.agent_sdk.kas_bundle import kas_engines_root

    root = kas_engines_root()
    if root.is_dir():
        env[KAS_ENGINE_DIR_KEY] = str(root)


def _data_home_engine_pins(home: Path) -> dict[str, str]:
    """The engine pins the pod data home's ``.env`` names, read as the gateway reads it.

    Only :data:`_ENGINE_PIN_ENV` is taken, so no credential in that file leaves this
    function. An absent, unreadable or undecodable file names none, as at boot. The
    gateway's own per-key reader, so a key matches as boot matches it: by exact
    name on POSIX, case-insensitively on Windows, first non-empty spelling winning.
    """
    from kiro_crew.config.loader_credentials import read_env_file_credential

    pins = {key: read_env_file_credential(key, home / ".env") for key in _ENGINE_PIN_ENV}
    return {key: value for key, value in pins.items() if value}


def service_engine_env(
    env: Mapping[str, str], home: Path, plane_env: Mapping[str, str] | None = None
) -> dict[str, str]:
    """*env* with the engine pins the pod gateway at *home* resolves with.

    The one source for that environment, used by ``pod up`` admission, ``boot`` and
    ``pod exec``. With *plane_env* (the values the service definition pins), *env*
    is a caller's: each name in :data:`_ENGINE_PIN_ENV` is removed, *plane_env* is
    laid over and the host engine share is applied again, as ``build_pod_env``
    gives the service. Without it, *env* is already the service's own environment
    (``boot``). Last, the data home's ``.env`` pins are added where the environment
    holds no such name, which is the precedence the gateway's credential load
    gives them (``KiroCrewConfig.load_credentials`` uses ``setdefault``).
    """
    if plane_env is None:
        out = dict(env)
    else:
        out = {k: v for k, v in env.items() if k not in _ENGINE_PIN_ENV}
        # The plane's ``KIROCREW_HOME`` is the service's data home; the pod gateway's own
        # home stays the one *env* names (``runtime.build_pod_env``).
        out.update({k: v for k, v in plane_env.items() if k != "KIROCREW_HOME"})
        share_host_kas_engines(out)
    for key, value in _data_home_engine_pins(home).items():
        out.setdefault(key, value)
    return out


def pod_engine_env(
    cfg: PodConfig, name: str, caller_env: Mapping[str, str], *, installed: bool = False
) -> dict[str, str]:
    """:func:`service_engine_env` for pod *name* of *cfg* from a caller's environment:
    the engine environment ``pod up`` and ``pod exec`` ask and run with, including
    the pins the service manager sets for the pod (:mod:`kiro_crew.pod.manager_env`)."""
    from kiro_crew.pod.config import environment_vars
    from kiro_crew.pod.manager_env import service_env

    plane = service_env(cfg, name, _ENGINE_PIN_ENV, environment_vars(cfg), installed=installed)
    return service_engine_env(caller_env, cfg.home_dir(name), plane)


def engine_root_unhonoured(env_data: Mapping[str, str], applied: Mapping[str, str]) -> bool:
    """Whether the pod's env file names an engine root that :func:`overrides_from_env_data`
    did not apply. A boot refuses then: starting without it would run the real engine."""
    return bool(env_data.get(KAS_ENGINE_DIR_KEY, "")) and KAS_ENGINE_DIR_KEY not in applied


def engine_root_boot_refusal(name: str, refused: list[str]) -> str:
    """The sentence a boot that cannot honour the engine root stops with."""
    why = next((r for r in refused if r.startswith(f"--env {KAS_ENGINE_DIR_KEY}")), "")
    return (
        f"{why or f'--env {KAS_ENGINE_DIR_KEY} cannot be honoured'}; the pod does not "
        f"start on another engine. Repair the root, or clear it with `kirocrew pod up "
        f"{name}` without --env {KAS_ENGINE_DIR_KEY}."
    )


def overrides_from_env_data(
    env_data: Mapping[str, str],
    *,
    checkout: Path | None = None,
    home: Path | None = None,
    base_env: Mapping[str, str] | None = None,
) -> tuple[dict[str, str], list[str]]:
    """The overrides a pod boots with, read from its parsed env file.

    Returns ``(applied, refused)``: *applied* holds each allowed key whose value
    passes the same check ``pod up`` applies, and *refused* one message per value
    that does not (a hand edit), so the boot can print why it ignored it. Keys
    outside :data:`ALLOWED_KEYS` are never read, whatever the file holds. Given the
    pod's *checkout* and *home* (and the environment it boots with), an engine root
    the gateway would not run is refused too (:func:`engine_root_refusal`).
    """
    applied: dict[str, str] = {}
    refused = [f"--env {key}: {why}" for key, why in RETIRED_KEYS.items() if env_data.get(key, "")]
    for key in ALLOWED_KEYS:
        value = env_data.get(key, "")
        if not value:
            continue
        try:
            applied[key] = _check_value(key, value)
        except EnvOverrideError as exc:
            refused.append(str(exc))
    root = applied.get(KAS_ENGINE_DIR_KEY)
    if root and checkout is not None and home is not None:
        why = engine_root_refusal(root, checkout, home, base_env)
        if why:
            del applied[KAS_ENGINE_DIR_KEY]
            refused.append(why)
    return applied, refused
