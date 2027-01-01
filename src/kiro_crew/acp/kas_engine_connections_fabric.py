"""Runtime Fabric: Crew's own engine keeps its connections to the model between messages.

A model request of the engine that goes through no proxy names no agent, so it gets Node's
default one, which closes a connection after 5 idle seconds. People read and type for longer
than that, so nearly every message first waits for a new connection. The model service itself
closes an idle one after 390 seconds.

:data:`CONNECTIONS` is the part of the engine's preload
(:mod:`kiro_crew.acp.kas_engine_edits_fabric`) that gives such a request another agent: Node's
default one, except that an idle connection is kept for 240 seconds. Before a message goes over
a connection that was idle for more than 5 seconds, three things are made sure of:

- It was idle for no more than 240 seconds by the wall clock, too. While a computer sleeps the
  clock behind a timer stands still, and the service has closed the connection long before the
  timer is due.
- This computer still has the address the connection was opened from.
- The server answers. The head of the request goes first, with ``Expect: 100-continue``, and
  the message follows when the server has said ``100``, one round trip later. A connection
  whose packets get lost says nothing, so after 2 seconds it is closed as reset, every other
  idle one with it, and the engine sends the request again over a new one, as it does whenever
  a connection breaks. The server never had the message, so it cannot get it twice. Few get
  that far: the system probes a connection after 30 idle seconds, and closes a dead one.

A server that has never said ``100`` may not know the question (an organization's own gateway,
for one). Once it answers something else, or says nothing for the second time, it is not asked
again: its connections are kept for 5 seconds, as Node does.
"""

from __future__ import annotations

__all__ = ["CONNECTIONS"]

CONNECTIONS = """const https = require('node:https');
const os = require('node:os');

// How long Node's default agent keeps an idle connection, and how long a new one may take.
const NODE_MS = 5_000;

// The connections to each model server, by host and port.
const modelServers = new Map();

// The options of a request to `url` that brings no agent of its own.
function keptConnection(url) {
  if (url.protocol !== 'https:') return {};
  if (!modelServers.has(url.host)) modelServers.set(url.host, new KeptConnections());
  return { agent: modelServers.get(url.host) };
}

class KeptConnections extends https.Agent {
  #idleSince = new WeakMap();
  // How many more times the server may leave questions without a 100 before it is not asked again.
  #chances = 2;

  constructor() {
    super({ ...https.globalAgent.options, keepAliveMsecs: 30_000, timeout: 240_000 });
  }

  createConnection(options, opened) {
    return super.createConnection({ ...options, timeout: NODE_MS }, opened);
  }

  keepSocketAlive(socket) {
    this.#idleSince.set(socket, Date.now());
    return super.keepSocketAlive(socket);
  }

  addRequest(request, options) {
    const here = addresses();
    this.#closeIdle((socket) => this.#idleMs(socket) > this.options.timeout
      || (here && !here.has(socket.localAddress)));
    super.addRequest(request, options);
  }

  reuseSocket(socket, request) {
    super.reuseSocket(socket, request);
    const ms = this.#idleMs(socket);
    if (ms < 0 || ms > NODE_MS) this.#askFirst(request);  // below 0: the clock was set back
  }

  #idleMs(socket) { return Date.now() - this.#idleSince.get(socket); }

  #closeIdle(isUnfit) {
    for (const idle of Object.values(this.freeSockets)) {
      for (const socket of idle.splice(0)) {
        if (isUnfit(socket)) socket.destroy();
        else idle.push(socket);
      }
    }
  }

  // Sends the head of `request` and holds its body until the server says 100 Continue.
  #askFirst(request) {
    const chances = this.#chances;
    let held = [];
    for (const name of ['write', 'end']) {
      request[name] = (...given) => { held?.push([name, given]); return true; };
    }
    const dead = () => {
      if (!held) return;
      const error = new Error('no answer on a connection that was idle');
      request.destroy(Object.assign(error, { code: 'ECONNRESET' }));
    };
    request.once('continue', () => {
      this.#chances = Infinity;
      const calls = held;
      held = undefined;
      delete request.write;
      delete request.end;
      for (const [name, given] of calls) request[name](...given);
    });
    request.once('close', () => {
      if (!held) return;
      held = undefined;
      // What broke this connection may have broken the others, and the engine sends a request
      // again twice at most: the next time goes over a new one.
      this.#closeIdle(() => true);
      // One break takes every question that is out, and counts once.
      if (this.#chances === chances && --this.#chances === 0) this.options.timeout = NODE_MS;
    });
    const { emit } = request;
    request.emit = (event, ...given) => {
      if (held && event === 'response') {
        if (this.#chances !== Infinity) { this.options.timeout = NODE_MS; dead(); return true; }
        // A server that knows the question has refused the head: this is the answer, and the
        // connection still waits for the body.
        held = undefined;
        given[0].once('end', () => request.destroy());
      }
      return emit.call(request, event, ...given);
    };
    request.setHeader('Expect', '100-continue');
    request.flushHeaders();
    // The engine may have been busy for 2 s: first read what has come in.
    setTimeout(() => setImmediate(dead), 2_000).unref();
  }
}

// The addresses of this computer, or undefined where the system does not tell.
function addresses() {
  try {
    return new Set(Object.values(os.networkInterfaces()).flat().map((one) => one.address));
  } catch {
    return undefined;
  }
}
"""
