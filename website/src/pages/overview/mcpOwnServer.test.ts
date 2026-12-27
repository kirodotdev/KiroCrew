import { describe, expect, it } from 'vitest'
import { draftFromSaved, draftToSpec, joinCommand, keepsSaved, keepTyped, newKeyRow, readOwnServers, splitCommand } from './mcpOwnServer'

/** What one pasted text would save, by name. */
const specs = (text: string) => Object.fromEntries(readOwnServers(text).drafts.map(d => [d.name, draftToSpec(d)]))

describe('readOwnServers', () => {
  it.each([
    ['a web address', 'https://mcp.deepwiki.com/mcp', { deepwiki: { url: 'https://mcp.deepwiki.com/mcp' } }],
    ['an address on this computer', 'http://127.0.0.1:8000/mcp', { 'local-server': { url: 'http://127.0.0.1:8000/mcp' } }],
    ['a command', 'npx -y @modelcontextprotocol/server-filesystem /data', { 'server-filesystem': { command: 'npx', args: ['-y', '@modelcontextprotocol/server-filesystem', '/data'] } }],
    ['a command with a version', 'npx -y @playwright/mcp@latest', { mcp: { command: 'npx', args: ['-y', '@playwright/mcp@latest'] } }],
    ['a shell prompt and variables before a command', '$ API_KEY=abc uvx weather-mcp', { 'weather-mcp': { command: 'uvx', args: ['weather-mcp'], env: { API_KEY: 'abc' } } }],
    ['a container', 'docker run -i --rm mcp/fetch', { fetch: { command: 'docker', args: ['run', '-i', '--rm', 'mcp/fetch'] } }],
    ['a script, named by its folder', 'node "/home/me/my notes/build/index.js"', { 'my-notes': { command: 'node', args: ['/home/me/my notes/build/index.js'] } }],
    ['a Windows path', 'C:\\tools\\notes.exe --stdio', { notes: { command: 'C:\\tools\\notes.exe', args: ['--stdio'] } }],
    ['the usual JSON block', '{"mcpServers":{"a":{"command":"npx","args":["-y","x"]},"b":{"url":"https://b.example/mcp"}}}', { a: { command: 'npx', args: ['-y', 'x'] }, b: { url: 'https://b.example/mcp' } }],
    ['the editor form of the block', '{"servers":{"a":{"type":"http","url":"https://a.example/mcp"}}}', { a: { url: 'https://a.example/mcp' } }],
    ['the nested editor form', '{"mcp":{"servers":{"a":{"command":"x"}}}}', { a: { command: 'x' } }],
    ['a map with no wrapper', '{"a":{"command":"x"}}', { a: { command: 'x' } }],
    ['one entry with no name', '{"command":"npx","args":["-y","weather-mcp"]}', { 'weather-mcp': { command: 'npx', args: ['-y', 'weather-mcp'] } }],
    ['the inner part a guide shows', '"a": { "command": "x", "args": ["y"] },', { a: { command: 'x', args: ['y'] } }],
    ['another tool\'s name for url', '{"mcpServers":{"a":{"serverUrl":"https://a.example/mcp"}}}', { a: { url: 'https://a.example/mcp' } }],
    ['a whole line in command', '{"a":{"command":"npx -y x"}}', { a: { command: 'npx', args: ['-y', 'x'] } }],
    ['headers and scopes', '{"a":{"url":"https://a.example/mcp","headers":{"X-Team":"red"},"scopes":["read"]}}', { a: { url: 'https://a.example/mcp', headers: { 'X-Team': 'red' }, scopes: ['read'] } }],
  ])('reads %s', (_, text, expected) => {
    expect(readOwnServers(text).error).toBeUndefined()
    expect(specs(text)).toEqual(expected)
  })

  it.each(['<your key>', 'YOUR_API_KEY', '${API_KEY}', '${input:key}', 'xxxx'])('leaves the placeholder %s empty, so it is asked for instead of saved', value => {
    const [draft] = readOwnServers(JSON.stringify({ a: { command: 'x', env: { API_KEY: value } } })).drafts
    expect(draft.keys.map(k => [k.name, k.value])).toEqual([['API_KEY', '']])
  })

  it('names the settings it cannot keep, and stays quiet about the ones it works out itself', () => {
    const read = readOwnServers('{"mcpServers":{"a":{"command":"x","type":"stdio","alwaysAllow":["t"],"timeout":60}}}')
    expect(read.ignored).toEqual(['alwaysAllow', 'timeout'])
  })

  // Adding a server here turns it on, so an entry that says "off" is told so.
  it.each([
    ['"disabled":true', ['disabled']],
    ['"enabled":false', ['enabled']],
    ['"disabled":false', []],
    ['"enabled":true', []],
  ])('names %s only when it says the server is off', (setting, ignored) => {
    expect(readOwnServers(`{"a":{"command":"x",${setting}}}`).ignored).toEqual(ignored)
  })

  it.each([
    ['broken JSON', '{"a": {'],
    ['a list', '[1, 2]'],
    ['no server', '{}'],
    ['an entry with neither a command nor an address', '{"a":{"args":["x"]}}'],
    ['variables with no command', 'API_KEY=abc'],
  ])('says what is wrong with %s', (_, text) => {
    const read = readOwnServers(text)
    expect(read.drafts).toEqual([])
    expect(read.error).toBeTruthy()
  })

  it('reads nothing from an empty box', () => {
    expect(readOwnServers('  \n')).toEqual({ drafts: [], ignored: [] })
  })
})

describe('keepTyped', () => {
  const read = (text: string) => readOwnServers(text).drafts
  const block = (over = {}, name = 'a') => JSON.stringify({ [name]: { url: 'https://a.example/mcp', headers: { Authorization: '<token>' }, ...over } })
  /** The form of `block()` with the token typed and one more header added. */
  const typed = () => {
    const [draft] = read(block())
    draft.keys[0].value = 'Bearer abc'
    return [{ ...draft, name: 'mine', keys: [...draft.keys, newKeyRow('X-Team', 'red')] }]
  }
  const values = (drafts: ReturnType<typeof read>) => Object.fromEntries(drafts[0].keys.map(k => [k.name, k.value]))

  it('keeps the name, the values and the rows typed in the form while the text is edited', () => {
    const form = typed()
    const next = keepTyped(form, read(block()), read(block({ scopes: ['read'] })), false)
    expect(next[0]).toMatchObject({ name: 'mine', rest: { scopes: ['read'] } })
    expect(values(next)).toEqual({ Authorization: 'Bearer abc', 'X-Team': 'red' })
    // The same rows, so the field someone is in is not built again.
    expect(next[0].keys.map(k => k.id)).toEqual(form[0].keys.map(k => k.id))
  })

  it('takes what the text says once it says it', () => {
    const next = keepTyped(typed(), read(block()), read(block({ url: 'https://a.example/v2', headers: { Authorization: 'Bearer text' } })), false)
    expect(next[0].target).toBe('https://a.example/v2')
    expect(values(next).Authorization).toBe('Bearer text')
  })

  it.each([
    ['another name', block({}, 'b')],
    ['the same name and another address', block({ url: 'https://b.example/mcp' })],
  ])('gives nothing typed to a server pasted over it under %s', (_, text) => {
    expect(values(keepTyped(typed(), read(block()), read(text), true))).toEqual({ Authorization: '' })
  })
})

describe('command lines', () => {
  it.each([
    [['node', '/a b/c.js', '--flag']],
    [['sh', '-c', 'echo "hi" && ls']],
    [['x', "it's", '']],
    [['C:\\Program Files\\n.exe', '--p=C:\\d\\']],
  ])('gives back the same words: %j', words => {
    expect(splitCommand(joinCommand(words))).toEqual(words)
  })
})

describe('a saved server', () => {
  const MASK = '***'

  it('keeps a stored value that was not typed again, and every field the form does not show', () => {
    const spec = { command: 'npx', args: ['-y', 'x'], env: { API_KEY: MASK, REGION: MASK }, disabledTools: ['drop'] }
    const draft = draftFromSaved('a', spec)!
    expect(draft.keys.map(k => [k.name, k.value, k.saved])).toEqual([['API_KEY', '', MASK], ['REGION', '', MASK]])
    draft.keys[1].value = 'us'
    expect(draftToSpec(draft)).toEqual({ ...spec, env: { API_KEY: MASK, REGION: 'us' } })
  })

  // The gateway refuses the marker under a name it stores nothing under. An empty
  // value it would take as typed, and the stored one would be gone.
  it('never sends an empty value for a stored one whose name was changed', () => {
    const draft = draftFromSaved('a', { command: 'x', env: { API_KEY: MASK } })!
    expect(keepsSaved(draft.keys[0])).toBe(true)
    draft.keys[0].name = 'API_KEYS'
    expect(keepsSaved(draft.keys[0])).toBe(false)
    expect(draftToSpec(draft)).toEqual({ command: 'x', env: { API_KEYS: MASK } })
    draft.keys[0].name = 'API_KEY'
    expect(keepsSaved(draft.keys[0])).toBe(true)
  })

  it('drops a removed key and a row with no name', () => {
    const draft = draftFromSaved('a', { url: 'https://a.example/mcp', headers: { 'X-Old': MASK } })!
    expect(draftToSpec({ ...draft, keys: [{ id: 'k', name: ' ', value: 'v' }] })).toEqual({ url: 'https://a.example/mcp' })
  })

  it('is left to the JSON view when the form could not give the same command back', () => {
    // A trailing backslash inside double quotes reads as an escape on the way back.
    expect(draftFromSaved('a', { command: 'x', args: ["it's a\\"] })).toBeNull()
    expect(draftFromSaved('a', {})).toBeNull()
  })
})
