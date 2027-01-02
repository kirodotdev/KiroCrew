"""The connections Runtime Fabric lets Crew's own engine keep to its model server.

``_DRIVER`` runs the preload's own text under a real Node against TLS servers on loopback. It
sends each message as the engine does, and logs what goes over the wire, in order. Its wall
clock and its timers stand still: a step moves the one and fires the others.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from connect_proxy_helpers import write_certificate
from node_vm_child import require_node

from kiro_crew.acp.kas_engine_connections_fabric import CONNECTIONS
from kiro_crew.acp.node_compile_cache import _windows_startup_env
from kiro_crew.testing.wait import default_timeout

#: One step is one message, or several ``together``: how long the connections were idle before
#: it, in seconds of the wall clock, what else happened meanwhile (``then``), and what the server
#: does when it is asked.
_DRIVER = """
const { readFileSync } = require('node:fs');
const net = require('node:net');
const { setImmediate: turn } = require('node:timers/promises');

const pem = readFileSync(process.argv[3]);
const log = [], out = [], probes = [], opened = [];
let wall = 1e12, step;
Date.now = () => wall;
const timers = [], waits = new Set(), realTimeout = setTimeout;
globalThis.setTimeout = (run, ms) => { waits.add(ms); timers.push({ run }); return { unref() {} }; };
const fire = () => { for (const { run } of timers.splice(0)) run(); };
const { setKeepAlive } = net.Socket.prototype;
net.Socket.prototype.setKeepAlive = function (on, ms) {
  probes.push(ms);
  return setKeepAlive.call(this, on, ms);
};
const interfaces = os.networkInterfaces;
const closed = (one) => new Promise((done) => one.once('close', done));

function start() {
  const server = https.createServer({ key: pem, cert: pem });
  server.keepAliveTimeout = 0;
  const answer = async (request, response) => {
    for await (const part of request) void part;
    response.end('done');
  };
  server.on('request', answer);
  server.on('checkContinue', (request, response) => {
    if (step.asked === 'nothing') { setImmediate(fire); return; }
    log.push(step.asked ?? 100);
    const { socket } = request;
    if (step.asked === 'hangs up') { socket.destroy(); return; }
    if (step.asked > 200) {  // its end comes later than any timer, and the connection stays open
      socket.write(`HTTP/1.1 ${step.asked} No\\r\\nContent-Length: 7\\r\\n\\r\\nref`);
      step.rest = () => socket.write('used');
      return;
    }
    response.writeContinue();
    answer(request, response);
    if (step.asked === 'late') {  // the client is so busy that its timer is due before it reads
      const due = performance.now() + 5;
      realTimeout(fire, 1);
      while (performance.now() < due);
    }
  });
  return new Promise((done) => server.listen(0, '127.0.0.1', () => done(server)));
}

// What the engine writes: a head alone, a message alone, or both together.
function listen(socket) {
  const number = opened.push(socket.timeout), { write } = socket;
  log.push(`open ${number}`);
  socket.once('close', () => log.push(`gone ${number}`));
  socket.write = function (data, ...rest) {
    if (String(data) !== '') {
      const [body, head] = String(data).split('\\r\\n\\r\\n').reverse();
      const asks = /^expect: 100-continue$/im.test(head ?? '');
      log.push([head && (asks ? 'ask' : 'head'), body].filter(Boolean).join(' + '));
    }
    return write.call(this, data, ...rest);
  };
}

async function send(url, body) {
  const { agent } = keptConnection(url);
  const length = Buffer.byteLength(body).toString();
  let done = {};
  const request = https.request(url, { method: 'POST', headers: { 'Content-Length': length }, agent },
    (response) => {
      done = { status: response.statusCode, text: '' };
      response.on('data', (part) => { done.text += part; });
      if (step.rest) { fire(); setImmediate(() => setImmediate(step.rest)); }
    });
  request.on('error', (error) => { done = { code: error.code }; });
  request.once('socket', (socket) => request.reusedSocket || listen(socket));
  request.write(body);
  request.end();
  await closed(request);
  await turn();
  fire();                     // a timer that was no longer needed
  await turn();
  await turn();
  out.push({ ...done, kept: Object.values(agent.freeSockets).flat().map((one) => one.timeout) });
  return agent;
}

(async () => {
  const servers = [await start(), await start()];
  const { steps } = JSON.parse(readFileSync(process.argv[2], 'utf8'));
  const agents = [];
  for (const [at, one] of steps.entries()) {
    step = one;
    wall += 1000 * (step.idle ?? 0);
    os.networkInterfaces = interfaces;
    if (step.then === 'another address') os.networkInterfaces = () => ({ lo: [{ address: '::1' }] });
    if (step.then === 'no list') os.networkInterfaces = () => { throw new Error('not allowed'); };
    if (step.then === 'server closes') {
      const idle = Object.values(agents[0].freeSockets).flat()[0];
      servers[0].closeAllConnections();
      await closed(idle);
    }
    const url = new URL(`https://127.0.0.1:${servers[step.server ?? 0].address().port}/v1/responses`);
    const sent = Array.from({ length: step.together ?? 1 }, () => send(url, `message ${at + 1}`));
    [agents[step.server ?? 0]] = await Promise.all(sent);
  }
  const plain = keptConnection(new URL('http://127.0.0.1/'));
  const options = [https.globalAgent, agents[0]].map((agent) => ({ ...agent.options }));
  console.log(JSON.stringify({ log, out, probes, opened, plain, options, waits: [...waits] }));
  for (const server of servers) { server.close(); server.closeAllConnections(); }
})();
"""


@pytest.fixture
def play(tmp_path):
    """Run *steps*: what went over the wire, and what each message came to."""
    node = require_node()
    script = tmp_path / "driver.cjs"
    script.write_text(CONNECTIONS + _DRIVER, encoding="utf-8")
    certificate = write_certificate(tmp_path / "model.pem", ["127.0.0.1"])

    def run(*steps: dict, trusted: bool = True, **env: str) -> SimpleNamespace:
        played: Path = tmp_path / "steps.json"
        played.write_text(json.dumps({"steps": steps}), encoding="utf-8")
        env |= {"NODE_EXTRA_CA_CERTS": str(certificate)} if trusted else {}
        done = subprocess.run(
            [node, str(script), str(played), str(certificate)],
            env={**_windows_startup_env(os.environ), **env},
            capture_output=True,
            encoding="utf-8",
            timeout=default_timeout(),
            check=False,
        )
        assert done.returncode == 0, done.stderr
        return SimpleNamespace(**json.loads(done.stdout))

    return run


_KEPT = {"status": 200, "text": "done", "kept": [240_000]}
_AS_NODE = {"status": 200, "text": "done", "kept": [5_000]}
_RESET = {"code": "ECONNRESET", "kept": []}


def _asked(number: int) -> list:
    return ["ask", 100, f"message {number}"]


def test_a_message_after_a_pause_goes_over_the_connection_of_the_one_before(play):
    ran = play({}, {"idle": 6}, {"idle": 240}, {"idle": 5}, {"idle": -3600})
    assert ran.log == [
        "open 1",
        "head + message 1",
        *_asked(2),
        *_asked(3),
        "head + message 4",  # as soon after the last one as Node itself would use it
        *_asked(5),  # the clock was set back, so nobody knows how long it was idle
    ]
    assert ran.out == [_KEPT] * 5


@pytest.mark.parametrize(
    "gone",
    [
        pytest.param({"idle": 241}, id="it is too old"),
        pytest.param({"idle": 3 * 3600}, id="the computer slept, and no timer ran"),
        pytest.param({"idle": 60, "then": "another address"}, id="the address is gone"),
        pytest.param({"idle": 60, "then": "server closes"}, id="the server closed it"),
    ],
)
def test_a_connection_that_cannot_work_any_more_is_not_used_or_asked(play, gone):
    ran = play({}, {"idle": 30}, gone)
    assert [one for one in ran.log if one != "gone 1"] == [
        "open 1",
        "head + message 1",
        *_asked(2),
        "open 2",
        "head + message 3",
    ]
    assert "gone 1" in ran.log
    assert ran.out == [_KEPT] * 3


def test_where_the_system_does_not_list_its_addresses_the_question_decides(play):
    ran = play({}, {"idle": 60, "then": "no list"})
    assert ran.log == ["open 1", "head + message 1", *_asked(2)]


def test_a_dead_connection_costs_one_reset_and_the_message_is_sent_once(play):
    """Its packets are lost: the server is not heard within 2 s. The engine then sends again."""
    ran = play({}, {"idle": 30}, {"idle": 30, "asked": "nothing"}, {}, {"idle": 30})
    assert [one for one in ran.log if one != "gone 1"] == [
        "open 1",
        "head + message 1",
        *_asked(2),
        "ask",
        "open 2",
        "head + message 4",
        *_asked(5),
    ]
    assert ran.out == [_KEPT, _KEPT, _RESET, _KEPT, _KEPT]
    assert ran.waits == [2_000]


@pytest.mark.parametrize("asked", ["nothing", "hangs up"])
def test_after_one_dead_connection_no_other_that_was_idle_is_tried(play, asked):
    """The engine sends a request three times in all, and as many idle ones may be dead."""
    ran = play({}, {"idle": 30}, {"together": 4}, {"idle": 30, "asked": asked}, {})
    assert max(len(one["kept"]) for one in ran.out) == 4
    assert ran.out[6:] == [_RESET, _KEPT]
    assert {f"gone {number}" for number in range(1, 5)} < set(ran.log)
    assert [one for one in ran.log if one == "open 5" or "message 5" in str(one)] == [
        "open 5",
        "head + message 5",
    ]


def test_after_an_answer_the_others_that_were_idle_are_still_used(play):
    ran = play({}, {"idle": 30}, {"together": 4}, {"idle": 30}, {"together": 4})
    assert [one for one in ran.log if "open" in str(one)] == [f"open {at}" for at in range(1, 5)]


def test_an_engine_that_was_busy_reads_an_answer_that_came_in_time(play):
    ran = play({}, {"idle": 30, "asked": "late"})
    assert ran.log == ["open 1", "head + message 1", "ask", "late", "message 2"]
    assert ran.out == [_KEPT] * 2


@pytest.mark.parametrize("answer", [417, 403])
def test_a_server_that_does_not_know_the_question_is_asked_once(play, answer):
    """From then on its connections are kept as long as Node keeps them, and nothing waits."""
    ran = play({}, {"idle": 30, "asked": answer}, {}, {"idle": 4}, {"idle": 6})
    assert [one for one in ran.log if not str(one).startswith("gone")] == [
        "open 1",
        "head + message 1",
        "ask",
        answer,
        "open 2",
        "head + message 3",
        "head + message 4",
        "open 3",
        "head + message 5",
    ]
    assert ran.out == [_KEPT, _RESET, _AS_NODE, _AS_NODE, _AS_NODE]


@pytest.mark.parametrize("silent", ["nothing", "hangs up"])
def test_a_server_that_has_never_answered_is_asked_twice(play, silent):
    """The first time it may have been the connection that was dead."""
    unheard = {"idle": 30, "asked": silent}
    assert play({}, unheard, {}, {"idle": 30}, unheard, {}, {"idle": 30}).out == [
        _KEPT,
        _RESET,
        _KEPT,
        _KEPT,  # the server has said 100, and what breaks from now on is the connection
        _RESET,
        _KEPT,
        _KEPT,
    ]
    ran = play({}, unheard, {}, unheard, {}, {"idle": 6})
    assert ran.out == [_KEPT, _RESET, _KEPT, _RESET, _AS_NODE, _AS_NODE]
    assert ran.log.count("ask") == 2
    two = {"together": 2}  # one break of the network takes both, and counts once
    assert play(two, {**unheard, **two}, {}, {"idle": 30}).out[-2:] == [_KEPT, _KEPT]


def test_what_one_server_does_says_nothing_of_another(play):
    other = {"server": 1}
    ran = play({}, other, {"idle": 30, "asked": 417}, {"idle": 30, **other}, {})
    assert ran.log[:4] == ["open 1", "head + message 1", "open 2", "head + message 2"]
    assert [one for one in ran.log[4:] if one != "gone 1"] == [
        "ask",
        417,
        *_asked(4),
        "open 3",
        "head + message 5",
    ]
    assert ran.out == [_KEPT, _KEPT, _RESET, _KEPT, _AS_NODE]


def test_a_server_that_refuses_the_head_is_heard_and_the_message_stays_here(play):
    ran = play({}, {"idle": 30}, {"idle": 30, "asked": 429}, {})
    assert [one for one in ran.log if one != "gone 1"] == [
        "open 1",
        "head + message 1",
        *_asked(2),
        "ask",
        429,
        "open 2",
        "head + message 4",
    ]
    assert ran.out == [_KEPT, _KEPT, {"status": 429, "text": "refused", "kept": []}, _KEPT]


def test_all_else_is_as_with_nodes_own_agent(play):
    """An ``http`` server, the time a new connection may take, a proxy that Node itself was told
    of, and the check of the server's certificate."""
    proxy = {
        "NODE_USE_ENV_PROXY": "1",
        "HTTPS_PROXY": "http://127.0.0.1:9",
        "NO_PROXY": "127.0.0.1",
    }
    ran = play({}, **proxy)
    assert ran.plain == {}
    assert ran.opened == [5_000]
    assert ran.probes == [30_000]
    node, kept = ran.options
    assert kept == {**node, "timeout": 240_000, "keepAliveMsecs": 30_000}
    assert play({}, trusted=False).out == [{"code": "DEPTH_ZERO_SELF_SIGNED_CERT", "kept": []}]
