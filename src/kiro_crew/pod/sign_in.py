"""How a pod signs in to Kiro: as before, with a saved Kiro API key, with this computer's
Kiro Crew sign-in, or not at all.

The owner saves the choice once (``pods.sign_in`` in the host's ``config.json``) and,
for ``api_key``, the key once (``POD_KIRO_API_KEY`` in the host's ``.env``, 0600,
through ``POST /api/pods/sign-in``). ``kirocrew pod up --sign-in
host|api-key|host-login|none``
records a choice for one pod as ``SIGN_IN=`` in its env file, which wins over the
saved one and is kept until a later ``pod up --sign-in`` changes it.

The pod's BOOT applies it (:func:`resolve`, :func:`write_pod_config_flags`,
:func:`apply_to_env`). The boot is what the service manager runs, outside every
sandbox, so it can read the host's ``.env``; ``pod up`` may run in an app backend's
sandbox, where ``.env`` is masked, so it records a choice and reads no key.

* ``host``: today's behaviour, unchanged.
* ``api_key``: the boot reads the saved key and hands it to the pod's gateway as
  ``KIRO_API_KEY`` in the environment it ``exec``s, and turns on
  ``agent.kas_api_key_sign_in`` and ``agent.kas_api_key_first`` in the pod's
  ``config.json``. The host's sign-in socket and any ``KIRO_API_KEY`` the boot
  inherited are dropped, so the saved key is the pod's one sign-in. No key is
  written into the pod's home: the pod root is outside the data home, so no
  sandbox mask covers a file there, and a key on disk would outlive a crash.
  Every boot reads the key again, so ``pod restart`` keeps it and ``pod down``
  leaves nothing behind. With no key saved the pod signs in as with ``host``.
* ``host_login``: the pod borrows this computer's Kiro Crew sign-in: its gateway is
  given the host's dashboard socket, and the host lends it access tokens
  (:mod:`kiro_crew.pod_host_sign_in`). Any inherited ``KIRO_API_KEY`` is dropped, so
  nothing else signs the pod in. When the lend cannot work (an LTS build, the owner
  never allowed it, no app holds the lend grant, no host gateway, or no stored sign-in
  on this computer) this computer hands the pod no sign-in and the boot records why
  (:data:`PROBLEMS`); it never falls back to another sign-in. With no stored sign-in
  the socket is still given, so the pod's chat names the fix and a later
  ``kirocrew kas login`` on this computer works without a restart.
* ``none``: this computer hands the pod no sign-in. The host's sign-in socket and an
  inherited ``KIRO_API_KEY`` are dropped; the pod's own home, and a sign-in made in it,
  are not changed.

The boot records the mode it applied in the pod's home (:data:`RECORD_NAME`), and
``pod status --json`` / ``pod ls --json`` report it as ``sign_in``, and the problem
code a ``host_login`` boot met as ``sign_in_problem`` (:func:`applied_mode`,
:func:`applied_problem`). The record holds no secret, and goes with the home at
``pod down``. A pod booted before the record existed reports ``null``. The lend reads
a second record the boot writes in the HOST's data home (:func:`record_boot`), bound
to the process that becomes the pod's gateway, because code in the pod can rewrite
the first.

The key is never printed, logged or put in an exception.
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
from collections.abc import Callable, Iterator, Mapping, MutableMapping
from dataclasses import dataclass, field
from pathlib import Path

from kiro_crew.bounded_read import bounded_read_fd

#: The pod env-file key a ``pod up --sign-in`` records.
SIGN_IN_KEY = "SIGN_IN"

MODE_HOST = "host"
MODE_API_KEY = "api_key"
MODE_NONE = "none"
MODE_HOST_LOGIN = "host_login"
#: The values ``SIGN_IN=`` holds.
MODES = (MODE_HOST, MODE_API_KEY, MODE_NONE, MODE_HOST_LOGIN)
#: ``pod up --sign-in`` spellings, one per mode.
CLI_CHOICES = ("host", "api-key", "none", "host-login")

#: Why a ``host_login`` boot handed the pod no sign-in, each with its journal line.
PROBLEMS = {
    "locked": "this build does not lend this computer's sign-in to pods",
    "not_allowed": "the machine owner has not allowed pods to borrow this computer's "
    "sign-in; choose it with POST /api/pods/sign-in from the owner's dashboard",
    "no_lend_grant": "no enabled app holds the grant for /api/pods/host-sign-in/*",
    "no_host_gateway": "no host gateway dashboard socket was found",
    "host_not_signed_in": "this computer has no stored Kiro Crew sign-in it can lend; "
    "run `kirocrew kas login` on this computer, and `kirocrew doctor` says whether a "
    "stored sign-in can renew",
}

#: Why an ``api_key`` boot found no key to hand over (:func:`_read_host`), as the journal
#: says it: only a file that was read and holds none is a key to save.
_NO_KEY_NOTES = {
    "absent": "no Kiro API key is saved for pods on this computer; save one with "
    "POST /api/pods/sign-in",
    "unusable": "the Kiro API key saved for pods resolves to no usable key (a "
    "`secret://` reference whose secret is gone, or a value that is not a key); restore "
    "that secret or save the key again",
    "unreadable": "this computer's .env could not be read (check its encoding, UTF-8, "
    "and that it can be read)",
}

#: The pod ``config.json`` settings ``api_key`` turns on, in its ``agent`` section.
CONFIG_FLAGS = ("kas_api_key_sign_in", "kas_api_key_first")

#: The pod-home file naming which :data:`CONFIG_FLAGS` an ``api_key`` boot turned on.
FLAGS_RECORD_NAME = "pod-sign-in-settings"
_FLAGS_RECORD_MAX_BYTES = 256
_OVERRIDE_MAX_BYTES = 1024 * 1024
#: The longest pods' key handed to a pod gateway's environment.
_KEY_MAX_CHARS = 4096
_KEY_MIN_CHARS = 8
_KEY_FORBIDDEN = frozenset("#\"'`\\")

#: The file in the pod's home where the boot records the mode it applied.
RECORD_NAME = "pod-sign-in"
#: Longest record :func:`applied_mode` reads; a mode is a few bytes.
_RECORD_MAX_BYTES = 64
#: The HOST-side record of the mode a pod's running gateway booted in, which the lend
#: reads: ``run/<prefix><name>`` in the host's data home. ``run`` is read-only to the
#: host's sandboxed code and masked in a pod's (``sandbox_tiers``), so code running in
#: the pod cannot rewrite it, as it can the record in the pod's own home.
BOOT_RECORD_PREFIX = "pod-sign-in-"
_BOOT_RECORD_MAX_BYTES = 128


@dataclass(frozen=True)
class PodSignIn:
    """What one boot does: the mode it applies, the key for ``api_key``, a journal line."""

    mode: str = MODE_HOST
    key: str = field(default="", repr=False)
    note: str = ""
    #: ``host_login``: the host socket to give the gateway, ``""`` for none.
    socket: str = ""
    #: ``host_login``: a :data:`PROBLEMS` code, ``""`` when the lend can answer.
    problem: str = ""


def mode_from_flag(flag: str) -> str:
    """The ``SIGN_IN=`` value for a ``--sign-in`` spelling."""
    return flag.replace("-", "_")


def from_cli(args: object) -> tuple[dict[str, str], list[str]]:
    """``pod up``'s env-file updates and boot-flag note for ``--sign-in``, if given."""
    flag = getattr(args, "sign_in", None)
    if not isinstance(flag, str) or flag not in CLI_CHOICES:
        return {}, []
    return {SIGN_IN_KEY: mode_from_flag(flag)}, [f"--sign-in {flag}"]


def recorded_mode(env_data: Mapping[str, str]) -> str:
    """The mode the pod's env file records, or ``""`` when it records none we know."""
    value = (env_data.get(SIGN_IN_KEY) or "").strip()
    return value if value in MODES else ""


def _host_login_lend(cfg: object, live_port: int) -> tuple[str, str]:
    """``(socket, problem)`` for a ``host_login`` pod, read in the host's data home."""
    from kiro_crew import pod_host_sign_in as phs
    from kiro_crew.edition import is_lts

    if is_lts():
        return "", "locked"
    if not (phs.preview_on(cfg) or phs.owner_lend_allowed(cfg)):
        return "", "not_allowed"
    if not phs.lend_grant_held():
        return "", "no_lend_grant"
    socket = phs.host_socket_for_pod(live_port, cfg, host_login=True) or ""
    if not socket:
        return "", "no_host_gateway"
    return socket, "" if phs.host_can_lend() else "host_not_signed_in"


def usable_key(raw: str, host_home: Path | None = None) -> str:
    """The pods' key a boot hands a pod for the saved *raw* ``.env`` value, or ``""``.

    A vault reference is followed, and a value a process environment cannot carry (a
    NUL, a control character, a space) is no key. The boot and the routes both read
    the key through this. Blocking.
    """
    from kiro_crew.config.loader_credentials import CRED_POD_KIRO_API_KEY, resolve_env_credential

    key = resolve_env_credential(CRED_POD_KIRO_API_KEY, raw, home=host_home).strip()
    # The rule ``kas_api_key.key_problem`` applies to a typed key (pinned equal by
    # test_pod_sign_in), applied here to the value a reference resolves to.
    ok = _KEY_MIN_CHARS <= len(key) <= _KEY_MAX_CHARS and all(
        "!" <= ch <= "~" and ch not in _KEY_FORBIDDEN for ch in key
    )
    return key if ok else ""


def _host_mode_lends(cfg: object, live_port: int) -> bool:
    """Whether a ``host`` pod booted now borrows this computer's sign-in (the preview)."""
    from kiro_crew import pod_host_sign_in as phs

    return bool(phs.host_socket_for_pod(live_port, cfg)) and phs.host_can_lend()


def offers(cfg: object, live_port: int, key: str) -> dict[str, bool]:
    """Per mode, whether a pod booted now is handed a sign-in by this computer.

    The one decision of what this computer hands a pod: the boot applies it
    (:func:`resolve`, through the same :func:`_host_login_lend`) and the routes report
    it, so a page never says a mode works when the boot would hand the pod no sign-in.
    *key* is the saved pods' key as the boot resolves it. Blocking. Never raises.
    """
    problem, host = "no_host_gateway", False
    try:
        if cfg is not None:  # an unread config lends nothing, as at boot
            _socket, problem = _host_login_lend(cfg, live_port)
            host = _host_mode_lends(cfg, live_port)
    except Exception:  # noqa: BLE001 -- an unread lend lends nothing
        problem, host = "no_host_gateway", False
    # ``api_key`` with no key boots as ``host`` (``resolve``), so it is handed what host is.
    return {MODE_HOST: host, MODE_API_KEY: bool(key) or host, MODE_HOST_LOGIN: not problem}


def lend_facts(cfg: object, live_port: int, key: str) -> dict[str, object]:
    """:func:`offers` with the facts a page shows beside it. Blocking. Never raises."""
    from kiro_crew import pod_host_sign_in as phs
    from kiro_crew.edition import is_lts

    usable = offers(cfg, live_port, key)
    try:
        preview, grant, signed_in = phs.preview_on(cfg), phs.lend_grant_held(), phs.host_can_lend()
    except Exception:  # noqa: BLE001
        preview = grant = signed_in = False
    return {
        "host_signed_in": signed_in,
        "lend_preview": preview,
        "lend_grant": grant,
        "host_login_locked": is_lts(),
        "lend_usable": usable[MODE_HOST] or usable[MODE_HOST_LOGIN],
        "usable": usable,
    }


def _read_host(
    host_home: str, *, live_port: int = 0, host_login: bool = False
) -> tuple[str, str, tuple[str, str], str]:
    """``(saved mode, pod key, (socket, problem), why no key)`` from the data home at
    *host_home*. *why no key* is ``""`` with a key, else ``"absent"`` (``.env`` holds
    none), ``"unreadable"`` (``.env`` could not be read) or ``"unusable"`` (it holds one
    that resolves to no usable key, say a reference whose secret is gone).

    ``("host", "", ("", ...), "unreadable")`` for a relative or empty *host_home* and on
    any failure. Read with the loader's own pipeline and without its write-back, as
    ``pod_host_sign_in`` reads the host's preview, so a boot never migrates the host's
    ``config.json``. The lend is looked at only with *host_login*. Never raises.
    """
    from kiro_crew.config.sections_pods import POD_SIGN_IN_HOST

    unread = ("", "no_host_gateway")
    if not os.path.isabs(host_home):
        return POD_SIGN_IN_HOST, "", unread, "unreadable"
    found: list[tuple[str, str, tuple[str, str], str]] = []

    def _lookup() -> None:
        from kiro_crew.config.loader_credentials import (
            CRED_POD_KIRO_API_KEY,
            read_env_file_credential,
        )
        from kiro_crew.config.loader_pipeline import build_config, read_config_document

        cfg = None
        try:
            cfg = build_config(read_config_document())
            mode = cfg.pods.sign_in
        except Exception:  # noqa: BLE001 -- an unread config is the default
            mode = POD_SIGN_IN_HOST
        lend = unread
        if host_login and cfg is not None:
            try:
                lend = _host_login_lend(cfg, live_port)
            except Exception:  # noqa: BLE001 -- an unread lend lends nothing
                lend = unread
        key, why = "", "unreadable"
        try:
            definitive: list[bool] = []
            raw = read_env_file_credential(
                CRED_POD_KIRO_API_KEY, Path(host_home) / ".env", definitive=definitive
            ).strip()
            if definitive == [True]:
                key = usable_key(raw, Path(host_home)).strip() if raw else ""
                why = "" if key else ("unusable" if raw else "absent")
        except Exception:  # noqa: BLE001 -- an unread key is no key
            key, why = "", "unreadable"
        found.append((mode, key, lend, why))

    from kiro_crew.config.paths import run_with_data_home

    try:
        run_with_data_home(Path(host_home), _lookup)
    except Exception:  # noqa: BLE001
        return POD_SIGN_IN_HOST, "", unread, "unreadable"
    return found[0] if found else (POD_SIGN_IN_HOST, "", unread, "unreadable")


def resolve(env_data: Mapping[str, str], host_home: str, *, live_port: int = 0) -> PodSignIn:
    """What this boot applies: the pod's own ``SIGN_IN=``, else the host's saved mode.

    *host_home* is the data home of the host that ran ``pod up``
    (``pod_host_sign_in.HOST_HOME_KEY``), *live_port* its configured dashboard port.
    Blocking (config, ``.env`` and vault reads). Never raises.
    """
    recorded = recorded_mode(env_data)
    if recorded in (MODE_HOST, MODE_NONE):
        return PodSignIn(
            recorded,
            note=(
                ""
                if recorded == MODE_HOST
                else "this computer hands the pod no sign-in (a sign-in made in the pod itself still answers)"
            ),
        )
    saved, key, (socket, problem), why = _read_host(
        host_home, live_port=live_port, host_login=recorded in ("", MODE_HOST_LOGIN)
    )
    if (recorded or saved) == MODE_HOST_LOGIN:
        if problem:
            note = f"{PROBLEMS[problem]}, so this computer hands the pod no sign-in (a sign-in made in the pod itself still answers)"
        else:
            note = "the pod borrows this computer's Kiro Crew sign-in"
        return PodSignIn(MODE_HOST_LOGIN, socket=socket, problem=problem, note=note)
    if (recorded or saved) != MODE_API_KEY:
        return PodSignIn(MODE_HOST)
    if not key:
        return PodSignIn(MODE_HOST, note=f"{_NO_KEY_NOTES[why]}, so the pod signs in as before")
    return PodSignIn(
        MODE_API_KEY, key, note="the pod signs in with the Kiro API key saved for pods"
    )


def apply_to_env(env: MutableMapping[str, str], sign_in: PodSignIn) -> None:
    """Shape the pod gateway's environment for *sign_in*. ``host`` changes nothing."""
    if sign_in.mode not in (MODE_API_KEY, MODE_NONE, MODE_HOST_LOGIN):
        return
    from kiro_crew import pod_host_sign_in
    from kiro_crew.config.loader_credentials import CRED_KIRO_API_KEY, strip_kiro_cli_api_key

    env.pop(pod_host_sign_in.SOCKET_ENV, None)
    strip_kiro_cli_api_key(env)
    if sign_in.mode == MODE_API_KEY and sign_in.key:
        env[CRED_KIRO_API_KEY] = sign_in.key
    if sign_in.mode == MODE_HOST_LOGIN and sign_in.socket:
        env[pod_host_sign_in.SOCKET_ENV] = sign_in.socket


def write_pod_config_flags(home_dir: Path) -> bool:
    """Turn on :data:`CONFIG_FLAGS` in the pod's ``config.json``; True when it wrote.

    The file must exist (the boot writes or seeds it first) and be a regular file
    holding a JSON object whose ``agent`` value, when present, is an object: anything
    else raises :class:`~kiro_crew.pod.runtime.PodError` and the file is left as it
    is. Published through the no-follow writer at 0600. What each setting this turned
    on held before is kept in :data:`FLAGS_RECORD_NAME`, so
    :func:`clear_pod_config_flags` puts exactly that back. Held under the pod config's
    write lock from the first read to the publish, so a ``kirocrew config set`` on the
    same pod home lands before or after it, never inside. Blocking.
    """
    _refuse_local_key_off(home_dir)
    with _pod_config_lock(home_dir):
        return _write_pod_config_flags_locked(home_dir)


def _write_pod_config_flags_locked(home_dir: Path) -> bool:
    from kiro_crew.pod.runtime import PodError

    before = _flags_record(home_dir)
    recorded = dict(before)

    def note(agent: dict) -> bool:
        for name in CONFIG_FLAGS:
            value = agent.get(name)
            if value is True:
                continue  # on already: ours from an earlier boot (recorded) or the pod's own
            if name in agent and not isinstance(value, bool):
                raise PodError(
                    f"the pod config sets agent.{name} to a value that is not true or false"
                )
            # What the setting holds now, the pod's latest choice, is what goes back.
            before[name] = value
        return False

    def turn_on(agent: dict) -> bool:
        changed = [name for name in CONFIG_FLAGS if agent.get(name) is not True]
        agent.update({name: True for name in changed})
        return bool(changed)

    # What the settings held is kept BEFORE they change: a record that cannot be
    # written leaves the config as it was.
    _update_pod_agent_config(home_dir, note)
    if before != recorded:
        _write_flags_record(home_dir, before)
    return _update_pod_agent_config(home_dir, turn_on)


def _refuse_local_key_off(home_dir: Path) -> None:
    """Refuse when the pod's own ``config.local.json`` sets a :data:`CONFIG_FLAGS` setting.

    That file wins over ``config.json``, so a value there other than ``true`` keeps the
    saved key from signing the pod in, or ranks it after the pod's stored sign-in: the
    boot then says so and starts the pod as with ``host`` rather than report
    ``api_key``. Read as the pod's gateway reads it: the file on disk and, where config
    provenance is enforced, its endorsed copy. Strict: a file that is not a short regular
    file, or cannot be read, refuses too. Blocking.
    """
    from kiro_crew import pinned_fs
    from kiro_crew.config import loosening_provenance
    from kiro_crew.config.loosening_provenance import LEAF_CONFIG_LOCAL
    from kiro_crew.pod.runtime import PodError

    target = home_dir / LEAF_CONFIG_LOCAL
    copies: list[bytes] = []
    try:
        st = os.lstat(target)
    except FileNotFoundError:
        st = None
    except OSError as exc:
        raise PodError(f"cannot read the pod override {target}: {type(exc).__name__}") from exc
    if st is not None:
        if not stat.S_ISREG(st.st_mode) or st.st_size > _OVERRIDE_MAX_BYTES:
            raise PodError(f"refusing to read the pod override {target}: not a regular file")
        try:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            fd = os.open(target, flags)
            try:
                copies.append(bounded_read_fd(fd, _OVERRIDE_MAX_BYTES + 1))
            finally:
                os.close(fd)
        except OSError as exc:
            raise PodError(f"cannot read the pod override {target}: {type(exc).__name__}") from exc
    if loosening_provenance.enforcement_active():
        home_fd = os.open(home_dir, pinned_fs.dir_flags())
        try:
            endorsed = loosening_provenance.endorsed_copy_at(home_fd, LEAF_CONFIG_LOCAL)
        finally:
            os.close(home_fd)
        if endorsed is not None:
            copies.append(endorsed)
    for raw in copies:
        try:
            data = json.loads(raw.decode("utf-8-sig"))
        except (ValueError, RecursionError) as exc:
            raise PodError(f"cannot read the pod override {target}: {type(exc).__name__}") from exc
        if not isinstance(data, dict):
            raise PodError(
                f"{target} is not a JSON object, so the pod's gateway ignores its config"
            )
        agent = data.get("agent")
        section: dict = agent if isinstance(agent, dict) else {}
        pinned = [n for n in CONFIG_FLAGS if n in section]
        if any(section[n] is not True for n in pinned) or (
            "agent" in data and agent is not section
        ):
            raise PodError(
                f"{target} sets agent.{' and agent.'.join(pinned) or 'agent'}, which wins "
                "over the settings the saved key needs, so it cannot sign this pod in"
            )


def clear_pod_config_flags(home_dir: Path) -> bool:
    """Put back the settings an ``api_key`` boot turned on in the pod's ``config.json``.

    For a boot in another mode: each setting :func:`write_pod_config_flags` turned on,
    and only those, gets the value it held before (taken out when it had none), so a key
    the boot inherits ranks as it did before the pod ever signed in with the saved key.
    The same checks, writer and lock as :func:`write_pod_config_flags`. True when it
    wrote. Blocking.
    """
    with _pod_config_lock(home_dir):
        return _clear_pod_config_flags_locked(home_dir)


@contextlib.contextmanager
def _pod_config_lock(home_dir: Path) -> Iterator[None]:
    """Hold the sidecar lock ``kirocrew config set`` takes on the pod's ``config.json``."""
    from kiro_crew.config.loader_document import _config_write_lock

    with _config_write_lock(home_dir / "config.json"):
        yield


def _clear_pod_config_flags_locked(home_dir: Path) -> bool:
    from kiro_crew.pod.runtime import PodError

    before = _flags_record(home_dir)
    if not before:
        return False

    def put_back(agent: dict) -> bool:
        # Only a setting that still holds what the boot wrote: one changed since (the
        # pod's "Stop using key", a hand edit) is the pod's own now and stays.
        changed = False
        for name, value in before.items():
            if agent.get(name) is not True:
                continue
            if value is None:
                agent.pop(name, None)
            else:
                agent[name] = value
            changed = True
        return changed

    wrote = _update_pod_agent_config(home_dir, put_back)
    try:
        (home_dir / FLAGS_RECORD_NAME).unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise PodError(f"cannot remove {home_dir / FLAGS_RECORD_NAME}: {exc}") from exc
    return wrote


#: How :data:`FLAGS_RECORD_NAME` spells a setting's earlier value.
_PRIOR_WORDS = {"absent": None, "true": True, "false": False}


def _flags_record(home_dir: Path) -> dict[str, bool | None]:
    """``{setting: earlier value}`` an ``api_key`` boot recorded; ``{}`` when there is none.

    Strict, because both callers rewrite from it: only a missing record reads as none.
    One that is not a regular file, too long, unreadable, or not exactly what
    :func:`_write_flags_record` writes (a cut-off line, an unknown word) raises
    :class:`~kiro_crew.pod.runtime.PodError`, and nothing is rewritten.
    """
    from kiro_crew.pod.runtime import PodError

    target = home_dir / FLAGS_RECORD_NAME
    try:
        st = os.lstat(target)
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise PodError(f"cannot read {target}: {type(exc).__name__}") from exc
    if not stat.S_ISREG(st.st_mode) or st.st_size > _FLAGS_RECORD_MAX_BYTES:
        raise PodError(f"refusing to read {target}: not a short regular file")
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(target, flags)
        try:
            raw = bounded_read_fd(fd, _FLAGS_RECORD_MAX_BYTES + 1)
        finally:
            os.close(fd)
        words = raw.decode("ascii").split()
    except (OSError, ValueError) as exc:
        raise PodError(f"cannot read {target}: {type(exc).__name__}") from exc
    out: dict[str, bool | None] = {}
    for word in words:
        name, _, prior = word.partition("=")
        if name not in CONFIG_FLAGS or prior not in _PRIOR_WORDS or name in out:
            raise PodError(f"refusing to read {target}: not a record this boot wrote")
        out[name] = _PRIOR_WORDS[prior]
    if not raw.endswith(b"\n"):
        raise PodError(f"refusing to read {target}: not a record this boot wrote")
    return out


def _write_flags_record(home_dir: Path, before: dict[str, bool | None]) -> None:
    from kiro_crew import pinned_fs
    from kiro_crew.pod.runtime import PodError

    words = {None: "absent", True: "true", False: "false"}
    pinned_fs.write_file_pinned(
        home_dir / FLAGS_RECORD_NAME,
        " ".join(f"{name}={words[before[name]]}" for name in sorted(before)) + "\n",
        what="pod sign-in settings record",
        mode=0o600,
        refusal=PodError,
    )


def _update_pod_agent_config(home_dir: Path, change: Callable[[dict], bool]) -> bool:
    """Apply *change* to the ``agent`` object of the pod's ``config.json``; write if it did.

    Where config provenance is enforced (Linux with the namespace sandbox), the pod's
    gateway serves its endorsed copy of the file, so the copy is updated with the file,
    as the boot's own seed step does (``runtime_home._prepare_seeded_home_fd``).
    """
    from kiro_crew.pod.runtime import PodError

    target = home_dir / "config.json"
    try:
        st = os.lstat(target)
    except OSError as exc:
        raise PodError(f"cannot read the pod config {target}: {type(exc).__name__}") from exc
    if not stat.S_ISREG(st.st_mode):
        raise PodError(f"refusing to update the pod config {target}: not a regular file")
    try:
        disk = target.read_bytes()
    except OSError as exc:
        raise PodError(f"cannot read the pod config {target}: {type(exc).__name__}") from exc
    out = _changed_config_text(disk, change, target)
    return _publish_pod_config(home_dir, target, disk, out)


def _changed_config_text(raw: bytes, change: Callable[[dict], bool], target: Path) -> str | None:
    """*raw* with *change* applied to its ``agent`` object, or ``None`` when unchanged."""
    from kiro_crew import user_json
    from kiro_crew.pod.runtime import PodError

    try:
        data = json.loads(user_json.strip_utf8_bom(raw.decode("utf-8")))
    except (ValueError, RecursionError) as exc:
        raise PodError(f"cannot read the pod config {target}: {type(exc).__name__}") from exc
    agent = data.get("agent", {}) if isinstance(data, dict) else None
    if not isinstance(agent, dict):
        raise PodError(f"refusing to update the pod config {target}: not a JSON object")
    if not change(agent):
        return None
    if agent:
        data["agent"] = agent
    else:
        data.pop("agent", None)
    try:
        return json.dumps(data, indent=2)
    except (ValueError, RecursionError) as exc:
        raise PodError(f"cannot write the pod config {target}: {type(exc).__name__}") from exc


def _publish_pod_config(home_dir: Path, target: Path, disk: bytes, out: str | None) -> bool:
    """Write *out* (``None``: the file unchanged) as the pod's ``config.json``.

    Where provenance is enforced the endorsed copy, which the pod's gateway serves, is
    written with it; a file with a change waiting for review (on disk, not endorsed) is
    refused with :class:`~kiro_crew.pod.runtime.PodError` and left as it is. True when
    anything was written.
    """
    from kiro_crew import pinned_fs
    from kiro_crew.atomic_write import atomic_write_at
    from kiro_crew.config import loosening_provenance
    from kiro_crew.config.loosening_provenance import LEAF_CONFIG
    from kiro_crew.pod.runtime import PodError

    if not loosening_provenance.enforcement_active():
        if out is None:
            return False
        pinned_fs.write_file_pinned(target, out, what="pod config", mode=0o600, refusal=PodError)
        return True
    home_fd = os.open(home_dir, pinned_fs.dir_flags())
    try:
        endorsed = loosening_provenance.endorsed_copy_at(home_fd, LEAF_CONFIG)
        if endorsed is not None and endorsed != disk:
            # A hand edit waits for the owner's review: neither copy is rewritten under it.
            raise PodError(
                f"the pod config {target} has a change waiting for review; apply or discard "
                "it in the pod first"
            )
        if out is None:
            return False
        with loosening_provenance.endorsing_at(home_fd, LEAF_CONFIG, out):
            atomic_write_at(home_fd, LEAF_CONFIG, out, fsync=True, mode=0o600)
    finally:
        os.close(home_fd)
    return True


def record_applied(home_dir: Path, mode: str, problem: str = "") -> None:
    """Record *mode*, and a :data:`PROBLEMS` code, as what this boot applied.

    Owner-only, without following a link. Raises
    :class:`~kiro_crew.pod.runtime.PodError` when it cannot. Blocking.
    """
    from kiro_crew import pinned_fs
    from kiro_crew.pod.runtime import PodError

    if mode not in MODES:
        raise ValueError(f"not a pod sign-in mode: {mode!r}")
    if problem and problem not in PROBLEMS:
        raise ValueError(f"not a pod sign-in problem: {problem!r}")
    pinned_fs.write_file_pinned(
        home_dir / RECORD_NAME,
        f"{mode} {problem}\n" if problem else f"{mode}\n",
        what="pod sign-in record",
        mode=0o600,
        refusal=PodError,
    )


def _read_record(home_dir: Path) -> tuple[str | None, str | None]:
    """``(mode, problem)`` from the pod's record; ``(None, None)`` when unusable."""
    target = home_dir / RECORD_NAME
    try:
        st = os.lstat(target)
        if not stat.S_ISREG(st.st_mode) or st.st_size > _RECORD_MAX_BYTES:
            return None, None
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(target, flags)
        try:
            raw = bounded_read_fd(fd, _RECORD_MAX_BYTES + 1)
        finally:
            os.close(fd)
        words = raw.decode("ascii").split()
    except (OSError, ValueError):
        return None, None
    if not words or words[0] not in MODES or len(words) > 2:
        return None, None
    problem = words[1] if len(words) == 2 else None
    if problem is not None and problem not in PROBLEMS:
        return None, None
    return words[0], problem


def applied_mode(home_dir: Path) -> str | None:
    """The mode the pod's last boot recorded, or ``None`` when it recorded none.

    ``None`` for a pod booted before the record existed, one that never booted, and a
    record that is a link, not a regular file, too long or not a mode. Never raises.
    """
    return _read_record(home_dir)[0]


def applied_problem(home_dir: Path) -> str | None:
    """The :data:`PROBLEMS` code the pod's last boot recorded, or ``None``. Never raises."""
    return _read_record(home_dir)[1]


def boot_record_path(host_home: Path, name: str) -> Path:
    """Where the boot of pod *name* records its mode in the host's data home *host_home*."""
    from kiro_crew.pod import runtime

    return Path(host_home) / "run" / f"{BOOT_RECORD_PREFIX}{runtime.validate_name(name)}"


def record_boot(host_home: str, name: str, mode: str) -> None:
    """Record in the host's data home that this process, pod *name*'s boot, applied *mode*.

    The boot ``exec``s the pod's gateway, so the pid and start identity written here are
    the gateway's (``pod.runtime.main_pid``). Only :func:`booted_mode` asked with that
    same process reads the mode back, so a record an earlier boot left speaks for no pod.
    Raises :class:`~kiro_crew.pod.runtime.PodError` when it cannot record. Blocking.
    """
    from kiro_crew import pinned_fs, platform_compat
    from kiro_crew.pod.runtime import PodError

    if mode not in MODES:
        raise ValueError(f"not a pod sign-in mode: {mode!r}")
    if not os.path.isabs(host_home):
        raise PodError("no host data home to record the pod's sign-in in")
    pid = os.getpid()
    started = platform_compat.get_process_start_id(pid)
    if not started:
        raise PodError("this process's start identity cannot be read")
    target = boot_record_path(Path(host_home), name)
    try:
        target.parent.mkdir(mode=0o700, exist_ok=True)
    except OSError as exc:
        raise PodError(f"cannot create {target.parent}: {type(exc).__name__}") from exc
    pinned_fs.write_file_pinned(
        target,
        f"{mode} {pid} {started}\n",
        what="pod boot sign-in record",
        mode=0o600,
        refusal=PodError,
    )


def withdraw_boot(host_home: str, name: str) -> None:
    """Remove the host-side record of pod *name*'s boot, if any. Never raises."""
    from kiro_crew import pinned_fs

    if not os.path.isabs(host_home):
        return
    with contextlib.suppress(Exception):
        pinned_fs.unlink_pinned(
            boot_record_path(Path(host_home), name), what="pod boot sign-in record"
        )


def booted_mode(host_home: Path, name: str, pid: int) -> str | None:
    """The mode pod *name*'s running gateway *pid* booted in, from :func:`record_boot`.

    ``None`` when there is no record, it names another process (an earlier boot, or a
    reused pid), or it cannot be read as one. Blocking. Never raises.
    """
    from kiro_crew import pinned_fs, platform_compat

    try:
        text = pinned_fs.read_file_pinned(
            boot_record_path(host_home, name),
            what="pod boot sign-in record",
            max_bytes=_BOOT_RECORD_MAX_BYTES,
        )
    except Exception:  # noqa: BLE001 -- an unread record speaks for no pod
        return None
    words = text.split()
    if len(words) != 3 or words[0] not in MODES or words[1] != str(pid):
        return None
    started = platform_compat.get_process_start_id(pid)
    return words[0] if started and words[2] == started else None
