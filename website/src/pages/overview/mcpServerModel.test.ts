/**
 * The MCP Servers page's rules as tables: one row per state a server can be in.
 * The page and its details read every word, group and button from these functions,
 * so a state that is missing here has no pinned answer anywhere.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../api/apiError'
import type { McpServer } from '../../types'
import {
  MCP_STATUS_KINDS, lastCheckedAt, listedNoTools, mcpFix, mcpGroup, mcpReasonLine, mcpStatusKind, onlyInAgentConfig, pruneStagedScopes, pruneStagedTools, readingIsAged, takenName,
  type McpFix, type McpStatusKind, type PendingChange,
} from './mcpServerModel'

const NOW = new Date('2026-06-15T12:00:00Z')
const FILE = '~/.kiro/settings/mcp.json'

/** A program that runs on this computer. */
const local = (over: Partial<McpServer> = {}): McpServer => ({
  name: 'notes', command: 'notes-mcp', status: 'ok', source: 'kirocrew', enabled: true, tools: ['read', 'write'], ...over,
})
/** A server that runs elsewhere. */
const remote = (over: Partial<McpServer> = {}): McpServer => local({ command: '', url: 'https://mcp.example.test/mcp', ...over })

const challenged: Partial<McpServer> = { status: 'needs_auth', authChallenge: true, tools: [] }
const sharedOff: Partial<McpServer> = { status: 'disabled', enabled: false, disabledIn: 'shared', disabledInFile: FILE }
const stopped: Partial<McpServer> = { status: 'outdated', probeFailing: true, probeFailures: 3 }
/** Stopped too, but it answered after the failure that is still on record. */
const answered: Partial<McpServer> = { ...stopped, lastError: 'HTTP 502', answeredSinceFailure: true }
const minutesAgo = (n: number) => NOW.getTime() / 1000 - n * 60

/** [state, server, status, row line] for every state a listed server can be in. */
const STATES: [string, McpServer, McpStatusKind, string][] = [
  ['answered a check', local({ probeMode: 'handshake' }), 'connected', '2 tools'],
  ['answered and offers one tool', local({ tools: ['read'] }), 'connected', '1 tool'],
  ['answered and offers no tool', local({ tools: [] }), 'connected', ''],
  ['only declares its tools, never started', local({ probeMode: 'declared' }), 'not_checked', '2 tools'],
  ['answered, but refuses the sign-in Crew holds', remote({ authCrewHeld: true, authGrantRefused: true }), 'sign_in_needed', 'Your sign-in expired.'],

  ['asks for OAuth and nobody signed in', remote({ ...challenged, authGrantPresent: false }), 'sign_in_needed', ''],
  ['asks for OAuth and a grant exists', remote({ ...challenged, authGrantPresent: true }), 'signed_in', ''],
  ['asks for OAuth and refused the grant Crew holds', remote({ ...challenged, authGrantPresent: true, authCrewHeld: true, authGrantRefused: true }), 'sign_in_needed', 'Your sign-in expired.'],
  ['refused an anonymous check with no challenge, and the grant Crew holds', remote({ status: 'needs_auth', tools: [], authCrewHeld: true, authGrantRefused: true }), 'sign_in_needed', 'Your sign-in expired.'],
  ['refused the grant Crew holds and has an old reading', remote({ status: 'outdated', probedAt: minutesAgo(120), authCrewHeld: true, authGrantRefused: true }), 'sign_in_needed', 'Your sign-in expired.'],
  ['refused the grant Crew holds and is off', remote({ status: 'disabled', enabled: false, disabledIn: 'kirocrew', authCrewHeld: true, authGrantRefused: true }), 'off', '2 tools'],
  // Silence is not "no grant": the owner of a working server is not told to sign in.
  ['asks for OAuth, grant unknown', remote(challenged), 'not_checked', 'It asks for a sign-in. Try it in a chat.'],
  ['refused an anonymous check with no challenge', remote({ status: 'needs_auth', authGrantPresent: false }), 'not_checked', 'It asks for a sign-in. Try it in a chat.'],

  ['runs here and stopped before answering', local({ status: 'error', error: 'exited with code 1' }), 'cant_start', 'Its program stopped before it answered.'],
  ['runs here and its program is missing', local({ status: 'error', lastErrorHint: 'command_not_found' }), 'cant_start', 'Its program is not installed.'],
  ['runs here and misses a key', local({ status: 'error', lastErrorHint: 'env_missing' }), 'cant_start', 'A key it needs is not set.'],
  // It did start: it only never answered.
  ['runs here and timed out', local({ status: 'error', lastErrorHint: 'timeout' }), 'cant_connect', 'It took too long to answer.'],
  ['runs elsewhere and answered with an error', remote({ status: 'error', error: 'HTTP 500' }), 'cant_connect', 'The server answered HTTP 500.'],
  ['runs elsewhere and failed when asked for its tools', remote({ status: 'error', error: 'tools/list: HTTP 403' }), 'cant_connect', 'The server answered HTTP 403.'],
  ['runs elsewhere and could not be reached', remote({ status: 'error', error: 'connection refused' }), 'cant_connect', 'The last check failed.'],
  ['runs elsewhere and refused its key', remote({ status: 'error', lastErrorHint: 'auth_rejected' }), 'cant_connect', 'The server refused the key.'],
  ['runs elsewhere and timed out', remote({ status: 'error', lastErrorHint: 'timeout' }), 'cant_connect', 'It took too long to answer.'],

  // Checks stopped after repeated failures: the failure is still the news.
  ['is stopped and ran on this computer', local(stopped), 'cant_start', 'Its program stopped before it answered.'],
  ['is stopped and is remote', remote(stopped), 'cant_connect', 'The last check failed.'],
  ['is stopped after an error answer', remote({ ...stopped, lastError: 'HTTP 502' }), 'cant_connect', 'The server answered HTTP 502.'],
  ['is stopped, right after a gateway start', remote({ ...stopped, status: 'unknown', lastError: 'HTTP 502' }), 'cant_connect', 'The server answered HTTP 502.'],
  ['is stopped after a failure that carried a challenge', remote({ ...stopped, lastError: 'HTTP 400', authChallenge: true, authGrantPresent: false }), 'cant_connect', 'The server answered HTTP 400.'],
  ['is stopped and has answered since', remote(answered), 'not_checked', '2 tools'],
  ['is stopped and has asked for OAuth since', remote({ ...answered, authChallenge: true, authGrantPresent: false }), 'sign_in_needed', ''],
  ['is stopped, has asked for OAuth since and a grant exists', remote({ ...answered, authChallenge: true, authGrantPresent: true }), 'signed_in', '2 tools'],
  ['is stopped and has asked for OAuth since, grant unknown', remote({ ...answered, authChallenge: true }), 'not_checked', 'It asks for a sign-in. Try it in a chat.'],
  ['failed once and has an old reading', remote({ status: 'outdated', probeFailures: 1, probeFailing: false, lastError: 'HTTP 502', probedAt: minutesAgo(120) }), 'not_checked', 'Last checked 2h ago.'],

  ['has an old reading', local({ status: 'outdated', probedAt: minutesAgo(120) }), 'not_checked', 'Last checked 2h ago.'],
  ['was refused before any start', local({ status: 'outdated', error: 'its secret:// reference is read by the gateway', probedAt: minutesAgo(1) }), 'not_checked', 'It starts when a chat starts.'],
  ['is started by the gateway', local({ status: 'routed' }), 'not_checked', 'It starts when a chat starts.'],
  ['is run by the organization', local({ command: '', status: 'registry', tools: [] }), 'not_checked', 'Your organization runs it.'],
  ['was never read', local({ status: 'unknown', tools: [] }), 'not_checked', ''],
  ['has a state only a newer gateway knows', local({ status: 'hibernating' }), 'not_checked', '2 tools'],

  ['was left out of the agent, its program missing', local({ agentDropped: { command: 'uvx', reason: 'command_not_found' } }), 'cant_start', 'uvx is not installed.'],

  ['is off in Kiro Crew', local({ status: 'disabled', enabled: false, disabledIn: 'kirocrew' }), 'off', '2 tools'],
  ['is off, whatever its last check said', local({ status: 'error', enabled: false, disabledIn: 'kirocrew' }), 'off', '2 tools'],
  ['is off in a Kiro config file', local(sharedOff), 'off', 'Turned off in a Kiro config file.'],
  ['has a "disabled" value that is not a boolean', local({ ...sharedOff, disabledReason: 'invalid' }), 'cant_start', 'Its "disabled" setting is not true or false.'],

  ['is blocked by policy', local({ policyBlocked: 'Not approved.' }), 'blocked', 'Your organization does not allow this server.'],
  ['is blocked by policy and off too', local({ ...sharedOff, policyBlocked: 'Not approved.' }), 'blocked', 'Your organization does not allow this server.'],
]

beforeEach(() => { vi.useFakeTimers({ now: NOW, toFake: ['Date'] }) })
afterEach(() => { vi.useRealTimers() })

describe('takenName', () => {
  const refusal = (status: number, body: unknown) => new ApiError(status, 'x', typeof body === 'string' ? body : JSON.stringify(body))
  it.each<[string, unknown, string]>([
    ['the oldest answer, which lists the name', refusal(409, { error: 'name already in use', conflicts: ['Notes'] }), 'Notes'],
    ['a name in use', refusal(409, { error: 'x', code: 'mcp_server_name_in_use' }), 'asked'],
    ['a name two servers share', refusal(409, { error: 'x', code: 'mcp_server_name_ambiguous' }), 'asked'],
    ['an answer that is not JSON', refusal(409, 'conflict'), 'asked'],
    ['a config file it must not rewrite', refusal(409, { error: 'x', code: 'config_has_comments' }), ''],
    ['another status', refusal(400, { error: 'x' }), ''],
    ['no answer at all', new Error('offline'), ''],
  ])('reads %s', (_, err, name) => {
    expect(takenName(err, 'asked')).toBe(name)
  })
})

describe('mcpStatusKind', () => {
  it.each(STATES)('a server that %s', (_state, server, kind) => {
    expect(mcpStatusKind(server)).toBe(kind)
  })

  it.each<[string, McpServer, McpStatusKind]>([
    ['answered before', local(), 'checking'],
    ['failed before', local({ status: 'error' }), 'checking'],
    // No check runs for these, so none is ever shown running.
    ['is off', local({ status: 'disabled', enabled: false }), 'off'],
    ['is blocked by policy', local({ policyBlocked: 'Not approved.' }), 'blocked'],
    ['has an invalid "disabled" value', local({ ...sharedOff, disabledReason: 'invalid' }), 'cant_start'],
  ])('while a check runs, a server that %s', (_state, server, kind) => {
    expect(mcpStatusKind(server, true)).toBe(kind)
  })
})

describe('mcpReasonLine', () => {
  it.each(STATES)('a server that %s', (_state, server, kind, line) => {
    expect(mcpReasonLine(server, kind)).toBe(line)
  })

  it('says so when the sign-in it needs cannot be done from here', () => {
    const s = remote({ ...challenged, authGrantPresent: false })
    expect(mcpReasonLine(s, 'sign_in_needed', { signInUnsupported: true })).toBe("It can't be signed in to from here.")
  })
})

describe('onlyInAgentConfig', () => {
  it.each<[string, Partial<McpServer>, boolean]>([
    ['no settings file holds', { kirocrewManaged: false, presence: { kirocrew: true, kiroGlobal: false } }, true],
    ["Kiro Crew's own file holds", { kirocrewManaged: true, presence: { kirocrew: true, kiroGlobal: false } }, false],
    ['is off in Kiro Crew, whose file holds it', { kirocrewManaged: true, presence: { kirocrew: false, kiroGlobal: false } }, false],
    ["Kiro's file holds", { kirocrewManaged: false, presence: { kirocrew: true, kiroGlobal: true } }, false],
    ["another tool's file holds", { kirocrewManaged: false, presence: { kirocrew: true, kiroGlobal: false, claudeCode: true } }, false],
    ['an older gateway says nothing about', {}, false],
  ])('a server that %s', (_state, over, expected) => {
    expect(onlyInAgentConfig(remote(over))).toBe(expected)
  })
})

describe('mcpGroup', () => {
  it.each<[McpStatusKind, ReturnType<typeof mcpGroup>]>([
    ['sign_in_needed', 'attention'],
    ['cant_connect', 'attention'],
    ['cant_start', 'attention'],
    ['blocked', 'attention'],
    ['connected', 'ready'],
    ['signed_in', 'ready'],
    ['not_checked', 'ready'],
    ['checking', 'ready'],
    ['off', 'off'],
  ])('puts %s under %s', (kind, group) => {
    expect(mcpGroup(kind)).toBe(group)
  })

  it('has a legend entry for every status a server settles on', () => {
    expect([...new Set(STATES.map(([, , kind]) => kind))].sort()).toEqual([...MCP_STATUS_KINDS].sort())
  })
})

describe('mcpFix', () => {
  const own: Partial<McpServer> = { kirocrewManaged: true }
  it.each<[string, McpServer, McpFix | null]>([
    ['answered', local(own), null],
    ['is signed in', remote({ ...challenged, authGrantPresent: true }), null],
    ['cannot be checked from here', local({ ...own, status: 'routed' }), null],
    ['is off in Kiro Crew', local({ ...own, status: 'disabled', enabled: false, disabledIn: 'kirocrew' }), null],
    ['is blocked by policy', local({ ...own, policyBlocked: 'Not approved.' }), null],
    ['needs a sign-in', remote({ ...challenged, authGrantPresent: false }), 'sign_in'],

    ['is off in a Kiro config file', local(sharedOff), 'copy_path'],
    ['is off in a Kiro config file, though Kiro Crew holds it too', local({ ...own, ...sharedOff }), 'copy_path'],
    ['has an invalid "disabled" value there', local({ ...sharedOff, disabledReason: 'invalid' }), 'copy_path'],
    ['is off in a config the gateway cannot name', local({ ...sharedOff, disabledInFile: null }), null],

    ['Kiro Crew owns and does not start', local({ ...own, status: 'error' }), 'edit'],
    ['Kiro Crew owns and is stopped, on this computer', local({ ...own, ...stopped }), 'edit'],
    ['Kiro Crew owns and is stopped, elsewhere', remote({ ...own, ...stopped }), 'reconnect'],
    ['Kiro Crew owns and did not answer', remote({ ...own, status: 'error' }), 'reconnect'],
    ['Kiro Crew owns and timed out', local({ ...own, status: 'error', lastErrorHint: 'timeout' }), 'reconnect'],
    ['Kiro Crew owns and misses a key', local({ ...own, status: 'error', lastErrorHint: 'env_missing' }), 'fix_key'],
    ['Kiro Crew owns and refused its key', remote({ ...own, status: 'error', lastErrorHint: 'auth_rejected' }), 'fix_key'],

    // Nothing here can write these entries, so the one step left is a new try.
    ['a Kiro config file holds and does not start', local({ status: 'error' }), 'reconnect'],
    ['a Kiro config file holds and misses a key', local({ status: 'error', lastErrorHint: 'env_missing' }), 'reconnect'],
    ['an app brings and does not start', local({ ...own, app: 'notes-app', status: 'error' }), 'reconnect'],
    ['is built in and does not start', local({ ...own, builtin: true, status: 'error' }), 'reconnect'],
  ])('for a server that %s', (_state, server, fix) => {
    expect(mcpFix(server, mcpStatusKind(server), true)).toBe(fix)
  })

  it('offers no Sign in where the sign-in cannot finish', () => {
    expect(mcpFix(remote({ ...challenged, authGrantPresent: false }), 'sign_in_needed', false)).toBeNull()
  })

  it.each<[string, McpServer, boolean, McpFix]>([
    ['wants OAuth and was sent no key', remote({ ...own, status: 'error', lastErrorHint: 'auth_rejected', authChallenge: true }), true, 'sign_in'],
    ['refused the sign-in Crew holds', remote({ ...own, status: 'error', authCrewHeld: true, authGrantRefused: true }), true, 'sign_in'],
    // No sign-in can start here, so the row keeps the step that can.
    ['wants OAuth and is stopped', remote({ ...own, ...stopped, authChallenge: true }), true, 'sign_in'],
    ['wants OAuth that cannot start here', remote({ ...own, status: 'error', authChallenge: true }), false, 'reconnect'],
    ['wants OAuth and was sent a key', remote({ ...own, status: 'error', lastErrorHint: 'auth_rejected', authChallenge: true, headers: { Authorization: 'x' } }), true, 'edit'],
  ])('for a failing server that %s', (_state, server, canSignIn, fix) => {
    expect(mcpFix(server, mcpStatusKind(server), canSignIn)).toBe(fix)
  })

  it('does not count a sign-in the chat harness cannot use', () => {
    const held = remote({ ...challenged, authGrantPresent: true })
    expect(mcpStatusKind(held)).toBe('signed_in')
    expect(mcpStatusKind(held, false, true)).toBe('sign_in_needed')
  })

  it('offers nothing while a check runs', () => {
    expect(mcpFix(local({ ...own, status: 'error' }), 'checking', true)).toBeNull()
  })
})

describe('lastCheckedAt', () => {
  it.each<[string, McpServer | undefined, number]>([
    ['a good check', local({ probedAt: 200 }), 200],
    ['a failure after a good check', local({ probedAt: 200, lastFailedAt: 300 }), 300],
    ['a good check after a failure', local({ probedAt: 300, lastFailedAt: 200 }), 300],
    ['a failure and no good check', local({ lastFailedAt: 300 }), 300],
    ['a server nobody checked', local(), 0],
    ['no server', undefined, 0],
  ])('is right for %s', (_what, server, at) => {
    expect(lastCheckedAt(server)).toBe(at)
  })
})

describe('readingIsAged', () => {
  it.each<[string, McpServer, boolean]>([
    ['aged past what the gateway keeps', local({ status: 'outdated', probedAt: minutesAgo(120) }), true],
    ['was never taken', local({ status: 'unknown' }), true],
    ['is unknown, though a check ran', local({ status: 'unknown', probedAt: minutesAgo(1) }), false],
    ['is fresh', local({ probedAt: minutesAgo(1) }), false],
    ['is a failure', local({ status: 'error', probedAt: minutesAgo(1) }), false],
    // `outdated` too, but a new check is not what these wait for.
    ['belongs to a server whose checks stopped', local(stopped), false],
    ['belongs to one that answered since', local(answered), false],
    ['belongs to a stopped server, right after a gateway start', local({ ...stopped, status: 'unknown' }), false],
    ['was refused before any start', local({ status: 'outdated', error: 'its secret:// reference is read by the gateway' }), false],
    ['belongs to a server that is off', local({ status: 'outdated', enabled: false }), false],
    ['belongs to a server policy blocks', local({ status: 'unknown', policyBlocked: 'Not approved.' }), false],
  ])('a reading that %s', (_state, server, aged) => {
    expect(readingIsAged(server)).toBe(aged)
  })
})

describe('pruneStagedScopes', () => {
  const on = { kirocrew: true, kiroGlobal: false }
  const servers = [local({ presence: on }), local({ name: 'bare' }), local({ name: 'crew', builtin: true, presence: on })]
  type Draft = Record<string, PendingChange>

  it.each<[string, Draft, Draft]>([
    ['a server that is gone', { gone: { scopes: { kirocrew: false } } }, {}],
    ['what the saved config already says', { notes: { scopes: { kirocrew: true } } }, {}],
    // No presence on the row reads as on in Kiro Crew and off in the Kiro global.
    ['what the default already says', { bare: { scopes: { kirocrew: true, kiroGlobal: false } } }, {}],
    ['an entry that stages nothing', { notes: {} }, {}],
    ['an uninstall an older page staged', { notes: { uninstall: true } }, {}],
    ['that uninstall alone, not the switch staged beside it', { notes: { uninstall: true, scopes: { kiroGlobal: true } } }, { notes: { scopes: { kiroGlobal: true } } }],
    ['turning a built-in server off', { crew: { scopes: { kirocrew: false } } }, {}],
    ['that switch alone, not another scope of the built-in', { crew: { scopes: { kirocrew: false, kiroGlobal: true } } }, { crew: { scopes: { kiroGlobal: true } } }],
    ['only the stale one of two', { gone: { scopes: { kirocrew: false } }, notes: { scopes: { kirocrew: false } } }, { notes: { scopes: { kirocrew: false } } }],
  ])('drops %s', (_what, draft, kept) => {
    expect(pruneStagedScopes(servers, draft)).toEqual(kept)
  })

  it('keeps a switch a built-in server is still off by, so it can be turned back on', () => {
    const draft: Draft = { crew: { scopes: { kirocrew: true } } }
    const off = [local({ name: 'crew', builtin: true, presence: { kirocrew: false, kiroGlobal: false } })]
    expect(pruneStagedScopes(off, draft)).toBe(draft)
  })

  it('returns the same draft when nothing in it is stale, so nothing re-renders or saves', () => {
    const draft: Draft = { notes: { scopes: { kirocrew: false } }, bare: { scopes: { ccGlobal: true } as PendingChange['scopes'] } }
    expect(pruneStagedScopes(servers, draft)).toBe(draft)
    const empty: Draft = {}
    expect(pruneStagedScopes(servers, empty)).toBe(empty)
  })
})

describe('pruneStagedTools', () => {
  const servers = [local({ disabledTools: ['write'] }), local({ name: 'bare' })]
  type Draft = Record<string, Record<string, boolean>>

  it.each<[string, Draft, Draft]>([
    ['the tools of a server that is gone', { gone: { read: false } }, {}],
    ['turning off a tool that is off already', { notes: { write: false } }, {}],
    ['turning on a tool that is on already', { notes: { read: true }, bare: { read: true } }, {}],
    ['only the stale tool of two', { notes: { read: false, write: false } }, { notes: { read: false } }],
  ])('drops %s', (_what, draft, kept) => {
    expect(pruneStagedTools(servers, draft)).toEqual(kept)
  })

  it('returns the same draft when nothing in it is stale, so nothing re-renders or saves', () => {
    const draft: Draft = { notes: { read: false, write: true }, bare: { read: false } }
    expect(pruneStagedTools(servers, draft)).toBe(draft)
  })
})

describe('a server whose check found no tools', () => {
  it.each<[string, Partial<McpServer>, boolean]>([
    ['a passed check', { tools: [], probedAt: minutesAgo(1) }, true],
    ['a passed check that has aged', { tools: [], status: 'outdated', probedAt: minutesAgo(60) }, true],
    ['tools', { probedAt: minutesAgo(1) }, false],
    ['no check yet', { tools: [], status: 'unknown' }, false],
    ['a status with no check behind it', { tools: [] }, false],
    ['a failed check', { tools: [], status: 'error', error: 'timeout', probedAt: minutesAgo(1) }, false],
    ['checks that stopped', { ...stopped, tools: [], probedAt: minutesAgo(1) }, false],
    ['a start that was refused', { tools: [], status: 'outdated', error: 'not routed', probedAt: minutesAgo(1) }, false],
  ])('is told from %s', (_what, over, expected) => {
    expect(listedNoTools(local(over))).toBe(expected)
  })
})
