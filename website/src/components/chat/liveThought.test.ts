import { describe, expect, it } from 'vitest'
import type { ChatMessage } from '../../types'
import { THOUGHT_MAX_CHARS, currentThinking, thoughtLine } from './liveThought'

// Credential-shaped text is assembled at run time from fragments, as in
// sanitizeCredentialsGlued.test.ts, so no source line holds a whole credential, a
// key assignment or a private-key label for the content scanners to flag. Every
// value is synthetic or one of AWS's documented examples.
const AT = '@'
const AKIA_ID = ['AKIA', 'IOSFODNN7EXAMPLE'].join('')
const ASIA_ID = ['ASIA', 'IOSFODNN7EXAMPLE'].join('')
const AWS_SECRET = ['wJal', 'rXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY'].join('')
const TOKEN_HEAD = ['IQoJb3Jp', 'Z2luX2Vj'].join('')
const EYJ = ['ey', 'J'].join('')
const JWT = [`${EYJ}hbGciOiJIUzI1NiJ9`, `${EYJ}zdWIiOiIxMjM0NTY3ODkwIn0`, 'dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U'].join('.')
const XOXB = ['xox', 'b-'].join('')
const BEGIN = ['BEG', 'IN'].join('')
const END = ['EN', 'D'].join('')
// Key names, which the shared mask reads with the ':' or '=' and the text after them.
const SECRET_KEY = ['aws_secret', 'access_key'].join('_')
const SESSION_KEY = ['aws_session', 'token'].join('_')
const ACCESS_KEY = ['aws_access', 'key_id'].join('_')
const SECRET_FIELD = ['Secret', 'AccessKey'].join('')
const SESSION_FIELD = ['Session', 'Token'].join('')
const ACCESS_FIELD = ['Access', 'KeyId'].join('')

const row = (role: string, content = '', meta?: Record<string, unknown>): ChatMessage => ({ role, content, cls: '', ...(meta ? { meta } : {}) })

describe('currentThinking reads the reasoning since the last step', () => {
  it('is the newest burst after the last tool call, past the open text row it sits above', () => {
    const rows = [row('user', 'go'), row('thinking', 'before the call'), row('tool', 'Read a.ts'), row('thinking', 'after the call'), row('streaming', 'Let me')]
    expect(currentThinking(rows)).toBe('after the call')
  })

  it('is empty while the turn has not reasoned since its last call: the burst before it is about that call', () => {
    expect(currentThinking([row('user', 'go'), row('thinking', 'before the call'), row('tool', 'Read a.ts')])).toBe('')
  })

  it('never reaches back into an earlier turn', () => {
    expect(currentThinking([row('thinking', 'last turn'), row('assistant', 'Done.'), row('user', 'next')])).toBe('')
    expect(currentThinking([row('thinking', 'last turn'), row('assistant', 'Done.'), row('nudge', '[auto-nudge cycle 2]')])).toBe('')
  })

  it("a parked send's turn starts empty: the previous turn's stamped reply ends the scan", () => {
    // The parked send's row was written above the turn that was running, so no
    // opener follows that turn's reasoning; its stamped reply is the boundary.
    const rows = [
      row('user', 'first'),
      row('user', 'second', { queuedEntryId: 'q-1' }),
      row('thinking', 'about the first message'),
      row('assistant', 'Done.', { turn_stats: { run_seconds: 4 } }),
    ]
    expect(currentThinking(rows)).toBe('')
    expect(currentThinking([...rows, row('thinking', 'about the second message')])).toBe('about the second message')
  })

  it('reads past a steer and an approval row: they interrupt the burst without ending the turn', () => {
    const rows = [row('user', 'go'), row('thinking', 'still on it'), row('user', 'also check b', { steer: true }), row('permission', 'Allow?')]
    expect(currentThinking(rows)).toBe('still on it')
  })

  it("a parked send's turn starts empty after a turn that errored or was stopped before it replied", () => {
    // Neither writes a stamped reply, so the card is where the turn before ended.
    const rows = [row('user', 'first'), row('user', 'second', { queuedEntryId: 'q-1' }), row('thinking', 'about the first message')]
    const stop = { kind: 'stop_event', id: 'stop-1', state: 'stopped' }
    const card = JSON.stringify(stop)
    const ends: ChatMessage[] = [
      row('error', 'The model service returned an error.'),
      // A live stop card carries both spellings; one read back from the transcript only `meta.kind`.
      { role: 'system', content: card, cls: card, meta: stop, kind: 'stop_event' },
      { role: 'system', content: card, cls: card, meta: stop },
      { role: 'system', content: card, cls: card, kind: 'stop_event' },
      // A reply row the runner never stamped.
      row('assistant', 'Half an answer'),
    ]
    for (const end of ends) {
      expect(currentThinking([...rows, end])).toBe('')
      expect(currentThinking([...rows, end, row('thinking', 'about the second message')])).toBe('about the second message')
    }
  })
})

describe('thoughtLine is the newest paragraph on one line', () => {
  it('takes the last paragraph and collapses its whitespace', () => {
    const text = 'First I looked at the config and found two regions.\n\nNow I need to check   whether\nthe second region is live.\n\n'
    expect(thoughtLine(text)).toBe('Now I need to check whether the second region is live.')
  })

  it('keeps the paragraph before while the newest has only just started', () => {
    const text = 'Now I need to check whether the second region is live.\n\nThe'
    expect(thoughtLine(text)).toBe('Now I need to check whether the second region is live.')
  })

  it('shows a short trace as it is when there is nothing before it', () => {
    expect(thoughtLine('The user wants')).toBe('The user wants')
    expect(thoughtLine('')).toBe('')
  })

  it('masks credential values, in a URL and on their own, and leaves the rest of the URL readable', () => {
    const password = 'hunter2-s3cret'
    const awsKey = AKIA_ID
    const line = thoughtLine(`Next I clone https://deploy:${password}${AT}git.example.com/team/repo.git with the key ${awsKey} from the env.`)
    expect(line).not.toContain(password)
    expect(line).not.toContain(awsKey)
    expect(line).toContain('[REDACTED]git.example.com/team/repo.git')
    expect(line).toBe('Next I clone [REDACTED]git.example.com/team/repo.git with the key [REDACTED] from the env.')
  })

  it('masks before it clamps, so a credential the cut would split is never shown in part', () => {
    const awsKey = AKIA_ID
    const line = thoughtLine(`${'x'.repeat(THOUGHT_MAX_CHARS - 10)} ${awsKey}`)
    expect(line).not.toContain('AKIA')
    expect(Array.from(line).length).toBeLessThanOrEqual(THOUGHT_MAX_CHARS)
  })

  it('is clamped, so a long paragraph cannot fill the DOM', () => {
    const line = thoughtLine('x'.repeat(5000))
    expect(Array.from(line)).toHaveLength(THOUGHT_MAX_CHARS)
    expect(line.endsWith('…')).toBe(true)
  })
})

/** Every state a stream of *text* passes through when it arrives one character
 *  at a time, which includes every state any other chunking reaches. */
const everyState = (text: string): string[] => {
  const chars = Array.from(text)
  return chars.map((_, i) => chars.slice(0, i + 1).join(''))
}

/** The states of streaming *text* whose line shows four or more characters of
 *  *secret* in a row. */
const leaks = (text: string, secret: string): string[] =>
  everyState(text).filter((state) => {
    const line = thoughtLine(state)
    return Array.from({ length: secret.length - 3 }, (_, i) => secret.slice(i, i + 4)).some((part) => line.includes(part))
  })

describe('thoughtLine leaves out a run that may be a credential still arriving', () => {
  it("holds a URL's user-info back while the stream stops before its '@'", () => {
    const text = 'Next I clone https://deploy:hunter2-s3cret'
    expect(leaks(text, 'deploy:hunter2-s3cret')).toEqual([])
    expect(thoughtLine(text)).toBe('Next I clone')
  })

  it("holds it back right after the '@' too, and masks it once the URL is complete", () => {
    const cut = `Next I clone https://deploy:hunter2-s3cret${AT}`
    const done = `${cut}git.example.com/repo.git then`
    expect(thoughtLine(cut)).toBe('Next I clone')
    expect(leaks(done, 'deploy:hunter2-s3cret')).toEqual([])
    expect(thoughtLine(done)).toBe('Next I clone [REDACTED]git.example.com/repo.git then')
  })

  it('never shows part of an AWS key while it arrives, and masks it once a space follows', () => {
    const head = 'Next I sign the request with the key'
    const key = AKIA_ID
    expect(thoughtLine(`${head} ${key.slice(0, 15)}`)).toBe(head)
    expect(leaks(`${head} ${key} `, key)).toEqual([])
    expect(thoughtLine(`${head} ${key} `)).toBe(`${head} [REDACTED]`)
  })

  it('never shows part of a JWT while it arrives, and masks it once a space follows', () => {
    const head = 'Next I send it with bearer'
    const jwt = JWT
    expect(thoughtLine(`${head} ${jwt.slice(0, 29)}`)).toBe(head)
    expect(leaks(`${head} ${jwt} `, jwt)).toEqual([])
    expect(thoughtLine(`${head} ${jwt} `)).toBe(`${head} [REDACTED]`)
  })

  it('never shows part of a token split across two chunks, and masks it once complete', () => {
    const head = 'Next I post with the token'
    const first = `${head} ${XOXB}1234`
    const done = `${first}567890abcdef next`
    expect(thoughtLine(first)).toBe(head)
    // "xoxb" names the token's kind and holds none of it: the secret is the part after the dash.
    expect(leaks(done, '1234567890abcdef')).toEqual([])
    expect(thoughtLine(done)).toBe(`${head} [REDACTED] next`)
  })

  it('shows a plain word with punctuation after it at the end of a stream', () => {
    const text = 'The first query came back empty.'
    expect(thoughtLine(text)).toBe(text)
    for (const state of everyState(text)) expect(thoughtLine(state)).toBe(state.trim())
  })

  it('streams a language written without spaces as it is written', () => {
    for (const text of ['我需要检查第二个区域是否在线', 'ฉันต้องตรวจสอบว่าภูมิภาคที่สองออนไลน์อยู่หรือไม่', 'サーバーを確認します']) {
      for (const state of everyState(text)) expect(thoughtLine(state)).toBe(state)
    }
  })

  it('a trace that stops on a plain word shows its whole paragraph; one that stops on any other run leaves out only that run', () => {
    const head = 'Next I check whether the second region answers on'
    for (const word of ['empty.', 'wants', 'The', '(narrow)', 'I', '我需要检查第二个区域', 'ฉันต้องตรวจสอบ']) {
      expect(thoughtLine(`${head} ${word}`)).toBe(`${head} ${word}`)
    }
    for (const run of ['AKIAIOSF', `${EYJ}hbGci`, `${XOXB}12`, 'https://user:pa', `user:pass${AT}`, 'aws_secret', SECRET_FIELD, 'hunter2', "don't", 'e.g.']) {
      expect(thoughtLine(`${head} ${run}`)).toBe(head)
    }
    // The paragraph before the newest one is complete, so its last run stays.
    expect(thoughtLine(`${head} hunter2\n\nThe`)).toBe(`${head} hunter2`)
  })

  it('still masks before it clamps once a key is complete', () => {
    const line = thoughtLine(`${'x'.repeat(THOUGHT_MAX_CHARS - 10)} ${AKIA_ID} `)
    expect(line).not.toContain('AKIA')
    expect(line.endsWith('…')).toBe(true)
  })
})

describe('thoughtLine masks a value whose key is named in a paragraph before it', () => {
  const lead = 'Next I read the profile, which sets'
  const rest = 'and then I sign the request with it.'
  // The key's name, its ':' or '=', and the value, split by blank lines: the
  // value opens the paragraph after its name, or the one after a lone '='.
  const named = [`${lead} ${SECRET_KEY} =`, `${lead} ${SECRET_FIELD}:`, `${lead} ${SECRET_KEY}\n\n=`]
  // A value with digits and capitals, and one that is a plain word, which the
  // stream shows while it arrives.
  const values = [AWS_SECRET, 'qzvkxjwpmtrnbhgfdlsczqvkxjwpmtrnbhgfdl']

  it('never shows the value in any state of the stream, and masks it once it is shown', () => {
    for (const name of named) {
      for (const value of values) {
        const text = `${name}\n\n${value} ${rest}`
        expect(leaks(text, value)).toEqual([])
        expect(thoughtLine(text)).toBe(`${lead} [REDACTED] ${rest}`)
      }
    }
  })

  it('never shows it through the fallback either: a short newest paragraph after the value paragraph', () => {
    for (const name of named) {
      for (const value of values) {
        const text = `${name}\n\n${value} ${rest}\n\nThen`
        expect(leaks(text, value)).toEqual([])
        expect(thoughtLine(text)).toBe(`${lead} [REDACTED] ${rest}`)
      }
    }
  })

  it('a two-paragraph trace still shows only its newest paragraph', () => {
    const newest = 'Now I need to check whether the second region is live.'
    expect(thoughtLine(`First I looked at the config and found two regions.\n\n${newest}`)).toBe(newest)
    expect(thoughtLine(`Clone https://deploy:hunter2${AT}git.example.com/repo.git, then look around.\n\n${newest}`)).toBe(newest)
  })

  it('masks a base64 credential in the shown paragraph when a longer run before it holds the same text', () => {
    // The base64 check masks the first copy of a chunk's text, here the one inside "A…A".
    const chunk = btoa(`${AKIA_ID} and more text here`)
    const line = thoughtLine(`First x A${chunk}A y.\n\nNow I pass ${chunk} to the signer and read what comes back.`)
    expect(line).toBe('Now I pass [REDACTED: encoded credential] to the signer and read what comes back.')
  })

  it('masks the whole trace when a span that crosses a blank line pulls in a paragraph whose key is named further back', () => {
    const value = AWS_SECRET
    // A URL's user-info pattern runs from the link to the '@' two paragraphs on.
    const linked = `First I read the profile, which sets ${SECRET_KEY} =\n\n${value} (see https://docs.example.com/page: the format)\n\nThen I compare it with the config in the second region.\n\nFinally I mail the result to ops${AT}example.com so that they know.`
    // A second key assignment that crosses a blank line, after a value whose name is two paragraphs before it.
    const chained = `Next I read the profile, which sets ${SECRET_KEY}\n\n=\n\n${value} then ${SESSION_KEY}:\n\n${TOKEN_HEAD}EXAMPLE and more words follow here.`
    for (const text of [linked, chained]) expect(leaks(text, value)).toEqual([])
    // The session token's own characters ("EXAMPLE" is in both values).
    expect(leaks(chained, TOKEN_HEAD)).toEqual([])
  })
})

describe('thoughtLine masks the newest paragraph before it leaves out its last run', () => {
  it("masks a user-info whose '@' comes in the run it leaves out", () => {
    const text = `Next I clone https://deploy:correct horse battery staple${AT}git.example.com/repo.git then`
    // Before the '@' the words are complete runs the mask cannot tie to a URL.
    const afterAt = everyState(text).filter((state) => state.includes('@'))
    for (const state of afterAt) {
      expect(thoughtLine(state)).not.toMatch(/correct|horse|battery|staple/)
    }
    expect(thoughtLine(text.slice(0, text.indexOf(' then')))).toBe('Next I clone')
    expect(thoughtLine(text)).toBe('Next I clone [REDACTED]git.example.com/repo.git then')
  })

  it("masks a key header whose 'KEY' is the run it leaves out, and holds the placeholder until a space follows", () => {
    const text = `Then I print the file that starts with ${BEGIN} RSA PRIVATE KEY`
    expect(thoughtLine(text)).toBe('Then I print the file that starts with')
    expect(thoughtLine(`${text} `)).toBe('Then I print the file that starts with [REDACTED]')
  })

  it('never takes a URL with a password of punctuation for a plain word', () => {
    const text = `Next I clone https://*:!!!!!!${AT}git.example.com then`
    expect(leaks(text, '!!!!!!')).toEqual([])
    expect(thoughtLine('Next I clone https://*:!!!!')).toBe('Next I clone')
    expect(thoughtLine(text)).toBe('Next I clone [REDACTED]git.example.com then')
  })

  it("falls back to the paragraph before from the same mask, so a user-info the newest paragraph's '@' completes stays masked", () => {
    const text = `I will clone https://deploy:hunter2-s3cret and then continue with the next step.\n\nops${AT}example.com`
    // Before the '@' arrives the mask cannot tie the password to a URL: the URL over-match.
    for (const t of [text, `${text} `]) {
      expect(leaks(t, 'hunter2-s3cret').filter((state) => state.includes('@'))).toEqual([])
    }
    expect(thoughtLine(text)).toBe('I will clone')
    expect(thoughtLine(`${text} `)).toBe('I will clone [REDACTED]example.com')
  })
})

describe('thoughtLine masks the whole trace once, before it picks a paragraph', () => {
  const fill = [
    'Then I compare it with the config in the second region and note the result.',
    'After that I read the handler and check how it builds the request body.',
    'Next I look at the tests that cover the retry path and what they assert.',
  ]

  it("masks a user-info whose '@' comes four blank lines after its ':'", () => {
    const text = `I will clone https://deploy:\n\n${fill.join('\n\n')}\n\nhunter2-s3cret${AT}git.example.com is the remote I push to after that.`
    expect(leaks(text, 'hunter2-s3cret').filter((state) => state.includes('@'))).toEqual([])
  })

  it('masks a base64 credential when a span pulls two longer runs holding its text into the shown paragraph', () => {
    // Each pass of the base64 check masks the first copy of the chunk's text, here one "A…A" run each.
    const chunk = btoa(`${AKIA_ID} and more text here`)
    const text = `x A${chunk}A A${chunk}A, see https://docs.example.com/p: ok.\n\n${fill[0]}\n\nI mail ops${AT}example.com and pass ${chunk} on.`
    const line = thoughtLine(text)
    expect(line).not.toContain(chunk)
    expect(line).toContain('pass [REDACTED: encoded credential] on.')
  })

  it('starts the line in an earlier paragraph when a masked span swallows the blank lines before it (a known shortcut)', () => {
    const text = `First I read https://docs.example.com/page: the format section.\n\n${fill.join('\n\n')}\n\nFinally I mail the result to ops${AT}example.com so that they know.`
    expect(thoughtLine(text)).toBe('First I read [REDACTED]example.com so that they know.')
  })
})

describe('thoughtLine masks a private-key block from its BEGIN line, before it picks a paragraph', () => {
  const keyBody = [
    ['MIIEowIBAAKCAQEAu1SU1LfVLPHCozMx', 'H2Mo4lgOEePzNm0tRgeLezV6ffAt0gun'],
    ['VTLw7onLRnrq0/IzW7yWR7QkrmBL7jTK', 'En5u+qKhbwKfBstIs+bMY2Zkp18gnTxK'],
    ['kqM9w2vVhpTb='],
  ].map((parts) => parts.join(''))
  const body = keyBody.join('\n')
  const labels = ['RSA PRIVATE KEY', 'DSA PRIVATE KEY', 'EC PRIVATE KEY', 'OPENSSH PRIVATE KEY', 'PRIVATE KEY', 'ENCRYPTED PRIVATE KEY', 'PGP PRIVATE KEY BLOCK']
  // A legacy encrypted key has header lines and a blank line inside its block.
  const legacy = ['Proc-Type: 4,ENCRYPTED', 'DEK-Info: AES-128-CBC,3F17F5316E2BAC89', '']
  const blockLines = (label: string, headers: string[] = []) => [`-----${BEGIN} ${label}-----`, ...headers, ...keyBody, `-----${END} ${label}-----`]
  const blocks = [...labels.map((label) => blockLines(label)), blockLines('RSA PRIVATE KEY', legacy)].map((lines) => lines.join('\n'))
  const lead = 'I read the deploy key file from the repository and it says:'
  const after = 'Then I check that its permissions are 600 before I use it for the push.'

  it('never shows the key body in any state of the stream, for every label and layout', () => {
    const layouts = [
      (block: string) => `${lead}\n\n${block}\n\n${after}`,
      (block: string) => `Now I print the key, which reads ${block} and then I check its permissions.`,
      // A short newest paragraph after the block: the line falls back to the block's.
      (block: string) => `${lead}\n\n${block}\n\nThen`,
      (block: string) => `${lead}\n\n${block}\n\n${after}\n\nNext I push the branch and open the pull request for review.`,
    ]
    for (const block of blocks) {
      for (const layout of layouts) expect(leaks(layout(block), body)).toEqual([])
    }
  })

  it('streams a PEM block line by line and never shows a body line, nor four characters of one, in the caption', () => {
    // The tooltip is the same string as the line (`title={thought}` in CrewmateLiveActivity).
    for (const lines of [...labels.map((label) => blockLines(label)), blockLines('RSA PRIVATE KEY', legacy)]) {
      let text = `${lead}\n\n`
      for (const line of [...lines.map((l) => `${l}\n`), `\n${after}`]) {
        text += line
        const shown = thoughtLine(text)
        for (let i = 0; i + 4 <= body.length; i++) expect(shown).not.toContain(body.slice(i, i + 4))
        if (!text.endsWith(after)) expect(shown).toBe(lead)
      }
      expect(thoughtLine(text)).toBe(after)
    }
  })

  it('still shows the text before a block once the block is masked', () => {
    for (const block of blocks) {
      expect(thoughtLine(`Now I print the key, which reads ${block} and then I check its permissions.`))
        .toBe('Now I print the key, which reads [REDACTED] and then I check its permissions.')
      // Mid-body, the block's paragraph is held whole and the line keeps the paragraph before it.
      expect(thoughtLine(`${lead}\n\n${block.slice(0, block.indexOf(keyBody[1]) + 10)}`)).toBe(lead)
    }
  })

  it('masks a block with four dashes, no dashes, a space before BEGIN, other whitespace in its label, or CRLF line ends', () => {
    const variants = [
      [`----${BEGIN} RSA PRIVATE KEY----`, ...keyBody, `----${END} RSA PRIVATE KEY----`].join('\n'),
      [`${BEGIN} RSA PRIVATE KEY`, ...keyBody, `${END} RSA PRIVATE KEY`].join('\n'),
      [`---- ${BEGIN} SSH2 ENCRYPTED PRIVATE KEY ----`, 'Comment: "rsa-key-20240101"', ...keyBody, `---- ${END} SSH2 ENCRYPTED PRIVATE KEY ----`].join('\n'),
      // The shared mask takes any one whitespace character between a header's words.
      blockLines('RSA\tPRIVATE\u00a0KEY').join('\n'),
      blockLines('RSA PRIVATE KEY').join('\r\n'),
    ]
    for (const block of variants) expect(leaks(`${lead}\n\n${block}\n\n${after}`, body)).toEqual([])
  })

  it('shows the line after a private-key label with no dashes named in prose', () => {
    const text = `The file starts with ${BEGIN} OPENSSH PRIVATE KEY, so it is an OpenSSH key and not a PEM one.\n\nNext I check that the permissions on the key file are 600 and that I own it.`
    expect(thoughtLine(text)).toBe('Next I check that the permissions on the key file are 600 and that I own it.')
    expect(thoughtLine(`${text} `)).toBe('Next I check that the permissions on the key file are 600 and that I own it.')
  })

  it('masks the rest of the burst after a private-key label with its dashes named in prose with no END (a known shortcut)', () => {
    const text = `The file starts with -----${BEGIN} OPENSSH PRIVATE KEY-----, so it is an OpenSSH key and not a PEM one.\n\nNext I check that the permissions on the key file are 600 and that I own it.`
    expect(thoughtLine(text)).toBe('The file starts with')
    expect(thoughtLine(`${text} `)).toBe('The file starts with [REDACTED]')
  })

  it('shows a label with no dashes that a word follows, and the paragraph after it, in every state of the stream', () => {
    const first = `The documentation mentions ${BEGIN} PRIVATE KEY in the example, so I look at how the parser reads it.`
    const second = 'Next I check whether the second region answers on the health endpoint and note the latency.'
    expect(thoughtLine(first)).toBe(first)
    expect(thoughtLine(`${first}\n\n${second}`)).toBe(second)
    // Only while the word after the label is still arriving is the rest masked.
    for (const state of everyState(`${first}\n\n${second}`)) {
      const line = thoughtLine(state)
      expect(first.startsWith(line) || second.startsWith(line) || line === 'The documentation mentions [REDACTED]', line).toBe(true)
    }
  })

  it('shows the text after a label the docs mention with no dashes, in the line and at every streamed prefix once that is decided', () => {
    const mention = `I read the setup guide, and the docs mention ${BEGIN} PRIVATE KEY`
    const first = `${mention}. Then I read the parser to see how it finds that line before it loads the file.`
    const second = 'Next I compare the two regions and note which one answers the health check first.'
    const text = `${first}\n\n${second}`
    expect(thoughtLine(`${mention}. Then I read the parser`)).toBe(`${mention}. Then I read the parser`)
    expect(thoughtLine(first)).toBe(first)
    expect(thoughtLine(text)).toBe(second)
    // The '.' after the label decides it is prose. From there on every state shows what it
    // shows with a word that is not a label in its place: nothing after the mention is masked.
    for (const state of everyState(text).filter((s) => s.length > mention.length)) {
      const line = thoughtLine(state)
      expect(line, state).toBe(thoughtLine(state.replace(BEGIN, 'BEGIX')).replace('BEGIX', BEGIN))
      expect(line, state).not.toContain('[REDACTED]')
    }
  })

  it('masks from a label to the end of the text while what follows it is not yet known, and from the dashes of one still arriving', () => {
    for (const cut of [`${BEGIN} PRIVATE KEY`, `${BEGIN} PRIVATE KEY `, `${BEGIN} PRIVATE KEY M`, `${BEGIN} PRIVATE KEY: ${keyBody[0].slice(0, 14)}`, `${BEGIN} PRIVATE KEY\\`, `${BEGIN} PRIVATE KEY in`, `-----${BEGIN} PRIV`, `-----${BEGIN} RSA PRI`, `---- ${BEGIN} SSH2 ENC`]) {
      const line = thoughtLine(`${lead} ${cut}`)
      expect(line === lead || line === `${lead} [REDACTED]`, `${cut} -> ${line}`).toBe(true)
    }
    expect(thoughtLine(`${lead} ${BEGIN} PRIVATE KEY in `)).toBe(`${lead} ${BEGIN} PRIVATE KEY in`)
  })

  it('takes a run of 16 base64 characters after a label with no dashes for a key body, and a shorter one for a word', () => {
    expect(thoughtLine(`${lead} ${BEGIN} PRIVATE KEY implementations of it differ. `)).toBe(`${lead} ${BEGIN} PRIVATE KEY implementations of it differ.`)
    expect(thoughtLine(`${lead} ${BEGIN} PRIVATE KEY internationalization of it differs. `)).toBe(`${lead} [REDACTED]`)
  })

  it('starts a block at a label with no dashes that a line break, closing dashes, a body or a header line follows, and never shows the body while it streams', () => {
    const bare = (open: string, join: string, close: string) => `${BEGIN} PRIVATE KEY${open}${keyBody.join(join)}${close}${END} PRIVATE KEY`
    const variants = [
      // A legacy encrypted key with its lines run together: its headers come before the body.
      `${BEGIN} RSA PRIVATE KEY ${[...legacy, ...keyBody].join(' ')} ${END} RSA PRIVATE KEY`,
      bare('\n', '\n', '\n'),
      bare('\r\n', '\r\n', '\r\n'),
      bare('\\n', '\\n', '\\n'),
      bare('\\r\\n', '\\r\\n', '\\r\\n'),
      bare('-----\n', '\n', '\n-----'),
      bare(': ', ' ', ' '),
      bare('= ', ' ', ' '),
      bare(' ', ' ', ' '),
    ]
    for (const block of variants) {
      const text = `${lead}\n\n${block}\n\n${after}`
      for (const line of keyBody) expect(leaks(text, line), block.slice(0, 24)).toEqual([])
      expect(thoughtLine(text)).toBe(after)
    }
  })
})

describe('thoughtLine masks the value of a quoted AWS key field, through the shared key rule', () => {
  const names = ['SecretAccessKey', 'aws_secret_access_key', 'SessionToken', 'aws_session_token', 'AccessKeyId', 'aws_access_key_id']
  const mixedCase = (name: string) => name.replace(/[a-z]/gi, (c, i: number) => (i % 2 ? c.toUpperCase() : c.toLowerCase()))
  const value = AWS_SECRET
  const forms = [
    (n: string) => `"${n}": "${value}"`,
    (n: string) => `'${n}': '${value}'`,
    (n: string) => `\u201c${n}\u201d: \u201c${value}\u201d`,
    // Escaped JSON, as a log line quotes a response.
    (n: string) => `\\"${n}\\": \\"${value}\\"`,
    (n: string) => `"${n}" : "${value}"`,
    (n: string) => `"${n}":\n  "${value}"`,
    (n: string) => `"${n}":\n\n"${value}"`,
    // The value's closing quote never arrives.
    (n: string) => `"${n}": "${value}`,
  ]
  const sts = (field: string) => `The sts call returned {${field}, "Expiration": "soon"} and I keep going with the deploy.`

  it('never shows the value in any state of the stream, for every name, case, quote and layout', () => {
    for (const name of names) {
      for (const n of [name, mixedCase(name)]) {
        for (const form of forms) expect(leaks(sts(form(n)), value)).toEqual([])
      }
    }
  })

  it('shows the text after the field once its value is masked', () => {
    // A value that ends at its closing quote leaves the comma after it.
    for (const form of forms) {
      expect(thoughtLine(sts(form('SecretAccessKey')))).toMatch(/\[REDACTED\],? "Expiration": "soon"\} and I keep going with the deploy\.$/)
    }
  })

  it('shows the fields after each masked value of a compact aws sts response, plain or escaped', () => {
    const token = `${TOKEN_HEAD}EJr9Sx9fakeQwZ8pLm4`
    const fields = JSON.stringify({ [ACCESS_FIELD]: ['ASIA', 'EXAMPLE12345678'].join(''), [SECRET_FIELD]: value, [SESSION_FIELD]: token, Expiration: '2026-12-18T04:00:00Z' })
    const escapedFields = JSON.stringify(fields).slice(1, -1)
    const line = (json: string) => thoughtLine(`The sts call returned ${json} and I keep going with the deploy.`)
    expect(line(fields)).toBe('The sts call returned {"[REDACTED],"[REDACTED],"[REDACTED],"Expiration":"2026-12-18T04:00:00Z"} and I keep going with the deploy.')
    expect(line(escapedFields)).toBe('The sts call returned {\\"[REDACTED],\\"[REDACTED],\\"[REDACTED],\\"Expiration\\":\\"2026-12-18T04:00:00Z\\"} and I keep going with the deploy.')
    expect(line(fields)).toContain('"Expiration":"2026-12-18T04:00:00Z"')
    expect(line(escapedFields)).toContain('\\"Expiration\\":\\"2026-12-18T04:00:00Z\\"')
    for (const json of [fields, escapedFields]) {
      const text = `The sts call returned ${json} and I keep going with the deploy.`
      for (const secret of [value, token, 'EXAMPLE12345678']) expect(leaks(text, secret)).toEqual([])
    }
  })

  it('masks both values when a quoted field is glued onto the one before it', () => {
    const second = 'qzvkxjwpmtrnbhgfdlsczq'
    const text = `{u'${SESSION_FIELD}': u'${value}'${ACCESS_KEY}: ${second} and on`
    expect(leaks(text, value)).toEqual([])
    expect(leaks(text, second)).toEqual([])
  })

  it('never shows a credential of an aws sts JSON response in any state of the stream, pretty-printed or compact', () => {
    const token = `${TOKEN_HEAD}EJr9Sx9fakeQwZ8pLm4`
    const keyId = ASIA_ID
    const response = { Credentials: { [ACCESS_FIELD]: keyId, [SECRET_FIELD]: value, [SESSION_FIELD]: token, Expiration: '2026-12-18T03:00:00Z' } }
    for (const json of [JSON.stringify(response, null, 2), JSON.stringify(response)]) {
      const text = `The call returned:\n\n${json}\n\nNext I export these for the deploy.`
      for (const secret of [value, token, keyId.slice(4)]) expect(leaks(text, secret)).toEqual([])
    }
  })
})

describe('thoughtLine ends a run at a mark of a script written without spaces', () => {
  it('streams Japanese with 、 and Chinese with ， and 。 as written, at every prefix', () => {
    for (const text of ['設定ファイルを読み、二つ目のリージョンが稼働しているかを確認します', '我先读取配置文件，然后检查第二个区域是否在线。接着确认日志']) {
      for (const state of everyState(text)) expect(thoughtLine(state)).toBe(state)
    }
  })

  it('holds a key, a URL, a token or a JWT that comes right after 、', () => {
    const jwt = JWT
    const creds = [
      [AKIA_ID, 'IOSFODNN7EXAMPLE'],
      [`https://deploy:hunter2-s3cret${AT}git.example.com/repo.git`, 'deploy:hunter2-s3cret'],
      [`${XOXB}1234567890abcdef`, '1234567890abcdef'],
      [jwt, jwt.slice(3)],
    ]
    for (const [cred, secret] of creds) {
      expect(leaks(`設定を読み、${cred} を使います`, secret)).toEqual([])
      expect(thoughtLine(`設定を読み、${cred.slice(0, 12)}`)).toBe('設定を読み、')
    }
  })

  it('holds a URL password that holds such a mark: the run keeps its start after a ://', () => {
    for (const mark of ['、', '。', '，', '／', '＠', '・']) {
      expect(leaks(`接続はhttps://deploy:pass${mark}wordxyz${AT}git.example.com を使います`, `pass${mark}wordxyz`)).toEqual([])
    }
  })
})
