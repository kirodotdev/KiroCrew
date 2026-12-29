"""The user data of a Lightsail pod host: stop ssh, register its agent, then prepare.

It carries three values and nothing else from this machine: the activation id, the
activation code and the Region. It must never carry a Kiro API key or pod key, a dashboard
or pod token, an AWS credential, or a path or name from the owner's machine (pinned by a
test). The code is a one-time credential, spent by the registration and then deleted by the
engine; the copies cloud-init keeps on the host are removed once it is spent.

Order matters:

1. its first lines stop and mask the ssh service, because the provider opens ports 22 and
   80 on a new instance and refuses to change them until the instance leaves ``pending``
   (the engine closes them as soon as it may);
2. the agent is told to use the hybrid identity only (``ConsumptionOrder: OnPrem``; AWS's
   documented fix for an agent on Lightsail that picks the metadata identity), then
   registered;
3. the host is prepared (``lightsail_install.prep_script``). The product itself is
   installed later by the engine's Run Command, once the node is proven to be this
   launch's (``lightsail_install.run_script``).
"""

from __future__ import annotations

import re
import shlex

from kiro_crew.cloud import lightsail_install

#: The format ``CreateActivation`` answers an id in.
_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
#: An activation code: 20 to 250 characters; base64-like in practice.
_CODE_RE = re.compile(r"^[A-Za-z0-9+/=_-]{20,250}\Z")
_REGION_RE = re.compile(r"^[a-z]{2}(-[a-z]+)+-[0-9]\Z")
#: The most user data the lane sends; well under what Lightsail accepts.
MAX_BYTES = 16 * 1024
#: The user data's first command: nothing listens on port 22 from then on.
SSH_OFF = (
    "systemctl stop sshd.service sshd.socket >/dev/null 2>&1; "
    "systemctl mask sshd.service sshd.socket >/dev/null 2>&1"
)


def render(*, activation_id: str, activation_code: str, region: str) -> str:
    """The whole user data; raises ``ValueError`` on a value outside its pattern."""
    if not _ID_RE.match(activation_id):
        raise ValueError("the activation id is not in the format Systems Manager answers")
    if not _CODE_RE.match(activation_code):
        raise ValueError("the activation code is not in the format Systems Manager answers")
    if not _REGION_RE.match(region):
        raise ValueError(f"{region!r} is not a Region name")
    q = shlex.quote
    state_dir = lightsail_install.STATE_DIR
    text = f"""#!/bin/bash
{SSH_OFF}
# A Kiro Crew pod host: register the Systems Manager agent, then prepare.
set -u
mkdir -p {state_dir} && chmod 755 {state_dir}
state() {{ printf '%s\\n' "$1" > {state_dir}/state.tmp && mv {state_dir}/state.tmp {state_dir}/state; }}
state registering
mkdir -p /etc/amazon/ssm
[ -f /etc/amazon/ssm/amazon-ssm-agent.json ] \\
  && cp /etc/amazon/ssm/amazon-ssm-agent.json /etc/amazon/ssm/amazon-ssm-agent.json.orig
printf '%s\\n' '{{"Identity":{{"ConsumptionOrder":["OnPrem"]}}}}' > /etc/amazon/ssm/amazon-ssm-agent.json
systemctl stop amazon-ssm-agent >/dev/null 2>&1 || true
amazon-ssm-agent -register -y -id {q(activation_id)} -code {q(activation_code)} \\
  -region {q(region)} >/dev/null 2>&1 || {{ state "failed: agent registration"; exit 1; }}
systemctl enable --now amazon-ssm-agent || {{ state "failed: agent start"; exit 1; }}
# The code is spent: drop every copy cloud-init keeps of this script on the disk.
rm -f /var/lib/cloud/instance/user-data.txt /var/lib/cloud/instance/user-data.txt.i \\
  /var/lib/cloud/instance/scripts/part-* 2>/dev/null || true
{lightsail_install.prep_script()}"""
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise ValueError("the user data is over the lane's size bound")
    return text


__all__ = ["MAX_BYTES", "SSH_OFF", "render"]
