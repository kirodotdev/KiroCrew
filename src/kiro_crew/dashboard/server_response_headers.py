"""The response header values and cache policies the dashboard sets.

The Content-Security-Policy, the Permissions-Policy, the CORS and Private Network Access
answer for ``/vendor/``, and the cache-control policies for hashed assets, worker chunks
and everything else. Pure data: ``kiro_crew.dashboard.server`` and
``kiro_crew.dashboard.first_stage`` import every name here and are the only modules that
do, so each one's binding is the one its copy of the security-headers owner reads and the
one a test rebinds.
"""

from __future__ import annotations

# Base Content-Security-Policy applied to all dashboard responses.
# See ``_apply_security_headers`` for the full rationale and the
# instances-mode ``frame-src`` extension.
_BASE_CSP = (
    "default-src 'self'; "
    # No 'unsafe-inline' and no script host: an inline script runs only when
    # {script_src_extra} names its hash. That is the inline scripts of the page
    # served (inline_script_hashes.py: the shell's and an app window's) and the
    # scripts an app frame's srcdoc fallback runs (apps/frame_script_hashes.py).
    # A document the shell builds in the browser (a srcdoc frame, a blob: page)
    # inherits this policy, so a model-written or MCP App document is served
    # from /sandbox-doc/ under its own header instead.
    # 'wasm-unsafe-eval': the Pierre highlight workers tokenize with the
    # shiki-wasm engine (website/src/pierre/config.ts, PIERRE_REGEX_ENGINE —
    # chosen there because the JS engine has no backtracking ceiling and a
    # pathological grammar match kills the renderer as a cage OOM).
    # WebAssembly.compile/instantiate requires this source expression in the
    # executing context's script-src, and a same-origin worker takes its CSP
    # from its own script RESPONSE — this header — not from the document that
    # spawned it. Without it the tokenizer worker's WASM instantiation is
    # refused and every diff surface dies on first highlight. It permits ONLY
    # WebAssembly compilation, never JS eval ('unsafe-eval' stays out).
    "script-src 'self' 'wasm-unsafe-eval'{script_src_extra}; "
    # style-src, font-src and connect-src still name some of these hosts; under
    # this script-src no document runs script from any of them.
    # The UI's two brand faces (Space Grotesk, JetBrains Mono) are served from
    # this origin (website/src/assets/fonts/, hashed into /assets/ by Vite), so
    # style-src and font-src name no third-party font host; 'self' covers them.
    "style-src 'self' 'unsafe-inline' https://cdn.tailwindcss.com https://cdn.jsdelivr.net "
    "https://esm.sh; "
    "img-src 'self' data: blob: https:; "
    "font-src 'self' data: https://esm.sh; "
    # Loopback http(s) origins ({connect_src_extra}) mirror the frame-src note
    # below: WebPreviewPanel does not merely FRAME the local dev server, it also
    # polls it with a no-cors `fetch` liveness probe (a cross-origin iframe
    # cannot report that its server died). Framing without connecting made that
    # probe throw on every tick, so two strikes flipped a perfectly healthy
    # preview to "server stopped responding" and unmounted the iframe. The
    # probe is no-cors, so no response data is ever readable — this admits the
    # reachability check only, and to the same origins frame-src already allows.
    "connect-src 'self' ws://localhost:* ws://127.0.0.1:* "
    "https://esm.sh{connect_src_extra}; "
    "media-src 'self' blob:; "
    "worker-src 'self' blob:; "
    # https://*.cloudfront.net: live preview iframes for deployed webapp
    # artifacts (WebAppArtifactCard / WebAppThumb). The artifact-deploy
    # contract only ever produces `<dist-id>.cloudfront.net` URLs; the FE
    # additionally gates on that exact host shape (framablePreviewUrl) so a
    # crafted webapp_metadata URL on any other host is never framed.
    # http://127.0.0.1:* / http://localhost:*: the Web Preview panel
    # (WebPreviewPanel) frames a local dev/static server. Always admitted so
    # the feature works in the packaged dashboard, not only in instances mode.
    # The panel isolates the preview host from the dashboard host
    # (isolatePreviewHost) so host-scoped dashboard cookies are never sent to
    # the framed server. The *.localhost tunnel wildcard stays instances-gated.
    # Also appended: the exact https origins enabled, trusted apps declare in
    # ui.frameSources (apps/frame_sources.py), for iframes their pages draw.
    "frame-src 'self' blob: https://*.cloudfront.net{frame_src_extra}; "
    # form-action does not fall back to default-src, so without it an injected
    # <form> could post to any host. Every dashboard form posts to its own origin.
    "object-src 'none'; base-uri 'self'; form-action 'self'; "
    "frame-ancestors {frame_ancestors}"
)

# Loopback preview origins — always framable AND connectable (see the
# frame-src / connect-src notes above). Aligned with the URLs
# WebPreviewPanel.normalizeUrl accepts: http+https on every loopback host, so a
# preview never renders blank due to a CSP-blocked frame, nor gets declared
# unreachable due to a CSP-blocked liveness probe.
#
# IPv6 loopback ([::1]) is deliberately OMITTED. A CSP host-source that pairs a
# bracketed IPv6 literal with a wildcard port — `http://[::1]:*` — is invalid
# per the CSP grammar, so Chromium drops that ENTIRE source and logs
# "contains an invalid source: 'http://[::1]:*'". Because the source was being
# dropped anyway, `[::1]:*` never actually admitted anything; removing it is
# behaviour-preserving for IPv4 loopback (127.0.0.1 / localhost / 0.0.0.0, whose
# non-bracketed literals accept a wildcard port) and only silences the console
# error the pet page surfaced. There is no wildcard-port form Chromium accepts
# for a bracketed IPv6 host, so IPv6 loopback preview cannot be expressed here
# without pinning a specific port — which the arbitrary-port preview use case
# rules out.
# The client mirrors this set in `isEmbeddableLoopbackOrigin`
# (website/src/lib/tunnelOrigin.ts) to decide, before mounting a remote-crew
# pane, whether the dashboard's own origin can embed it. Edit the two in step:
# admitting a new frame-src origin here (e.g. [::1] or https *.localhost) while
# the client stays unchanged leaves the pane silently refused on an origin the
# server now allows.
_LOOPBACK_FRAME_SRC = (
    " http://127.0.0.1:* http://localhost:* http://0.0.0.0:*"
    " https://127.0.0.1:* https://localhost:* https://0.0.0.0:*"
)
# Additional tunnel wildcard, only when the instances feature is enabled.
# Mirrored client-side in isEmbeddableLoopbackOrigin (see above).
_INSTANCES_FRAME_SRC_EXTRA = " http://*.localhost:*"


# Permissions-Policy header. Chrome 143+ changed the default policy so
# that clipboard-write is DENIED unless explicitly allowlisted, even in
# secure contexts like http://localhost (crbug.com/414348233). Without
# this header, ``navigator.clipboard.writeText`` fails with a permissions
# policy violation, breaking the "Copy link" button on published
# artifacts. Grant same-origin only; cross-origin remains denied.
_PERMISSIONS_POLICY = "clipboard-write=(self), clipboard-read=(self)"


# /vendor/* is fetched by sandboxed widget/artifact iframes, which are
# null-origin (srcdoc/blob) documents and therefore NON-secure contexts. On the
# default deployment the gateway is plain http on loopback — a "more-private
# address space" under Chrome's Private Network Access policy — which blocks
# the iframe's <script src> for the Tailwind runtime unless the load goes
# through CORS with server approval: the tag carries
# crossorigin="anonymous" (widgetSrcdoc.ts) and this response carries
# Access-Control-Allow-Origin. Verified against real Chromium: with the
# header the runtime loads; without it the load hard-fails (crossorigin
# makes the header MANDATORY, not additive), the runtime never arrives,
# Tailwind-classed widgets render unstyled, and the widget loading overlay
# sits on its hang backstop (blank box). `*` leaks nothing:
# /vendor/ holds only public, non-secret static JS (already auth-exempt via
# token_auth._BYPASS_PREFIXES) and the response carries no credentials or
# user data.
_VENDOR_PATH_PREFIX = "/vendor/"


_VENDOR_CORS_HEADER_VALUE = "*"


_PNA_REQUEST_HEADER = "Access-Control-Request-Private-Network"


_PNA_RESPONSE_HEADER = "Access-Control-Allow-Private-Network"


# Two hours — Chrome caps preflight cache entries at 7200s, so a larger value
# documents a guarantee the browser does not honour. The vendor files are
# stable, unversioned assets; caching the approval avoids a preflight per
# widget for the cap's duration.
_VENDOR_PREFLIGHT_MAX_AGE_SECS = 7200


# Content-hashed build output (Vite emits ``/assets/<name>-<hash>.<ext>``;
# the URL changes whenever the content changes) is safe to cache forever.
# Everything else — index.html, the SPA shell, /api — keeps the no-store
# policy so upgrades are picked up immediately. Without this exemption the
# ~6MB entry bundle is re-downloaded on every page load, and a reload right
# after a gateway restart bets the whole page on that transfer succeeding
# while the gateway is at cold-start peak (the "black screen until hard
# refresh" failure mode). Deliberately excludes /vendor, /fonts and
# /sprites: those use stable, un-hashed filenames.
_IMMUTABLE_PATH_PREFIXES = ("/assets/",)


_IMMUTABLE_CACHE_CONTROL = "public, max-age=31536000, immutable"


_NO_STORE_CACHE_CONTROL = "no-store, no-cache, must-revalidate, max-age=0"


# Worker scripts are the one hashed asset whose runtime behaviour is governed
# by its OWN response header rather than the document's: a same-origin worker
# takes its CSP from the header on its script RESPONSE, not from the page that
# spawned it (see _BASE_CSP's script-src 'wasm-unsafe-eval' note). Vite content-
# hashes a chunk by its CONTENT only, so a build that changes just a header — a
# CSP directive, or a cache policy — keeps the identical hashed filename. Under
# ``immutable`` a browser that cached the worker never re-fetches it, so it
# replays the stale header for up to a year and runs on a header that differs
# from the one the running build serves (WASM refused, every diff/highlight
# surface dead until a hard refresh). A plain JS/CSS chunk is unaffected: it
# runs under the DOCUMENT's CSP, and the shell that carries it is served
# no-store, so the fresh policy always wins; a worker has no fresher copy to
# override it.
#
# Workers therefore use a SHORT-LIVED cacheable policy, not ``immutable`` and
# not ``no-store``. A 60-second ``max-age`` lets the browser serve the worker
# from cache for a minute (covering a burst of loads and a brief gateway
# restart with no round-trip), then re-fetch it — so a header-only change
# reaches the worker within a minute instead of a year, bounding the stale-CSP
# window to a minute of degraded highlight. ``no-store`` is wrong here: it would
# evict the bytes and make the worker unloadable the moment the gateway is
# unreachable, the very window ``immutable`` protects the entry bundle through.
# ``stale-if-error`` is added as a best-effort grant to a caching tunnel/proxy
# in front of the gateway; no mainstream browser honours it, so for a plain
# browser the gateway-down coverage is the ``max-age`` window alone.
#
# A worker chunk is identified by the ``worker`` substring in its filename
# (``diffWorker-``, ``hljsWorker-``, ``subset-worker.chunk-``,
# ``worker-portable-``), matched case-insensitively. That the build emits every
# worker chunk with this substring is asserted against the built dist by
# test_every_built_worker_chunk_carries_the_marker so a worker named without it
# fails the build rather than silently regaining ``immutable``.
_WORKER_ASSET_MARKER = "worker"


# A short fresh lifetime, not ``no-cache``/``must-revalidate``: the browser
# serves the worker from cache for 60s (covering a burst of loads and a brief
# gateway restart without a round-trip), then revalidates and picks up a
# header-only build within a minute. 60s bounds how long a browser can run a
# stale worker CSP after an upgrade — a minute of degraded highlight, not a
# year. ``stale-if-error`` is an intermediary (CDN/proxy) hint that no
# mainstream browser honours; it is kept as a best-effort grant for a caching
# tunnel in front of the gateway and does nothing in a plain browser, so the
# gateway-down guarantee for the browser is the ``max-age`` window alone.
_WORKER_CACHE_CONTROL = "public, max-age=60, stale-if-error=86400"
