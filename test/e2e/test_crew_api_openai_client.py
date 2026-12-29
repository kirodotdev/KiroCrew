"""The stock ``openai`` Python package against a headless gateway.

The Crew API keeps the OpenAI shape for ``GET /v1/models`` and ``POST /v1/responses``
(``rfc-crew-api.md``), so a program written for OpenAI works once it changes only its
address and its key. This module holds the gateway to that with the unmodified client.

One gateway for the module: ``kirocrew gateway --headless`` (the API alone, no
dashboard, bound to 127.0.0.1) on a scratch home, with the packaged fake ACP backend as
its engine, so no model is called. The client is built with ``base_url`` and
``api_key``, plus a bounded ``timeout`` and no retries so a hang or a refusal fails here
by name.

Gated like the other real-gateway modules (``docs/ci/e2e-gate.md``): ``KIROCREW_E2E``
lifts the skip, and it runs with ``-n0``.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import os
import sys
import urllib.parse
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from e2e.crew_api_contract_gateway import Gateway
from e2e.test_gateway_boot_matrix import _booted

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(
    not os.environ.get("KIROCREW_E2E"),
    reason="Boots a real gateway. Set KIROCREW_E2E=1 to run.",
)

openai = pytest.importorskip("openai")

#: What the packaged fake ACP backend answers every prompt with.
_REPLY = "pong from the fake ACP backend"


@pytest.fixture(scope="module")
def gateway() -> Iterator[Gateway]:
    with _booted("minimal", headless=True) as (handle, _client):
        yield Gateway(handle)


def _client(gateway: Gateway, key: str) -> Any:
    return openai.OpenAI(
        base_url=gateway.origin + "/v1",
        api_key=key,
        timeout=FALLBACK_TIMEOUT_SECS,
        max_retries=0,
    )


@pytest.fixture(scope="module")
def client(gateway: Gateway) -> Any:
    # The credential a Crew API client gets from `kirocrew token --bearer`.
    return _client(gateway, gateway.owner_credential)


def test_the_stock_client_lists_the_models(gateway: Gateway, client: Any) -> None:
    ids = [model.id for model in client.models.list()]
    assert gateway.model in ids, ids


def test_a_streamed_response_parses_to_completion(gateway: Gateway, client: Any) -> None:
    events = list(client.responses.create(model=gateway.model, input="hello", stream=True))
    kinds = [event.type for event in events]
    assert kinds[0] == "response.created", kinds
    assert kinds[-1] == "response.completed", kinds
    deltas = "".join(event.delta for event in events if event.type == "response.output_text.delta")
    assert deltas == _REPLY
    assert events[-1].response.status == "completed"
    assert events[-1].response.output_text == _REPLY


def test_the_stream_helper_builds_the_final_response(gateway: Gateway, client: Any) -> None:
    # The helper checks the events' order and rebuilds the response from them, so
    # an event out of place or a missing field fails here.
    with client.responses.stream(model=gateway.model, input="hello") as stream:
        for _event in stream:
            pass
        final = stream.get_final_response()
    assert final.status == "completed"
    assert final.output_text == _REPLY


def test_a_response_without_streaming(gateway: Gateway, client: Any) -> None:
    response = client.responses.create(model=gateway.model, input="hello")
    assert response.status == "completed"
    assert response.output_text == _REPLY


def test_a_wrong_key_is_the_clients_authentication_error(gateway: Gateway) -> None:
    with pytest.raises(openai.AuthenticationError) as refused:
        _client(gateway, "not-a-credential-this-gateway-signed").models.list()
    assert refused.value.status_code == 401
    # The client reads the error object out of the body; it carries a message.
    assert isinstance(refused.value.body, dict) and refused.value.body.get("message")


def test_the_gateway_serves_no_dashboard_page(gateway: Gateway) -> None:
    host, port = _host_and_port(gateway)
    connection = http.client.HTTPConnection(host, port, timeout=FALLBACK_TIMEOUT_SECS)
    try:
        connection.request("GET", "/", headers={"Accept": "text/html"})
        answer = connection.getresponse()
        status, body = answer.status, answer.read()
    finally:
        connection.close()
    assert status == 404, status
    assert json.loads(body)["code"] == "headless"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc/net")
def test_the_gateway_listens_on_loopback_only(gateway: Gateway) -> None:
    _host, port = _host_and_port(gateway)
    listening = _listening_addresses(port)
    assert listening, f"nothing listens on port {port}"
    assert all(ipaddress.ip_address(address).is_loopback for address in listening), listening


def _host_and_port(gateway: Gateway) -> tuple[str, int]:
    origin = urllib.parse.urlsplit(gateway.origin)
    assert origin.hostname and origin.port
    return origin.hostname, origin.port


def _listening_addresses(port: int) -> list[str]:
    """The local addresses of every TCP socket in LISTEN state on *port*."""
    found = []
    for table, width in (("tcp", 4), ("tcp6", 16)):
        lines = Path(f"/proc/net/{table}").read_text(encoding="utf-8").splitlines()[1:]
        for line in lines:
            local, state = line.split()[1], line.split()[3]
            address, hex_port = local.split(":")
            if state != "0A" or int(hex_port, 16) != port:
                continue
            raw = bytes.fromhex(address)
            # /proc/net writes each 32-bit word of the address in host byte order.
            step = -1 if sys.byteorder == "little" else 1
            words = [raw[i : i + 4][::step] for i in range(0, width, 4)]
            found.append(str(ipaddress.ip_address(b"".join(words))))
    return found
