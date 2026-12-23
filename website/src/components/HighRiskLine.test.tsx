import { render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { i18nT } from '../i18n/t'
import { SessionRiskLine } from './HighRiskLine'

const pane = vi.hoisted(() => ({ relayed: false }))
vi.mock('../lib/basePath', async (original) => ({ ...await original<typeof import('../lib/basePath')>(), isRelayedPane: () => pane.relayed }))
beforeEach(() => { pane.relayed = false })

describe('SessionRiskLine', () => {
  // A relayed pane's button allows one call, and that call still cannot be undone.
  it.each([
    [false, 'components.softConfirm.high_risk_session'],
    [true, 'components.softConfirm.high_risk'],
  ] as const)('warns about a cloud command in a relayed pane too (relayed=%s)', (relayed, words) => {
    pane.relayed = relayed
    render(<SessionRiskLine sessionAllow="aws ec2" />)
    expect(screen.getByTestId('high-risk-line')).toHaveTextContent(i18nT(words))
  })

  it.each(['1\nlimit:its rule to ask', undefined])('says nothing for %j', (sessionAllow) => {
    render(<SessionRiskLine sessionAllow={sessionAllow} />)
    expect(screen.queryByTestId('high-risk-line')).toBeNull()
  })
})
