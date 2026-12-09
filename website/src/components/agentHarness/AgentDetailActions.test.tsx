/**
 * The action row holds two controls at most: what Use changes is an info button
 * beside Use while Use is alone, and one line above the buttons while Check again
 * shares the row.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { AgentDetailActions } from './AgentDetail'

const HINT = 'New sessions run on Claude Code instead of Kiro Agent.'

describe('AgentDetailActions use hint', () => {
  it('puts the hint in an info button beside Use when Use is the one action', () => {
    render(<AgentDetailActions name="Claude Code" onUse={vi.fn()} useHint={HINT} busy={false} switching={false} rechecking={false} />)
    expect(screen.getAllByRole('button')).toHaveLength(2)
    expect(screen.getByRole('button', { name: 'More information' })).toHaveAttribute('title', HINT)
  })

  it('puts the hint in one line when Check again shares the row', () => {
    render(<AgentDetailActions name="Claude Code" onUse={vi.fn()} useHint={HINT} onRecheck={vi.fn()} busy={false} switching={false} rechecking={false} />)
    expect(screen.getAllByRole('button')).toHaveLength(2)
    expect(screen.queryByRole('button', { name: 'More information' })).toBeNull()
    expect(screen.getByText(HINT).tagName).toBe('P')
  })
})
