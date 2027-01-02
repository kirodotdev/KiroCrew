import { screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { CronJob } from '../types'
import { renderWithProviders } from '../test/helpers'
import { JobDetailDialog } from './SchedulePage'
import { Dialog } from '../components/ui/dialog'
import { i18nT } from '../i18n/t'

vi.mock('../api/client', () => ({ api: {} }))
// The form reports an in-flight save through onSavingChange; the dialog's own wiring is under test.
vi.mock('../components/JobForm', () => ({
  default: ({ onSavingChange }: { onSavingChange?: (s: boolean) => void }) => (
    <button onClick={() => onSavingChange?.(true)}>start-save</button>
  ),
}))

const JOB: CronJob = { id: 'abc12345', name: 'j', message: 'm', enabled: true, schedule: 'every 3600s', last_status: 'ok' }

describe('JobDetailDialog', () => {
  it('disables Delete while a save is in flight', async () => {
    const { default: userEvent } = await import('@testing-library/user-event')
    renderWithProviders(
      <Dialog open><JobDetailDialog job={JOB} agents={[]} defaultAgent="" onClose={vi.fn()} onChanged={vi.fn()} onDirtyChange={vi.fn()} onLateFailure={vi.fn()} /></Dialog>,
    )
    const del = screen.getByRole('button', { name: i18nT('pages.schedulePage.delete') })
    expect(del).toBeEnabled()
    await userEvent.setup().click(screen.getByText('start-save'))
    expect(del).toBeDisabled()
  })
})
