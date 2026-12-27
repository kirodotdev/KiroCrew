/** A "required" refusal clears as soon as its field has a value, rather than
 *  staying on screen until the next submit. Both layouts: the Schedule page
 *  renders the vertical one. */

import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

import { renderWithProviders } from './helpers'
import JobForm from '../components/JobForm'
import { api } from '../api/client'

vi.mock('../api/client', () => ({
  api: {
    updateCron: vi.fn(),
    createCron: vi.fn(),
    models: vi.fn().mockResolvedValue([]),
    chatFolders: vi.fn().mockResolvedValue([]),
  },
}))

describe.each([
  ['vertical', 'Create'],
  ['horizontal', 'Add'],
] as const)('JobForm required-field errors (%s layout)', (layout, submit) => {
  const renderForm = () => renderWithProviders(<JobForm layout={layout} agents={[]} defaultAgent="" onSaved={() => {}} />)

  it('clears "Name is required" once a name is typed', async () => {
    renderForm()
    await userEvent.click(screen.getByRole('button', { name: submit }))
    expect((await screen.findByText('Name is required')).closest('[role="alert"]')).toBeNull()
    await userEvent.type(screen.getByRole('textbox', { name: 'Name' }), 'slp')
    await waitFor(() => expect(screen.queryByText('Name is required')).not.toBeInTheDocument())
    expect(api.createCron).not.toHaveBeenCalled()
  })

  it('puts the hint in a status region that was there, empty, before the submit', async () => {
    renderForm()
    const status = screen.getByRole('status')
    expect(status).toBeEmptyDOMElement()
    await userEvent.click(screen.getByRole('button', { name: submit }))
    await waitFor(() => expect(status).toHaveTextContent('Name is required'))
    expect(screen.getByRole('status')).toBe(status)
  })

  it('clears "Message is required" once a message is typed', async () => {
    renderForm()
    await userEvent.type(screen.getByRole('textbox', { name: 'Name' }), 'slp')
    await userEvent.click(screen.getByRole('button', { name: submit }))
    expect(await screen.findByText('Message is required')).toBeInTheDocument()
    await userEvent.type(screen.getByRole('textbox', { name: 'Message' }), 'go')
    await waitFor(() => expect(screen.queryByText('Message is required')).not.toBeInTheDocument())
  })

  it('keeps a different error when the name is edited', async () => {
    renderForm()
    await userEvent.type(screen.getByRole('textbox', { name: 'Name' }), 'slp')
    await userEvent.click(screen.getByRole('button', { name: submit }))
    expect(await screen.findByText('Message is required')).toBeInTheDocument()
    await userEvent.type(screen.getByRole('textbox', { name: 'Name' }), 'x')
    expect(screen.getByText('Message is required')).toBeInTheDocument()
  })
})
