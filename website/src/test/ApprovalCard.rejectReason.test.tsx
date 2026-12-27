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
vi.mock('../api/client', async () => {
  const actual = await vi.importActual<typeof import('../api/client')>('../api/client')
  return { ...actual, api: { ...actual.api, createLesson: vi.fn() } }
})

import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import ApprovalCard from '../components/ApprovalCard'
import { api, ApiError } from '../api/client'
import { i18nT } from '../i18n/t'

const REASON = () => i18nT('components.rejectDropdown.reason_placeholder')
const REMEMBER = () => i18nT('components.rejectDropdown.remember_this')

beforeEach(() => {
  menuRoots.modal.length = 0
  vi.mocked(api.createLesson).mockReset()
  vi.mocked(api.createLesson).mockResolvedValue({ ok: true, outcome: 'inserted', reason: '' })
})

function rejectFromMenu(reason: string, tick = false) {
  fireEvent.click(screen.getByRole('button', { name: i18nT('components.chatInput.reject') }))
  fireEvent.change(screen.getByRole('textbox', { name: REASON() }), { target: { value: reason } })
  if (tick) fireEvent.click(screen.getByRole('checkbox', { name: REMEMBER() }))
  fireEvent.click(screen.getByRole('menuitem'))
}

describe('ApprovalCard reject reason (channel page)', () => {
  it('keeps both approval menus modal on touch', () => {
    render(<ApprovalCard title="Running: ls /tmp" toolInput="" showButtons takesReason onApprove={() => Promise.resolve({})} />)
    expect(menuRoots.modal).toEqual([true, true])
  })

  it('keeps a submitted draft after a retryable failure but not a terminal refusal', async () => {
    const onApprove = vi.fn(() => Promise.reject(new Error('network')))
    const { unmount } = render(<ApprovalCard title="Running: ls /tmp" toolInput="" showButtons takesReason onApprove={onApprove} />)
    rejectFromMenu('read the docs folder', true)
    await screen.findByTestId('approval-card-failure')
    expect(screen.queryByRole('button', { name: i18nT('components.askAgent.ask_the_agent') })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.chatInput.reject') }))
    expect(screen.getByRole('textbox', { name: REASON() })).toHaveValue('read the docs folder')
    expect(screen.getByRole('checkbox', { name: REMEMBER() })).toBeChecked()
    expect(api.createLesson).not.toHaveBeenCalled()
    unmount()

    const terminalApprove = vi.fn(() => Promise.reject(new ApiError(400, 'no pending approval')))
    render(<ApprovalCard title="Running: ls /tmp" toolInput="" showButtons takesReason onApprove={terminalApprove} />)
    rejectFromMenu('read the docs folder', true)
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
    expect(api.createLesson).not.toHaveBeenCalled()
    expect(await screen.findByText(i18nT('components.approvalCard.rejected'))).toBeInTheDocument()
  })

  it('sends an empty box as the plain rejection', async () => {
    const onApprove = vi.fn(() => Promise.resolve({}))
    render(<ApprovalCard title="Running: ls /tmp" toolInput="" showButtons takesReason onApprove={onApprove} />)
    rejectFromMenu('')
    await waitFor(() => expect(onApprove).toHaveBeenCalledWith('rejected', undefined))
    expect(onApprove.mock.calls[0]).toHaveLength(2)
  })

  it('saves a ticked reason as a lesson in the Crew store after the rejection lands', async () => {
    const onApprove = vi.fn(() => Promise.resolve({}))
    render(<ApprovalCard title="Running: ls /tmp" toolInput="" showButtons takesReason onApprove={onApprove} />)
    rejectFromMenu('read the docs folder', true)
    await waitFor(() => expect(api.createLesson).toHaveBeenCalledWith('Rejected "ls /tmp": read the docs folder', 'tool', undefined, undefined))
    expect(onApprove.mock.invocationCallOrder[0]).toBeLessThan(vi.mocked(api.createLesson).mock.invocationCallOrder[0])
    expect(await screen.findByText(i18nT('components.approvalCard.rejected_remembered'))).toBeInTheDocument()
  })

  it('says the lesson was not saved and keeps the rejection when the route refuses it', async () => {
    vi.mocked(api.createLesson).mockRejectedValueOnce(new Error('owner authorization required'))
    const onApprove = vi.fn(() => Promise.resolve({}))
    render(<ApprovalCard title="Running: ls /tmp" toolInput="" showButtons takesReason onApprove={onApprove} />)
    rejectFromMenu('read the docs folder', true)
    const notice = await screen.findByTestId('approval-card-lesson-failure')
    expect(notice).toHaveAttribute('role', 'alert')
    expect(notice).toHaveTextContent(i18nT('components.approvalCard.rejected_lesson_failed', { error: 'owner authorization required' }))
    expect(screen.getByText(i18nT('components.approvalCard.rejected'))).toBeInTheDocument()
    expect(onApprove).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('button', { name: i18nT('components.chatInput.reject') })).toBeNull()
  })

  it('saves no lesson when the rejection itself failed', async () => {
    const onApprove = vi.fn(() => Promise.reject(new Error('network')))
    render(<ApprovalCard title="Running: ls /tmp" toolInput="" showButtons takesReason onApprove={onApprove} />)
    rejectFromMenu('read the docs folder', true)
    await waitFor(() => expect(screen.getByTestId('approval-card-failure')).toBeInTheDocument())
    expect(api.createLesson).not.toHaveBeenCalled()
  })
})
