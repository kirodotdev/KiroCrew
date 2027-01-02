/**
 * Settings ▸ Security ▸ How approvals work ▸ Approval modes: the full text of
 * every mode, at the anchor the chat menu's "View mode details" link opens.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { ApprovalModesSection } from '../pages/settings/SecurityPanelApprovalModes'

function renderAt(entry: string) {
  return render(<MemoryRouter initialEntries={[entry]}><ApprovalModesSection /></MemoryRouter>)
}

describe('ApprovalModesSection', () => {
  it('lists every mode with its full text, YOLO last and in red', () => {
    renderAt('/settings/security/approvalFlow')
    expect(screen.getByText('Approval modes')).toBeInTheDocument()
    const names = ['normal', 'trust_reads', 'approve_for_me', 'trust', 'yolo'].map(k => screen.getByTestId(`approval-modes-${k}`))
    expect(names[0]).toHaveTextContent('reads files, searches the web and runs read-only commands')
    expect(names[1]).toHaveTextContent('Sessions this chat starts use this mode too.')
    expect(within(names[2]).getAllByRole('listitem')).toHaveLength(5)
    expect(names[2]).not.toHaveTextContent('Blocked by Kiro Agent')
    expect(names[3]).toHaveTextContent('and about deny rules set to ask in Trust')
    expect(within(names[4]).getByRole('heading')).toHaveClass('text-danger')
  })

  it('carries the anchor the menu links to, and scrolls to it when the link lands', () => {
    const scroll = vi.fn()
    Element.prototype.scrollIntoView = scroll
    const { container, unmount } = renderAt('/settings/security/approvalFlow')
    expect(container.querySelector('#approval-modes')).not.toBeNull()
    expect(scroll).not.toHaveBeenCalled()
    unmount()
    renderAt('/settings/security/approvalFlow#approval-modes')
    expect(scroll).toHaveBeenCalledTimes(1)
  })
})
