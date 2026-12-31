import { readFileSync } from 'node:fs'
import path from 'node:path'

import { describe, expect, it } from 'vitest'

import {
  backendShellDescription,
  classifyToolCall,
  declaredMcpToolTitle,
  deriveToolCallTitle,
  formatRawCommand,
  humanizeToolName,
  isSensitiveArgKey,
  mcpIdentityFromTitle,
  relDisplayPath,
  salientMcpArg,
  type ToolAction,
  type ToolCallTitleInput,
} from './toolCallTitle'
import { shortDisplayPath, tokenizeShell } from './shellCommandParse'

/**
 * The TypeScript half of the tool-call title conformance suite.
 *
 * Reads the SAME fixture as `test/test_tool_call_title.py`. The two
 * implementations (this module for the dashboard, `kiro_crew/tool_call_title.py`
 * for the Slack / Discord renderers) must agree on every case's ACTION and its
 * English TITLE, or a user sees one label in the dashboard and another in the
 * channel for the same call. The fixture is the contract; each side asserts it
 * in its own idiom.
 */
const FIXTURE = path.resolve(__dirname, '../../../test/fixtures/tool_call_titles.json')

type Case = {
  name: string
  input: ToolCallTitleInput
  expect: { action: ToolAction | null; more: number; title: string; kind: string; derived: boolean }
}

const cases: Case[] = JSON.parse(readFileSync(FIXTURE, 'utf8')).cases

describe('a find title names what it searches for, not what it skips (mirror of test_find_title_excluded_path.py)', () => {
  const derive = (command: string) => deriveToolCallTitle({ kind: 'execute', rawInput: { command } })
  it.each([
    ["find . -not -path '*/node_modules/*' -name '*.ts'", "Search '*.ts' in ."],
    ["find src -path '*/__pycache__' -prune -o -name '*.py' -print", "Search '*.py' in src"],
    ["find . -type d -name node_modules -prune -o -type f -name '*.json' -print", "Search '*.json' in ."],
    ["find . '(' -path ./dist -o -path ./build ')' -prune -o -name '*.js' -print", "Search '*.js' in ."],
    ["find . -not '(' -path ./a -o -path ./b ')' -name '*.md'", "Search '*.md' in ."],
    ["find . -path ./x -prune -o -name y -print | head", "Search 'y' in ."],
    ["find . -path ./build -prune -or -name '*.c' -print", "Search '*.c' in ."],
    ["find . -name node_modules -type d -prune -o -name '*.js' -print", "Search '*.js' in ."],
    ["find . -path ./x -a -prune -o -name y -print", "Search 'y' in ."],
    ["find . -name .git -prune -false -o -name '*.js'", "Search '*.js' in ."],
    ["find . '(' -path ./a -prune ')' -o -name y -print", "Search 'y' in ."],
    ["find . '(' -type d -path ./a -prune ')' -o -name y", "Search 'y' in ."],
    ["find . '(' -path ./a -prune -o -path ./b -prune ')' -o -name y -print", "Search 'y' in ."],
    ["find . '(' -path ./a -prune -o -name b ')' -o -name y", "Search 'b' in ."],
    ["find . -type f ! -path './.git/*'", "List files in ."],
    ["find . ! -name '*.pyc'", "List files in ."],
    ["find . -path ./node_modules -prune -o -print", "List files in ."],
    ["find . -maxdepth 1 -not -name '.*'", "List files in ."],
    ["find . -name '*.py'", "Search '*.py' in ."],
    ["find . -name '*.py' -not -path './venv/*'", "Search '*.py' in ."],
    ["find . -name '*.py' -o -name '*.pyi'", "Search '*.py' in ."],
    ["find . -not -newer x -name y", "Search 'y' in ."],
    ["find src -type f", "List files in src"],
    ["find . -iname readme.md", "Search 'readme.md' in ."],
    ["find . -name a -prune", "Search 'a' in ."],
    ["find . ! ! -name '*.py'", "Search '*.py' in ."],
    ["find . ! '(' ! -name '*.py' ')'", "Search '*.py' in ."],
  ])('%s', (command, want) => {
    expect(derive(command).title).toBe(want)
  })
  it.each([
    "find . \\( -path ./a -o -path ./b \\) -prune -o -name x -print",
    "find . -not -path './keep/*' -name '*.pyc' -delete",
    "find . -path ./vendor -prune -o -name '*.tmp' -exec rm {} \\;",
  ])('%s keeps the raw command', command => {
    const d = derive(command)
    expect([d.title, d.kind, d.derived]).toEqual([command, 'execute', false])
  })
})

describe('toolCallTitle fixture conformance', () => {
  it('has at least the corpus-shaped cases', () => {
    expect(cases.length).toBeGreaterThan(50)
  })

  for (const c of cases) {
    it(c.name, () => {
      const classified = classifyToolCall(c.input)
      if (c.expect.action === null) {
        expect(classified).toBeNull()
      } else {
        expect(classified?.action).toEqual(c.expect.action)
        expect(classified?.more).toBe(c.expect.more)
      }
      const derived = deriveToolCallTitle(c.input)
      expect(derived.title).toBe(c.expect.title)
      expect(derived.kind).toBe(c.expect.kind)
      expect(derived.derived).toBe(c.expect.derived)
    })
  }
})

describe('a grep or rg option value is never the query (mirror of test_tool_call_title_search_flag_values.py)', () => {
  const title = (command: string) => deriveToolCallTitle({ kind: 'execute', rawInput: { command } }).title
  it.each([
    'grep -rn --include \'*.py\' TODO src',
    'grep -rn --exclude-dir node_modules TODO src',
    'grep -rn --exclude \'*.min.js\' TODO src',
    'grep -d skip TODO src',
    'grep -D skip TODO src',
    'grep --binary-files without-match TODO src',
    'rg -M 200 TODO src',
    'rg --max-columns 150 TODO src',
    'rg --sort path TODO src',
    'rg --sortr modified TODO src',
    'rg -T js TODO src',
    'rg -j 4 TODO src',
    'rg --color never TODO src',
    'rg -d 2 TODO src',
    'rg -r X TODO src',
    'rg -E latin1 TODO src',
    'rg --max-filesize 1M TODO src',
    'rg --type-clear py TODO src',
    'rg --dfa-size-limit 1G TODO src',
    'rg --regex-size-limit 1G TODO src',
    'rg --field-match-separator : TODO src',
    'rg --field-context-separator :: TODO src',
    'rg --hyperlink-format default TODO src',
    'rg --maxdepth 2 TODO src',
    'git grep --max-depth 1 TODO src',
    'git grep --threads 4 TODO src',
  ])('%s', command => {
    expect(title(command)).toBe("Search 'TODO' in src")
  })
})

describe('a search with only a valued flag keeps the raw command (mirror of test_a_search_with_only_a_valued_flag_keeps_the_raw_command)', () => {
  // With the flag's value skipped there is no pattern left to name, so the
  // title is the command itself rather than the value shown as a query.
  it.each([
    'grep --label x',
    'rg --sort path',
    'rg -T js',
    'git grep --max-depth 1',
    'grep -d skip',
  ])('%s', command => {
    const d = deriveToolCallTitle({ kind: 'execute', rawInput: { command } })
    expect([d.title, d.kind, d.derived]).toEqual([command, 'execute', false])
  })
})

describe('a preprocessor option keeps the raw command (mirror of test_a_preprocessor_option_keeps_the_raw_command)', () => {
  const title = (command: string) => deriveToolCallTitle({ kind: 'execute', rawInput: { command } }).title
  // `--pre` runs a program on every file, so the title stays the command.
  it.each([
    'rg --pre ./bin/pre TODO src',
    'rg --pre cat TODO src',
  ])('%s', command => {
    expect(title(command)).toBe(command)
  })
})

describe('a bundle of short options reads as the options written apart (mirror of test_tool_call_title_option_bundles.py)', () => {
  const derive = (command: string) => deriveToolCallTitle({ kind: 'execute', rawInput: { command } })
  const title = (command: string) => derive(command).title
  it.each([
    ['du -hd 1 src', 'du -h -d 1 src', 'List files in src'],
    ['du -sB M src', 'du -s -B M src', 'List files in src'],
    ['tree -aL 2 src', 'tree -a -L 2 src', 'List files in src'],
    ['tree -aI node_modules src', 'tree -a -I node_modules src', 'List files in src'],
    ["ls -lI '*.pyc' src", "ls -l -I '*.pyc' src", 'List files in src'],
    ['ls -lw 80 src', 'ls -l -w 80 src', 'List files in src'],
    ["eza -lI '*.pyc' src", "eza -l -I '*.pyc' src", 'List files in src'],
    ['grep -rnA 3 TODO src', 'grep -rn -A 3 TODO src', "Search 'TODO' in src"],
    ['grep -rnm 5 TODO src', 'grep -rn -m 5 TODO src', "Search 'TODO' in src"],
    ['grep -rniC 2 TODO src', 'grep -rni -C 2 TODO src', "Search 'TODO' in src"],
    ['git grep -nA 3 TODO -- src', 'git grep -n -A 3 TODO -- src', "Search 'TODO' in src"],
    ['rg -nC 3 TODO src', 'rg -n -C 3 TODO src', "Search 'TODO' in src"],
    ['rg -inA 2 TODO src', 'rg -in -A 2 TODO src', "Search 'TODO' in src"],
    ['rg -it py TODO src', 'rg -i -t py TODO src', "Search 'TODO' in src"],
    ["rg -ig '*.py' TODO src", "rg -i -g '*.py' TODO src", "Search 'TODO' in src"],
    // `-r` is rg's replace option, not grep's recursion: it takes `TODO`.
    ['rg -nr TODO src', 'rg -n -r TODO src', "Search 'src'"],
  ])('%s ends in a value option', (bundled, apart, want) => {
    expect([title(bundled), title(apart)]).toEqual([want, want])
  })
  it.each([
    'grep -rne TODO src',
    'git grep -ne TODO -- src',
    'rg -ne TODO src',
    'rg -ine TODO src',
  ])('%s ends in the pattern option', command => {
    expect(title(command)).toBe("Search 'TODO' in src")
  })
  // `-tmd` is `-t md` and `-trust` is `-t rust`: the first letter that takes a
  // value owns the rest of the word, so the last letter is not an option at all.
  it.each([
    'rg -tmd TODO src',
    'rg -trust TODO src',
    'grep -dread TODO src',
    'grep -rnA3 TODO src',
  ])('%s has its value attached', command => {
    expect(title(command)).toBe("Search 'TODO' in src")
  })
  it.each([
    // A long option that ends in a value letter is not a bundle.
    ['rg --count TODO src', "Search 'TODO' in src"],
    ['rg --no-config TODO src', "Search 'TODO' in src"],
    // Neither is an operand that ends in one.
    ['du -sh build', 'List files in build'],
    ['ls -la view', 'List files in view'],
    ['grep -rn TODO build', "Search 'TODO' in build"],
    ['rg -n TODO build', "Search 'TODO' in build"],
    // Only ASCII letters and digits are option letters.
    ['du -éd 1 src', 'List files in 1'],
    // A bundle whose letters take no value is unchanged.
    ['ls -la src', 'List files in src'],
    ['grep -rnE TODO src', "Search 'TODO' in src"],
    // A word after `--` is an operand.
    ['grep -rn -- -rnA src', "Search '-rnA' in src"],
    ['ls -- -lI src', 'List files in -lI'],
  ])('%s is read as before', (command, want) => {
    expect(title(command)).toBe(want)
  })
  it.each([
    ["grep -r -e '-rnA' src", "Search '-rnA' in src"],
    ["grep -r --regexp '-rnA' src", "Search '-rnA' in src"],
    ["grep -rne '-rnA' src", "Search '-rnA' in src"],
    ["rg -e '-nC' src", "Search '-nC' in src"],
    ["ls -I '-lw' src", 'List files in src'],
  ])('%s keeps an option value whole even when it looks like a bundle', (command, want) => {
    expect(title(command)).toBe(want)
  })
  // With the value read as the option's there is no pattern left to name.
  it.each([
    'grep -rnA 3',
    'git grep -nA 3',
    'rg -nC 3',
  ])('%s keeps the raw command', command => {
    const d = derive(command)
    expect([d.title, d.kind, d.derived]).toEqual([command, 'execute', false])
  })
})

describe('a pattern option in one word reads like the two-word spelling (mirror of test_tool_call_title_attached_pattern.py)', () => {
  const title = (command: string) => deriveToolCallTitle({ kind: 'execute', rawInput: { command } }).title
  it.each([
    ['grep -rn -eTODO src', 'grep -rn -e TODO src'],
    ['grep -rn --regexp=TODO src', 'grep -rn --regexp TODO src'],
    ['grep -rn -eTODO -eFIXME src', 'grep -rn -e TODO -e FIXME src'],
    ['egrep -rn -eTODO src', 'egrep -rn -e TODO src'],
    ['git grep -n -eTODO -- src', 'git grep -n -e TODO -- src'],
    ['rg -n -eTODO src', 'rg -n -e TODO src'],
    ['rg -n --regexp=TODO src', 'rg -n --regexp TODO src'],
    ['rg -nA 2 -eTODO src', 'rg -n -A 2 -e TODO src'],
  ])('%s is %s', (attached, apart) => {
    expect([title(attached), title(apart)]).toEqual(["Search 'TODO' in src", "Search 'TODO' in src"])
  })
  it.each([
    // The value of an option passes through whole, even when it looks like one.
    ['grep -r -e -eTODO src', "Search '-eTODO' in src"],
    ['grep -r --regexp -eTODO src', "Search '-eTODO' in src"],
    ['grep -rn -- -eTODO src', "Search '-eTODO' in src"],
    // The first letter that takes a value owns the rest of the word.
    ['grep -rnA1 -e TODO src', "Search 'TODO' in src"],
    ['grep -rnm1e TODO src', "Search 'TODO' in src"],
    ['grep -rnm1eTODO src', "Search 'src'"],
    ['rg -rneTODO src', "Search 'src'"],
    // A word that does not start with the option is not read for one: what the
    // letters before an `e` are is the tool's to say, not this reader's.
    ['rg -fqueries.txt -e TODO src', "Search 'TODO' in src"],
    ['rg -n -fqueries.txt src', "Search 'src'"],
    ['grep -rneTODO src', "Search 'src'"],
    ['rg -ineTODO src', "Search 'src'"],
    // An attached pattern that looks like an option is still the pattern: `rg
    // --files` lists files, a pattern spelled `--files` is not that option.
    ['grep -rn -e-v src', "Search '-v' in src"],
    ['grep -rn --regexp=--files src', "Search '--files' in src"],
    ['rg -n -e-v src', "Search '-v' in src"],
    ['rg -n -e--files src', "Search '--files' in src"],
    ['rg -n --regexp=--files src', "Search '--files' in src"],
    // An option with nothing after it is the two-word spelling, and a longer option
    // that only starts with the same letters is another option.
    ['grep -rne TODO src', "Search 'TODO' in src"],
    ['grep --regexp TODO src', "Search 'TODO' in src"],
    ['grep -rn --regexp= TODO src', "Search 'TODO' in src"],
    // An operand that holds an `e` is not an option.
    ['grep -rn TODO service', "Search 'TODO' in service"],
    ['rg -n TODO service', "Search 'TODO' in service"],
    ["grep -rn --exclude-dir=build TODO src", "Search 'TODO' in src"],
    ["grep -rn '--include=*.py' TODO src", "Search 'TODO' in src"],
    ['rg --files-with-matches TODO src', "Search 'TODO' in src"],
    ["rg -n '--glob=*.py' TODO src", "Search 'TODO' in src"],
    // A listing reader has no pattern option: the word is a flag.
    ['ls -eTODO src', 'List files in src'],
    ['du -eTODO src', 'List files in src'],
    ['tree -eTODO src', 'List files in src'],
    ['ls -leTODO src', 'List files in src'],
    // With only the pattern there is no folder to name.
    ['grep -rn -eTODO', "Search 'TODO'"],
    ['rg -n -eTODO', "Search 'TODO'"],
    ['git grep -n -eTODO', "Search 'TODO'"],
  ])('%s is read as %s', (command, want) => {
    expect(title(command)).toBe(want)
  })
})

describe('tokenizeShell', () => {
  it('splits words, connectors and newlines', () => {
    expect(tokenizeShell('ls -la && cat a\ngrep x | wc')).toEqual([
      { word: 'ls' }, { word: '-la' }, { op: '&&' }, { word: 'cat' }, { word: 'a' }, { op: ';' },
      { word: 'grep' }, { word: 'x' }, { op: '|' }, { word: 'wc' },
    ])
  })

  it('joins quoted concatenations into one word', () => {
    expect(tokenizeShell(`rg -g"*.py" 'a b'`)).toEqual([{ word: 'rg' }, { word: '-g*.py' }, { word: 'a b' }])
  })

  it.each([
    ['$VAR', 'ls $HOME'],
    ['substitution', 'echo $(date)'],
    ['redirect', 'ls > out.txt'],
    ['append redirect', 'ls >> out.txt'],
    ['input redirect', 'wc < a.txt'],
    ['heredoc', "cat <<'EOF'\nx\nEOF"],
    ['glob', 'ls *.py'],
    ['tilde', 'cat ~/a'],
    ['subshell', '(ls)'],
    ['background', 'sleep 1 &'],
    ['backtick', 'echo `date`'],
    ['unterminated quote', "echo 'abc"],
    ['expansion in double quotes', 'echo "$X"'],
    ['comment', 'ls # list'],
  ])('rejects %s', (_label, script) => {
    expect(tokenizeShell(script)).toBeNull()
  })

  it('strips stderr-silencing redirects only', () => {
    expect(tokenizeShell('ls x 2>/dev/null')).toEqual([{ word: 'ls' }, { word: 'x' }])
    expect(tokenizeShell('ls x 2>&1')).toEqual([{ word: 'ls' }, { word: 'x' }])
    expect(tokenizeShell('ls x 2>err.txt')).toBeNull()
  })
})

describe('shortDisplayPath', () => {
  it.each([
    ['webview/src', 'webview'],
    ['foo/src/', 'foo'],
    ['packages/app/node_modules/', 'app'],
    ['src', 'src'],
    ['/a/b/c.ts', 'c.ts'],
    ['.', '.'],
    ['C:\\x\\y.txt', 'y.txt'],
  ])('%s -> %s', (input, expected) => {
    expect(shortDisplayPath(input)).toBe(expected)
  })
})

describe('relDisplayPath', () => {
  it('is relative under cwd, basename at cwd, parent/basename elsewhere', () => {
    expect(relDisplayPath('/p/src/a.ts', '/p')).toBe('src/a.ts')
    expect(relDisplayPath('/p', '/p')).toBe('p')
    expect(relDisplayPath('/q/r/s/t.ts', '/p')).toBe('s/t.ts')
    expect(relDisplayPath('/q/t.ts')).toBe('q/t.ts')
    expect(relDisplayPath('~/n/t.md')).toBe('~/n/t.md')
  })
})

describe('mcpIdentityFromTitle', () => {
  it.each([
    ['@kirocrew-core/session_send', 'kirocrew-core', 'session_send'],
    ['Running: @kirocrew-dashboard/chat_folder_tree', 'kirocrew-dashboard', 'chat_folder_tree'],
    ['kirocrew-core___wait', 'kirocrew-core', 'wait'],
    ['mcp__github__list_prs', 'github', 'list_prs'],
    ['kirocrew-core: list_sessions', 'kirocrew-core', 'list_sessions'],
    ['kirocrew-cron: cron_list', 'kirocrew-cron', 'cron_list'],
  ])('%s', (title, server, tool) => {
    expect(mcpIdentityFromTitle(title)).toEqual({ server, tool })
  })

  it('does not match a shell title or a plain phrase', () => {
    expect(mcpIdentityFromTitle('Running: ls -la')).toBeUndefined()
    expect(mcpIdentityFromTitle('Reading a.rs:1-20')).toBeUndefined()
    expect(mcpIdentityFromTitle('user@host/path')).toBeUndefined()
  })

  it('reads server: tool only for a tool Kiro Crew declares on that server', () => {
    expect(mcpIdentityFromTitle('github: list_prs')).toBeUndefined()
    expect(mcpIdentityFromTitle('kirocrew-core: no_such_tool')).toBeUndefined()
    // `session_send` is declared on kirocrew-dashboard, not on kirocrew-core.
    expect(mcpIdentityFromTitle('kirocrew-core: session_send')).toBeUndefined()
    expect(mcpIdentityFromTitle('kirocrew-core: constructor')).toBeUndefined()
    expect(mcpIdentityFromTitle('Note: done')).toBeUndefined()
    expect(mcpIdentityFromTitle('kirocrew-core: list_sessions now')).toBeUndefined()
  })
})

describe('humanizeToolName', () => {
  it.each([
    ['session_send', 'Session send'],
    ['artifact-folder-create', 'Artifact folder create'],
    ['ChorusDocRead', 'Chorus doc read'],
    ['wait', 'Wait'],
  ])('%s -> %s', (name, expected) => {
    expect(humanizeToolName(name)).toBe(expected)
  })
})

describe('declaredMcpToolTitle', () => {
  it('reads the server-keyed table and only its own properties', () => {
    expect(declaredMcpToolTitle('kirocrew-dashboard', 'session_send')).toBe('Send to session')
    expect(declaredMcpToolTitle('other-mcp', 'session_send')).toBeUndefined()
    expect(declaredMcpToolTitle('kirocrew-core', 'constructor')).toBeUndefined()
    expect(declaredMcpToolTitle('__proto__', 'toString')).toBeUndefined()
  })
})

describe('formatRawCommand', () => {
  it('keeps a short single line verbatim', () => {
    expect(formatRawCommand('ls -la')).toBe('ls -la')
  })

  it('marks further lines with an ellipsis', () => {
    expect(formatRawCommand('cat > x <<EOF\nbody\nEOF')).toBe('cat > x <<EOF …')
  })

  it('cuts a long line on a word boundary at or before 80 characters', () => {
    const words = Array.from({ length: 30 }, (_, i) => `word${i}`).join(' ')
    const out = formatRawCommand(words)
    expect(out.endsWith('…')).toBe(true)
    expect(out.length).toBeLessThanOrEqual(81)
    expect(words.startsWith(out.slice(0, -1))).toBe(true)
    expect(out.slice(0, -1).endsWith(' ')).toBe(false)
  })

  it('collapses internal whitespace', () => {
    expect(formatRawCommand('ls   -la\t src')).toBe('ls -la src')
  })
})

describe('deriveToolCallTitle rawTitle', () => {
  it('keeps the verbatim command for a shell call', () => {
    const d = deriveToolCallTitle({ kind: 'execute', title: 'shell', rawInput: { command: 'ls -la src' } })
    expect(d.rawTitle).toBe('ls -la src')
    expect(d.title).toBe('List files in src')
  })

  it('keeps the incoming title for a non-shell call', () => {
    const d = deriveToolCallTitle({ kind: 'other', title: '@kirocrew-core/session_send', rawInput: { target: 'x' } })
    expect(d.rawTitle).toBe('@kirocrew-core/session_send')
  })
})

describe('deriveToolCallTitle shell identity', () => {
  it.each<{ name: string; input: ToolCallTitleInput; shell: boolean; kind: string; rawTitle: string }>([
    { name: 'classified read', input: { kind: 'execute', rawInput: { command: 'cat a.ts' } }, shell: true, kind: 'read', rawTitle: 'cat a.ts' },
    { name: 'classified search pipeline', input: { kind: 'execute', rawInput: { command: 'rg x src | head -20' } }, shell: true, kind: 'search', rawTitle: 'rg x src | head -20' },
    { name: 'shell tool name without a kind', input: { toolName: 'shell', rawInput: { command: 'ls src' } }, shell: true, kind: 'read', rawTitle: 'ls src' },
    { name: 'live Running title with unknown kind', input: { kind: 'unknown', title: 'Running: rg x src | head -20' }, shell: true, kind: 'search', rawTitle: 'rg x src | head -20' },
    { name: 'backend description', input: { kind: 'execute', title: 'Read the source file', rawInput: { command: 'cat a.ts' } }, shell: true, kind: 'read', rawTitle: 'cat a.ts' },
    { name: 'unclassified shell command', input: { kind: 'execute', rawInput: { command: 'node app.js' } }, shell: true, kind: 'execute', rawTitle: 'node app.js' },
    { name: 'native read', input: { toolName: 'fs_read', kind: 'read', title: 'Reading a.ts', rawInput: { path: 'a.ts' } }, shell: false, kind: 'read', rawTitle: 'Reading a.ts' },
    { name: 'live MCP title', input: { kind: 'unknown', title: 'Running: @kirocrew-core/session_send', rawInput: { target: 'x' } }, shell: false, kind: 'other', rawTitle: 'Running: @kirocrew-core/session_send' },
    { name: 'non-shell fallback', input: { title: 'Inspect the workspace' }, shell: false, kind: 'other', rawTitle: 'Inspect the workspace' },
    { name: 'shell stub without a command', input: { kind: 'execute', title: 'shell' }, shell: false, kind: 'execute', rawTitle: 'shell' },
  ])('$name', ({ input, shell, kind, rawTitle }) => {
    expect(deriveToolCallTitle(input)).toMatchObject({ shell, kind, rawTitle })
  })
})

describe('salientMcpArg', () => {
  it('names only allowlisted keys and never a credential-marked one', () => {
    expect(salientMcpArg({ password: 'hunter2' })).toBeUndefined()
    expect(salientMcpArg({ api_key: 'sk-live', authToken: 'abc', text: 'hello', reason: 'why' })).toBeUndefined()
    expect(salientMcpArg({ token: 'abc', name: 'prod' })).toBe('prod')
    expect(salientMcpArg({ target: 'member-a', message: 'long text' })).toBe('member-a')
    // A minted session key is an internal id: the title names no argument, not the next one.
    expect(salientMcpArg({ target: 'chat-4-1796516625', message: 'long text' })).toBeUndefined()
    expect(salientMcpArg({ target: 'dashboard_chat-4-1796516625' })).toBeUndefined()
    expect(salientMcpArg({ target: 'chat-4' })).toBe('chat-4')
  })
  it('flags credential-marked key names in snake and camel case', () => {
    for (const k of ['password', 'api_key', 'authToken', 'SECRET', 'access-token', 'credentials', 'session_key']) expect(isSensitiveArgKey(k)).toBe(true)
    for (const k of ['target', 'path', 'job_id', 'keyboard', 'monkey', 'passenger']) expect(isSensitiveArgKey(k)).toBe(false)
  })
})

describe('backendShellDescription (R0.0, kiro-team/kiro-agent#2753)', () => {
  const described: ToolCallTitleInput = {
    kind: 'execute',
    toolName: 'execute_bash',
    title: 'Show working tree status',
    rawInput: { command: 'git status', description: 'Show working tree status' },
  }
  it('wins over the template and keeps the command as rawTitle', () => {
    expect(backendShellDescription(described)).toBe('Show working tree status')
    const d = deriveToolCallTitle(described)
    expect(d.title).toBe('Show working tree status')
    expect(d.rawTitle).toBe('git status')
    expect(d.derived).toBe(true)
    // The classifier still runs underneath: the structure is unchanged.
    expect(classifyToolCall(described)).toEqual(classifyToolCall({ kind: 'execute', rawInput: { command: 'git status' } }))
  })
  it('does not read a stub title or the command itself as a description', () => {
    for (const title of ['Run Command', 'shell', 'execute_bash', 'Running: git status', 'git   status', '']) {
      const d = deriveToolCallTitle({ kind: 'execute', title, rawInput: { command: 'git status' } })
      expect(d.title, title).toBe('Git status')
    }
  })
  it('does not read a stale description argument when the title is a stub (user-edited command)', () => {
    const d = deriveToolCallTitle({ kind: 'execute', title: 'Run Command', rawInput: { command: 'git status', description: 'Discard all local changes' } })
    expect(d.title).toBe('Git status')
  })
  it('takes a title with no command argument as the command, never as a description', () => {
    const d = deriveToolCallTitle({ kind: 'execute', title: 'Running: ls -la src' })
    expect(d.title).toBe('List files in src')
    expect(d.rawTitle).toBe('ls -la src')
  })
})
