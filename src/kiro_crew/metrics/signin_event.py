"""The one sign-in event that carries the sign-in page's analytics device ID.

When a Google or GitHub loopback sign-in returns the portal's device ID
(``auth/login/portal.py``, ``split_callback_state``) and the token has been
saved, :func:`schedule` sends ONE data point of :data:`SIGNED_IN` to the Kiro
telemetry endpoint (``kiro_export.ENDPOINT``). Product analytics uses it to join
the visitor profile the sign-in page recorded under that device ID to the Kiro
user who signed in, as the IDE and kiro-cli already do on their own sign-in
events.

What it sends, and nothing else:

* the point: :data:`SIGNED_IN`, a delta counter of 1, on the behavioral scope
  ``kiro.crew`` with ``Feature=auth`` and ``Activity=signed_in``;
* ``ClientType=kiro-crew`` and ``machineId`` (the install-id hash), as every
  point to that endpoint carries (``kiro_export``);
* ``amplitude_device_id``: the device ID the sign-in page put on the callback,
  unchanged. It is the one open value on any Crew product metric. It is set
  only here, never on the recorder, so no other destination receives it;
* resource ``service.name`` and ``service.version`` only;
* headers ``Authorization: Bearer <the Kiro access token just saved>`` and
  ``x-kiro-machineid``. The endpoint turns the token into its pseudonymized user
  id; the token is what lets the event name the user at all. This is the only
  request from Crew's public build to that endpoint that carries a sign-in token.

When it is sent: only while recording to the built-in Kiro destination is on
(``kiro_export.last_build_kept``), so every switch that stops that destination
stops this event, within the same recheck window as every other metric
(``provider.get_recorder``); never while ``HELD_FROM_EXPORT`` names it; never
while the ``capabilities.telemetry`` ``otlp_hosts`` policy in force at the moment
of the send refuses the Kiro host (:func:`policy_permits`, asked per send, not
read from the build); and only when there is an install id and a device ID. It is
sent at most once per sign-in, off the sign-in's own path: the poll that saved
the token has already answered, and a slow, failed or refused send is logged at
debug level (status or exception type only) and changes nothing else. Neither
the token nor the device ID is logged or written anywhere.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

logger = logging.getLogger(__name__)

#: The metric name. Amplitude shows it as "Kirocrew Auth Signed In".
SIGNED_IN = "kirocrew.auth.signed_in"

#: The attribute the receiving side promotes to Amplitude's own ``device_id``.
DEVICE_ID_KEY = "amplitude_device_id"

#: Bounds the whole request (connect and read each), so a hung endpoint cannot
#: hold a worker thread past it.
TIMEOUT_SECS = 5.0

#: ``service.name`` as ``metrics/provider.py`` sets it on every Crew series.
_SERVICE_NAME = "kirocrew"

#: Sends in flight, held so the loop does not drop the task before it runs.
_IN_FLIGHT: "set[asyncio.Task[None]]" = set()


def schedule(access_token: str, device_id: str) -> None:
    """Send the sign-in event in the background. Never raises, never waits.

    Called from the event loop once the token is saved. Does nothing without a
    token or a device ID.
    """
    if not access_token or not device_id:
        return
    try:
        task = asyncio.get_running_loop().create_task(
            _send(access_token, device_id), name="kirocrew-signin-event"
        )
    except Exception as exc:  # noqa: BLE001 - the sign-in already succeeded
        logger.debug("sign-in event not scheduled (%s)", type(exc).__name__)
        return
    _IN_FLIGHT.add(task)
    task.add_done_callback(_IN_FLIGHT.discard)


async def _send(access_token: str, device_id: str) -> None:
    try:
        await asyncio.to_thread(send_now, access_token, device_id)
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
    """Whether the ``otlp_hosts`` policy in force right now lets the event reach the endpoint.

    Read at the moment of the send, not at the recorder build: a policy installed
    at runtime that refuses the Kiro host stops this event as it stops the next
    regular export (``otlp_governance.gate_exporter``). Fails closed when the
    policy cannot be read, and is SEL-audited.
    """
    from kiro_crew.metrics import kiro_export, otlp_governance, provider

    return otlp_governance.permits_now(
        kiro_export.ENDPOINT, provider._policy_ceiling(), redact=provider._policy_redactor()
    )


def send_now(access_token: str, device_id: str) -> bool:
    """Post the event if :func:`enabled`; True when the endpoint accepted it.

    Blocking: run it on a worker thread. Raises nothing it can catch.
    """
    try:
        from kiro_crew.metrics.product_metrics import HELD_FROM_EXPORT

        # A privacy hold reaches no network destination, this one included.
        if SIGNED_IN in HELD_FROM_EXPORT or not enabled():
            return False
        from kiro_crew.metrics import kiro_export

        # The build's verdict can be older than the policy: ask the ceiling that
        # applies now, as gate_exporter does before every regular export.
        if not policy_permits():
            return False
        machine_id = kiro_export.machine_id_hash()
        if not machine_id:
            return False
        body = encode(device_id, machine_id)
        session = _session()
        response = session.post(
            kiro_export.ENDPOINT,
            data=body,
            headers={
                "Content-Type": "application/x-protobuf",
                "Authorization": f"Bearer {access_token}",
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


def attributes(device_id: str, machine_id: str) -> "dict[str, str]":
    """The point's attributes: exactly these keys (``test_signin_event.py``).

    The metric's own attributes are the behavioral ``Feature`` / ``Activity`` and
    the device ID (``schema_manifest.json``); ``ClientType`` and ``machineId``
    are the endpoint's routing attributes, the same pair ``kiro_export`` adds to
    every point it sends.
    """
    from kiro_crew.metrics import kiro_export
    from kiro_crew.metrics.behavioral_metrics import behavioral_attributes

    attrs = behavioral_attributes(SIGNED_IN, {DEVICE_ID_KEY: device_id})
    attrs[kiro_export.CLIENT_TYPE_KEY] = kiro_export.CLIENT_TYPE_VALUE
    attrs[kiro_export.MACHINE_ID_KEY] = machine_id
    return {key: str(value) for key, value in attrs.items()}


def encode(device_id: str, machine_id: str) -> bytes:
    """One OTLP ``ExportMetricsServiceRequest``: a delta sum of 1 at now."""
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
    point = metrics_pb2.NumberDataPoint(
        attributes=_kv(attributes(device_id, machine_id)),
        start_time_unix_nano=now,
        time_unix_nano=now,
        as_int=1,
    )
    metric = metrics_pb2.Metric(
        name=SIGNED_IN,
        sum=metrics_pb2.Sum(
            data_points=[point],
            aggregation_temporality=metrics_pb2.AGGREGATION_TEMPORALITY_DELTA,
            is_monotonic=True,
        ),
    )
    # The same two resource values every Crew series carries (metrics/provider.py).
    resource = {"service.name": _SERVICE_NAME, "service.version": beacon.release(__version__)}
    request = ExportMetricsServiceRequest(
        resource_metrics=[
            metrics_pb2.ResourceMetrics(
                resource=_resource(_kv(resource)),
                scope_metrics=[
                    metrics_pb2.ScopeMetrics(
                        scope=_scope(BEHAVIORAL_SCOPE),
                        metrics=[metric],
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
