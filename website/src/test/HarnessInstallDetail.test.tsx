/**
 * `HarnessInstallDetail`: Kiro CLI gets the platform install commands and its
 * setup page; any other harness shows the probe's own command.
 */
import { screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { HarnessInstallDetail, KIRO_CLI_INSTALL_DOCS_URL } from '../components/agentHarness'
import { renderWithProviders } from './helpers'
import { probe } from './KiroPrerequisiteGateTestUtils'

describe('HarnessInstallDetail', () => {
  it('shows Kiro CLI the install command for the gateway platform and its setup page', () => {
    renderWithProviders(
      <HarnessInstallDetail
        value="kiro"
        name="Kiro CLI"
        probe={probe({ id: 'kiro', installed: 'missing', install_command: '' })}
        prerequisite={{ platform: 'Linux', unzip_missing: false }}
      />,
    )
    expect(screen.getAllByText(/cli\.kiro\.dev\/install/).length).toBeGreaterThan(0)
    expect(screen.getAllByRole('link').map(a => a.getAttribute('href'))).toContain(KIRO_CLI_INSTALL_DOCS_URL)
  })

  it('shows another harness its own install command', () => {
    renderWithProviders(
      <HarnessInstallDetail
        value="claude"
        name="Claude Code"
        probe={probe({ id: 'claude', installed: 'missing', install_command: 'npm i -g claude-agent-acp' })}
      />,
    )
    expect(screen.getByText('npm i -g claude-agent-acp')).toBeInTheDocument()
    expect(screen.queryByTestId(/^install-tool-missing/)).toBeNull()
  })

  it('names the tool goose needs, and how to install it, above the goose command', () => {
    const command = 'curl -fsSL https://example.test/download_cli.sh | bash'
    renderWithProviders(
      <HarnessInstallDetail
        value="goose"
        name="goose"
        probe={probe({ id: 'goose', installed: 'missing', install_command: command, install_tool_missing: 'bzip2' })}
      />,
    )
    const tool = screen.getByTestId('install-tool-missing-bzip2')
    expect(tool).toHaveTextContent('First, install bzip2.')
    expect(tool).toHaveTextContent('ask its administrator to install bzip2')
    expect(screen.getByText('sudo apt install bzip2')).toBeInTheDocument()
    expect(screen.getByText('sudo dnf install bzip2')).toBeInTheDocument()
    expect(tool.compareDocumentPosition(screen.getByText(command))).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
  })
})
