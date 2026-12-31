"use strict";

const { EventEmitter } = require("node:events");
const http = require("node:http");

/**
 * How the main process sends a borrowed session cookie (gateway-session-token.js).
 *
 * The gateway pins a session to the loopback address it signed in from, and
 * `localhost` names two. The window can reach the gateway over `::1` where Node's
 * lookup answers `127.0.0.1`, and the gateway then refuses the cookie with a 403 ("IP
 * mismatch"). Electron's own network stack resolves the name as the window does, so a
 * request that carries the cookie goes over it. A link token is not pinned before its
 * first use and stays on Node's stack.
 */

/** Electron's fetch over the window's network stack, or null outside Electron. */
function sessionFetch(net) {
  return net && typeof net.fetch === "function" ? (url, init) => net.fetch(url, init) : null;
}

/** `require("electron")` is a path string in a plain Node process, so this is null there. */
function electronFetch() {
  return sessionFetch(require("electron").net);
}

/**
 * `http.request(url, options, onResponse)` for a gateway request: over the window's
 * network stack when *options* carry a `Cookie` header, over Node's otherwise.
 *
 * Callers use `on("error")`, `on("timeout")`, `destroy()` and `end()` of the request and
 * `statusCode`, `resume()`, `on("data"|"end"|"error")` of the response. On the window's
 * stack the body is read before *onResponse* runs, so a body that is cut off is an
 * `error` of the request, and `timeout` covers the whole answer.
 */
function requestGateway(url, options, onResponse, cookieFetch = electronFetch()) {
  const { method = "GET", headers = {}, timeout = 0 } = options;
  if (!headers.Cookie || !cookieFetch) return http.request(url, options, onResponse);
  const req = new EventEmitter();
  const abort = new AbortController();
  req.destroy = () => abort.abort();
  req.end = async () => {
    const timer = timeout ? setTimeout(() => req.emit("timeout"), timeout) : null;
    try {
      const answer = await cookieFetch(url, { method, headers, redirect: "manual", signal: abort.signal });
      const body = await answer.text();
      const res = new EventEmitter();
      res.statusCode = answer.status;
      res.resume = () => {};
      onResponse(res);
      res.emit("data", body);
      res.emit("end");
    } catch (error) {
      req.emit("error", error);
    } finally {
      clearTimeout(timer);
    }
  };
  return req;
}

module.exports = { requestGateway, sessionFetch };
