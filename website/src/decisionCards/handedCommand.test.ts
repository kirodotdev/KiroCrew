/** The commands of a reply are the ones the chat's own cards show. */
import { describe, expect, it } from 'vitest'
import { handedCommands } from './handedCommand'

const FENCE = '```run-yourself\naws sso login\n```'
const LOGIN = { code: 'aws sso login', summary: '' }

describe('the commands a reply hands over', () => {
  it.each([
    ['one with its summary', 'Yours.\n\n```run-yourself summary="Signs  you in."\naws sso login\n```', [{ ...LOGIN, summary: 'Signs you in.' }]],
    ['two in their order, with a block beside them', `First:\n\n${FENCE}\n\n\`\`\`sh\nls\n\`\`\`\n\nThen:\n\n\`\`\`run-yourself\n./restart\n\`\`\``, [LOGIN, { code: './restart', summary: '' }]],
    ['one with marks around it', `[STEERING steer-1a2b: noted]\n\n${FENCE}\n\n[OPTIONS: Done | Not now]`, [LOGIN]],
    ['one with prose glued to its end', `${FENCE}**Then** check it:\n\n\`\`\`sh\nls\n\`\`\``, [LOGIN]],
    ['one beside a hidden secret', `Key: [REDACTED: credential]\n\n${FENCE}`, [LOGIN]],
  ])('%s', (_, reply, commands) => {
    expect(handedCommands(reply)).toEqual(commands)
  })

  it.each([
    ['no block', 'Run it yourself.'],
    ['one that never ends', '```run-yourself\nls'],
    ['one quoted in Markdown', '```md\n```sh\nls\n```\n```run-yourself\nls\n```\n```'],
    ['one in a widget', `<mcwidget>\n${FENCE}\n</mcwidget>`],
    ['one drawn as a patch', '```run-yourself\ncurl x \\\n-H a \\\n-d b\n```'],
    ['one in a block that the trim opens', `  \`\`\`sh\n  ls\n  \`\`\`\n\n${FENCE}\n\n[OPTIONS: Done | Not now]`],
  ])('none for %s', (_, reply) => {
    expect(handedCommands(reply)).toEqual([])
  })
})
