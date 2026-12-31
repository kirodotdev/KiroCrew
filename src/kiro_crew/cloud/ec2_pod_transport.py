"""The built-in ``aws_ec2`` lane's pod transport: Run Command and Session Manager forwards.

The first implementation of ``platform.interfaces_pods.PodTransport``.
``RealLaunchEngine.pod_transport`` hands it out for a host it launched. Nothing here is new
AWS logic:

* ``run`` is :func:`kiro_crew.cloud.ssm.run_command` (``AWS-RunShellScript`` under
  ``sudo -u ec2-user -i``), reading the result every :data:`POLL_SECS`.
* ``forward`` is :func:`kiro_crew.cloud.ssm.open_port_forward` (the port-forwarding
  session document it names), the forward the dashboard tunnel uses. It counts as
  open only after the plugin printed that it opened the local port
  (``ssm_forward_stdout.port_opened``) and the port answers while the child runs, so
  another local process that took the port first receives nothing.

AWS keeps every Run Command's parameters and output in the account's command history, which
is why core never puts a secret in a script or an answer on any lane.
"""

from __future__ import annotations

import subprocess
from typing import Optional

from kiro_crew.cloud import ssm
from kiro_crew.cloud.ssm_forward_stdout import port_opened
from kiro_crew.platform.interfaces_pods import PodRunResult, PodTransportError

#: Seconds between reads of a script's result: a verb is usually done in a few seconds, and
#: each read is one ``get-command-invocation``.
POLL_SECS = 1.0
#: Seconds before the end of a call's wait by which its command must have started: what
#: started then has that long to take the pod's lock on the host before the call gives up.
START_MARGIN_SECS = 30
#: The interface a forward's local end is on.
LOOPBACK = "127.0.0.1"


class Ec2PodForward:
    """A Session Manager port forward, as ``PodForward``."""

    def __init__(self, proc: Optional[subprocess.Popen], local_port: int) -> None:
        self.proc = proc
        self.local_port = local_port

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def close(self) -> None:
        ssm.kill_port_forward(self.proc)


class Ec2PodTransport:
    """Run Command and port forwards to one launched instance."""

    def __init__(self, instance_id: str, profile: str, region: str) -> None:
        self.instance_id = instance_id
        self.profile = profile
        self.region = region

    def run(self, script: str, *, timeout_secs: float) -> PodRunResult:
        result = ssm.run_command(
            self.instance_id,
            script,
            self.profile,
            self.region,
            total_wait=int(timeout_secs),
            poll_secs=POLL_SECS,
            # Never runs once this call stopped waiting: a late `down` could otherwise
            # remove a pod an `up` started since (SSM drops a command not started by then).
            start_within=max(30, int(timeout_secs) - START_MARGIN_SECS),
        )
        return PodRunResult(
            exit_code=result.exit_code,
            stdout=result.stdout or "",
            stderr=result.stderr or "",
            timed_out=result.status == "TimedOut",
        )

    def forward(self, remote_port: int, *, local_port: int, ready_secs: float) -> Ec2PodForward:
        proc = ssm.open_port_forward(
            self.instance_id,
            remote_port,
            local_port,
            self.profile,
            self.region,
            capture_stdout=True,
        )
        try:
            ready = ssm.wait_for_local_port(
                local_port, LOOPBACK, timeout=ready_secs, proc=proc, opened=port_opened(proc)
            )
        except BaseException:
            # The forward is no one's yet: a failed wait must not leave it running.
            ssm.kill_port_forward(proc)
            raise
        if not ready or proc.poll() is not None:
            ssm.kill_port_forward(proc)
            raise PodTransportError("the SSM port forward did not open")
        return Ec2PodForward(proc, local_port)


__all__ = ["POLL_SECS", "Ec2PodForward", "Ec2PodTransport"]
