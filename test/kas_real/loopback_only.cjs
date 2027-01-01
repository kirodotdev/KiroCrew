// Loaded with `node --require` into the real KAS engine for a test run (and, through
// NODE_OPTIONS, into any Node process it starts). It refuses every network attempt
// that is not loopback BEFORE a packet leaves: a TCP or TLS connect, a name lookup,
// a UDP send. Each refusal is appended as one JSON line to the file named by
// KAS_E2E_NET_LOG, and the test fails when that file holds one. Each process also
// writes a `loaded` line as the guard starts, and the test requires one: a guard that
// never loaded, or could not write its log, cannot read as "nothing left loopback".
//
// This is the run's own block on a host where no network namespace can be made.
// The CI job adds an OS rule on top (see the kas-real-engine job in ci.yml).
"use strict";

const fs = require("node:fs");
const net = require("node:net");
const dns = require("node:dns");
const dgram = require("node:dgram");

const LOG = process.env.KAS_E2E_NET_LOG || "";
const LOOPBACK = new Set(["127.0.0.1", "localhost", "::1", "::ffff:127.0.0.1"]);

function isLoopback(host) {
  if (host === undefined || host === null || host === "") return true; // Node's default is localhost
  const bare = String(host).replace(/^\[|\]$/g, "").toLowerCase();
  return LOOPBACK.has(bare) || /^127(\.\d{1,3}){3}$/.test(bare);
}

function note(kind, host, port) {
  const line = JSON.stringify({ kind, host: String(host), port: port ?? null, pid: process.pid });
  if (LOG) {
    try {
      fs.appendFileSync(LOG, line + "\n");
    } catch (_err) {
      // The refusal still happens; without this process's `loaded` line the run fails.
    }
  }
}

note("loaded", "", null);

function refusal(host) {
  const err = new Error(`kas-e2e: network outside loopback refused (${host})`);
  err.code = "ECONNREFUSED";
  return err;
}

function target(args) {
  let first = args[0];
  if (Array.isArray(first)) first = first[0]; // Node's own pre-normalized form
  if (first && typeof first === "object") {
    if (first.path) return { path: true };
    return { host: first.host, port: first.port };
  }
  if (typeof first === "string" && Number.isNaN(Number(first))) return { path: true };
  return { host: typeof args[1] === "string" ? args[1] : undefined, port: first };
}

const realConnect = net.Socket.prototype.connect;
net.Socket.prototype.connect = function guardedConnect(...args) {
  const where = target(args);
  if (!where.path && !isLoopback(where.host)) {
    note("tcp", where.host, where.port);
    const err = refusal(where.host);
    process.nextTick(() => this.destroy(err));
    return this;
  }
  return realConnect.apply(this, args);
};

const realLookup = dns.lookup;
dns.lookup = function guardedLookup(hostname, options, callback) {
  const cb = typeof options === "function" ? options : callback;
  if (!isLoopback(hostname)) {
    note("dns", hostname, null);
    process.nextTick(() => cb(refusal(hostname)));
    return {};
  }
  return realLookup.apply(this, arguments);
};

const realPromiseLookup = dns.promises.lookup;
dns.promises.lookup = function guardedPromiseLookup(hostname, ...rest) {
  if (!isLoopback(hostname)) {
    note("dns", hostname, null);
    return Promise.reject(refusal(hostname));
  }
  return realPromiseLookup.call(this, hostname, ...rest);
};

for (const name of ["resolve", "resolve4", "resolve6", "resolveAny"]) {
  for (const holder of [dns, dns.promises, dns.Resolver.prototype, dns.promises.Resolver.prototype]) {
    if (typeof holder[name] !== "function") continue;
    holder[name] = function guardedResolve(hostname) {
      note("dns", hostname, null);
      const err = refusal(hostname);
      const cb = arguments[arguments.length - 1];
      if (typeof cb === "function") return process.nextTick(() => cb(err));
      return Promise.reject(err);
    };
  }
}

const realUdpConnect = dgram.Socket.prototype.connect;
dgram.Socket.prototype.connect = function guardedUdpConnect(port, address, callback) {
  if (typeof address === "string" && !isLoopback(address)) {
    note("udp", address, port);
    const err = refusal(address);
    const cb = typeof address === "function" ? address : callback;
    if (typeof cb === "function") process.nextTick(() => cb(err));
    return;
  }
  return realUdpConnect.apply(this, arguments);
};

const realSend = dgram.Socket.prototype.send;
dgram.Socket.prototype.send = function guardedSend(...args) {
  const host = args.find((value, index) => index > 0 && typeof value === "string");
  if (!isLoopback(host)) {
    note("udp", host, null);
    const cb = args[args.length - 1];
    if (typeof cb === "function") process.nextTick(() => cb(refusal(host)));
    return;
  }
  return realSend.apply(this, args);
};
