"use strict";

/**
 * The gateway's owner-only unix socket, for the requests that carry the internal
 * secret and name no session.
 *
 * On the socket the kernel names this process to the gateway. Over TCP the gateway
 * has to read this process's descriptors, which Linux refuses when the desktop login
 * gave the app a capability the gateway was started without; it then answers 403.
 */

const http = require("http");
const fs = require("fs");
const path = require("path");
const { dialTarget } = require("./local-token");

// A socket file a dead gateway left behind: nothing was sent, so TCP is safe to try.
const STALE = new Set(["ECONNREFUSED", "ENOENT"]);

// Only a missing secret gets this code on the socket of a current gateway.
const OLD_GATEWAY_CODE = "internal_secret_required";

function refusedByOldGateway(status, body) {
  if (status !== 403) return false;
  try { return JSON.parse(body).code === OLD_GATEWAY_CODE; } catch { return false; }
}

function isStaleSocket(error) {
  return Boolean(error) && STALE.has(error.code);
}

/** The socket of the gateway `backendUrl` dials, or "" to use TCP. */
function gatewaySocketPath({ backendUrl, home, fsMod = fs, pathMod = path, platform = process.platform }) {
  const target = dialTarget(backendUrl);
  if (platform !== "linux" || !target || !home) return "";
  const file = pathMod.join(home, `dashboard-${target.port}.sock`);
  try { return fsMod.statSync(file).isSocket() ? file : ""; } catch { return ""; }
}

/**
 * A `fetch` for one JSON request to the gateway: over its socket when it has one,
 * else, or when nothing answers on the socket, `fetchFn`. An older gateway takes a
 * terminal grant on TCP only and refuses it on the socket with `OLD_GATEWAY_CODE`,
 * having done nothing: that one answer is asked again over `fetchFn`, once. The answer
 * has `status` and `json()` only.
 */
function gatewayFetch(url, init, { home, fetchFn = fetch, httpMod = http, ...deps }) {
  const socketPath = gatewaySocketPath({ backendUrl: url, home, ...deps });
  if (!socketPath) return fetchFn(url, init);
  const u = new URL(url);
  return new Promise((resolve, reject) => {
    const req = httpMod.request({
      socketPath,
      path: u.pathname,
      method: init.method,
      headers: { ...init.headers, Host: u.host, "Content-Length": Buffer.byteLength(init.body) },
      signal: init.signal,
    }, (res) => {
      const chunks = [];
      res.on("data", (chunk) => chunks.push(chunk));
      res.on("error", reject);
      res.on("end", () => {
        const body = Buffer.concat(chunks).toString("utf8");
        if (refusedByOldGateway(res.statusCode, body)) resolve(fetchFn(url, init));
        else resolve({ status: res.statusCode, json: async () => JSON.parse(body) });
      });
    });
    req.on("error", (error) => (isStaleSocket(error) ? resolve(fetchFn(url, init)) : reject(error)));
    req.end(init.body);
  });
}

module.exports = { gatewayFetch, gatewaySocketPath, isStaleSocket };
