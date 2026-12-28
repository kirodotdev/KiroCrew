/** Add your own server, and edit one (`McpOwnServerDialog`). */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { ApiError } from '../api/apiError'
import { api } from '../api/client'
import McpOwnServerDialog from '../pages/overview/McpOwnServerDialog'
import { STORED_VALUE as MASK } from '../pages/overview/mcpOwnServer'

vi.mock('../api/client', () => ({ api: { mcpCustomAdd: vi.fn(), mcpCustomGet: vi.fn(), mcpCustomUpdate: vi.fn() } }))
const mocked = vi.mocked(api)

const onClose = vi.fn()
const onSaved = vi.fn()

let client: QueryClient
function show(props: Partial<React.ComponentProps<typeof McpOwnServerDialog>> = {}) {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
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
    await waitFor(() => expect(onSaved).toHaveBeenCalledWith(['weather-mcp'], true, true))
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

  it('asks for the values several servers still need, only for the ones left ticked', async () => {
    show()
    await paste('{"mcpServers":{"a":{"command":"x","env":{"A_KEY":"<key>","REGION":"us"}},"b":{"url":"https://b.example/mcp","headers":{"Authorization":"<token>"}}}}')
    expect(screen.getByTestId('mcp-own-unfilled')).toHaveTextContent('A_KEY')
    expect(screen.getByTestId('mcp-own-unfilled')).toHaveTextContent('Authorization')
    expect(button('Add 2 servers')).toBeDisabled()

    await userEvent.type(screen.getByLabelText('Value of A_KEY for a'), 'abc')
    expect(button('Add 2 servers')).toBeDisabled()
    await userEvent.click(screen.getByRole('checkbox', { name: /^b/ }))
    expect(screen.queryByLabelText('Value of Authorization for b')).toBeNull()
    expect(screen.queryByTestId('mcp-own-unfilled')).toBeNull()
    await userEvent.click(button('Add and check'))
    expect(mocked.mcpCustomAdd).toHaveBeenCalledWith({ a: { command: 'x', env: { A_KEY: 'abc', REGION: 'us' } } }, true)
  })

  it('shows the word it puts before a typed key, for one server and for several', async () => {
    const block = (names: string[]) => JSON.stringify(Object.fromEntries(names.map(n => [n, { url: `https://${n}.example/mcp`, headers: { Authorization: 'Bearer <token>' } }])))
    show()
    await paste(block(['a']))
    expect(button('Add and check')).toBeDisabled()
    expect(screen.getByTestId('mcp-key-prefix')).toHaveTextContent('Bearer')
    await userEvent.type(screen.getByLabelText('Value of Authorization'), 'abc')
    expect(button('Add and check')).toBeEnabled()

    fireEvent.change(screen.getByLabelText('Paste a web address, a command or JSON'), { target: { value: block(['a', 'b']) } })
    expect(screen.getAllByTestId('mcp-key-prefix')).toHaveLength(2)
    await userEvent.type(screen.getByLabelText('Value of Authorization for b'), 'Bearer def')
    expect(screen.getAllByTestId('mcp-key-prefix')).toHaveLength(1)
    await userEvent.click(button('Add 2 servers'))
    expect(mocked.mcpCustomAdd).toHaveBeenCalledWith({
      a: { url: 'https://a.example/mcp', headers: { Authorization: 'Bearer abc' } },
      b: { url: 'https://b.example/mcp', headers: { Authorization: 'Bearer def' } },
    }, true)
  })

  it('adds nothing while two of the servers have one name, and says which', async () => {
    show()
    await paste('{"work":{"command":"x"},"work ":{"command":"y"}}')
    expect(screen.getByTestId('mcp-own-twice')).toHaveTextContent('Two of these servers are called work.')
    expect(button('Add 2 servers')).toBeDisabled()
    await userEvent.click(screen.getAllByRole('checkbox')[1])
    expect(screen.queryByTestId('mcp-own-twice')).toBeNull()
    await userEvent.click(button('Add and check'))
    expect(mocked.mcpCustomAdd).toHaveBeenCalledWith({ work: { command: 'x' } }, true)
  })

  it('adds nothing while a value the guide asked for is empty', async () => {
    show()
    await paste('{"a":{"command":"x","env":{"API_KEY":"<key>"}}}')
    expect(button('Add and check')).toBeDisabled()
    await userEvent.type(screen.getByLabelText('Value of API_KEY'), 'abc')
    expect(button('Add and check')).toBeEnabled()
  })

  it('shows a reference to a variable as text, for it is no secret', async () => {
    show()
    await paste('{"a":{"command":"x","env":{"API_KEY":"${MY_KEY}"}}}')
    expect(screen.getByLabelText('Value of API_KEY')).toHaveAttribute('type', 'text')
    expect(button('Add and check')).toBeEnabled()
  })

  it('reads the store again after adding, so Browse marks the server as added', async () => {
    show()
    const invalidate = vi.spyOn(client, 'invalidateQueries')
    await paste('npx -y weather-mcp')
    await userEvent.click(button('Add and check'))
    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ['mcp-discover'] }))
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

  it('adds a server switched off when its switch here is turned off first', async () => {
    show()
    await paste('npx -y weather-mcp')
    const on = screen.getByRole('switch', { name: 'Kiro Crew' })
    expect(on).toBeChecked()
    await userEvent.click(on)
    // Nothing is checked on a server that stays off.
    await userEvent.click(button('Add'))
    expect(mocked.mcpCustomAdd).toHaveBeenCalledWith({ 'weather-mcp': expect.anything() }, false)
  })

  it('adds several servers switched off with the same switch', async () => {
    show()
    await paste('{"a":{"command":"x"},"b":{"command":"y"}}')
    await userEvent.click(screen.getByRole('switch', { name: 'Kiro Crew' }))
    await userEvent.click(button('Add 2 servers'))
    expect(mocked.mcpCustomAdd).toHaveBeenCalledWith({ a: { command: 'x' }, b: { command: 'y' } }, false)
  })

  it('keeps a server unticked while the text is edited, and starts over with other text', async () => {
    show()
    const block = (args: string) => `{"a":{"command":"x"},"b":{"command":"y","args":["${args}"]}}`
    await paste(block('one'))
    await userEvent.click(screen.getByRole('checkbox', { name: /^a/ }))
    const box = screen.getByLabelText('Paste a web address, a command or JSON')
    const edit = (value: string) => fireEvent.change(box, { target: { value } })
    edit(block('one').slice(0, -1))
    edit(block('two'))
    expect(screen.getByRole('checkbox', { name: /^a/ })).not.toBeChecked()

    // The one server left has no box to tick again, so it is added.
    edit('{"a":{"command":"x"}}')
    expect(button('Add and check')).toBeEnabled()

    const pasteOver = (value: string) => fireEvent.input(box, { target: { value }, inputType: 'insertFromPaste' })
    pasteOver(block('three'))
    expect(screen.getByRole('checkbox', { name: /^a/ })).not.toBeChecked()
    pasteOver('{"a":{"command":"other"},"c":{"command":"z"}}')
    expect(screen.getByRole('checkbox', { name: /^a/ })).toBeChecked()
    await userEvent.click(screen.getByRole('checkbox', { name: /^a/ }))
    edit('')
    edit(block('one'))
    expect(screen.getByRole('checkbox', { name: /^a/ })).toBeChecked()
  })

  it('asks for a typed header again when the address goes to another host', async () => {
    show()
    await paste('{"a":{"url":"https://a.example/mcp","headers":{"Authorization":"Bearer <token>"}}}')
    await userEvent.type(screen.getByLabelText('Value of Authorization'), 'abc')
    const address = screen.getByLabelText('Address')
    fireEvent.change(address, { target: { value: 'https://b.example/mcp' } })
    expect(screen.getByTestId('mcp-own-retype')).toBeVisible()
    expect(screen.getByLabelText('Value of Authorization')).toHaveValue('')
    expect(button('Add and check')).toBeDisabled()
    // Back at its own address the value is still there.
    fireEvent.change(address, { target: { value: 'https://a.example/v2' } })
    expect(screen.getByLabelText('Value of Authorization')).toHaveValue('abc')
    fireEvent.change(address, { target: { value: 'https://b.example/mcp' } })
    await userEvent.type(screen.getByLabelText('Value of Authorization'), 'def')
    await userEvent.click(button('Add and check'))
    expect(mocked.mcpCustomAdd).toHaveBeenCalledWith({ a: { url: 'https://b.example/mcp', headers: { Authorization: 'Bearer def' } } }, true)
  })

  it('asks for that header again, or drops it, when another server joins the text', async () => {
    const a = '"a":{"url":"https://a.example/mcp","headers":{"Authorization":"Bearer <token>","X-Team":"red"}}'
    show()
    await paste(`{${a}}`)
    await userEvent.type(screen.getByLabelText('Value of Authorization'), 'abc')
    fireEvent.change(screen.getByLabelText('Address'), { target: { value: 'https://b.example/mcp' } })
    fireEvent.change(screen.getByLabelText('Paste a web address, a command or JSON'), { target: { value: `{${a},"c":{"command":"x"}}` } })
    const token = screen.getByLabelText('Value of Authorization for a')
    expect(token).toHaveValue('')
    expect(screen.getByTestId('mcp-own-retype')).toBeVisible()
    expect(button('Add 2 servers')).toBeDisabled()
    await userEvent.type(token, 'def')
    expect(token).toHaveValue('def')
    expect(button('Add 2 servers')).toBeDisabled()
    await userEvent.click(button('Remove X-Team'))
    await userEvent.click(button('Add 2 servers'))
    expect(mocked.mcpCustomAdd).toHaveBeenCalledWith({ a: { url: 'https://b.example/mcp', headers: { Authorization: 'Bearer def' } }, c: { command: 'x' } }, true)
  })

  it('adds nothing while one header is there twice, and says which', async () => {
    show()
    await paste('{"a":{"url":"https://a.example/mcp","headers":{"X-Team":"red"}}}')
    await userEvent.click(button('Add header'))
    await userEvent.type(screen.getAllByPlaceholderText('Name')[1], 'x-team')
    expect(screen.getByTestId('mcp-own-key-twice')).toHaveTextContent('x-team is in this list twice.')
    expect(button('Add and check')).toBeDisabled()
    await userEvent.type(screen.getAllByPlaceholderText('Name')[1], '-2')
    expect(screen.queryByTestId('mcp-own-key-twice')).toBeNull()
    expect(button('Add and check')).toBeEnabled()
  })

  it('takes no edit while the server is being saved, nor once it is', async () => {
    let answer = (_: unknown) => {}
    mocked.mcpCustomAdd.mockReturnValueOnce(new Promise(resolve => { answer = resolve }) as never)
    show()
    await paste('npx -y weather-mcp')
    const fields = () => [screen.getByLabelText('Paste a web address, a command or JSON'), screen.getByLabelText('Name'), screen.getByLabelText('Command, runs on this computer'), button('Add setting')]
    for (const field of fields()) expect(field).toBeEnabled()
    await userEvent.click(button('Add and check'))
    for (const field of fields()) expect(field).toBeDisabled()
    answer({ ok: true, agent_spec_rewritten: false })
    expect(await screen.findByText(/could not update the agent config/)).toBeVisible()
    for (const field of fields()) expect(field).toBeDisabled()
  })

  it('takes edits again after a save that failed', async () => {
    mocked.mcpCustomAdd.mockRejectedValueOnce(new Error('disk is full'))
    show()
    await paste('npx -y weather-mcp')
    await userEvent.click(button('Add and check'))
    await screen.findByTestId('mcp-own-save-error')
    expect(screen.getByLabelText('Name')).toBeEnabled()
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

  it('keeps the gateway\'s own words for a refusal that is not about the name', async () => {
    mocked.mcpCustomAdd.mockRejectedValueOnce(new ApiError(409, 'mcp.json has comments', '{"error":"mcp.json has comments","code":"config_has_comments"}'))
    show()
    await paste('npx -y weather-mcp')
    await userEvent.click(button('Add and check'))
    expect(await screen.findByTestId('mcp-own-save-error')).toHaveTextContent('mcp.json has comments')
    expect(screen.queryByText(/already exists/)).toBeNull()
  })

  it('says a name is taken, and lets another one be typed', async () => {
    mocked.mcpCustomAdd.mockRejectedValueOnce(new ApiError(409, 'name already in use', '{"error":"name already in use","conflicts":["weather-mcp"]}'))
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
    expect(onSaved).toHaveBeenCalledWith(['weather-mcp'], false, true)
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

  it('tells the gateway when the last header was removed', async () => {
    mocked.mcpCustomGet.mockResolvedValue(remote as never)
    show({ editName: 'team' })
    await userEvent.click(await screen.findByRole('button', { name: 'Remove Authorization' }))
    await userEvent.click(button('Save and check'))
    expect(mocked.mcpCustomUpdate).toHaveBeenCalledWith('team', { url: 'https://a.example/mcp', headers: {} })
  })

  it('never replaces an edit with a setup read later, and offers that one instead', async () => {
    mocked.mcpCustomGet.mockResolvedValue({ name: 'notes', spec: { command: 'x' } } as never)
    show({ editName: 'notes' })
    const command = await screen.findByLabelText('Command, runs on this computer')
    await userEvent.type(command, ' --mine')
    mocked.mcpCustomGet.mockResolvedValue({ name: 'notes', spec: { command: 'x', args: ['--theirs'] } } as never)
    await client.refetchQueries({ queryKey: ['mcp-custom-spec', 'notes'] })
    expect(await screen.findByTestId('mcp-own-changed')).toBeVisible()
    expect(command).toHaveValue('x --mine')

    await userEvent.click(button('Load the new setup'))
    expect(screen.getByLabelText('Command, runs on this computer')).toHaveValue('x --theirs')
    expect(screen.queryByTestId('mcp-own-changed')).toBeNull()
  })

  it('takes a setup read later when nothing was typed', async () => {
    mocked.mcpCustomGet.mockResolvedValue({ name: 'notes', spec: { command: 'x' } } as never)
    show({ editName: 'notes' })
    await screen.findByLabelText('Command, runs on this computer')
    mocked.mcpCustomGet.mockResolvedValue({ name: 'notes', spec: { command: 'y' } } as never)
    await client.refetchQueries({ queryKey: ['mcp-custom-spec', 'notes'] })
    await waitFor(() => expect(screen.getByLabelText('Command, runs on this computer')).toHaveValue('y'))
    expect(screen.queryByTestId('mcp-own-changed')).toBeNull()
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

  it('shows a header typed as JSON as typed, not as saved', async () => {
    mocked.mcpCustomGet.mockResolvedValue(remote as never)
    show({ editName: 'team' })
    await userEvent.click(await screen.findByRole('button', { name: 'Edit as JSON' }))
    const next = { url: 'https://a.example/mcp', headers: { Authorization: 'Bearer new', 'X-Old': MASK } }
    fireEvent.change(screen.getByLabelText('Server setup as JSON'), { target: { value: JSON.stringify(next) } })
    await userEvent.click(button('Edit as form'))
    expect(screen.getByLabelText('Value of Authorization')).toHaveValue('Bearer new')
    expect(screen.getByLabelText('Value of X-Old')).toHaveAttribute('placeholder', 'Saved. Type to replace it')
  })

  it('writes no JSON from a form that would lose a value in it', async () => {
    mocked.mcpCustomGet.mockResolvedValue({ name: 'team', spec: { url: 'https://a.example/mcp', headers: { 'X-One': MASK, 'X-Two': MASK } } } as never)
    show({ editName: 'team' })
    const names = await screen.findAllByLabelText('Name', { selector: 'fieldset input' })
    fireEvent.change(names[1], { target: { value: 'X-One' } })
    await userEvent.type(screen.getAllByLabelText('Value of X-One')[1], 'new')
    expect(screen.getByTestId('mcp-own-key-twice')).toBeVisible()
    expect(button('Edit as JSON')).toBeDisabled()
    expect(button('Save and check')).toBeDisabled()
  })

  it('says when the saved setup could not be read', async () => {
    mocked.mcpCustomGet.mockRejectedValue(new Error('disk is full'))
    show({ editName: 'notes' })
    expect(await screen.findByTestId('mcp-own-load-error')).toHaveTextContent('disk is full')
    expect(button('Save and check')).toBeDisabled()
  })
})
