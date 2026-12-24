import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { describe, expect, it, vi } from 'vitest'
import { ServerSecrets } from './ServerSecrets'
import { complete, fieldsToSend, type ServerSecret, type ServerSecretsApi } from './model'

const GITHUB: ServerSecret = {
  id: 's-1', name: 'Work GitHub', kind: 'github', mount: true,
  fields: { host: 'github.com', git_name: 'Ada' }, hints: { token: 'wxyz' },
  available_as: ['GH_TOKEN', 'git https://github.com'], created_at: 1, updated_at: 1,
}
const AWS: ServerSecret = {
  ...GITHUB, id: 's-2', name: 'AWS default', kind: 'aws', mount: false,
  fields: { access_key_id: 'OLD', profile: 'default' }, hints: { secret_access_key: 'abcd', session_token: 'efgh' },
  available_as: ['AWS profile default'],
}

function show(list: ServerSecret[], over: Partial<ServerSecretsApi> = {}) {
  const api = {
    list: vi.fn(async () => list),
    create: vi.fn(async () => GITHUB),
    update: vi.fn(async () => GITHUB),
    remove: vi.fn(async () => undefined),
    ...over,
  }
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ServerSecrets api={api} queryKey={['secrets']} heading="Your secrets" errorOf={err => ({ code: (err as Error).message, text: 'It failed' })} />
    </QueryClientProvider>,
  )
  return api
}

describe('ServerSecrets', () => {
  it('shows where each secret is found and turns one on', async () => {
    const api = show([GITHUB, AWS])
    const rows = await screen.findAllByTestId('server-secret-row')
    expect(rows[0]).toHaveTextContent('GH_TOKEN · git https://github.com')
    fireEvent.click(within(rows[1]).getByRole('switch', { name: 'Give AWS default to chats' }))
    await waitFor(() => expect(api.update).toHaveBeenCalledWith('s-2', { mount: true }))
  })

  it('adds a secret under a name of its own and hides what is typed', async () => {
    const api = show([])
    fireEvent.click(await screen.findByTestId('server-secret-add'))
    expect(screen.getByTestId('server-secret-save')).toBeDisabled()
    const token = screen.getByLabelText('Token')
    expect(token).toHaveAttribute('type', 'password')
    fireEvent.change(token, { target: { value: 'a-token' } })
    fireEvent.click(screen.getByTestId('server-secret-save'))
    await waitFor(() => expect(api.create).toHaveBeenCalledWith({ name: 'GitHub', kind: 'github', fields: { token: 'a-token' } }))
    await waitFor(() => expect(screen.queryByTestId('server-secret-form')).toBeNull())
  })

  it('keeps the form and says why when the server refuses', async () => {
    show([], { create: vi.fn(async () => { throw new Error('SECRET_CONFLICT') }) })
    fireEvent.click(await screen.findByTestId('server-secret-add'))
    fireEvent.click(screen.getByRole('radio', { name: 'Variable' }))
    fireEvent.change(screen.getByLabelText('Variable'), { target: { value: 'NPM_TOKEN' } })
    fireEvent.change(screen.getByLabelText('Value'), { target: { value: 'v' } })
    fireEvent.click(screen.getByTestId('server-secret-save'))
    expect(await screen.findByText(/takes the same place/)).toBeInTheDocument()
    expect(screen.getByLabelText('Variable')).toHaveValue('NPM_TOKEN')
  })

  it('edits a saved one without asking for its value again', async () => {
    const api = show([GITHUB])
    fireEvent.click(await screen.findByRole('button', { name: 'Edit Work GitHub' }))
    expect(screen.getByLabelText('Token')).toHaveValue('')
    expect(screen.getByLabelText('Token')).toHaveAttribute('placeholder', 'Saved, ends in wxyz')
    fireEvent.change(screen.getByLabelText('Commit name (optional)'), { target: { value: '' } })
    fireEvent.click(screen.getByTestId('server-secret-save'))
    await waitFor(() => expect(api.update).toHaveBeenCalledWith('s-1', { fields: { git_name: '' } }))
  })

  it('removes one only after a yes', async () => {
    const api = show([GITHUB])
    fireEvent.click(await screen.findByRole('button', { name: 'Remove Work GitHub' }))
    expect(api.remove).not.toHaveBeenCalled()
    fireEvent.click(await screen.findByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(api.remove).toHaveBeenCalledWith('s-1'))
  })
})

describe('what the form sends', () => {
  it('drops the old session token with the keys it belonged to', () => {
    const values = { ...AWS.fields, access_key_id: 'NEW', secret_access_key: 's' }
    expect(fieldsToSend('aws', values, AWS)).toEqual({ access_key_id: 'NEW', secret_access_key: 's', session_token: '' })
    expect(fieldsToSend('aws', { ...AWS.fields, region: 'us-east-1' }, AWS)).toEqual({ region: 'us-east-1' })
  })

  it('needs every required field, typed or saved', () => {
    expect(complete('aws', { access_key_id: 'x' })).toBe(false)
    expect(complete('aws', { access_key_id: 'x' }, AWS)).toBe(true)
  })
})
