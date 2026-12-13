/**
 * A chat code block offers Run in terminal on a completed shell fence once a
 * terminal is available, and nowhere else.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, fireEvent, cleanup } from '@testing-library/react'
import { setTerminalEnabledFlag } from '../utils/terminalRegistry'

// The rendered block is a separate component with its own tests; here it only
// has to host the header actions.
vi.mock('../components/CodeBlock', () => ({
  CodeBlock: ({ code, headerActions }: { code: string; headerActions?: React.ReactNode }) => (
    <div data-testid="rendered-block">
      <span>{code}</span>
      {headerActions}
    </div>
  ),
}))

import RunnableCodeBlock from '../components/RunnableCodeBlock'

afterEach(() => {
  cleanup()
  setTerminalEnabledFlag(false)
})

describe('RunnableCodeBlock run-in-terminal action', () => {
  it('offers the run action on a shell snippet once a terminal is available', () => {
    setTerminalEnabledFlag(true)
    render(<RunnableCodeBlock code="ls -la" lang="bash" complete />)
    expect(screen.getByLabelText('Run in terminal')).toBeInTheDocument()
  })

  it('withholds it while the block is still streaming', () => {
    setTerminalEnabledFlag(true)
    render(<RunnableCodeBlock code="ls -la" lang="bash" complete={false} />)
    expect(screen.getByTestId('rendered-block')).toBeInTheDocument()
    expect(screen.queryByLabelText('Run in terminal')).toBeNull()
  })

  it('withholds it for a non-shell language', () => {
    setTerminalEnabledFlag(true)
    render(<RunnableCodeBlock code="const a = 1" lang="ts" complete />)
    expect(screen.queryByLabelText('Run in terminal')).toBeNull()
  })

  it('withholds it for a snippet carrying no language at all', () => {
    setTerminalEnabledFlag(true)
    render(<RunnableCodeBlock code="ls -la" complete />)
    expect(screen.queryByLabelText('Run in terminal')).toBeNull()
  })

  it('withholds it when no terminal is available', () => {
    render(<RunnableCodeBlock code="ls -la" lang="bash" complete />)
    expect(screen.queryByLabelText('Run in terminal')).toBeNull()
  })

  it('forwards the fence language with the run request', () => {
    setTerminalEnabledFlag(true)
    const seen: { code?: string; lang?: string }[] = []
    const onReq = (e: Event) => seen.push((e as CustomEvent).detail)
    window.addEventListener('mc:run-in-terminal', onReq)
    try {
      render(<RunnableCodeBlock code="set greeting hello" lang="fish" complete />)
      fireEvent.click(screen.getByLabelText('Run in terminal'))
      fireEvent.click(screen.getByRole('button', { name: /^Run( anyway)?$/ }))
      expect(seen).toHaveLength(1)
      expect(seen[0].lang).toBe('fish')
    } finally {
      window.removeEventListener('mc:run-in-terminal', onReq)
    }
  })
})
