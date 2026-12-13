"""Rewrite the pane's HTML shell so it boots under the capability prefix.

Why this lives in the relay, not in the build
----------------------------------------------
A relayed pane is the REMOTE crew's own dashboard, fetched over the hub's SSH
forward: the relay forwards ``GET /`` to the remote gateway, which answers with
its OWN ``dist/index.html``. That shell was built with Vite's default base ``/``,
so every bootstrap reference in it is ROOT-ABSOLUTE:

* ``<script type="module" src="/assets/main-*.js">`` and the ``/assets/*``
  ``modulepreload`` / stylesheet links,
* the icon / manifest links (``/logo.png``, ``/manifest.json``, ``/icon-192.png``),
* the inline import map's ``/vendor/*.mjs`` entries.

Served under ``/instance-pane/<cap>/`` those resolve at the HUB ROOT, not under
the prefix, so the browser fetches ``/assets/main-*.js`` with no capability in
the path -- the relay 404s it and the pane never boots. The hub cannot change the
remote's build, so the only lever it has over the shell is the response it
forwards: this module rewrites those root-absolute refs to prefix-absolute
(``/instance-pane/<cap>/...``) as the shell passes through.

Scope, deliberately narrow
--------------------------
Only the shell's own bootstrap surface is rewritten, and only ROOT-ABSOLUTE
values (a leading ``/`` that is not ``//``):

* the ``src`` / ``href`` of ``<script>`` and ``<link>`` tags,
* the string values inside the one ``<script type="importmap">`` block.

Everything else is left byte-for-byte. In particular the inline boot JavaScript
is NOT touched here: its ``/api`` fetches are rebased at runtime by the SPA's
``BASE_PATH`` shims, and its ``navigator.serviceWorker.register('/sw.js')`` is
neutralized below (a worker scoped to root paths would misroute every request
under the prefix). Rewriting arbitrary ``/`` occurrences in script bodies would
be both unsafe and unnecessary.

Linear, not regex
-----------------
The scan is a SINGLE left-to-right pass with a monotonically advancing cursor, so
its cost is linear in the shell length. An earlier regex version
(``<script\\b[^>]*?...`` and ``...>(.*?)</script>``) could backtrack from every
``<script type="importmap">`` opener, which a crafted body of repeated openers
turned quadratic (a measured 80 KB body took seconds). A forward scanner that
never re-reads a character cannot be driven that way, and the caller additionally
caps the body size before this runs.
"""

from __future__ import annotations

import re

#: The service-worker registration the shell runs. A worker caches and routes by
#: ROOT paths (``/api``, ``/assets/``, ``/``), so under the capability prefix it
#: would cache API responses and serve the wrong shell. The pane runs WITHOUT it
#: -- the exact substitution the build's own sub-path path (``withoutServiceWorker``
#: in ``website/scripts/lib/basePath.mjs``) makes.
_SW_REGISTER = "navigator.serviceWorker.register('/sw.js')"
_SW_REPLACEMENT = "Promise.resolve()"

#: Tags whose ``src``/``href`` carry the shell's bootstrap refs. A ``/`` elsewhere
#: (text, a script body) is never an attribute on one of these, so it is untouched.
_REF_TAGS = ("script", "link")


def _is_importmap_tag(tag: str) -> bool:
    """True if ``tag`` (a full ``<script ...>`` opener) declares
    ``type="importmap"``. Whitespace- and quote-tolerant, but it checks the TYPE
    attribute specifically, so an ordinary script that merely mentions the word
    is not treated as one (its body is never rebased)."""
    compact = tag.lower().replace(" ", "").replace("'", '"')
    return 'type="importmap"' in compact or "type=importmap" in compact


def _is_root_absolute(value: str) -> bool:
    """A single-slash absolute path (``/x``), not scheme-relative (``//x``) and
    not empty. Only these are rebased; anything else (relative, ``data:``, an
    external URL, ``//host``) is left as is."""
    return value.startswith("/") and not value.startswith("//")


def _rebase_attr(tag: str, base: str) -> str:
    """Rebase the root-absolute ``src``/``href`` values inside ONE tag's text
    (``<script ...>`` / ``<link ...>``), leaving everything else in the tag as is.
    A single forward scan over the tag; no backtracking."""
    out: list[str] = []
    lowered = tag.lower()  # lowered ONCE; indices line up with ``tag``
    n = len(tag)
    # Cache the next match position of EACH attribute and re-find only the one the
    # loop just consumed. A naive `find("href=", i)` every iteration re-scans the
    # whole suffix for an ABSENT attribute, which is quadratic on a tag of many
    # repeated `src=` and no `href=` -- a remote-controlled shell could stall the
    # event loop that way. Caching makes each attribute scanned once overall.
    s = lowered.find("src=", 0)
    h = lowered.find("href=", 0)
    i = 0
    while i < n:
        if s != -1 and s < i:
            s = lowered.find("src=", i)
        if h != -1 and h < i:
            h = lowered.find("href=", i)
        cand = [p for p in (s, h) if p != -1]
        if not cand:
            out.append(tag[i:])
            break
        pos = min(cand)
        attr_start = pos + (len("src=") if pos == s else len("href="))
        out.append(tag[i:attr_start])
        i = attr_start
        if i >= n or tag[i] != '"':
            # Not a double-quoted value (unquoted or single-quoted): leave it and
            # advance one char so the scan cannot stall.
            continue
        close = tag.find('"', i + 1)
        if close == -1:
            out.append(tag[i:])
            break
        value = tag[i + 1 : close]
        out.append('"')
        out.append(base + value if _is_root_absolute(value) else value)
        out.append('"')
        i = close + 1
    return "".join(out)


def _rebase_importmap(block: str, base: str) -> str:
    """Rebase the root-absolute quoted path values inside an import map's JSON
    text. A forward scan over double-quoted strings; a value that is root-absolute
    is rebased, every other string (a bare specifier like ``react``) is kept."""
    out: list[str] = []
    i = 0
    n = len(block)
    while i < n:
        q = block.find('"', i)
        if q == -1:
            out.append(block[i:])
            break
        close = block.find('"', q + 1)
        if close == -1:
            out.append(block[i:])
            break
        out.append(block[i:q])
        value = block[q + 1 : close]
        out.append('"')
        out.append(base + value if _is_root_absolute(value) else value)
        out.append('"')
        i = close + 1
    return "".join(out)


def rewrite_pane_shell(html: str, prefix: str) -> str:
    """Return *html* with its root-absolute bootstrap refs rebased under *prefix*
    and its service-worker registration neutralized.

    *prefix* is the capability prefix WITH a trailing slash,
    ``/instance-pane/<capability>/``. A root-absolute ``/x`` becomes
    ``/instance-pane/<capability>/x``; ``//x`` (scheme-relative) and any
    non-absolute value are left unchanged.

    One left-to-right pass: find each ``<script``/``<link`` tag, rewrite the
    ``src``/``href`` values inside it, and for a ``type="importmap"`` script also
    rewrite the quoted values in its body. The cursor only moves forward, so the
    cost is linear in ``len(html)`` regardless of how the body is shaped.
    """
    base = prefix.rstrip("/")  # e.g. /instance-pane/<cap>
    lowered_html = html.lower()  # lowered ONCE for case-insensitive finds
    # Whether a ``</script>`` close exists at or after the cursor. ``str.find``
    # positions only advance, so once no close remains ahead, none ever will: a
    # single flag stops a malformed body of many importmap openers (no close) from
    # re-scanning to the end for each opener, which would be quadratic.
    no_script_close_ahead = "</script>" not in lowered_html
    out: list[str] = []
    i = 0
    n = len(html)
    while i < n:
        lt = html.find("<", i)
        if lt == -1:
            out.append(html[i:])
            break
        out.append(html[i:lt])
        # Which ref-tag, if any, starts here? Match the tag name case-insensitively
        # and require a following space or '>' so `<scripted` does not match.
        tag_name = None
        for name in _REF_TAGS:
            end = lt + 1 + len(name)
            if lowered_html[lt + 1 : end] == name and (end >= n or not html[end].isalnum()):
                tag_name = name
                break
        if tag_name is None:
            # Not a ref tag: emit '<' and continue the scan after it.
            out.append("<")
            i = lt + 1
            continue
        gt = html.find(">", lt)
        if gt == -1:
            out.append(html[lt:])
            break
        tag = html[lt : gt + 1]
        rewritten_tag = _rebase_attr(tag, base)
        # An import map's VALUES live in the script body, not the tag, so for a
        # `type="importmap"` script also rebase the body up to its </script>. The
        # check is on the tag's own type attribute, so an ordinary script body is
        # never scanned (its `/x` strings, if any, are left alone).
        if tag_name == "script" and not no_script_close_ahead and _is_importmap_tag(tag):
            close = lowered_html.find("</script>", gt + 1)
            if close == -1:
                # No close remains ahead: do not search again for a later opener.
                no_script_close_ahead = True
            else:
                body = html[gt + 1 : close]
                out.append(rewritten_tag)
                out.append(_rebase_importmap(body, base))
                i = close
                continue
        out.append(rewritten_tag)
        i = gt + 1
    result = "".join(out)
    return _inject_opaque_shim(result.replace(_SW_REGISTER, _SW_REPLACEMENT), prefix)


#: The SPA's opaque-origin stand-ins (``website/src/lib/opaqueOriginShim.ts``),
#: emitted by the build as its own classic script, not in the first-load bundle.
_OPAQUE_SHIM_PATH = "vendor/opaque-origin-shim.js"


def _head_open_end(html: str) -> int:
    """The index just past the shell's first ``<head ...>`` opener, or -1.

    A linear scan, not a ``<head\\b[^>]*>`` search: that pattern rescans to the end
    of the document at every ``<head`` with no ``>`` after it, so a crafted 2 MiB
    shell would hold the hub's event loop for minutes."""
    n = len(html)
    pos = html.find("<")
    while pos != -1:
        after = pos + len("<head")
        if html[pos + 1 : after].lower() == "head" and (
            after >= n or not (html[after].isalnum() or html[after] == "_")
        ):
            gt = html.find(">", after)
            # No ``>`` after this opener means none after any later one either.
            return -1 if gt == -1 else gt + 1
        pos = html.find("<", pos + 1)
    return -1


def _inject_opaque_shim(html: str, prefix: str) -> str:
    """Put the opaque-origin shim first in the relayed shell's ``<head>``.

    A relayed pane is an opaque origin, where storage, service workers, an http
    ``Worker`` and more throw; the shim gives each a safe stand-in and must run
    before any module script touches one. A classic ``<script src>`` with no
    ``async``/``defer`` runs as soon as it is parsed, before every module script
    (those are deferred), so placing it first in ``<head>`` is enough. With no
    ``<head>`` the shell is left as is (it is not one this build wrote)."""
    tag = f'<script src="{prefix.rstrip("/")}/{_OPAQUE_SHIM_PATH}"></script>'
    end = _head_open_end(html)
    if end == -1:
        return html
    return html[:end] + tag + html[end:]


#: A root-absolute ``url(/...)`` in a stylesheet (quoted or not), but not a
#: scheme-relative ``url(//host/...)``.
_CSS_ROOT_URL_RE = re.compile(r"""url\(\s*(['"]?)/(?!/)""")


def rewrite_pane_css(css: str, prefix: str) -> str:
    """Rebase a relayed stylesheet's root-absolute ``url(/...)`` references under
    the capability *prefix*. A browser resolves a stylesheet's ``url()`` itself,
    outside the SPA's JavaScript URL shims, so ``url('/fonts/x.woff2')`` would
    reach the hub's own root instead of the relay (the hub's font handler gives
    the opaque pane no CORS approval, so the font is refused). Relative, data and
    scheme-relative URLs are left alone."""
    base = prefix.rstrip("/")
    return _CSS_ROOT_URL_RE.sub(lambda m: f"url({m.group(1)}{base}/", css)
