import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from '../test/helpers'
import type { CronJob } from '../types'

const updateCron = vi.fn(async () => ({ ok: true }))
vi.mock('../api/client', () => ({ api: { updateCron: (...a: unknown[]) => updateCron(...(a as [])) } }))

import ScheduleHostSignInHeld from './ScheduleHostSignInHeld'
import { jobStatePill } from './ScheduleJobWhen'

const job = (over: Partial<CronJob>) => ({ id: 'j1', name: 'digest', enabled: true, ...over }) as CronJob
const NOTE = '[data-testid="schedule-host-sign-in-held"]'
const BADGE = '[data-testid="cron-host-sign-in-held"]'
/** Desktop: the note in the job row's Next Run cell. */
const inCell = (j: CronJob, onChanged: () => void = vi.fn(), onRowClick: () => void = vi.fn()) =>
  renderWithProviders(<table><tbody><tr role="button" tabIndex={0} onClick={onRowClick} onKeyDown={() => {}}><td><ScheduleHostSignInHeld job={j} onChanged={onChanged} /></td></tr></tbody></table>)
/** Phone: its own full-width row. */
const asRow = (j: CronJob) =>
  // As the Schedule page renders it on a phone: with the job's state pill.
  renderWithProviders(<table><tbody><ScheduleHostSignInHeld job={j} onChanged={vi.fn()} colSpan={5} pill={jobStatePill(j)} /></tbody></table>)

describe('ScheduleHostSignInHeld', () => {
  beforeEach(() => {
    updateCron.mockReset().mockResolvedValue({ ok: true })
  })

  it('in the Next Run cell: the consequence, then Never wait for sign-in, which turns the wait off without opening the job', async () => {
    const openDetail = vi.fn()
    const onChanged = vi.fn()
    const { container } = inCell(job({ host_sign_in_held: true, host_sign_in_waiting: true }), onChanged, openDetail)
    expect(container.querySelector(BADGE)).toBeNull()
    expect(container.querySelector(NOTE)?.textContent?.indexOf('Without the sign-in, steps that use it fail.')).toBe(0)
    expect(screen.queryByRole('button', { name: 'Close' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Never wait for sign-in' }))
    await waitFor(() => expect(updateCron).toHaveBeenCalledWith('j1', { wait_for_host_sign_in: false }))
    await waitFor(() => expect(onChanged).toHaveBeenCalledOnce())
    expect(openDetail).not.toHaveBeenCalled()
  })

  it('on a phone: its own full-width row, starting with the one-line badge', () => {
    const { container } = asRow(job({ host_sign_in_held: true, host_sign_in_waiting: true }))
    const badge = container.querySelector(`td[colspan="5"] ${BADGE}`) as HTMLElement
    expect(badge).toHaveTextContent('Waiting for sign-in')
    expect(badge.className).toMatch(/whitespace-nowrap/)
    expect(badge.className).not.toMatch(/whitespace-normal/)
    expect(container.querySelector(`td[colspan="5"] ${NOTE}`)).not.toBeNull()
  })

  it('on a paused job (its cell shows Paused) brings the held badge along, and draws nothing once the wait is off', () => {
    const paused = inCell(job({ host_sign_in_held: true, host_sign_in_waiting: true, enabled: false }))
    expect(paused.container.querySelector(BADGE)).not.toBeNull()
    expect(paused.container.querySelector(NOTE)?.textContent).toContain('Without the sign-in, steps that use it fail.')
    expect(screen.getByTestId('schedule-host-sign-in-dont-wait')).toHaveTextContent('Never wait for sign-in')
    paused.unmount()
    const off = asRow(job({ host_sign_in_held: true, host_sign_in_waiting: false, wait_for_host_sign_in: false }))
    expect(off.container.querySelector('tr')).toBeNull()
    off.unmount()
    expect(inCell(job({ host_sign_in_held: true, host_sign_in_waiting: false, enabled: false, wait_for_host_sign_in: false })).container.querySelector('td')).toBeEmptyDOMElement()
  })

  it('offers an agent hand-off when changing the wait fails', async () => {
    updateCron.mockRejectedValueOnce(new Error('Could not save the job.'))
    const onChanged = vi.fn()
    inCell(job({ host_sign_in_held: true, host_sign_in_waiting: true }), onChanged)
    fireEvent.click(screen.getByTestId('schedule-host-sign-in-dont-wait'))
    expect(await screen.findByText('Could not save the job.')).toBeVisible()
    expect(screen.getByRole('button', { name: 'Ask the agent' })).toBeVisible()
    expect(onChanged).not.toHaveBeenCalled()
  })

  it('draws nothing for a job that was not held, held but no longer waiting (signed in again), or where no edition sends the field', () => {
    expect(asRow(job({ host_sign_in_held: false })).container.querySelector('tr')).toBeNull()
    expect(asRow(job({ host_sign_in_held: true, host_sign_in_waiting: false, wait_for_host_sign_in: true })).container.querySelector('tr')).toBeNull()
    expect(asRow(job({})).container.querySelector('tr')).toBeNull()
  })
})
