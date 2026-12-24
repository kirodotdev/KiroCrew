"""The Kiro telemetry destination the public build ships for product metrics.

The public build's telemetry provider (``platform.defaults.DefaultTelemetryProvider``)
returns :func:`destinations` after the operator's own entries. It is a destination
built in code: config cannot remove or repoint it, and ``label_sources`` lists it
in Settings > Privacy and in ``kirocrew telemetry status`` as included by the build.

When it exports (:func:`exported`, called by the recorder build):

whenever local recording is on, by default or by choice. It is the one
destination that exports under the recording default: an operator's own entries
still need ``telemetry.enabled: true`` written or ``KIROCREW_TELEMETRY=1``
(``consent_pins.outbound_consented``). No acknowledgement is waited for: the data
points carry a hash of the install id and nothing that names a person (see
"Identity" below). Settings > Privacy and the start-up line in
``metrics/notice.py`` say it is on and how to turn it off.

Every switch that stops recording stops it: ``telemetry.enabled: false`` or any
non-bool, ``kirocrew telemetry disable``, ``KIROCREW_TELEMETRY=0``,
``DO_NOT_TRACK``, an upgrade that had turned the heartbeat off. A policy
``capabilities.telemetry`` ``otlp_hosts`` list can refuse its host.

It is not returned at all in an LTS build (the admin's policy decides where
metrics go, with or without a collector of its own) or on a CI runner. A
non-default ``KIROCREW_HOME`` (a dev home, a pod, a worktree preview) gets it
like any other home; the daily heartbeat keeps its own default-home rule.

Turning recording ON never needs a config-file edit because of it: the dashboard
and ``kirocrew telemetry enable`` refuse only for the operator's own destinations
(:func:`egress_needs_written_opt_in`).

What it sends, narrowed by the core (``metrics/destination_filter.py``):

* ``allow=PRODUCT_METRICS`` -- the reviewed list; every other metric is dropped.
* ``point_attributes={"ClientType": "kiro-crew", "machineId": <hash>}`` -- the
  receiving side routes each data point on ``ClientType`` and refuses one
  without it. ``machineId`` is the same hash the header carries (below); the
  endpoint does not copy the header onto the points it stores, and a stored
  point with no identity is dropped before it reaches product analytics. It is
  left out while there is no install id, when no request is made anyway.
* ``point_attributes_now=sign_in_attributes`` -- ``isContentCollectionOptIn=false``
  on every point of an export made while an organization's sign-in is active (IAM
  Identity Center on a start URL other than Amazon's own, or a company IdP).
  Kiro telemetry keeps such a point and does not forward it to product
  analytics. Builder ID, Google, GitHub, Amazon's own start URL and no sign-in
  add nothing. While Crew's vault holds no sign-in, kiro-cli's is the one in
  use: a company IdP sign-in made through kiro-cli is marked too, and so is a
  kiro-cli Identity Center one whose recorded start URL is neither Builder ID's
  nor Amazon's. Read at each export, so a sign-in change needs no rebuild.
* ``resource_allow=RESOURCE_ALLOW`` -- no install id, pid, OS type or ``host.*`` key.
* ``temporality="delta"`` and ``process_env_credentials=False`` -- the
  process-wide OTel header, credential and TLS variables are for an operator's
  own collector and are never applied here.

Identity, added per request by the session: ``x-kiro-machineid``, a SHA-256 of
the existing install id under a fixed prefix, which the endpoint accepts for
anonymous ingestion. Never creates the id; without it no request is made. No
sign-in token or other credential is sent; the sign-in is only classified, on
the machine, for ``isContentCollectionOptIn``. The hash is never logged or written
to config; it is the only identity on the descriptor (the ``machineId`` point
attribute), and the raw install id never leaves the machine.
"""

from __future__ import annotations

import dataclasses
import hashlib
import logging
import os
import threading
from datetime import datetime, timedelta, timezone
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.platform.interfaces import OtlpDestination

logger = logging.getLogger(__name__)

#: Non-secret label the core logs and the Privacy panel shows for this destination.
DESTINATION_NAME = "kiro-telemetry"

#: A constant: nothing in config or the environment can move it.
ENDPOINT = "https://telemetry.us-east-1.kiro.dev/v1/metrics"

CLIENT_TYPE_KEY = "ClientType"
CLIENT_TYPE_VALUE = "kiro-crew"

#: Point attribute carrying the same hash as :data:`HEADER_MACHINE_ID`.
MACHINE_ID_KEY = "machineId"

#: Point attribute set to :data:`CONTENT_OPT_OUT` while an organization's sign-in
#: is active (:func:`sign_in_attributes`). One closed value; absent otherwise.
CONTENT_OPT_IN_KEY = "isContentCollectionOptIn"
CONTENT_OPT_OUT = "false"

#: Resource keys this destination may receive. ``service.instance.id`` (the
#: install id), ``process.pid``, ``os.type`` (the Privacy panel says the operating
#: system is never sent) and every ``host.*`` key stay on the machine.
RESOURCE_ALLOW = frozenset(
    {
        "service.name",
        "service.version",
        "process.runtime.name",
        "process.runtime.version",
        "kirocrew.harness",
        "kirocrew.process.role",
    }
)

HEADER_MACHINE_ID = "x-kiro-machineid"

_MACHINE_ID_PREFIX = "kirocrew-metrics-machine-id-v1:"

#: Set by the test suite (``test/conftest.py``) so no test can post to the real
#: endpoint. Not an environment variable on purpose: the off switches are the
#: telemetry controls above.
_suppressed_for_tests = False

_session: Any = None
_session_lock = threading.Lock()


def destinations() -> "tuple[OtlpDestination, ...]":
    """The Kiro telemetry destination as a one-element tuple, or ``()``.

    Cheap and side-effect free, as the provider seam requires: the session is
    built once per process and opens no socket until the first export, and the
    install id is only read, never created (:func:`machine_id_hash`).
    """
    from kiro_crew import beacon, edition

    if _suppressed_for_tests or edition.is_lts() or beacon.is_ci():
        return ()
    from kiro_crew.metrics.product_metrics import PRODUCT_METRICS
    from kiro_crew.platform.interfaces import OtlpDestination

    point_attributes = {CLIENT_TYPE_KEY: CLIENT_TYPE_VALUE}
    machine_id = machine_id_hash()
    if machine_id:
        point_attributes[MACHINE_ID_KEY] = machine_id
    return (
        OtlpDestination(
            name=DESTINATION_NAME,
            endpoint=ENDPOINT,
            signals=frozenset({"metrics"}),
            session=_shared_session(),
            allow=PRODUCT_METRICS,
            point_attributes=MappingProxyType(point_attributes),
            point_attributes_now=sign_in_attributes,
            resource_allow=RESOURCE_ALLOW,
            temporality="delta",
            process_env_credentials=False,
        ),
    )


def is_builtin(dest: object) -> bool:
    """Whether *dest* is this destination (not an operator entry of the same name).

    Compared without the ``machineId`` point attribute, which appears once the
    install id exists: a descriptor built before that and one built after are
    the same destination. The shared session still tells an operator entry apart.
    """
    probe = _without_machine_id(dest)
    return any(probe == _without_machine_id(own) for own in destinations())


def _without_machine_id(dest: object) -> object:
    attrs = getattr(dest, "point_attributes", None)
    if not attrs or MACHINE_ID_KEY not in attrs or not dataclasses.is_dataclass(dest):
        return dest
    kept = {key: value for key, value in attrs.items() if key != MACHINE_ID_KEY}
    return dataclasses.replace(dest, point_attributes=MappingProxyType(kept))  # type: ignore[type-var]


#: Whether the last recorder build kept this destination, for the disclosure of
#: a recorder kept running while consent cannot be read (``live_recorder_state``).
_last_build_kept = False


def last_build_kept() -> bool:
    """Whether the last recorder build in this process exports to this destination."""
    return _last_build_kept


def exported(dests: "tuple[OtlpDestination, ...]", outbound: Any) -> tuple:
    """The destinations a recorder build may export to, recording being on.

    This one always; every other one only with the written opt-in *outbound*
    stands for.
    """
    global _last_build_kept
    kept = []
    builtin_kept = False
    for dest in dests:
        if is_builtin(dest):
            kept.append(dest)
            builtin_kept = True
        elif outbound:
            kept.append(dest)
    _last_build_kept = builtin_kept
    return tuple(kept)


def egress_needs_written_opt_in(cfg: Any) -> bool:
    """Whether turning recording on would export to a destination other than this one.

    What the dashboard's ``telemetry.enabled`` switch and ``kirocrew telemetry
    enable`` refuse on: the operator's own destinations (or a build's other ones),
    not this one. Raises like ``provider.otlp_egress_active`` when posture cannot
    be established; callers treat that as egress.
    """
    from kiro_crew.metrics import provider

    if not provider.otlp_egress_active(cfg):
        return False
    rows = provider.otlp_egress_listing(cfg)
    # Egress with no row to inspect cannot be shown to be this one: refuse.
    return not rows or any(not is_builtin(row.destination) for row in rows)


def listed(rows: Any) -> bool:
    """Whether a posture listing (``otlp_egress_listing``) includes this destination."""
    return any(is_builtin(getattr(row, "destination", None)) for row in rows or ())


def _shared_session() -> Any:
    global _session
    with _session_lock:
        if _session is None:
            _session = build_session()
        return _session


# ── identity ────────────────────────────────────────────────────────────────


def machine_id_hash() -> str:
    """SHA-256 of the existing install id under a fixed prefix, or ``""``."""
    try:
        from kiro_crew import beacon

        install_id = beacon.install_id(create=False)
    except Exception as exc:  # noqa: BLE001 - unreadable means "no id"
        logger.debug("kiro_export: install id unreadable (%s)", type(exc).__name__)
        return ""
    if not install_id:
        return ""
    return hashlib.sha256((_MACHINE_ID_PREFIX + install_id).encode("utf-8")).hexdigest()


#: The sign-in classes (``auth.provider.sign_in_class``) of an organization's own
#: sign-in: IAM Identity Center on any start URL but Amazon's, and a company IdP.
#: Builder ID, Google, GitHub and Amazon's own start URL (``Internal``) are not.
ORGANIZATION_SIGN_INS = frozenset({"Enterprise", "ExternalIdp"})

#: Failed reads stay unmarked until the next retry, even without a store write.
_SIGN_IN_RETRY_SECS = 60

#: The last answer: (vault write stamp, the vault's answer, kiro-cli store stamp,
#: kiro-cli's answer, its selection/retry deadline, the vault's retry deadline).
#: The vault's answer is ``None`` when it holds no identity, which makes kiro-cli's
#: sign-in the one in use; only then is kiro-cli's half set.
_sign_in_read: "tuple[str, bool | None, str, bool, datetime | None, datetime | None] | None" = None
_sign_in_lock = threading.Lock()


def organization_sign_in() -> bool:
    """Whether the active Kiro sign-in is an organization's (:data:`ORGANIZATION_SIGN_INS`).

    Read from the vault's public claims (slot, provider class, start URL), never
    a token. Confirmed vault answers are read again only when its file changes
    (``TokenStore.write_stamp``, one ``stat``), so a sign-in, a switch or a
    sign-out applies at the next export. A vault that holds no identity hands
    over to kiro-cli's sign-in, as the sign-in resolver does: its active row is
    an organization's by :func:`_kiro_cli_organization`,
    read again when kiro-cli's store changes or its selected row stops being live.
    Failed reads retry after :data:`_SIGN_IN_RETRY_SECS` even without a store write.
    No sign-in, a store that cannot be read, an Identity Center sign-in with no
    recorded start URL, a kiro-cli Builder ID or Amazon start URL sign-in and a
    workload-identity host answer False. Blocking file IO; never raises.
    """
    global _sign_in_read
    from kiro_crew.auth.bridge import default_token_store

    try:
        stamp = default_token_store().write_stamp()
    except Exception:  # noqa: BLE001 - an unknown stamp means read again
        stamp = ""
    with _sign_in_lock:
        cached = _sign_in_read
    if (
        stamp
        and cached is not None
        and cached[0] == stamp
        and (cached[5] is None or datetime.now(timezone.utc) < cached[5])
    ):
        vault, vault_deadline = cached[1], cached[5]
    else:
        vault, vault_deadline = _vault_organization_sign_in()
    cli_stamp, cli = "", False
    cli_deadline = None
    if vault is None:
        cli_stamp = _kiro_cli_store_stamp()
        if (
            cli_stamp
            and cached is not None
            and cached[2] == cli_stamp
            and (cached[4] is None or datetime.now(timezone.utc) < cached[4])
        ):
            cli, cli_deadline = cached[3], cached[4]
        else:
            cli, cli_deadline = _kiro_cli_read()
    with _sign_in_lock:
        _sign_in_read = (stamp, vault, cli_stamp, cli, cli_deadline, vault_deadline)
    return cli if vault is None else vault


def _vault_organization_sign_in() -> "tuple[bool | None, datetime | None]":
    """The vault's answer and retry deadline; ``None`` as the answer means proven empty."""
    from kiro_crew import workload_identity
    from kiro_crew.auth.bridge import default_token_store, vault_identity_claims
    from kiro_crew.auth.provider import sign_in_class

    claims = vault_identity_claims()[1]
    if not claims:
        # No claims is also a vault that cannot be read and a workload-identity
        # host, where Crew's own sign-in stays in use: only a vault proven empty
        # hands over to kiro-cli (``auth.bridge.vault_holds_identity``).
        try:
            if workload_identity.active():
                return False, None
            if default_token_store().holds_no_identity():
                return None, None
        except Exception:  # noqa: BLE001 - unproven empty means Crew's sign-in
            pass
        return False, datetime.now(timezone.utc) + timedelta(seconds=_SIGN_IN_RETRY_SECS)
    identity, start_url = claims.get("identity", ""), claims.get("start_url", "")
    # An Identity Center sign-in that recorded no start URL cannot be told apart
    # from Amazon's own, so it is left unmarked rather than guessed.
    return (
        bool(start_url or identity != "identity_center")
        and sign_in_class(identity, claims.get("provider", ""), start_url) in ORGANIZATION_SIGN_INS,
        None,
    )


def _kiro_cli_store_stamp() -> str:
    """A value that changes whenever kiro-cli's store or its WAL sidecar is written.

    One ``stat`` each, nothing opened. ``""`` when the store cannot be located or
    examined (unknown: :func:`organization_sign_in` reads again).
    """
    from kiro_crew import lts_sign_in

    try:
        # The locator the resolver's read uses, so this watches the file it opens.
        path = lts_sign_in._kiro_cli_store()
        parts = [str(path)]
        for each in (path, path.with_name(path.name + "-wal")):
            try:
                st = os.stat(each)
            except FileNotFoundError:
                parts.append("absent")
                continue
            parts.append(f"{st.st_dev}:{st.st_ino}:{st.st_size}:{st.st_mtime_ns}")
    except Exception:  # noqa: BLE001 - an unknown stamp means read again
        return ""
    return "|".join(parts)


def _kiro_cli_read() -> "tuple[bool, datetime | None]":
    """Whether kiro-cli's active row is an organization's, and its selection deadline.

    Classified by :func:`_kiro_cli_organization`. A store that cannot be read is
    unknown, so unmarked. Each read writes an SEL audit row, which is why
    :func:`organization_sign_in` reads only when the store changes, the selected
    row stops being live, or a failed read's retry deadline arrives. A non-live
    fallback keeps its answer until the store changes. Never raises.
    """
    from kiro_crew import lts_sign_in

    # Capture now before the read so a row expiring during it still gets a deadline.
    now = datetime.now(timezone.utc)
    try:
        # The resolver's own read (private): the public ``stored_sign_ins`` would
        # also read and decrypt the vault again, which was just read as empty.
        entry = lts_sign_in._kiro_cli_entry()
        deadline = None
        if entry is not None and entry.expires_at is not None and entry.live(now):
            deadline = entry.expires_at - timedelta(seconds=lts_sign_in._EXPIRY_MARGIN_SECS)
        return entry is not None and _kiro_cli_organization(entry), deadline
    except Exception:  # noqa: BLE001 - unknown means unchanged, never marked
        logger.debug("kiro_export: kiro-cli's sign-in store unreadable", exc_info=True)
        return False, now + timedelta(seconds=_SIGN_IN_RETRY_SECS)


def _kiro_cli_organization(entry: Any) -> bool:
    """Whether a kiro-cli row is an organization's, by kiro-cli's own rules.

    A company IdP row is. An SSO-OIDC row (``KIND_AWS``) is Builder ID when it
    records no start URL or Builder ID's, Amazon's own when its start URL begins
    with Amazon's (kiro-cli's ``is_amzn_start_url``), and Identity Center on a
    company's start URL otherwise.
    """
    from kiro_crew import lts_sign_in
    from kiro_crew.auth.login.endpoints import AMZN_START_URL, BUILDER_ID_START_URL

    if entry.kind == lts_sign_in.KIND_EXTERNAL_IDP:
        return True
    url = (entry.start_url or "").strip()
    if entry.kind != lts_sign_in.KIND_AWS or not url or url.startswith(AMZN_START_URL):
        return False
    return url.split("#", 1)[0].rstrip("/") != BUILDER_ID_START_URL


def sign_in_attributes() -> "dict[str, str]":
    """The point attributes that follow the active sign-in, read at each export.

    ``isContentCollectionOptIn=false`` while :func:`organization_sign_in`, else
    nothing. Kiro telemetry keeps such a point and does not forward it to
    product analytics.
    """
    return {CONTENT_OPT_IN_KEY: CONTENT_OPT_OUT} if organization_sign_in() else {}


def identity_headers() -> "dict[str, str]":
    """Headers for one export; ``{}`` means the batch is not sent."""
    machine_id = machine_id_hash()
    return {HEADER_MACHINE_ID: machine_id} if machine_id else {}


def _is_endpoint(url: object) -> bool:
    return str(url).rstrip("/") == ENDPOINT.rstrip("/")


def build_session() -> Any:
    """The transport for this destination. Opens no socket until first use.

    The core hands the exporter a copy with redirects off and ``.netrc`` blocked
    (``metrics/otlp_session.py``); this class adds the identity on each request,
    sends nothing to any URL but :data:`ENDPOINT`, and pins standard TLS
    verification with no client certificate, against the CA file
    :func:`kiro_crew._ssl_compat.requests_trust_file` names when it names one.
    """
    import requests

    from kiro_crew._ssl_compat import requests_trust_file

    class KiroTelemetrySession(requests.Session):
        def request(self, method, url, *args, **kwargs):  # type: ignore[override]
            identity = identity_headers() if _is_endpoint(url) else {}
            if not identity:
                logger.debug("kiro_export: no machine id or not this endpoint; batch not sent")
                return _not_sent(url)
            headers = dict(kwargs.get("headers") or {})
            headers.update(identity)
            kwargs["headers"] = headers
            kwargs["allow_redirects"] = False
            kwargs["verify"] = requests_trust_file() or True
            kwargs["cert"] = None
            return super().request(method, url, *args, **kwargs)

    def _not_sent(url: object) -> "requests.Response":
        response = requests.Response()
        response.status_code = 401
        response.reason = "not sent"
        response.url = str(url)
        response._content = b""
        return response

    return KiroTelemetrySession()
