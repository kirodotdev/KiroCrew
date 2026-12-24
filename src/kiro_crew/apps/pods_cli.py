"""``ctx.pods.cli``: the pod CLI calls an app makes, run by the gateway outside the sandbox.

An app's pod calls (Dev Fleet's Up, Restart, Down and its pod reads) run the pod CLI as
a sandboxed child of the gateway (backend SDK ``sandboxed_argv_async`` with
``keep_session_services=True``). On a host whose pods are ``systemd --user`` units,
launchd agents or scheduled tasks, the service manager starts each pod outside the
sandbox, so that works. On a Linux host with no user manager pods are detached
processes (:mod:`kiro_crew.pod.detached`), and a sandboxed CLI can neither start one
outside the sandbox nor read a pod's process identity, which is in another user
namespace. So there, and only there (:func:`required`), the gateway runs the pod CLI
itself, as its own child, for the calls :func:`admission` admits.

The gateway refuses to build a missing or stale venv; the app prepares it in its sandbox.
It refuses the KAS engine-root override because checking it would run checkout code
outside the sandbox; the env-file write, port claim, and start and stop by recorded
identity still run there.
The grammar keeps out every flag that reads host state the sandbox hides (``--seed``
with a directory clones a config) or changes how far the pod's gateway trusts its tools
(``--approval``, ``--crons``), and ``--provision``. ``restart`` needs the checkout the
app expects and refuses a pod pinned elsewhere. Every call writes one ``pod.cli`` row.
"""

from __future__ import annotations

import os
import re
import subprocess
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.subprocess_utf8 import UTF8_TEXT

#: Refused: this host's pods are service-manager units; the sandboxed spawn reaches them.
NOT_REQUIRED = "not_required"
#: Refused: the call is not one :func:`admission` admits.
NOT_ADMITTED = "not_admitted"

#: The longest one call may run, as Dev Fleet's relay bounds a relayed call.
MAX_TIMEOUT_SECS = 600
#: The most log lines one ``pod logs`` call may ask for.
MAX_LOG_LINES = 1000

_LS_FLAGS = frozenset({"--json", "--orphans", "--usage"})
_COUNT_RE = re.compile(r"[1-9][0-9]{0,3}")
_VALUE_RE = re.compile(r"[0-9][0-9A-Za-z%.]{0,15}")
_ENV_KEY_RE = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
#: The environment names the CLI child gets from the gateway's, besides ``LC_*`` and
#: ``KIROCREW_*`` (never ``KIROCREW_SANDBOX_*``): the login session's, the gateway's own
#: import path, and package-index settings. Other names and credentials stay with the gateway.
_KEPT_ENV = frozenset(
    {
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "LANG",
        "LANGUAGE",
        "TZ",
        "PATH",
        "PYTHONPATH",
        "TMPDIR",
        "XDG_RUNTIME_DIR",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "no_proxy",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "PIP_INDEX_URL",
        "PIP_EXTRA_INDEX_URL",
        "PIP_NO_INDEX",
        "PIP_FIND_LINKS",
        "PIP_TRUSTED_HOST",
        "PIP_CERT",
        "PIP_CACHE_DIR",
        "UV_INDEX",
        "UV_INDEX_URL",
        "UV_DEFAULT_INDEX",
        "UV_EXTRA_INDEX_URL",
        "UV_FIND_LINKS",
        "UV_NO_INDEX",
        "UV_OFFLINE",
        "UV_CACHE_DIR",
    }
)
_KEPT_PREFIXES = ("LC_", "KIROCREW_")
#: A kept name that holds one of these is still dropped: a client secret, a password.
_SECRET_WORDS = re.compile(r"SECRET|PASSWORD|PASSWD|TOKEN|CREDENTIAL|_KEY$|APIKEY")
#: A value holding a URL with a user part (``https://user:pass@host``) is dropped too: an
#: index or proxy URL can carry the gateway's credential whatever its name says.
_URL_USERINFO = re.compile(r"//[^/\s@]*@")


def required() -> bool:
    """Whether an app's pod CLI calls must go through :func:`run` on this host."""
    from kiro_crew.pod import detached

    return detached.selected()


def _pod_name(value: str) -> bool:
    from kiro_crew.pod import runtime as rt

    try:
        rt.validate_name(value)
    except rt.PodError:
        return False
    return True


def _absolute(value: str) -> bool:
    return bool(value) and "\x00" not in value and os.path.isabs(value)


def _options(rest: list[str], *, valued: frozenset[str], switches: frozenset[str]) -> dict:
    """``rest`` as ``{flag: value}`` (``"true"`` for a switch), or raise ``ValueError``.

    Each flag at most once, except ``--env=``, collected as a list. A value never
    starts with ``-``, so a flag cannot be smuggled in as one.
    """
    seen: dict[str, Any] = {}
    i = 0
    while i < len(rest):
        token = rest[i]
        if token.startswith("--env=") and "--env" in valued:
            key, sep, _value = token[len("--env=") :].partition("=")
            if not sep or not _ENV_KEY_RE.fullmatch(key) or "\x00" in token:
                raise ValueError(f"malformed {token[:16]!r}")
            seen.setdefault("--env", []).append(token)
            i += 1
            continue
        if token.startswith("--sign-in=") and "--sign-in" in valued:
            flag, value = "--sign-in", token[len("--sign-in=") :]
            i += 1
        elif token in switches:
            flag, value = token, "true"
            i += 1
        elif (
            token in valued
            and token != "--env"
            and i + 1 < len(rest)
            and not rest[i + 1].startswith("-")
        ):
            flag, value = token, rest[i + 1]
            i += 2
        else:
            raise ValueError(f"{token[:32]!r} is not admitted")
        if flag in seen:
            raise ValueError(f"{flag} twice")
        seen[flag] = value
    return seen


def admission(args: list[str], expected_checkout: str | None) -> str:
    """Why ``kirocrew pod <args>`` is not admitted, or ``""`` when it is."""
    if not isinstance(args, list) or not args or not all(isinstance(a, str) for a in args):
        return "args is not a non-empty list of strings"
    verb, rest = args[0], args[1:]
    if verb == "ls":
        ok = "--json" in rest and len(set(rest)) == len(rest) and set(rest) <= _LS_FLAGS
        return "" if ok else "pod ls takes --json, --orphans and --usage only"
    if not rest or not _pod_name(rest[0]):
        return f"pod {verb} needs a pod name first"
    name, rest = rest[0], rest[1:]
    del name
    if verb == "status":
        return "" if rest == ["--json"] else "pod status takes --json only"
    if verb == "logs":
        ok = (
            len(rest) == 3
            and rest[:2] == ["--json", "-n"]
            and _COUNT_RE.fullmatch(rest[2]) is not None
            and int(rest[2]) <= MAX_LOG_LINES
        )
        return "" if ok else f"pod logs takes --json -n <1..{MAX_LOG_LINES}> only"
    if verb == "down":
        ok = (
            len(rest) >= 3
            and rest[:2] == ["--json", "--expect-checkout"]
            and _absolute(rest[2])
            and rest[3:] in ([], ["--expect-missing"])
        )
        return "" if ok else "pod down takes --json --expect-checkout <path> only"
    if verb in ("up", "restart"):
        valued = {"--memory", "--cpu", "--wait-secs"}
        switches = {"--json"}
        if verb == "up":
            valued |= {"--checkout", "--env", "--sign-in"}
            switches |= {"--no-token"}
        try:
            seen = _options(rest, valued=frozenset(valued), switches=frozenset(switches))
        except ValueError as exc:
            return f"pod {verb}: {exc}"
        if "--json" not in seen:
            return f"pod {verb} needs --json"
        for flag in ("--memory", "--cpu"):
            if flag in seen and not _VALUE_RE.fullmatch(seen[flag]):
                return f"pod {verb}: {flag} is not a size or a quota"
        if "--wait-secs" in seen and _COUNT_RE.fullmatch(seen["--wait-secs"]) is None:
            return f"pod {verb}: --wait-secs is not a whole number of seconds"
        if verb == "up":
            if "--no-token" not in seen or not _absolute(str(seen.get("--checkout", ""))):
                return "pod up needs --no-token and --checkout <absolute path>"
            # Defer the pod modules until an up request, off the gateway's import path.
            from kiro_crew.pod.env_overrides import KAS_ENGINE_DIR_KEY  # noqa: PLC0415
            from kiro_crew.pod.sign_in import CLI_CHOICES  # noqa: PLC0415

            engine_override = f"--env={KAS_ENGINE_DIR_KEY}="
            if any(entry.startswith(engine_override) for entry in seen.get("--env", [])):
                return (
                    "the gateway-side pod CLI does not take an engine-root override "
                    "because checking it runs checkout code outside the sandbox"
                )
            if "--sign-in" in seen and seen["--sign-in"] not in CLI_CHOICES:
                return f"pod up: --sign-in is {', '.join(CLI_CHOICES)}"
        elif not isinstance(expected_checkout, str) or not _absolute(expected_checkout):
            return "pod restart needs expected_checkout, an absolute path"
        return ""
    return f"pod {verb[:32]!r} is not admitted"


def child_env(environ: dict[str, str] | None = None) -> dict[str, str]:
    """The names of the gateway's environment the CLI child needs, and no credential."""
    from kiro_crew.config.loader import CREDENTIAL_KEYS

    source = os.environ if environ is None else environ
    dropped = set(CREDENTIAL_KEYS)
    return {
        key: value
        for key, value in source.items()
        if (key in _KEPT_ENV or key.startswith(_KEPT_PREFIXES))
        and not key.startswith("KIROCREW_SANDBOX_")
        and key not in dropped
        and not _SECRET_WORDS.search(key)
        and not _URL_USERINFO.search(value)
    }


def _spawn_cli(args: list[str], timeout: int) -> tuple[int, str, str]:
    """Run the gateway's own ``python -m kiro_crew pod <args>``: ``(rc, stdout, stderr)``."""
    from kiro_crew.pod.provision import NO_BUILD_ENV

    argv = [*platform_compat.isolated_python_argv("-P", "-m", "kiro_crew"), "pod", *args]
    try:
        done = platform_compat.run_killing_tree_on_timeout(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            env={**child_env(), NO_BUILD_ENV: "1"},  # checkout builds stay in the sandbox
            # No cwd: in the gateway's working directory a relative value the child keeps
            # (a pod path override, PYTHONPATH) names what it names in the gateway.
            start_new_session=True,
            **UTF8_TEXT,
        )
    except subprocess.TimeoutExpired:
        return -1, "", f"timeout ({timeout}s)"
    except OSError as exc:
        return -1, "", f"spawn failed: {exc}"
    return done.returncode, done.stdout or "", done.stderr or ""


def pin_refusal(name: str, expected_checkout: str) -> str:
    """Why pod *name* is not pinned to *expected_checkout*, or ``""``. Blocking."""
    from kiro_crew.pod import read_json
    from kiro_crew.pod.config import PodConfig

    return read_json.pin_refusal(PodConfig.load(), name, expected_checkout) or ""
