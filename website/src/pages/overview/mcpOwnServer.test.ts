import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import { draftFromSaved, draftToSpec, isStrayed, isUnfilled, joinCommand, keepsSaved, keepTyped, newKeyRow, prefixOf, readOwnServers, splitCommand, STORED_VALUE, twiceKey, twiceNamed, withClearedHeaders } from './mcpOwnServer'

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
    ['the JSON block with its code fences', '```json\n{"mcpServers":{"a":{"command":"x"}}}\n```', { a: { command: 'x' } }],
    ['a block fenced with tildes and Windows line ends', '~~~\r\n{"a":{"command":"x"}}\r\n~~~\r\n', { a: { command: 'x' } }],
    ['a block whose closing fence is longer', '~~~\n{"a":{"command":"x"}}\n~~~~', { a: { command: 'x' } }],
    ['a command with its code fences', '```bash\n$ npx -y weather-mcp\n```', { 'weather-mcp': { command: 'npx', args: ['-y', 'weather-mcp'] } }],
    ['the editor form of the block', '{"servers":{"a":{"type":"http","url":"https://a.example/mcp"}}}', { a: { url: 'https://a.example/mcp' } }],
    ['the nested editor form', '{"mcp":{"servers":{"a":{"command":"x"}}}}', { a: { command: 'x' } }],
    ['a map with no wrapper', '{"a":{"command":"x"}}', { a: { command: 'x' } }],
    ['one entry with no name', '{"command":"npx","args":["-y","weather-mcp"]}', { 'weather-mcp': { command: 'npx', args: ['-y', 'weather-mcp'] } }],
    ['the inner part a guide shows', '"a": { "command": "x", "args": ["y"] },', { a: { command: 'x', args: ['y'] } }],
    ['another tool\'s name for url', '{"mcpServers":{"a":{"serverUrl":"https://a.example/mcp"}}}', { a: { url: 'https://a.example/mcp' } }],
    ['a whole line in command', '{"a":{"command":"npx -y x"}}', { a: { command: 'npx', args: ['-y', 'x'] } }],
    ['a program whose path has a space', '{"a":{"command":"/Applications/My Notes.app/notes"}}', { a: { command: '/Applications/My Notes.app/notes' } }],
    ['a quoted path before its options', '"C:\\Program Files\\notes.exe" --stdio', { notes: { command: 'C:\\Program Files\\notes.exe', args: ['--stdio'] } }],
    ['a quoted program and its options in command', '{"a":{"command":"\\"/opt/My Server/bin/mcp\\" --stdio"}}', { a: { command: '/opt/My Server/bin/mcp', args: ['--stdio'] } }],
    ['a quoted program alone in command', `{"a":{"command":"'/opt/My Server/bin/mcp'"}}`, { a: { command: '/opt/My Server/bin/mcp' } }],
    ['an address with a quote mark in it', "https://example.org/o'brien/mcp", { example: { url: "https://example.org/o'brien/mcp" } }],
    ['a quoted address with another quote mark in it', `"https://example.org/o'brien/mcp"`, { example: { url: "https://example.org/o'brien/mcp" } }],
    ['a quoted web address', '"https://a.example/mcp"', { a: { url: 'https://a.example/mcp' } }],
    ['numbers and switches written without quotes', '{"a":{"command":"x","args":["--port",80],"env":{"DEBUG":true}}}', { a: { command: 'x', args: ['--port', '80'], env: { DEBUG: 'true' } } }],
    ['headers and scopes', '{"a":{"url":"https://a.example/mcp","headers":{"X-Team":"red"},"scopes":["read"]}}', { a: { url: 'https://a.example/mcp', headers: { 'X-Team': 'red' }, scopes: ['read'] } }],
  ])('reads %s', (_, text, expected) => {
    expect(readOwnServers(text).error).toBeUndefined()
    expect(specs(text)).toEqual(expected)
  })

  it.each(['{"Authorization": "Bearer abc"}', '{}', '{ }', '<a href="#">x</a>'])('keeps %s, which is a value and not a placeholder', value => {
    const [draft] = readOwnServers(JSON.stringify({ a: { command: 'x', env: { EXTRA_HEADERS: value } } })).drafts
    expect(draft.keys.map(k => [k.name, k.value, isUnfilled(k)])).toEqual([['EXTRA_HEADERS', value, false]])
  })

  it.each(['<your key>', 'YOUR_API_KEY', '${input:key}', '{api-key}', 'xxxx'])('leaves the placeholder %s empty, so it is asked for instead of saved', value => {
    const [draft] = readOwnServers(JSON.stringify({ a: { command: 'x', env: { API_KEY: value } } })).drafts
    expect(draft.keys.map(k => [k.name, k.value, isUnfilled(k)])).toEqual([['API_KEY', '', true]])
  })

  // What a README prints for a header is the word that goes before the key, too.
  it.each(['Bearer <token>', 'Bearer YOUR_TOKEN', 'bearer ${input:token}'])('asks for the key in %s and keeps the word before it', value => {
    const [draft] = readOwnServers(JSON.stringify({ a: { url: 'https://a.example/mcp', headers: { Authorization: value } } })).drafts
    const [row] = draft.keys
    expect([row.value, isUnfilled(row)]).toEqual(['', true])
    const saves = (typed: string) => { row.value = typed; return draftToSpec(draft).headers }
    expect(saves(' abc ')).toEqual({ Authorization: `${value.split(' ')[0]} abc` })
    // Someone who pastes the whole header value has the word already.
    expect(saves('Basic abc')).toEqual({ Authorization: 'Basic abc' })
    expect(prefixOf(row)).toBe('')
  })

  it.each([
    ['an empty header', { url: 'https://a.example/mcp', headers: { Authorization: '' } }],
    ['a header with only its scheme', { url: 'https://a.example/mcp', headers: { Authorization: 'Bearer ' } }],
    ['an empty key', { command: 'x', env: { API_KEY: '' } }],
  ])('asks for the key a guide leaves out as %s', (_, entry) => {
    expect(isUnfilled(readOwnServers(JSON.stringify({ a: entry })).drafts[0].keys[0])).toBe(true)
  })

  it('lets a setting that is no key stay empty, and takes a scheme as its value', () => {
    const env = { LOG_LEVEL: '', SSH_AUTH_SOCK: '', AUTH_MODE: 'basic' }
    const [draft] = readOwnServers(JSON.stringify({ a: { command: 'x', env } })).drafts
    expect(draft.keys.some(isUnfilled)).toBe(false)
    expect(draftToSpec(draft)).toEqual({ command: 'x', env })
  })

  it('keeps a header value that is a real key as it is', () => {
    const [draft] = readOwnServers('{"a":{"url":"https://a.example/mcp","headers":{"Authorization":"Bearer abc"}}}').drafts
    expect(draftToSpec(draft).headers).toEqual({ Authorization: 'Bearer abc' })
    expect(isUnfilled(draft.keys[0])).toBe(false)
  })

  // The gateway fills these in when the server starts.
  it.each(['${API_KEY}', '${env:API_KEY}'])('keeps the reference %s as the value', value => {
    const [draft] = readOwnServers(JSON.stringify({ a: { command: 'x', env: { API_KEY: value } } })).drafts
    expect(draft.keys.map(k => [k.value, isUnfilled(k)])).toEqual([[value, false]])
    expect(draftToSpec(draft)).toEqual({ command: 'x', env: { API_KEY: value } })
  })

  it.each([
    ['args', '{"a":{"command":"x","args":"-y pkg"}}', 'a.args'],
    ['a list inside args', '{"a":{"command":"x","args":[["-y"]]}}', 'a.args'],
    ['env', '{"a":{"command":"x","env":["A=1"]}}', 'a.env'],
    ['a value inside env', '{"a":{"command":"x","env":{"A":{"b":1}}}}', 'a.env'],
    ['headers', '{"a":{"url":"https://a.example/mcp","headers":null}}', 'a.headers'],
  ])('names the field when %s holds the wrong kind of value, and adds nothing', (_, text, field) => {
    const read = readOwnServers(text)
    expect(read.drafts).toEqual([])
    expect(read.error).toContain(field)
  })

  it.each([
    ['a command and an address', { command: 'x', url: 'https://a.example/mcp' }, ['a.command', 'a.url']],
    ['a command and headers', { command: 'x', headers: { A: 'b' } }, ['a.command', 'a.headers']],
    ['an address and arguments', { serverUrl: 'https://a.example/mcp', args: ['-y'] }, ['a.serverUrl', 'a.args']],
    ['an address and environment variables', { url: 'https://a.example/mcp', env: { A: 'b' } }, ['a.url', 'a.env']],
    ['two different addresses', { url: 'https://a.example/mcp', httpUrl: 'https://b.example/mcp' }, ['a.url', 'a.httpUrl']],
  ])('drops nothing from an entry with %s: it names both and adds none', (_, entry, fields) => {
    const read = readOwnServers(JSON.stringify({ a: entry }))
    expect(read.drafts).toEqual([])
    for (const field of fields) expect(read.error).toContain(`"${field}"`)
  })

  it('reads an entry whose other fields are empty', () => {
    expect(specs('{"a":{"url":"https://a.example/mcp","command":"","args":[],"env":{}}}')).toEqual({ a: { url: 'https://a.example/mcp' } })
    expect(specs('{"a":{"command":"x","url":null,"headers":{}}}')).toEqual({ a: { command: 'x' } })
  })

  it('names the settings it cannot keep, and stays quiet about the ones it works out itself', () => {
    const read = readOwnServers('{"mcpServers":{"a":{"command":"x","type":"stdio","alwaysAllow":["t"],"timeout":60}}}')
    expect(read.ignored).toEqual(['alwaysAllow', 'timeout'])
  })

  // The dialog's own switch starts on, so an entry that says "off" is told so.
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

  it('keeps a row removed in the form removed, and a new name for one, while the text is edited', () => {
    const headers = { Authorization: '<token>', 'X-Old': 'v', 'X-Team': 'red' }
    const [draft] = read(block({ headers }))
    draft.keys[0].value = 'Bearer abc'
    const form = [{ ...draft, keys: [draft.keys[0], { ...draft.keys[2], name: 'X-Group' }] }]
    const next = keepTyped(form, read(block({ headers })), read(block({ headers, scopes: ['read'] })), false)
    expect(values(next)).toEqual({ Authorization: 'Bearer abc', 'X-Group': 'red' })
    // The text says something new about the removed one, so it is back.
    const again = keepTyped(next, read(block({ headers })), read(block({ headers: { ...headers, 'X-Old': 'w' } })), false)
    expect(values(again)).toEqual({ Authorization: 'Bearer abc', 'X-Old': 'w', 'X-Group': 'red' })
  })

  it('keeps a header added under the name another one had before it was renamed', () => {
    const headers = { 'X-Old': 'v' }
    const [draft] = read(block({ headers }))
    const form = [{ ...draft, keys: [{ ...draft.keys[0], name: 'X-New' }, newKeyRow('X-Old', 'typed')] }]
    const next = keepTyped(form, read(block({ headers })), read(block({ headers, url: 'https://a.example/v2' })), false)
    expect(values(next)).toEqual({ 'X-New': 'v', 'X-Old': 'typed' })
  })

  it('sends a key typed for one address to no other, however the address changed', () => {
    const form = typed().map(d => ({ ...d, keys: d.keys.map(k => ({ ...k, typedFor: 'https://a.example' })) }))
    const moved = (url: string) => keepTyped(form, read(block()), read(block({ url })), false)[0]
    const strayed = (d: typeof form[0]) => d.keys.filter(k => isStrayed(k, d)).map(k => k.name)
    expect(strayed(moved('https://b.example/mcp'))).toEqual(['Authorization', 'X-Team'])
    expect(strayed(moved('https://a.example/v2'))).toEqual([])
    // In the form's own address field too.
    expect(strayed({ ...form[0], target: 'https://b.example/mcp' })).toEqual(['Authorization', 'X-Team'])
  })

  it('takes a key and an address the text holds together', () => {
    const headers = { Authorization: 'Bearer abc' }
    const next = keepTyped(read(block({ headers })), read(block({ headers })), read(block({ headers, url: 'https://b.example/mcp' })), false)
    expect(next[0].keys.some(k => isStrayed(k, next[0]))).toBe(false)
    expect(isStrayed(next[0].keys[0], { remote: true, target: 'https://c.example/mcp' })).toBe(true)
  })

  it.each([
    ['another name', block({}, 'b')],
    ['the same name and another address', block({ url: 'https://b.example/mcp' })],
  ])('gives nothing typed to a server pasted over it under %s', (_, text) => {
    expect(values(keepTyped(typed(), read(block()), read(text), true))).toEqual({ Authorization: '' })
  })

  it('gives nothing typed to another command pasted over it under the same name', () => {
    const local = (command: string) => JSON.stringify({ a: { command, env: { API_KEY: '<key>' } } })
    const form = read(local('one'))
    form[0].keys[0].value = 'typed'
    expect(values(keepTyped(form, read(local('one')), read(local('two')), true))).toEqual({ API_KEY: '' })
    // The same edit typed in is still the same server.
    expect(values(keepTyped(form, read(local('one')), read(local('two')), false))).toEqual({ API_KEY: 'typed' })
  })

  it('keeps what was typed for each of several servers that did not change', () => {
    const two = (b: string) => JSON.stringify({ a: { command: 'x', env: { A_KEY: '<key>' } }, b: { command: b, env: { B_KEY: '<key>' } } })
    const form = read(two('y'))
    form[0].keys[0].value = 'typed a'
    form[1].keys[0].value = 'typed b'
    const next = keepTyped(form, read(two('y')), read(two('z')), false)
    expect(next.map(d => d.keys[0].value)).toEqual(['typed a', ''])
  })
})

describe('two servers under one name', () => {
  const read = (text: string) => readOwnServers(text).drafts

  it('gives a server its own name back when the new text calls another one by the name typed for it', () => {
    const before = '{"example":{"command":"x","env":{"KEY":"<key>"}}}'
    const [form] = read(before)
    const typed = [{ ...form, name: 'work', keys: [{ ...form.keys[0], value: 'abc' }] }]
    const next = keepTyped(typed, read(before), read('{"example":{"command":"x","env":{"KEY":"<key>"}},"work":{"command":"y"}}'), true)
    expect(next.map(d => [d.name, d.target])).toEqual([['example', 'x'], ['work', 'y']])
    expect(next[0].keys[0].value).toBe('abc')
    expect(twiceNamed(next)).toBeUndefined()
  })

  it('names the one that is there twice, spaces around it or not', () => {
    expect(twiceNamed(read('{"work":{"command":"x"},"work ":{"command":"y"},"b":{"command":"z"}}'))).toBe('work')
  })
})

describe('one name twice in one server', () => {
  const draft = (remote: boolean, ...names: string[]) => ({ name: 'a', remote, target: 'x', keys: names.map(n => newKeyRow(n, 'v')), rest: {} })

  it('is found with spaces around it, and in a header in any capitals', () => {
    expect(twiceKey(draft(false, 'A_KEY', 'B', ' A_KEY '))).toBe('A_KEY')
    expect(twiceKey(draft(true, 'X-Team', 'x-team'))).toBe('x-team')
  })

  it('is not two variables that differ in capitals, nor two rows with no name yet', () => {
    expect(twiceKey(draft(false, 'a_key', 'A_KEY', '', ' '))).toBeUndefined()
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
  const MASK = STORED_VALUE

  it('knows a stored value by the words the gateway puts there', () => {
    expect(readFileSync(resolve(process.cwd(), '../src/kiro_crew/mcp_discovery_server_info.py'), 'utf8')).toContain(`MCP_REDACTED_HEADER_VALUE = "${STORED_VALUE}"`)
  })

  it('shows a value typed in the JSON view as typed, and not as a stored one', () => {
    const spec = { url: 'https://a.example/mcp', headers: { Authorization: 'Bearer new', 'X-Old': MASK } }
    const draft = draftFromSaved('a', spec)!
    expect(draft.keys.map(k => [k.value, k.saved])).toEqual([['Bearer new', undefined], ['', MASK]])
    expect(draftToSpec(draft)).toEqual(spec)
  })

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

  it.each([
    ['args that are no list', { command: 'x', args: '-y' }],
    ['no value for args', { command: 'x', args: null }],
    ['a number in env', { command: 'x', env: { PORT: 80 } }],
    ['a list for headers', { url: 'https://a.example/mcp', headers: ['a'] }],
    ['an address that is no text', { url: 5 }],
  ])('is left to the JSON view with %s', (_, spec) => {
    expect(draftFromSaved('a', spec as never)).toBeNull()
  })

  // The gateway keeps the stored headers when the field is absent.
  it('says so when its last header was removed, and only then', () => {
    const url = 'https://a.example/mcp'
    const saved = { url, headers: { 'X-Old': MASK } }
    expect(withClearedHeaders({ url }, saved)).toEqual({ url, headers: {} })
    expect(withClearedHeaders({ url, headers: { 'X-New': 'v' } }, saved)).toEqual({ url, headers: { 'X-New': 'v' } })
    expect(withClearedHeaders({ url }, { url })).toEqual({ url })
    expect(withClearedHeaders({ command: 'x' }, saved)).toEqual({ command: 'x' })
  })
})
