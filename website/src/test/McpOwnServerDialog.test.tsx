/** Add your own server, and edit one (`McpOwnServerDialog`). */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { ApiError } from '../api/apiError'
import { api } from '../api/client'
import McpOwnServerDialog from '../pages/overview/McpOwnServerDialog'

vi.mock('../api/client', () => ({ api: { mcpCustomAdd: vi.fn(), mcpCustomGet: vi.fn(), mcpCustomUpdate: vi.fn() } }))
const mocked = vi.mocked(api)

const MASK = '***'
const onClose = vi.fn()
const onSaved = vi.fn()

function show(props: Partial<React.ComponentProps<typeof McpOwnServerDialog>> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}><MemoryRouter>
      <McpOwnServerDialog open onClose={onClose} onSaved={onSaved} {...props} />
    </MemoryRouter></QueryClientProvider>,
  )
}
/** Paste, because `type` reads a brace as a key name. */
async function paste(text: string) {
  await userEvent.click(screen.getByLabelText('Paste a web address, a command or JSON'))
  await userEvent.paste(text)
}
const button = (name: string | RegExp) => screen.getByRole('button', { name })

beforeEach(() => {
  vi.resetAllMocks()
  mocked.mcpCustomAdd.mockResolvedValue({ ok: true } as never)
  mocked.mcpCustomUpdate.mockResolvedValue({ ok: true } as never)
})

describe('adding', () => {
  it('starts in the box, with nothing to add yet', async () => {
    show()
    await waitFor(() => expect(screen.getByLabelText('Paste a web address, a command or JSON')).toHaveFocus())
    expect(button('Add and check')).toBeDisabled()
  })

  it('shows the exact command it will run, then adds the server turned on', async () => {
    show()
    await paste('npx -y weather-mcp')
    expect(screen.getByLabelText('Name')).toHaveValue('weather-mcp')
    expect(screen.getByLabelText('Command, runs on this computer')).toHaveValue('npx -y weather-mcp')
    await userEvent.click(button('Add setting'))
    await userEvent.type(screen.getByPlaceholderText('Name'), 'API_KEY')
    await userEvent.type(screen.getByLabelText('Value of API_KEY'), 'abc')
    await userEvent.click(button('Add and check'))
    expect(mocked.mcpCustomAdd).toHaveBeenCalledWith({ 'weather-mcp': { command: 'npx', args: ['-y', 'weather-mcp'], env: { API_KEY: 'abc' } } }, true)
    await waitFor(() => expect(onSaved).toHaveBeenCalledWith(['weather-mcp']))
    expect(onClose).toHaveBeenCalled()
  })

  it('hides a value whose name says it is a secret, and only that one', async () => {
    show()
    await paste('{"a":{"command":"x","env":{"API_KEY":"<key>","REGION":"<region>"}}}')
    expect(screen.getByLabelText('Value of API_KEY')).toHaveAttribute('type', 'password')
    expect(screen.getByLabelText('Value of REGION')).toHaveAttribute('type', 'text')
  })

  it('adds only the servers left ticked', async () => {
    show()
    await paste('{"mcpServers":{"a":{"command":"x"},"b":{"url":"https://b.example/mcp"}}}')
    expect(button('Add 2 servers')).toBeEnabled()
    await userEvent.click(screen.getByRole('checkbox', { name: /^a/ }))
    await userEvent.click(button('Add and check'))
    expect(mocked.mcpCustomAdd).toHaveBeenCalledWith({ b: { url: 'https://b.example/mcp' } }, true)
  })

  it('says which pasted settings are not used', async () => {
    show()
    await paste('{"a":{"command":"x","timeout":60}}')
    expect(screen.getByTestId('mcp-own-ignored')).toHaveTextContent('Not used here: timeout.')
  })

  it('keeps a key typed in the form while the pasted text is edited', async () => {
    show()
    const block = (args: string) => `{"a":{"command":"npx","args":["${args}"],"env":{"API_KEY":"<key>"}}}`
    await paste(block('one'))
    const box = screen.getByLabelText('Paste a web address, a command or JSON')
    // Someone may still be typing in the box, so the empty key takes no focus.
    expect(box).toHaveFocus()
    const key = screen.getByLabelText('Value of API_KEY')
    await userEvent.type(key, 'typed')

    // Through a state that is not JSON, as an edit in the middle of the text goes.
    const edit = (value: string) => fireEvent.change(box, { target: { value } })
    edit(block('one').slice(0, -1))
    expect(screen.queryByLabelText('Value of API_KEY')).toBeNull()
    edit(block('two'))
    expect(screen.getByLabelText('Value of API_KEY')).toHaveValue('typed')
    await userEvent.click(button('Add and check'))
    expect(mocked.mcpCustomAdd).toHaveBeenCalledWith({ a: { command: 'npx', args: ['two'], env: { API_KEY: 'typed' } } }, true)
  })

  it('gives a typed key to no other server pasted over the first', async () => {
    show()
    await paste('{"a":{"command":"x","env":{"API_KEY":"<key>"}}}')
    await userEvent.type(screen.getByLabelText('Value of API_KEY'), 'typed')
    const box = screen.getByLabelText<HTMLTextAreaElement>('Paste a web address, a command or JSON')
    await userEvent.click(box)
    box.setSelectionRange(0, box.value.length)
    await userEvent.paste('{"b":{"command":"y","env":{"API_KEY":"<key>"}}}')
    expect(screen.getAllByLabelText('Name').map(el => (el as HTMLInputElement).value)).toEqual(['b', 'API_KEY'])
    expect(screen.getByLabelText('Value of API_KEY')).toHaveValue('')
  })

  it('says that a server pasted as off is added on', async () => {
    show()
    await paste('{"a":{"command":"x","disabled":true}}')
    expect(screen.getByTestId('mcp-own-ignored')).toHaveTextContent('Not used here: disabled.')
  })

  it('says what is wrong with broken JSON and adds nothing', async () => {
    show()
    await paste('{"a": {')
    expect(screen.getByRole('alert')).toHaveTextContent('This JSON has an error')
    expect(button('Add and check')).toBeDisabled()
  })

  it('says a name is taken, and lets another one be typed', async () => {
    mocked.mcpCustomAdd.mockRejectedValueOnce(new ApiError(409, 'exists', '{"error":"exists"}'))
    show()
    await paste('npx -y weather-mcp')
    await userEvent.click(button('Add and check'))
    expect(await screen.findByTestId('mcp-own-save-error')).toHaveTextContent('A server named weather-mcp already exists.')
    expect(onSaved).not.toHaveBeenCalled()
    await userEvent.type(screen.getByLabelText('Name'), '-2')
    expect(screen.queryByTestId('mcp-own-save-error')).toBeNull()
    await userEvent.click(button('Add and check'))
    expect(mocked.mcpCustomAdd).toHaveBeenLastCalledWith({ 'weather-mcp-2': expect.anything() }, true)
  })

  it('says a policy refused it, not that something failed', async () => {
    mocked.mcpCustomAdd.mockRejectedValueOnce(new ApiError(403, 'no', '{"error":"no","code":"blocked_by_policy"}'))
    show()
    await paste('https://blocked.example/mcp')
    await userEvent.click(button('Add and check'))
    expect(await screen.findByTestId('mcp-policy-blocked')).toBeVisible()
    expect(screen.queryByTestId('mcp-own-save-error')).toBeNull()
  })

  it('stays open and says so when the server was saved but the agent did not get it', async () => {
    mocked.mcpCustomAdd.mockResolvedValueOnce({ ok: true, agent_spec_rewritten: false } as never)
    show()
    await paste('npx -y weather-mcp')
    await userEvent.click(button('Add and check'))
    expect(await screen.findByText(/could not update the agent config/)).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Add and check' })).toBeNull()
    expect(onSaved).toHaveBeenCalled()
    expect(onClose).not.toHaveBeenCalled()
  })

  it('keeps typed text on Escape, and closes an empty box', async () => {
    show()
    await userEvent.keyboard('{Escape}')
    expect(onClose).toHaveBeenCalledTimes(1)
    await paste('npx')
    await userEvent.keyboard('{Escape}')
    expect(onClose).toHaveBeenCalledTimes(1)
  })
})

describe('editing', () => {
  const remote = { name: 'team', spec: { url: 'https://a.example/mcp', headers: { Authorization: MASK } } }

  it('never shows a saved value, and leaving it empty keeps it', async () => {
    mocked.mcpCustomGet.mockResolvedValue({ name: 'notes', spec: { command: 'x', args: ['--stdio'], env: { API_KEY: MASK } } } as never)
    show({ editName: 'notes' })
    const value = await screen.findByLabelText('Value of API_KEY')
    expect(value).toHaveValue('')
    expect(value).toHaveAttribute('placeholder', 'Saved. Type to replace it')
    const command = screen.getByLabelText('Command, runs on this computer')
    await userEvent.type(command, ' --verbose')
    await userEvent.click(button('Save and check'))
    expect(mocked.mcpCustomUpdate).toHaveBeenCalledWith('notes', { command: 'x', args: ['--stdio', '--verbose'], env: { API_KEY: MASK } })
  })

  it('keeps a saved value through a typo in its name, and asks for it again under a new one', async () => {
    mocked.mcpCustomGet.mockResolvedValue({ name: 'notes', spec: { command: 'x', env: { API_KEY: MASK } } } as never)
    show({ editName: 'notes' })
    const name = await screen.findByLabelText('Name', { selector: 'fieldset input' })
    await userEvent.type(name, 'S')
    expect(screen.getByTestId('mcp-own-renamed')).toHaveTextContent('The value saved as API_KEY is not kept under a new name.')
    expect(button('Save and check')).toBeDisabled()

    await userEvent.type(name, '{Backspace}')
    expect(screen.queryByTestId('mcp-own-renamed')).toBeNull()
    await userEvent.type(name, 'S')
    await userEvent.type(screen.getByLabelText('Value of API_KEYS'), 'new')
    expect(screen.queryByTestId('mcp-own-renamed')).toBeNull()
    await userEvent.clear(screen.getByLabelText('Value of API_KEYS'))
    await userEvent.type(name, '{Backspace}')
    await userEvent.click(button('Save and check'))
    expect(mocked.mcpCustomUpdate).toHaveBeenCalledWith('notes', { command: 'x', env: { API_KEY: MASK } })
  })

  it('asks for a saved header again when the address changes, so it never goes to another server', async () => {
    mocked.mcpCustomGet.mockResolvedValue(remote as never)
    show({ editName: 'team' })
    const address = await screen.findByLabelText('Address')
    await userEvent.type(address, '/v2')
    expect(screen.getByTestId('mcp-own-retype')).toBeVisible()
    expect(button('Save and check')).toBeDisabled()
    await userEvent.type(screen.getByLabelText('Value of Authorization'), 'Bearer new')
    await userEvent.click(button('Save and check'))
    expect(mocked.mcpCustomUpdate).toHaveBeenCalledWith('team', { url: 'https://a.example/mcp/v2', headers: { Authorization: 'Bearer new' } })
  })

  it('changes to JSON and back without losing an edit', async () => {
    mocked.mcpCustomGet.mockResolvedValue({ name: 'notes', spec: { command: 'x' } } as never)
    show({ editName: 'notes' })
    await userEvent.type(await screen.findByLabelText('Command, runs on this computer'), ' --a')
    await userEvent.click(button('Edit as JSON'))
    expect(JSON.parse((screen.getByLabelText('Server setup as JSON') as HTMLTextAreaElement).value)).toEqual({ command: 'x', args: ['--a'] })
    await userEvent.click(button('Edit as form'))
    expect(screen.getByLabelText('Command, runs on this computer')).toHaveValue('x --a')
  })

  it('says when the saved setup could not be read', async () => {
    mocked.mcpCustomGet.mockRejectedValue(new Error('disk is full'))
    show({ editName: 'notes' })
    expect(await screen.findByTestId('mcp-own-load-error')).toHaveTextContent('disk is full')
    expect(button('Save and check')).toBeDisabled()
  })
})
