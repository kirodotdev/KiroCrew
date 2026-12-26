/**
 * Evidence for the destructive-confirm operand quoting (#4657, #4676).
 *
 * THE PROBLEM: destructive confirm prompts interpolate a user-supplied
 * name BARE — `Reset {{name}}?` and `Delete {{file}}?` — so a name that
 * happens to be an ordinary word blends into the sentence: a pet named
 * "Everything" produced "Reset Everything?" and the reader cannot tell where
 * the name ends and the question resumes. #4677 quoted the two title-level
 * prompts; #4676 finishes the class.
 *
 * The scene (?scene=mochi-reset) mounts the REAL ChatPanel. The pet name comes
 * through the REAL config path (`getMochiConfig` → `resolvePetName`): the
 * harness only stubs the `/api/apps/mochi/settings` HTTP response so the pet is
 * named "Everything", the ordinary word that makes the defect legible. The
 * Playwright driver then opens the real context menu and clicks the real Reset
 * item, so the dialog photographed is the shipped one — markup, strings, and
 * interpolation all production code.
 */
import { createRoot } from 'react-dom/client'

import { initI18n } from '../src/i18n'
import { applyFallbackTheme } from '../src/apps/mochi/src/shared/themes'
import '../src/index.css'

/** The ordinary-word name that makes the bare-operand defect legible: the
 *  before-frame reads "Reset Everything?" — indistinguishable from a sentence
 *  about resetting everything. */
const PET_NAME = 'Everything'

document.documentElement.setAttribute('data-theme', 'kiro-dark')
applyFallbackTheme()
initI18n('en')

// Stub ONLY the settings read the pet-name path goes through; every other
// request keeps its real behaviour (and simply fails harmlessly on the
// capture server — the renderer guards every bridge call).
const realFetch = window.fetch.bind(window)
window.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  if (url.includes('/api/apps/mochi/settings')) {
    return Promise.resolve(new Response(
      JSON.stringify({ activeAppearance: '', catPreset: null, petName: PET_NAME }),
      { status: 200, headers: { 'Content-Type': 'application/json' } },
    ))
  }
  // ?scene=mochi-history: a stored row in the server's shape, whose `ts` gives the time under it.
  if (location.search.includes('mochi-history') && url.endsWith('/api/chat/slots/mochi')) return Promise.resolve(Response.json({ messages: [{ role: 'user', content: 'Summarize my open tasks', ts: new Date(Date.now() - 300_000).toISOString() }] }))
  return realFetch(input, init)
}) as typeof window.fetch
// ChatPanel is imported lazily so the fetch stub is installed before any of
// its mount-time effects run.
const { ChatPanel } = await import('../src/apps/mochi/src/renderer/ChatPanel')
createRoot(document.getElementById('root')!).render(
  <div data-capture-root style={{ width: 420, height: 480, background: 'var(--bg)', color: 'var(--text)' }}>
    <ChatPanel />
  </div>,
)
