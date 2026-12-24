/** The REAL import card after a Replace that switched off two MCP servers. Only the server's answers are example data; the page picks a file and
 *  presses Import itself. */
import { createRoot } from 'react-dom/client'
import PortabilityTab from '../src/pages/overview/PortabilityTab'
import { initI18n } from '../src/i18n/all'
import '../src/index.css'

document.documentElement.setAttribute('data-theme', 'kiro-dark')
await initI18n('en')

window.fetch = async input => new Response(JSON.stringify(
  String(input).includes('preview')
    ? { ok: true, manifest: { version: 1, created_at: '2026-01-01T00:00:00Z', hostname: 'example', user: 'example', contents: { crons: 4 } } }
    : { ok: true, summary: { items: ['full replace'], switched_off_mcp_servers: ['github', 'team-notes'] } },
), { status: 200 })

createRoot(document.getElementById('root')!).render(
  <div data-capture-root className="min-h-screen bg-bg text-text p-8">
    <PortabilityTab />
  </div>,
)

let picked = false
let asked = false
const timer = setInterval(() => {
  const input = document.querySelector<HTMLInputElement>('input[type="file"]')
  if (input && !picked) {
    picked = true
    const files = new DataTransfer()
    files.items.add(new File(['PK'], 'export.zip'))
    input.files = files.files
    input.dispatchEvent(new Event('change', { bubbles: true }))
    return
  }
  const button = (text: string) => [...document.querySelectorAll('button')]
    .filter(b => b.textContent?.trim() === text && !b.disabled)
  // Choose Replace, press Import, then confirm it in the dialog.
  const replace = [...document.querySelectorAll('[role="option"]')].find(o => o.textContent?.trim() === 'Replace')
  if (!picked || !button('Import').length) return
  if (!asked) {
    if (replace) (replace as HTMLElement).click()
    else if (button('Replace').length) {
      asked = true
      button('Import')[0].click()
    } else button('Merge')[0]?.click()
    return
  }
  if (button('Import').length > 1) {
    clearInterval(timer)
    button('Import').at(-1)?.click()
  }
}, 50)
