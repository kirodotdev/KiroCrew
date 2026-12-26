/**
 * Copyable request examples for the Webhooks page and Settings > Webhooks.
 *
 * Split out of `WebhooksPage.tsx` because everything here is RUNNABLE SHELL TEXT,
 * not user-visible copy: the output is meant to be pasted into a terminal and
 * executed. Translating a `curl` invocation, an `openssl` flag or a header name
 * would produce a snippet that fails, so this module is exempt from the i18n
 * string lint by path (see `eslint.i18n.config.js`) rather than by scattering
 * per-line suppressions through it. Keeping it in a separate file is what makes
 * that exemption narrow and auditable — the page itself stays fully translated.
 */

import { posixSingleQuote } from '../../utils/posixQuote'

/** Wrap a value for safe use as a POSIX shell single-quoted word.
 *
 *  These snippets are meant to be copied and RUN, and the values interpolated
 *  into them are not ours: `sessionKey` comes from whatever id `register_hook`
 *  was called with (an agent, or whatever drove it), and the endpoint URL is
 *  derived from the request Host header. `JSON.stringify` escapes double quotes
 *  but not apostrophes, so a single `'` would close the shell quote and
 *  everything after it would be interpreted as command text.
 *
 *  The POSIX idiom is to end the quote, emit an escaped quote, and reopen:
 *  `it's` becomes `'it'\''s'`. There is no way to escape `'` inside single
 *  quotes, so this is the only correct form. Lives in `utils/posixQuote` because
 *  Run-in-terminal needs the same idiom for an unrelated reason. */
const shellQuote = posixSingleQuote

/** The gateway's own origin, taken from the endpoint URL.
 *
 *  `csrf_middleware` runs `check_origin` on every non-safe method with no path
 *  exemption, and it trusts a missing Origin only when the caller is loopback.
 *  The documented callers here are not loopback — CI runners, bots, deploy
 *  pipelines — so a snippet without this header is rejected with 403 before it
 *  ever reaches bearer/HMAC authentication. The gateway's own origin is in the
 *  allowed set, so echoing it back is the form that works. */
function originFor(url: string): string {
  const scheme = url.indexOf('://')
  if (scheme === -1) return '<gateway-url>'
  const afterScheme = url.slice(scheme + 3)
  const path = afterScheme.indexOf('/')
  return url.slice(0, scheme + 3) + (path === -1 ? afterScheme : afterScheme.slice(0, path))
}

/** The curl a caller would run. `<token>` is a placeholder on purpose — the real
 *  secret is never recoverable from this page. */
function curlFor(url: string, sessionKey: string, message: string): string {
  const target = url || '<gateway-url>/api/hooks/agent'
  const body = [
    '{',
    `    "message": ${JSON.stringify(message)},`,
    `    "sessionKey": ${JSON.stringify(sessionKey)},`,
    '    "name": "My Bot",',
    '    "deliver": true',
    '  }',
  ].join('\n')
  return [
    `curl -X POST ${shellQuote(target)}`,
    "  -H 'Authorization: Bearer <token>'",
    `  -H ${shellQuote(`Origin: ${originFor(target)}`)}`,
    "  -H 'Content-Type: application/json'",
    `  -d ${shellQuote(body)}`,
  ].join(' \\\n')
}

/** Which request example a pane shows. A token that requires signatures cannot
 *  be called with the bearer-only form at all, so the example follows the mode
 *  rather than presenting a snippet that would be rejected with 401. */
export type ExampleMode = 'signed' | 'bearer'

/** Runnable signing snippet. The body is held in one shell variable and sent
 *  with `--data-raw`, because the signature covers the RAW bytes — re-formatting
 *  the JSON between signing and sending is the one mistake that makes a
 *  correct-looking implementation always fail. */
function signedCurlFor(
  url: string, sessionKey: string, message: string, windowSeconds: number,
): string {
  const target = url || '<gateway-url>/api/hooks/agent'
  const body = JSON.stringify({ message, sessionKey, name: 'My Bot', deliver: true })
  return [
    '# Both secrets were shown once, when the token was generated.',
    "TOKEN='kc_whk_…'      # bearer token — proves who is calling",
    "SECRET='kc_whs_…'     # signing secret — proves the body was not tampered with",
    '',
    `BODY=${shellQuote(body)}`,
    'TS=$(date +%s)',
    '# The signed string is exactly "<timestamp>.<raw body>".',
    `SIG=$(printf '%s.%s' "$TS" "$BODY" \\`,
    '  | openssl dgst -sha256 -hmac "$SECRET" -hex | sed \'s/^.* //\')',
    '',
    `curl -X POST ${shellQuote(target)} \\`,
    '  -H "Authorization: Bearer $TOKEN" \\',
    `  -H ${shellQuote(`Origin: ${originFor(target)}`)} \\`,
    '  -H "X-KiroCrew-Timestamp: $TS" \\',
    '  -H "X-KiroCrew-Signature: sha256=$SIG" \\',
    "  -H 'Content-Type: application/json' \\",
    '  --data-raw "$BODY"',
    '',
    `# TS must be within ${windowSeconds} seconds of gateway time, and each`,
    '# signature is accepted only once per gateway process — a captured request',
    '# cannot be replayed inside the window unless the gateway restarts first.',
  ].join('\n')
}

export function exampleFor(
  mode: ExampleMode, url: string, sessionKey: string, message: string, windowSeconds: number,
): string {
  return mode === 'signed'
    ? signedCurlFor(url, sessionKey, message, windowSeconds)
    : curlFor(url, sessionKey, message)
}

/* ── Settings > Webhooks: ready examples for a connection's token ── */

/** The programs a connection's result step has an example for. */
export type SenderExample = 'curl' | 'tampermonkey' | 'python'

/** Tab names, in tab order: program names, the same in every language. */
export const SENDER_EXAMPLES: readonly { key: SenderExample; label: string }[] = [
  { key: 'curl', label: 'curl' },
  { key: 'tampermonkey', label: 'Tampermonkey' },
  { key: 'python', label: 'Python' },
]

function hostOf(url: string): string {
  try { return new URL(url).hostname } catch { return '127.0.0.1' }
}

function curlSender(url: string, token: string): string {
  return [
    `curl -X POST ${shellQuote(url)}`,
    `  -H ${shellQuote(`Authorization: Bearer ${token}`)}`,
    `  -H ${shellQuote(`Origin: ${originFor(url)}`)}`,
    "  -H 'Content-Type: text/plain'",
    "  --data-binary 'Hello from my script'",
  ].join(' \\\n')
}

/** What the person chooses in the script's menu to give it the token. */
export const USERSCRIPT_TOKEN_COMMAND = 'Set Kiro Crew token'

/** The recipe of the bundled docs (`kiro_crew/docs/inbound-webhooks.md`) with this
 *  gateway's address. It asks for the token instead of holding it, because a script is
 *  easy to share by accident. `Origin` is the gateway's own: a browser extension's own
 *  origin is refused before the token is read (see `originFor`). */
function tampermonkeySender(url: string): string {
  return `// ==UserScript==
// @name         Send selection to Kiro Crew
// @match        https://github.com/*
// @grant        GM_xmlhttpRequest
// @grant        GM_registerMenuCommand
// @grant        GM_getValue
// @grant        GM_setValue
// @connect      ${hostOf(url)}
// ==/UserScript==

(function () {
  'use strict'
  const CREW = '${originFor(url)}'

  GM_registerMenuCommand('${USERSCRIPT_TOKEN_COMMAND}', () => {
    const token = prompt('Paste the connection token')
    if (token) GM_setValue('token', token.trim())
  })

  GM_registerMenuCommand('Send selection to Kiro Crew', () => {
    GM_xmlhttpRequest({
      method: 'POST',
      url: \`\${CREW}/api/hooks/send\`,
      headers: {
        Authorization: \`Bearer \${GM_getValue('token', '')}\`,
        'Content-Type': 'application/json',
        Origin: CREW,
      },
      data: JSON.stringify({ message: \`From \${location.href}\\n\\n\${getSelection()}\` }),
      onload: (r) => alert(r.status === 202 ? 'Sent' : \`Not sent: \${r.status} \${r.responseText}\`),
      onerror: () => alert('Kiro Crew did not answer'),
    })
  })
})()`
}

function pythonSender(url: string, token: string): string {
  return [
    'import urllib.request',
    '',
    'request = urllib.request.Request(',
    `    ${JSON.stringify(url)},`,
    '    data="Hello from my script".encode(),',
    '    headers={',
    `        "Authorization": ${JSON.stringify(`Bearer ${token}`)},`,
    `        "Origin": ${JSON.stringify(originFor(url))},`,
    '        "Content-Type": "text/plain",',
    '    },',
    ')',
    'with urllib.request.urlopen(request) as response:',
    '    print(response.status)  # 202 when the message was taken',
  ].join('\n')
}

/** A complete program that sends one message: with *token* in it, except the userscript. */
export function senderExample(kind: SenderExample, url: string, token: string): string {
  if (kind === 'curl') return curlSender(url, token)
  return kind === 'python' ? pythonSender(url, token) : tampermonkeySender(url)
}
