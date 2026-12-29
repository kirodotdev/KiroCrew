"""The relayed caller: who a relay-delivered request is, and whether that is the owner.

Pure values. Nothing here reads a request, a config file or the network, so the
ingress middleware, token auth and the app proxy all agree on one shape.

Provenance and transport are the shared-crew attribution contract's own enums
(:mod:`kiro_crew.shared_crew.contracts`): ``Provenance.KIRO_RELAY`` names a caller
the relay verified, and ``Transport.REMOTE`` a relayed request. Every reader here
compares members, never raw strings.
"""

from __future__ import annotations

import enum
import hmac
import re
from dataclasses import dataclass, field
from urllib.parse import quote, unquote_to_bytes

# The one definition of the relay-header prefix, shared with the client-sent strip
# and the app-backend proxy. Only the Crew's own relay client may write a header
# under it, and only on a request it hands over; the relay drops any a client
# sends, and the client-sent strip drops any that arrive any other way.
from kiro_crew.dashboard.relay_headers import RELAY_HEADER_PREFIX
from kiro_crew.relay_client.protocol import is_display_email, is_display_name
from kiro_crew.shared_crew.contracts import Provenance, Transport

#: The verified person's stable Kiro user ID, stamped from the relay's own message.
RELAY_USER_HEADER = RELAY_HEADER_PREFIX + "user"
#: The per-process handover credential that marks a request as the relay client's.
RELAY_HANDOVER_HEADER = RELAY_HEADER_PREFIX + "handover"
#: The person's email, ASCII as the relay sent it. Display only: never compared,
#: logged or counted; identity stays on :data:`RELAY_USER_HEADER`.
RELAY_USER_EMAIL_HEADER = RELAY_HEADER_PREFIX + "user-email"
#: The person's name, always in the RFC 8187 ``UTF-8''`` form
#: (:func:`encode_display_name`). Display only, like the email.
RELAY_USER_NAME_HEADER = RELAY_HEADER_PREFIX + "user-name"
#: The one form :func:`encode_display_name` writes and :func:`decode_display_name` reads.
_RFC8187_PREFIX = "UTF-8''"
#: RFC 8187 ``attr-char`` besides letters and digits; every other byte is ``%HH``.
_RFC8187_SAFE = "!#$&+-.^_`|~"
_RFC8187_VALUE_RE = re.compile(r"\A(?:[A-Za-z0-9!#$&+\-.^_`|~]|%[0-9A-Fa-f]{2})+\Z", re.ASCII)

#: aiohttp request key under which the ingress middleware publishes the caller.
RELAY_CALLER_KEY = "kiro_relay_caller"
#: ``request.remote`` of a relayed request. Not an address, so no loopback-trusting
#: check (``origin.is_loopback``, the no-Origin CSRF branch, the internal-secret
#: branch, ``is_direct_local_request``) can read a relayed request as local.
RELAY_REMOTE = "kiro-relay"
#: Prefix of a teammate's dashboard subject. Never equal to an owner subject.
TEAMMATE_SUBJECT_PREFIX = "relay:"
#: The identity provider a relayed caller's ID belongs to.
KIRO_PROVIDER = "kiro"

#: A Kiro user ID as this Crew accepts one: visible ASCII from a closed set, no
#: whitespace or separators a header or log line could be split on, at most 256
#: characters (the app proxy's owner id bound). The relay protocol contract owns
#: the authoritative grammar; this is the Crew's own fail-closed floor under it.
_KIRO_USER_ID_RE = re.compile(r"\A[A-Za-z0-9._:@+=/-]{1,256}\Z")


class CrewKind(str, enum.Enum):
    """Whose Crew this is on the relay: one person's, or a team's."""

    PERSONAL = "personal"
    TEAM = "team"


class RelayCallerKind(str, enum.Enum):
    """What a relayed caller is to this Crew."""

    OWNER = "owner"
    #: A person with a grant to a team Crew. Never the owner, on any surface.
    TEAMMATE = "teammate"


def is_kiro_user_id(value: object) -> bool:
    """Whether *value* is a Kiro user ID this Crew will compare or record."""
    return isinstance(value, str) and _KIRO_USER_ID_RE.match(value) is not None


def encode_display_name(name: str) -> str:
    """*name* as an RFC 8187 ext-value, always ``UTF-8''`` then attr-chars and ``%HH``."""
    if not is_display_name(name):
        raise ValueError("not a display name")
    return _RFC8187_PREFIX + quote(name.encode("utf-8"), safe=_RFC8187_SAFE)


def decode_display_name(value: object) -> str:
    """The name an RFC 8187 header value carries, or ``""`` for any value that is not one.

    Only the ``UTF-8''`` form is read (the charset compared case-insensitively, no
    language tag), the bytes must be strict UTF-8, and the name must pass the same
    grammar the relay client applied to the frame.
    """
    if not isinstance(value, str) or len(value) <= len(_RFC8187_PREFIX):
        return ""
    if value[: len(_RFC8187_PREFIX)].upper() != _RFC8187_PREFIX.upper():
        return ""
    encoded = value[len(_RFC8187_PREFIX) :]
    if not _RFC8187_VALUE_RE.match(encoded):
        return ""
    try:
        name = unquote_to_bytes(encoded).decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return ""
    return name if is_display_name(name) else ""


def display_email(value: object) -> str:
    """*value* when it is an email the relay may name, else ``""``."""
    return value if is_display_email(value) else ""


def published_relay_caller(request: object) -> RelayCaller | None:
    """The caller the ingress middleware published on *request*, if any.

    Accepts any request-shaped object and answers ``None`` for one that is not a
    mapping or holds anything but a :class:`RelayCaller` under the key, so a test
    double or a request the middleware never saw can never read as relayed.
    """
    getter = getattr(request, "get", None)
    if not callable(getter):
        return None
    try:
        caller = getter(RELAY_CALLER_KEY)
    except Exception:
        return None
    return caller if isinstance(caller, RelayCaller) else None


def is_relay_teammate(request: object) -> bool:
    """Whether *request* is relayed and its caller is a teammate, not the owner."""
    caller = published_relay_caller(request)
    return caller is not None and not caller.is_owner


@dataclass(frozen=True)
class RelayCaller:
    """The person a relay-delivered request is attributed to."""

    kiro_user_id: str
    kind: RelayCallerKind
    provider: str = KIRO_PROVIDER
    provenance: Provenance = Provenance.KIRO_RELAY
    transport: Transport = Transport.REMOTE
    #: Display labels the relay passed on, empty when it sent none. Never part of
    #: equality, an owner check, admission, a log line or a metric.
    email: str = field(default="", compare=False, repr=False)
    display_name: str = field(default="", compare=False, repr=False)

    def __post_init__(self) -> None:
        if not is_kiro_user_id(self.kiro_user_id):
            raise ValueError("not a Kiro user ID")

    @property
    def is_owner(self) -> bool:
        return self.kind is RelayCallerKind.OWNER

    @property
    def audit_label(self) -> str:
        """The name an audit row files this caller under."""
        return f"{TEAMMATE_SUBJECT_PREFIX}{self.kiro_user_id}"

    def dashboard_subject(self, owner_subject: str) -> str:
        """The ``request["user"]`` token auth publishes for this caller.

        The owner gets the owner's own subject, so every owner gate already in the
        dashboard decides for them exactly as it does for the owner at the machine.
        A teammate gets a ``relay:`` subject that no owner gate matches.
        """
        if self.is_owner:
            return owner_subject
        return self.audit_label


@dataclass(frozen=True)
class HostBinding:
    """What the relay client knows about the host connection it holds.

    ``owner_user_id`` is the Kiro user ID of the sign-in the personal Crew renews
    its lease with, which is the host token's subject. Each sign-in provider is a
    separate Kiro user, so a person reaches a personal Crew only from the same
    provider and the same user as the Crew's computer: the comparison is exact, on
    the stable ID, with no case folding and no email or display name involved.
    """

    crew_kind: CrewKind
    owner_user_id: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.crew_kind, CrewKind):
            raise ValueError("crew_kind must be a CrewKind")
        if self.crew_kind is CrewKind.PERSONAL and not is_kiro_user_id(self.owner_user_id):
            raise ValueError("a personal Crew needs its owner's Kiro user ID")
        if self.crew_kind is CrewKind.TEAM and self.owner_user_id:
            raise ValueError("a team Crew has no relayed owner")

    def caller_for(
        self, kiro_user_id: str, *, email: str = "", display_name: str = ""
    ) -> RelayCaller | None:
        """The caller for *kiro_user_id*, or ``None`` when this Crew does not honor them.

        *kiro_user_id* is the ID the relay client stamped. When the relay's message
        carried the person's access token, it is that token's ``sub``, which the
        relay client checked against Kiro's signature, this Crew's endpoint and kind,
        and the frame's user before stamping it; a frame whose token failed is never
        stamped. A frame with no token is stamped as the relay named it, until the
        relay sends the token on every frame (``relay_client.ingress``).

        A personal Crew honors the ID only for its signed-in owner. A team Crew makes
        the person a teammate: Kiro minted their token only after checking their
        grant. *email* and *display_name* are labels only and play no part in the
        decision.
        """
        if not is_kiro_user_id(kiro_user_id):
            return None
        if self.crew_kind is CrewKind.TEAM:
            kind = RelayCallerKind.TEAMMATE
        # Bytes, so a non-ASCII value is an ordinary mismatch, never a TypeError.
        elif hmac.compare_digest(
            kiro_user_id.encode("utf-8", "surrogatepass"),
            self.owner_user_id.encode("utf-8", "surrogatepass"),
        ):
            kind = RelayCallerKind.OWNER
        else:
            return None
        return RelayCaller(
            kiro_user_id=kiro_user_id,
            kind=kind,
            email=display_email(email),
            display_name=display_name if is_display_name(display_name) else "",
        )


def relay_team_may_reach() -> bool:
    """Whether a team on the Kiro relay can reach this Crew, or might.

    True while the relay client holds a team binding. While the relay is on but
    holds no binding (from boot until the first lease binds, and after a dropped
    connection until the next), the ingress's ``team_capable`` answers: whether
    the lease settings the running client started with could bind as a team. A
    Crew that leases on its own Kiro sign-in stays private. A personal binding,
    the relay off, or a gateway booted with ``--no-tunnel`` (no tunnel starts,
    so no relay binds) is False. Reads the ingress the gateway published at app
    build (``ingress.published_relay_ingress``): in-memory state only, so it is
    safe on the event loop and loads no relay client.
    """
    from kiro_crew.dashboard.kiro_relay.ingress import published_relay_ingress
    from kiro_crew.tunnel import publish_disabled

    ingress = published_relay_ingress()
    if ingress is None or getattr(ingress, "enabled", False) is not True:
        return False
    binding = getattr(ingress, "binding", None)
    if binding is not None:
        # A live binding answers first, whatever the boot flags say.
        return getattr(binding, "crew_kind", None) is CrewKind.TEAM
    if publish_disabled():
        # Booted with --no-tunnel: no tunnel starts, so no relay will bind.
        return False
    return getattr(ingress, "team_capable", True) is not False
