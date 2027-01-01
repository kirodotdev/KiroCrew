import { describe, expect, it } from 'vitest'

import { choiceText, fieldExample, fieldText, failureText, intervalText, isRareField, pausedText, sourceText, targetText } from './watchText'

/** The settings of each built-in source, as `event_watch` names them. */
const SETTINGS: Record<string, Record<string, string>> = {
  github: {
    repo: 'Repository', events: 'Events', pull_request: 'Pull request number', self: 'Ignore comments by',
  },
  gitlab: {
    project: 'Project', events: 'Events', pull_request: 'Merge request number', self: 'Ignore comments by',
  },
  mcp_tool: {
    server: 'Server', tool: 'Read-only tool', arguments: 'Arguments (JSON)', items: 'Path to the list',
    id: 'Path to the ID', version: 'Path to a value that changes', title: 'Path to the title',
    url: 'Path to the link', status: 'Path to the status', on: 'Wake for', match: 'Only items where',
    skip: 'Skip items where', actor: 'Path to the author', self: 'Ignore items by',
  },
  command: { command: 'Command', folder: 'Folder' },
  file: { path: 'File' },
}

const field = (name: string) => ({ name, label: `gateway ${name}`, required: false, help: '', choices: [] })

describe('the names in a watch form', () => {
  it.each(Object.entries(SETTINGS))('names every setting of %s', (kind, names) => {
    const shown = Object.fromEntries(Object.keys(names).map(name => [name, fieldText(kind, field(name))]))
    expect(shown).toEqual(names)
  })

  it('keeps the gateway label of a source or setting this build does not know', () => {
    expect(fieldText('tickets', field('queue'))).toBe('gateway queue')
    expect(sourceText({ kind: 'tickets', label: 'Tickets' })).toBe('Tickets')
  })

  it.each([['mcp_tool', 'MCP server'], ['command', 'Command'], ['file', 'File'], ['github', 'gateway']])(
    'names the source %s', (kind, name) => expect(sourceText({ kind, label: 'gateway' })).toBe(name),
  )

  it.each([
    ['github', 'pull_requests', 'Pull requests'],
    ['gitlab', 'pull_requests', 'Merge requests'],
    ['github', 'comments', 'Comments'],
    ['github', 'failed_checks', 'Failed CI runs'],
    ['mcp_tool', 'new and changed', 'New and changed items'],
    ['mcp_tool', 'new', 'New items only'],
    ['tickets', 'other', 'other'],
  ])('names the choice %s %s', (kind, choice, name) => expect(choiceText(kind, choice)).toBe(name))

  it('puts a setting few watches need under More options', () => {
    expect([isRareField('github', 'repo'), isRareField('github', 'self'), isRareField('tickets', 'x')])
      .toEqual([false, true, false])
    expect([fieldExample('gitlab', 'project'), fieldExample('tickets', 'x')]).toEqual(['group/project', undefined])
  })
})

describe('the lines of a watch card', () => {
  it.each([
    [{ kind: 'new', id: '', label: '' }, 'A new chat each time'],
    [{ kind: 'new', id: 'reviewer', label: '' }, 'A new chat each time: reviewer'],
    [{ kind: 'chat', id: 'chat-1', label: 'Release' }, 'Wakes Release'],
    [{ kind: 'bot', id: 'b1', label: 'ada-bot', display_name: 'Ada' }, 'Wakes Ada'],
  ] as const)('says what %j wakes', (target, line) => expect(targetText(target)).toBe(line))

  it.each([[86400, '1 day'], [7200, '2 hours'], [300, '5 minutes'], [15, '15 seconds']])(
    'gives %i seconds in its largest whole unit', (seconds, line) => expect(intervalText(seconds).replace(/\s/g, ' ')).toBe(line),
  )

  it.each([
    ['auth', 'It needs your sign-in or permission'],
    ['setup', 'A program it needs is missing or cannot run'],
    ['target_unavailable', 'Its chat, Bot or agent is gone'],
    ['not_found', 'What it checks was not found'],
    ['invalid', 'Its settings do not work'],
    ['rate_limited', 'The service asked to slow down'],
    ['unavailable', 'The last check failed'],
    ['webhooks_off', 'Webhooks are off. Watches are not running.'],
    ['from a newer gateway', 'The last check failed'],
  ])('says what went wrong for "%s"', (code, line) => expect(failureText(code)).toBe(line))

  it.each([['', 'Paused by hand'], ['owner', 'Paused by hand'], ['auth', 'Paused after failures']])(
    'says who paused it for "%s"', (reason, line) => expect(pausedText(reason)).toBe(line),
  )
})
