/**
 * "How approvals work": the section renders the drawing, tells each case's
 * steps in the trace, and is driven by its buttons and the stage's keys. Reduced
 * motion is on in this file, so every step is a jump and no animation runs; the
 * case model's outcomes are pinned separately in approvalFlow/model.test.ts.
 */
import { describe, it, expect, vi } from 'vitest'
import { fireEvent, screen, within } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'

vi.mock('framer-motion', async importOriginal => ({
  ...(await importOriginal<typeof import('framer-motion')>()),
  useReducedMotion: () => true,
}))

import { ApprovalFlowSection } from './SecurityPanelApprovalFlow'

const trace = () => screen.getByRole('heading', { name: 'Trace' }).parentElement as HTMLElement
const stage = () => screen.getByRole('slider')

describe('ApprovalFlowSection', () => {
  it('opens on the first case at its result, with the parts it never reached dimmed', () => {
    const { container } = renderWithProviders(<ApprovalFlowSection />)
    // The sanitized drawing: jsdom's DOMPurify drops the <svg> wrapper itself, so
    // the parts are read from the figure host, which is what the runtime uses too.
    const figure = container.querySelector('.pa-figure') as HTMLElement
    expect(figure.querySelectorAll('[data-part]').length).toBeGreaterThan(50)
    expect(figure.hasAttribute('data-final')).toBe(true)
    // Kiro Agent allowed it, so no Kiro Crew part was reached.
    expect(figure.querySelector('[data-part="latch"]')?.hasAttribute('data-idle')).toBe(true)
    expect(figure.querySelector('[data-part="beam"]')?.hasAttribute('data-idle')).toBe(false)
    expect(figure.querySelector('[data-lamp="cupKaRun"]')?.getAttribute('data-on')).toBe('runs')
    expect(within(trace()).getByText(/Runs inside Kiro Agent\. Kiro Crew is never asked\./)).toBeTruthy()
    expect(stage().getAttribute('aria-valuetext')).toBe('runs · decided by User rule')
  })

  it('picking a case shows its result at once under reduced motion', () => {
    renderWithProviders(<ApprovalFlowSection />)
    fireEvent.click(screen.getByRole('radio', { name: /Org ask · LTS/ }))
    expect(screen.getByRole('radio', { name: /Org ask · LTS/ }).getAttribute('aria-checked')).toBe('true')
    expect(within(trace()).getByText(/LTS edition: an ask from Organization is for a person\./)).toBeTruthy()
    expect(stage().getAttribute('aria-valuetext')).toBe("approval card · decided by Kiro Crew's person-only check")
  })

  it('steps with the keyboard: Home resets, the arrows move one step, End shows the result', () => {
    renderWithProviders(<ApprovalFlowSection />)
    fireEvent.keyDown(stage(), { key: '3' })
    expect(within(trace()).getByText(/Refused inside Kiro Agent\. Kiro Crew never sees it\./)).toBeTruthy()
    fireEvent.keyDown(stage(), { key: 'Home' })
    expect(stage().getAttribute('aria-valuenow')).toBe('0')
    expect(within(trace()).getByText(/Press Play or Step\./)).toBeTruthy()
    fireEvent.keyDown(stage(), { key: 'ArrowRight' })
    fireEvent.keyDown(stage(), { key: 'ArrowRight' })
    expect(stage().getAttribute('aria-valuenow')).toBe('2')
    expect(within(trace()).getByText(/Organization deny and User allow\./)).toBeTruthy()
    fireEvent.keyDown(stage(), { key: 'ArrowLeft' })
    expect(stage().getAttribute('aria-valuenow')).toBe('1')
    fireEvent.keyDown(stage(), { key: 'End' })
    expect(stage().getAttribute('aria-valuetext')).toBe('refused · decided by Organization rule')
  })

  it('arrow keys move the case choice and its focus', () => {
    renderWithProviders(<ApprovalFlowSection />)
    const first = screen.getByRole('radio', { name: /User allow/ })
    first.focus()
    fireEvent.keyDown(first, { key: 'ArrowRight' })
    const second = screen.getByRole('radio', { name: /Allow \+ hook/ })
    expect(second.getAttribute('aria-checked')).toBe('true')
    expect(document.activeElement).toBe(second)
    fireEvent.keyDown(second, { key: 'ArrowLeft' })
    fireEvent.keyDown(screen.getByRole('radio', { name: /User allow/ }), { key: 'ArrowLeft' })
    expect(screen.getByRole('radio', { name: /No rule · Normal/ }).getAttribute('aria-checked')).toBe('true')
  })

  it('Play under reduced motion jumps to the result instead of animating', () => {
    renderWithProviders(<ApprovalFlowSection />)
    fireEvent.click(screen.getByRole('button', { name: 'Reset' }))
    expect(stage().getAttribute('aria-valuenow')).toBe('0')
    fireEvent.click(screen.getByRole('button', { name: 'Play' }))
    expect(stage().getAttribute('aria-valuetext')).toBe('runs · decided by User rule')
    expect(screen.getByRole('button', { name: 'Play' }).getAttribute('aria-pressed')).toBe('false')
  })

  it('keeps the drawing decorative and names every part in text outside it', () => {
    const { container } = renderWithProviders(<ApprovalFlowSection />)
    const figure = container.querySelector('.pa-figure') as HTMLElement
    expect(figure.getAttribute('aria-hidden')).toBe('true')
    const parts = screen.getByRole('heading', { name: 'Parts' }).parentElement as HTMLElement
    const drawn = new Set(Array.from(figure.querySelectorAll('[data-part]')).map(g => g.getAttribute('data-part')))
    const listed = new Set(Array.from(parts.querySelectorAll('[data-legend-part]')).map(row => row.getAttribute('data-legend-part')))
    expect(drawn.size).toBeGreaterThan(0)
    expect(listed.size).toBeGreaterThan(0)
    expect(listed).toEqual(drawn)
    expect(parts.closest('[aria-hidden="true"]')).toBeNull()
    for (const name of ['Kiro', 'Org', 'Admin', 'User', 'Workspace', 'Agent', 'Session', 'Trust classifier', 'Chat-mode selector', 'Approval card']) {
      expect(parts.textContent).toContain(name)
    }
  })

  it('names Kiro Agent in every visible string, never KAS', () => {
    const { container } = renderWithProviders(<ApprovalFlowSection />)
    for (let i = 1; i <= 8; i++) {
      fireEvent.keyDown(stage(), { key: String(i) })
      expect(container.textContent).not.toMatch(/\bKAS\b/)
    }
  })
})
