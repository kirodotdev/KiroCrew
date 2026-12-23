"""Cloud sandbox pools: a provider starts a pool's runners on demand, one lease each.

A pool an admin points at a cloud sandbox provider (E2B, or a service that
speaks E2B's API, such as SPACE) gets its runners from it: :mod:`.cloud_runners` reads the
pool's demand (:func:`~.model.demand`) every pass, starts a sandbox from the
admin's template for each runner it lacks, and runs ``kirocrew server
runner --ephemeral`` in it with a one-use enrollment token. The sandbox is the
lease's isolation, and it serves exactly one lease.

Agent security is the point of the defaults here:

* **One lease, then gone.** Every sandbox runner is ephemeral. Once its lease
  ends (released, expired, or its hold ran out) the runner is idle and draining,
  and the next pass kills the sandbox: no workspace, token or process outlives
  the lease that made it. A chat whose hold ran out is suspended with its sandbox
  for up to ``suspend_days`` first (:mod:`.suspend`), and only it comes back there.
  Its files outlive the sandbox as an encrypted snapshot (``snapshot_days``).
* **A dead man's switch.** A sandbox is created with a short provider timeout
  (:data:`KEEPALIVE_SECONDS`) that each pass extends while it is wanted, so a
  server that stops leaves nothing running past that timeout.
* **A hard lifetime.** No sandbox runs longer than ``max_lifetime_minutes`` at a
  time, busy or not: the provider timeout is never extended beyond it.
* **One-use enrollment.** Each sandbox gets its own enrollment token, revoked
  as soon as it is used; a runner that enrolled with a sandbox's token under any
  name but that sandbox's, or whose sandbox is gone, is revoked with its token.
* **The provider key stays on the server**, sealed at rest
  (:mod:`.store_cloud`), write-only through the API, and never enters a sandbox.

This module is pure: the settings, the plan of one pass (:func:`plan`) and the
template file an admin builds. The provider's API is :mod:`.cloud_e2b`.
Contract: ``docs/system-specs/modules/kirocrew-server.md`` section 4, "Cloud
sandbox pools".
"""

from __future__ import annotations

import ipaddress
import re
import shlex
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Optional
from urllib.parse import urlsplit

PROVIDER_E2B = "e2b"
PROVIDERS = (PROVIDER_E2B,)
DEFAULT_E2B_API_URL = "https://api.e2b.app"
#: What a template is built from. E2B documents Debian-based images.
TEMPLATE_BASE_IMAGE = "python:3.12-slim-bookworm"
TEMPLATE_NODE_VERSION = "22.12.0"
TEMPLATE_NODE_SHA256 = "22982235e1b71fa8850f82edd09cdae7e3f32df1764a9ec298c72d25ef2c164f"
#: The Claude Code adapter at the release Kiro Crew is tested with
#: (``acp.client_claude_session.CLAUDE_ACP_TESTED_VERSION``; a test holds them equal).
TEMPLATE_CLAUDE_ACP = "@agentclientprotocol/claude-agent-acp@0.115.0"
#: The template the build files make, and the files' own names.
TEMPLATE_NAME = "kirocrew-runner"
TEMPLATE_FILE = "e2b.Dockerfile"
TEMPLATE_BUILD_FILE = "build_template.py"
TEMPLATE_CPUS = 2
TEMPLATE_MEMORY_MB = 4096

#: The provider timeout a sandbox is created with and extended to while wanted.
KEEPALIVE_SECONDS = 600
#: How long a new sandbox may take to enroll its runner before it is killed.
BOOT_GRACE_SECONDS = 300
#: How long the provider must keep saying it has no such sandbox before that is believed.
ABSENT_SECONDS = 120.0
#: Two such answers further apart than this do not count as one absence.
ABSENT_GAP_SECONDS = 60.0
#: Sandboxes one pass starts in one pool, so a burst of demand ramps.
MAX_STARTS_PER_PASS = 4
DEFAULT_LIFETIME_MINUTES = 60
MAX_LIFETIME_MINUTES = 24 * 60
MIN_LIFETIME_MINUTES = 5
#: How long an idle chat's sandbox stays suspended before it is purged; 0 never suspends.
DEFAULT_SUSPEND_DAYS = 3
MAX_SUSPEND_DAYS = 30
#: Suspended sandboxes one person keeps in a pool; the oldest is purged for another.
DEFAULT_SUSPEND_PER_PERSON = 3
MAX_SUSPEND_PER_PERSON = 20
#: How long an idle chat's snapshot is kept once its sandbox is gone; 0 saves none.
DEFAULT_SNAPSHOT_DAYS = 14
MAX_SNAPSHOT_DAYS = 365
MAX_CPU = 64
MAX_MEMORY_MB = 256 * 1024
#: The prefix of the enrollment token a sandbox gets; its name is this and the sandbox id.
TOKEN_NAME_PREFIX = "cloud:"
#: The enrollment token's life: enough to boot and enroll, never more.
TOKEN_TTL_SECONDS = 600.0

#: Why a sandbox was stopped, as the status and the audit log name it.
KILL_LIFETIME = "lifetime"
KILL_NEVER_ENROLLED = "never_enrolled"
KILL_REVOKED = "runner_revoked"
KILL_RUNNER_GONE = "runner_gone"
KILL_LEASE_ENDED = "lease_ended"
KILL_SCALE_IN = "scale_in"
KILL_REMOVED = "pool_removed"
KILL_OFF = "turned_off"

_TEMPLATE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")
_HOST_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+")
_KEY_RE = re.compile(r"[\x21-\x7e]{8,512}")
#: The one name that may stand alone and that this server pins without asking DNS.
LOCALHOST = "localhost"
LOCALHOST_PIN = "127.0.0.1"


class Absences:
    """Which sandboxes the provider lately said it does not have, and since when.

    Taking a sandbox for gone ends its chat and its files, and a service that is
    restarting, or a proxy in front of one, may say so of a sandbox that is there. So
    it is believed only once said for :data:`ABSENT_SECONDS`, pass after pass.
    """

    def __init__(self) -> None:
        #: When each was first and last said to be absent.
        self._said: dict[str, tuple[float, float]] = {}

    def absent(self, sandbox_id: str, now: float) -> bool:
        """Note that the provider says it lacks this one; whether to believe it."""
        self._said = {
            box_id: said
            for box_id, said in self._said.items()
            if 0 <= now - said[1] <= ABSENT_GAP_SECONDS
        }
        first, _last = self._said.get(sandbox_id, (now, now))
        self._said[sandbox_id] = (first, now)
        return now - first >= ABSENT_SECONDS

    def present(self, sandbox_id: str) -> None:
        self._said.pop(sandbox_id, None)


class CloudError(ValueError):
    """A cloud setting this server refuses; ``field`` names it."""

    def __init__(self, field_name: str, message: str) -> None:
        super().__init__(f"{field_name}: {message}")
        self.field = field_name


@dataclass(frozen=True)
class CloudSettings:
    provider: str = PROVIDER_E2B
    template: str = ""
    #: The provider's API, for an E2B-compatible service or a self-hosted E2B.
    api_url: str = DEFAULT_E2B_API_URL
    #: Where its sandboxes answer (``<port>-<id>.<domain>``, ``host`` or ``host:port``);
    #: empty derives it from ``api_url``.
    sandbox_domain: str = ""
    #: A loopback address the API and sandbox names connect to without asking DNS,
    #: like curl's ``--resolve``; empty asks DNS. Only it, a loopback ``api_url`` or
    #: ``localhost`` allow ``http://``, so the key never crosses a network in clear.
    connect_to: str = ""
    #: 0 is the template's own size.
    cpu_count: int = 0
    memory_mb: int = 0
    max_lifetime_minutes: int = DEFAULT_LIFETIME_MINUTES
    suspend_days: int = DEFAULT_SUSPEND_DAYS
    suspend_per_person: int = DEFAULT_SUSPEND_PER_PERSON
    snapshot_days: int = DEFAULT_SNAPSHOT_DAYS

    @property
    def domain(self) -> str:
        if self.sandbox_domain:
            return self.sandbox_domain
        host = urlsplit(self.api_url).hostname or ""
        return host[4:] if host.startswith("api.") else host

    @property
    def scheme(self) -> str:
        """The API's scheme, which the sandboxes' daemons share."""
        return urlsplit(self.api_url).scheme

    @property
    def pin(self) -> str:
        """The loopback address every name of this pool connects to, or empty for DNS.

        Always set when the scheme is ``http``, so a clear-text connection never
        follows a DNS answer that could change.
        """
        if self.connect_to:
            return self.connect_to
        host = urlsplit(self.api_url).hostname or ""
        if host == LOCALHOST:
            return LOCALHOST_PIN
        address = _address(host)
        return str(address) if address is not None and address.is_loopback else ""

    def to_public(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "template": self.template,
            "api_url": self.api_url,
            "sandbox_domain": self.sandbox_domain,
            "connect_to": self.connect_to,
            "cpu_count": self.cpu_count,
            "memory_mb": self.memory_mb,
            "max_lifetime_minutes": self.max_lifetime_minutes,
            "suspend_days": self.suspend_days,
            "suspend_per_person": self.suspend_per_person,
            "snapshot_days": self.snapshot_days,
        }


def _address(host: str) -> Optional[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def _name_ok(host: str) -> bool:
    return host == LOCALHOST or bool(_HOST_RE.fullmatch(host))


def _api_url(value: object, connect_to: str) -> str:
    """The provider's API address: https, or http only to this machine (see ``pin``)."""
    text = value.strip().rstrip("/") if isinstance(value, str) else ""
    parts = urlsplit(text)
    try:
        parts.port
    except ValueError:
        raise CloudError("api_url", "has a port that is not a number from 1 to 65535") from None
    host = parts.hostname or ""
    address = _address(host)
    if (
        parts.scheme not in ("https", "http")
        or not host
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
        or (address is None and not _name_ok(host))
    ):
        raise CloudError("api_url", "must be an https:// address with no user, query or fragment")
    if connect_to and address is not None:
        raise CloudError("connect_to", "applies to a named api_url; this one is an address")
    local = host == LOCALHOST or bool(connect_to) or (address is not None and address.is_loopback)
    if parts.scheme == "http" and not local:
        raise CloudError(
            "api_url",
            "must be https://; http:// is only for this machine: a loopback address, "
            "localhost, or a name with connect_to set",
        )
    return text


def _connect_to(value: object) -> str:
    if not value:
        return ""
    text = value.strip() if isinstance(value, str) else ""
    address = _address(text)
    if address is None or not address.is_loopback:
        raise CloudError("connect_to", "must be a loopback address, such as 127.0.0.1")
    return str(address)


def _sandbox_domain(value: object) -> str:
    if not value:
        return ""
    text = value.strip().lower() if isinstance(value, str) else ""
    host, sep, port = text.rpartition(":") if ":" in text else (text, "", "")
    if not _name_ok(host) or (
        sep and not (port.isdigit() and not port.startswith("0") and int(port) <= 65535)
    ):
        raise CloudError(
            "sandbox_domain", "must be a domain name with an optional port, such as e2b.app"
        )
    return text


def _whole(raw: Mapping[str, Any], key: str, default: int, low: int, high: int) -> int:
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise CloudError(key, f"must be a whole number from {low} to {high}")
    return value


def parse_settings(raw: Mapping[str, Any]) -> CloudSettings:
    """A cloud setting document, checked whole; :class:`CloudError` names the bad field."""
    provider = raw.get("provider", PROVIDER_E2B)
    if provider not in PROVIDERS:
        raise CloudError("provider", f"must be one of {', '.join(PROVIDERS)}")
    template = raw.get("template")
    if not isinstance(template, str) or not _TEMPLATE_RE.fullmatch(template.strip()):
        raise CloudError("template", "names the provider's template: letters, digits, '.:/_-'")
    connect_to = _connect_to(raw.get("connect_to"))
    api_url = _api_url(raw.get("api_url") or DEFAULT_E2B_API_URL, connect_to)
    domain = _sandbox_domain(raw.get("sandbox_domain"))
    memory = _whole(raw, "memory_mb", 0, 0, MAX_MEMORY_MB)
    if memory and memory < 128:
        raise CloudError("memory_mb", "must be 0 (the template's) or at least 128")
    return CloudSettings(
        provider=provider,
        template=template.strip(),
        api_url=api_url,
        sandbox_domain=domain,
        connect_to=connect_to,
        cpu_count=_whole(raw, "cpu_count", 0, 0, MAX_CPU),
        memory_mb=memory,
        max_lifetime_minutes=_whole(
            raw,
            "max_lifetime_minutes",
            DEFAULT_LIFETIME_MINUTES,
            MIN_LIFETIME_MINUTES,
            MAX_LIFETIME_MINUTES,
        ),
        suspend_days=_whole(raw, "suspend_days", DEFAULT_SUSPEND_DAYS, 0, MAX_SUSPEND_DAYS),
        suspend_per_person=_whole(
            raw, "suspend_per_person", DEFAULT_SUSPEND_PER_PERSON, 1, MAX_SUSPEND_PER_PERSON
        ),
        snapshot_days=_whole(raw, "snapshot_days", DEFAULT_SNAPSHOT_DAYS, 0, MAX_SNAPSHOT_DAYS),
    )


def check_key(value: object) -> str:
    """A provider API key as typed: printable, no spaces, 8 to 512 characters."""
    text = value.strip() if isinstance(value, str) else ""
    if not _KEY_RE.fullmatch(text):
        raise CloudError("api_key", "must be the provider's API key")
    return text


def key_context(pool_id: str) -> str:
    """The secret box context a pool's provider key is sealed under."""
    return "pool-cloud-key:" + pool_id


# -- one pass ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Sandbox:
    """A sandbox the provider lists for this pool."""

    id: str
    started_at: float
    #: When the provider stops it unless its timeout is extended.
    end_at: float
    paused: bool = False


@dataclass(frozen=True)
class SandboxRunner:
    """The runner a sandbox enrolled, as the plan reads it."""

    active: bool
    online: bool
    busy: bool
    draining: bool


@dataclass(frozen=True)
class Plan:
    start: int
    #: ``(sandbox id, reason)``.
    kill: tuple[tuple[str, str], ...]
    #: ``(sandbox id, seconds)``: extend the provider timeout to now + seconds.
    extend: tuple[tuple[str, int], ...]
    #: Sandboxes kept, and of them the ones not enrolled yet.
    running: int
    booting: int


def plan(
    *,
    sandboxes: Iterable[Sandbox],
    runners: Mapping[str, SandboxRunner],
    desired: int,
    others_online: int,
    now: float,
    lifetime_seconds: float,
    handed: Optional[Iterable[str]] = None,
) -> Plan:
    """What one pass does to a pool's sandboxes: pure, so every rule is one test.

    ``runners`` maps a sandbox id to the runner it enrolled (a sandbox runner is
    named for its sandbox); ``desired`` is the pool's demand in runners, and
    ``others_online`` the pool's runners that are not sandboxes, which serve part
    of it. A sandbox is killed when it is past its lifetime, never enrolled within
    the boot grace, its runner was revoked or went away, or its one lease ended;
    then idle ones go while more run than the pool wants; then sandboxes start
    for the rest, at most :data:`MAX_STARTS_PER_PASS`.

    ``handed`` names the sandboxes holding a live enrollment token, the ones a
    start got as far as handing the runner command. A sandbox with neither a
    runner nor a token was orphaned mid-start (the server stopped between
    creating it and handing it the command), so it is killed at once instead of
    holding a booting slot until the grace ends. A sandbox with no runner is
    never extended, so even one this server cannot kill ends at its provider
    timeout. ``None`` skips the token rule.
    """
    tokened = None if handed is None else set(handed)
    kill: list[tuple[str, str]] = []
    kept: list[tuple[Sandbox, Optional[SandboxRunner]]] = []
    for box in sorted(sandboxes, key=lambda b: (b.started_at, b.id)):
        runner = runners.get(box.id)
        if now >= box.started_at + lifetime_seconds:
            kill.append((box.id, KILL_LIFETIME))
        elif runner is None:
            if (tokened is not None and box.id not in tokened) or (
                now - box.started_at > BOOT_GRACE_SECONDS
            ):
                kill.append((box.id, KILL_NEVER_ENROLLED))
            else:
                kept.append((box, None))
        elif not runner.active:
            kill.append((box.id, KILL_REVOKED))
        elif not runner.online:
            kill.append((box.id, KILL_RUNNER_GONE))
        elif runner.draining and not runner.busy:
            kill.append((box.id, KILL_LEASE_ENDED))
        else:
            kept.append((box, runner))
    target = max(0, desired - others_online)
    excess = len(kept) - target
    if excess > 0:
        # The longest-idle first: a newer sandbox is as good and lives longer.
        idle = [box.id for box, r in kept if r is not None and not r.busy]
        for box_id in idle[:excess]:
            kill.append((box_id, KILL_SCALE_IN))
        gone = set(idle[:excess])
        kept = [(box, r) for box, r in kept if box.id not in gone]
    start = max(0, min(MAX_STARTS_PER_PASS, target - len(kept)))
    extend: list[tuple[str, int]] = []
    for box, runner in kept:
        if runner is None:
            continue
        until = min(now + KEEPALIVE_SECONDS, box.started_at + lifetime_seconds)
        if box.end_at - now < KEEPALIVE_SECONDS / 2 and until > box.end_at + 1:
            extend.append((box.id, max(1, int(until - now))))
    return Plan(
        start=start,
        kill=tuple(kill),
        extend=tuple(extend),
        running=len(kept),
        booting=sum(1 for _box, r in kept if r is None),
    )


# -- the runner in a sandbox ---------------------------------------------------------------


def runner_command(public_url: str, sandbox_id: str, labels: Iterable[str] = ()) -> str:
    """The shell line a sandbox runs: its runner, detached, named for the sandbox.

    The enrollment token arrives in the environment
    (``KIROCREW_SERVER_ENROLLMENT_TOKEN``), never on the command line. The
    line fails with 127 when the template has no ``kirocrew``, which the status
    then names.
    """
    parts = [
        "kirocrew server runner",
        f"--server {shlex.quote(public_url)}",
        "--ephemeral",
        "--engine none",
        f"--name {shlex.quote(sandbox_id)}",
    ]
    joined = ",".join(labels)
    if joined:
        parts.append(f"--labels {shlex.quote(joined)}")
    runner = " ".join(parts)
    return (
        "command -v kirocrew >/dev/null 2>&1 || exit 127; "
        f"nohup setsid {runner} >/tmp/kirocrew-runner.log 2>&1 </dev/null &"
    )


def template_dockerfile() -> str:
    """The Dockerfile an admin builds their template from, on E2B or SPACE.

    Debian, Claude Code and a Kiro Crew wheel the admin puts beside the file. The
    lines only use what E2B's SDK takes from a Dockerfile (one stage; ``FROM``,
    ``RUN``, ``COPY``; it prints a warning for a comment). npm can leave out the package holding Claude Code's own
    program, so it is then fetched at the SDK's version. The last line starts the
    runner and what a chat's tools start in the sandbox, so a wheel that cannot run
    them fails the build instead of a chat.
    """
    node = f"node-v{TEMPLATE_NODE_VERSION}-linux-x64.tar.xz"
    return f"""\
FROM {TEMPLATE_BASE_IMAGE}

RUN apt-get update \\
 && apt-get install -y --no-install-recommends \\
    ca-certificates curl git procps ripgrep xz-utils \\
 && rm -rf /var/lib/apt/lists/*

RUN curl -fsSLo /tmp/{node} https://nodejs.org/dist/v{TEMPLATE_NODE_VERSION}/{node} \\
 && echo "{TEMPLATE_NODE_SHA256}  /tmp/{node}" | sha256sum -c - \\
 && tar -xJf /tmp/{node} -C /usr/local --strip-components=1 \\
 && rm /tmp/{node}

RUN npm install -g {TEMPLATE_CLAUDE_ACP} \\
 && cd /usr/local/lib/node_modules/@agentclientprotocol/claude-agent-acp/node_modules/@anthropic-ai \\
 && VERSION="$(node -p "require('./claude-agent-sdk/package.json').version")" \\
 && NATIVE=claude-agent-sdk-linux-x64 \\
 && {{ [ -x "$NATIVE/claude" ] || {{ mkdir -p "$NATIVE" \\
 && curl -fsSLo /tmp/native.tgz "https://registry.npmjs.org/@anthropic-ai/$NATIVE/-/$NATIVE-$VERSION.tgz" \\
 && tar -xzf /tmp/native.tgz -C "$NATIVE" --strip-components=1 && rm /tmp/native.tgz; }}; }} \\
 && "$NATIVE/claude" --version

COPY kirocrew-*.whl /tmp/
RUN pip install --no-cache-dir /tmp/kirocrew-*.whl && rm /tmp/kirocrew-*.whl
RUN kirocrew server runner --help >/dev/null \\
 && python3 -I -m kiro_crew.connected_servers.lease_gateway --help >/dev/null
"""


def template_command() -> str:
    """What builds the template: E2B's Python SDK, at the version SPACE tests against.

    ``E2B_API_URL`` and ``E2B_DOMAIN`` are hosted E2B's; the portal puts a service of
    one's own in their place, so the same files do for both.
    """
    return (
        f"export E2B_API_KEY=... E2B_API_URL={DEFAULT_E2B_API_URL} E2B_DOMAIN=e2b.app\n"
        "pip install e2b==2.21.1\n"
        f"python {TEMPLATE_BUILD_FILE}"
    )


def template_build_script() -> str:
    """The script :func:`template_command` runs; the SDK reads the address and key itself.

    It puts the wheel's own name into the Dockerfile: SPACE looks for a ``COPY`` source
    by its literal name, so ``kirocrew-*.whl`` fails there ("source path not found").
    """
    return (
        "from pathlib import Path\n\n"
        "from e2b import Template\n\n"
        "# Put one Kiro Crew wheel (kirocrew-<version>-py3-none-any.whl) beside this file.\n"
        'wheels = list(Path(".").glob("kirocrew-*.whl"))\n'
        "if len(wheels) != 1:\n"
        '    raise SystemExit("Put one kirocrew-<version>-py3-none-any.whl in this folder.")\n\n'
        "# SPACE copies a file by its exact name, not by a pattern.\n"
        f'dockerfile = Path("{TEMPLATE_FILE}").read_text(encoding="utf-8")\n'
        'dockerfile = dockerfile.replace("kirocrew-*.whl", wheels[0].name)\n'
        'template = Template(file_context_path=".").from_dockerfile(dockerfile)\n'
        "Template.build(\n"
        "    template,\n"
        f'    "{TEMPLATE_NAME}",\n'
        f"    cpu_count={TEMPLATE_CPUS},\n"
        f"    memory_mb={TEMPLATE_MEMORY_MB},\n"
        "    on_build_logs=print,\n"
        ")\n"
    )
