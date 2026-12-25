"""The attach lane: a machine the owner already has, reached over SSH, as an app's host.

Nothing is launched and nothing is billed. The owner types an ssh destination on their
own page (``dashboard/handlers_hosts_attach.py``), and the machine becomes a host that
``ctx.hosts`` lists for one named app, on this lane. The record is a ``LaunchJob`` (so the
launch lock, ``app_pods`` and ``app_pod_tips`` work as for a launched host) whose
``profile`` is the destination and whose :attr:`~kiro_crew.cloud.launch_job.LaunchJob.attach`
holds the port, the preflight and the owner's acknowledgement.

The lane is core's own: :data:`ATTACH_REMOTE_PROVISIONER` is offered to apps on every
POSIX gateway whatever ``remote_provisioners`` provider is composed, so it needs no code
from an edition. Its only engine method is :meth:`AttachEngine.pod_transport`; it cannot
be launched (``ctx.hosts.launch`` refuses ``attach_only``), and removing a host detaches it
(``apps/hosts_attach.py``): the machine is never deleted, stopped or changed.
"""

from __future__ import annotations

from typing import Any, Optional

from kiro_crew.platform.interfaces import RemoteProvisioner

#: The lane id a record names as ``provider_id``.
ATTACH_PROVISIONER_ID = "ssh_attach"

ATTACH_REMOTE_PROVISIONER = RemoteProvisioner(
    id=ATTACH_PROVISIONER_ID,
    kind=ATTACH_PROVISIONER_ID,
    label="A machine you already have (SSH)",
    posix_only=True,
    pod_transport=("run", "forward"),
    billed_to_owner=False,
    short_label="SSH",
    attaches=True,
)


#: The one line a page shows before an attach, with ``{user}`` the remote user ``ssh -G``
#: resolves (the attach route answers it as ``remote_user``).
ATTACH_NOTICE = "A pod there runs as {user} and can read and change that user's files."


#: The stable id of the sentence. A page renders it in the owner's language from its own
#: catalogue under this id, with :func:`notice_view`'s ``notice_params``; core answers the
#: English sentence beside it.
ATTACH_NOTICE_ID = "attach_notice"


def attach_notice(user: str) -> str:
    """The attach sentence for remote *user*."""
    return ATTACH_NOTICE.format(user=user or "the ssh user")


def notice_view(user: str) -> dict[str, Any]:
    """``{"notice", "notice_id", "notice_params"}``: the English sentence, its id and the
    values a page fills into its own translation (``{"user"}``)."""
    return {
        "notice": attach_notice(user),
        "notice_id": ATTACH_NOTICE_ID,
        "notice_params": {"user": user or "the ssh user"},
    }


def is_attached(job: Any) -> bool:
    """Whether *job* is an attached host rather than a launch."""
    return getattr(job, "provider_id", "") == ATTACH_PROVISIONER_ID


def attach_port(job: Any) -> int:
    """The port the owner typed for *job*, or ``0`` for their configuration's own."""
    value = (getattr(job, "attach", None) or {}).get("port", 0)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


class AttachEngine:
    """The lane's engine for one attached host: it hands out the ssh transport."""

    def __init__(self, job: Any) -> None:
        self.destination = str(job.profile)
        seen = getattr(job, "attach", None) or {}
        # The account the attachment checked: every call names it, so the alias cannot
        # move this host's pods to another account without a new attachment.
        self.pinned: Optional[tuple[str, str]] = (
            (str(seen["hostname"]), str(seen.get("user") or "")) if seen.get("hostname") else None
        )
        recorded = seen.get("resolved_port")
        self.port = (
            recorded
            if self.pinned and isinstance(recorded, int) and not isinstance(recorded, bool)
            else attach_port(job)
        )

    def pod_transport(self, *, instance_id: str, tag: str, profile: str, region: str) -> Any:
        """The ``SshPodTransport`` to this host (``cloud/ssh_pod_transport.py``)."""
        from kiro_crew.cloud.ssh_pod_transport import SshPodTransport

        del instance_id, tag, profile, region
        return SshPodTransport(self.destination, self.port, pinned=self.pinned)

    def provision(self, **_kwargs: Any) -> str:
        raise RuntimeError("an attached host is not launched: the owner attaches it")


def engine_for_job(job: Any) -> AttachEngine:
    return AttachEngine(job)


__all__ = [
    "ATTACH_NOTICE",
    "ATTACH_NOTICE_ID",
    "ATTACH_PROVISIONER_ID",
    "ATTACH_REMOTE_PROVISIONER",
    "AttachEngine",
    "attach_notice",
    "attach_port",
    "engine_for_job",
    "is_attached",
    "notice_view",
]
