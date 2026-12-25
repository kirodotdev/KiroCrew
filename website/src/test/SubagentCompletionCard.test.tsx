import { describe, it, expect, vi } from 'vitest'
import { screen, fireEvent } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import SubagentCompletionCard from '../pages/chat/SubagentCompletionCard'
import {
  isSubagentCompletionMessage,
  parseSubagentCompletion,
  isModelDowngrade,
} from '../lib/subagentCompletion'
import type { RootState } from '../store'
import type { ChatMessage } from '../types'

type ChatState = RootState['chat']

const SINGLE = [
  '[Subagent completion event]',
  'Agent `53e3e5eb` (kirocrew) completed ✅',
  'Task: Add TWO short UI labels to the GERMAN (de) catalog',
  '',
  'Added both keys and ran the parity check.',
].join('\n')

const WAVE = [
  '[Subagent batch completion event]',
  'Batch results 1/1 — wave finished: 8 ✅ · 1 ❌ · 0 ⏹ of 9 agents. All results delivered.',
  'This run is complete. Finish processing all results before spawning any follow-up sub-agents.',
  'Failures are listed first. Full outputs are on disk — read the result paths on demand; do NOT re-run completed agents.',
  '',
  '— `b8185d65` failed ❌ · Add TWO short UI labels to the SPANISH (es) catalog',
  '  Error: catalog parity check failed',
  '— `53e3e5eb` ✅ Add TWO short UI labels to the GERMAN (de) catalog',
  '  → /home/u/.kiro/crew/subagents/53e3e5eb/result.txt',
].join('\n')

const CHUNK = [
  '[Subagent batch completion event]',
  'Batch results 1/3 — 10 of 30 delivered, 20 still running.',
  'Process these results now, but do NOT spawn new sub-agents yet — more result batches from this run are still arriving, and spawning now will interleave with them.',
  'Failures are listed first. Full outputs are on disk — read the result paths on demand; do NOT re-run completed agents.',
  '',
  '— `53e3e5eb` ✅ Add TWO short UI labels to the GERMAN (de) catalog',
].join('\n')

function msg(content = SINGLE, overrides: Partial<ChatMessage> = {}): ChatMessage {
  return { role: 'subagent', content, cls: '', ...overrides }
}

describe('subagentCompletion parsing/detection', () => {
  it('parses a per-agent completion, keeping the payload and dropping the header', () => {
    const p = parseSubagentCompletion(SINGLE)!
    expect(p.kind).toBe('single')
    if (p.kind !== 'single') return
    expect(p.agentId).toBe('53e3e5eb')
    expect(p.agentName).toBe('kirocrew')
    expect(p.outcome).toBe('ok')
    expect(p.task).toBe('Add TWO short UI labels to the GERMAN (de) catalog')
    expect(p.body).toBe('Added both keys and ran the parity check.')
  })

  it('reads the outcome from the glyph, not the English status word', () => {
    const failed = SINGLE.replace('completed ✅', 'failed ❌')
    const stopped = SINGLE.replace('completed ✅', 'stopped by user ⏹')
    // The delivery-timeout variant carries no status word at all.
    const bare = SINGLE.replace('Agent `53e3e5eb` (kirocrew) completed ✅', 'Agent `53e3e5eb` ❌')
    expect((parseSubagentCompletion(failed) as { outcome: string }).outcome).toBe('failed')
    expect((parseSubagentCompletion(stopped) as { outcome: string }).outcome).toBe('stopped')
    expect((parseSubagentCompletion(bare) as { outcome: string }).outcome).toBe('failed')
  })

  it('parses the restart-recovery and delivery-timeout headers, where the glyph sits MID-line', () => {
    // subagent.py's _notify_orphan / notify_injection_failed put an explanation
    // after the glyph AND run the Task line straight into the payload with NO
    // blank line. Fixtures below are byte-shaped like the real messages: an
    // invented blank separator is what previously let the payload loss pass.
    const shapes: [string, string, string, string][] = [
      [
        'Agent `53e3e5eb` ✅ finished before gateway restart',
        'Result saved at: `/home/u/.kiro/crew/subagents/53e3e5eb/result.txt`\nUse the read tool to retrieve it.',
        'ok',
        'finished before gateway restart',
      ],
      [
        'Agent `53e3e5eb` ⚠️ cut off mid-turn by gateway restart',
        'Partial output saved at: `/home/u/.kiro/crew/subagents/53e3e5eb/result.txt`',
        'interrupted',
        'cut off mid-turn by gateway restart',
      ],
      [
        'Agent `53e3e5eb` ❌ lost to gateway restart',
        'No result was captured before the restart.',
        'failed',
        'lost to gateway restart',
      ],
      [
        'Agent `53e3e5eb` ❌ delivery timed out',
        'The agent finished but result delivery timed out.',
        'failed',
        'delivery timed out',
      ],
    ]
    for (const [header, payload, outcome, note] of shapes) {
      const content = [
        '[Subagent completion event]',
        header,
        'Task: Add TWO short UI labels to the GERMAN (de) catalog',
        payload,
      ].join('\n')
      const p = parseSubagentCompletion(content)
      expect(p, header).not.toBeNull()
      expect((p as { outcome: string }).outcome, header).toBe(outcome)
      // The words beside the glyph are salvaged from the header line...
      expect((p as { body: string }).body, header).toContain(note)
      // ...and the payload lines survive even though no blank line precedes them.
      // Losing these means an orphan card names no result location at all.
      for (const line of payload.split('\n')) {
        expect((p as { body: string }).body, `${header} :: ${line}`).toContain(line)
      }
    }
  })

  it('does not repeat a status word the chip already renders', () => {
    const p = parseSubagentCompletion(SINGLE) as { body: string }
    expect(p.body).not.toMatch(/^completed/i)
    expect(p.body).toBe('Added both keys and ran the parity check.')
  })

  it('parses a final wave digest with its tallies', () => {
    const p = parseSubagentCompletion(WAVE)!
    expect(p.kind).toBe('batch')
    if (p.kind !== 'batch') return
    expect(p.final).toBe(true)
    expect(p.chunk).toBe(1)
    expect(p.chunks).toBe(1)
    expect(p.ok).toBe(8)
    expect(p.failed).toBe(1)
    expect(p.stopped).toBe(0)
    expect(p.total).toBe(9)
    expect(p.delivered).toBe(9)
    // The spawn-discipline instructions are addressed to the model, not the
    // reader, so they must not survive into the disclosed payload.
    expect(p.body).not.toContain('do NOT re-run')
    expect(p.body).not.toContain('This run is complete')
    expect(p.body).toContain('b8185d65')
  })

  it('parses a mid-wave chunk as progress, not completion', () => {
    const p = parseSubagentCompletion(CHUNK)!
    expect(p.kind).toBe('batch')
    if (p.kind !== 'batch') return
    expect(p.final).toBe(false)
    expect(p.delivered).toBe(10)
    expect(p.total).toBe(30)
    expect(p.running).toBe(20)
    expect(p.body).not.toContain('do NOT spawn new sub-agents')
  })

  it('detects the event under every role the gateway injects it as', () => {
    expect(isSubagentCompletionMessage(msg())).toBe(true)
    expect(isSubagentCompletionMessage(msg(WAVE, { role: 'user' }))).toBe(true)
    expect(isSubagentCompletionMessage(msg(SINGLE, { role: 'assistant' }))).toBe(true)
    expect(isSubagentCompletionMessage(msg(SINGLE, { role: 'tool' }))).toBe(false)
  })

  it('ignores ordinary messages, including one that merely mentions the prefix', () => {
    expect(isSubagentCompletionMessage(msg('hello world', { role: 'user' }))).toBe(false)
    expect(
      isSubagentCompletionMessage(msg('tell me about [Subagent completion event]', { role: 'user' })),
    ).toBe(false)
  })

  it('does NOT detect a prefixed message whose header cannot be parsed (falls back, no data loss)', () => {
    // Callers branch to a card that renders null on a failed parse, so a
    // prefix-only match would make the result disappear from the transcript.
    expect(parseSubagentCompletion('[Subagent completion event]\nmalformed')).toBeNull()
    expect(parseSubagentCompletion('[Subagent batch completion event]\nBatch results ???')).toBeNull()
    expect(isSubagentCompletionMessage(msg('[Subagent completion event]\nmalformed'))).toBe(false)
  })
})

describe('SubagentCompletionCard rendering', () => {
  const store = () => createTestStore({ chat: {} as unknown as ChatState })

  it('renders the task as the headline with the payload folded away', () => {
    renderWithProviders(<SubagentCompletionCard message={msg()} />, { store: store() })
    expect(screen.getByText('Add TWO short UI labels to the GERMAN (de) catalog')).toBeTruthy()
    expect(screen.getByText('Completed')).toBeTruthy()
    expect(screen.getByText('Show details')).toBeTruthy()
    expect(screen.queryByText(/ran the parity check/)).toBeNull()
  })

  it('expands to reveal the payload on toggle', () => {
    renderWithProviders(<SubagentCompletionCard message={msg()} />, { store: store() })
    fireEvent.click(screen.getByText('Show details'))
    expect(screen.getByText('Hide details')).toBeTruthy()
    expect(screen.getByText(/ran the parity check/)).toBeTruthy()
  })

  it('falls back to the agent id when the event carries no task line', () => {
    const noTask = ['[Subagent completion event]', 'Agent `53e3e5eb` completed ✅', '', 'done'].join('\n')
    renderWithProviders(<SubagentCompletionCard message={msg(noTask)} />, { store: store() })
    expect(screen.getByText('Agent 53e3e5eb')).toBeTruthy()
  })

  it('summarises a finished wave with per-outcome tallies', () => {
    renderWithProviders(<SubagentCompletionCard message={msg(WAVE)} />, { store: store() })
    expect(screen.getByText('9 of 9 subagents finished')).toBeTruthy()
    expect(screen.getByTestId('chip-ok').textContent).toContain('8')
    expect(screen.getByTestId('chip-failed').textContent).toContain('1')
    // A zero tally is omitted rather than shown as "0".
    expect(screen.queryByTestId('chip-stopped')).toBeNull()
  })

  it('reports a mid-wave chunk as delivered-so-far, without asserting live state', () => {
    renderWithProviders(<SubagentCompletionCard message={msg(CHUNK)} />, { store: store() })
    expect(screen.getByText('10 of 30 results delivered')).toBeTruthy()
    // A partial delivery gets a muted incomplete glyph, NOT the success tick: a
    // green check on a wave whose siblings are still running reads as "done".
    expect(screen.getByTestId('glyph-partial')).toBeTruthy()
    // And no live count: a card is permanent scrollback, so a "20 running" chip
    // would still claim it months after the wave ended. The ratio carries it.
    expect(screen.queryByTestId('chip-running')).toBeNull()
    // No part total: mid-wave it is a forecast a partial delivery outgrows, and
    // no bare fraction either.
    expect(screen.queryByText(/^Part /)).toBeNull()
    expect(screen.queryByText('1/3')).toBeNull()
  })

  it('names the part count only on the last chunk, the one that knows it', () => {
    // Issue #54576: early partial deliveries pushed the forecast total up
    // ("1/4" then "5/6"); only the final chunk's count is exact.
    const mid = (k: number, j: number, done: number) =>
      CHUNK.replace('Batch results 1/3 — 10 of 30 delivered, 20 still running.',
        `Batch results ${k}/${j} — ${done} of 34 delivered, ${34 - done} still running.`)
    const shown: Array<[number, number, number]> = [[1, 4, 6], [5, 6, 29]]
    for (const [k, j, done] of shown) {
      const { unmount } = renderWithProviders(<SubagentCompletionCard message={msg(mid(k, j, done))} />, { store: store() })
      expect(screen.getByText(`${done} of 34 results delivered`)).toBeTruthy()
      expect(screen.queryByText(/^Part /)).toBeNull()
      unmount()
    }
    const last = WAVE.replace('Batch results 1/1 — wave finished: 8 ✅ · 1 ❌ · 0 ⏹ of 9 agents.',
      'Batch results 7/7 — wave finished: 33 ✅ · 1 ❌ · 0 ⏹ of 34 agents.')
    renderWithProviders(<SubagentCompletionCard message={msg(last)} />, { store: store() })
    expect(screen.getByText('Part 7 of 7')).toBeTruthy()
  })

  it('gives a finished wave the success tick, not the partial glyph', () => {
    const clean = WAVE
      .replace('16 ✅ · 1 ❌ · 1 ⏹ of 18 agents', '18 ✅ · 0 ❌ · 0 ⏹ of 18 agents')
    renderWithProviders(<SubagentCompletionCard message={msg(clean)} />, { store: store() })
    expect(screen.queryByTestId('glyph-partial')).toBeNull()
  })

  it('omits the part counter for a single-chunk wave', () => {
    renderWithProviders(<SubagentCompletionCard message={msg(WAVE)} />, { store: store() })
    expect(screen.queryByText(/^Part /)).toBeNull()
  })

  it('marks a task the headline had to cut, so the truncation is visible', () => {
    const long = 'x'.repeat(200)
    const longTask = SINGLE.replace('Add TWO short UI labels to the GERMAN (de) catalog', long)
    renderWithProviders(<SubagentCompletionCard message={msg(longTask)} />, { store: store() })
    // CSS truncate cannot cue this: 120 chars usually fit the row.
    expect(screen.getByText(`${'x'.repeat(120)}…`)).toBeTruthy()
  })

  it('keeps an emoji whole when the headline cut lands mid-surrogate-pair', () => {
    // 119 ASCII + 😀 (two UTF-16 units) straddles the 120-unit cap: a plain
    // .slice(0, 120) keeps the emoji's lone high surrogate, which renders as
    // U+FFFD. sliceCodePoints moves the end edge back off the pair, so the cut
    // lands at 119 and the label ends cleanly in '…'.
    const task = 'x'.repeat(119) + '😀' + 'y'.repeat(20)
    const emojiTask = SINGLE.replace('Add TWO short UI labels to the GERMAN (de) catalog', task)
    renderWithProviders(<SubagentCompletionCard message={msg(emojiTask)} />, { store: store() })
    const shown = screen.getByText(`${'x'.repeat(119)}…`)
    expect(shown).toBeTruthy()
    // No lone surrogate reached the DOM.
    const hasLoneSurrogate = (s: string) =>
      /[\ud800-\udbff](?![\udc00-\udfff])|(?<![\ud800-\udbff])[\udc00-\udfff]/.test(s)
    expect(hasLoneSurrogate(shown.textContent || '')).toBe(false)
  })

  it('leaves a task that fits unmarked', () => {
    renderWithProviders(<SubagentCompletionCard message={msg()} />, { store: store() })
    expect(screen.getByText('Add TWO short UI labels to the GERMAN (de) catalog')).toBeTruthy()
  })

  it('names the outcome of each digest row so it does not depend on an emoji font', () => {
    // WAVE carries a failure, so the card is already expanded.
    renderWithProviders(<SubagentCompletionCard message={msg(WAVE)} />, { store: store() })
    const body = screen.getByTestId('subagent-completion-card').textContent || ''
    // A success row carries no status word from the gateway — only the glyph —
    // so the word is substituted in.
    expect(body).toContain('Completed')
    // A failure row already names its status, so its glyph is simply dropped.
    expect(body).toContain('failed')
    expect(body).not.toContain('✅')
    expect(body).not.toContain('❌')
  })

  it('opens a failure expanded so the reason is not behind a click', () => {
    const failedMsg = msg(SINGLE.replace('completed ✅', 'failed ❌').replace(
      'Added both keys and ran the parity check.',
      'Error: catalog parity check failed',
    ))
    renderWithProviders(<SubagentCompletionCard message={failedMsg} />, { store: store() })
    expect(screen.getByText('Hide details')).toBeTruthy()
    expect(screen.getByText(/catalog parity check failed/)).toBeTruthy()
  })

  it('hands the parsed event to onOpenPanel and omits the button without one', () => {
    const onOpenPanel = vi.fn()
    const { unmount } = renderWithProviders(
      <SubagentCompletionCard message={msg()} onOpenPanel={onOpenPanel} />,
      { store: store() },
    )
    fireEvent.click(screen.getByTitle('Open in the Subagents panel'))
    expect(onOpenPanel).toHaveBeenCalledWith(expect.objectContaining({ agentId: '53e3e5eb' }))
    unmount()
    renderWithProviders(<SubagentCompletionCard message={msg()} />, { store: store() })
    expect(screen.queryByTitle('Open in the Subagents panel')).toBeNull()
  })

  it('renders a run the restart cut off as a warning, expanded, with where its partial landed', () => {
    // No blank line before the payload — exactly as _notify_orphan composes it.
    const orphan = [
      '[Subagent completion event]',
      'Agent `53e3e5eb` ⚠️ cut off mid-turn by gateway restart',
      'Task: Add TWO short UI labels to the GERMAN (de) catalog',
      'Partial output saved at: `/home/u/.kiro/crew/subagents/53e3e5eb/result.txt`',
    ].join('\n')
    renderWithProviders(<SubagentCompletionCard message={msg(orphan)} />, { store: store() })
    expect(screen.getByTestId('glyph-interrupted')).toBeTruthy()
    expect(screen.getByText('Interrupted')).toBeTruthy()
    // Opens expanded: the reader's next question is where the result went.
    expect(screen.getByText('Hide details')).toBeTruthy()
    expect(screen.getByText(/cut off mid-turn by gateway restart/)).toBeTruthy()
    expect(screen.getByText(/result\.txt/)).toBeTruthy()
  })

  it('renders nothing when the content cannot be parsed', () => {
    const { container } = renderWithProviders(
      <SubagentCompletionCard message={msg('[Subagent completion event]\nmalformed')} />,
      { store: store() },
    )
    expect(container.querySelector('[data-testid="subagent-completion-card"]')).toBeNull()
  })
})

describe('structured meta path (the #1792 fix)', () => {
  // The gateway stamps the header facts under message.meta.subagentCompletion.
  // The card reads those FIRST; the prose regexes are only a legacy fallback.
  const SINGLE_META = {
    subagentCompletion: {
      kind: 'single',
      agentId: '53e3e5eb',
      agentName: 'kirocrew',
      outcome: 'ok',
      task: 'Add TWO short UI labels to the GERMAN (de) catalog',
      note: '',
    },
  }
  const WAVE_META = {
    subagentCompletion: {
      kind: 'batch',
      final: true,
      chunk: 1,
      chunks: 1,
      ok: 8,
      failed: 1,
      stopped: 0,
      total: 9,
    },
  }

  it('parses a single completion from meta, taking the outcome and task from the fields', () => {
    const p = parseSubagentCompletion(SINGLE, SINGLE_META)!
    expect(p.kind).toBe('single')
    if (p.kind !== 'single') return
    expect(p.agentId).toBe('53e3e5eb')
    expect(p.agentName).toBe('kirocrew')
    expect(p.outcome).toBe('ok')
    expect(p.task).toBe('Add TWO short UI labels to the GERMAN (de) catalog')
    // Body still comes from the structural blank-line split, not the header prose.
    expect(p.body).toBe('Added both keys and ran the parity check.')
  })

  it('parses a wave digest from meta, taking the tallies from the fields', () => {
    const p = parseSubagentCompletion(WAVE, WAVE_META)!
    expect(p.kind).toBe('batch')
    if (p.kind !== 'batch') return
    expect(p.final).toBe(true)
    expect(p.ok).toBe(8)
    expect(p.failed).toBe(1)
    expect(p.total).toBe(9)
    expect(p.delivered).toBe(9)
    // The spawn-discipline prose still drops out via the blank-line split.
    expect(p.body).not.toContain('do NOT re-run')
    expect(p.body).toContain('b8185d65')
  })

  it('renders the card from meta even when the header PROSE is reworded', () => {
    // This is the whole point of #1792: a copy tweak that breaks every regex
    // must NOT break the card, because the card reads meta, not the prose.
    const reworded = [
      '[Subagent completion event]',
      'Subagent 53e3e5eb wrapped up successfully 🎉', // no `Agent \`id\`` shape, no glyph the regex knows
      'Task: Add TWO short UI labels to the GERMAN (de) catalog',
      '',
      'Added both keys and ran the parity check.',
    ].join('\n')
    // The regex path alone cannot parse this shape...
    expect(parseSubagentCompletion(reworded)).toBeNull()
    // ...but with meta the card still renders the correct outcome.
    renderWithProviders(
      <SubagentCompletionCard message={msg(reworded, { meta: SINGLE_META })} />,
      { store: createTestStore({ chat: {} as unknown as ChatState }) },
    )
    expect(screen.getByText('Add TWO short UI labels to the GERMAN (de) catalog')).toBeTruthy()
    expect(screen.getByText('Completed')).toBeTruthy()
  })

  it('renders a reworded wave digest from meta', () => {
    const reworded = [
      '[Subagent batch completion event]',
      'All 9 helpers wrapped up: 8 good, 1 bad.', // regex-breaking rewrite
      '',
      '— `b8185d65` failed ❌ · es catalog',
      '— `53e3e5eb` ✅ de catalog',
    ].join('\n')
    expect(parseSubagentCompletion(reworded)).toBeNull()
    renderWithProviders(
      <SubagentCompletionCard message={msg(reworded, { meta: WAVE_META })} />,
      { store: createTestStore({ chat: {} as unknown as ChatState }) },
    )
    expect(screen.getByText('9 of 9 subagents finished')).toBeTruthy()
    expect(screen.getByTestId('chip-ok').textContent).toContain('8')
    expect(screen.getByTestId('chip-failed').textContent).toContain('1')
  })

  it('carries an orphan note from meta into the payload', () => {
    const orphan = [
      '[Subagent completion event]',
      'Agent `53e3e5eb` ✅ finished before gateway restart',
      'Task: catalog work',
      'Result saved at: `/home/u/.kiro/crew/subagents/53e3e5eb/result.txt`',
    ].join('\n')
    const p = parseSubagentCompletion(orphan, {
      subagentCompletion: {
        kind: 'single',
        agentId: '53e3e5eb',
        outcome: 'ok',
        task: 'catalog work',
        note: 'finished before gateway restart',
      },
    })!
    expect(p.kind).toBe('single')
    if (p.kind !== 'single') return
    expect(p.outcome).toBe('ok')
    expect(p.body).toContain('finished before gateway restart')
    // The result-path line survives via the no-blank-line agent split.
    expect(p.body).toContain('result.txt')
  })

  it('falls back to the regex path when meta is absent (legacy scrollback)', () => {
    // A row persisted before the gateway stamped meta must still render.
    const p = parseSubagentCompletion(SINGLE, undefined)!
    expect(p.kind).toBe('single')
    if (p.kind !== 'single') return
    expect(p.outcome).toBe('ok')
  })

  it('falls back to the regex path when meta is malformed, never a broken card', () => {
    // A wrong field type must not render a card with a NaN tally or undefined
    // outcome; it degrades to the prose path (which here still parses).
    const bad = { subagentCompletion: { kind: 'single', agentId: '', outcome: 'ok' } }
    const p = parseSubagentCompletion(SINGLE, bad)!
    // agentId empty in meta → meta rejected → regex fills the real id.
    expect(p.kind).toBe('single')
    if (p.kind !== 'single') return
    expect(p.agentId).toBe('53e3e5eb')
  })

  it('ignores a meta whose kind disagrees with the content prefix', () => {
    // A batch meta on a single-prefixed message (or vice versa) is a mismatch;
    // it must not cross-render. Falls through to the regex path.
    const p = parseSubagentCompletion(SINGLE, WAVE_META)!
    expect(p.kind).toBe('single') // came from the regex, not the batch meta
  })

  it('rejects a batch meta missing its tallies on the final chunk', () => {
    const bad = {
      subagentCompletion: { kind: 'batch', final: true, chunk: 1, chunks: 1, total: 9 },
    }
    // No ok/failed/stopped → meta rejected → regex path parses WAVE instead.
    const p = parseSubagentCompletion(WAVE, bad)!
    expect(p.kind).toBe('batch')
    if (p.kind !== 'batch') return
    expect(p.ok).toBe(8) // from the regex, proving the bad meta was not used
  })

  // `credits` / `elapsed` follow the backend presence rule: `credits` is a finite
  // number above zero, `elapsed` a finite number of zero or more.
  it('reads credits and elapsed from a single completion', () => {
    const p = parseSubagentCompletion(SINGLE, {
      subagentCompletion: { ...SINGLE_META.subagentCompletion, credits: 3.25, elapsed: 12.4 },
    })
    expect(p).toMatchObject({ kind: 'single', credits: 3.25, elapsed: 12.4 })
  })

  it('omits zero credits and keeps a zero elapsed', () => {
    const p = parseSubagentCompletion(SINGLE, {
      subagentCompletion: { ...SINGLE_META.subagentCompletion, credits: 0, elapsed: 0 },
    })
    expect(p).toMatchObject({ kind: 'single', elapsed: 0 })
    expect(p).not.toHaveProperty('credits')
  })

  it('omits a non-finite, negative or wrong-typed credits and elapsed', () => {
    for (const bad of [NaN, Infinity, -Infinity, -1, '3.25', true]) {
      const p = parseSubagentCompletion(SINGLE, {
        subagentCompletion: { ...SINGLE_META.subagentCompletion, credits: bad, elapsed: bad },
      })
      expect(p).toMatchObject({ kind: 'single' })
      expect(p).not.toHaveProperty('credits')
      expect(p).not.toHaveProperty('elapsed')
    }
  })

  // `costUsd` follows the credits rule; each count key is a whole number above zero.
  it('reads the dollar cost and the four counts from a single completion', () => {
    const usage = { costUsd: 0.1134567, inputTokens: 1200, outputTokens: 340, cachedReadTokens: 5000, cachedWriteTokens: 70 }
    const p = parseSubagentCompletion(SINGLE, {
      subagentCompletion: { ...SINGLE_META.subagentCompletion, ...usage },
    })
    expect(p).toMatchObject({ kind: 'single', ...usage })
  })

  it('omits a zero, negative, fractional or wrong-typed cost and count', () => {
    for (const bad of [0, -1, NaN, Infinity, '12', true, null]) {
      const p = parseSubagentCompletion(SINGLE, {
        subagentCompletion: { ...SINGLE_META.subagentCompletion, costUsd: bad, inputTokens: bad, outputTokens: 4 },
      })
      expect(p).toMatchObject({ kind: 'single', outputTokens: 4 })
      expect(p).not.toHaveProperty('costUsd')
      expect(p).not.toHaveProperty('inputTokens')
    }
    const fractional = parseSubagentCompletion(SINGLE, {
      subagentCompletion: { ...SINGLE_META.subagentCompletion, inputTokens: 12.5 },
    })
    expect(fractional).not.toHaveProperty('inputTokens')
  })

  it('adds no cost or count key when the meta carries none', () => {
    const p = parseSubagentCompletion(SINGLE, SINGLE_META)
    for (const key of ['costUsd', 'inputTokens', 'outputTokens', 'cachedReadTokens', 'cachedWriteTokens']) {
      expect(p).not.toHaveProperty(key)
    }
  })

  it('reads the chunk credits sum from a final and a mid-wave digest', () => {
    const midContent = [
      '[Subagent batch completion event]',
      'Batch results 1/2 — 2 of 3 delivered, 1 still running.',
      '',
      'body',
    ].join('\n')
    const midMeta = { kind: 'batch', final: false, chunk: 1, chunks: 2, total: 3, delivered: 2, running: 1 }
    const final = (credits: number) =>
      parseSubagentCompletion(WAVE, { subagentCompletion: { ...WAVE_META.subagentCompletion, credits } })
    const mid = (credits: number) =>
      parseSubagentCompletion(midContent, { subagentCompletion: { ...midMeta, credits } })

    expect(final(4)).toMatchObject({ kind: 'batch', running: 0, credits: 4 })
    expect(mid(3)).toMatchObject({ kind: 'batch', running: 1, credits: 3 })
    for (const zero of [final(0), mid(0)]) {
      expect(zero).toMatchObject({ kind: 'batch' })
      expect(zero).not.toHaveProperty('credits')
    }
  })
})

describe('card containment', () => {
  // jsdom computes no layout, so these are class-list contracts, the same
  // convention TranscriptRowGeometry.test.tsx pins: what must hold is that the
  // classes carrying the containment survive on the exact elements they guard.
  const store = () => createTestStore({ chat: {} as unknown as ChatState })

  it('clips its own box so content cannot paint outside the card', () => {
    renderWithProviders(<SubagentCompletionCard message={msg()} />, { store: store() })
    const root = screen.getByTestId('subagent-completion-card')
    expect(root.classList.contains('overflow-hidden')).toBe(true)
  })

  it('bounds the expanded body so a long wave digest scrolls inside the card', () => {
    // WAVE carries a failure, so the body opens expanded without a click.
    renderWithProviders(<SubagentCompletionCard message={msg(WAVE)} />, { store: store() })
    const body = screen.getByTestId('subagent-completion-body')
    // The literal bound, not a prefix match: a looser assertion would accept
    // max-h-0, which hides the digest entirely. 24rem = the 384px the capture
    // runner asserts (BODY_MAX_PX in capture-subagent-completion-overflow.mjs).
    expect(body.classList.contains('max-h-[24rem]')).toBe(true)
    expect(body.classList.contains('overflow-y-auto')).toBe(true)
    // Explicit, because a non-visible y-axis computes x's `visible` to `auto`:
    // without this the body is a two-axis scroller nothing needs (long inline
    // code and body text both wrap).
    expect(body.classList.contains('overflow-x-hidden')).toBe(true)
  })

  it('makes the scroll region keyboard-reachable with a visible focus ring', () => {
    // A failure digest opens expanded, so a keyboard user meets this scroller
    // without asking for it; unfocusable, it cannot be scrolled at all.
    renderWithProviders(<SubagentCompletionCard message={msg(WAVE)} />, { store: store() })
    const body = screen.getByTestId('subagent-completion-body')
    expect(body.getAttribute('tabindex')).toBe('0')
    expect(body.getAttribute('role')).toBe('region')
    const labelId = body.getAttribute('aria-labelledby')
    expect(labelId).toBeTruthy()
    expect(document.getElementById(labelId!)?.textContent).toContain('9 of 9 subagents finished')
    // Focusable is not enough: pre-fix the only indicator was the UA
    // :focus-visible outline, which the card root's overflow-hidden clips to
    // a hairline on the top edge alone — an INSET ring is the one indicator
    // its own clipping cannot swallow (WCAG 2.4.7). The shared
    // `focus-ring-accent-inset` utility paints that inset ring plus an opaque
    // `--text-strong` hairline so it also clears WCAG 1.4.11's 3:1 non-text
    // contrast in every theme (issue #4428); dropping it removes the indicator.
    expect(body.classList.contains('focus-ring-accent-inset')).toBe(true)
  })
})

describe('model provenance on the completion card (#3582)', () => {
  const store = () => createTestStore({ chat: {} as unknown as ChatState })

  const metaWith = (requestedModel: string, resolvedModel: string) => ({
    subagentCompletion: {
      kind: 'single',
      agentId: '53e3e5eb',
      agentName: 'kirocrew',
      outcome: 'ok',
      task: 'review the diff',
      note: '',
      requestedModel,
      resolvedModel,
    },
  })

  it('parses requested and resolved model from meta', () => {
    const p = parseSubagentCompletion(SINGLE, metaWith('claude-opus-4.8', 'claude-opus-4.8'))!
    expect(p.kind).toBe('single')
    if (p.kind !== 'single') return
    expect(p.requestedModel).toBe('claude-opus-4.8')
    expect(p.resolvedModel).toBe('claude-opus-4.8')
  })

  it('defaults both model fields to empty when meta omits them (and on the legacy prose path)', () => {
    const fromBareMeta = parseSubagentCompletion(SINGLE, {
      subagentCompletion: { kind: 'single', agentId: '53e3e5eb', outcome: 'ok' },
    })!
    const fromProse = parseSubagentCompletion(SINGLE)!
    for (const p of [fromBareMeta, fromProse]) {
      expect(p.kind).toBe('single')
      if (p.kind !== 'single') continue
      expect(p.requestedModel).toBe('')
      expect(p.resolvedModel).toBe('')
    }
  })

  it('renders the resolved model chip when known', () => {
    renderWithProviders(
      <SubagentCompletionCard message={msg(SINGLE, { meta: metaWith('', 'claude-opus-4.8') })} />,
      { store: store() },
    )
    const chip = screen.getByTestId('subagent-completion-model')
    expect(chip.textContent).toContain('claude-opus-4.8')
    // No downgrade (nothing was pinned) → not the warn styling.
    expect(chip.className).not.toContain('text-warn')
  })

  it('flags a downgrade when the served model differs from the pinned one', () => {
    renderWithProviders(
      <SubagentCompletionCard
        message={msg(SINGLE, { meta: metaWith('claude-opus-4.8', 'claude-opus-4.7') })}
      />,
      { store: store() },
    )
    const chip = screen.getByTestId('subagent-completion-model')
    expect(chip.textContent).toContain('claude-opus-4.7')
    expect(chip.className).toContain('text-warn')
    expect(chip.getAttribute('title')).toContain('claude-opus-4.8')
    expect(chip.getAttribute('title')).toContain('claude-opus-4.7')
  })

  it('omits the model chip entirely when the model is unknown', () => {
    const { container } = renderWithProviders(
      <SubagentCompletionCard message={msg(SINGLE, { meta: metaWith('', '') })} />,
      { store: store() },
    )
    expect(container.querySelector('[data-testid="subagent-completion-model"]')).toBeNull()
  })

  it('shows a neutral muted chip when requestedModel is "auto" and resolved is empty', () => {
    // Unpinned spawn: backend sets requested_model="auto", resolved="". The card
    // should show a neutral chip displaying "auto" (not accent, not amber) so the
    // user sees the subagent ran but no model was pinned.
    renderWithProviders(
      <SubagentCompletionCard message={msg(SINGLE, { meta: metaWith('auto', '') })} />,
      { store: store() },
    )
    const chip = screen.getByTestId('subagent-completion-model')
    expect(chip.textContent).toContain('auto')
    // Neutral styling: not the accent (resolved-known) path, not warn (downgrade).
    expect(chip.className).not.toContain('text-accent')
    expect(chip.className).not.toContain('text-warn')
    // Tooltip uses model_effective ("backend selects the model") for the auto sentinel.
    expect(chip.getAttribute('title')).toContain('backend selects')
  })

  it('uses model_label tooltip for a concrete requested-only chip (pinned, unresolved)', () => {
    // A pinned completion where the resolved model is unknown (""). Per the
    // convergent UX+FP fix: a concrete pinned id renders NO chip before resolution —
    // showing an unconfirmed pin as fact is misleading. The chip appears once the
    // model resolves.
    const { container } = renderWithProviders(
      <SubagentCompletionCard message={msg(SINGLE, { meta: metaWith('gpt-5.6-sol', '') })} />,
      { store: store() },
    )
    expect(container.querySelector('[data-testid="subagent-completion-model"]')).toBeNull()
  })
})

describe('isModelDowngrade / normalizeModelId (GPT review on #3582)', () => {
  it('does not flag a bare opus/sonnet pin served by the 5.5 row (claude_code_aliases)', () => {
    expect(isModelDowngrade('opus', 'claude-opus-5.5')).toBe(false)
    expect(isModelDowngrade('sonnet', 'claude-sonnet-5.5')).toBe(false)
  })

  it('does not flag a bare pin served a version its own registry row lists', () => {
    expect(isModelDowngrade('opus', 'global.anthropic.claude-opus-4-8[1m]')).toBe(false)
    expect(isModelDowngrade('opus', 'global.anthropic.claude-opus-5-5[1m]')).toBe(false)
  })

  it('compares a window-suffixed family pin through its picked id off the claude path', () => {
    expect(isModelDowngrade('opus[1m]', 'claude-opus-5-5[1m]', 'claude-opus-5-5[1m]')).toBe(false)
  })

  it('flags a bare pin served another version when no picked id is known', () => {
    expect(isModelDowngrade('opus', 'global.anthropic.claude-opus-5-6[1m]')).toBe(true)
    expect(isModelDowngrade('opus', 'claude-opus-5.6')).toBe(true)
    expect(isModelDowngrade('opus', 'claude-opus-4-8-20251101')).toBe(true)
    expect(isModelDowngrade('sonnet', 'global.anthropic.claude-sonnet-5-6[1m]')).toBe(true)
  })

  it('still flags a bare family request served another family', () => {
    // The Sonnet row lists claude-haiku-4.5 as a substitution alias, not a Sonnet.
    expect(isModelDowngrade('opus', 'global.anthropic.claude-sonnet-5-5[1m]')).toBe(true)
    expect(isModelDowngrade('opus', 'global.anthropic.claude-haiku-5-5[1m]')).toBe(true)
    expect(isModelDowngrade('sonnet', 'claude-haiku-4.5')).toBe(true)
  })

  it('gives a bare haiku or fable request the registry verdict', () => {
    // A bare haiku or fable keeps the registry's own verdict.
    expect(isModelDowngrade('haiku', 'claude-haiku-4.5')).toBe(true)
    expect(isModelDowngrade('fable', 'claude-haiku-4.5')).toBe(true)
  })

  it('still flags a versioned request served another version', () => {
    expect(isModelDowngrade('claude-opus-5-5', 'global.anthropic.claude-opus-5-6[1m]')).toBe(true)
    expect(isModelDowngrade('claude-opus-5-5', 'claude-opus-4-8')).toBe(true)
  })

  it('does not flag a pin vs its provider-prefixed canonical served id', () => {
    // The false positive the reviews caught: a config pin (dotted
    // `claude-opus-4.8`) and the id the adapter serves for the SAME registry
    // model (`global.anthropic.claude-opus-4-8[1m]`, `us.anthropic.…[1m]`) both
    // resolve to `opus-4.8-1m` through the shared registry, so this is an
    // honored pin, not a downgrade. This is the durable #5339 fold that replaced
    // the interim prefix/suffix-strip heuristic.
    expect(isModelDowngrade('claude-opus-4.8', 'global.anthropic.claude-opus-4-8[1m]')).toBe(false)
    expect(isModelDowngrade('Claude-Opus-4.8', 'us.anthropic.claude-opus-4-8[1m]')).toBe(false)
    expect(isModelDowngrade('opus-4.8-1m', 'claude-opus-4.8')).toBe(false)
  })

  it('DOES flag a 1M pin served as its 200K sibling (#5339)', () => {
    // The registry lists the 1M `opus-4.8-1m` (dotted `claude-opus-4.8`) and the
    // 200K `opus-4.8` (dashed `claude-opus-4-8`, `…anthropic.claude-opus-4-8`) as
    // DISTINCT models. Requesting the 1M model and being served the 200K one is
    // a real context-window downgrade — the exact conflation the old dot->dash
    // string fold hid, and what this flag exists to surface.
    expect(isModelDowngrade('claude-opus-4.8', 'claude-opus-4-8')).toBe(true)
    expect(isModelDowngrade('claude-opus-4.8', 'global.anthropic.claude-opus-4-8')).toBe(true)
  })

  it('DOES flag a real kiro downgrade the claude_code fold would hide (#5339 Design)', () => {
    // On the kiro/acp path Sonnet 4.6 (1M) and Haiku 4.5 (200K) are DISTINCT
    // models, though the claude_code index aliases both onto sonnet-4.6-1m. A
    // provider-blind claude_code-only fold would silently pass this real swap;
    // the acp-first fold keeps them distinct so it correctly flags.
    expect(isModelDowngrade('claude-sonnet-4.6', 'claude-haiku-4.5')).toBe(true)
    expect(isModelDowngrade('claude-opus-4.8', 'claude-opus-4.6')).toBe(true)
  })

  it('does not flag a 200K pin vs its own provider-prefixed served id', () => {
    // Both the pin and the served id name the 200K `opus-4.8` — an honored pin.
    expect(isModelDowngrade('claude-opus-4-8', 'us.anthropic.claude-opus-4-8')).toBe(false)
    expect(isModelDowngrade('claude-opus-4-8', 'global.anthropic.claude-opus-4-8')).toBe(false)
  })

  it('does not flag the "auto"/"default" sentinel or an unknown id', () => {
    // These fold to "auto" (no explicit pin) — no promise to break.
    expect(isModelDowngrade('auto', 'claude-opus-4-8')).toBe(false)
    expect(isModelDowngrade('AUTO', 'gpt-5.6-sol')).toBe(false)
    expect(isModelDowngrade('default', 'gpt-5.6-sol')).toBe(false)
    expect(isModelDowngrade('', 'gpt-5.6-sol')).toBe(false)
    expect(isModelDowngrade('claude-opus-4.8', '')).toBe(false)
  })

  it('DOES flag a genuine model change, including a version-family shift', () => {
    expect(isModelDowngrade('claude-opus-4.8', 'claude-opus-4.7')).toBe(true)
    expect(isModelDowngrade('claude-opus-4.8', 'gpt-5.6-sol')).toBe(true)
    // The UX false-negative: a version-family PREFIX is a different model and
    // must NOT be swallowed by prefix/suffix folding.
    expect(isModelDowngrade('claude-opus-4', 'claude-opus-4-1')).toBe(true)
    expect(isModelDowngrade('claude-opus-4.8', 'us.anthropic.claude-opus-4-7-v1:0')).toBe(true)
    // Boundary: opus-4-8 must NOT be treated as the same as opus-4-80.
    expect(isModelDowngrade('claude-opus-4-8', 'claude-opus-4-80')).toBe(true)
  })

  it('treats an UNRECOGNIZED routing prefix as inconclusive, never a downgrade (#5394)', () => {
    // For an id the registry does NOT list (GPT/DeepSeek/Qwen), a partition or
    // vendor outside the known strip set leaves the served id as
    // `<unknown-prefix>-<bare pin>` — an unstripped routing shape, not evidence
    // of a different model. A missed downgrade is safer than a false amber on an
    // honored pin. (Anthropic-registry ids resolve through the shared fold and
    // no longer depend on this heuristic.)
    expect(isModelDowngrade('gpt-5.6-sol', 'newvendor.gpt-5.6-sol')).toBe(false)
    expect(isModelDowngrade('gpt-5.6-sol', 'azure.openai.gpt-5.6-sol')).toBe(false)
    // A KNOWN prefix on the same 200K model is also an honored pin.
    expect(isModelDowngrade('claude-opus-4-8', 'apac.anthropic.claude-opus-4-8')).toBe(false)
  })

  it('flags a REGISTERED pin served an unregistered id — registry fold wins (#5339)', () => {
    // When either side resolves through the registry, the canonical fold is
    // authoritative: the unregistered-id token-suffix heuristic is skipped, so a
    // registered pin served an unrecognized id is a genuine difference, not the
    // old "inconclusive, no amber". `claude-opus-4.8` -> opus-4.8-1m (registered)
    // vs a served id the registry does not list -> flags.
    expect(isModelDowngrade('claude-opus-4.8', 'newvendor.some-other-model')).toBe(true)
    // And a registered pin vs a genuinely different registered served model.
    expect(isModelDowngrade('claude-opus-4.8', 'claude-sonnet-4.6')).toBe(true)
  })

  it('does NOT false-flag a registered pin vs a version-suffixed id of the same base (#6280)', () => {
    // A served Bedrock on-demand id (`…claude-opus-4-8-v1:0`) is unregistered
    // (the registry carries no `-v1:0` window entry). The pin resolves to a
    // canonical key, the served id does not — so the registry short-circuit is
    // SKIPPED and the fall-through compares RAW string folds (one normal form):
    // both strip to `claude-opus-4-8`, an honored pin, no amber. Comparing the
    // pin's canonical key against the served raw fold would false-flag it (GPT).
    expect(isModelDowngrade('claude-opus-4.8', 'us.anthropic.claude-opus-4-8-v1:0')).toBe(false)
    expect(isModelDowngrade('claude-opus-4-8', 'anthropic.claude-opus-4-8:0')).toBe(false)
    // A DIFFERENT version-family under a version suffix still flags.
    expect(isModelDowngrade('claude-opus-4.8', 'us.anthropic.claude-opus-4-7-v1:0')).toBe(true)
  })

  it('folds BOTH sides symmetrically: a canonical-form pin vs its bare served id (#5394)', () => {
    // A pin can itself be written in provider-canonical form; both sides resolve
    // to the same registry model, so this is an honored pin, not a downgrade.
    expect(isModelDowngrade('us.anthropic.claude-opus-4-8[1m]', 'claude-opus-4.8')).toBe(false)
    expect(isModelDowngrade('global.anthropic.claude-opus-4-8', 'claude-opus-4-8')).toBe(false)
  })

  it('still flags a genuinely different model under an unknown prefix (#5394)', () => {
    // The inconclusive guard requires the WHOLE tail to match at a token
    // boundary — a different bare model under an unknown prefix is not a
    // suffix match and must keep flagging.
    expect(isModelDowngrade('claude-opus-4.8', 'apac.anthropic.claude-opus-4-7-v1:0')).toBe(true)
  })

  it('still flags when BOTH sides carry version/date tails that differ (#5394)', () => {
    // Dated snapshot ids are first-class pins (model_registry carries two
    // -YYYYMMDD snapshots of one base): a tail is folded only to MEET a
    // tail-less side, so two PRESENT tails must agree — different snapshots
    // or revisions of the same base are different models and must flag.
    expect(isModelDowngrade('claude-3-5-sonnet-20241022', 'claude-3-5-sonnet-20240620')).toBe(true)
    expect(
      isModelDowngrade(
        'anthropic.claude-3-5-sonnet-20241022-v2:0',
        'anthropic.claude-3-5-sonnet-20240620-v1:0',
      ),
    ).toBe(true)
    // Matching tails on both sides are an honored pin, not a downgrade.
    expect(
      isModelDowngrade('us.anthropic.claude-opus-4-8-v1:0', 'anthropic.claude-opus-4-8-v1:0'),
    ).toBe(false)
  })

  it('does not flag a pin served as a bare family alias its own registry row lists', () => {
    // The claude backend sends a pin as the version-less alias its adapter
    // advertises when the pin's registry row lists that alias, so
    // `claude-opus-5-5` goes out as `opus`. The alias index files `opus` and
    // `sonnet` under the first row that lists them (Opus 4.8, Sonnet 4.6), so
    // the canonical keys differ, yet the run got the model it asked for.
    expect(isModelDowngrade('claude-opus-5-5', 'opus')).toBe(false)
    expect(isModelDowngrade('global.anthropic.claude-opus-5-5[1m]', 'opus')).toBe(false)
    expect(isModelDowngrade('claude-sonnet-5-5', 'sonnet')).toBe(false)
    expect(isModelDowngrade('global.anthropic.claude-sonnet-5-5[1m]', 'Sonnet')).toBe(false)
    // The rule is symmetric: a bare pin served the versioned id of a row that
    // lists the alias is honored too.
    expect(isModelDowngrade('opus', 'global.anthropic.claude-opus-5-5[1m]')).toBe(false)
    expect(isModelDowngrade('sonnet', 'claude-sonnet-5.5')).toBe(false)
  })

  it('still flags a pin served another version or another family', () => {
    // Only a version-less alias counts, and only on a row that lists it: a
    // served versioned id of an older row is a real downgrade, and a bare alias
    // the pin's row does not list names another model.
    expect(isModelDowngrade('claude-opus-5-5', 'claude-opus-4.8')).toBe(true)
    expect(isModelDowngrade('claude-opus-5-5', 'global.anthropic.claude-opus-4-8[1m]')).toBe(true)
    expect(isModelDowngrade('claude-opus-5-5', 'sonnet')).toBe(true)
    expect(isModelDowngrade('claude-opus-4.7', 'opus')).toBe(true)
    expect(isModelDowngrade('opus', 'claude-sonnet-5-5')).toBe(true)
  })
})

describe('isModelDowngrade: a window-qualified family pick is versionless (PR #24463 round 4)', () => {
  it('gives a window-suffixed family pin served the claude backend\'s current version no note', () => {
    // `opus[1m]` names the opus family as surely as bare `opus`: a session that
    // lists it and is served the backend's current Opus must not amber.
    expect(isModelDowngrade('opus[1m]', 'claude-opus-5-5[1m]', '', 'claude')).toBe(false)
    expect(isModelDowngrade('sonnet[1m]', 'claude-sonnet-5-5[1m]', '', 'claude')).toBe(false)
  })

  it('treats a window-suffixed pick as the bare family it names', () => {
    expect(isModelDowngrade('opus[1m]', 'claude-opus-5-5[1m]', 'opus[1m]', 'claude')).toBe(false)
  })

  it('still flags a window-qualified family pin served another family', () => {
    expect(isModelDowngrade('opus[1m]', 'claude-sonnet-5-5[1m]', '', 'claude')).toBe(true)
  })
})

describe('downgrade is visible, not hover-only (UX review on #3582)', () => {
  const store = () => createTestStore({ chat: {} as unknown as ChatState })
  const meta = (req: string, res: string) => ({
    subagentCompletion: {
      kind: 'single', agentId: '53e3e5eb', agentName: 'kirocrew', outcome: 'ok',
      task: 'review', note: '', requestedModel: req, resolvedModel: res,
    },
  })

  it('renders a persistent requested-vs-served banner (role=status) on a real downgrade', () => {
    renderWithProviders(
      <SubagentCompletionCard message={msg(SINGLE, { meta: meta('claude-opus-4.8', 'claude-opus-4.7') })} />,
      { store: store() },
    )
    const banner = screen.getByTestId('subagent-completion-downgrade')
    expect(banner.getAttribute('role')).toBe('status')
    expect(banner.textContent).toContain('claude-opus-4.8')
    expect(banner.textContent).toContain('claude-opus-4.7')
  })

  it('shows NO downgrade banner when the served id is the same registry model', () => {
    // Pin `claude-opus-4.8` and served `global.anthropic.claude-opus-4-8[1m]`
    // both resolve to `opus-4.8-1m` — an honored pin, no warn styling.
    const { container } = renderWithProviders(
      <SubagentCompletionCard message={msg(SINGLE, { meta: meta('claude-opus-4.8', 'global.anthropic.claude-opus-4-8[1m]') })} />,
      { store: store() },
    )
    expect(container.querySelector('[data-testid="subagent-completion-downgrade"]')).toBeNull()
    // The chip still shows the served model, without the warn styling.
    expect(screen.getByTestId('subagent-completion-model').className).not.toContain('text-warn')
  })

  it('shows NO downgrade banner when a pin is served as its bare family alias', () => {
    // `claude-opus-5-5` goes out as the advertised `opus`, which its own
    // registry row lists, so the run got the model it asked for.
    const { container } = renderWithProviders(
      <SubagentCompletionCard message={msg(SINGLE, { meta: meta('claude-opus-5-5', 'opus') })} />,
      { store: store() },
    )
    expect(container.querySelector('[data-testid="subagent-completion-downgrade"]')).toBeNull()
    expect(screen.getByTestId('subagent-completion-model').className).not.toContain('text-warn')
  })
})

/**
 * The tally chips' icons are aria-hidden, so a screen reader heard "8 1" with
 * no meaning. Each chip now carries sr-only words and hides the bare digit, and
 * a batch card's state glyph says its state (a single run's chip already does).
 */
describe('SubagentCompletionCard — tally chips and glyph speak in words', () => {
  const store = () => createTestStore({ chat: {} as unknown as ChatState })

  it('labels each tally chip and hides the bare digit', () => {
    renderWithProviders(<SubagentCompletionCard message={msg(WAVE)} />, { store: store() })
    const ok = screen.getByTestId('chip-ok')
    const failed = screen.getByTestId('chip-failed')
    expect(ok.querySelector('.sr-only')?.textContent).toBe('8 agents succeeded')
    expect(failed.querySelector('.sr-only')?.textContent).toBe('1 agent failed')
    expect(ok.querySelector('span[aria-hidden="true"]')?.textContent).toBe('8')
    expect(failed.querySelector('span[aria-hidden="true"]')?.textContent).toBe('1')
    expect(screen.getByTestId('glyph-state').textContent).toBe('Some failed')
  })

  it('labels the stopped chip', () => {
    const withStop = WAVE.replace('8 ✅ · 1 ❌ · 0 ⏹ of 9 agents', '7 ✅ · 0 ❌ · 2 ⏹ of 9 agents')
    renderWithProviders(<SubagentCompletionCard message={msg(withStop)} />, { store: store() })
    expect(screen.getByTestId('chip-stopped').querySelector('.sr-only')?.textContent).toBe('2 agents stopped')
  })

  it('shows a batch where every run was stopped as stopped, not completed', () => {
    const allStopped = WAVE.replace('8 ✅ · 1 ❌ · 0 ⏹ of 9 agents', '0 ✅ · 0 ❌ · 9 ⏹ of 9 agents')
    renderWithProviders(<SubagentCompletionCard message={msg(allStopped)} />, { store: store() })
    expect(screen.getByTestId('glyph-stopped')).toBeTruthy()
    expect(screen.getByTestId('glyph-state').textContent).toBe('Stopped')
    expect(screen.getByText('9 of 9 results delivered')).toBeTruthy()
    expect(screen.getByTestId('chip-stopped').querySelector('.sr-only')?.textContent).toBe('9 agents stopped')
    expect(screen.queryByText(/finished/)).toBeNull()
  })

  it('says a run whose start the person rejected was rejected, not stopped', () => {
    const content = SINGLE.replace('completed ✅', 'stopped: the person rejected its start')
    const meta = { subagentCompletion: { kind: 'single', agentId: '53e3e5eb', outcome: 'stopped', startRejected: true } }
    renderWithProviders(<SubagentCompletionCard message={{ ...msg(content), meta }} />, { store: store() })
    expect(screen.getByText('Rejected')).toBeTruthy()
    expect(screen.getByTestId('glyph-rejected')).toBeTruthy()
    expect(screen.queryByText('Stopped')).toBeNull()
  })

  it.each([
    ['all rejected', 2, 0, 'Rejected', 'Rejected', null],
    ['one rejected and one stopped', 1, 0, '2 agents', 'Stopped', '1 agent stopped'],
    ['one rejected and one finished', 1, 1, '1 of 2 agents ran', 'Completed', null],
  ])('tells rejected starts from stopped runs in a batch: %s', (_name, startRejected, ok, heading, state, stoppedChip) => {
    const meta = { subagentCompletion: { kind: 'batch', final: true, chunk: 1, chunks: 1, ok, failed: 0, stopped: 2 - ok, startRejected, total: 2 } }
    renderWithProviders(<SubagentCompletionCard message={{ ...msg(WAVE), meta }} />, { store: store() })
    expect(screen.getAllByText(heading).length).toBeGreaterThan(0)
    expect(screen.queryByText(/never started|finished/)).toBeNull()
    expect(screen.getByTestId('glyph-state').textContent).toBe(state)
    expect(screen.getByTestId('chip-rejected').textContent).toBe(` ${startRejected} Rejected`)
    expect(screen.queryByTestId('chip-stopped')?.querySelector('.sr-only')?.textContent ?? null).toBe(stoppedChip)
  })

  it('says a mid-wave chunk is partly delivered', () => {
    renderWithProviders(<SubagentCompletionCard message={msg(CHUNK)} />, { store: store() })
    expect(screen.getByTestId('glyph-state').textContent).toBe('Partly delivered')
  })

  it('adds no glyph words to a single run, whose chip already names the outcome', () => {
    renderWithProviders(<SubagentCompletionCard message={msg()} />, { store: store() })
    expect(screen.queryByTestId('glyph-state')).toBeNull()
    expect(screen.getByText('Completed')).toBeTruthy()
  })

  it('counts a member that ended without a final reply apart from the succeeded', () => {
    const wave = [
      '[Subagent batch completion event]',
      'Batch results 1/1 — wave finished: 2 completed · 0 failed · 0 stopped of 2 agents. 1 of the completed runs ended without a final reply: their results may be incomplete. All results delivered.',
      '',
      '— `a1` completed (partial: ended without a closing reply after tool calls) · task one',
      '— `a2` completed · task two',
    ].join('\n')
    const meta = {
      subagentCompletion: { kind: 'batch', final: true, chunk: 1, chunks: 1, ok: 1, partial: 1, failed: 0, stopped: 0, total: 2 },
    }
    renderWithProviders(<SubagentCompletionCard message={msg(wave, { meta })} />, { store: store() })
    expect(screen.getByTestId('chip-ok').querySelector('.sr-only')?.textContent).toBe('1 agent succeeded')
    expect(screen.getByTestId('chip-no-final-reply').querySelector('.sr-only')?.textContent).toBe(
      '1 agent ended without a final reply',
    )
    expect(screen.getByTestId('glyph-state').textContent).toBe('Some ended without a final reply')
  })

  it('does not call a lone run that ended without a final reply Completed', () => {
    const meta = {
      subagentCompletion: { kind: 'single', agentId: '53e3e5eb', outcome: 'ok', partial: true, task: 'catalog work', note: '' },
    }
    renderWithProviders(<SubagentCompletionCard message={msg(SINGLE, { meta })} />, { store: store() })
    expect(screen.getByText('No final reply')).toBeTruthy()
    expect(screen.queryByText('Completed')).toBeNull()
  })
})

describe('downgrade on the Claude backend with no picked id (backend rule)', () => {
  const store = () => createTestStore({ chat: {} as unknown as ChatState })

  it('is no downgrade for a bare pin on Claude when no picked id is known', () => {
    expect(isModelDowngrade('opus', 'claude-opus-5.6', '', 'claude')).toBe(false)
    expect(isModelDowngrade('opus', 'global.anthropic.claude-opus-5-6[1m]', '', 'claude')).toBe(false)
  })

  it('reads the family from a revision-dated or namespace-prefixed Claude id', () => {
    // Adversarial review A2: these are real Claude ids Python's `_served_family`
    // matches, so the card must agree with the Python verdict on every row.
    expect(isModelDowngrade('opus', 'claude-3-opus-20240229', '', 'claude')).toBe(false)
    expect(isModelDowngrade('sonnet', 'claude-3-7-sonnet-20250219', '', 'claude')).toBe(false)
    expect(isModelDowngrade('sonnet', 'claude-3-5-haiku-20241022', '', 'claude')).toBe(true)
    expect(isModelDowngrade('sonnet', 'anthropic/claude-haiku-4.5', '', 'claude')).toBe(true)
    expect(isModelDowngrade('opus', 'au.anthropic.claude-sonnet-5-5', '', 'claude')).toBe(true)
  })

  it('keeps opaque ids silent and a known non-Claude id loud on Claude', () => {
    // An opaque id with a family token inside names no known model — no note
    // for either pin; a registered non-Claude id keeps the registry verdict.
    expect(isModelDowngrade('opus', 'acme-opus-x', '', 'claude')).toBe(false)
    expect(isModelDowngrade('sonnet', 'my-haiku-proxy', '', 'claude')).toBe(false)
    expect(isModelDowngrade('opus', 'amazon-ergo-1.0', '', 'claude')).toBe(true)
    expect(isModelDowngrade('opus', 'claude-opus-5-5', '', 'claude')).toBe(false)
    expect(isModelDowngrade('opus', 'global.anthropic.claude-opus-5-6[1m]', '', 'claude')).toBe(false)
  })

  it('agrees with Python on the family-shape table for a bare opus pin', () => {
    // Adversarial review A8: one routing prefix + vendor before `claude-`, else
    // the id is opaque — every row must match Python's verdict exactly.
    expect(isModelDowngrade('opus', 'my-proxy/opus', '', 'claude')).toBe(false)
    expect(isModelDowngrade('opus', 'acme.opus', '', 'claude')).toBe(false)
    expect(isModelDowngrade('opus', 'vendor/sonnet-4', '', 'claude')).toBe(false)
    expect(isModelDowngrade('opus', 'us-east.claude-opus-4', '', 'claude')).toBe(false)
    expect(isModelDowngrade('opus', 'foo.bar.claude-opus-4', '', 'claude')).toBe(false)
    expect(isModelDowngrade('opus', 'x/opus', '', 'claude')).toBe(false)
    expect(isModelDowngrade('opus', '1.opus', '', 'claude')).toBe(false)
    expect(isModelDowngrade('opus', 'claude-1-2-3-opus', '', 'claude')).toBe(false)
    expect(isModelDowngrade('opus', 'openrouter/anthropic/claude-sonnet-4.5', '', 'claude')).toBe(false)
    expect(isModelDowngrade('opus', 'anthropic/claude-sonnet-4.5', '', 'claude')).toBe(true)
    expect(isModelDowngrade('opus', 'global.anthropic.claude-haiku-4-5', '', 'claude')).toBe(true)
    expect(isModelDowngrade('opus', 'bedrock/claude-3-5-haiku-20241022', '', 'claude')).toBe(true)
  })

  it('judges a bare pick by the family the served id names, not the bare alias', () => {
    expect(isModelDowngrade('opus', 'claude-opus-5.6', 'opus', 'claude')).toBe(false)
    // The Sonnet registry row lists claude-haiku-4.5, but the served id itself
    // names Haiku — a different family, so the note shows.
    expect(isModelDowngrade('sonnet', 'claude-haiku-4.5', 'sonnet', 'claude')).toBe(true)
  })

  it('compares a versioned pin on Claude with no picked id', () => {
    expect(isModelDowngrade('claude-opus-5-5', 'global.anthropic.claude-opus-5-6[1m]', '', 'claude')).toBe(true)
    expect(isModelDowngrade('claude-opus-5-5', 'claude-opus-5.5', '', 'claude')).toBe(false)
    expect(isModelDowngrade('deepseek-3.2', 'claude-opus-5.5', '', 'claude')).toBe(true)
  })

  it('still compares a specific picked id on Claude', () => {
    expect(
      isModelDowngrade('opus', 'global.anthropic.claude-opus-4-8[1m]', 'global.anthropic.claude-opus-5-5[1m]', 'claude'),
    ).toBe(true)
    expect(
      isModelDowngrade('opus', 'global.anthropic.claude-opus-5-5[1m]', 'global.anthropic.claude-opus-5-5[1m]', 'claude'),
    ).toBe(false)
  })

  it('keeps the registry answer on Kiro (empty backend) with no picked id', () => {
    expect(isModelDowngrade('opus', 'claude-opus-5.6', '', '')).toBe(true)
    expect(isModelDowngrade('opus', 'claude-opus-5.6')).toBe(true)
  })

  it('shows no downgrade chip for an old Claude record with no picked id', () => {
    const meta = {
      subagentCompletion: {
        kind: 'single', agentId: '53e3e5eb', agentName: 'kirocrew', outcome: 'ok',
        task: 'review', note: '', requestedModel: 'opus', resolvedModel: 'claude-opus-5.6',
        backend: 'claude',
      },
    }
    const { container } = renderWithProviders(
      <SubagentCompletionCard message={msg(SINGLE, { meta })} />,
      { store: store() },
    )
    expect(screen.getByTestId('subagent-completion-model').className).not.toContain('text-warn')
    expect(container.querySelector('[data-testid="subagent-completion-downgrade"]')).toBeNull()
  })

  it('still warns on an old Kiro record with no picked id', () => {
    const meta = {
      subagentCompletion: {
        kind: 'single', agentId: '53e3e5eb', agentName: 'kirocrew', outcome: 'ok',
        task: 'review', note: '', requestedModel: 'opus', resolvedModel: 'claude-opus-5.6',
      },
    }
    renderWithProviders(<SubagentCompletionCard message={msg(SINGLE, { meta })} />, { store: store() })
    expect(screen.getByTestId('subagent-completion-model').className).toContain('text-warn')
    expect(screen.getByTestId('subagent-completion-downgrade')).toBeTruthy()
  })

  it('warns on a Claude record whose served id names another family', () => {
    // Sonnet pinned, Haiku 4.5 served, no picked id: the served id's family
    // decides, so the card agrees with the live row (decision 2026-12-02).
    const meta = {
      subagentCompletion: {
        kind: 'single', agentId: '53e3e5eb', agentName: 'kirocrew', outcome: 'ok',
        task: 'review', note: '', requestedModel: 'sonnet', resolvedModel: 'claude-haiku-4.5',
        backend: 'claude',
      },
    }
    renderWithProviders(<SubagentCompletionCard message={msg(SINGLE, { meta })} />, { store: store() })
    expect(screen.getByTestId('subagent-completion-model').className).toContain('text-warn')
    expect(screen.getByTestId('subagent-completion-downgrade')).toBeTruthy()
  })

  it('threads the backend from the completion meta onto the parsed completion', () => {
    const p = parseSubagentCompletion(SINGLE, {
      subagentCompletion: { kind: 'single', agentId: '53e3e5eb', outcome: 'ok', backend: 'claude' },
    })!
    expect(p.kind).toBe('single')
    if (p.kind !== 'single') return
    expect(p.backend).toBe('claude')
  })

  it('leaves the backend empty on a Kiro record', () => {
    const p = parseSubagentCompletion(SINGLE, {
      subagentCompletion: { kind: 'single', agentId: '53e3e5eb', outcome: 'ok' },
    })!
    expect(p.kind).toBe('single')
    if (p.kind !== 'single') return
    expect(p.backend ?? '').toBe('')
  })
})

describe('downgrade compares the picked model, not the alias (picked-model rule)', () => {
  it('is no downgrade when a run served the id it picked for `opus`', () => {
    expect(
      isModelDowngrade(
        'opus',
        'global.anthropic.claude-opus-5-6[1m]',
        'global.anthropic.claude-opus-5-6[1m]',
      ),
    ).toBe(false)
  })

  it('flags a run served a different version than the id it picked', () => {
    expect(
      isModelDowngrade(
        'opus',
        'global.anthropic.claude-opus-4-8[1m]',
        'global.anthropic.claude-opus-5-5[1m]',
      ),
    ).toBe(true)
  })

  it('flags a sonnet pin served Haiku', () => {
    expect(
      isModelDowngrade('sonnet', 'claude-haiku-4.5', 'global.anthropic.claude-sonnet-4-6[1m]'),
    ).toBe(true)
  })

  it('with no picked id, keeps the registry answer for a bare pin', () => {
    expect(isModelDowngrade('opus', 'claude-opus-4.7', '')).toBe(true)
  })

  it('threads the picked id from the completion meta onto the parsed completion', () => {
    const p = parseSubagentCompletion(SINGLE, {
      subagentCompletion: {
        kind: 'single',
        agentId: '53e3e5eb',
        outcome: 'ok',
        requestedModel: 'opus',
        pickedModel: 'global.anthropic.claude-opus-5-6[1m]',
        resolvedModel: 'global.anthropic.claude-opus-5-6[1m]',
      },
    })!
    expect(p.kind).toBe('single')
    if (p.kind !== 'single') return
    expect(p.pickedModel).toBe('global.anthropic.claude-opus-5-6[1m]')
  })
})

describe('isModelDowngrade picked id scope (fix/bare-opus-sonnet-alias-5-5 review)', () => {
  it('compares a versioned pin when the picked id is a bare alias', () => {
    expect(isModelDowngrade('claude-opus-4.8', 'claude-opus-5.5', 'opus', 'claude')).toBe(true)
  })

  it('compares a versioned pin with no picked id on claude', () => {
    expect(isModelDowngrade('claude-opus-4.8', 'claude-opus-5.5', '', 'claude')).toBe(true)
  })

  it('keeps a bare opus served an unregistered version amber when the backend is unknown', () => {
    expect(isModelDowngrade('opus', 'claude-opus-5-6', '', '')).toBe(true)
  })
})

describe('isModelDowngrade — the Claude bare-pin table (the served family decides)', () => {
  // The family is read from the served id itself, never from a registry row's
  // alias list (the Sonnet row lists claude-haiku-4.5). An unknown pick hides
  // only the version, never the family.
  const ROWS: [string, string, string, string, boolean][] = [
    // Claude | opus | none or opus | any Opus id (4.8, 5.5, 5.6, dated, routed) or bare opus | no
    ['claude', 'opus', '', 'claude-opus-4.8', false],
    ['claude', 'opus', '', 'claude-opus-5.5', false],
    ['claude', 'opus', '', 'claude-opus-5.6', false],
    ['claude', 'opus', '', 'claude-opus-4-8-20251101', false],
    ['claude', 'opus', '', 'global.anthropic.claude-opus-5-5[1m]', false],
    ['claude', 'opus', '', 'opus', false],
    ['claude', 'opus', 'opus', 'claude-opus-5.6', false],
    ['claude', 'opus', 'opus', 'opus', false],
    // Claude | opus | none or opus | a Sonnet or Haiku id, or bare sonnet/haiku | yes
    ['claude', 'opus', '', 'claude-sonnet-5-5', true],
    ['claude', 'opus', '', 'global.anthropic.claude-sonnet-5-5[1m]', true],
    ['claude', 'opus', '', 'claude-haiku-4.5', true],
    ['claude', 'opus', '', 'global.anthropic.claude-haiku-5-5[1m]', true],
    ['claude', 'opus', '', 'sonnet', true],
    ['claude', 'opus', '', 'haiku', true],
    ['claude', 'opus', 'opus', 'sonnet', true],
    // Claude | sonnet | none or sonnet | claude-haiku-4.5 | yes
    ['claude', 'sonnet', '', 'claude-haiku-4.5', true],
    ['claude', 'sonnet', 'sonnet', 'claude-haiku-4.5', true],
    // ... and a sonnet pin served a Sonnet stays silent
    ['claude', 'sonnet', '', 'claude-sonnet-5.5', false],
    // Claude | opus | none or opus | an opaque id naming no known model | no
    ['claude', 'opus', '', 'acme-internal-llm', false],
    ['claude', 'opus', 'opus', 'acme-internal-llm', false],
    // Claude | opus | none or opus | a known model that is not a Claude one | yes
    ['claude', 'opus', '', 'amazon-ergo-1.0', true],
    ['claude', 'opus', 'opus', 'amazon-ergo-1.0', true],
    // Claude | opus | 5.5 | 5.5 no, 4.8 yes, any Sonnet yes
    ['claude', 'opus', 'claude-opus-5.5', 'claude-opus-5.5', false],
    ['claude', 'opus', 'claude-opus-5.5', 'claude-opus-4.8', true],
    ['claude', 'opus', 'claude-opus-5.5', 'claude-sonnet-5-5', true],
    // Claude | opus | 5.6 | 5.6 no
    ['claude', 'opus', 'claude-opus-5.6', 'claude-opus-5.6', false],
    // Kiro | opus | none | 4.8 no, 4.7 yes, Sonnet yes (as main)
    ['kiro', 'opus', '', 'claude-opus-4.8', false],
    ['kiro', 'opus', '', 'claude-opus-4.7', true],
    ['kiro', 'opus', '', 'claude-sonnet-5-5', true],
    // any | versioned pin | anything | compared as asked (as main)
    ['claude', 'claude-opus-5-5', 'opus', 'claude-opus-5-6', true],
    ['', 'claude-opus-5-5', '', 'claude-opus-5-5', false],
    ['', 'claude-opus-5-5', '', 'claude-opus-5-6', true],
    // no harness recorded | bare | none | as main
    ['', 'opus', '', 'claude-haiku-4.5', true],
    ['', 'opus', '', 'claude-opus-4.8', false],
    ['', 'sonnet', '', 'claude-sonnet-5.5', false],
  ]
  it.each(ROWS)('%s pin %s, pick "%s", served %s', (backend, asked, picked, served, note) => {
    expect(isModelDowngrade(asked, served, picked, backend)).toBe(note)
  })
})
