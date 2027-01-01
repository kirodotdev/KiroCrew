import { describe, expect, it } from 'vitest'
import { fireEvent, screen } from '@testing-library/react'

import { renderWithProviders } from '../../../test/helpers'
import { kasRow } from '../../../test/kasFixtures'
import type { KasRunNode as ClientNode } from '../../../api/client'
import { KasStepsTree } from './KasStepsTree'

const node = (over: Partial<ClientNode> & Pick<ClientNode, 'id'>): ClientNode => ({
  path: over.id,
  type: 'step',
  agent: null,
  label: over.id,
  maxIterations: null,
  status: 'pending',
  sessionId: null,
  iteration: null,
  reason: null,
  children: [],
  ...over,
})

// ── gaps 1 / 11 / 23: step-tree polish ──
describe('gaps 1/11/23 — step tree', () => {
  const treeRow = () =>
    kasRow({
      queuedSteps: [{ id: 'q1', type: 'step', agent: null, label: 'Queued A', maxIterations: null, children: [] }],
      nodes: [
        node({ id: 'ret', label: 'Build', status: 'running', retryWait: { reason: 'rate limited', since: 't' } }),
        node({ id: 'apr', label: 'Deploy', status: 'running', waitingFor: 'approval' }),
        node({ id: 'done', label: 'Plan', status: 'completed', startedAt: '2026-10-16T10:00:00Z', endedAt: '2026-10-16T10:01:00Z' }),
        node({ id: 'next', label: 'Ship', status: 'pending', replacementPending: true }),
        node({ id: 'w', label: 'Watch CI', type: 'watch', status: 'running', watchOutcome: { outcome: 'new-activity', at: null } }),
      ],
    })

  it('renders retry-wait, a needs-approval tag, a watch outcome, per-step duration, will-be-replaced and queued rows', () => {
    renderWithProviders(<KasStepsTree nodes={treeRow().nodes} selectedPath={null} onSelect={() => {}} row={treeRow()} />)
    expect(screen.getByTestId('kas-step-retry-wait')).toBeInTheDocument()
    expect(screen.getByTestId('kas-step-wait')).toBeInTheDocument()
    expect(screen.getByTestId('kas-watch-outcome')).toBeInTheDocument()
    expect(screen.getByTestId('kas-step-duration')).toHaveTextContent('1m')
    expect(screen.getByTestId('kas-will-replace')).toBeInTheDocument()
    expect(screen.getByTestId('kas-queued-steps')).toBeInTheDocument()
    expect(screen.getByTestId('kas-queued-step')).toHaveTextContent('Queued A')
  })

  it('labels the watch marker "Watches for activity" with a matching tooltip (CX r8)', () => {
    renderWithProviders(<KasStepsTree nodes={treeRow().nodes} selectedPath={null} onSelect={() => {}} row={treeRow()} />)
    const marker = screen.getByTestId('kas-watch-marker')
    expect(marker).toHaveTextContent('Watches for activity')
    expect(marker).toHaveAttribute('title', 'Watches for activity')
  })

  it('a collapsed group summarises what it holds', () => {
    const row = kasRow({
      nodes: [
        {
          ...node({ id: 'grp', label: 'Checks', type: 'sequence', status: 'running' }),
          children: [node({ id: 'c1', label: 'Lint', waitingFor: 'input' }), node({ id: 'c2', label: 'Test' })],
        },
      ],
    })
    renderWithProviders(<KasStepsTree nodes={row.nodes} selectedPath={null} onSelect={() => {}} row={row} />)
    // Groups start open; collapse it to reveal the summary.
    fireEvent.click(screen.getByTestId('kas-step-group'))
    expect(screen.getByTestId('kas-group-summary')).toBeInTheDocument()
  })
})
