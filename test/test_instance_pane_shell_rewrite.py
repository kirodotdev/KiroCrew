"""The pane HTML-shell rewrite (RFC rfc-remote-crew-pane-relay, boot under prefix).

A relayed pane is the REMOTE crew's own dashboard shell, built with a root base,
so its bootstrap refs (``/assets``, ``/vendor``, the icons) are root-absolute and
would escape the capability prefix. ``rewrite_pane_shell`` rebases those under
``/instance-pane/<cap>/`` and neutralizes the service-worker registration, so the
pane boots from the hub origin.

These tests pin:

1. Every root-absolute bootstrap ref -- script/link ``src``/``href`` and the
   inline import map's values -- lands under the prefix.
2. The service worker is not registered (it routes by root paths).
3. A non-absolute, scheme-relative, external, or data ref is left byte-identical,
   and so is a ``/x`` that is NOT a bootstrap ref (e.g. in a script body).
4. The real built shell (``website/dist/index.html``), when present, has no
   root-absolute bootstrap ref left after the rewrite -- the item-(b) boot/
   containment check against the actual build.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from kiro_crew.dashboard.instance_pane_shell_rewrite import rewrite_pane_shell

PREFIX = "/instance-pane/cap-abc/"

# A shell carrying one of every ref kind the real build emits, plus refs that must
# NOT be rewritten (external, data, scheme-relative, and a `/x` inside a script
# body that is not a bootstrap attribute).
_SHELL = """<!DOCTYPE html>
<html><head>
<link rel="icon" href="/logo.png" type="image/png" />
<link rel="manifest" href="/manifest.json" crossorigin="use-credentials" />
<script>window.__x = fetch('/api/theme/boot'); var s = "/not-a-tag-ref";</script>
<script type="importmap">{"imports":{"react":"/vendor/react.mjs","lucide-react":"/vendor/lucide-react.mjs"}}</script>
<script type="module" crossorigin src="/assets/main-ABC.js"></script>
<link rel="modulepreload" crossorigin href="/assets/vendor-react-XYZ.js">
<link rel="stylesheet" crossorigin href="/assets/first-load-0.css">
<link rel="preconnect" href="https://fonts.example.com">
<link rel="icon" href="data:image/png;base64,AAAA">
<link rel="alternate" href="//cdn.example.com/x.js">
</head><body>
<script>if ('serviceWorker' in navigator) { navigator.serviceWorker.register('/sw.js').catch(function(){}) }</script>
</body></html>
"""


def _tag_refs(html: str) -> list[str]:
    return re.findall(r'<(?:script|link)\b[^>]*?\b(?:src|href)="([^"]*)"', html, re.IGNORECASE)


def _importmap_values(html: str) -> list[str]:
    block = re.search(r'type="importmap"[^>]*>(.*?)</script>', html, re.IGNORECASE | re.DOTALL)
    if not block:
        return []
    return [v for _k, v in re.findall(r'"([^"]+)"\s*:\s*"([^"]+)"', block.group(1))]


def test_every_bootstrap_ref_lands_under_the_prefix() -> None:
    out = rewrite_pane_shell(_SHELL, PREFIX)
    base = PREFIX.rstrip("/")
    refs = _tag_refs(out) + _importmap_values(out)
    # Every root-absolute ref is now under the prefix; none escapes to the hub root.
    escaped = [
        r
        for r in refs
        if r.startswith("/") and not r.startswith("//") and not r.startswith(base + "/")
    ]
    assert escaped == [], f"bootstrap refs that escape the pane prefix: {escaped}"
    # The specific bootstrap entries are present and rebased.
    assert f"{base}/assets/main-ABC.js" in _tag_refs(out)
    assert f"{base}/vendor/react.mjs" in _importmap_values(out)
    assert f"{base}/logo.png" in _tag_refs(out)


def test_service_worker_is_not_registered() -> None:
    out = rewrite_pane_shell(_SHELL, PREFIX)
    assert "navigator.serviceWorker.register('/sw.js')" not in out
    assert "Promise.resolve()" in out


def test_non_bootstrap_refs_are_left_unchanged() -> None:
    out = rewrite_pane_shell(_SHELL, PREFIX)
    # External, data and scheme-relative refs are untouched.
    assert 'href="https://fonts.example.com"' in out
    assert 'href="data:image/png;base64,AAAA"' in out
    assert 'href="//cdn.example.com/x.js"' in out
    # A `/x` in a script BODY (not a src/href attribute) is not a bootstrap ref,
    # so it is left alone; its /api fetch is rebased at runtime by the SPA shim.
    assert "fetch('/api/theme/boot')" in out
    assert 'var s = "/not-a-tag-ref";' in out


def test_scheme_relative_tag_ref_is_not_rebased() -> None:
    # A `//host/x` src is scheme-relative (resolves to an absolute origin), never
    # a same-origin path, so it must not be dragged under the prefix.
    out = rewrite_pane_shell('<script src="//cdn.example.com/a.js"></script>', PREFIX)
    assert out == '<script src="//cdn.example.com/a.js"></script>'


def test_the_rewrite_handles_an_adversarial_body_without_hanging() -> None:
    """A crafted body of many ``<script type="importmap">`` openers must not make
    the rewrite blow up. The old backtracking regex went quadratic on exactly this
    shape (an 80 KB body took seconds); the linear single-pass scanner processes a
    much larger one here and returns promptly. A quadratic pass would not finish
    inside the suite's per-test timeout, so reaching the assertions at all is the
    regression guard -- no wall-clock assertion, which would be flaky on a loaded
    machine.

    The output is also checked: with no closing ``</script>`` the importmap bodies
    are never treated as import maps (no close is ahead), so the stray ``/x``
    strings are left as is -- the scanner neither rewrites a body it cannot bound
    nor corrupts the input."""
    n = 50_000  # ~1.3 MB of repeated openers; a quadratic pass would be minutes
    body = "<html><head>" + ('<script type="importmap">"/x' * n) + "</head>"
    out = rewrite_pane_shell(body, PREFIX)
    # It returned (did not hang) and did not grow the input unboundedly.
    assert isinstance(out, str)
    assert len(out) <= len(body) + len(PREFIX) * 4  # no runaway expansion
    # No close ahead -> importmap bodies not rebased -> the "/x" strings survive.
    assert '"/x' in out


def test_a_tag_with_many_repeated_present_and_absent_attributes_is_linear() -> None:
    """One <script> tag with many repeated `src=` and NO `href=` must not go
    quadratic: a naive scan re-searches the whole suffix for the absent `href=`
    on every iteration. The attribute-match cache scans each attribute once, so a
    large such tag returns promptly; reaching the assertions is the regression
    guard (a quadratic pass would not finish inside the suite timeout)."""
    n = 40_000
    tag = "<script " + ('src="/a" ' * n) + "></script>"
    out = rewrite_pane_shell("<html><head>" + tag + "</head>", PREFIX)
    assert isinstance(out, str)
    # Every root-absolute src was rebased under the prefix; none left at /a.
    base = PREFIX.rstrip("/")
    assert f'src="{base}/a"' in out
    assert 'src="/a"' not in out


def test_an_ordinary_script_body_is_not_rebased() -> None:
    # Only a type="importmap" script has its BODY rebased. A normal inline script
    # whose body contains a "/x" string must be left byte-identical.
    html = '<html><head><script>var p = "/api/x"; fetch("/assets/y")</script></head>'
    out = rewrite_pane_shell(html, PREFIX)
    assert out == html.replace(
        "<head>", "<head>" + _SHIM_TAG
    ), "an ordinary script body must not be rewritten"


_SHIM_TAG = '<script src="/instance-pane/cap-abc/vendor/opaque-origin-shim.js"></script>'


def test_the_opaque_origin_shim_is_the_shell_s_first_script() -> None:
    # A relayed pane is an opaque origin; the shim's stand-ins must be in place
    # before any module script touches storage, so it is the first thing in <head>,
    # a classic (not deferred) script under the capability prefix.
    html = '<html><head lang="en"><script type="module" src="/assets/main.js"></script></head>'
    out = rewrite_pane_shell(html, PREFIX)
    assert out.startswith('<html><head lang="en">' + _SHIM_TAG)
    assert out.index(_SHIM_TAG) < out.index("/instance-pane/cap-abc/assets/main.js")
    assert rewrite_pane_shell("<p>no head</p>", PREFIX) == "<p>no head</p>"


def test_the_shim_goes_after_the_head_opener_only() -> None:
    # `<header>` is not `<head>`; the case of the tag does not matter; an opener
    # with no `>` after it is not one.
    out = rewrite_pane_shell("<html><header></header><HEAD id=x><title>t</title>", PREFIX)
    assert out == "<html><header></header><HEAD id=x>" + _SHIM_TAG + "<title>t</title>"
    assert rewrite_pane_shell("<html><head lang=en", PREFIX) == "<html><head lang=en"


def test_a_shell_of_unclosed_head_openers_is_scanned_in_linear_time() -> None:
    """A remote's shell of repeated `<head ` with no `>` must not make the shim
    injection rescan the rest of the document at every opener: a crafted 2 MiB
    shell would then hold the hub's event loop for minutes."""
    from conftest import assert_rejected_without_backtracking

    def reject(text: str) -> None:
        assert rewrite_pane_shell(text, PREFIX) == text

    assert_rejected_without_backtracking(reject, lambda n: "<html>" + "<head " * n)


def _built_shell() -> str | None:
    # website/dist/index.html when the frontend was built (local run, or a job
    # that builds it). Absent in a backend-only checkout -> the test skips.
    here = Path(__file__).resolve().parent.parent
    for candidate in (
        here / "website" / "dist" / "index.html",
        here / "src" / "kiro_crew" / "static" / "dist" / "index.html",
    ):
        if candidate.exists():
            return candidate.read_text(encoding="utf-8")
    return None


def test_the_real_built_shell_has_no_escaping_ref_after_rewrite() -> None:
    """Item (b): read the ACTUAL built shell and confirm the rewrite leaves no
    root-absolute bootstrap ref that would escape the pane prefix. Skips when the
    frontend has not been built in this checkout."""
    html = _built_shell()
    if html is None:
        pytest.skip("frontend not built (no website/dist/index.html); run npm run build")
    # The stock build must start with root-absolute refs, else this test is not
    # proving anything about the real escape it guards.
    assert any(
        r.startswith("/") and not r.startswith("//") for r in _tag_refs(html)
    ), "built shell has no root-absolute bootstrap ref; the rewrite guard is vacuous"
    out = rewrite_pane_shell(html, PREFIX)
    base = PREFIX.rstrip("/")
    refs = _tag_refs(out) + _importmap_values(out)
    escaped = [
        r
        for r in refs
        if r.startswith("/") and not r.startswith("//") and not r.startswith(base + "/")
    ]
    assert escaped == [], f"real built shell leaves refs escaping the prefix: {escaped}"
    assert "navigator.serviceWorker.register('/sw.js')" not in out
