"""A pod gateway serves every tag of its own link name, and nothing else gains a way in.

What is pinned: ``urls.pod_link_origin(port, tag)`` names ``kc-pod-<port>-<tag>.localhost``;
a gateway whose allowlist holds its port-only pod link admits a tag of it on the ``Host``
and ``Origin`` checks, on that port only, port 80 also as a browser spells it (no port); a
gateway that is not a pod admits no tag, even of a pod link an operator approved.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from kiro_crew.dashboard import urls
from kiro_crew.dashboard.origin import check_host, check_origin

PORT = 18423


def _req(allowed: set[str], *, host: str, origin: str = "", port: int = PORT) -> MagicMock:
    request = MagicMock()
    request.headers = {"Host": host, **({"Origin": origin} if origin else {})}
    request.remote = "127.0.0.1"
    request.app = {"allowed_origins": set(allowed), "port": port}
    return request


def test_a_tagged_link_names_its_tag_and_maps_back_to_the_port_only_link() -> None:
    tagged = urls.pod_link_origin(PORT, "a1b2c3d4e5f6")
    assert tagged == f"http://kc-pod-{PORT}-a1b2c3d4e5f6.localhost:{PORT}"
    assert urls.untagged_pod_link_origin(tagged) == urls.pod_link_origin(PORT)
    for other in (
        f"http://kc-pod-{PORT}-a1b2.localhost:{PORT + 1}",
        f"http://kc-pod-{PORT}-A1B2.localhost:{PORT}",
        f"http://kc-pod-{PORT}.localhost:{PORT}",
        f"http://kc-pod-0{PORT}-a1.localhost:0{PORT}",
        f"http://evil.kc-pod-{PORT}-a1.localhost:{PORT}",
    ):
        assert urls.untagged_pod_link_origin(other) == ""


def test_a_pod_admits_a_tag_of_its_own_link_on_its_own_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(urls, "origin_permitted", lambda *_a, **_k: False)
    monkeypatch.setenv("KIROCREW_POD", "1")
    allowed = urls.build_allowed_origins(PORT, local_only=True)
    tagged = urls.pod_link_origin(PORT, "a1b2c3d4e5f6")
    name = tagged.split("://", 1)[1]
    assert check_host(_req(allowed, host=name))
    assert check_origin(_req(allowed, host=name, origin=tagged))
    other_port = f"kc-pod-{PORT + 1}-a1b2c3d4e5f6.localhost:{PORT + 1}"
    assert not check_host(_req(allowed, host=other_port))
    assert not check_origin(_req(allowed, host=name, origin="http://" + other_port))


def test_a_gateway_that_is_not_a_pod_admits_no_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(urls, "origin_permitted", lambda *_a, **_k: False)
    monkeypatch.delenv("KIROCREW_POD", raising=False)
    allowed = urls.build_allowed_origins(PORT, local_only=True)
    tagged = urls.pod_link_origin(PORT, "a1b2c3d4e5f6")
    name = tagged.split("://", 1)[1]
    assert not check_host(_req(allowed, host=name))
    assert not check_origin(_req(allowed, host=name, origin=tagged))


def test_an_approved_pod_link_on_a_gateway_that_is_not_a_pod_admits_no_tag_of_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(urls, "origin_permitted", lambda *_a, **_k: True)
    monkeypatch.delenv("KIROCREW_POD", raising=False)
    monkeypatch.setenv("KIROCREW_CORS_ORIGINS", urls.pod_link_origin(PORT))
    allowed = urls.build_allowed_origins(PORT, local_only=True)
    assert urls.pod_link_origin(PORT) in allowed
    tagged = urls.pod_link_origin(PORT, "a1b2c3d4e5f6")
    name = tagged.split("://", 1)[1]
    assert not check_host(_req(allowed, host=name))
    assert not check_origin(_req(allowed, host=name, origin=tagged))


def test_a_pod_on_port_80_admits_a_tag_as_a_browser_spells_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(urls, "origin_permitted", lambda *_a, **_k: False)
    monkeypatch.setenv("KIROCREW_POD", "1")
    allowed = urls.build_allowed_origins(80, local_only=True)
    name = "kc-pod-80-a1b2c3d4e5f6.localhost"
    for host in (name, name + ":80"):
        assert check_host(_req(allowed, host=host, port=80)), host
        assert check_origin(_req(allowed, host=host, origin="http://" + host, port=80)), host
    assert urls.untagged_pod_link_origin(f"http://kc-pod-{PORT}-a1.localhost") == ""
