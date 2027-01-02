/**
 * Evidence for Mochi's approval-card exact-trust label (#4462, #12371).
 *
 * THE PROBLEM (original): Mochi carried a duplicate of the dashboard's
 * `truncateCommandLabel` with a 30-char budget that rendered two different
 * commands as the SAME label. Fixed in PR #4393 (Mochi sibling).
 *
 * THE PROBLEM (#12371): Both surfaces wrapped the command in the catalog's own
 * locale quote pair, so a command ending in a straight quote doubled the closing
 * mark. Fixed by removing the delimiters from the catalog and rendering the
 * command in a monospace code chip (the chip is the visual boundary).
 *
 * The scene mounts the REAL ChatPanel Bubble, which parses a real
 * `__approval__` payload and calls the REAL `truncateCommandLabel`, against
 * Mochi's real theme (applyTheme() from shared/themes.ts). Nothing
 * re-implements the card or its strings. The line above the card is harness
 * chrome, labelled as such, so each frame shows which command produced the label.
 *
 *   ?cmd=api_config|api_secrets|spaced|quoted
 *   ?scene=history  the REAL ChatPanel with a stored chat
 */
import { createRoot } from 'react-dom/client'

import { initI18n } from '../src/i18n'
import { applyTheme } from '../src/apps/mochi/src/shared/themes'
import '../src/index.css'

/** Commands shaped like the ones in the customer report (#4436): a shared long
 *  prefix — repo slug and `contents/` segment — so the old 30-char budget
 *  truncated both to the same string. */
const COMMANDS = {
  api_config: 'gh api repos/owner/some-repository/contents/config.json --jq .sha',
  api_secrets: 'gh api repos/owner/some-repository/contents/secrets.json --jq .sha',
  // A quoted argument carrying a RUN of whitespace (#4700). The row grants an
  // exact-STRING match, and HTML collapses runs by default, so without
  // `whiteSpace: 'pre-wrap'` this renders as the one-space command while
  // granting the two-space one. Only a real browser shows it: the DOM text is
  // exact either way.
  spaced: 'grep -r "two  spaces" /path/to/dir',
  // A command ending in a straight double-quote (#12371). Before the catalog
  // delimiter change the label read Trust "…*.tsx"" — the catalog's closing
  // mark immediately after the command's own. The code chip is the new boundary.
  quoted: 'grep -r "two  spaces" /path/to/dir --include="*.tsx"',
} as const

const params = new URLSearchParams(location.search)
const key = (params.get('cmd') ?? 'api_config') as keyof typeof COMMANDS
const cmd = COMMANDS[key] ?? COMMANDS.api_config

document.documentElement.setAttribute('data-theme', 'kiro-dark')
applyTheme()
initI18n('en')

/** A permission frame as ChatPanel stores it: `__approval__` + the payload the
 *  approval route writes. fullCommand/baseCommand are what unlock the scoped
 *  trust rows whose exact-command label is under test; toolInput is included
 *  because real execute_bash frames carry it and the card renders it above the
 *  trust rows — omitting it would photograph a card shape the product never
 *  produces. `trustGrantable` is the server's proof that a standing grant can be
 *  recorded: the card withholds EVERY trust control without it (#5400/#5434),
 *  so a payload missing it photographs a card with no trust rows at all. */
const message = {
  id: 'cap-1',
  role: 'assistant' as const,
  content: '__approval__' + JSON.stringify({
    id: 'req-1',
    tool: 'execute_bash',
    toolInput: JSON.stringify({ command: cmd }),
    fullCommand: cmd,
    // The command's OWN binary, not a hard-coded one: the card renders a family
    // row beside the exact row ("Trust all gh commands"), and a base that does
    // not match the request photographs a card the product never produces --
    // a cold reader cannot connect the two rows and refuses both.
    baseCommand: cmd.split(/\s+/)[0],
    trustGrantable: true,
  }),
  timestamp: Date.now(),
}

const history = params.get('scene') === 'history'
if (history) {
  const row = (role: string, content: string, ago: number) => ({ role, content, ts: new Date(Date.now() - ago * 60_000).toISOString() })
  const messages = [row('user', 'Which day is the release?', 12), row('assistant', 'Thursday.', 12), row('user', 'Who writes the notes?', 3), row('assistant', 'Dana does.', 3)]
  const realFetch = window.fetch.bind(window)
  window.fetch = async (input, init) => {
    const { pathname } = new URL(input instanceof Request ? input.url : String(input), location.href)
    if (!pathname.startsWith('/api/')) return realFetch(input, init)
    return Response.json(pathname === '/api/chat/slots/mochi' ? { messages } : { state: 'idle' })
  }
  // A socket that opens and stays silent, or the panel says that Kiro Crew is disconnected.
  class QuietSocket { onopen = () => {}; send() {} close() {} constructor() { queueMicrotask(() => this.onopen()) } }
  window.WebSocket = QuietSocket as unknown as typeof WebSocket
}
// Loaded after the stand-ins above: the panel's modules open their socket on import.
const { Bubble, ChatPanel } = await import('../src/apps/mochi/src/renderer/ChatPanel')

/** 320 = BASE_PANEL_WIDTH (mochiApi.ts): the shipped chat column. The label is a
 *  width-sensitive change, so the evidence must render at the width the product
 *  actually has — padding is inside the 320 so the content box matches. */
createRoot(document.getElementById('root')!).render(history ? (
  <div data-capture-root style={{ background: 'var(--bg)', color: 'var(--text)', width: 320, height: 420, display: 'flex' }}><ChatPanel /></div>
) : (
  <div data-capture-root style={{ background: 'var(--bg)', color: 'var(--text)', padding: 12, width: 320, boxSizing: 'border-box', display: 'flex', flexDirection: 'column', gap: 10 }}>
    {/* Harness chrome: names the command whose label is under test.
        whiteSpace:'pre-wrap' for the same reason the row under test carries it —
        a chrome line that collapses a run the row keeps makes the two disagree
        in the frame, and a reader cannot tell which one is wrong. */}
    <div style={{ fontSize: 11, color: 'var(--text-muted)', fontFamily: 'monospace', wordBreak: 'break-all', whiteSpace: 'pre-wrap' }}>
      <span>the agent wants to run: </span>{cmd}
    </div>
    <Bubble message={message} animate={false} />
  </div>
))
