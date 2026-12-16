"""The sign-in send: two data points that link a sign-in to the Kiro account.

When a Google or GitHub loopback sign-in returns the portal's device ID
(``auth/login/portal.py``, ``split_callback_state``) and the token has been
saved, :func:`schedule` sends ONE request to the Kiro telemetry endpoint
(``kiro_export.ENDPOINT``) carrying two data points:

* :data:`SIGNED_IN` (``kirocrew.auth.signed_in``) with ``amplitude_device_id``:
  the device ID the sign-in page put on the callback, unchanged. Product
  analytics joins the visitor profile the sign-in page recorded under that
  device ID to the Kiro user who signed in, as the IDE and kiro-cli already do on
  their own sign-in events.
* :data:`IDENTIFIED` (``kirocrew.auth.identified``) with NO ``amplitude_device_id``.
  The receiving side then keys it on the install's own ``machineId`` (the same key
  every other Crew product metric from this install is keyed on), so this one
  point links this install's Crew usage to the account. Without it, the account
  is linked only to the sign-in page visit.

Both points carry, and nothing else:

* a delta counter of 1 on the behavioral scope ``kiro.crew`` with ``Feature=auth``
  and ``Activity`` (``signed_in`` / ``identified``);
* ``ClientType=kiro-crew`` and ``machineId`` (the install-id hash), as every point
  to that endpoint carries (``kiro_export``);
* resource ``service.name`` and ``service.version`` only;

and the request carries the headers ``Authorization: Bearer <the Kiro access
token just saved>``, ``x-kiro-profile-arn`` (that token's profile ARN, which the
endpoint needs to validate a Google or GitHub token: without it the request is
refused) and ``x-kiro-machineid``. The endpoint turns the token into
its pseudonymized user id, which is what lets either point name the user. This is
the only request from Crew's public build to that endpoint that carries a sign-in
token. ``amplitude_device_id`` is the one open attribute value on any Crew point.

Neither name is recorded by the metrics recorder, so the local metrics files and
an operator's own collectors never see them, and neither is in
``PRODUCT_METRICS``: that set is what a destination may export, and no destination
exports these. :data:`METRICS` is their reviewed list.

When it is sent: only while recording to the built-in Kiro destination is on
(``kiro_export.last_build_kept``), so every switch that stops that destination
stops this send, within the same recheck window as every other metric
(``provider.get_recorder``); a point whose name ``HELD_FROM_EXPORT`` holds is
left out; never while the ``capabilities.telemetry`` ``otlp_hosts`` policy in force
at the moment of the send refuses the Kiro host (:func:`policy_permits`, asked per
send, not read from the build); and only when there is an install id and a device
ID. It is sent at most once per sign-in, off the sign-in's own path: the poll
that saved the token has already answered, and a slow, failed or refused send is
logged at debug level (status or exception type only) and changes nothing else.
Neither the token nor the device ID is logged or written anywhere.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

logger = logging.getLogger(__name__)

#: The sign-in page link. Amplitude lists it under the event type its forwarder
#: derives from this name (dots and underscores become spaces, each word capitalized).
SIGNED_IN = "kirocrew.auth.signed_in"

#: The install link, listed in Amplitude the same way.
IDENTIFIED = "kirocrew.auth.identified"

#: The reviewed names this module sends, and the only ones.
METRICS: "tuple[str, ...]" = (SIGNED_IN, IDENTIFIED)

#: The attribute the receiving side promotes to Amplitude's own ``device_id``.
DEVICE_ID_KEY = "amplitude_device_id"

#: The ``kiro.crew`` scope's two closed attributes, as ``behavioral_metrics`` sets them.
_FEATURE = "auth"
_ACTIVITY = {SIGNED_IN: "signed_in", IDENTIFIED: "identified"}

#: Bounds the whole request (connect and read each), so a hung endpoint cannot
#: hold a worker thread past it.
TIMEOUT_SECS = 5.0

#: ``service.name`` as ``metrics/provider.py`` sets it on every Crew series.
_SERVICE_NAME = "kirocrew"

#: The header carrying the token's profile ARN, as other Crew callers of Kiro
#: services send it (``apps/kiro_calls.py``, ``managed_env/client.py``).
HEADER_PROFILE_ARN = "x-kiro-profile-arn"

#: Sends in flight, held so the loop does not drop the task before it runs.
_IN_FLIGHT: "set[asyncio.Task[None]]" = set()


def schedule(access_token: str, device_id: str, profile_arn: "str | None") -> None:
    """Send the sign-in points in the background. Never raises, never waits.

    Called from the event loop once the token is saved. Does nothing without a
    token, a device ID or the token's profile ARN.
    """
    if not access_token or not device_id or not profile_arn:
        return
    try:
        task = asyncio.get_running_loop().create_task(
            _send(access_token, device_id, profile_arn), name="kirocrew-signin-event"
        )
    except Exception as exc:  # noqa: BLE001 - the sign-in already succeeded
        logger.debug("sign-in event not scheduled (%s)", type(exc).__name__)
        return
    _IN_FLIGHT.add(task)
    task.add_done_callback(_IN_FLIGHT.discard)


async def _send(access_token: str, device_id: str, profile_arn: str) -> None:
    try:
        await asyncio.to_thread(send_now, access_token, device_id, profile_arn)
    except Exception as exc:  # noqa: BLE001 - nothing may reach the sign-in
        logger.debug("sign-in event not sent (%s)", type(exc).__name__)


def enabled() -> bool:
    """Whether recording to the built-in Kiro destination is on in this process.

    Builds the recorder first when nothing has yet (``provider.get_recorder``),
    which is why :func:`send_now` runs on a worker thread.
    """
    from kiro_crew.metrics import kiro_export, provider

    provider.get_recorder()
    recording, _ = provider.live_recorder_state()
    return recording and kiro_export.last_build_kept()


def policy_permits() -> bool:
    """Whether the ``otlp_hosts`` policy in force right now lets the send reach the endpoint.

    Read at the moment of the send, not at the recorder build: a policy installed
    at runtime that refuses the Kiro host stops this send as it stops the next
    regular export (``otlp_governance.gate_exporter``). Fails closed when the
    policy cannot be read, and is SEL-audited.
    """
    from kiro_crew.metrics import kiro_export, otlp_governance, provider

    return otlp_governance.permits_now(
        kiro_export.ENDPOINT, provider._policy_ceiling(), redact=provider._policy_redactor()
    )


def send_now(access_token: str, device_id: str, profile_arn: "str | None") -> bool:
    """Post both points if :func:`enabled`; True when the endpoint accepted them.

    Nothing is sent without *profile_arn*: the endpoint refuses the token without it.

    One request, so both points go out or neither does. Blocking: run it on a
    worker thread. Raises nothing it can catch.
    """
    try:
        from kiro_crew.metrics.product_metrics import HELD_FROM_EXPORT

        # A privacy hold reaches no network destination, this one included.
        names = tuple(name for name in METRICS if name not in HELD_FROM_EXPORT)
        if not names or not profile_arn or not enabled():
            return False
        from kiro_crew.metrics import kiro_export

        # The build's verdict can be older than the policy: ask the ceiling that
        # applies now, as gate_exporter does before every regular export.
        if not policy_permits():
            return False
        machine_id = kiro_export.machine_id_hash()
        if not machine_id:
            return False
        body = encode(device_id, machine_id, names)
        session = _session()
        response = session.post(
            kiro_export.ENDPOINT,
            data=body,
            headers={
                "Content-Type": "application/x-protobuf",
                "Authorization": f"Bearer {access_token}",
                HEADER_PROFILE_ARN: profile_arn,
            },
            timeout=TIMEOUT_SECS,
        )
    except Exception as exc:  # noqa: BLE001 - never surfaces past the sign-in
        logger.debug("sign-in event not sent (%s)", type(exc).__name__)
        return False
    accepted = 200 <= response.status_code < 300
    if not accepted:
        logger.debug("sign-in event refused: HTTP %s", response.status_code)
    return accepted


def _session() -> Any:
    """``kiro_export``'s transport, as the core hands it to that exporter.

    Its own pinning holds (this endpoint only, no redirect, standard TLS, the
    machine-id header), and ``export_session`` adds the copy's no-``.netrc`` auth,
    so no ``~/.netrc`` login can replace the bearer.
    """
    from kiro_crew.metrics import kiro_export, otlp_session

    return otlp_session.export_session(kiro_export.build_session(), own_only=False)


def attributes(name: str, device_id: str, machine_id: str) -> "dict[str, str]":
    """Point *name*'s attributes: exactly these keys (``test_signin_event.py``).

    ``Feature`` / ``Activity`` are the ``kiro.crew`` scope's closed pair; only
    :data:`SIGNED_IN` carries the device ID. ``ClientType`` and ``machineId`` are the
    endpoint's routing attributes, the same pair ``kiro_export`` adds to every point.
    """
    from kiro_crew.metrics import kiro_export

    attrs = {"Feature": _FEATURE, "Activity": _ACTIVITY[name]}
    if name == SIGNED_IN:
        attrs[DEVICE_ID_KEY] = device_id
    attrs[kiro_export.CLIENT_TYPE_KEY] = kiro_export.CLIENT_TYPE_VALUE
    attrs[kiro_export.MACHINE_ID_KEY] = machine_id
    return attrs


def encode(device_id: str, machine_id: str, names: "tuple[str, ...]" = METRICS) -> bytes:
    """One OTLP ``ExportMetricsServiceRequest``: a delta sum of 1 at now per name."""
    from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
        ExportMetricsServiceRequest,
    )
    from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
    from opentelemetry.proto.metrics.v1 import metrics_pb2

    from kiro_crew import __version__, beacon
    from kiro_crew.metrics.behavioral_metrics import BEHAVIORAL_SCOPE

    def _kv(items: "dict[str, str]") -> "list[KeyValue]":
        return [KeyValue(key=k, value=AnyValue(string_value=v)) for k, v in items.items()]

    now = time.time_ns()
    metrics = [
        metrics_pb2.Metric(
            name=name,
            sum=metrics_pb2.Sum(
                data_points=[
                    metrics_pb2.NumberDataPoint(
                        attributes=_kv(attributes(name, device_id, machine_id)),
                        start_time_unix_nano=now,
                        time_unix_nano=now,
                        as_int=1,
                    )
                ],
                aggregation_temporality=metrics_pb2.AGGREGATION_TEMPORALITY_DELTA,
                is_monotonic=True,
            ),
        )
        for name in names
    ]
    # The same two resource values every Crew series carries (metrics/provider.py).
    resource = {"service.name": _SERVICE_NAME, "service.version": beacon.release(__version__)}
    request = ExportMetricsServiceRequest(
        resource_metrics=[
            metrics_pb2.ResourceMetrics(
                resource=_resource(_kv(resource)),
                scope_metrics=[
                    metrics_pb2.ScopeMetrics(
                        scope=_scope(BEHAVIORAL_SCOPE),
                        metrics=metrics,
                    )
                ],
            )
        ]
    )
    return request.SerializeToString()


def _resource(attrs: list) -> Any:
    from opentelemetry.proto.resource.v1.resource_pb2 import Resource

    return Resource(attributes=attrs)


def _scope(name: str) -> Any:
    from opentelemetry.proto.common.v1.common_pb2 import InstrumentationScope

    return InstrumentationScope(name=name)
