// MCP App (SEP-1865) document builder for the sandboxed iframe.
//
// SECURITY MODEL
// ==============
// An MCP App resource is a FULL HTML5 document authored by the MCP server
// (not the LLM, not the user). Like widgetSrcdoc.ts we render it inside a
// null-origin sandboxed iframe (see McpAppFrame.tsx: sandbox="allow-scripts
// allow-forms", NO allow-same-origin) so it cannot touch the parent DOM,
// cookies, or storage. The app document is embedded verbatim — we do NOT
// re-parse/re-serialize it (that would risk mangling a 400KB+ author-tuned
// document); the only thing we synthesize and inject is a tiny trusted
// bridge-guard <script> (contains no secret; signals navigation-start so the
// host retires the callback bridge, and answers the host's alive ping — see
// buildMcpAppSrcdoc).
//
// CSP: the document is served from a /sandbox-doc/ URL whose response header is
// the WHOLE policy, built by the server from the origins the app declares and
// nothing else (handlers/sandbox_doc.py, kiro_crew/mcp_app_csp.py). A header
// binds from the first byte, so no author markup parses ahead of it, and the
// document carries no <meta> policy of its own: a second policy could only
// narrow the header and would have to track the server's rules. The hard
// isolation boundary is the sandboxed null-origin iframe, not the CSP; the CSP
// is defense-in-depth on top of that boundary.

import type { SandboxDocMcpAppPolicy } from '../api/client/artifacts'
import { FRAME_ALIVE_REPLY_BODY } from './widgetSrcdoc'

/** Per-app CSP allowance sets from the MCP App's resource metadata. The render
 * payload carries them already checked by the server (`check_app_csp`): an
 * entry it dropped is not here, and the sandbox-doc mint checks them again. */
export interface McpAppCsp {
  /** Extra hosts allowed for connect-src (fetch/XHR/WebSocket). */
  connectDomains?: string[]
  /** Extra hosts allowed for script/style/img/font/media (resource loads). */
  resourceDomains?: string[]
  /** Extra hosts allowed for frame-src (nested iframes). */
  frameDomains?: string[]
  /** Extra hosts allowed for base-uri. */
  baseUriDomains?: string[]
}

/** Permission grants requested by the app, mapped to iframe `allow` tokens.
 * Presence of the key (truthy object) means "requested"; the object body is
 * unused for M1. */
export interface McpAppPermissions {
  camera?: object
  microphone?: object
  geolocation?: object
  clipboardWrite?: object
}

/** The `mcp_app_render` WebSocket payload broadcast by the gateway. */
export interface McpAppRenderPayload {
  session_key: string
  tool_call_id: string
  server: string
  tool: string
  /** Full HTML5 document for the app (may be 400KB+). */
  html: string
  csp: McpAppCsp | null
  permissions: McpAppPermissions | null
  spool_id: string
  /** Callback capability, delivered ONLY over the owner-WS render frame.
   * The iframe relays it on every tools/call; the model-visible spool_id
   * authorizes nothing without it. */
  callback_secret?: string
  /** Optional structured tool result forwarded to the app via the
   * `ui/notifications/tool-result` notification. */
  structured_content?: unknown
  /** Originating tools/call arguments, forwarded via ui/notifications/tool-input. */
  tool_input?: unknown
  /** Originating tools/call result `content` array, forwarded via tool-result. */
  result_content?: unknown
  /** The sub-agent whose call produced the app, when a sub-agent's app renders in
   * its parent chat; the frame's header names it. Absent for the chat's own call. */
  sub_agent?: string
}

/** Longest chip title we emit. The chip itself truncates via CSS; this cap
 * bounds the tab's `title`/`aria-label` text when a server advertises a very
 * long name. */
const MAX_APP_TAB_TITLE = 80

/**
 * Human-distinguishable title for an MCP App's side-panel tab chip, derived
 * from the render payload already in the store: `server/tool` when both are
 * present, `server` alone when only it is, otherwise the caller's fallback
 * (the i18n "MCP App" label). The identity is a server-provided identifier,
 * not translatable prose, so no i18n key is involved beyond the fallback.
 */
export function mcpAppTabTitle(
  payload: Pick<McpAppRenderPayload, 'server' | 'tool'> | undefined,
  fallback: string,
): string {
  const server = typeof payload?.server === 'string' ? payload.server.trim() : ''
  const tool = typeof payload?.tool === 'string' ? payload.tool.trim() : ''
  const title = server && tool ? `${server}/${tool}` : server
  if (!title) return fallback
  if (title.length <= MAX_APP_TAB_TITLE) return title
  // Cut by code POINT, not UTF-16 unit, so an emoji or astral CJK char at the
  // boundary is dropped whole instead of leaving a lone surrogate (U+FFFD).
  return `${[...title].slice(0, MAX_APP_TAB_TITLE - 1).join('')}…`
}

/** The checked origins of an app, as its sandbox-doc mint posts them: the
 *  server builds the document's whole CSP header from these lists. */
export function mcpAppStashPolicy(csp: McpAppCsp | null | undefined): SandboxDocMcpAppPolicy {
  const list = (value: unknown): string[] =>
    Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string') : []
  return {
    connect: list(csp?.connectDomains),
    resource: list(csp?.resourceDomains),
    frame: list(csp?.frameDomains),
    base_uri: list(csp?.baseUriDomains),
  }
}

/**
 * Build the iframe `allow` attribute (Permissions Policy) from the app's
 * requested permissions. Returns '' when no permissions are requested.
 */
export function buildAllowAttribute(permissions: McpAppPermissions | null | undefined): string {
  if (!permissions) return ''
  const tokens: string[] = []
  // camera/microphone are DELIBERATELY not advertised: the app runs in a
  // null-origin (opaque) sandboxed iframe with no allow-same-origin, and
  // powerful capture features are gated to non-opaque secure origins — the
  // browser denies them regardless, so advertising them only misleads. Re-add
  // when apps are hosted on an isolated non-opaque origin (Milestone 2).
  if (permissions.geolocation) tokens.push('geolocation')
  if (permissions.clipboardWrite) tokens.push('clipboard-write')
  return tokens.join('; ')
}

/**
 * Produce the document for an MCP App iframe: the trusted bridge guard
 * followed by the app's full HTML5 document.
 *
 * INJECTION-ORDER GUARANTEE: the guard is emitted BEFORE every untrusted byte
 * of the app document, so its capture-phase listeners register first. We never
 * splice into the untrusted HTML. The HTML parser hoists a leading <script>
 * into the implicit <head> and then merges the app's own <html>/<head>/<body>
 * structure per the standard tree-construction rules, so the author's document
 * keeps working. The policy needs no such placement: it is the response header.
 *
 * The ONLY thing hoisted ahead of the guard is a LEADING doctype (anchored:
 * nothing but whitespace may precede it, and `[^>]*` cannot smuggle markup
 * past the closing `>`), because a doctype after other content is ignored
 * and would drop the document into quirks mode, breaking app CSS.
 */
export function buildMcpAppSrcdoc(payload: McpAppRenderPayload): string {
  // Trusted bridge-guard bootstrap (ours, not the app's), BEFORE any untrusted
  // app byte so its capture-phase listeners register first. On the original
  // document's pagehide/beforeunload — which fire at navigation START, before a
  // navigated-to page's <head> scripts run — it signals the host to retire the
  // callback bridge, closing the pre-`load` window in which a replacement
  // document could otherwise post a tools/call with the host's capability.
  // It also answers the host's alive ping (FRAME_ALIVE_REPLY_BODY), so the
  // host can tell this document from the 404 a reload onto the spent,
  // single-use URL gets (useFrameAliveRecovery). It contains no secret and only
  // ever fires an invalidation or an alive reply; forging either is at most a
  // self-DoS, so no nonce is needed. The header's `script-src` carries
  // 'unsafe-inline' (SEP-1865's default), so this inline script is permitted.
  const bridgeGuard =
    '<script>(function(){' +
    "function n(){try{parent.postMessage({__kirocrew_nav__:1},'*')}catch(e){}}" +
    "addEventListener('pagehide',n,{capture:true});" +
    "addEventListener('beforeunload',n,{capture:true});" +
    '})();' +
    FRAME_ALIVE_REPLY_BODY +
    '</script>'
  const html = payload.html ?? ''

  const doctype = html.match(/^\s*<!doctype[^>]*>/i)
  if (doctype) {
    return doctype[0] + bridgeGuard + html.slice(doctype[0].length)
  }
  return bridgeGuard + html
}
