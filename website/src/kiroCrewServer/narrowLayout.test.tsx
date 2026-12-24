/**
 * The portal's placement on a narrow screen, pinned as layout classes: what
 * wraps instead of squeezing, what keeps the page gutter, and where a phone's
 * touch target grows. Each case is a measured defect at 320px (or a 768px
 * tablet); jsdom has no layout, so the classes that fix it are the contract.
 */
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import { ICON_ACTION_ROW_CLS } from '../utils/touchActions'
import { IconButton } from '../components/ui'
import { StatRow } from './art'
import { SetupChecklist } from './pages/SetupChecklist'
import { RAIL_EXPANDED_MIN_WIDTH, railStartsCollapsed } from './shell/PortalShell'
import { CardHead, GroupHeaderRow } from './settings/fields'
describe('portal building blocks on a narrow screen', () => {
  it('shows stats as one compact line on a phone and as one row of tiles when wide', () => {
    render(<StatRow stats={[{ label: 'A', value: 1 }, { label: 'B', value: 2 }, { label: 'C', value: 3 }, { label: 'D', value: 4 }]} />)
    const grid = screen.getByTestId('stat-row-grid')
    expect(screen.getByTestId('stat-row')).toHaveClass('@container/stats')
    expect(grid).toHaveClass('hidden', '@[36rem]/stats:grid')
    expect(grid.className).toContain('@[36rem]/stats:[grid-template-columns:repeat(var(--stat-cols),minmax(0,1fr))]')
    expect(grid.style.getPropertyValue('--stat-cols')).toBe('4')
    const compact = screen.getByTestId('stat-row-compact')
    expect(compact).toHaveClass('@[36rem]/stats:hidden')
    expect(compact.textContent).toContain('A')
  })

  it('steps a stat label down a size in a phone-wide row instead of breaking the word', () => {
    render(<StatRow stats={[{ label: 'Administrators', value: 1 }, { label: 'People', value: 6 }]} />)
    for (const label of screen.getAllByTestId('stat-card-label')) {
      expect(label).toHaveClass('text-[11px]', '@[22rem]/stats:text-[13px]')
      expect(label).not.toHaveClass('text-[13px]')
    }
  })

  it('puts a setup step\'s action under its text when the card is narrow', () => {
    render(
      <MemoryRouter>
        <SetupChecklist
          celebrate={false}
          onDismiss={() => {}}
          steps={[
            { id: 'sign_in', label: 'Choose how your team signs in', hint: '', done: true, action: 'Set up', go: () => {} },
            { id: 'runner', label: 'Connect a runner', hint: 'Start the runner agent on a machine.', done: false, action: 'Add a runner', go: () => {} },
          ]}
        />
      </MemoryRouter>,
    )
    const step = screen.getByTestId('setup-step-runner')
    expect(step.parentElement).toHaveClass('@container/steps')
    expect(step).toHaveClass('grid-cols-[auto_minmax(0,1fr)]', '@[30rem]/steps:grid-cols-[auto_minmax(0,1fr)_auto]')
    // Narrow: the action starts on the text's edge, in the text's column.
    expect(screen.getByTestId('setup-actions-runner')).toHaveClass('col-start-2', '@[30rem]/steps:col-start-3', 'flex-wrap')
    expect(screen.getByTestId('setup-go-runner')).toHaveClass('whitespace-nowrap')
    expect(screen.getByTestId('setup-dismiss')).toHaveClass('mc-touch-hit')
  })

  it('puts a settings group\'s add button under its heading when the section is narrow', () => {
    render(<GroupHeaderRow title="Identity providers" description="Where people sign in." action={<button type="button">Add provider</button>} />)
    const row = screen.getByTestId('settings-group-header-row')
    expect(row.parentElement).toHaveClass('@container/group')
    // Narrow-first: a column, then a row once the section is 26rem wide.
    expect(row).toHaveClass('flex-col', '@[26rem]/group:flex-row')
    expect(screen.getByRole('button', { name: 'Add provider' }).parentElement).toHaveClass('px-4', '@[26rem]/group:pl-0')
  })

  it('lets a card\'s badges wrap under its name and gives its icon actions touch-sized cells', () => {
    render(
      <CardHead title={<span>Build farm (containers)</span>} subtitle="okta.acme.example">
        <IconButton aria-label="Edit">e</IconButton>
        <IconButton aria-label="Remove">r</IconButton>
      </CardHead>,
    )
    expect(screen.getByTestId('card-head-title')).not.toHaveClass('truncate')
    expect(screen.getByTestId('card-head-actions')).toHaveClass(...ICON_ACTION_ROW_CLS.split(' '))
  })

  it('starts the rail collapsed on a tablet unless the person chose', () => {
    expect(railStartsCollapsed(null, 768)).toBe(true)
    expect(railStartsCollapsed(null, RAIL_EXPANDED_MIN_WIDTH)).toBe(false)
    expect(railStartsCollapsed('0', 768)).toBe(false)
    expect(railStartsCollapsed('1', 1440)).toBe(true)
  })
})
