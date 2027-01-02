"use strict";

/**
 * What waits on the person on a relay Crew, read and answered for the
 * dashboard's bell.
 *
 * A relay Crew's page is another origin with no preload, and the dashboard may
 * hold neither its token nor its address. So main makes the request itself, in
 * the Crew's own session and with the token its pane already uses, and hands
 * back a status and a JSON body: never a header, a URL or the token.
 *
 * The routes are a closed list, each for one method: the inbox read, and what
 * answers or removes one item of it. They are the rows the gateway forwards for
 * an SSH Crew (`_PROXY_ALLOWED_ROUTES`, handlers_instances_peer.py), with the
 * two chat routes narrowed to an answer. The path is rebuilt from checked
 * segments, never sent as the dashboard spelled it, and an approval's body is
 * rebuilt so it covers the one call that was shown.
 */

const REQUEST_TIMEOUT_MS = 30_000;
const MAX_REQUEST_BYTES = 256 * 1024;
const MAX_RESPONSE_BYTES = 4 * 1024 * 1024;

const ANY = "*";
// As the gateway's `_PROXY_SEGMENT_RE`: nothing here can add a separator, a query
// or another layer of encoding.
const SEGMENT = /^[A-Za-z0-9._~:@!$&'()*+,;=-]+$/;

const text = (value) => typeof value === "string" && value !== "";
const only = (body, keys) => Object.fromEntries(keys.filter((key) => body[key] !== undefined).map((key) => [key, body[key]]));

// The one call a native approval card showed, and nothing for the session.
const nativeDecision = (body) => (
  (body.action === "approved" || body.action === "rejected_once")
  && body.origin === "native" && text(body.request_id) && text(body.request_mid)
    ? only(body, ["action", "origin", "request_id", "request_mid"]) : null
);
// The person's answer in a chat. It must name the wait it answers, which the Crew checks:
// one that names none could start a turn in a chat that waits for nothing, or is closed.
const chatAnswer = (body) => (
  text(body.message) && text(body.slot) && text(body.answers)
    ? only(body, ["message", "slot", "answers"]) : null
);
// A coordinator approval must name its request: by id alone it could meet a later one.
const coordinatorTarget = (query) => {
  const slot = query.get("slot");
  const instance = query.get("instance");
  return query.get("origin") === "coordinator" && slot !== null && instance
    ? new URLSearchParams({ origin: "coordinator", slot, instance }) : null;
};
const noBody = () => ({});
// The rest name exactly what the bell answers: a dismissal is no answer to a question,
// and an acknowledgment without its note's time would only write job history.
const askAnswer = ({ answers }) => (
  answers && typeof answers === "object" && !Array.isArray(answers)
  && Object.keys(answers).length > 0 && Object.values(answers).every(text) ? { answers } : null
);
const oneNote = ({ ts }) => (text(ts) ? { ts } : null);
const jobAck = ({ ts, summary }) => (text(ts) ? { ts, summary: text(summary) ? summary : "" } : null);
const itemIds = ({ ids }) => (Array.isArray(ids) && ids.length > 0 && ids.every(text) ? { ids } : null);

// method, path shape, body rule, query rule (none: the query must be empty).
const ROUTES = [
  // Whole or not at all: a Crew that has just started answers once its chats are back.
  ["GET", "api/notifications/inbox", null, (query) => (query.get("whole") === "1" ? new URLSearchParams({ whole: "1" }) : null)],
  ["POST", "api/notifications/inbox/dismiss", itemIds],
  ["POST", "api/notifications/ack", oneNote],
  ["POST", "api/notifications/mute", oneNote],
  ["DELETE", "api/notifications", oneNote],
  ["POST", `api/ask-question/${ANY}/answer`, askAnswer],
  ["POST", `api/approvals/${ANY}/approve`, noBody, coordinatorTarget],
  ["POST", `api/approvals/${ANY}/reject_once`, noBody, coordinatorTarget],
  ["POST", `api/crons/${ANY}/ack`, jobAck],
  ["POST", `api/chat/slots/${ANY}/approve`, nativeDecision],
  ["POST", "api/chat", chatAnswer, (query) => (query.get("ws") === "1" ? new URLSearchParams({ ws: "1" }) : null)],
].map(([method, shape, body, query]) => ({ method, shape: shape.split("/"), body, query }));

/** The request main makes for *method* and *path*, or null for anything off the list. */
function inboxRequest(method, path, body) {
  if (typeof method !== "string" || typeof path !== "string") return null;
  const cut = path.indexOf("?");
  const query = new URLSearchParams(cut < 0 ? "" : path.slice(cut + 1));
  let segments;
  try {
    segments = (cut < 0 ? path : path.slice(0, cut)).split("/").map(decodeURIComponent);
  } catch {
    return null;
  }
  if (!segments.every((segment) => SEGMENT.test(segment) && !/^\.+$/.test(segment))) return null;
  const route = ROUTES.find((row) => row.method === method && row.shape.length === segments.length
    && row.shape.every((want, i) => want === ANY || want === segments[i]));
  if (!route) return null;
  let search = "";
  if (route.query) {
    const target = route.query(query);
    if (!target) return null;
    search = `?${target}`;
  } else if (query.size) return null;
  const pathname = `/${segments.map(encodeURIComponent).join("/")}${search}`;
  if (!route.body) return { method, pathname };
  if (!body || typeof body !== "object" || Array.isArray(body)) return null;
  const sent = route.body(body);
  if (!sent) return null;
  const json = JSON.stringify(sent);
  return Buffer.byteLength(json) > MAX_REQUEST_BYTES ? null : { method, pathname, json };
}

const failed = (status, code) => ({ status, body: { code } });

// What the bell tells apart in a refusal. Any other word of the Crew's is not passed on.
const CODES = new Set(["wait_over", "already_resolved", "answers_too_long", "job_not_found"]);
/** What the bell reads of an answer's reply or a refusal: no text of the Crew's, and of the
 *  ids it names as removed only those *sent* asked for. */
function outcome(reply, sent) {
  const from = reply && typeof reply === "object" ? reply : {};
  const asked = sent ? JSON.parse(sent).ids : null;
  return {
    ...(typeof from.ok === "boolean" ? { ok: from.ok } : null),
    ...(typeof from.stopped === "boolean" ? { stopped: from.stopped } : null),
    ...(from.code === undefined ? null : { code: CODES.has(from.code) ? from.code : "relay_refused" }),
    ...(asked && Array.isArray(from.dismissed) ? { dismissed: asked.filter((id) => from.dismissed.includes(id)) } : null),
  };
}

async function readJson(response, { method, json }) {
  if (!/^application\/json\b/i.test(response.headers.get("content-type") || "")) {
    await response.body?.cancel().catch(() => {});
    // A gateway without the route says 404 in plain text, and this is the hub's own word for
    // that: a Crew too old to have an inbox. Any other page is the relay's, not the Crew's.
    if (response.status === 404) return failed(502, "proxy_content_type_refused");
    return failed(response.ok ? 502 : response.status, "relay_reply_not_json");
  }
  const chunks = [];
  let size = 0;
  for await (const chunk of response.body ?? []) {
    size += chunk.length;
    if (size > MAX_RESPONSE_BYTES) return failed(502, "relay_reply_too_large");
    chunks.push(chunk);
  }
  try {
    const reply = JSON.parse(Buffer.concat(chunks).toString("utf8"));
    return { status: response.status, body: method === "GET" && response.ok ? reply : outcome(reply, json) };
  } catch {
    return failed(502, "relay_reply_unreadable");
  }
}

/**
 * Make one listed request to the Crew at *origin*. Resolves `{ status, body }`,
 * the Crew's own or one of this module's; never rejects.
 * `Origin` is the Crew's own, as its page would send: the Crew refuses a relayed
 * write that names none.
 */
async function requestCrewInbox({ session, origin, header, getToken }, { method, path, body }) {
  const request = inboxRequest(method, path, body);
  if (!request) return failed(403, "relay_route_denied");
  const token = getToken();
  if (!token) return failed(503, "proxy_peer_not_connected");
  try {
    const response = await session.fetch(`${origin}${request.pathname}`, {
      method: request.method,
      headers: {
        Accept: "application/json",
        Origin: origin,
        [header]: `Bearer ${token}`,
        ...(request.json ? { "Content-Type": "application/json" } : null),
      },
      ...(request.json ? { body: request.json } : null),
      // A redirect would carry the answer somewhere the list does not name.
      redirect: "error",
      cache: "no-store",
      signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
    });
    return await readJson(response, request);
  } catch {
    return failed(503, "proxy_peer_not_connected");
  }
}

/**
 * *read*, a reply of `requestCrewInbox` to the inbox read, with its text redacted by this
 * shell's own gateway, as its proxy redacts what an SSH Crew says. Asked in the dashboard's
 * *session*, so the route's owner gate decides. A read that cannot be redacted is a failed
 * one: its text never reaches the page. A sign-in the gateway refuses keeps its status, for
 * the page then drops what it listed.
 */
async function redactRead({ session, backendUrl }, read) {
  if (read.status < 200 || read.status > 299) return read;
  try {
    const { origin } = new URL(backendUrl);
    const response = await session.fetch(`${origin}/api/relay-viewer/redact`, {
      method: "POST",
      headers: { Accept: "application/json", "Content-Type": "application/json", Origin: origin },
      body: JSON.stringify({ reply: read.body }),
      credentials: "include",
      redirect: "error",
      cache: "no-store",
      signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
    });
    if (response.ok) return { ...read, body: (await response.json()).reply };
    await response.body?.cancel();
    if (response.status === 401 || response.status === 403) return failed(response.status, "relay_local_sign_in");
  } catch { /* the failed read below */ }
  return failed(502, "relay_reply_unredacted");
}

module.exports = { inboxRequest, redactRead, requestCrewInbox };
