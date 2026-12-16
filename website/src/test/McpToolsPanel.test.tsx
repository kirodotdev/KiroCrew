import type { ReactNode } from 'react'
import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import McpToolsPanel, { SESSION_DOT_CLASS } from '../pages/chat/McpToolsPanel'

const servers = [{ name: 'slack-mcp', enabled: true }]
const toolsByServer = {
  'slack-mcp': { tools: ['post_message', 'delete_message', 'legacy'], disabledTools: ['legacy'] },
}

describe('McpToolsPanel', () => {
  it('renders the Tool Search mode line (deferred)', () => {
    render(
      <McpToolsPanel servers={servers} toolsByServer={toolsByServer} loaded={new Set()} toolSearchOn={true} loading={false} />,
    )
    expect(screen.getByText('Tool Search · Deferred')).toBeInTheDocument()
  })

  it('labels the header count as enabled servers', () => {
    render(
      <McpToolsPanel
        servers={[
          { name: 'slack-mcp', enabled: true },
          { name: 'aws-mcp', enabled: true },
          { name: 'off-mcp', enabled: false },
        ]}
        toolsByServer={{}}
        loaded={new Set()}
        toolSearchOn={true}
        loading={false}
      />,
    )
    expect(screen.getByText('MCP Servers (2/3 enabled)')).toBeInTheDocument()
  })

  it('shows the bare header with no count while the server list is empty', () => {
    render(
      <McpToolsPanel servers={[]} toolsByServer={{}} loaded={new Set()} toolSearchOn={true} loading={true} />,
    )
    expect(screen.getByText('MCP Servers')).toBeInTheDocument()
    expect(screen.queryByText(/enabled\)/)).toBeNull()
  })

  it('shows a per-server loaded/total count and marks each tool loaded / deferred / disabled', () => {
    const loaded = new Set(['slack-mcp::post_message'])
    render(
      <McpToolsPanel servers={servers} toolsByServer={toolsByServer} loaded={loaded} toolSearchOn={true} loading={false} />,
    )
    // 1 of 2 loadable loaded (legacy is disabled → excluded from the denominator;
    // delete_message deferred; post_message loaded)
    expect(screen.getByText('1/2')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /slack-mcp/ }))
    expect(screen.getByText('post_message')).toBeInTheDocument()
    expect(screen.getByTitle('Loaded this session')).toBeInTheDocument()
    expect(screen.getByTitle('Deferred')).toBeInTheDocument()
    expect(screen.getByTitle('Disabled')).toBeInTheDocument()
  })

  // #10320: with no session report the config-only `enabled` flag must not read as `ok`.
  it('marks a configured server no-report when no session report has arrived', () => {
    render(
      <McpToolsPanel
        servers={[{ name: 'slack-mcp', enabled: true }, { name: 'off-mcp', enabled: false }]}
        toolsByServer={toolsByServer}
        loaded={new Set()}
        toolSearchOn={true}
        loading={false}
      />,
    )
    const dot = (name: string) =>
      screen.getByRole('button', { name: new RegExp(name) }).querySelector('span.rounded-full')!
    expect(dot('slack-mcp').className).not.toContain('bg-ok')
    expect(dot('slack-mcp').className).toContain(SESSION_DOT_CLASS.no_report)
    expect(dot('off-mcp').className).toContain('bg-muted')
  })

  it('names the no-report ring in the dot tooltip, and leaves a disabled dot untitled', () => {
    render(
      <McpToolsPanel
        servers={[{ name: 'slack-mcp', enabled: true }, { name: 'off-mcp', enabled: false }]}
        toolsByServer={toolsByServer}
        loaded={new Set()}
        toolSearchOn={true}
        loading={false}
        sessionReport={null}
      />,
    )
    const dot = (name: string) =>
      screen.getByRole('button', { name: new RegExp(name) }).querySelector('span.rounded-full')!
    expect(dot('slack-mcp')).toHaveAttribute('title', 'No report from this session yet')
    // The disabled row's filled dot means "disabled"; a report caption would contradict it.
    expect(dot('off-mcp')).not.toHaveAttribute('title')
  })

  it('keys the no-report ring in the legend at the row size, and lists no other session state', () => {
    render(
      <McpToolsPanel
        servers={[{ name: 'slack-mcp', enabled: true }, { name: 'off-mcp', enabled: false }]}
        toolsByServer={toolsByServer}
        loaded={new Set()}
        toolSearchOn={true}
        loading={false}
        sessionReport={null}
      />,
    )
    const swatch = screen.getByText('No report from this session yet').querySelector('span.rounded-full')!
    expect(swatch).toHaveClass('w-1.5', 'h-1.5', ...SESSION_DOT_CLASS.no_report.split(' '))
    expect(screen.queryByText('Started in this session')).toBeNull()
    expect(screen.queryByText('Failed to start in this session')).toBeNull()
    expect(screen.queryByText('Waiting for authorization')).toBeNull()
  })

  it('draws no session legend when no report exists and every server is disabled', () => {
    render(
      <McpToolsPanel
        servers={[{ name: 'off-mcp', enabled: false }]}
        toolsByServer={toolsByServer}
        loaded={new Set()}
        toolSearchOn={true}
        loading={false}
        sessionReport={null}
      />,
    )
    // No row draws the ring here, so a key for it would name a mark that is not on screen.
    expect(screen.queryByText('No report from this session yet')).toBeNull()
  })

  it('marks every non-disabled tool active when tool search is off', () => {
    render(
      <McpToolsPanel servers={servers} toolsByServer={toolsByServer} loaded={new Set()} toolSearchOn={false} loading={false} />,
    )
    expect(screen.getByText('Tool Search · Fully loaded')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /slack-mcp/ }))
    expect(screen.getAllByTitle('Loaded this session').length).toBe(2)
    expect(screen.getByTitle('Disabled')).toBeInTheDocument()
  })

  it('tells the user to start a new session for a server that had no credentials', () => {
    const report = {
      configured: [],
      ready: [],
      failed: ['aws-mcp', 'slack-mcp'],
      awaiting_auth: [],
      failures: { 'aws-mcp': 'No AWS credentials available', 'slack-mcp': 'spawn ENOENT' },
      restart_to_load: ['aws-mcp'],
    }
    render(
      <McpToolsPanel
        servers={[{ name: 'aws-mcp', enabled: true }, { name: 'slack-mcp', enabled: true }]}
        toolsByServer={{}}
        loaded={new Set()}
        toolSearchOn={false}
        loading={false}
        sessionReport={report}
      />,
    )
    const hints = screen.getAllByText(/start a new session to load/)
    expect(hints).toHaveLength(1)
    expect(hints[0].textContent).toContain('aws-mcp')
  })

  it('gives no credential hint to a server listed only because its config changed', () => {
    const report = {
      configured: [],
      ready: [],
      failed: ['slack-mcp'],
      awaiting_auth: [],
      failures: { 'slack-mcp': 'spawn ENOENT' },
      restart_to_load: ['slack-mcp'],
      reload_pending: ['slack-mcp'],
    }
    render(
      <McpToolsPanel
        servers={[{ name: 'slack-mcp', enabled: true }]}
        toolsByServer={{}}
        loaded={new Set()}
        toolSearchOn={false}
        loading={false}
        sessionReport={report}
      />,
    )
    expect(screen.queryByText(/start a new session to load/)).not.toBeInTheDocument()
  })

  it('shows no restart hint when an older gateway sends no restart list', () => {
    const report = {
      configured: [],
      ready: [],
      failed: ['aws-mcp'],
      awaiting_auth: [],
      failures: { 'aws-mcp': 'No AWS credentials available' },
    }
    render(
      <McpToolsPanel
        servers={[{ name: 'aws-mcp', enabled: true }]}
        toolsByServer={{}}
        loaded={new Set()}
        toolSearchOn={false}
        loading={false}
        sessionReport={report}
      />,
    )
    expect(screen.queryByText(/start a new session to load/)).toBeNull()
  })

  it.each([
    ['in no bucket', []],
    ['also listed as failed by an older gateway', ['gh']],
  ])('draws a host-disabled server with the muted switched-off ring (%s)', (_case, failed) => {
    const report = {
      configured: [],
      ready: ['other-mcp'],
      failed,
      awaiting_auth: [],
      failures: {},
      states: { disabled: ['gh'] },
    }
    render(
      <McpToolsPanel
        servers={[{ name: 'gh', enabled: true }, { name: 'other-mcp', enabled: true }]}
        toolsByServer={{}}
        loaded={new Set()}
        toolSearchOn={false}
        loading={false}
        sessionReport={report}
      />,
    )
    const dot = screen.getByRole('button', { name: /gh/ }).querySelector('span.rounded-full')!
    expect(dot).toHaveAttribute('title', 'Switched off')
    expect(dot).toHaveClass('border-2', 'border-muted')
    expect(dot).not.toHaveClass('border-danger')
    expect(dot).not.toHaveClass('border-dashed')
  })

  it('keeps Sign in on a host-disabled server that waits for a sign-in', () => {
    const renderSignIn = vi.fn((name: string) => <span data-testid="sign-in-control">{name}</span>)
    render(
      <McpToolsPanel
        servers={[{ name: 'gh', enabled: true }]}
        toolsByServer={{}}
        loaded={new Set()}
        toolSearchOn={false}
        loading={false}
        sessionReport={{
          configured: [],
          ready: [],
          failed: [],
          awaiting_auth: ['gh'],
          failures: {},
          sign_in_by_name: true,
          states: { disabled: ['gh'] },
        }}
        renderSignIn={renderSignIn}
      />,
    )
    expect(screen.getAllByTestId('sign-in-control').map(el => el.textContent)).toEqual(['gh'])
  })

  // A server waiting for a sign-in gets a way in for as long as it waits: the chat
  // notice naming it shows once per gateway run.
  describe('Sign in on a server waiting for a sign-in', () => {
    const waiting = (signInByName?: boolean) => ({
      configured: [],
      ready: ['other-mcp'],
      failed: [],
      awaiting_auth: ['entra-mcp'],
      failures: {},
      ...(signInByName === undefined ? {} : { sign_in_by_name: signInByName }),
    })
    const renderPanel = (report: ReturnType<typeof waiting>, renderSignIn?: (name: string) => ReactNode, loading = false) =>
      render(
        <McpToolsPanel
          servers={loading ? [] : [{ name: 'entra-mcp', enabled: true }, { name: 'other-mcp', enabled: true }]}
          toolsByServer={{}}
          loaded={new Set()}
          toolSearchOn={false}
          loading={loading}
          sessionReport={report}
          renderSignIn={renderSignIn}
        />,
      )
    const control = (name: string) => <span data-testid="sign-in-control">{name}</span>

    it("draws the host's Sign in control on the waiting server alone", () => {
      const renderSignIn = vi.fn(control)
      renderPanel(waiting(true), renderSignIn)
      expect(screen.getAllByTestId('sign-in-control').map(el => el.textContent)).toEqual(['entra-mcp'])
      expect(renderSignIn).toHaveBeenCalledWith('entra-mcp')
      expect(renderSignIn).not.toHaveBeenCalledWith('other-mcp')
    })

    it('draws Sign in for a waiting server absent from the configured list without counting it', () => {
      const renderSignIn = vi.fn(control)
      renderPanel({ ...waiting(true), awaiting_auth: ['entra-mcp', 'session-mcp', 'session-mcp'] }, renderSignIn)
      expect(screen.getAllByTestId('sign-in-control').map(el => el.textContent)).toEqual(['entra-mcp', 'session-mcp'])
      expect(screen.getByText('session-mcp', { selector: 'code' })).toBeInTheDocument()
      expect(renderSignIn).toHaveBeenCalledWith('session-mcp')
      expect(renderSignIn).not.toHaveBeenCalledWith('other-mcp')
      expect(screen.getByText('MCP Servers (2/2 enabled)')).toBeInTheDocument()
    })

    it.each([
      ['a session whose message starts nothing', waiting(false)],
      ['an older gateway that does not say', waiting()],
    ])('draws nothing on %s', (_label, report) => {
      renderPanel({ ...report, awaiting_auth: ['entra-mcp', 'session-mcp'] }, control)
      expect(screen.queryByTestId('sign-in-control')).toBeNull()
    })

    it('draws no row of its own for a waiting server while the configured list loads', () => {
      renderPanel(waiting(true), control, true)
      expect(screen.queryByTestId('sign-in-control')).toBeNull()
    })

    it('draws nothing where the host has no control to offer', () => {
      renderPanel(waiting(true))
      expect(screen.queryByTestId('sign-in-control')).toBeNull()
    })
  })
})
