/**
 * A clarifier's recommendation and answer lines are each one catalog message
 * with the value inside it. Gluing a translated label to the value with a
 * space fixed the label in front and kept its colon, so no language could
 * put the value where its own grammar needs it.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { i18next } from '../../i18n'
import GrillTree from './GrillTree'
import type { GrillNode } from './grillTreeModel'

const open: GrillNode = { id: 'c1', parent: null, kind: 'clarifier', text: 'Which market?', recommended: 'EU', answer: '', origin: 'grill', status: 'open' }
const answered: GrillNode = { ...open, id: 'c2', text: 'Which tier?', recommended: '', answer: 'Enterprise', status: 'answered' }

afterEach(async () => {
  cleanup()
  await i18next.changeLanguage('en')
})

const renderTree = () => render(<GrillTree tree={[open, answered]} dispatch={vi.fn()} onExpand={vi.fn()} />)

describe('GrillTree clarifier lines', () => {
  it('reads each line as one message, the recommendation set in italics', () => {
    renderTree()
    const rec = screen.getByText('EU')
    expect(rec.tagName).toBe('EM')
    expect(rec.parentElement).toHaveTextContent(/^rec: EU$/)
    expect(screen.getByText('answered: Enterprise')).toBeInTheDocument()
  })

  it('lets a translation place the value', async () => {
    i18next.addResourceBundle('de', 'translation', {
      apps: { autoResearch: { grillTree: { recommended_value: '<value/> empfohlen', answered_value: '{{answer}} gewählt' } } },
    }, true, true)
    await i18next.changeLanguage('de')
    renderTree()
    expect(screen.getByText('EU').parentElement).toHaveTextContent(/^EU empfohlen$/)
    expect(screen.getByText('Enterprise gewählt')).toBeInTheDocument()
  })
})
