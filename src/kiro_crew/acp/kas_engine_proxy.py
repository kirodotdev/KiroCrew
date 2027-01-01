"""Send the Kiro agent engine's own web requests through the computer's HTTP proxy.

The engine connects to a remote MCP server that has only an address with Node's
``fetch``. Node's ``fetch`` reads no proxy variable unless ``NODE_USE_ENV_PROXY=1``, so
where a proxy is the only way out no such server starts in a chat. That variable is not
used here: it reaches every program the agent runs, and it sends a server on this
computer or in the private network to the proxy as well unless ``NO_PROXY`` names it.

When a proxy is configured, the engine starts with a ``--require`` preload
(:data:`_PRELOAD`) that puts a router in front of the dispatcher behind ``fetch``. For each
request, redirects included, it applies the rule the MCP Servers page's check applies
(:mod:`kiro_crew.mcp_remote_route`): direct for plain ``http``, a host on the bypass list,
a local name, or a name with an address that is not public; else a ``CONNECT`` tunnel
through the proxy, with the server's certificate checked end to end. The tunnel is asked for
an address found here; only a name this computer cannot look up is left to the proxy. A
direct request goes to Node's own dispatcher, unchanged.

The choice of proxy is made here, from the environment the engine gets or the Windows or
macOS settings (:func:`kiro_crew.http_proxy.child_proxy`). It reaches the preload in one
variable, :data:`CONFIG_ENV`, which the preload deletes before the engine runs, so what
the engine starts inherits the same environment as without a proxy. With no proxy, a
SOCKS proxy only, or an operator's own ``NODE_USE_ENV_PROXY=1``, no preload is added.

The engine's service client reads the proxy variables itself, and takes a value written
``host:port`` for an ``https`` proxy. So the engine gets such a value with ``http://`` in
front (:func:`kiro_crew.http_proxy.with_proxy_scheme`), and what it starts inherits that.
"""

from __future__ import annotations

import base64
import json
import logging
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote_to_bytes, urlsplit

from kiro_crew.acp.kas_key_preload import preload_dir, with_preload, write_preload
from kiro_crew.http_proxy import child_proxy, proxy_label, with_proxy_scheme
from kiro_crew.mcp_remote_route import LOCAL_HOST_SUFFIXES, LOCAL_LOOKUP_SECS

if TYPE_CHECKING:
    from kiro_crew.acp.harness.base import SpawnContext
    from kiro_crew.agent_sdk.kas_machine import MachineAuth

logger = logging.getLogger(__name__)

__all__ = ["CONFIG_ENV", "PRELOAD_NAME", "apply"]

PRELOAD_NAME = "http-proxy.cjs"
#: The preload's settings, as JSON. Deleted by the preload before the engine runs.
CONFIG_ENV = "KIROCREW_ENGINE_HTTP_PROXY"
_NODE_USE_ENV_PROXY = "NODE_USE_ENV_PROXY"

#: Which addresses are not public, as ``link_unfurl.address_is_not_public`` reads them.
_IS_INNER = """
  const net = require('net');
  // One list for each family: a BlockList tests an IPv4 address against its IPv6 rows too.
  const inner = { ipv4: new net.BlockList(), ipv6: new net.BlockList() };
  for (const [address, bits] of [
    ['0.0.0.0', 8], ['10.0.0.0', 8], ['100.64.0.0', 10], ['127.0.0.0', 8], ['169.254.0.0', 16],
    ['172.16.0.0', 12], ['192.0.0.0', 24], ['192.0.2.0', 24], ['192.168.0.0', 16],
    ['198.18.0.0', 15], ['198.51.100.0', 24], ['203.0.113.0', 24], ['224.0.0.0', 3],
  ]) inner.ipv4.addSubnet(address, bits, 'ipv4');
  for (const [address, bits] of [
    ['::', 3], ['2001::', 23], ['2001:db8::', 32], ['2002::', 16], ['4000::', 2], ['8000::', 1],
  ]) inner.ipv6.addSubnet(address, bits, 'ipv6');
  const mapped = new net.BlockList();  // ::ffff:a.b.c.d, an IPv4 address written as IPv6
  mapped.addSubnet('::ffff:0:0', 96, 'ipv6');
  function isInner(address) {
    address = address.split('%')[0];
    const family = net.isIP(address) === 4 ? 'ipv4' : 'ipv6';
    if (mapped.check(address, family)) return inner.ipv4.check(address, family);
    return inner[family].check(address, family);
  }
"""

_PRELOAD = """'use strict';
// Written by Kiro Crew: this engine's fetch goes through the computer's HTTP proxy, except to
// a host on the bypass list, on this computer or in its private network.
const NAME = '__CONFIG_ENV__';
const text = process.env[NAME];
delete process.env[NAME];
try {
  if (text) install(JSON.parse(text));
} catch {
  process.stderr.write('Kiro Crew: the HTTP proxy could not be set up; connecting directly\\n');
}

function install(config) {
  const dns = require('dns');
  const http = require('http');
  const https = require('https');
  const tls = require('tls');
  const { domainToUnicode } = require('url');
  const KEY = Symbol.for('undici.globalDispatcher.1');
  void globalThis.Headers;  // loads Node's own undici, which sets the dispatcher
  const direct = globalThis[KEY];
  if (!direct || typeof direct.dispatch !== 'function') return;

  const proxyHeaders = config.auth ? { 'Proxy-Authorization': config.auth } : {};
  const CONNECT_MS = 10000;

__IS_INNER__
  const rules = config.bypass.map((rule) => {
    if (!rule.net) return { ...rule, test: new RegExp('^(?:' + rule.host + ')$', 'i') };
    const list = new net.BlockList();
    const type = net.isIP(rule.net[0]) === 4 ? 'ipv4' : 'ipv6';
    list.addSubnet(rule.net[0], rule.net[1], type);
    const kind = type === 'ipv4' ? 4 : 6;
    return { ...rule, test: { test: (host) => net.isIP(host) === kind && list.check(host, type) } };
  });

  function lookup(host) {
    return new Promise((resolve) => {
      const timer = setTimeout(resolve, config.lookupMs, null);
      dns.lookup(host, { all: true }, (error, found) => {
        clearTimeout(timer);
        resolve(error || !found.length ? null : found.map((entry) => entry.address));
      });
    });
  }

  // What to ask the proxy for: public addresses found here, or the name when this computer
  // cannot look it up. null: connect directly.
  async function proxyTargets(url) {
    // Plain http proves nothing about who answers behind the proxy, so it stays direct.
    if (url.protocol !== 'https:') return null;
    let host = url.hostname.replace(/^\\[|\\]$/g, '').toLowerCase();
    // A bypass entry can hold either spelling. An IPv6 address has no second one ('').
    const typed = domainToUnicode(host);
    const port = Number(url.port) || 443;
    if (rules.some((rule) => (rule.port ?? port) === port && (rule.scheme ?? 'https') === 'https'
      && (rule.test.test(host) || (typed && rule.test.test(typed))))) return null;
    host = host.replace(/\\.$/, '');
    if (net.isIP(host)) return isInner(host) ? null : [host];
    const found = await lookup(host);
    if (found) {
      // IPv4 first: many proxies have no way out over IPv6.
      return found.some(isInner) ? null : found.sort((a, b) => net.isIP(a) - net.isIP(b));
    }
    const local = !host.includes('.') || config.localSuffixes.some((suffix) => host.endsWith(suffix));
    return local ? null : [host];
  }

  // One answer per origin for a short time, so a chat's calls do not each wait for a lookup.
  const KEEP_MS = 30000;
  const answers = new Map();
  function decide(url) {
    const { origin } = new URL(url);
    const now = Date.now();
    let kept = answers.get(origin);
    if (!kept || kept.until < now) {
      if (answers.size > 500) answers.clear();
      kept = { until: now + KEEP_MS, answer: proxyTargets(new URL(origin)) };
      answers.set(origin, kept);
    }
    return kept.answer;
  }

  function connect(options, done) {
    const host = options.hostname.replace(/^\\[|\\]$/g, '');
    const shown = net.isIPv6(host) ? '[' + host + ']' : host;
    decide('https://' + shown + ':' + (options.port || 443)).then((targets) => {
      if (!targets) throw new Error('The address of ' + host + ' changed; try again');
      openTunnel(options, targets, host, done);
    }).catch((error) => done(error, null));
  }

  function openTunnel(options, [address, ...others], host, done) {
    const port = options.port || 443;
    const target = (net.isIPv6(address) ? '[' + address + ']' : address) + ':' + port;
    let socket = null;
    let finished = false;
    const finish = (error, result) => {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      if (error) { request.destroy(); if (socket) socket.destroy(); done(error, null); } else done(null, result);
    };
    const timer = setTimeout(() => finish(new Error(
      'The HTTP proxy ' + config.label + ' did not connect in time')), CONNECT_MS);
    const request = (config.tls ? https : http).request({
      host: config.host,
      port: config.port,
      // The proxy's own certificate: Node takes an unset name from the Host header, the target.
      // '' sends no name (an address has none) and the certificate is checked against host.
      servername: net.isIP(config.host) ? '' : config.host,
      method: 'CONNECT', path: target, agent: false, headers: { Host: target, ...proxyHeaders },
    });
    request.once('error', (error) => finish(new Error(
      'Cannot connect to the HTTP proxy ' + config.label + ' (' + (error.code || 'error') + ')')));
    const refused = (response) => {
      if (response.statusCode >= 500 && others.length && !finished) {
        // The proxy cannot reach this address of the server; another may work.
        finished = true;
        clearTimeout(timer);
        request.destroy();
        if (socket) socket.destroy();
        openTunnel(options, others, host, done);
        return;
      }
      finish(new Error(
        'The HTTP proxy ' + config.label + ' answered HTTP ' + response.statusCode));
    };
    request.once('response', refused);
    request.once('connect', (response, tunnel, head) => {
      if (finished) { tunnel.destroy(); return; }
      socket = tunnel;
      if (response.statusCode !== 200) { refused(response); return; }
      if (head.length) tunnel.unshift(head);
      tunnel.setKeepAlive(true, 60000);
      const name = (options.servername || host).replace(/\\.$/, '');
      const inside = tls.connect({
        socket: tunnel, servername: net.isIP(name) ? '' : name, host: name, ALPNProtocols: ['http/1.1'],
      });
      socket = inside;
      inside.once('error', finish);
      inside.once('secureConnect', () => { inside.off('error', finish); finish(null, inside); });
    });
    request.end();
  }

  const tunnel = new direct.constructor({ connect });
  globalThis[KEY] = {
    dispatch(options, handler) {
      decide(String(options.origin)).then((targets) => {
        (targets ? tunnel : direct).dispatch(options, handler);
      }).catch((error) => handler.onError(error));
      return true;
    },
    close: (...args) => Promise.all([tunnel.close(), direct.close(...args)]),
    destroy: (...args) => Promise.all([tunnel.destroy(), direct.destroy(...args)]),
  };
}
""".replace("__CONFIG_ENV__", CONFIG_ENV).replace("__IS_INNER__", _IS_INNER.strip("\n"))


def apply(
    argv: list[str], ctx: SpawnContext, machine: MachineAuth | None = None
) -> tuple[list[str], dict[str, str]]:
    """*argv* with the preload, and the variables to set for it and the engine's own client.

    Without a proxy, *argv* and ``{}``.

    Judged on the environment the launch builds for the child: the gateway's, ``agent.env``,
    then the runtime's own, less the names *machine* drops. Blocking (config, OS proxy
    settings, file IO). A preload that cannot be written is logged and the engine starts
    without it, connecting directly.
    """
    from kiro_crew.acp.agent_env import agent_env_overlay
    from kiro_crew.agent_sdk.kas_machine import drop_engine_env

    agent_env = ctx.agent_env if ctx.agent_env is not None else agent_env_overlay()
    env = {**ctx.environ, **agent_env, **(ctx.extra_env or {})}
    if machine is not None:
        drop_engine_env(env, machine)
    schemes = with_proxy_scheme(env)
    env.update(schemes)
    if env.get(_NODE_USE_ENV_PROXY) == "1":
        return argv, schemes
    chosen = child_proxy(env)
    if chosen is None:
        return argv, schemes
    proxy, bypass = chosen
    try:
        preload = write_preload(preload_dir() / PRELOAD_NAME, _PRELOAD)
    except OSError as exc:
        logger.warning("the engine starts without the HTTP proxy: %s", exc)
        return argv, schemes
    try:
        config = _config(proxy, bypass)
    except ValueError as exc:  # its text can hold a part of the password
        logger.warning(
            "the engine starts without the HTTP proxy: its address cannot be read (%s)",
            type(exc).__name__,
        )
        return argv, schemes
    return with_preload(argv, preload), {**schemes, CONFIG_ENV: json.dumps(config)}


def _config(proxy: str, bypass: list[dict[str, Any]]) -> dict[str, Any]:
    """The preload's settings. ``ValueError`` when *proxy* holds text no request can carry."""
    parts = urlsplit(proxy)
    secure = parts.scheme.lower() == "https"
    auth = ""
    if parts.username or parts.password:
        pair = b":".join(unquote_to_bytes(x or "") for x in (parts.username, parts.password))
        auth = "Basic " + base64.b64encode(pair).decode()
    return {
        "host": parts.hostname,
        "port": parts.port or (443 if secure else 80),
        "tls": secure,
        "auth": auth,
        "label": proxy_label(proxy),
        "bypass": bypass,
        "localSuffixes": LOCAL_HOST_SUFFIXES,
        "lookupMs": int(LOCAL_LOOKUP_SECS * 1000),
    }
