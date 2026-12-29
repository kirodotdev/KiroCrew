import { describe, it, expect, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import DenyOverrideDropdown, { type DenyOverrideOnly } from './DenyOverrideDropdown'

const one = (only: DenyOverrideOnly, extra: Record<string, unknown> = {}) => {
  const onAction = vi.fn()
  render(<DenyOverrideDropdown only={only} family="permissions" covers="1" className="kept" onAction={onAction} {...extra} />)
  return onAction
}

describe('DenyOverrideDropdown', () => {
  it.each([
    ['session', 'Allow for this session: file permission changes', 'deny_override_session'],
    ['once', 'Allow once', 'deny_override_once'],
  ] as const)('is one plain button when the server takes one answer (%s)', (only, label, action) => {
    const onAction = one(only)
    const button = screen.getByRole('button')
    expect(button).toHaveAccessibleName(label)
    expect(button).toHaveClass('kept')
    expect(button).not.toHaveAttribute('aria-haspopup')
    // A command a rule refused is never where the focus-approval chord lands.
    expect(button).not.toHaveAttribute('data-approval-primary')
    fireEvent.click(button)
    expect(onAction).toHaveBeenCalledExactlyOnceWith(action)
  })

  it('names this one rule when the yes covers no more, whatever its family', () => {
    one('session', { covers: 'rule\naws ec2' })
    expect(screen.getByRole('button')).toHaveAccessibleName('Allow for this session: what this rule blocks and all aws ec2 commands')
  })

  it.each(['session', 'once'] as const)('sends nothing while disabled (%s)', (only) => {
    const onAction = one(only, { disabled: true })
    fireEvent.click(screen.getByRole('button'))
    expect(onAction).not.toHaveBeenCalled()
  })

  it('opens a menu of both answers when the server takes either', () => {
    render(<DenyOverrideDropdown covers="" onAction={vi.fn()} />)
    expect(screen.getByRole('button', { name: 'Choose how to allow' })).toHaveAttribute('aria-haspopup', 'menu')
    expect(screen.queryByTestId('deny-override-once')).toBeNull()
    expect(screen.queryByTestId('deny-override-session')).toBeNull()
  })
})
