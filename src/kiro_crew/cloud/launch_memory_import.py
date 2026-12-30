"""Creation import over the EC2 launch's existing SSM channel. No credential crosses it."""

from __future__ import annotations

import re
import shlex

from kiro_crew.cloud import ssm
from kiro_crew.memory_cloud_sync import records

FAILURE = "Could not confirm memory import on the new Crew."
_DELIVERY_SECONDS = 30
_POLL_BUDGET_SECONDS = 900
_DONE = "KIROCREW_LAUNCH_MEMORY_ACTIVE"


def send(instance_id: str, profile: str, region: str, source_id: str, owner_binding: str) -> None:
    if not (
        re.fullmatch(r"i-(?:[0-9a-f]{8}|[0-9a-f]{17})", instance_id)
        and records.is_instance_id(source_id)
        and records.is_owner_binding(owner_binding)
    ):
        raise RuntimeError(FAILURE)
    # The stack's system unit and installer fix the service account and venv.
    # A root-created anonymous pipe delegates
    # this one selection to the service uid; never execute its installed Python as root.
    selection = shlex.quote(f"{source_id}:{owner_binding}")
    script = f"""set -eu -o pipefail
exec 2>/dev/null
home=$(getent passwd ec2-user | cut -d: -f6)
[ -n "$home" ] && [ "$(systemctl show -p User --value kirocrew.service)" = ec2-user ] || exit 1
cd "$home"
systemctl is-active --quiet kirocrew.service
trap 'systemctl start kirocrew.service >/dev/null' EXIT
systemctl stop kirocrew.service >/dev/null
receipt=$(printf '%s' {selection} | timeout -k 10s 12m runuser -u ec2-user -- env -i \\
    HOME="$home" USER=ec2-user LOGNAME=ec2-user PATH="$home/.local/bin:/usr/local/bin:/usr/bin:/bin" \\
    "$home/kirocrew/.venv/bin/python" -I -m kiro_crew.memory_cloud_sync.launch_import)
[ "$receipt" = {_DONE} ]
systemctl start kirocrew.service >/dev/null
trap - EXIT
port=$(systemctl show -p Environment --value kirocrew.service | tr ' ' '\\n' | sed -n 's/^KIROCREW_PORT=//p')
[[ "$port" =~ ^[1-9][0-9]{{0,4}}$ ]] && [ "$port" -le 65535 ] || exit 1
ready=0
for attempt in {{1..30}}; do
    if curl --noproxy '*' -fsS --max-time 2 -o /dev/null "http://127.0.0.1:$port/"; then ready=1; break; fi
    sleep 1
done
[ "$ready" = 1 ]
systemctl is-active --quiet kirocrew.service
printf '%s\\n' {_DONE}"""
    try:
        result = ssm.run_command(
            instance_id,
            script,
            profile,
            region,
            run_as="root",
            start_within=_DELIVERY_SECONDS,
            total_wait=_POLL_BUDGET_SECONDS,
        )
        if result.ok and result.stdout.strip() == _DONE:
            return
    except Exception:
        pass  # SSM diagnostics may carry command text, paths or upstream output.
    raise RuntimeError(FAILURE)
