"""Runtime Fabric: known slow spots of Crew's own engine, replaced while Node loads it.

The engine is one minified file. :data:`EDITS` lists its spots that do needless work,
each with the text that takes its place. :func:`apply` starts the engine with a
``--require`` preload that puts those texts in place in memory; the installed file is
not touched.

A spot is found by its exact text. A row is in force only when its *find* and every
one of its *needs* are in the file exactly once, so a release that wrote a spot anew
runs it as shipped: slower, never wrong. No text may hold a name the engine's build
gives anew in every release (the short names of its top-level functions and classes),
or the row would fall out with the next release for no reason.

The preload says on the engine's stderr which rows are in force and which are left out, and
:func:`log_line` logs that: as a warning when one is left out, otherwise at info level.
``kirocrew doctor`` prints the same from the file on disk, and so does, with the texts that
do not fit::

    python -m kiro_crew.acp.kas_engine_edits_fabric [acp-server.js]

Like the key preload (:mod:`kiro_crew.acp.kas_key_preload`) the file lives under the data
home's ``engines``, which a sandboxed agent can read and not write.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

from kiro_crew.acp import kas_engine_start_fabric
from kiro_crew.acp.kas_engine_connections_fabric import CONNECTIONS
from kiro_crew.acp.kas_engine_start_fabric import COMPILED, heard, make_again
from kiro_crew.acp.kas_key_preload import preload_dir, with_preload, write_preload
from kiro_crew.platform.context import redact_log_via_context

__all__ = [
    "EDITS",
    "PRELOAD",
    "PRELOAD_NAME",
    "EngineEdit",
    "apply",
    "doctor_line",
    "log_line",
    "main",
]

logger = logging.getLogger(__name__)

PRELOAD_NAME = "engine-edits.cjs"


@dataclass(frozen=True)
class EngineEdit:
    """One spot: *put* takes the place of *find*. *needs* are the other texts of the
    engine that make *put* mean the same as *find*."""

    name: str
    find: str
    put: str
    needs: tuple[str, ...] = ()


#: The engine's context of a model request, and its message, as the preload's `withAll` takes
#: them: all messages at once come to what one by one does.
_CONTEXT = (
    '(this,"ModelContext")}messages=[];constructor(e=[]){this.messages=e}'
    "static empty(){return new t}"
    "withNewMessage(e){return new t([...this.messages,e]).removeDuplicateFiles()}",
    "withMessages(e){return new t([...e]).removeDuplicateFiles()}",
    "removeDuplicateFiles(){let e=new Set,n=this.messages.map(r=>{"
    'let i=r.entries.filter(o=>{if(o.type==="document"&&o.document.type==="file"){'
    "if(e.has(o.document.path))return!1;e.add(o.document.path)}return!0});return new ",
    "(r.role,i,{messageId:r.messageId,forcedRole:r.forcedRole,"
    "userAuthored:r.userAuthored})});return new t(n)}",
    '(this,"ContextChatMessage")}role;entries;messageId;forcedRole;userAuthored;'
    'constructor(e,n,r,i=!1){let o=typeof r=="object"?r:{messageId:r,forcedRole:i};'
    "this.role=e,this.entries=n,this.messageId=o.messageId||",
)

EDITS = (
    # Each request adds the history's messages to a context one by one, and each step copies
    # every message it holds. The engine's own `withMessages` takes the whole list in one
    # step. Same result: a step keeps the first entry of each attached file, and copying a
    # message a second time changes nothing.
    EngineEdit(
        "history-in-one-pass",
        find="e.reduce((r,i)=>r.withNewMessage(i),",
        put="__kiroCrew.withAll(e,",
        needs=_CONTEXT,
    ),
    # So does the request that sums up a chat (`/compact`, or a history close to the limit).
    EngineEdit(
        "summary-in-one-pass",
        find="loadedItems:f}).reduce((R,P)=>R.withNewMessage(P),",
        put="loadedItems:f}).reduce((R,P,i,all)=>i?R:__kiroCrew.withAll(all,R),",
        needs=_CONTEXT,
    ),
    # Each request indexes the description of every tool for a text search, and the engine
    # finds its tools by id.
    EngineEdit(
        "tool-index-on-first-use",
        find="buildIndex(e){let n=e??this.entries.map(",
        put='buildIndex(e){__kiroCrew.onFirstRead(this,"engine",()=>this.buildIndexNow(e))}'
        "buildIndexNow(e){let n=e??this.entries.map(",
        needs=(
            "(r.serverName,r.toolName,r.description));this.engine=new ",
            "),this.engine.buildFromDocuments(n.map((r,i)=>({text:r,payload:i})))}"
            "search(e,n=5){return this.engine.search(e,n).map(",
        ),
    ),
    # Each change of one MCP server sends the state and the tools of all the chat's servers
    # and makes three lists from all their tools. What the next request reads (events, skills,
    # subscriptions) is still brought up to date at every change.
    EngineEdit(
        "server-changes-sent-together",
        find="onSessionMcpChanged(e){this.deps.sessionState(e)&&(this.recordMcpPoolInventory(),"
        "this.sessionScopedMcpStatus()?this.emitMcpStatus(this.deps.broadcastOutboundFor(e)):"
        "this.publishCombinedMcpStatus(),"
        "this.publishEventsStatus(this.deps.broadcastOutboundFor(e)),"
        "this.deps.contextUsage.refreshBreakdown(e),"
        "this.deps.availableToolsManager.refresh(e),this.deps.slashCommandManager.refresh(e),"
        "this.deps.progressiveContextManager.onMcpSkillsChanged(e),"
        "this.deps.syncEventSubscriptions(e))}",
        put="onSessionMcpChanged(e){let n=this.deps.sessionState(e);n&&("
        "__kiroCrew.serversChanged(n,()=>this.deps.sessionState(e)===n,"
        "()=>this.sessionMcpStatus(n).servers,"
        "()=>{this.sessionScopedMcpStatus()?"
        "this.emitMcpStatus(this.deps.broadcastOutboundFor(e)):this.publishCombinedMcpStatus()},"
        "()=>{this.recordMcpPoolInventory(),this.deps.contextUsage.refreshBreakdown(e),"
        "this.deps.availableToolsManager.refresh(e),this.deps.slashCommandManager.refresh(e)}),"
        "this.publishEventsStatus(this.deps.broadcastOutboundFor(e)),"
        "this.deps.progressiveContextManager.onMcpSkillsChanged(e),"
        "this.deps.syncEventSubscriptions(e))}",
        needs=(
            "sessionMcpStatus(e){return ",
            "(e.mcp.snapshot(),e.subagentMcpScopes)}",
            "return{servers:e,resolution:this.resolution}}",
            'case"connecting":return{name:e,authType:r,status:"connecting",',
        ),
    ),
    # A model request that goes through no proxy gets Node's default agent, which closes an idle
    # connection after 5 s. The kept one is asked before it is used; when it is dead, the request
    # ends as reset, and the engine sends one of those again.
    EngineEdit(
        "model-connection-kept",
        find='(i,{method:"POST",headers:{...c,"Content-Length":Buffer.byteLength(s).toString()},'
        "...u?{agent:u}:{}},",
        put='(i,{method:"POST",headers:{...c,"Content-Length":Buffer.byteLength(s).toString()},'
        "...u?{agent:u}:__kiroCrew.keptConnection(i)},",
        needs=(
            'if(e.code==="ECONNRESET"||r.includes("ECONNRESET"))return!0;',
            'return["serverConnectionReset"]}get retryErrorType(){return"TRANSIENT"}}',
        ),
    ),
    # V8's own collector of a quiet program often goes through the whole heap after a single
    # message, and yet not after every burst of turns. So it is off (`_NO_REDUCER`), and this
    # collects once in a pause. `activeWork` is the engine's own answer to whether it may be
    # stopped.
    EngineEdit(
        "garbage-returned-when-quiet",
        find="async runTeardownOnClose(){await this.connection.closed;",
        put="async runTeardownOnClose(){__kiroCrew.collectWhenQuiet(()=>this.activeWork());"
        "await this.connection.closed;",
        needs=(
            "this.disposalComplete=this.runTeardownOnClose()}",
            "activeWork(){let e=new Set;"
            'this.controller.getActiveSubAgentExecutions().length>0&&e.add("turn");',
            '||this.controller.hasQueuedExecution(i))&&e.add("turn"),'
            'this.controller.hasRunningTurn(i)&&e.add("turn"),',
        ),
    ),
    # A timer of 20 ms measures how late the event loop runs, so the engine wakes 50 times a
    # second. All that comes of it is a log line after a stall of a second or more, and the
    # timer of 250 ms beside it logs the stalls too.
    EngineEdit(
        "delay-timer-off",
        find=";c.enable();let u=o(),l=s(),d=u,p=l,f=setInterval(()=>{let y=o(),S=s(),b=y-u-r,",
        put=";let u=o(),l=s(),d=u,p=l,f=setInterval(()=>{let y=o(),S=s(),b=y-u-r,",
        needs=(
            'u=y,l=S,b>=e&&i("kas.eventLoop.stallEnded",{stallMs:Math.round(b),',
            'b>=e&&i("kas.eventLoop.delay",{maxMs:',
        ),
    ),
    # Every tool of every MCP server in every chat gets a check of its own for its arguments.
    # All of them accept any object, and making one takes longer than the rest of the tool.
    EngineEdit(
        "argument-check-shared",
        find="schema:e.inputSchema,validationSchema:",
        put="schema:e.inputSchema,validationSchema:__kiroCrew.anyArguments??=",
        needs=(
            ".object({}).passthrough(),tags:[`@${e.serverName}/${e.toolName}`,`@${e.serverName}`,",
        ),
    ),
)

_PRELOAD = """'use strict';
// Written by Kiro Crew. While Node loads the engine, every text of EDITS that is in its file
// exactly once, with all its row needs, is replaced in memory. The file itself stays as it is.
const { realpathSync } = require('node:fs');
const { registerHooks } = require('node:module');
const { pathToFileURL } = require('node:url');
const { setFlagsFromString } = require('node:v8');
const { runInNewContext } = require('node:vm');
const { isMainThread } = require('node:worker_threads');

// A thread the engine starts runs this file too, and the engine is not what it loads.
if (!isMainThread) return;

const EDITS = __EDITS__;

// What the replaced texts call.
Object.defineProperty(globalThis, '__kiroCrew', { value: {
  withAll(messages, context) { return context.withMessages([...context.messages, ...messages]); },

  // make() sets owner[name], and runs when owner[name] is first read.
  onFirstRead(owner, name, make) {
    const held = { configurable: true, enumerable: true };
    Object.defineProperty(owner, name, {
      ...held,
      get() { make(); return owner[name]; },
      set(value) { Object.defineProperty(owner, name, { ...held, writable: true, value }); },
    });
  },

  // A server of the session `state` changed. sendStatus() tells the client the state and the
  // tools of every server, makeLists() makes what is listed from all of them. A change sends the
  // status at once, or 50 ms after the last one, and has the lists made within 150 ms; the
  // changes in between go along. Two changes do not wait: a server that starts to connect, or a
  // client could take its failure for an older one, and the last server to settle, or a chat
  // that waits for it would wait longer.
  serversChanged(state, isOpen, servers, sendStatus, makeLists) {
    const held = changes.get(state) ?? { toldAt: -Infinity };
    changes.set(state, held);
    const connecting = () =>
      new Set(servers().filter((one) => one.status === 'connecting').map((one) => one.name));
    const now = connecting();
    const starts = [...now].some((name) => !held.told?.has(name));
    const settled = now.size === 0 && held.told?.size !== 0;
    const wait = starts || settled ? 0 : held.toldAt + 50 - performance.now();
    within(wait, held, 'status', isOpen, () => {
      held.told = connecting();
      sendStatus();
      held.toldAt = performance.now();
    });
    within(settled ? 0 : 150, held, 'lists', isOpen, makeLists);
  },

  keptConnection,

  // Looks every 10 s, and collects all garbage once when the engine has had no turn and used
  // less than 2 % of a core for a minute and holds 80 MiB more than the least since the last
  // time. Only the last-resort kind of collection gives the memory back to the system.
  collectWhenQuiet(activeWork) {
    const { rss } = process.memoryUsage, MIB = 2 ** 20;
    let spent = process.cpuUsage(), least = rss(), calm = 0, collect;
    const look = () => {
      const { user, system } = process.cpuUsage(spent), held = rss(), start = performance.now();
      spent = process.cpuUsage();
      least = Math.min(least, held);
      calm = user + system < 200_000 && !activeWork().has('turn') ? calm + 1 : 0;
      if (calm < 6 || held < least + 80 * MIB) return;
      collect ??= collector();
      collect({ type: 'major', flavor: 'last-resort' });
      least = rss();
      const rssMiB = [held, least].map((bytes) => Math.round(bytes / MIB));
      say('INFO', { collected: { rssMiB, ms: Math.round(performance.now() - start) } });
    };
    const looks = setInterval(() => {
      try {
        look();
      } catch (error) {
        clearInterval(looks);
        say('WARN', { collectWhenQuiet: String(error) });  // from a timer it would end the engine
      }
    }, 10_000).unref();
  },
} });

// V8's gc(). Its flag is on only while the function is made, because Node's compile cache is
// good only for the V8 flags it was written with.
function collector() {
  setFlagsFromString('--expose-gc');
  const collect = runInNewContext('gc');
  setFlagsFromString('--no-expose-gc');
  return collect;
}

// Of each open session: the servers its last status showed as connecting, when that went out,
// and the timers of what is due.
const changes = new WeakMap();

// run() now when `ms` is 0 or less, and otherwise once `ms` from now, or earlier when a timer
// for it already runs.
function within(ms, held, timer, isOpen, run) {
  const go = () => {
    clearTimeout(held[timer]);
    held[timer] = undefined;
    try {
      if (isOpen()) run();
    } catch (error) {
      say('WARN', { serversChanged: String(error) });  // from a timer it would end the engine
    }
  };
  if (ms <= 0) go();
  else held[timer] ??= setTimeout(go, ms).unref();
}

__CONNECTIONS__

__COMPILED__

function say(level, facts) {
  process.stderr.write(`[${level}] kirocrew.engine.edits ${JSON.stringify(facts)}\\n`);
}

function edited(source) {
  const text = Buffer.isBuffer(source) ? source : Buffer.from(source);
  const places = new Map();  // rows share texts, and each search reads the whole file
  const only = (part) => {
    if (!places.has(part)) {
      const at = text.indexOf(part);
      places.set(part, at !== -1 && text.indexOf(part, at + 1) === -1 ? at : -1);
    }
    return places.get(part);
  };
  const inForce = [], notFound = [], cuts = [];
  for (const { name, find, put, needs } of EDITS) {
    const at = only(find);
    if (at === -1 || needs.some((part) => only(part) === -1)) { notFound.push(name); continue; }
    inForce.push(name);
    cuts.push({ at, end: at + Buffer.byteLength(find), put });
  }
  cuts.sort((a, b) => a.at - b.at);
  const parts = [];
  let from = 0;
  for (const { at, end, put } of cuts) {
    parts.push(text.subarray(from, at), Buffer.from(put));
    from = end;
  }
  parts.push(text.subarray(from));
  return { source: Buffer.concat(parts), facts: { inForce, notFound } };
}

if (process.env[STEP] === 'make') warmUp();

try {
  const file = realpathSync(process.argv[1]), engine = pathToFileURL(file).href;
  // Node's compile cache holds one entry for a URL, and where the gateway fills it, an entry
  // that is there stays. So the URL names this file's text: no other text ever had it.
  const changed = `${engine}?kirocrew=__HASH__`;
  const hooks = registerHooks({
    resolve(name, context, next) {
      const found = next(name, context);
      return found.url === engine ? { ...found, url: changed } : found;
    },
    load(url, context, next) {
      if (url !== changed) return next(url, context);
      hooks.deregister();
      const { facts: found, starter } = fromCode(url, file);
      if (starter) {
        tell(found);
        return starter;
      }
      const loaded = next(url, context);
      try {
        const { source, facts } = edited(loaded.source);
        tell({ ...facts, ...found });
        const stores = process.env[STEP] === 'store' && storedAtExit(url, file, source, facts);
        return stores || { ...loaded, source };
      } catch (error) {
        say('WARN', { asShipped: String(error) });
        return loaded;
      }
    },
  });
} catch (error) {
  say('WARN', { asShipped: String(error) });
}
"""


def _preload(edits: tuple[EngineEdit, ...]) -> str:
    """The preload that makes *edits*, with a hash of itself for the changed engine's URL."""
    text = _PRELOAD.replace("__CONNECTIONS__", CONNECTIONS.strip())
    text = text.replace("__COMPILED__", COMPILED.strip())
    text = text.replace("__EDITS__", json.dumps([asdict(edit) for edit in edits], indent=1))
    return text.replace("__HASH__", hashlib.sha256(text.encode("utf-8")).hexdigest()[:8])


PRELOAD = _preload(EDITS)

#: Turns off V8's own collector of a quiet program, whose work is done by the row
#: ``garbage-returned-when-quiet``. V8 reads it only when it starts, so the preload cannot set it.
_NO_REDUCER = "--no-memory-reducer"


def apply(argv: list[str]) -> list[str]:
    """*argv* with the preload and :data:`_NO_REDUCER`, or *argv* as it is when the preload
    cannot be written.

    Blocking (file IO).
    """
    path = preload_dir() / PRELOAD_NAME
    try:
        argv = with_preload([argv[0], _NO_REDUCER, *argv[1:]], write_preload(path, PRELOAD))
    except OSError as exc:
        logger.warning("KAS engine runs as shipped: cannot write %s: %s", path, exc)
        return argv
    make_again(argv)
    return argv


def log_line(line: str) -> bool:
    """Whether the preload wrote *line* of an engine's stderr. If so it is logged, whole and
    redacted: as a warning when a change is left out or failed."""
    level, _, said = line.partition(" ")
    if not said.startswith("kirocrew.engine.edits "):
        return False
    heard(said)
    severity = logging.WARNING if level == "[WARN]" else logging.INFO
    logger.log(severity, "%s", redact_log_via_context(said))
    return True


def _counts(text: bytes, edit: EngineEdit) -> dict[str, int]:
    """Each text of *edit* and how often *text* holds it: a row is in force when all are 1."""
    return {part: text.count(part.encode("utf-8")) for part in (edit.find, *edit.needs)}


def doctor_line(server: Path, node: Path) -> str:
    """Which rows fit the engine file *server*, as ``kirocrew doctor`` prints it, the flags that
    its ``spawn:`` row leaves out, and whether *node* starts it from compiled code."""
    try:
        text = server.read_bytes()
    except OSError as exc:
        return f"⚠️  cannot read the engine: {exc}"
    missing = [edit.name for edit in EDITS if set(_counts(text, edit).values()) != {1}]
    fits = f"{len(EDITS) - len(missing)} of {len(EDITS)} Runtime Fabric changes fit this engine"
    fits = f"⚠️  {fits}; it runs as shipped for: {', '.join(missing)}" if missing else f"✅ {fits}"
    flags = f"--require {preload_dir() / PRELOAD_NAME} {_NO_REDUCER} (added after the node binary)"
    sha = PRELOAD.partition("?kirocrew=")[2][:8]
    code = kas_engine_start_fabric.doctor_line(server, str(node), sha)
    return "\n               ".join([fits, flags, code])


def main(args: list[str]) -> int:
    """Print each row and whether it fits the engine file in *args* (the installed engine
    when empty), with the count of every text that is not there exactly once. 0 when all fit."""
    if args:
        server = Path(args[0])
    else:
        from kiro_crew.acp.kas_bundle import installed_bundle

        bundle = installed_bundle()
        if bundle is None:
            print("no engine is installed; name an acp-server.js, or run: kirocrew kas install")
            return 2
        server = bundle.acp_server
    text = server.read_bytes()
    print(server)
    missing = 0
    for edit in EDITS:
        off = {part: count for part, count in _counts(text, edit).items() if count != 1}
        missing += bool(off)
        print(f"  {'left out' if off else 'in force'}  {edit.name}")
        for part, count in off.items():
            print(f"      found {count} times: {part}")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
