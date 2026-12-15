"""Which AWS identity a request means, and the words a person confirms it by.

The match is the account, the role or user, and the partition, read from what the
host setup resolves to (``sts:GetCallerIdentity``), never from the agent's words.
The same account id in another partition is another account.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_ACCOUNT_RE = re.compile(r"\d{12}\Z")
#: The principal kinds an ARN's resource part can name, and the word a card shows.
_KIND_LABELS = {
    "assumed-role": "Role",
    "role": "Role",
    "user": "User",
    "federated-user": "Federated user",
    "root": "Root user",
}
#: The longest task text a card shows. The agent wrote it, so it must not be able
#: to push the resolved identity off the card.
TASK_MAX_CHARS = 300
#: What a person does about a request that did not resolve, where a sign-in helps.
SIGN_IN_STEP = (
    "Sign in on this host the usual way (for example with ada, SSO or aws login), "
    "then have the agent ask again."
)
#: What a person does on a host that is not served. It names no route: which one
#: the host has is theirs to say.
OTHER_WAY_STEP = "If this host has another way to AWS, tell the agent to use it."


@dataclass(frozen=True)
class IdentityKey:
    """One AWS identity: what a confirm is given for and what a hand-out is matched on."""

    account: str
    #: ``role``, ``user``, ``federated-user`` or ``root``.
    kind: str
    #: The role or user name; empty for the root user.
    name: str
    partition: str

    @property
    def label(self) -> str:
        """``Role Admin`` / ``User alice`` / ``Root user``, for a card or a reply."""
        word = _KIND_LABELS.get(self.kind, self.kind)
        return f"{word} {self.name}" if self.name else word


def key_from(account: str, arn: str) -> IdentityKey | None:
    """The identity *account* and *arn* name, or ``None`` when they do not name one.

    ``None`` is a refusal, never "nothing to match": an ARN whose shape is not
    known, or whose account differs from the one beside it, names no identity a
    person could confirm.
    """
    parts = (arn or "").split(":", 5)
    if len(parts) != 6 or parts[0] != "arn" or parts[2] not in ("sts", "iam"):
        return None
    partition, arn_account, resource = parts[1], parts[4], parts[5]
    if not partition or not _ACCOUNT_RE.match(account or "") or arn_account != account:
        return None
    kind, _, rest = resource.partition("/")
    if kind == "root" and not rest:
        return IdentityKey(account, "root", "", partition)
    if kind == "assumed-role":
        # ``assumed-role/<role>/<session name>``: the session name is not identity.
        name = rest.split("/", 1)[0]
        kind = "role"
    elif kind in ("user", "role"):
        # ``user/<path>/<name>``: a name is unique in its account whatever its path.
        name = rest.rsplit("/", 1)[-1]
    elif kind == "federated-user":
        name = rest
    else:
        return None
    if not name:
        return None
    return IdentityKey(account, kind, name, partition)


def profile_label(profile: str) -> str:
    """How a card or a reply names the host setup a request used."""
    return f'profile "{profile}"' if profile else "the default setup"


def _one_line(text: str, limit: int) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def card_text(
    key: IdentityKey | None, profile: str, task: str, detail: str = "", *, served: bool = True
) -> str:
    """The text a person reads before answering a first-use ask.

    The resolved identity comes first and is the gateway's own reading. The task
    is the agent's words: redacted whole, then cut, and marked as the agent's.
    With no *key* the request did not resolve; the card says so, that a yes
    gives nothing, and what the person does instead: sign in, or where the host
    is not *served*, name the host's other way to the agent.
    """
    from kiro_crew.security import redact

    lines = []
    if key is None:
        step = SIGN_IN_STEP if served else OTHER_WAY_STEP
        lines += [
            "An agent asked for AWS access, and the request did not resolve on this host.",
            f"Asked with: {profile_label(profile)}",
            f"Why: {_one_line(redact(detail), TASK_MAX_CHARS) or 'the AWS identity is unknown'}",
            f"Approving gives the agent nothing. {step}",
        ]
    else:
        lines += [
            "First use of this AWS account and role by an agent since Kiro Crew started",
            f"Account: {key.account}",
            f"{_KIND_LABELS.get(key.kind, key.kind)}: {key.name or '(root)'}",
            f"Partition: {key.partition}",
            f"Asked with: {profile_label(profile)}",
            "Yes lets every chat of this Kiro Crew use it, with no further ask, until "
            "Kiro Crew restarts. It is a guard, not a wall.",
        ]
    shown = _one_line(redact(task), TASK_MAX_CHARS)
    if shown:
        lines.append(f"Task, in the agent's words: {shown}")
    return "\n".join(lines)
