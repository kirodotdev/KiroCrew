"""What a Lightsail pod host runs to install the product, as fixed shell text.

Two halves:

* :func:`prep_script` runs in the user data right after the agent registers: swap, system
  packages (the AWS CLI among them), and Node.js from the official tarball checked against
  its SHA-256. It needs nothing from this machine.
* :func:`run_script` is the one Run Command the engine sends once the node is proven to be
  this launch's: it starts the install (:func:`install_body`, run as root by a transient
  systemd unit, so it outlives the command) unless the host has already started it, then
  waits for it and prints the host's last state line. Sending it again after a gateway
  restart does not start a second install.

The install takes the product the way the EC2 lane does (``ec2.deploy``): a gateway that
runs from a checkout ships its own source (``source.upload_source``), which the host reads
from the launcher's bucket with its node role's credentials, so the host and the gateway
speak the same sign-in hand-over; a released gateway installs its own release tag from the
public repository.

Nothing here is secret, and nothing here may become secret: the text lands in user data and
in Run Command parameters, which the account keeps.

Progress is one line in :data:`STATE_FILE`: ``registering``, ``prepared``, ``installing``,
``done`` or ``failed: <step>``; the full output is in :data:`LOG_FILE` on the host.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from kiro_crew.cloud.ec2 import PUBLIC_REPO_URL
from kiro_crew.cloud.lightsail import RUN_AS

STATE_DIR = "/var/lib/kirocrew-lightsail"
STATE_FILE = f"{STATE_DIR}/state"
LOG_FILE = "/var/log/kirocrew-lightsail.log"
INSTALL_UNIT = "kirocrew-lightsail-install"
STATE_PREPARED = "prepared"
STATE_INSTALLING = "installing"
STATE_DONE = "done"
STATE_FAILED_PREFIX = "failed:"
#: How long the install waits for the user data's preparation to end, in seconds.
PREP_WAIT_SECS = 1200

#: A git ref the clone may name: a release tag or a branch, nothing a shell reads specially.
_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}\Z")
#: The ref installed when no release tag maps onto this build (``resolve_public_ref``'s "").
DEFAULT_REF = "main"
_BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]\Z")
_KEY_RE = re.compile(r"^[A-Za-z0-9!_.*'()/:+=-]{1,512}\Z")
_ACCOUNT_RE = re.compile(r"^[0-9]{12}\Z")
_REGION_RE = re.compile(r"^[a-z]{2}(-[a-z]+)+-[0-9]\Z")


@dataclass(frozen=True)
class NodePins:
    """The Node.js release the EC2 template installs, for x86_64 (Lightsail's only arch)."""

    minimum: str
    version: str
    sha256: str


@dataclass(frozen=True)
class Source:
    """Where the host takes the product from: the gateway's shipped source, or a git ref."""

    ref: str = ""
    bucket: str = ""
    key: str = ""
    account: str = ""
    region: str = ""

    @property
    def shipped(self) -> bool:
        return bool(self.bucket)


@lru_cache(maxsize=1)
def node_pins() -> NodePins:
    """The pins, read from ``templates/kirocrew-ec2.yaml``; raises when they cannot be."""
    text = (Path(__file__).parent / "templates" / "kirocrew-ec2.yaml").read_text(encoding="utf-8")
    minimum = re.search(r"\bNODE_MIN=([0-9]+\.[0-9]+\.[0-9]+)\b", text)
    version = re.search(r"\bNODE_V=(v[0-9]+\.[0-9]+\.[0-9]+)\b", text)
    sha = re.search(r"x86_64\) NODE_ARCH=linux-x64; NODE_SHA=([0-9a-f]{64})\b", text)
    if not (minimum and version and sha):
        raise RuntimeError("the EC2 template's Node.js pins could not be read")
    return NodePins(minimum.group(1), version.group(1), sha.group(1))


def checked_ref(ref: str) -> str:
    """*ref*, or :data:`DEFAULT_REF` for ``""``; refuses one a shell or git reads specially."""
    value = ref or DEFAULT_REF
    if not _REF_RE.match(value) or ".." in value:
        raise ValueError(f"{value!r} is not a git ref this lane installs")
    return value


def checked_source(source: Source) -> Source:
    """*source* with every field matched to its pattern; raises ``ValueError`` otherwise."""
    if not source.shipped:
        return Source(ref=checked_ref(source.ref))
    if not (
        _BUCKET_RE.match(source.bucket)
        and _KEY_RE.match(source.key)
        and ".." not in source.key
        and _ACCOUNT_RE.match(source.account)
        and _REGION_RE.match(source.region)
    ):
        raise ValueError("the shipped source's bucket, key, account or Region is malformed")
    return source


def prep_script() -> str:
    """The user data's preparation half, after the agent registered. No secret, ever."""
    pins = node_pins()
    return f"""
exec >>{LOG_FILE} 2>&1
echo "=== Kiro Crew pod host preparation $(date -u) ==="
fail() {{ echo "PREPARATION FAILED: $1"; state "{STATE_FAILED_PREFIX} $1"; exit 1; }}

if [ ! -e /swapfile ] && [ "$(free -m | awk '/^Swap:/ {{print $2}}')" = "0" ]; then
  ( fallocate -l 4G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=4096 ) \\
    && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile \\
    && echo '/swapfile none swap sw 0 0' >> /etc/fstab || echo "swap skipped"
fi

dnf install -y git tar gzip which unzip python3 python3-pip || fail "system packages"
command -v aws >/dev/null 2>&1 || dnf install -y awscli-2 || fail "the AWS CLI"
dnf install -y python3.12 python3.12-pip || echo "python3.12 unavailable; install.sh provisions one"

NODE_MIN={pins.minimum}
node_ok() {{ printf '%s\\n' "v$NODE_MIN" "$(node --version 2>/dev/null)" | sort -V -C; }}
if ! node_ok; then
  NODE_TARB=node-{pins.version}-linux-x64
  curl --proto '=https' --tlsv1.2 -fsSL \\
    "https://nodejs.org/dist/{pins.version}/$NODE_TARB.tar.gz" -o /tmp/node.tar.gz \\
    || fail "Node.js download"
  echo "{pins.sha256}  /tmp/node.tar.gz" | sha256sum -c - || fail "Node.js checksum"
  tar -xzf /tmp/node.tar.gz -C /usr/local || fail "Node.js extract"
  for b in node npm npx; do ln -sf "/usr/local/$NODE_TARB/bin/$b" "/usr/local/bin/$b"; done
fi
node_ok || fail "Node.js version"
state {STATE_PREPARED}
echo "=== prepared $(date -u) ==="
"""


def _fetch(source: Source) -> str:
    """The shell that puts the product's tree at ``~/kirocrew`` for the run user."""
    q = shlex.quote
    home = f"/home/{RUN_AS}"
    if source.shipped:
        # Root's shared credentials are the node role's (the agent writes them); the run
        # user's would be the provider's own instance role, which reads nothing of ours.
        return f"""
rm -f /tmp/kirocrew-src.tar.gz
HOME=/root aws s3api get-object --region {q(source.region)} --bucket {q(source.bucket)} \\
  --key {q(source.key)} --expected-bucket-owner {q(source.account)} /tmp/kirocrew-src.tar.gz \\
  >/dev/null || fail "source download"
rm -rf {home}/kirocrew && mkdir -p {home}/kirocrew \\
  && tar -xzf /tmp/kirocrew-src.tar.gz -C {home}/kirocrew \\
  && chown -R {RUN_AS}: {home}/kirocrew && rm -f /tmp/kirocrew-src.tar.gz \\
  || fail "source extract"
"""
    return f"""
rm -rf {home}/kirocrew
sudo -u {RUN_AS} -H git clone --depth 1 --branch {q(checked_ref(source.ref))} -- \\
  {q(PUBLIC_REPO_URL)} {home}/kirocrew || fail "source clone"
"""


def install_body(source: Source) -> str:
    """The install itself, run as root by :data:`INSTALL_UNIT`. No secret, ever."""
    source = checked_source(source)
    home = f"/home/{RUN_AS}"
    return f"""#!/bin/bash
set -u
state() {{ printf '%s\\n' "$1" > {STATE_DIR}/state.tmp && mv {STATE_DIR}/state.tmp {STATE_FILE}; }}
exec >>{LOG_FILE} 2>&1
fail() {{ echo "INSTALL FAILED: $1"; state "{STATE_FAILED_PREFIX} $1"; exit 1; }}
waited=0
while [ "$(cat {STATE_FILE} 2>/dev/null)" != {STATE_PREPARED} ]; do
  case "$(cat {STATE_FILE} 2>/dev/null)" in {STATE_FAILED_PREFIX}*) exit 1 ;; esac
  [ "$waited" -ge {PREP_WAIT_SECS} ] && fail "preparation did not finish"
  sleep 5; waited=$((waited + 5))
done
state {STATE_INSTALLING}
echo "=== Kiro Crew install $(date -u) ==="
{_fetch(source)}
cat > /tmp/kcinstall.sh <<'KCINSTALL'
set -e
export PATH="/usr/local/bin:$PATH"
cd {home}/kirocrew
bash install.sh || {{ sleep 20; bash install.sh; }}
export PATH="$HOME/.local/bin:$PATH"
kirocrew kas install
KCINSTALL
chmod 755 /tmp/kcinstall.sh
sudo -u {RUN_AS} -i bash /tmp/kcinstall.sh || fail "Kiro Crew install"
loginctl enable-linger {RUN_AS} || fail "lingering"
state {STATE_DONE}
echo "=== done $(date -u) ==="
"""


def run_script(source: Source, timeout_secs: int, poll_secs: int = 15) -> str:
    """The Run Command that starts the install once and waits for it; prints its state.

    It runs as the run user, so every root step goes through ``sudo -n``. The install is
    started only from ``registering`` or ``prepared``: once the host wrote ``installing``,
    ``done`` or ``failed: ...``, the command only waits and reports, so it may be sent again.
    An ``installing`` whose unit is not running (a reboot or a kill ended it) is started
    again from the top, and a wait that sees the unit end without a final state stops.
    """
    body = install_body(source)
    gone = f"! systemctl is-active --quiet {INSTALL_UNIT}"
    return f"""s=$(cat {STATE_FILE} 2>/dev/null || echo missing)
if [ "$s" = {STATE_INSTALLING} ] && {gone}; then
  s=$(cat {STATE_FILE} 2>/dev/null || echo missing)
  [ "$s" = {STATE_INSTALLING} ] && echo {STATE_PREPARED} | sudo -n tee {STATE_FILE} >/dev/null \\
    && s={STATE_PREPARED}
fi
case "$s" in
  registering|{STATE_PREPARED})
    sudo -n tee {STATE_DIR}/install.sh >/dev/null <<'KCBODY'
{body}KCBODY
    sudo -n chmod 700 {STATE_DIR}/install.sh
    sudo -n systemd-run --unit={INSTALL_UNIT} --collect --quiet /bin/bash {STATE_DIR}/install.sh \\
      || echo "KCLS-START-FAILED"
    ;;
esac
deadline=$(( $(date +%s) + {int(timeout_secs)} ))
while :; do
  s=$(cat {STATE_FILE} 2>/dev/null || echo missing)
  case "$s" in {STATE_DONE}|{STATE_FAILED_PREFIX}*) break ;; esac
  if [ "$s" = {STATE_INSTALLING} ] && {gone}; then
    s=$(cat {STATE_FILE} 2>/dev/null || echo missing)
    case "$s" in {STATE_DONE}|{STATE_FAILED_PREFIX}*) ;; *) s="{STATE_FAILED_PREFIX} install stopped" ;; esac
    break
  fi
  [ "$(date +%s)" -ge "$deadline" ] && break
  sleep {int(poll_secs)}
done
echo "KCLS-STATE $s"
case "$s" in {STATE_FAILED_PREFIX}*) sudo -n tail -n 15 {LOG_FILE} 2>/dev/null | tr -cd '\\11\\12\\40-\\176' ;; esac
"""


def parse_state(stdout: str) -> str:
    """The state :func:`run_script` printed, or ``""`` when it printed none."""
    for line in (stdout or "").splitlines():
        if line.startswith("KCLS-STATE "):
            return line[len("KCLS-STATE ") :].strip()
    return ""


__all__ = [
    "DEFAULT_REF",
    "INSTALL_UNIT",
    "LOG_FILE",
    "NodePins",
    "STATE_DONE",
    "STATE_FAILED_PREFIX",
    "STATE_FILE",
    "STATE_INSTALLING",
    "STATE_PREPARED",
    "Source",
    "checked_ref",
    "checked_source",
    "install_body",
    "node_pins",
    "parse_state",
    "prep_script",
    "run_script",
]
