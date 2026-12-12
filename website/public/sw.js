// Minimal service worker for PWA installability.
// Network-first for the SPA shell; boot-critical modules (hashed /assets and the
// /vendor import-map stubs) go to the network with a bounded 5xx retry;
// everything else goes straight to network.
//
// Cache contains ONLY the shell (/ and /index.html). No other responses are
// cached — hashed assets rely on HTTP immutable caching, and app/API routes
// must never be served from SW storage.

// CACHE_VERSION: a stable identifier per build. In production this file is
// post-processed by the swVersionPlugin (vite.config.ts) which replaces the
// placeholder below with version+git-SHA. In dev (un-processed) the cache
// name keeps the literal placeholder — still a valid, stable cache name,
// just without per-deploy busting.
const CACHE_VERSION = '%%SW_BUILD_HASH%%'
const CACHE = 'kirocrew-shell-' + CACHE_VERSION
const SHELL = ['/', '/index.html']

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)))
  self.skipWaiting()
})

self.addEventListener('activate', e => {
  // Purge every cache except the current shell cache
  e.waitUntil(
    caches.keys().then(keys => Promise.all(
      keys.filter(k => k !== CACHE).map(k => caches.delete(k))
    ))
  )
  self.clients.claim()
})

// ── Boot-critical module retry ──────────────────────────────────────
// Nothing is cached here — the immutable HTTP cache owns hashed assets, and the
// /vendor stubs have stable filenames. What this adds is a bounded retry, because
// one 502 on a module a document imports is not a degraded page, it is a dead
// one.
//
// A page load asks for the entire module graph at once, and the hop in front of
// the gateway has a lower real concurrency ceiling than it advertises:
// `tailscale serve` announces 250 concurrent HTTP/2 streams and starts answering
// 502 past roughly 140. Measured against a Windows gateway on one connection —
// 120 streams: 120 OK; 200 streams: 140 OK + 60x502; 247 streams: 143 OK +
// 104x502. The 502s land on module scripts, so the shell paints its dark skeleton
// and the app never boots. On a phone that reads as a black screen that no reload
// clears, because the navigation keeps being served from the shell cache above
// while the modules keep failing.
//
// The failure is capacity-shaped, so the backoff is JITTERED — retrying a whole
// failed wave on one tick just rebuilds the burst that caused it. Only 5xx and
// network errors are retried: a 404 means the asset is genuinely gone (a stale
// shell pointing at a pruned build) and must surface at once instead of costing
// three round trips. Safe to re-issue `request` without cloning because the fetch
// handler already returned for every non-GET, and a GET carries no body to
// consume.
const ASSET_RETRIES = 2
const ASSET_RETRY_BASE_MS = 150

async function fetchAssetWithRetry(request) {
  let lastResponse = null
  for (let attempt = 0; attempt <= ASSET_RETRIES; attempt++) {
    if (attempt > 0) {
      const spread = ASSET_RETRY_BASE_MS * attempt + Math.random() * ASSET_RETRY_BASE_MS
      await new Promise(resolve => setTimeout(resolve, spread))
    }
    try {
      const resp = await fetch(request)
      if (resp.status < 500) return resp
      lastResponse = resp
    } catch {
      // Deliberately keeps any 5xx already captured. Clearing it here would let a
      // later throw downgrade a real status into the synthetic network error the
      // return below exists to avoid, so a 502-then-dropped-connection sequence
      // would misreport the gateway's actual answer. A throw itself carries no
      // status worth recording.
    }
  }
  // Out of attempts. Hand back the last real response when there was one, so the
  // browser reports the true status rather than a synthetic network failure.
  return lastResponse || Response.error()
}

// ── Web Push ────────────────────────────────────────────────────────────────
// Chromium and Firefox deliver the push payload to this classic `push` handler.
// (Safari/iOS 18.4+ renders the same Declarative Web Push JSON natively and does
// not fire this event — the one payload shape covers both worlds.) The only
// sender is _web_push_payload, which always emits `{ web_push: 8030,
// notification: {...} }`, so we read exactly that shape.
// A window client is the full dashboard unless its path says otherwise. A
// standalone app-window document (/app-windows/<app>/<name>.html) is a separate
// application on the same origin. A popout (/popout/...) or embed (/embed/...)
// window runs the dashboard's socket but mounts only its own frame, with no
// notification banner. None of them shows a general note or hosts the
// dashboard's routes, so none stands in for a dashboard tab: it is never asked
// to swallow a push and never takes a notification click.
const NON_DASHBOARD_PREFIXES = ['/app-windows/', '/popout/', '/embed/']

function isDashboardClient(client) {
  try {
    const pathname = new URL(client.url).pathname
    return !NON_DASHBOARD_PREFIXES.some(prefix => pathname.startsWith(prefix))
  } catch {
    return false
  }
}

// How long a push waits for a dashboard tab to say it is connected. Ordinary
// pushes ask visible tabs; re-alerting pushes ask hidden tabs too. Short: the
// answer is a synchronous store read in the page, and an unanswered probe keeps
// the banner or re-alert, so a slow or frozen tab costs at most a duplicate.
const PUSH_PROBE_TIMEOUT_MS = 500

// Ask one dashboard tab whether its live connection is up. A worker's memory does
// not survive termination and a push often wakes a fresh one, so it asks at push
// time instead of remembering. Resolves true only on an explicit
// `{ connected: true }` reply (the page side is lib/swConnectedProbe.ts).
function askConnected(client) {
  return new Promise(resolve => {
    let done = false
    const finish = value => {
      if (done) return
      done = true
      resolve(value)
    }
    setTimeout(() => finish(false), PUSH_PROBE_TIMEOUT_MS)
    try {
      const channel = new MessageChannel()
      channel.port1.onmessage = ev => finish(!!(ev.data && ev.data.connected === true))
      client.postMessage({ type: 'kc-push-probe' }, [channel.port2])
    } catch {
      finish(false)
    }
  })
}

self.addEventListener('push', e => {
  if (!e.data) return
  let payload
  try {
    payload = e.data.json()
  } catch {
    return
  }
  const n = payload && payload.notification
  if (!n || !n.title) return
  // Suppress the OS banner only when a visible dashboard tab on this device says
  // its live connection is up: that tab gets the same note over the WebSocket
  // and shows it in-app, so a banner too would double-notify. Visibility alone
  // is not enough: a tab whose /api/ws was refused (its sign-in expired) is
  // still visible but receives nothing, so it must not swallow the push. Every
  // other outcome (no visible dashboard, no answer, a timeout, an older page
  // without the listener) shows the banner. Only dashboard documents are asked:
  // a standalone app window does not render general notes.
  e.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(clients => {
      // A keyed note asks to alert again (`renotify`), because its banner reuses
      // the tag of the earlier notes under its key and a platform otherwise swaps
      // a banner still on screen without a sound. Keep that re-alert whenever this
      // worker shows the banner: a hidden tab cannot be trusted to play a sound,
      // while a visible connected dashboard suppresses the banner below.
      const visible = clients.filter(isDashboardClient).filter(c => c.visibilityState === 'visible')
      return Promise.all(visible.map(askConnected)).then(answers => ({
        handled: answers.some(connected => connected),
        renotify: n.renotify === true,
      }))
    }).then(({ handled, renotify }) => {
      if (handled) return
      // A hidden tab may already have shown this note (useNativeNotification).
      // n.tag is the gateway's native_notification_tag, the same value that
      // tab used, so this banner replaces it rather than adding a second one.
      const options = {
        body: n.body || '',
        tag: n.tag || 'kirocrew-notif',
        data: n.data || { url: n.navigate || '/' },
        icon: '/icon-192.png',
        badge: '/icon-192.png',
      }
      if (renotify) options.renotify = true
      // A note its producer marked no_sound arrives with `silent`: its banner
      // shows without a sound.
      if (n.silent === true) options.silent = true
      return self.registration.showNotification(n.title, options)
    })
  )
})

// Bring the notification's deep link forward without replacing an open page.
// An open tab can hold unsaved work (a settings draft lives only in React state),
// and WindowClient.navigate() reloads the document with no page-side guard, so a
// tab is only reused when it already shows the target. A deep link elsewhere
// opens its own window; a plain "/" click just focuses an open tab.
//
// A note about a session carries its `slot` in `data`. A session has no URL to
// match against an open tab (the dashboard switches sessions in its own state),
// so such a click focuses a dashboard tab and posts it a `kc-notification-click`
// message (lib/notificationClick.ts), and the page switches to that session
// without reloading. With no dashboard tab open, the click opens the session's
// own address.
self.addEventListener('notificationclick', e => {
  e.notification.close()
  const data = e.notification.data || {}
  const slot = typeof data.slot === 'string' && data.slot ? data.slot : ''
  // A note with no deep link of its own is stamped "/", which names no session.
  const link = data.url || data.navigate || ''
  const target = link && link !== '/' ? link : slot ? '/chat?sid=' + encodeURIComponent(slot) : '/'
  const targetHref = new URL(target, self.location.origin).href
  e.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(clients => {
      const focusable = clients.filter(c => 'focus' in c && isDashboardClient(c))
      if (slot && focusable.length) {
        // matchAll lists the most recently focused tab first; prefer one the
        // user can see, so the click does not pull a background tab forward.
        const tab = focusable.find(c => c.visibilityState === 'visible') || focusable[0]
        try {
          tab.postMessage({ type: 'kc-notification-click', slot, url: link })
        } catch {
          // A tab that cannot take the message still comes forward below.
        }
        return tab.focus()
      }
      const onTarget = focusable.find(c => c.url === targetHref)
      if (onTarget) return onTarget.focus()
      if (target === '/' && focusable.length) return focusable[0].focus()
      if (self.clients.openWindow) return self.clients.openWindow(target)
      if (focusable.length) return focusable[0].focus()
    })
  )
})

self.addEventListener('fetch', e => {
  if (e.request.method !== 'GET') return
  const url = new URL(e.request.url)

  // ── Skip rules (let the browser handle these natively) ──────────────
  // Cross-origin (CDN scripts, analytics, RUM)
  if (url.origin !== self.location.origin) return
  // A URL carrying a `token` query parameter is a sign-in link (the owner's
  // `kirocrew token` link, `/?token=...`). Only the gateway's auth middleware can
  // honour it: it exchanges the link token for a session cookie and redirects. If
  // the worker answers instead, the exchange never happens — the cached shell
  // boots with no session, /api/status answers 403 and the page reads "Session
  // expired". That is exactly what a phone did when the network-first fetch below
  // failed and fell back to the cached shell. So the worker never answers such a
  // request (navigation or otherwise) and, being skipped here, never caches its
  // response either. Placed before every other rule so no later prefix can
  // re-claim it. The name is checked by presence, not value: an empty or stale
  // token is still the gateway's to judge.
  if (url.searchParams.has('token')) return
  // Core API
  if (url.pathname.startsWith('/api')) return
  // The Crew API and the OpenAI-compatible API: data routes like /api, which the
  // gateway never answers with the shell.
  if (url.pathname.startsWith('/v1/')) return
  // Single-use sandboxed documents for artifact/widget iframes. Two reasons this
  // must never reach the handler below: the URL carries a one-shot credential the
  // gateway spends on first GET, so any SW-mediated re-fetch resolves to a 404
  // and the frame shows an error page; and an iframe navigation has
  // mode === 'navigate', so the offline fallback would serve the SPA shell
  // (/index.html) INTO the widget frame instead of the document.
  if (url.pathname.startsWith('/sandbox-doc/')) return
  // A relayed remote pane and its documents. Each response carries its own
  // opaque CSP sandbox; the cached hub shell served as a navigation fallback
  // would carry none and run on the hub's own origin under a pane URL.
  if (url.pathname.startsWith('/instance-pane/') || url.pathname.startsWith('/instance-doc/')) return
  // Standalone app-window documents. These are full top-level applications,
  // not SPA routes: serving the cached dashboard shell into a frameless overlay
  // can create an always-on-top, full-display dashboard with no close controls.
  // Leave navigation and failures to the browser. Electron app-window hosts
  // already fail closed on 4xx/5xx and transport errors.
  if (url.pathname.startsWith('/app-windows/')) return
  // A guide link opened as an address. The gateway starts its guide only for a
  // navigation the browser marks as the person's own (`Sec-Fetch-User: ?1`),
  // and a worker's re-fetch carries no such mark, so the browser fetches it.
  if (url.pathname.startsWith('/go/')) return
  // App backends (e.g. /apps/dev-fleet/api/*)
  if (url.pathname.startsWith('/apps/')) return
  // Vite content-hashed assets — the immutable HTTP cache still owns them, so
  // nothing is cached here. They are routed through the SW only so a 5xx can be
  // retried; see fetchAssetWithRetry for why one 502 here is a black screen.
  if (url.pathname.startsWith('/assets/')) {
    e.respondWith(fetchAssetWithRetry(e.request))
    return
  }
  // Vendor module stubs get the SAME retry as hashed assets, and for the same
  // reason. `index.html` carries an import map pointing bare specifiers at
  // /vendor/*.mjs (react, react-dom, react-dom/client, react/jsx-runtime, the app
  // SDK, its ui entry, lucide-react), each a 0.2-1.0 KB stub. Any document that
  // imports one cannot boot without it, so a single 502 there is the same dead
  // page this retry exists to prevent. The dashboard SPA itself is not the
  // exposed surface — it has no /vendor/ modulepreload and bundles React into
  // /assets/vendor-react-*.js — but the standalone app-window documents are, and
  // they are same-origin so this worker controls them. Nothing is cached here
  // either. (A sandboxed widget iframe has an opaque origin and is not
  // SW-controlled at all, so it is unaffected either way.)
  if (url.pathname.startsWith('/vendor/')) {
    e.respondWith(fetchAssetWithRetry(e.request))
    return
  }
  // Fonts and sprites are skipped deliberately, not by omission: a font or icon
  // sprite that fails degrades the page's looks, it does not stop it booting, so
  // it does not earn retry attempts.
  if (url.pathname.startsWith('/fonts/')) return
  if (url.pathname.startsWith('/sprites/')) return
  // Backend-served brand assets: the sidebar logo + favicon (/logo.png) and the
  // legacy /static/ tree. These are NOT in the shell cache, so the network-first
  // fallback below would resolve them to Response.error() on any transient fetch
  // failure (e.g. a gateway restart/redeploy while a tab is open) and strand them
  // as a broken image until the tab reloads. Let the browser fetch them natively.
  if (url.pathname === '/logo.png') return
  if (url.pathname.startsWith('/static/')) return
  // The AudioContext worklet module for dictation / streaming STT, fetched by
  // `audioWorklet.addModule('/pcm-worklet.js')` when a voice session mounts (a new
  // chat, meetings transcription). It gets the SAME retry as hashed assets and
  // /vendor/ stubs, and for the same reason: `addModule` is called ONCE with no
  // retry of its own, and a voice session cannot start without this module, so a
  // single transient 5xx there is a boot-critical failure fetchAssetWithRetry
  // exists to prevent — the same proxy-capacity 5xx (the tailscale case above)
  // that dead-pages /assets/ and /vendor/. Without this branch the path was not
  // skipped: it fell through to the network-first shell handler below, which
  // already intercepted it but fetched it ONCE with no retry, so a transient 5xx
  // rejected the one-shot addModule. Routing it through fetchAssetWithRetry adds
  // the retry (two extra tries with jitter) without changing anything else; the
  // response is still never cached.
  if (url.pathname === '/pcm-worklet.js') {
    e.respondWith(fetchAssetWithRetry(e.request))
    return
  }

  // ── Shell navigation: network-first, fall back to cached shell ──────
  const networkFirstShell = () => (
    fetch(e.request).then(resp => {
      // Refresh the cached shell on every successful navigation TO THE SHELL.
      // The shell cache was previously written only at install time, so the
      // offline fallback could serve a shell from an arbitrarily old deploy: with
      // a stable CACHE_VERSION across redeploys, one flaky navigation (a phone
      // waking on a tunnel) silently booted a days-old bundle whose hashed assets
      // still lived in the HTTP cache — a complete time capsule that fresh
      // deploys never invalidated.
      //
      // The path check is load-bearing, not defensive. `mode === 'navigate'` is
      // true for EVERY top-level document, including the standalone app-window
      // documents this dashboard opens, so keying on the mode alone stored one of
      // those under `/` and `/index.html` — after which an offline dashboard
      // navigation booted an app window instead of the SPA.
      const url = new URL(e.request.url)
      const isShellPath = url.pathname === '/' || url.pathname === '/index.html'
      if (e.request.mode === 'navigate' && resp.ok && isShellPath) {
        const copy = resp.clone()
        e.waitUntil(caches.open(CACHE).then(c => Promise.all([
          c.put('/', copy.clone()), c.put('/index.html', copy),
        ])).catch(() => {}))
      }
      // The Kiro relay answers a navigation to a Crew whose host is gone with an
      // error body (JSON) and its typed reason header. Rendered as is, the window
      // shows that body with no way back; the cached shell boots the SPA, whose
      // offline view retries until the host returns.
      if (e.request.mode === 'navigate' && !resp.ok && resp.headers && resp.headers.get('x-kiro-relay-error')) {
        return caches.match('/index.html').then(r => r || resp)
      }
      return resp
    }).catch(() => {
      // Network failed — serve cached shell for navigation requests so
      // the SPA can boot and show an offline/reconnecting state.
      // For non-navigation requests (sub-resources), return a proper
      // network error rather than undefined (which is an illegal
      // respondWith argument that crashes the request).
      if (e.request.mode === 'navigate') {
        return caches.match('/index.html').then(r => r || Response.error())
      }
      return caches.match(e.request).then(r => r || Response.error())
    })
  )
  // The installed app's share target opens `/share?title=&text=&url=`, and the
  // page reads that query itself (ShareTargetRedirect). A long share makes a
  // request line the gateway refuses with a bare 400 page, so the worker answers
  // this one navigation from the cached shell with no network hop. The exact
  // path is the whole rule; with no shell cached it is network-first like any page.
  if (url.pathname === '/share' && e.request.mode === 'navigate') {
    e.respondWith(caches.match('/index.html').then(shell => shell || networkFirstShell()))
  } else {
    e.respondWith(networkFirstShell())
  }
})
