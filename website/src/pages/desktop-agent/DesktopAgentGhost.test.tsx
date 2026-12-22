import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { i18nT } from '../../i18n/t'
import { TakeHeard } from './DesktopAgentGhost'

const motion = vi.hoisted(() => ({ reduced: false }))
vi.mock('../../hooks/useReducedMotion', () => ({ useReducedMotion: () => motion.reduced }))

describe('TakeHeard', () => {
  beforeEach(() => { motion.reduced = false })

  it('says the words were not sent, and its line starts again with each hold', () => {
    const view = render(<TakeHeard words="did you see the game" round={1} onTake={() => {}} />)
    expect(screen.getByTestId('desktop-agent-take-heard-held')).toHaveTextContent(i18nT('desktopAgent.panel.not_sent'))
    const first = screen.getByTestId('desktop-agent-take-heard-expiry')
    view.rerender(<TakeHeard words="did you see the game" round={1} onTake={() => {}} />)
    expect(screen.getByTestId('desktop-agent-take-heard-expiry')).toBe(first)
    view.rerender(<TakeHeard words="did you see the game" round={2} onTake={() => {}} />)
    expect(screen.getByTestId('desktop-agent-take-heard-expiry')).not.toBe(first)
  })

  it('leaves the line out under reduced motion, and keeps Not sent', () => {
    motion.reduced = true
    render(<TakeHeard words="did you see the game" round={1} onTake={() => {}} />)
    expect(screen.queryByTestId('desktop-agent-take-heard-expiry')).toBeNull()
    expect(screen.getByTestId('desktop-agent-take-heard-held')).toBeInTheDocument()
  })
})
