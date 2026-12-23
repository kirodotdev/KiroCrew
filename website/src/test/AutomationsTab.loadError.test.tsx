/**
 * When the Automations route fails (the preview turned off in another tab answers
 * 404 `preview_off`), the notice hands "Ask the agent" the failed request's report,
 * not only the generic reload advice.
 */
import { describe, expect, it, vi } from 'vitest'
import { screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { attachReport, type ErrorReport } from '../utils/errorReport'

const automations = vi.fn()
vi.mock('../api/client', () => ({ api: { automations: (...a: unknown[]) => automations(...a) } }))
// Stand-in that shows which report the notice hands to "Ask the agent".
vi.mock('../components/ErrorNotice', () => ({
  default: (props: { message?: string | null; report?: { id: string }; testId?: string }) =>
    props.message ? <p data-testid={props.testId}>{props.report?.id ?? 'none'}</p> : null,
}))

import AutomationsTab from '../pages/overview/AutomationsTab'

describe('Automations load failure', () => {
  it('hands the failed request report to the notice', async () => {
    const report = { id: 'rep-preview-off', at: 0, message: 'The Automations preview is off.' } as unknown as ErrorReport
    automations.mockRejectedValue(attachReport(new Error('The Automations preview is off.'), report))
    renderWithProviders(<AutomationsTab />)
    await waitFor(() => expect(screen.getByTestId('automations-error').textContent).toBe('rep-preview-off'))
  })
})
