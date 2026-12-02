#!/usr/bin/env python3
"""Pasting a PULL REQUEST link into the add-repo field.

That field is the only place in the app you can type, so a URL from the clipboard
lands there whatever it points at. A PR link pins that PR's repo and reports the
PR back so the caller can open it, rather than being refused in favour of the
paste-PR box — which only exists once a repo is already picked, i.e. the thing the
user is trying to do.
"""
from __future__ import annotations

import json
import os
import unittest
from typing import Any

import pytest
from aiohttp import web
from sage_lib import discovery, store

from kiro_crew.apps.builtins.code_review_sage.tests.backend_routes_helpers import (
    _load_routes_module,
)
from kiro_crew.apps.builtins.code_review_sage.tests.fixtures import OwnerRequest

#: This test's own copy of ``backend/routes.py``, bound by ``_fresh_routes``.
routes: Any


@pytest.fixture(autouse=True)
def _fresh_routes():
    """Give each test its own copy of ``backend/routes.py``, named inside the package.

    The handlers keep process state on the module, so a fresh copy per test starts that
    state empty and nothing one test leaves there reaches the next.
    """
    global routes
    routes = _load_routes_module()


class _FakeRequest(OwnerRequest):
    """Minimal stand-in: the handler reads the method and the JSON body."""

    def __init__(self, body: dict, method: str = "POST"):
        super().__init__()
        self._body = body
        self.method = method

    async def json(self):
        return self._body


def _text(resp: web.Response) -> str:
    return resp.text or ""


class TestPullRequestRef(unittest.TestCase):
    def test_parses_a_pull_request_url(self):
        ref = routes._pull_request_ref(
            "https://github.com/kirodotdev/KiroCrew/pull/777")
        assert ref is not None
        self.assertEqual(ref["owner"], "kirodotdev")
        self.assertEqual(ref["repo"], "KiroCrew")  # brand-ok: repo name
        self.assertEqual(ref["number"], 777)
        # The change id has to match the one the review path writes, or the opened
        # PR would not line up with its own review.
        self.assertEqual(ref["change_id"], "GH-kirodotdev-KiroCrew-777")

    def test_a_repo_url_is_not_a_pull_request(self):
        self.assertIsNone(
            routes._pull_request_ref("https://github.com/kirodotdev/KiroCrew"))

    def test_a_bare_slug_is_not_a_pull_request(self):
        self.assertIsNone(routes._pull_request_ref("kirodotdev/KiroCrew"))

    def test_a_malformed_pull_request_url_falls_through(self):
        # Returning None lets the caller try repo-URL parsing and report ITS error,
        # rather than this helper raising on input it does not own.
        self.assertIsNone(routes._pull_request_ref("https://github.com/pull/777"))
        self.assertIsNone(routes._pull_request_ref("https://evil.test/o/r/pull/1"))

    def test_extra_path_segments_do_not_confuse_it(self):
        ref = routes._pull_request_ref(
            "https://github.com/kirodotdev/KiroCrew/pull/777/files#r123")
        assert ref is not None
        self.assertEqual(ref["number"], 777)
        # Normalised, not echoed: the url is rebuilt from validated parts.
        self.assertEqual(ref["url"],
                         "https://github.com/kirodotdev/KiroCrew/pull/777")


class TestRepoEndpointWithPullRequest(unittest.IsolatedAsyncioTestCase):
    @pytest.fixture(autouse=True)
    def _per_test_dirs(self, tmp_path):
        """Hand ``setUp`` pytest's per-test directory; pytest removes it."""
        self._tmp_path = tmp_path

    def setUp(self):
        self.tmp = str(self._tmp_path)
        self._old = os.environ.get("KIROCREW_HOME")
        os.environ["KIROCREW_HOME"] = self.tmp
        store.ensure_layout()

    def tearDown(self):
        if self._old is None:
            os.environ.pop("KIROCREW_HOME", None)
        else:
            os.environ["KIROCREW_HOME"] = self._old

    async def test_pins_the_repo_and_reports_the_pull_request(self):
        resp = await routes._handle_repos(_FakeRequest(  # type: ignore[arg-type]
            {"repo": "https://github.com/kirodotdev/KiroCrew/pull/777"}))
        self.assertEqual(resp.status, 200)
        body = _text(resp)
        self.assertIn("kirodotdev", body)
        self.assertIn("pull_request", body)
        # And it really is pinned, not just echoed.
        pinned = [f"{r['owner']}/{r['repo']}" for r in discovery.read_repos()]
        self.assertIn("kirodotdev/KiroCrew", pinned)

    async def test_a_repo_url_reports_no_pull_request(self):
        resp = await routes._handle_repos(_FakeRequest(  # type: ignore[arg-type]
            {"repo": "https://github.com/kirodotdev/KiroCrew"}))
        self.assertEqual(resp.status, 200)
        self.assertNotIn("pull_request", _text(resp))

    async def test_reports_which_repo_was_added(self):
        # repos[0] is only the added repo if the store happens to prepend, so the
        # response names it.
        await routes._handle_repos(_FakeRequest(  # type: ignore[arg-type]
            {"repo": "https://github.com/first/one"}))
        resp = await routes._handle_repos(_FakeRequest(  # type: ignore[arg-type]
            {"repo": "https://github.com/second/two"}))
        self.assertIn('"added"', _text(resp))
        self.assertIn("second", _text(resp))

    async def test_a_hostile_host_is_still_refused(self):
        resp = await routes._handle_repos(_FakeRequest(  # type: ignore[arg-type]
            {"repo": "https://evil.test/kirodotdev/KiroCrew/pull/777"}))
        self.assertEqual(resp.status, 400)

    def _allow_ghe_host(self):
        # Write the opt-in host into THIS test's isolated config.json, exercising
        # the real config path the adapters read.
        cfg_path = store.data_dir() / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["github_hosts"] = ["github.com", "acme.ghe.com"]
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

    async def test_a_ghe_pull_request_cannot_be_pinned(self):
        # The pinned-repo store carries no host, so pinning would silently target
        # the wrong instance later; the refusal points at the PR paste flow.
        self._allow_ghe_host()
        resp = await routes._handle_repos(_FakeRequest(  # type: ignore[arg-type]
            {"repo": "https://acme.ghe.com/o/r/pull/9"}))
        self.assertEqual(resp.status, 400)
        self.assertIn("unsupported_repo_host", _text(resp))

    async def test_a_ghe_repo_url_cannot_be_pinned(self):
        self._allow_ghe_host()
        resp = await routes._handle_repos(_FakeRequest(  # type: ignore[arg-type]
            {"repo": "https://acme.ghe.com/o/r"}))
        self.assertEqual(resp.status, 400)
        self.assertIn("unsupported_repo_host", _text(resp))

    async def test_pull_request_ref_keeps_the_ghe_host(self):
        self._allow_ghe_host()
        ref = routes._pull_request_ref("https://acme.ghe.com/o/r/pull/9")
        assert ref is not None
        self.assertEqual(ref["host"], "acme.ghe.com")
        self.assertEqual(ref["url"], "https://acme.ghe.com/o/r/pull/9")
        self.assertEqual(ref["change_id"], "GH-acme.ghe.com-o-r-9")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
