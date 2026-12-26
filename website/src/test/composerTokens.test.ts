import { describe, it, expect } from 'vitest'
import { fileTokenRe, rowsHaveQuery, matchFileToken, matchPathToken, matchSkillToken, matchSpecQuery, PATH_TOKEN_RE, replaceTokenAtCaret, splitPathToken } from '../components/composerTokens'

// These matchers take the text BEFORE the caret. A returned string is the query
// (the picker opens); null means the caret is not inside a token (picker closed).

describe('matchSkillToken (caret-relative $ detection)', () => {
  it('opens on a bare $ at start or after whitespace (full list)', () => {
    expect(matchSkillToken('$')).toBe('')
    expect(matchSkillToken('hello $')).toBe('')
  })

  it('captures the slug up to the caret', () => {
    expect(matchSkillToken('$cr')).toBe('cr')
    expect(matchSkillToken('use $browser-auth')).toBe('browser-auth')
    expect(matchSkillToken('$oncall/handover')).toBe('oncall/handover')
  })

  it('fires mid-sentence: caret sits right after the token, text follows AFTER the caret', () => {
    // The component passes value.slice(0, caret); trailing text is not in `before`.
    // "check this $cr| more" -> before = "check this $cr"
    expect(matchSkillToken('check this $cr')).toBe('cr')
  })

  it('does NOT fire when the $ token is not the token at the caret', () => {
    // "$cr more|" -> before = "$cr more"; caret is after "more", not the token.
    expect(matchSkillToken('$cr more')).toBeNull()
    // whitespace immediately after $ breaks the token
    expect(matchSkillToken('$ ')).toBeNull()
  })

  it('excludes uppercase-led and mid-word shapes ($PATH, $HOME, foo$bar)', () => {
    expect(matchSkillToken('$PATH')).toBeNull()      // uppercase-led (not in [a-z0-9])
    expect(matchSkillToken('echo $HOME')).toBeNull()
    expect(matchSkillToken('foo$bar')).toBeNull()     // $ not at a word boundary
  })

  it('matches digit-led tokens — backend $skill grammar is [a-z0-9]-led', () => {
    // _DOLLAR_SKILL_PATTERN in skills.py allows a leading digit; the picker
    // stays in parity (an empty match list simply shows nothing in the UI).
    expect(matchSkillToken('$5')).toBe('5')
    expect(matchSkillToken('$3d-tool')).toBe('3d-tool')
    expect(matchSkillToken('it costs $5')).toBe('5')
  })
})

describe('matchSpecQuery (spec-folder pick)', () => {
  it('reads the spec-name prefix after .kiro/specs/', () => {
    expect(matchSpecQuery('.kiro/specs/')).toBe('')
    expect(matchSpecQuery('.kiro/specs/pod')).toBe('pod')
    expect(matchSpecQuery('.kiro\\specs\\pod')).toBe('pod')
  })

  it('is null inside a spec, or for any other query', () => {
    expect(matchSpecQuery('.kiro/specs/pod-cli/')).toBeNull()
    expect(matchSpecQuery('.kiro/specs/pod-cli/tasks')).toBeNull()
    expect(matchSpecQuery('.kiro/specs')).toBeNull()
    expect(matchSpecQuery('.kiro/steering/')).toBeNull()
    expect(matchSpecQuery('pkg/.kiro/specs/')).toBeNull()
    expect(matchSpecQuery('tasks')).toBeNull()
  })
})

describe('matchFileToken (caret-relative @ detection)', () => {
  it('opens on a bare @ and captures the query up to the caret', () => {
    expect(matchFileToken('@')).toBe('')
    expect(matchFileToken('open @src/App')).toBe('src/App')
  })

  it('fires mid-sentence with text after the caret excluded from `before`', () => {
    // "see @src/main.ts| for details" -> before = "see @src/main.ts"
    expect(matchFileToken('see @src/main.ts')).toBe('src/main.ts')
  })

  it('does NOT fire when the caret is past the token or @ is mid-word', () => {
    expect(matchFileToken('@src/App and more')).toBeNull() // whitespace after token
    expect(matchFileToken('foo@bar')).toBeNull()           // @ not at a boundary
  })

  it('keeps a spaced query only while keepSpaced accepts it', () => {
    const keep = (q: string) => rowsHaveQuery(['docs/My File.md'], q)
    expect(matchFileToken('see @my ', keep)).toBe('my ')
    expect(matchFileToken('see @my fi', keep)).toBe('my fi')
    expect(matchFileToken('see @my xyz', keep)).toBeNull()      // no row has it
    expect(matchFileToken('see @my\nfi', keep)).toBeNull()      // a newline ends it
    expect(matchFileToken('@a and @my fi', keep)).toBe('my fi') // the nearest @ only
    expect(matchFileToken('see @docs/my fi', keep)).toBe('docs/my fi')
  })

  it('finds a spaced query only at the start of a name or folder', () => {
    expect(rowsHaveQuery(['docs/my file name.md'], 'file n')).toBe(false) // mid-name
    expect(rowsHaveQuery(['docs/my file name.md'], 'y f')).toBe(false)
    expect(rowsHaveQuery(['docs\\my file.md'], 'my fi')).toBe(true)      // Windows separator
  })

  it('replaces the whole spaced query when a row is picked', () => {
    const v = 'see @my fi'
    expect(replaceTokenAtCaret(v, v.length, fileTokenRe('my fi'), '@docs/my file.md ').value).toBe('see @docs/my file.md ')
    expect(replaceTokenAtCaret('@a.b', 4, fileTokenRe('a.b'), '@x ').value).toBe('@x ')
  })
})

describe('matchPathToken (caret-relative ./ detection)', () => {
  it('opens on a bare ./ or ../ run and captures the whole token', () => {
    expect(matchPathToken('./')).toBe('./')
    expect(matchPathToken('../')).toBe('../')
    expect(matchPathToken('read ../../src/a')).toBe('../../src/a')
  })

  it('fires mid-sentence with text after the caret excluded from `before`', () => {
    expect(matchPathToken('open ./src/ma')).toBe('./src/ma')
    expect(matchPathToken('line one\n./sr')).toBe('./sr')
  })

  it('needs a separator, so abbreviations and full stops never open a menu', () => {
    expect(matchPathToken('e.g')).toBeNull()
    expect(matchPathToken('done.')).toBeNull()
    expect(matchPathToken('..')).toBeNull()
    expect(matchPathToken('...')).toBeNull()
  })

  it('does NOT fire when the caret is past the token or the dot is mid-word', () => {
    expect(matchPathToken('./src and more')).toBeNull()
    expect(matchPathToken('a/../b')).toBeNull()
  })

  it('leaves ~/ alone — home is not a completion root', () => {
    expect(matchPathToken('~/')).toBeNull()
    expect(matchPathToken('~/src/a')).toBeNull()
  })
})

describe('splitPathToken (directory prefix vs partial name)', () => {
  it('splits at the last separator, keeping the prefix verbatim', () => {
    expect(splitPathToken('./')).toEqual({ dir: './', partial: '' })
    expect(splitPathToken('./src/comp')).toEqual({ dir: './src/', partial: 'comp' })
    expect(splitPathToken('../../a/b')).toEqual({ dir: '../../a/', partial: 'b' })
  })
})

describe('replaceTokenAtCaret (caret-relative insertion)', () => {
  it('replaces the $token at the caret and preserves text after the caret', () => {
    // "check this $cr| more" -> caret after "$cr" (index 14)
    const value = 'check this $cr more'
    const caret = 'check this $cr'.length
    const next = replaceTokenAtCaret(value, caret, /(^|[\s])\$[a-z0-9/_-]*$/, '$cr-review ')
    expect(next.value).toBe('check this $cr-review  more')
    expect(next.caret).toBe('check this $cr-review '.length)
  })

  it('replaces the @token at the caret and preserves text after the caret', () => {
    const value = 'see @src/ma for details'
    const caret = 'see @src/ma'.length
    const next = replaceTokenAtCaret(value, caret, /(^|[\s])@\S*$/, '@src/main.ts ')
    expect(next.value).toBe('see @src/main.ts  for details')
    expect(next.caret).toBe('see @src/main.ts '.length)
  })

  it('preserves the word-boundary prefix (leading space) before the token', () => {
    const next = replaceTokenAtCaret('a $c', 4, /(^|[\s])\$[a-z0-9/_-]*$/, '$cr-review ')
    expect(next.value).toBe('a $cr-review ')
  })
})

// The headline motivation is "token followed by a newline / trailing text no
// longer closes the picker" — because the component slices to the caret. These
// lock the multi-line case and the detection↔insertion span agreement.
const SKILL_INSERT_RE = /(^|[\s])\$[a-z0-9/_-]*$/
const FILE_INSERT_RE = /(^|[\s])@\S*$/

describe('caret-relative detection across newlines + detection↔insertion agreement', () => {
  it('opens on a $ token at the caret on a later line (newline in before-slice)', () => {
    expect(matchSkillToken('line one\n$cr')).toBe('cr')
    expect(matchFileToken('line one\n@src/a')).toBe('src/a')
  })

  it('opens on a bare $ right after a newline (full list)', () => {
    expect(matchSkillToken('first line\n$')).toBe('')
  })

  it('insertion replaces exactly the span detection matched (no drift on the real path)', () => {
    // "hi $cr| more\nnext" — before-caret is "hi $cr". detection sees "cr";
    // insertion (permissive regex) replaces the identical $cr span, leaving the
    // after-caret text (including the trailing newline/next line) untouched.
    const value = 'hi $cr more\nnext'
    const caret = 'hi $cr'.length
    expect(matchSkillToken(value.slice(0, caret))).toBe('cr')
    const next = replaceTokenAtCaret(value, caret, SKILL_INSERT_RE, '$cr-review ')
    expect(next.value).toBe('hi $cr-review  more\nnext')
  })

  it('path insertion replaces exactly the detected token, prefix and all', () => {
    const value = 'read ./src/ma later'
    const caret = 'read ./src/ma'.length
    expect(matchPathToken(value.slice(0, caret))).toBe('./src/ma')
    const next = replaceTokenAtCaret(value, caret, PATH_TOKEN_RE, './src/main.ts ')
    expect(next.value).toBe('read ./src/main.ts  later')
  })

  it('path insertion replaces a multi-level ../ run as one span', () => {
    const value = 'read ../../src/a'
    const next = replaceTokenAtCaret(value, value.length, PATH_TOKEN_RE, '../../src/app.ts ')
    expect(next.value).toBe('read ../../src/app.ts ')
  })

  it('@ insertion preserves after-caret content across a newline', () => {
    const value = 'see @src/ma\nrest'
    const caret = 'see @src/ma'.length
    expect(matchFileToken(value.slice(0, caret))).toBe('src/ma')
    const next = replaceTokenAtCaret(value, caret, FILE_INSERT_RE, '@src/main.ts ')
    expect(next.value).toBe('see @src/main.ts \nrest')
  })
})

// Issue #22348: a CJK IME emits ¥ (U+00A5), ￥ (U+FFE5) or ＄ (U+FF04) for the
// same physical Shift+4 that types $ on a US layout. All three open the skills
// list as aliases of $, and selecting a skill rewrites the aliased token to the
// canonical $-prefixed marker the backend resolves.
const SKILL_ALIAS_INSERT_RE = /(^|[\s])[$\u00A5\uFFE5\uFF04][a-z0-9/_-]*$/u

describe('matchSkillToken — CJK currency-symbol aliases (issue #22348)', () => {
  it('opens on a bare aliased sigil at a word boundary (full list)', () => {
    expect(matchSkillToken('\u00A5')).toBe('')      // ¥
    expect(matchSkillToken('\uFFE5')).toBe('')      // ￥
    expect(matchSkillToken('\uFF04')).toBe('')      // ＄
    expect(matchSkillToken('hello \u00A5')).toBe('')
  })

  it('captures the slug after an aliased sigil, same as $', () => {
    expect(matchSkillToken('\u00A5cr')).toBe('cr')
    expect(matchSkillToken('use \uFFE5browser-auth')).toBe('browser-auth')
    expect(matchSkillToken('\uFF04oncall/handover')).toBe('oncall/handover')
  })

  it('keeps the existing $ behaviour unchanged', () => {
    expect(matchSkillToken('$cr')).toBe('cr')
    expect(matchSkillToken('$')).toBe('')
    expect(matchSkillToken('$PATH')).toBeNull()
    expect(matchSkillToken('foo$bar')).toBeNull()
  })

  it('does NOT fire when an aliased token is not the token at the caret', () => {
    expect(matchSkillToken('\u00A5cr more')).toBeNull()
    expect(matchSkillToken('\u00A5 ')).toBeNull()
  })

  it('insertion regex rewrites an aliased token to the canonical $skill', () => {
    const value = 'use \u00A5cr'
    const next = replaceTokenAtCaret(value, value.length, SKILL_ALIAS_INSERT_RE, '$cr-review ')
    expect(next.value).toBe('use $cr-review ')
    expect(next.caret).toBe('use $cr-review '.length)
  })
})
