/**
 * The side panel, AppHost and SessionControlHost load with their first mount
 * (LazySidePanel, LazyAppHost, LazySessionControlHost). Until the chunk lands
 * each shows a stand-in in the place and at the size of what it replaces, and
 * then renders the real component with the same props. The bell's note feedback
 * parts (LazyNoteFeedback) show nothing until their chunk lands.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'

vi.mock('../pages/chat/SidePanel', () => ({
  default: ({ slot }: { slot: string }) => <div data-testid="side-panel-root" data-slot={slot} />,
}))
vi.mock('../components/settingRef/SettingRef', () => ({
  SettingRef: ({ configKey }: { configKey: string }) => <span data-testid="setting-ref" data-key={configKey} />,
}))
vi.mock('../components/AppHost', () => ({
  default: ({ app }: { app: { name: string } | null }) => <div data-testid="app-host" data-app={app?.name ?? ''} />,
}))
vi.mock('../components/SessionControlHost', () => ({
  default: ({ control }: { control: { label: string } }) => <div data-testid="session-control" data-label={control.label} />,
}))
vi.mock('../components/notifications/NoteFeedback', () => ({
  NoteFeedbackRow: ({ n, className }: { n: { ts: string }; className?: string }) => <div data-testid="note-feedback-row" data-ts={n.ts} className={className} />,
  NoteRuleTag: ({ n }: { n: { ts: string } }) => <div data-testid="note-rule-tag" data-ts={n.ts} />,
  NoteFeedbackReadError: ({ tagged }: { tagged?: boolean }) => <div data-testid="note-feedback-read-error" data-tagged={String(tagged)} />,
}))

import LazySidePanel from '../pages/chat/LazySidePanel'
import LazyAppHost from '../components/LazyAppHost'
import { SettingRef as LazySettingRef } from '../components/settingRef/LazySettingRef'
import LazySessionControlHost from '../components/LazySessionControlHost'
import { NoteFeedbackReadError, NoteFeedbackRow, NoteRuleTag } from '../components/notifications/LazyNoteFeedback'
import type { AppHostProps } from '../components/AppHost'
import type { SessionControlHostProps } from '../components/SessionControlHost'
import type { Notification } from '../types'

afterEach(cleanup)

type SidePanelProps = Parameters<typeof LazySidePanel>[0]
const panelProps = (over: Partial<SidePanelProps> = {}) => ({
  tabsCtl: {} as SidePanelProps['tabsCtl'],
  slot: 'chat-1',
  onFileSave: async () => {},
  canDockBottom: false,
  ...over,
}) as SidePanelProps

describe('LazySidePanel', () => {
  it('stands at the panel width with a skeleton, then renders the panel', async () => {
    render(<LazySidePanel {...panelProps({ fillWidth: 512 })} />)
    const frame = screen.getByTestId('side-panel-loading')
    expect(frame.style.width).toBe('512px')
    expect(frame.querySelector('[data-slot="skeleton"]')).not.toBeNull()
    // Waits across LazySidePanel's lazyRetry import of SidePanel.
    expect((await screen.findByTestId('side-panel-root', {}, { timeout: 5000 })).dataset.slot).toBe('chat-1')
    expect(screen.queryByTestId('side-panel-loading')).toBeNull()
  })

  it('draws no stand-in for a hidden panel', async () => {
    // A cold module: the test above already loaded the panel's chunk in this one.
    vi.resetModules()
    const { default: ColdSidePanel } = await import('../pages/chat/LazySidePanel')
    render(<ColdSidePanel {...panelProps({ panelHidden: true, slot: 'chat-2' })} />)
    expect(screen.queryByTestId('side-panel-loading')).toBeNull()
    // Waits across LazySidePanel's lazyRetry import of SidePanel.
    expect((await screen.findByTestId('side-panel-root', {}, { timeout: 5000 })).dataset.slot).toBe('chat-2')
  })
})

describe('LazyAppHost', () => {
  it('renders AppHost with the same props', async () => {
    const app = { name: 'notes', displayName: 'Notes', enabled: true, manifest: { ui: { entry: 'index.mjs' } } } as unknown as AppHostProps['app']
    render(<LazyAppHost app={app} sessionKey="dashboard:ui" />)
    // Waits across LazyAppHost's lazyRetry import of AppHost.
    expect((await screen.findByTestId('app-host', {}, { timeout: 5000 })).dataset.app).toBe('notes')
  })
})

describe('LazySessionControlHost', () => {
  const props = (anchorRect: DOMRect | null) => ({
    control: { key: 'k', label: 'Timer' },
    session: { sessionKey: 's' },
    anchorRect,
    onClose: () => {},
  }) as unknown as SessionControlHostProps

  it('opens its popover with the loading line, then renders the control', async () => {
    render(<LazySessionControlHost {...props(new DOMRect(40, 500, 20, 20))} />)
    const stand = screen.getByTestId('session-control-loading')
    expect(stand.textContent).toContain('Timer')
    // Waits across LazySessionControlHost's lazyRetry import of SessionControlHost.
    expect((await screen.findByTestId('session-control', {}, { timeout: 5000 })).dataset.label).toBe('Timer')
    expect(screen.queryByTestId('session-control-loading')).toBeNull()
  })

  it('draws no popover without an anchor', async () => {
    // A cold module: the test above already loaded the control host's chunk in this one.
    vi.resetModules()
    const { default: ColdControlHost } = await import('../components/LazySessionControlHost')
    render(<ColdControlHost {...props(null)} />)
    expect(screen.queryByTestId('session-control-loading')).toBeNull()
    // Waits across LazySessionControlHost's lazyRetry import of SessionControlHost.
    await screen.findByTestId('session-control', {}, { timeout: 5000 })
  })
})

describe('LazySettingRef', () => {
  it('shows the key as plain code, then the setting chip', async () => {
    render(<LazySettingRef configKey="dashboard.browser_local_origins" />)
    expect(screen.getByText('dashboard.browser_local_origins').tagName).toBe('CODE')
    // Waits across LazySettingRef's lazyRetry import of SettingRef.
    expect((await screen.findByTestId('setting-ref', {}, { timeout: 5000 })).dataset.key).toBe('dashboard.browser_local_origins')
  })
})

describe('LazyNoteFeedback', () => {
  it('renders the answer row with the same props once its chunk lands', async () => {
    const n = { ts: '2026-12-17T00:00:00+00:00' } as unknown as Notification
    render(<NoteFeedbackRow n={n} className="mt-4" />)
    // Waits across LazyNoteFeedback's lazyRetry import of NoteFeedback.
    const row = await screen.findByTestId('note-feedback-row', {}, { timeout: 5000 })
    expect(row.dataset.ts).toBe(n.ts)
    expect(row.className).toBe('mt-4')
  })

  // One part per test: parts rendered together here can resolve to the
  // unmocked module.
  it('renders the rule tag with the same props once its chunk lands', async () => {
    const n = { ts: '2026-12-17T00:00:00+00:00' } as unknown as Notification
    render(<NoteRuleTag n={n} />)
    expect((await screen.findByTestId('note-rule-tag', {}, { timeout: 5000 })).dataset.ts).toBe(n.ts)
  })

  it('renders the read-failure notice with the same props once its chunk lands', async () => {
    render(<NoteFeedbackReadError tagged />)
    expect((await screen.findByTestId('note-feedback-read-error', {}, { timeout: 5000 })).dataset.tagged).toBe('true')
  })
})
