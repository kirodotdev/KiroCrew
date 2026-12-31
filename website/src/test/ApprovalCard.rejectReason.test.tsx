import type { ComponentProps } from 'react'
import { describe, it, expect, vi, beforeEach } from 'vitest'

const menuRoots = vi.hoisted(() => ({ modal: [] as (boolean | undefined)[] }))
vi.mock('@radix-ui/react-dropdown-menu', async () => {
  const mock = await import('./__mocks__/@radix-ui/react-dropdown-menu')
  const { createElement } = await import('react')
  return {
    ...mock,
    Root: (props: ComponentProps<typeof mock.Root> & { modal?: boolean }) => {
      menuRoots.modal.push(props.modal)
      return createElement(mock.Root, props)
    },
  }
})
vi.mock('../hooks/useIsTouchDevice', () => ({ useIsTouchDevice: () => true }))

import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import ApprovalCard from '../components/ApprovalCard'
import { ApiError } from '../api/client'
import { i18nT } from '../i18n/t'

const REASON = () => i18nT('components.rejectDropdown.reason_placeholder')
const REMEMBER = () => i18nT('components.rejectDropdown.remember_this')

beforeEach(() => {
  menuRoots.modal.length = 0
})

function rejectFromMenu(reason: string) {
  fireEvent.click(screen.getByRole('button', { name: i18nT('components.chatInput.reject') }))
  fireEvent.change(screen.getByRole('textbox', { name: REASON() }), { target: { value: reason } })
  fireEvent.click(screen.getByRole('menuitem'))
}

describe('ApprovalCard reject reason (channel page)', () => {
  it('keeps the reject menu modal on touch', () => {
    render(<ApprovalCard title="Running: ls /tmp" toolInput="" showButtons takesReason onApprove={() => Promise.resolve({})} />)
    expect(menuRoots.modal.at(-1)).toBe(true)
  })

  it('keeps a submitted reason after a retryable failure but not a terminal refusal', async () => {
    const onApprove = vi.fn(() => Promise.reject(new Error('network')))
    const { unmount } = render(<ApprovalCard title="Running: ls /tmp" toolInput="" showButtons takesReason onApprove={onApprove} />)
    rejectFromMenu('read the docs folder')
    await screen.findByTestId('approval-card-failure')
    expect(screen.queryByRole('button', { name: i18nT('components.askAgent.ask_the_agent') })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.chatInput.reject') }))
    expect(screen.getByRole('textbox', { name: REASON() })).toHaveValue('read the docs folder')
    expect(screen.queryByRole('checkbox', { name: REMEMBER() })).toBeNull()
    unmount()

    const terminalApprove = vi.fn(() => Promise.reject(new ApiError(400, 'no pending approval')))
    render(<ApprovalCard title="Running: ls /tmp" toolInput="" showButtons takesReason onApprove={terminalApprove} />)
    rejectFromMenu('read the docs folder')
    await screen.findByTestId('approval-card-gone')
    expect(screen.queryByRole('button', { name: i18nT('components.chatInput.reject') })).toBeNull()
    expect(screen.queryByRole('textbox', { name: REASON() })).toBeNull()
    expect(screen.queryByRole('checkbox', { name: REMEMBER() })).toBeNull()
  })

  it('offers Ask the agent after a retryable one-click rejection with no draft', async () => {
    const onApprove = vi.fn(() => Promise.reject(new Error('network')))
    render(<ApprovalCard title="Running: ls /tmp" toolInput="" showButtons onApprove={onApprove} />)
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.approvalCard.reject') }))
    await screen.findByTestId('approval-card-failure')
    expect(screen.getByRole('button', { name: i18nT('components.askAgent.ask_the_agent') })).toBeInTheDocument()
  })

  it('offers Ask the agent after a retryable empty menu rejection with no draft', async () => {
    const onApprove = vi.fn(() => Promise.reject(new Error('network')))
    render(<ApprovalCard title="Running: ls /tmp" toolInput="" showButtons takesReason onApprove={onApprove} />)
    rejectFromMenu('')
    await screen.findByTestId('approval-card-failure')
    expect(screen.getByRole('button', { name: i18nT('components.askAgent.ask_the_agent') })).toBeInTheDocument()
  })

  it('keeps the one-click Reject, sent as before, where the server takes no reason', async () => {
    const onApprove = vi.fn(() => Promise.resolve({}))
    render(<ApprovalCard title="Running: ls /tmp" toolInput="" showButtons onApprove={onApprove} />)
    fireEvent.click(screen.getByRole('button', { name: /Reject/ }))
    await waitFor(() => expect(onApprove).toHaveBeenCalledWith('rejected', undefined))
    expect(onApprove.mock.calls[0]).toHaveLength(2)
    expect(screen.queryByRole('menu')).toBeNull()
  })

  it('opens the reject menu with one choice where the server takes a reason, and sends it', async () => {
    const onApprove = vi.fn(() => Promise.resolve({}))
    render(<ApprovalCard title="Running: ls /tmp" toolInput="" showButtons takesReason onApprove={onApprove} />)
    rejectFromMenu('  read the docs folder ')
    await waitFor(() => expect(onApprove).toHaveBeenCalledWith('rejected', undefined, 'read the docs folder'))
    expect(await screen.findByText(i18nT('components.approvalCard.rejected'))).toBeInTheDocument()
  })

  it('sends an empty box as the plain rejection', async () => {
    const onApprove = vi.fn(() => Promise.resolve({}))
    render(<ApprovalCard title="Running: ls /tmp" toolInput="" showButtons takesReason onApprove={onApprove} />)
    rejectFromMenu('')
    await waitFor(() => expect(onApprove).toHaveBeenCalledWith('rejected', undefined))
    expect(onApprove.mock.calls[0]).toHaveLength(2)
  })

  it('offers the reason box and Reject once, and no Remember this', () => {
    render(<ApprovalCard title="Running: ls /tmp" toolInput="" showButtons takesReason onApprove={() => Promise.resolve({})} />)
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.chatInput.reject') }))
    expect(screen.getByRole('textbox', { name: REASON() })).toBeInTheDocument()
    expect(screen.getByRole('menuitem')).toHaveTextContent(i18nT('components.rejectDropdown.reject_once'))
    expect(screen.getAllByRole('menuitem')).toHaveLength(1)
    expect(screen.queryByRole('checkbox', { name: REMEMBER() })).toBeNull()
  })
})
