/**
 * Isolated capture entry for the session header's Slack chips in a narrow row.
 *
 * Renders the REAL `SlackThreadLink` and header `CodeChannelBadge` inside rows
 * that carry the header's `@container/chathead`, at a narrow and a wide width,
 * against the real stylesheet, theme tokens and i18n catalog. In the narrow row
 * each chip shows the Slack mark alone, centered; in the wider rows its words
 * show whole (a long code channel name only in the widest).
 *
 * Query: ?theme=dark|light
 */
import type { ReactNode } from 'react'
import { createRoot } from 'react-dom/client'

import { CodeChannelBadge, SlackThreadLink } from '../src/components/CodeChannelBadge'
import { initI18n } from '../src/i18n/all'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const THREAD = { slack_linked: true, slack_channel: 'C0THREAD1', slack_thread_ts: '1700000000.000001' }
const PAUSED = { ...THREAD, links: [{ channel: 'slack', label: 'Slack', target: '…0001', direction: 'out' as const, live: true, paused: true }] }
const CHANNEL = { channel_name: 'fix-login', status: 'active' as const, web_url: 'https://slack.com/app_redirect?channel=C0CODE1&team=T0TEAM1' }
const LONG_CHANNEL = { ...CHANNEL, channel_name: 'incident-2026-login-regression-on-staging-eu-west' }
const ARCHIVED = { ...CHANNEL, status: 'archived' as const }

function Row({ width, children }: { width: string; children: ReactNode }) {
  return (
    <div className="@container/chathead flex items-center gap-2 border-b border-border bg-bg px-3 py-2" style={{ width }}>
      <span className="min-w-0 truncate text-sm text-text">Investigate the login regression on staging</span>
      <div className="flex shrink-0 grow items-center justify-end">{children}</div>
      {/* Stand-ins for the header's trailing controls (Pop out, panel, split). */}
      <div className="ml-auto flex shrink-0 items-center gap-1.5" aria-hidden="true">
        {[0, 1, 2].map(i => <span key={i} className="h-7 w-7 rounded-md bg-bg-hover" />)}
      </div>
    </div>
  )
}

function App() {
  return (
    <div className="flex flex-col gap-3 p-4 bg-bg-elevated" data-testid="capture-root">
      {['30rem', '48rem', '66rem'].map(width => (
        <div key={width} className="flex flex-col gap-1">
          <Row width={width}><SlackThreadLink slot={THREAD} /></Row>
          <Row width={width}><SlackThreadLink slot={PAUSED} /></Row>
          <Row width={width}><CodeChannelBadge info={CHANNEL} variant="header" /></Row>
          <Row width={width}><CodeChannelBadge info={LONG_CHANNEL} variant="header" /></Row>
          <Row width={width}><CodeChannelBadge info={ARCHIVED} variant="header" /></Row>
        </div>
      ))}
    </div>
  )
}

async function mount() {
  await initI18n()
  createRoot(document.getElementById('root')!).render(<App />)
}

void mount()
