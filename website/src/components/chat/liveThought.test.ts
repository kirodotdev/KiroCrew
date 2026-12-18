import { describe, expect, it } from 'vitest'
import type { ChatMessage } from '../../types'
import { THOUGHT_MAX_CHARS, currentThinking, thoughtLine } from './liveThought'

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
    const awsKey = 'AKIAIOSFODNN7EXAMPLE'
    const line = thoughtLine(`Next I clone https://deploy:${password}@git.example.com/team/repo.git with the key ${awsKey} from the env.`)
    expect(line).not.toContain(password)
    expect(line).not.toContain(awsKey)
    expect(line).toContain('[REDACTED]git.example.com/team/repo.git')
    expect(line).toBe('Next I clone [REDACTED]git.example.com/team/repo.git with the key [REDACTED] from the env.')
  })

  it('masks before it clamps, so a credential the cut would split is never shown in part', () => {
    const awsKey = 'AKIAIOSFODNN7EXAMPLE'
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
    const cut = 'Next I clone https://deploy:hunter2-s3cret@'
    const done = `${cut}git.example.com/repo.git then`
    expect(thoughtLine(cut)).toBe('Next I clone')
    expect(leaks(done, 'deploy:hunter2-s3cret')).toEqual([])
    expect(thoughtLine(done)).toBe('Next I clone [REDACTED]git.example.com/repo.git then')
  })

  it('never shows part of an AWS key while it arrives, and masks it once a space follows', () => {
    const head = 'Next I sign the request with the key'
    const key = 'AKIAIOSFODNN7EXAMPLE'
    expect(thoughtLine(`${head} AKIAIOSFODNN7EX`)).toBe(head)
    expect(leaks(`${head} ${key} `, key)).toEqual([])
    expect(thoughtLine(`${head} ${key} `)).toBe(`${head} [REDACTED]`)
  })

  it('never shows part of a JWT while it arrives, and masks it once a space follows', () => {
    const head = 'Next I send it with bearer'
    const jwt = 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U'
    expect(thoughtLine(`${head} eyJhbGciOiJIUzI1NiJ9.eyJzdWIi`)).toBe(head)
    expect(leaks(`${head} ${jwt} `, jwt)).toEqual([])
    expect(thoughtLine(`${head} ${jwt} `)).toBe(`${head} [REDACTED]`)
  })

  it('never shows part of a token split across two chunks, and masks it once complete', () => {
    const head = 'Next I post with the token'
    const first = `${head} xoxb-1234`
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
    for (const run of ['AKIAIOSF', 'eyJhbGci', 'xoxb-12', 'https://user:pa', 'user:pass@', 'aws_secret', 'SecretAccessKey', 'hunter2', "don't", 'e.g.']) {
      expect(thoughtLine(`${head} ${run}`)).toBe(head)
    }
    // The paragraph before the newest one is complete, so its last run stays.
    expect(thoughtLine(`${head} hunter2\n\nThe`)).toBe(`${head} hunter2`)
  })

  it('still masks before it clamps once a key is complete', () => {
    const line = thoughtLine(`${'x'.repeat(THOUGHT_MAX_CHARS - 10)} AKIAIOSFODNN7EXAMPLE `)
    expect(line).not.toContain('AKIA')
    expect(line.endsWith('…')).toBe(true)
  })
})

describe('thoughtLine masks a value whose key is named in a paragraph before it', () => {
  const lead = 'Next I read the profile, which sets'
  const rest = 'and then I sign the request with it.'
  // The key's name, its ':' or '=', and the value, split by blank lines: the
  // value opens the paragraph after its name, or the one after a lone '='.
  const named = [`${lead} aws_secret_access_key =`, `${lead} SecretAccessKey:`, `${lead} aws_secret_access_key\n\n=`]
  // A value with digits and capitals, and one that is a plain word, which the
  // stream shows while it arrives.
  const values = ['wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY', 'qzvkxjwpmtrnbhgfdlsczqvkxjwpmtrnbhgfdl']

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
    expect(thoughtLine(`Clone https://deploy:hunter2@git.example.com/repo.git, then look around.\n\n${newest}`)).toBe(newest)
  })

  it('masks a base64 credential in the shown paragraph when a longer run before it holds the same text', () => {
    // The base64 check masks the first copy of a chunk's text, here the one inside "A…A".
    const chunk = btoa('AKIAIOSFODNN7EXAMPLE and more text here')
    const line = thoughtLine(`First x A${chunk}A y.\n\nNow I pass ${chunk} to the signer and read what comes back.`)
    expect(line).toBe('Now I pass [REDACTED: encoded credential] to the signer and read what comes back.')
  })

  it('masks the whole trace when a span that crosses a blank line pulls in a paragraph whose key is named further back', () => {
    const value = 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY'
    // A URL's user-info pattern runs from the link to the '@' two paragraphs on.
    const linked = `First I read the profile, which sets aws_secret_access_key =\n\n${value} (see https://docs.example.com/page: the format)\n\nThen I compare it with the config in the second region.\n\nFinally I mail the result to ops@example.com so that they know.`
    // A second key assignment that crosses a blank line, after a value whose name is two paragraphs before it.
    const chained = `Next I read the profile, which sets aws_secret_access_key\n\n=\n\n${value} then aws_session_token:\n\nIQoJb3JpZ2luX2VjEXAMPLE and more words follow here.`
    for (const text of [linked, chained]) expect(leaks(text, value)).toEqual([])
    // The session token's own characters ("EXAMPLE" is in both values).
    expect(leaks(chained, 'IQoJb3JpZ2luX2Vj')).toEqual([])
  })
})

describe('thoughtLine masks the newest paragraph before it leaves out its last run', () => {
  it("masks a user-info whose '@' comes in the run it leaves out", () => {
    const text = 'Next I clone https://deploy:correct horse battery staple@git.example.com/repo.git then'
    // Before the '@' the words are complete runs the mask cannot tie to a URL.
    const afterAt = everyState(text).filter((state) => state.includes('@'))
    for (const state of afterAt) {
      expect(thoughtLine(state)).not.toMatch(/correct|horse|battery|staple/)
    }
    expect(thoughtLine(text.slice(0, text.indexOf(' then')))).toBe('Next I clone')
    expect(thoughtLine(text)).toBe('Next I clone [REDACTED]git.example.com/repo.git then')
  })

  it("masks a key header whose 'KEY' is the run it leaves out, and holds the placeholder until a space follows", () => {
    const text = 'Then I print the file that starts with BEGIN RSA PRIVATE KEY'
    expect(thoughtLine(text)).toBe('Then I print the file that starts with')
    expect(thoughtLine(`${text} `)).toBe('Then I print the file that starts with [REDACTED]')
  })

  it('never takes a URL with a password of punctuation for a plain word', () => {
    const text = 'Next I clone https://*:!!!!!!@git.example.com then'
    expect(leaks(text, '!!!!!!')).toEqual([])
    expect(thoughtLine('Next I clone https://*:!!!!')).toBe('Next I clone')
    expect(thoughtLine(text)).toBe('Next I clone [REDACTED]git.example.com then')
  })

  it("falls back to the paragraph before from the same mask, so a user-info the newest paragraph's '@' completes stays masked", () => {
    const text = 'I will clone https://deploy:hunter2-s3cret and then continue with the next step.\n\nops@example.com'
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
    const text = `I will clone https://deploy:\n\n${fill.join('\n\n')}\n\nhunter2-s3cret@git.example.com is the remote I push to after that.`
    expect(leaks(text, 'hunter2-s3cret').filter((state) => state.includes('@'))).toEqual([])
  })

  it('masks a base64 credential when a span pulls two longer runs holding its text into the shown paragraph', () => {
    // Each pass of the base64 check masks the first copy of the chunk's text, here one "A…A" run each.
    const chunk = btoa('AKIAIOSFODNN7EXAMPLE and more text here')
    const text = `x A${chunk}A A${chunk}A, see https://docs.example.com/p: ok.\n\n${fill[0]}\n\nI mail ops@example.com and pass ${chunk} on.`
    const line = thoughtLine(text)
    expect(line).not.toContain(chunk)
    expect(line).toContain('pass [REDACTED: encoded credential] on.')
  })

  it('starts the line in an earlier paragraph when a masked span swallows the blank lines before it (a known shortcut)', () => {
    const text = `First I read https://docs.example.com/page: the format section.\n\n${fill.join('\n\n')}\n\nFinally I mail the result to ops@example.com so that they know.`
    expect(thoughtLine(text)).toBe('First I read [REDACTED]example.com so that they know.')
  })
})

describe('thoughtLine masks a private-key block from its BEGIN line, before it picks a paragraph', () => {
  const keyBody = [
    'MIIEowIBAAKCAQEAu1SU1LfVLPHCozMxH2Mo4lgOEePzNm0tRgeLezV6ffAt0gun',
    'VTLw7onLRnrq0/IzW7yWR7QkrmBL7jTKEn5u+qKhbwKfBstIs+bMY2Zkp18gnTxK',
    'kqM9w2vVhpTb=',
  ]
  const body = keyBody.join('\n')
  const labels = ['RSA PRIVATE KEY', 'DSA PRIVATE KEY', 'EC PRIVATE KEY', 'OPENSSH PRIVATE KEY', 'PRIVATE KEY', 'ENCRYPTED PRIVATE KEY', 'PGP PRIVATE KEY BLOCK']
  // A legacy encrypted key has header lines and a blank line inside its block.
  const legacy = ['Proc-Type: 4,ENCRYPTED', 'DEK-Info: AES-128-CBC,3F17F5316E2BAC89', '']
  const blockLines = (label: string, headers: string[] = []) => [`-----BEGIN ${label}-----`, ...headers, ...keyBody, `-----END ${label}-----`]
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
      ['----BEGIN RSA PRIVATE KEY----', ...keyBody, '----END RSA PRIVATE KEY----'].join('\n'),
      ['BEGIN RSA PRIVATE KEY', ...keyBody, 'END RSA PRIVATE KEY'].join('\n'),
      ['---- BEGIN SSH2 ENCRYPTED PRIVATE KEY ----', 'Comment: "rsa-key-20240101"', ...keyBody, '---- END SSH2 ENCRYPTED PRIVATE KEY ----'].join('\n'),
      // The shared mask takes any one whitespace character between a header's words.
      blockLines('RSA\tPRIVATE\u00a0KEY').join('\n'),
      blockLines('RSA PRIVATE KEY').join('\r\n'),
    ]
    for (const block of variants) expect(leaks(`${lead}\n\n${block}\n\n${after}`, body)).toEqual([])
  })

  it('masks the rest of the burst after a private-key label named in prose with no END (a known shortcut)', () => {
    const text = 'The file starts with BEGIN OPENSSH PRIVATE KEY, so it is an OpenSSH key and not a PEM one.\n\nNext I check that the permissions on the key file are 600 and that I own it.'
    expect(thoughtLine(text)).toBe('The file starts with')
    expect(thoughtLine(`${text} `)).toBe('The file starts with [REDACTED]')
  })
})

describe('thoughtLine masks the value of a quoted AWS key field, through the shared key rule', () => {
  const names = ['SecretAccessKey', 'aws_secret_access_key', 'SessionToken', 'aws_session_token', 'AccessKeyId', 'aws_access_key_id']
  const mixedCase = (name: string) => name.replace(/[a-z]/gi, (c, i: number) => (i % 2 ? c.toUpperCase() : c.toLowerCase()))
  const value = 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY'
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
    for (const form of forms) {
      expect(thoughtLine(sts(form('SecretAccessKey')))).toMatch(/\[REDACTED\] "Expiration": "soon"\} and I keep going with the deploy\.$/)
    }
  })

  it('masks both values when a quoted field is glued onto the one before it', () => {
    const second = 'qzvkxjwpmtrnbhgfdlsczq'
    const text = `{u'SessionToken': u'${value}'aws_access_key_id: ${second} and on`
    expect(leaks(text, value)).toEqual([])
    expect(leaks(text, second)).toEqual([])
  })

  it('never shows a credential of an aws sts JSON response in any state of the stream, pretty-printed or compact', () => {
    const token = 'IQoJb3JpZ2luX2VjEJr9Sx9fakeQwZ8pLm4'
    const keyId = 'ASIAIOSFODNN7EXAMPLE'
    const response = { Credentials: { AccessKeyId: keyId, SecretAccessKey: value, SessionToken: token, Expiration: '2026-12-18T03:00:00Z' } }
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
    const jwt = 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U'
    const creds = [
      ['AKIAIOSFODNN7EXAMPLE', 'IOSFODNN7EXAMPLE'],
      ['https://deploy:hunter2-s3cret@git.example.com/repo.git', 'deploy:hunter2-s3cret'],
      ['xoxb-1234567890abcdef', '1234567890abcdef'],
      [jwt, jwt.slice(3)],
    ]
    for (const [cred, secret] of creds) {
      expect(leaks(`設定を読み、${cred} を使います`, secret)).toEqual([])
      expect(thoughtLine(`設定を読み、${cred.slice(0, 12)}`)).toBe('設定を読み、')
    }
  })

  it('holds a URL password that holds such a mark: the run keeps its start after a ://', () => {
    for (const mark of ['、', '。', '，', '／', '＠', '・']) {
      expect(leaks(`接続はhttps://deploy:pass${mark}wordxyz@git.example.com を使います`, `pass${mark}wordxyz`)).toEqual([])
    }
  })
})
