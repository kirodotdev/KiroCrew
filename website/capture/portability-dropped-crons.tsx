/** The REAL import card after an import that dropped three cron jobs, two of them
 *  unnamed. Only the server's answers are example data; the page picks a file and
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
    : { ok: true, summary: { items: ['crons (merged)'], rejected_crons: ['nightly', '<unnamed>', '<unnamed>'] } },
), { status: 200 })

createRoot(document.getElementById('root')!).render(
  <div data-capture-root className="min-h-screen bg-bg text-text p-8">
    <PortabilityTab />
  </div>,
)

let picked = false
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
  const button = [...document.querySelectorAll('button')].find(b => b.textContent?.trim() === 'Import')
  if (picked && button && !button.disabled) {
    clearInterval(timer)
    button.click()
  }
}, 50)
