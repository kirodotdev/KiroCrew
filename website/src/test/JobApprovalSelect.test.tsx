import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import JobApprovalSelect from '../components/JobApprovalSelect'
import { createTestStore } from './helpers'
import { isTrustRootTarget } from '../guide/findTargetPolicy'

afterEach(cleanup)

function renderSelect(value: string, disabled: string[] = []) {
  const onChange = vi.fn()
  const store = createTestStore({
    dashboard: { status: { disabled_approval_modes: disabled } } as never,
  })
  render(
    <Provider store={store}>
      <JobApprovalSelect value={value} onChange={onChange} />
    </Provider>,
  )
  return onChange
}

function open() {
  const trigger = screen.getByRole('combobox', { name: 'Approval' })
  fireEvent.pointerDown(trigger, { button: 0, ctrlKey: false, pointerType: 'mouse' })
  fireEvent.click(trigger)
}

describe('JobApprovalSelect', () => {
  it('offers the chat modes in the chat order, Approve for me shown but not pickable', () => {
    renderSelect('')
    open()
    const rows = screen.getAllByRole('option')
    expect(rows.map(r => r.textContent)).toEqual([
      expect.stringContaining('Normal'),
      expect.stringContaining('Reads'),
      expect.stringContaining('Approve for me'),
      expect.stringContaining('Trust'),
    ])
    expect(rows[2]).toHaveAttribute('aria-disabled', 'true')
    expect(rows[2].textContent).toContain('Not for scheduled runs')
    expect(screen.queryByText(/YOLO/)).not.toBeInTheDocument()
    expect(screen.queryByText('Auto-approve')).not.toBeInTheDocument()
  })

  it('wraps each description so a narrow list still shows all of it', () => {
    renderSelect('')
    open()
    const line = screen.getByRole('option', { name: /Reads/ }).querySelector('[data-option-subline]')
    expect(line).toHaveClass('whitespace-normal')
    expect(line).not.toHaveClass('truncate')
  })

  it('marks the field as a trust root, so no guide resolves or points at a grant', () => {
    renderSelect('')
    expect(isTrustRootTarget(screen.getByRole('combobox', { name: 'Approval' }))).toBe(true)
  })

  it('reads a job saved without a mode as Normal', () => {
    renderSelect('')
    expect(screen.getByRole('combobox', { name: 'Approval' }).textContent).toContain('Normal')
  })

  it('names the mode alone on the closed field, without its description', () => {
    renderSelect('')
    expect(screen.getByRole('combobox', { name: 'Approval' }).textContent).toBe('Normal')
  })

  it('stores Normal as the empty value older builds wrote', async () => {
    const onChange = renderSelect('trust_reads')
    open()
    fireEvent.click(screen.getByRole('option', { name: /Normal/ }))
    expect(onChange).toHaveBeenLastCalledWith('')
    await waitFor(() => expect(screen.getByRole('combobox', { name: 'Approval' })).toHaveFocus())
  })

  it('reads a job saved as auto as Trust', () => {
    renderSelect('auto')
    expect(screen.getByRole('combobox', { name: 'Approval' }).textContent).toContain('Trust')
  })

  it('stores Reads as trust_reads', async () => {
    const onChange = renderSelect('')
    open()
    fireEvent.click(screen.getByRole('option', { name: /Reads/ }))
    expect(onChange).toHaveBeenLastCalledWith('trust_reads')
    await waitFor(() => expect(screen.getByRole('combobox', { name: 'Approval' })).toHaveFocus())
  })

  it('stores Trust as auto', async () => {
    const onChange = renderSelect('')
    open()
    fireEvent.click(screen.getByRole('option', { name: /^Trust/ }))
    expect(onChange).toHaveBeenLastCalledWith('auto')
    await waitFor(() => expect(screen.getByRole('combobox', { name: 'Approval' })).toHaveFocus())
  })

  it('hides a mode the policy refuses, as the chat picker does', () => {
    renderSelect('', ['trust_reads'])
    open()
    expect(screen.queryByRole('option', { name: /Reads/ })).not.toBeInTheDocument()
    expect(screen.getByRole('option', { name: /^Trust/ })).toBeInTheDocument()
  })

  it('keeps a refused mode the job already holds as a disabled row', () => {
    renderSelect('trust_reads', ['trust_reads'])
    open()
    expect(screen.getByRole('option', { name: /Reads/ })).toHaveAttribute('aria-disabled', 'true')
  })
})
