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

import json
import shlex
from typing import Any, Optional

from kiro_crew.cloud.host_pod_scripts import CLEAN_SCRIPT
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
#: The same line while pods sign in with the Kiro API key saved for them (``api_key``):
#: only an attach the owner acknowledged with it is ever given that key
#: (``apps/host_pods_key.py``).
ATTACH_KEY_NOTICE = (
    "A pod there runs as {user}, can read and change that user's files, and receives "
    "the pods' Kiro API key."
)


#: The stable id of each sentence. A page renders the sentence in the owner's language from
#: its own catalogue under this id (``hosts.notices.<id>``), with :func:`notice_view`'s
#: ``notice_params``; core answers the English sentence beside it. An acknowledgment is
#: checked by id, never by comparing the sentence's words.
ATTACH_NOTICE_ID = "attach_notice"
ATTACH_KEY_NOTICE_ID = "attach_key_notice"


def attach_notice(user: str, *, key: bool) -> str:
    """The attach sentence for remote *user*: :data:`ATTACH_KEY_NOTICE` when *key*."""
    return (ATTACH_KEY_NOTICE if key else ATTACH_NOTICE).format(user=user or "the ssh user")


def attach_notice_id(*, key: bool) -> str:
    """The id of the attach sentence: :data:`ATTACH_KEY_NOTICE_ID` when *key*."""
    return ATTACH_KEY_NOTICE_ID if key else ATTACH_NOTICE_ID


def notice_view(user: str, *, key: bool) -> dict[str, Any]:
    """``{"notice", "notice_id", "notice_params"}``: the English sentence, its id and the
    values a page fills into its own translation (``{"user"}``)."""
    return {
        "notice": attach_notice(user, key=key),
        "notice_id": attach_notice_id(key=key),
        "notice_params": {"user": user or "the ssh user"},
    }


def is_attached(job: Any) -> bool:
    """Whether *job* is an attached host rather than a launch."""
    return getattr(job, "provider_id", "") == ATTACH_PROVISIONER_ID


def attach_port(job: Any) -> int:
    """The port the owner typed for *job*, or ``0`` for their configuration's own."""
    value = (getattr(job, "attach", None) or {}).get("port", 0)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


#: The file in the host pods folder that names the attachment it is for and the machine,
#: the host's own record of whose it is: a second gateway, a host name that now leads to
#: another machine or a copy of the folder on another machine does not match it.
OWNER_FILE = "attachment"
#: Where a Linux host keeps its machine id; a Mac answers ``IOPlatformUUID``.
MACHINE_ID_FILE = "/etc/machine-id"
#: A script refused: the folder names another attachment, or it is not this one's any more.
FOLDER_CLAIMED = "folder_claimed"
FOLDER_CHANGED = "folder_changed"
FOLDER_CODES = (FOLDER_CLAIMED, FOLDER_CHANGED)
CLAIMED_DETAIL = "the pods folder there belongs to another attachment"
CHANGED_DETAIL = "the pods folder there is not the one this attachment uses; check the host"


def _refusal(code: str, detail: str) -> str:
    return "echo 'KCHP-RESULT " + json.dumps({"ok": False, "code": code, "detail": detail}) + "'"


def owner_check(owner: str, *, claim: str) -> str:
    """The shell lines run before every script on an attached host.

    They go on only when the pods folder names *owner* (the attachment's id) on this
    machine. A folder that names none is claimed when *claim* is ``"any"`` (an attachment
    that never claimed one), or ``"empty"`` and the folder keeps no pod (a check of one that
    did, after the owner removed the folder), never when ``"no"``. A folder that names
    another attachment is refused :data:`FOLDER_CLAIMED`, any other :data:`FOLDER_CHANGED`.
    The claim is an exclusive create, so two claims never both win.
    """
    own = shlex.quote(owner)
    mac = "ioreg -rd1 -c IOPlatformExpertDevice 2>/dev/null"
    take = (
        '  mkdir -p "$D" && ( set -C; printf "%s\\n" "$kchp_me" > "$M" ) 2>/dev/null\n'
        '  kchp_own=$(cat "$M" 2>/dev/null)\n'
    )
    if claim == "empty":
        take = '  if [ -z "$(ls -A -- "$D/pods" 2>/dev/null)" ]; then\n' + take + "  fi\n"
    return (
        f'D="$HOME/kirocrew-host-pods"; M="$D/{OWNER_FILE}"\n'
        f"kchp_mid=$(cat {shlex.quote(MACHINE_ID_FILE)} 2>/dev/null || {mac} | sed -n "
        '\'s/.*"IOPlatformUUID" = "\\(.*\\)"/\\1/p\')\n'
        f'kchp_me={own}" $kchp_mid"\n'
        'kchp_own=$(cat "$M" 2>/dev/null)\n'
        + ('if [ -z "$kchp_own" ]; then\n' + take + "fi\n" if claim in ("any", "empty") else "")
        + 'if [ "$kchp_own" != "$kchp_me" ]; then\n'
        '  case "$kchp_own" in\n'
        f'    ""|{own}" "*) {_refusal(FOLDER_CHANGED, CHANGED_DETAIL)} ;;\n'
        f"    *) {_refusal(FOLDER_CLAIMED, CLAIMED_DETAIL)} ;;\n"
        "  esac\n"
        "  exit 1\n"
        "fi\n"
    )


class _OwnerChecked:
    """A transport whose every script first checks the host pods folder is the attachment's."""

    def __init__(self, inner: Any, owner: str, claim: str, *, resumed: bool = False) -> None:
        self._inner = inner
        self._check = owner_check(owner, claim=claim)
        #: A clean that already began may have removed the folder before the record said so.
        self._resumed = resumed

    def run(self, script: str, *, timeout_secs: float) -> Any:
        check = self._check
        if self._resumed and script == CLEAN_SCRIPT:
            # No folder left names no owner: the clean then only takes its unit files, and
            # one made meanwhile is another attachment's (``-`` is nobody's name).
            check = f'if [ -e "$HOME/kirocrew-host-pods" ]; then\n{check}else\nkchp_me=-\nfi\n'
        return self._inner.run(check + script, timeout_secs=timeout_secs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class AttachEngine:
    """The lane's engine for one attached host: it hands out the ssh transport."""

    def __init__(self, job: Any) -> None:
        self.destination = str(job.profile)
        seen = getattr(job, "attach", None) or {}
        self.owner = str(getattr(job, "id", "") or "")
        self.claimed = bool(seen.get("claimed"))
        self.clean_began = bool(seen.get("clean_started"))
        #: A check (``hosts_attach.preflight``) may claim again a folder the owner removed.
        self.checking = False
        # The account the attachment checked: every call names it, so the alias cannot
        # move this host's pods to another account without a new attachment.
        # And the name its host key was checked under, on a record that has it.
        key = (str(seen.get("host_key_name") or ""),) if seen.get("host_key_name") else ()
        self.pinned: Optional[tuple[str, ...]] = (
            (str(seen["hostname"]), str(seen.get("user") or ""), *key)
            if seen.get("hostname")
            else None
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
        transport = SshPodTransport(self.destination, self.port, pinned=self.pinned)
        if not self.owner:
            return transport
        claim = "empty" if self.checking else "no"
        claim = claim if self.claimed else "any"
        return _OwnerChecked(transport, self.owner, claim, resumed=self.clean_began)

    def provision(self, **_kwargs: Any) -> str:
        raise RuntimeError("an attached host is not launched: the owner attaches it")


def engine_for_job(job: Any) -> AttachEngine:
    return AttachEngine(job)


__all__ = [
    "ATTACH_KEY_NOTICE",
    "ATTACH_KEY_NOTICE_ID",
    "ATTACH_NOTICE",
    "ATTACH_NOTICE_ID",
    "ATTACH_PROVISIONER_ID",
    "ATTACH_REMOTE_PROVISIONER",
    "AttachEngine",
    "attach_notice",
    "attach_notice_id",
    "attach_port",
    "engine_for_job",
    "is_attached",
    "notice_view",
]
