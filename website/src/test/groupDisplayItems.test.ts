/**
 * `groupDisplayItems` + `applyRunningState` — the transcript grouping pass, split
 * out of ChatPage so the `slotRunning` flag stops re-running an O(N) pass.
 *
 * Grouping decides what the user actually SEES, so these tests pin the semantics
 * of the split rather than its performance: the same messages must produce the
 * same items, and the running flag must land on exactly one element.
 */
import { describe, it, expect } from 'vitest'
import {
  applyRunningState,
  groupDisplayItems,
  isDroppedResourceSteerRow,
  isHiddenSupersededSteer,
  supersededSuccessorIdx,
} from '../pages/chat/groupDisplayItems'
import type { ChatMessage } from '../types'
import type { DisplayItem } from '../pages/chat/types'

const msg = (role: string, content = ''): ChatMessage =>
  ({ role, content, cls: '' } as ChatMessage)

/** A turn that collapses: it holds a tool call (any length wraps, #23017). */
const workingTurn = () => [msg('assistant', 'a'), msg('tool', 't'), msg('assistant', 'b')]

/** A sub-agent completion event SubagentCompletionCard can parse. */
const COMPLETION = [
  '[Subagent completion event]',
  'Agent `53e3e5eb` (kirocrew) completed ✅',
  'Task: map the picker',
  '',
  'done',
].join('\n')

/** The synthesis injection `_run_pending_synthesis` appends before the turn that
 *  folds every sub-agent result into one answer. */
const synthesisRow = (): ChatMessage =>
  ({ role: 'inject', content: '[SYSTEM] Sub-agent synthesis: …', cls: '',
     meta: { injectKind: 'synthesis' } } as unknown as ChatMessage)

/** A workflow result another writer appends into the window while a turn runs:
 *  an assistant row the runner never records as its reply. */
const envelope = (): ChatMessage =>
  ({ role: 'assistant', content: 'ENVELOPE: workflow result', cls: '',
     meta: { kind: 'workflow_result' } } as unknown as ChatMessage)

const isTurn = (d: DisplayItem): d is { kind: 'turn'; items: never[]; complete: boolean; interim?: boolean } =>
  d.kind === 'turn'

describe('groupDisplayItems', () => {
  it('drops permission messages and unparseable subagent injections from the transcript', () => {
    const { turns } = groupDisplayItems([
      msg('user', 'u'), msg('permission', 'p'), msg('subagent', 's'), msg('assistant', 'a'),
    ])
    const singles = turns.filter(t => t.kind === 'single')
    expect(singles.map(t => (t as { msg: ChatMessage }).msg.role)).toEqual(['user', 'assistant'])
  })

  it('keeps a subagent completion the card can render, and opens a turn on it', () => {
    // The event IS the next turn's input, so the agent's reply must group BELOW
    // the card rather than beside it.
    const completion = msg('subagent', COMPLETION)
    const { turns } = groupDisplayItems([
      msg('user', 'u'), ...workingTurn(), completion, ...workingTurn(),
    ])
    const singles = turns.filter(t => t.kind === 'single') as { msg: ChatMessage }[]
    expect(singles.map(t => t.msg.role)).toEqual(['user', 'subagent'])
    // Two collapsible turns: one under the user message, one under the card.
    expect(turns.filter(isTurn)).toHaveLength(2)
  })

  it('folds the fan-out region into one interim turn when a synthesis row follows', () => {
    // The synthesis injection is the proof that everything since the user's
    // prompt was interim: the per-completion summaries it is about to restate.
    const completion = { ...msg('subagent', COMPLETION), meta: { subagentCompletion: {} } }
    const { turns } = groupDisplayItems([
      msg('user', 'u'),
      msg('assistant', 'spawned'),
      completion as ChatMessage,
      msg('assistant', 'per-completion summary'),
      synthesisRow(),
      msg('assistant', 'the synthesis answer'),
    ])
    // user row, the folded interim turn, then the synthesis turn.
    const interim = turns.filter(t => isTurn(t) && t.interim)
    expect(interim).toHaveLength(1)
    // The completion card and both interim messages are INSIDE the fold — a
    // short reply is normally spread loose, so flattening is what makes this work.
    const folded = (interim[0] as { items: { msg: ChatMessage }[] }).items.map(i => i.msg.content)
    expect(folded).toContain('spawned')
    expect(folded).toContain('per-completion summary')
    expect(folded).toContain(COMPLETION)
    // Nothing is dropped: the synthesis answer stays outside the fold.
    const loose = turns
      .filter(t => t.kind === 'single')
      .map(t => (t as { msg: ChatMessage }).msg.content)
    expect(loose).toContain('the synthesis answer')
    expect(loose).not.toContain('per-completion summary')
  })

  it('leaves the fan-out unfolded when no synthesis row follows', () => {
    // A single-agent spawn, or a blocking spawn_sub_agents, never emits one —
    // that must read exactly as it does today.
    const completion = msg('subagent', COMPLETION)
    const { turns } = groupDisplayItems([
      msg('user', 'u'),
      completion,
      msg('assistant', 'keep this'),
    ])
    expect(turns.filter(t => isTurn(t) && t.interim)).toHaveLength(0)
    const assistants = turns
      .filter(t => t.kind === 'single' && (t as { msg: ChatMessage }).msg.role === 'assistant')
      .map(t => (t as { msg: ChatMessage }).msg.content)
    expect(assistants).toContain('keep this')
  })

  it('starts a fresh interim region at the next user message', () => {
    // A later synthesis must not reach back past the user's own prompt and fold
    // an answer they already read.
    const { turns } = groupDisplayItems([
      msg('user', 'first'), msg('assistant', 'answer to first'),
      msg('user', 'second'), msg('assistant', 'spawning'),
      synthesisRow(), msg('assistant', 'synthesis'),
    ])
    const interim = turns.filter(t => isTurn(t) && t.interim) as { items: { msg: ChatMessage }[] }[]
    expect(interim).toHaveLength(1)
    const folded = interim[0].items.map(i => i.msg.content)
    expect(folded).toEqual(['spawning'])
  })

  it('folds a real fan-out transcript down to the prompt, one toggle, and the answer', () => {
    // The row sequence of an actual session (dashboard_chat-275): the user asks,
    // the agent spawns three agents, replies to completions twice as they land —
    // and NO `subagent` row exists, because a completion delivered while the
    // slot is idle is injected straight into a turn without one. That is why the
    // fold anchors on the synthesis row, which is always written.
    const { turns } = groupDisplayItems([
      msg('user', 'detect the root cause then raise the suggestion'),
      msg('assistant', 'Delegating three independent investigations.'),
      msg('tool', '🔧 Running: @kirocrew-core/spawn_run'),
      msg('assistant', 'Spawned 3 agents — waiting for results.'),
      msg('tool', '🔧 Reading result.txt:1'),
      msg('assistant', 'Root cause identified — investigation B is still running.'),
      msg('tool', '🔧 Reading result.txt:1'),
      msg('assistant', 'All three in. The three investigations agree…'),
      synthesisRow(),
      msg('assistant', '# Renderer crash: root cause and what to do'),
    ])
    const interim = turns.filter(t => isTurn(t) && t.interim) as { items: { msg: ChatMessage }[] }[]
    expect(interim).toHaveLength(1)
    // Both per-completion summaries are behind the one fold.
    const folded = interim[0].items.map(i => i.msg.content)
    expect(folded).toContain('Root cause identified — investigation B is still running.')
    expect(folded).toContain('All three in. The three investigations agree…')
    // What is left at top level: the prompt, the fold, then the synthesis row
    // and its answer (a two-item batch is spread loose, so they render plainly).
    const loose = turns.filter(t => t.kind === 'single') as { msg: ChatMessage }[]
    expect(loose.map(t => t.msg.role)).toEqual(['user', 'inject', 'assistant'])
    expect(loose.map(t => t.msg.content))
      .toContain('# Renderer crash: root cause and what to do')
  })

  it.each(['cron', 'user_replay', 'mcp_app', 'resource', 'webhook'])(
    'leaves the region unfolded when an unrelated %s turn landed inside it',
    kind => {
      // The slot's queue is shared: a cron notification can drain while a wave is
      // still landing. Synthesis does not restate a cron reply, so folding it
      // would hide content behind a toggle that promises a repeat below.
      const inject = (kind: string): ChatMessage =>
        ({ role: 'inject', content: `[${kind}]`, cls: '', meta: { injectKind: kind } } as unknown as ChatMessage)
      const { turns } = groupDisplayItems([
        msg('user', 'u'),
        msg('assistant', 'spawned'),
        inject(kind),
        msg('assistant', 'cron answer'),
        synthesisRow(),
        msg('assistant', 'synthesis'),
      ])
      expect(turns.filter(t => isTurn(t) && t.interim)).toHaveLength(0)
      // Present and not behind a fan-out toggle (it lands in an ordinary turn).
      const allContent = turns.flatMap(t =>
        isTurn(t)
          ? (t as unknown as { items: { msg: ChatMessage }[] }).items.map(i => i.msg.content)
          : [(t as unknown as { msg: ChatMessage }).msg.content])
      expect(allContent).toContain('cron answer')
    },
  )

  it('still folds when the only injection inside the region is a stall recovery', () => {
    // A tool-stall recovery IS a continuation of the work being folded, so it
    // must not disqualify the region the way a cron prompt does.
    const recovery = ({ role: 'inject', content: '[Tool stall — automatic recovery]', cls: '',
                        meta: { injectKind: 'recovery' } } as unknown as ChatMessage)
    const { turns } = groupDisplayItems([
      msg('user', 'u'),
      msg('assistant', 'spawned'),
      recovery,
      msg('assistant', 'resumed and summarised agent 1'),
      synthesisRow(),
      msg('assistant', 'synthesis'),
    ])
    const interim = turns.filter(t => isTurn(t) && t.interim) as { items: { msg: ChatMessage }[] }[]
    expect(interim).toHaveLength(1)
    expect(interim[0].items.map(i => i.msg.content))
      .toContain('resumed and summarised agent 1')
  })

  it('folds a SECOND wave in the same user turn, keeping round one\'s answer out', () => {
    // The reported bug: every wave after the first rendered its per-completion
    // prose in full, right beside a synthesis that restated it. The region a
    // synthesis row opens used to be disqualified wholesale to protect that
    // row's answer; now the answer is split off at its turn boundary (the
    // `turn_stats` meta the runner stamps) and only it stays outside the fold.
    const answer = (content: string): ChatMessage =>
      ({ role: 'assistant', content, cls: '',
         meta: { turn_stats: { elapsed_ms: 1200 } } } as unknown as ChatMessage)
    const { turns } = groupDisplayItems([
      msg('user', 'judge both stacks'),
      msg('assistant', 'spawning wave 1'),
      synthesisRow(),
      answer('ANSWER ONE'),
      msg('assistant', 'spawning wave 2'),
      msg('tool', '🔧 @kirocrew-core/spawn_run'),
      msg('assistant', 'wave 2 per-completion prose'),
      synthesisRow(),
      answer('ANSWER TWO'),
    ])
    const interim = turns.filter(t => isTurn(t) && t.interim) as { items: { msg: ChatMessage }[] }[]
    // One fold per wave.
    expect(interim).toHaveLength(2)
    const folded = interim.flatMap(t => t.items.map(i => i.msg.content))
    expect(folded).toContain('spawning wave 1')
    expect(folded).toContain('wave 2 per-completion prose')
    // Neither synthesis answer is behind a toggle.
    expect(folded).not.toContain('ANSWER ONE')
    expect(folded).not.toContain('ANSWER TWO')
  })

  it('keeps a synthesis answer an error cut short and a recovery resumed out of the next fold', () => {
    // The runner stamps turn stats on every turn end, an error end included, so
    // the cut-short first half of the answer carries them. The recovery inject
    // resumes the SAME turn, so the recovered half is still the answer.
    const answer = (content: string): ChatMessage =>
      ({ role: 'assistant', content, cls: '',
         meta: { turn_stats: { elapsed_ms: 600 } } } as unknown as ChatMessage)
    const recovery = ({ role: 'inject', content: '[continue]', cls: '',
                        meta: { injectKind: 'recovery' } } as unknown as ChatMessage)
    const { turns } = groupDisplayItems([
      msg('user', 'judge both stacks'),
      msg('assistant', 'spawning wave 1'),
      synthesisRow(),
      answer('ANSWER ONE, first half'),
      // A sub-agent completion delivered as an assistant row: an envelope too.
      msg('assistant', COMPLETION),
      msg('error', 'retrying'),
      recovery,
      answer('ANSWER ONE, second half'),
      msg('assistant', 'spawning wave 2'),
      msg('assistant', 'wave 2 per-completion prose'),
      synthesisRow(),
      answer('ANSWER TWO'),
    ])
    const folded = turns
      .filter(t => isTurn(t) && t.interim)
      .flatMap(t => (t as unknown as { items: { msg: ChatMessage }[] }).items.map(i => i.msg.content))
    expect(folded).toContain('wave 2 per-completion prose')
    expect(folded).not.toContain('ANSWER ONE, first half')
    expect(folded).not.toContain('ANSWER ONE, second half')
  })

  it('keeps the error card under a synthesis answer cut short out of the next fold', () => {
    // No recovery follows: the card is the end of the answer it cut short, not
    // interim work of the wave a later completion starts.
    const answer = (content: string): ChatMessage =>
      ({ role: 'assistant', content, cls: '',
         meta: { turn_stats: { elapsed_ms: 600 } } } as unknown as ChatMessage)
    const completion = ({ ...msg('subagent', COMPLETION), meta: { subagentCompletion: {} } } as ChatMessage)
    const { turns } = groupDisplayItems([
      msg('user', 'u'),
      msg('assistant', 'spawning wave 1'),
      synthesisRow(),
      answer('ANSWER ONE, cut'),
      msg('error', 'CARD: the model is at capacity'),
      completion,
      answer('wave 2 per-completion prose'),
      synthesisRow(),
      answer('ANSWER TWO'),
    ])
    const folded = turns
      .filter(t => isTurn(t) && t.interim)
      .flatMap(t => (t as unknown as { items: { msg: ChatMessage }[] }).items.map(i => i.msg.content))
    expect(folded).toContain('wave 2 per-completion prose')
    expect(folded).not.toContain('ANSWER ONE, cut')
    expect(folded).not.toContain('CARD: the model is at capacity')
  })

  it('keeps the tail of a cut-short synthesis turn with its answer', () => {
    // The answer's text was saved at a tool call, then the turn died: its tool
    // row, a failed compaction's notice and the error card all report on the
    // turn that wrote the answer, not on the wave a later completion starts.
    const answer = (content: string): ChatMessage =>
      ({ role: 'assistant', content, cls: '',
         meta: { turn_stats: { elapsed_ms: 600 } } } as unknown as ChatMessage)
    const notice = ({ role: 'assistant', content: 'NOTICE: compaction failed', cls: '',
                      meta: { kind: 'compaction' } } as unknown as ChatMessage)
    const completion = ({ ...msg('subagent', COMPLETION), meta: { subagentCompletion: {} } } as ChatMessage)
    const { turns } = groupDisplayItems([
      msg('user', 'u'),
      msg('assistant', 'spawning wave 1'),
      synthesisRow(),
      answer('ANSWER ONE, cut'),
      msg('tool', 'TOOL: read the plan'),
      envelope(),
      notice,
      msg('error', 'CARD: compaction failed'),
      completion,
      answer('wave 2 per-completion prose'),
      synthesisRow(),
      answer('ANSWER TWO'),
    ])
    const folded = turns
      .filter(t => isTurn(t) && t.interim)
      .flatMap(t => (t as unknown as { items: { msg: ChatMessage }[] }).items.map(i => i.msg.content))
    expect(folded).toContain('wave 2 per-completion prose')
    for (const tail of ['ANSWER ONE, cut', 'TOOL: read the plan', 'ENVELOPE: workflow result', 'NOTICE: compaction failed', 'CARD: compaction failed']) {
      expect(folded).not.toContain(tail)
    }
  })

  it('wraps a reply an error cut short and the rows after it in one turn', () => {
    // The cut reply carries turn stats, which end a loose region in the app
    // promotion pass (transcriptRows); that is safe only because the grouper
    // has already made a turn of the batch once anything follows the cut.
    const cut = ({ role: 'assistant', content: 'CUT', cls: '',
                   meta: { turn_stats: { elapsed_ms: 600 } } } as unknown as ChatMessage)
    const recovery = ({ role: 'inject', content: '[continue]', cls: '',
                        meta: { injectKind: 'recovery' } } as unknown as ChatMessage)
    for (const after of [[msg('error', 'retrying')], [recovery]]) {
      const { turns } = groupDisplayItems([msg('user', 'go'), msg('tool', 'app'), cut, ...after])
      expect(turns.map(t => t.kind)).toEqual(['single', 'turn'])
    }
  })

  it('folds a second wave reached through a queue-drained completion opener', () => {
    // A completion delivered while the slot is busy drains from the queue as a
    // `subagent` row, which opens a turn and flushes the open batch WITHOUT
    // resetting the region. Round one's answer is in that batch, so it has to be
    // settled at this site too: without it the next synthesis reads wave two's
    // own per-completion reply as the answer boundary and re-anchors past the
    // whole wave, leaving it unfolded.
    const answer = (content: string): ChatMessage =>
      ({ role: 'assistant', content, cls: '',
         meta: { turn_stats: { elapsed_ms: 900 } } } as unknown as ChatMessage)
    const completion = ({ ...msg('subagent', COMPLETION), meta: { subagentCompletion: {} } } as ChatMessage)
    const { turns } = groupDisplayItems([
      msg('user', 'u'),
      msg('assistant', 'spawning wave 1'),
      synthesisRow(),
      answer('ANSWER ONE'),
      msg('assistant', 'spawning wave 2'),
      completion,
      answer('wave 2 per-completion prose'),
      synthesisRow(),
      answer('ANSWER TWO'),
    ])
    const interim = turns.filter(t => isTurn(t) && t.interim) as { items: { msg: ChatMessage }[] }[]
    const folded = interim.flatMap(t => t.items.map(i => i.msg.content))
    expect(folded).toContain('wave 2 per-completion prose')
    expect(folded).not.toContain('ANSWER ONE')
    expect(folded).not.toContain('ANSWER TWO')
  })

  it('lets a later wave fold even though a cron reply disqualified an earlier one', () => {
    // `regionHasForeign` is scoped to ONE region. A cron notification that
    // drained during wave 1 must not suppress wave 2's fold as well, or a single
    // unrelated inject silently disables the feature for the rest of the turn.
    const answer = (content: string): ChatMessage =>
      ({ role: 'assistant', content, cls: '',
         meta: { turn_stats: { elapsed_ms: 700 } } } as unknown as ChatMessage)
    const cron = ({ role: 'inject', content: '[cron]', cls: '',
                    meta: { injectKind: 'cron' } } as unknown as ChatMessage)
    const { turns } = groupDisplayItems([
      msg('user', 'u'),
      msg('assistant', 'spawning wave 1'),
      cron,
      msg('assistant', 'cron answer'),
      synthesisRow(),
      answer('ANSWER ONE'),
      msg('assistant', 'wave 2 per-completion prose'),
      synthesisRow(),
      answer('ANSWER TWO'),
    ])
    const folded = turns
      .filter(t => isTurn(t) && t.interim)
      .flatMap(t => (t as unknown as { items: { msg: ChatMessage }[] }).items.map(i => i.msg.content))
    // Wave 1 stays unfolded (the cron reply is in it), wave 2 folds.
    expect(folded).toContain('wave 2 per-completion prose')
    expect(folded).not.toContain('cron answer')
    expect(folded).not.toContain('ANSWER ONE')
  })

  it('keeps a cron reply that landed AFTER a synthesis answer out of the next fold', () => {
    // The foreign flag must be RE-DERIVED when the region is re-anchored, not
    // cleared: the retained batch can still hold the very row the flag was set
    // for. Clearing it here would fold an unrelated prompt's reply behind the
    // fan-out toggle, which promises a repeat below that never comes.
    const answer = (content: string): ChatMessage =>
      ({ role: 'assistant', content, cls: '',
         meta: { turn_stats: { elapsed_ms: 800 } } } as unknown as ChatMessage)
    const cron = ({ role: 'inject', content: '[cron]', cls: '',
                    meta: { injectKind: 'cron' } } as unknown as ChatMessage)
    const { turns } = groupDisplayItems([
      msg('user', 'u'),
      msg('assistant', 'spawning wave 1'),
      synthesisRow(),
      answer('ANSWER ONE'),
      cron,
      msg('assistant', 'cron answer'),
      msg('assistant', 'wave 2 per-completion prose'),
      synthesisRow(),
      answer('ANSWER TWO'),
    ])
    const folded = turns
      .filter(t => isTurn(t) && t.interim)
      .flatMap(t => (t as unknown as { items: { msg: ChatMessage }[] }).items.map(i => i.msg.content))
    expect(folded).not.toContain('cron answer')
    expect(folded).not.toContain('ANSWER ONE')
    expect(folded).not.toContain('ANSWER TWO')
  })

  it('leaves a second wave unfolded when round one\'s answer has no turn boundary', () => {
    // No `turn_stats` anywhere (a turn that errored, an older transcript, or an
    // answer still streaming): the answer cannot be separated, so the region
    // degrades to the pre-fix rendering instead of risking swallowing it.
    const { turns } = groupDisplayItems([
      msg('user', 'u'),
      msg('assistant', 'spawning wave 1'),
      synthesisRow(),
      msg('assistant', 'ANSWER ONE'),
      msg('assistant', 'spawning wave 2'),
      synthesisRow(),
      msg('assistant', 'ANSWER TWO'),
    ])
    const folded = turns
      .filter(t => isTurn(t) && t.interim)
      .flatMap(t => (t as unknown as { items: { msg: ChatMessage }[] }).items.map(i => i.msg.content))
    expect(folded).not.toContain('ANSWER ONE')
    expect(folded).not.toContain('ANSWER TWO')
  })

  it('never folds an emitted synthesis answer behind a later wave toggle', () => {
    // A synthesis turn can itself spawn a wave, so two synthesis rows can land
    // in ONE user turn. Round one's answer is a real answer that round two's
    // synthesis does not restate, so it must not end up behind round two's fold.
    const { turns } = groupDisplayItems([
      msg('user', 'u'),
      msg('assistant', 'spawning wave 1'),
      synthesisRow(),
      msg('assistant', 'ANSWER ONE'),
      msg('assistant', 'spawning wave 2'),
      synthesisRow(),
      msg('assistant', 'ANSWER TWO'),
    ])
    const folded = turns
      .filter(t => isTurn(t) && t.interim)
      .flatMap(t => (t as unknown as { items: { msg: ChatMessage }[] }).items.map(i => i.msg.content))
    expect(folded).not.toContain('ANSWER ONE')
    expect(folded).not.toContain('ANSWER TWO')
    // Wave 1's own interim work is still folded — the guard is scoped to the
    // region a synthesis row opens, not to the whole turn.
    expect(folded).toContain('spawning wave 1')
  })

  it('leaves the region unfolded when an App Kit note landed inside it', () => {
    // A note is appended as `inject` with `meta.noteSession` and NO injectKind
    // (slot_buffers.py / chat_handlers.py), so a kind-only guard misses it. It is
    // deliberate content the synthesis does not restate.
    const note = ({ role: 'inject', content: 'a pinned note', cls: 'reconcile-note',
                    meta: { noteSession: 'chat-1' } } as unknown as ChatMessage)
    const { turns } = groupDisplayItems([
      msg('user', 'u'),
      msg('assistant', 'spawned'),
      note,
      synthesisRow(),
      msg('assistant', 'synthesis'),
    ])
    expect(turns.filter(t => isTurn(t) && t.interim)).toHaveLength(0)
  })

  it('preserves the original message index on singles', () => {
    // idx must be the index into the INPUT array, not into the filtered output —
    // callers map display rows back to messages with it.
    const { turns } = groupDisplayItems([msg('permission'), msg('user', 'u')])
    const single = turns.find(t => t.kind === 'single') as { idx: number }
    expect(single.idx).toBe(1)
  })

  it('opens a new turn on a user message', () => {
    const { turns } = groupDisplayItems([
      msg('user', 'first'), ...workingTurn(), msg('user', 'second'), ...workingTurn(),
    ])
    const users = turns.filter(t => t.kind === 'single' && (t as { msg: ChatMessage }).msg.role === 'user')
    expect(users).toHaveLength(2)
  })

  it('opens a new turn on a nudge, same as a user message', () => {
    const { turns } = groupDisplayItems([
      msg('user', 'u'), ...workingTurn(), msg('nudge', 'keep going'), ...workingTurn(),
    ])
    // Two collapsed turns, one per prompt — the nudge must not be swallowed into
    // the previous turn's step group.
    expect(turns.filter(isTurn)).toHaveLength(2)
  })

  it('marks every NON-trailing turn complete regardless of running state', () => {
    const { turns, trailingTurnIdx } = groupDisplayItems([
      msg('user', 'u1'), ...workingTurn(), msg('user', 'u2'), ...workingTurn(),
    ])
    const allTurns = turns.filter(isTurn)
    expect(allTurns).toHaveLength(2)
    expect(allTurns[0].complete).toBe(true)
    // The last one is the trailing turn, and grouping always emits it complete.
    expect(trailingTurnIdx).toBeGreaterThanOrEqual(0)
    expect(turns[trailingTurnIdx]).toBe(allTurns[1])
  })

  it('reports trailingTurnIdx = -1 when the trailing group does not collapse', () => {
    // A lone answer, no tool call: flushTurn spreads it as a loose item and
    // there is no `complete` flag for the running state to touch.
    const { turns, trailingTurnIdx } = groupDisplayItems([msg('user', 'u'), msg('assistant', 'a')])
    expect(trailingTurnIdx).toBe(-1)
    expect(turns.every(t => !isTurn(t))).toBe(true)
  })

  it('reports trailingTurnIdx = -1 for an empty list', () => {
    expect(groupDisplayItems([])).toEqual({ turns: [], trailingTurnIdx: -1 })
  })

  // #23017: a one-tool turn must wrap like a two-tool turn, so it gets the
  // "1 tool call" fold. The old `items.length > 2` rule spread it loose.
  it('wraps a one-tool turn (tool call + answer) into a turn', () => {
    const { turns, trailingTurnIdx } = groupDisplayItems([
      msg('user', 'what is in README.md'), msg('tool', '🔧 Running: read'), msg('assistant', 'It lists the setup steps.'),
    ])
    const wrapped = turns.filter(isTurn)
    expect(wrapped).toHaveLength(1)
    expect(wrapped[0].items).toHaveLength(2)
    expect(trailingTurnIdx).toBe(turns.indexOf(wrapped[0]))
  })

  it('wraps a lone tool call with no answer into a turn', () => {
    const { turns } = groupDisplayItems([msg('user', 'u'), msg('tool', '🔧 Running: git status')])
    expect(turns.filter(isTurn)).toHaveLength(1)
  })

  it('wraps a one-tool turn that is not the trailing one', () => {
    const { turns } = groupDisplayItems([
      msg('user', 'u1'), msg('tool', '🔧 Running: read'), msg('assistant', 'a'), msg('user', 'u2'),
    ])
    expect(turns.filter(isTurn)).toHaveLength(1)
  })

  it('leaves a lone answer with no tool call loose', () => {
    const { turns } = groupDisplayItems([msg('user', 'u1'), msg('assistant', 'hi'), msg('user', 'u2')])
    expect(turns.filter(isTurn)).toHaveLength(0)
  })

  it('leaves two answers with no tool call loose', () => {
    const { turns } = groupDisplayItems([msg('user', 'u'), msg('assistant', 'a'), msg('assistant', 'b')])
    expect(turns.filter(isTurn)).toHaveLength(0)
  })

  it('does not collapse a turn with no working steps', () => {
    const { turns } = groupDisplayItems([msg('user', 'a'), msg('user', 'b'), msg('user', 'c')])
    expect(turns.filter(isTurn)).toHaveLength(0)
  })

  // #6376: two or more reasoning bursts must be wrapped as a {kind:'turn'} so
  // TurnBlock's mergeTurnThinking can fold them into ONE "Thought process" row.
  // Left as loose singles, each burst renders as its own duplicate row.
  it('wraps a reasoning-only trailing turn into a collapsible turn (no answer/tool yet)', () => {
    // A monitor/nudge cycle that has only emitted reasoning so far: no tool or
    // assistant row, so hasWorkingSteps is false — but the bursts must still be
    // grouped for the dedup, not spread as N loose "Thought process" rows.
    const { turns, trailingTurnIdx } = groupDisplayItems([
      msg('nudge', 'keep going'),
      msg('thinking', 'burst 1'),
      msg('thinking', 'burst 2'),
      msg('thinking', 'burst 3'),
    ])
    const turnObjs = turns.filter(isTurn)
    expect(turnObjs).toHaveLength(1)
    expect(turnObjs[0].items).toHaveLength(3)
    // The reasoning-only turn is the trailing turn, so the running state can
    // land on it.
    expect(trailingTurnIdx).toBeGreaterThanOrEqual(0)
  })

  it('wraps a two-burst reasoning-only batch that the working-steps rule would NOT catch', () => {
    // Two reasoning bursts, no tool/assistant row: hasWorkingSteps is false and
    // there are only 2 items, so the `hasWorkingSteps && length > 2` clause
    // does NOT fire — this batch wraps ONLY on the burst-count rule, so the test
    // fails if that rule is removed or its threshold raised (a real
    // discriminator, unlike a batch that already carries an assistant).
    const { turns } = groupDisplayItems([
      msg('thinking', 'first thought'),
      msg('thinking', 'second thought'),
    ])
    expect(turns.filter(isTurn)).toHaveLength(1)
  })

  it('leaves a SINGLE reasoning burst loose (nothing to dedup)', () => {
    // One burst renders as exactly one row whether loose or wrapped, so it must
    // not synthesize a turn — that would needlessly re-home a lone reasoning row
    // (and regress ChatPage's renderMessage dispatch).
    const { turns } = groupDisplayItems([msg('thinking', 'just one'), msg('assistant', 'answer')])
    expect(turns.filter(isTurn)).toHaveLength(0)
  })

  it('does NOT count empty (placeholder) thinking rows toward the wrap threshold', () => {
    // A bare "Thinking…" placeholder carries no content; two of them (or one
    // content burst + a placeholder) must not synthesize a turn — mirrors
    // mergeTurnThinking, which ignores empty bursts.
    const { turns } = groupDisplayItems([
      msg('user', 'u'), msg('thinking', 'one real'), msg('thinking', ''),
    ])
    expect(turns.filter(isTurn)).toHaveLength(0)
  })
})

describe('applyRunningState', () => {
  const grouped = () => groupDisplayItems([msg('user', 'u'), ...workingTurn()])

  it('returns the grouped array UNCHANGED by identity when not running', () => {
    const g = grouped()
    // Identity matters: a new array here would cascade into the display-index
    // maps and the virtualizer, which is the cost this split exists to avoid.
    expect(applyRunningState(g, false)).toBe(g.turns)
  })

  it('marks the trailing turn incomplete while running', () => {
    const g = grouped()
    const out = applyRunningState(g, true)
    expect(out[g.trailingTurnIdx]).toMatchObject({ kind: 'turn', complete: false })
  })

  it('leaves every other element identity-stable while running', () => {
    const g = groupDisplayItems([msg('user', 'u1'), ...workingTurn(), msg('user', 'u2'), ...workingTurn()])
    const out = applyRunningState(g, true)
    for (let i = 0; i < out.length; i++) {
      if (i === g.trailingTurnIdx) continue
      expect(out[i]).toBe(g.turns[i])
    }
  })

  it('does not mutate the grouped input', () => {
    const g = grouped()
    const trailingBefore = g.turns[g.trailingTurnIdx]
    applyRunningState(g, true)
    expect(g.turns[g.trailingTurnIdx]).toBe(trailingBefore)
    expect((trailingBefore as { complete: boolean }).complete).toBe(true)
  })

  it('is a no-op when running but nothing collapsed', () => {
    const g = groupDisplayItems([msg('user', 'u'), msg('assistant', 'a')])
    expect(applyRunningState(g, true)).toBe(g.turns)
  })

  it('reproduces the pre-split behaviour: trailing complete === !slotRunning', () => {
    // Grouping always emits `complete: true` and this function applies the flag,
    // so the trailing turn's `complete` must equal `!slotRunning` in both
    // directions.
    const g = grouped()
    for (const slotRunning of [true, false]) {
      const out = applyRunningState(g, slotRunning)
      const trailing = out[g.trailingTurnIdx] as { complete: boolean }
      expect(trailing.complete).toBe(!slotRunning)
    }
  })
})

describe('groupDisplayItems — turn-dispatching inject rows', () => {
  const inject = (injectKind: string | undefined, content = `[${injectKind ?? 'note'}]`): ChatMessage =>
    ({ role: 'inject', content, cls: '', meta: injectKind ? { injectKind } : {} } as unknown as ChatMessage)
  /** The rows a display item holds, as their content. */
  const rowsOf = (t: DisplayItem): string[] =>
    isTurn(t)
      ? (t as unknown as { items: { kind: string; msg?: ChatMessage; msgs?: ChatMessage[] }[] }).items
        .flatMap(i => (i.kind === 'group' ? (i.msgs ?? []) : [i.msg as ChatMessage]).map(m => m.content))
      : [(t as unknown as { msg: ChatMessage }).msg.content]

  it('gives each cron delivery its own turn on a session with no typed prompts', () => {
    // A patrol session is driven by cron deliveries alone. Grouped as one turn,
    // every wake after the last typed prompt is a single item the virtualizer
    // mounts whole.
    const wakes = 200
    const messages: ChatMessage[] = [msg('user', 'start the patrol')]
    for (let w = 0; w < wakes; w++) {
      messages.push(inject('cron', `wake ${w}`), msg('tool', `check ${w}`), msg('assistant', `report ${w}`))
    }
    const { turns } = groupDisplayItems(messages)
    const largest = Math.max(...turns.map(t => rowsOf(t).length))
    expect(largest).toBeLessThanOrEqual(2)
    // Each wake's reply sits right below its own delivery, never with another wake's.
    for (let w = 0; w < wakes; w++) {
      const at = turns.findIndex(t => rowsOf(t).includes(`wake ${w}`))
      expect(rowsOf(turns[at])).toEqual([`wake ${w}`])
      expect(rowsOf(turns[at + 1])).toEqual([`check ${w}`, `report ${w}`])
    }
  })

  it.each(['cron', 'mcp_app', 'automation_notice'])('opens a turn at a %s inject', (kind) => {
    const { turns } = groupDisplayItems([
      msg('user', 'u'), ...workingTurn(),
      inject(kind, 'delivery'), msg('tool', 't2'), msg('assistant', 'reply'),
    ])
    const at = turns.findIndex(t => rowsOf(t).includes('delivery'))
    expect(rowsOf(turns[at])).toEqual(['delivery'])
    expect(rowsOf(turns[at - 1])).not.toContain('reply')
    expect(rowsOf(turns[at + 1])).toEqual(['t2', 'reply'])
  })

  it.each([
    ['recovery', 'recovery'],
    ['user_replay', 'user_replay'],
    ['note', undefined],
  ])('keeps a %s inject inside the turn it continues', (_label, kind) => {
    // A recovery or a replayed prompt resumes the turn above it, and a note
    // (no injectKind) dispatches nothing, so none of them starts a turn.
    const { turns } = groupDisplayItems([
      msg('user', 'u'), msg('assistant', 'a'), msg('tool', 't'),
      inject(kind, 'continuation'), msg('tool', 't2'), msg('assistant', 'b'),
    ])
    const holder = turns.find(t => rowsOf(t).includes('continuation'))
    expect(holder && isTurn(holder)).toBe(true)
    expect(rowsOf(holder as DisplayItem)).toEqual(['a', 't', 'continuation', 't2', 'b'])
  })
})

describe('superseded steer rows', () => {
  const steer = (steerState: string): ChatMessage =>
    ({ role: 'user', content: 'midway is updated', cls: '',
       meta: { steer: true, steerState, mid: 'm-1', supersededBy: 'm-2' } } as unknown as ChatMessage)
  const successor = (content: string, meta: Record<string, unknown> = {}): ChatMessage =>
    ({ role: 'user', content, cls: '', meta: { mid: 'm-2', ...meta } } as unknown as ChatMessage)
  const userTexts = (turns: DisplayItem[]): string[] =>
    JSON.stringify(turns).match(/"role":"user","content":"[^"]*"/g) ?? []
  const drawnUserContents = (turns: DisplayItem[]): string[] =>
    turns.flatMap(item =>
      item.kind === 'single' && item.msg.role === 'user' ? [item.msg.content] : [],
    )

  it('does not draw a requeued steer once its own turn has written a row', () => {
    // The steer row, the soft stop that ended the turn, then the queued turn's
    // own row with the same text: the transcript holds both, the reader sees one.
    const { turns } = groupDisplayItems([
      msg('user', 'first'), msg('assistant', 'working'),
      steer('superseded'), msg('stop_event', 'Stopped'),
      msg('user', 'midway is updated'), msg('assistant', 'ok'),
    ])
    expect(userTexts(turns).filter(t => t.includes('midway is updated'))).toHaveLength(1)
  })

  it('keeps a forked superseded steer when unrelated text carries its successor mid', () => {
    const rows = [steer('superseded'), successor('different fork message')]
    const { turns } = groupDisplayItems(rows)

    expect(supersededSuccessorIdx(rows, 0)).toBe(-1)
    expect(drawnUserContents(turns)).toEqual(['midway is updated', 'different fork message'])
  })

  it('does not accept a steer row with matching text and successor mid', () => {
    const rows = [steer('superseded'), successor('midway is updated', { steer: true })]
    const { turns } = groupDisplayItems(rows)

    expect(supersededSuccessorIdx(rows, 0)).toBe(-1)
    expect(drawnUserContents(turns)).toEqual(['midway is updated', 'midway is updated'])
  })

  it('skips a false mid match and finds the real successor later', () => {
    const rows = [
      steer('superseded'),
      successor('different fork message'),
      successor('midway is updated'),
    ]
    const { turns } = groupDisplayItems(rows)

    expect(supersededSuccessorIdx(rows, 0)).toBe(2)
    expect(drawnUserContents(turns)).toEqual(['different fork message', 'midway is updated'])
  })

  it('hides it when the successor already carries its server mid', () => {
    const rows = [
      msg('user', 'first'), steer('superseded'), msg('stop_event', 'Stopped'),
      successor('midway is updated'),
    ]
    const { turns } = groupDisplayItems(rows)

    expect(supersededSuccessorIdx(rows, 1)).toBe(3)
    expect(userTexts(turns).filter(t => t.includes('midway is updated'))).toHaveLength(1)
  })

  it('still draws a superseded steer when its successor is not in the list, as in a fork made above it', () => {
    const { turns } = groupDisplayItems([msg('user', 'first'), steer('superseded'), msg('assistant', 'done')])
    expect(userTexts(turns).filter(t => t.includes('midway is updated'))).toHaveLength(1)
  })

  it('still draws a requeued steer whose turn has not run yet', () => {
    const { turns } = groupDisplayItems([msg('user', 'first'), steer('requeued')])
    expect(userTexts(turns).filter(t => t.includes('midway is updated'))).toHaveLength(1)
  })

  // An automation steer (a work-ledger wake) is a `nudge` row, and the row its
  // own queued turn writes is a `nudge` row too.
  const WAKE = '[work-ledger wake] item=it_1 status=question'
  const nudgeSteer = (steerState: string): ChatMessage =>
    ({ role: 'nudge', content: WAKE, cls: 'msg msg-nudge',
       meta: { steer: true, steerState, mid: 'm-1', supersededBy: 'm-2', nudge: { cycle: 4, loop_id: 'loop-1' } } } as unknown as ChatMessage)
  const nudgeRow = (meta: Record<string, unknown>): ChatMessage =>
    ({ role: 'nudge', content: WAKE, cls: 'msg msg-nudge', meta: { nudge: { cycle: 4, loop_id: 'loop-1' }, ...meta } } as unknown as ChatMessage)
  const drawnContents = (turns: DisplayItem[], role: string): string[] =>
    turns.flatMap(item => (item.kind === 'single' && item.msg.role === role ? [item.msg.content] : []))

  it('does not draw a superseded nudge steer once its own nudge row has landed', () => {
    const rows = [
      msg('user', 'first'), msg('assistant', 'working'),
      nudgeSteer('superseded'), msg('stop_event', 'Stopped'),
      nudgeRow({ mid: 'm-2' }), msg('assistant', 'ok'),
    ]
    const { turns } = groupDisplayItems(rows)

    expect(supersededSuccessorIdx(rows, 2)).toBe(4)
    expect(drawnContents(turns, 'nudge')).toEqual([WAKE])
  })

  it('hides a superseded nudge steer behind a later nudge row with no mid', () => {
    const rows = [nudgeSteer('superseded'), nudgeRow({})]

    expect(supersededSuccessorIdx(rows, 0)).toBe(1)
    expect(drawnContents(groupDisplayItems(rows).turns, 'nudge')).toEqual([WAKE])
  })

  it('keeps a superseded nudge steer when only a user row repeats its text', () => {
    // With the successor mid and without it: a person's row never stands in
    // for an automation steer.
    for (const meta of [{ mid: 'm-2' }, {}]) {
      const rows = [nudgeSteer('superseded'),
        ({ role: 'user', content: WAKE, cls: '', meta } as unknown as ChatMessage)]
      const { turns } = groupDisplayItems(rows)

      expect(supersededSuccessorIdx(rows, 0)).toBe(-1)
      expect(drawnContents(turns, 'nudge')).toEqual([WAKE])
      expect(drawnContents(turns, 'user')).toEqual([WAKE])
    }
  })

  it('keeps a superseded user steer when only a nudge row repeats its text', () => {
    for (const meta of [{ mid: 'm-2' }, {}]) {
      const rows = [steer('superseded'),
        ({ role: 'nudge', content: 'midway is updated', cls: 'msg msg-nudge', meta } as unknown as ChatMessage)]

      expect(supersededSuccessorIdx(rows, 0)).toBe(-1)
      expect(drawnUserContents(groupDisplayItems(rows).turns)).toEqual(['midway is updated'])
    }
  })

  it('does not accept a nudge steer row with matching text and successor mid', () => {
    const rows = [nudgeSteer('superseded'), nudgeRow({ mid: 'm-2', steer: true })]

    expect(supersededSuccessorIdx(rows, 0)).toBe(-1)
    expect(drawnContents(groupDisplayItems(rows).turns, 'nudge')).toEqual([WAKE, WAKE])
  })

  // Resource steer nudge -> inject pairing
  const RESOURCE_WAKE = '[Webhook wake] subscription resource-sub'
  const resourceNudgeSteer = (steerState: string): ChatMessage =>
    ({ role: 'nudge', content: RESOURCE_WAKE, cls: 'msg msg-nudge',
       meta: { steer: true, steerState, mid: 'm-1', supersededBy: 'm-2', nudge: { cycle: 0, loop_id: 'resource:sub-123' } } } as unknown as ChatMessage)
  const resourceInjectRow = (meta: Record<string, unknown>): ChatMessage =>
    ({ role: 'inject', content: RESOURCE_WAKE, cls: 'msg msg-inject', meta: { injectKind: 'resource', ...meta } } as unknown as ChatMessage)

  it('hides a superseded resource nudge steer when its inject successor has the matching mid', () => {
    const rows = [
      msg('user', 'first'), msg('assistant', 'working'),
      resourceNudgeSteer('superseded'), msg('stop_event', 'Stopped'),
      resourceInjectRow({ mid: 'm-2' }), msg('assistant', 'ok'),
    ]

    expect(supersededSuccessorIdx(rows, 2)).toBe(4)
    expect(drawnContents(groupDisplayItems(rows).turns, 'nudge')).toEqual([])
    expect(drawnContents(groupDisplayItems(rows).turns, 'inject')).toHaveLength(1)
  })

  it('hides a superseded resource nudge steer when its inject successor has no mid (live tab)', () => {
    const rows = [resourceNudgeSteer('superseded'), resourceInjectRow({})]

    expect(supersededSuccessorIdx(rows, 0)).toBe(1)
  })

  it('does NOT pair a non-resource nudge steer with an inject row', () => {
    // A regular nudge steer (loop_id does not start with 'resource:') should not
    // be hidden by an inject row, even if everything else matches.
    const regularNudgeSteer: ChatMessage =
      ({ role: 'nudge', content: RESOURCE_WAKE, cls: 'msg msg-nudge',
         meta: { steer: true, steerState: 'superseded', mid: 'm-1', supersededBy: 'm-2', nudge: { cycle: 1, loop_id: 'loop-regular' } } } as unknown as ChatMessage)
    const rows = [regularNudgeSteer, resourceInjectRow({ mid: 'm-2' })]

    expect(supersededSuccessorIdx(rows, 0)).toBe(-1)
  })

  it('does NOT pair a resource nudge steer with a non-resource inject row', () => {
    const nonResourceInject: ChatMessage =
      ({ role: 'inject', content: RESOURCE_WAKE, cls: 'msg msg-inject', meta: { mid: 'm-2', injectKind: 'cron' } } as unknown as ChatMessage)
    const rows = [resourceNudgeSteer('superseded'), nonResourceInject]

    expect(supersededSuccessorIdx(rows, 0)).toBe(-1)
  })

  // A resource steer row the stale-wake sweep retired with no successor
  const droppedResourceSteer: ChatMessage =
    ({ role: 'nudge', content: RESOURCE_WAKE, cls: 'msg msg-nudge',
       meta: { steer: true, steerState: 'superseded', mid: 'm-1', nudge: { cycle: 0, loop_id: 'resource:sub-123' } } } as unknown as ChatMessage)

  it('hides a resource steer row retired with no successor', () => {
    const rows = [msg('user', 'first'), droppedResourceSteer, msg('assistant', 'done')]

    expect(isDroppedResourceSteerRow(droppedResourceSteer)).toBe(true)
    expect(isHiddenSupersededSteer(rows, 1)).toBe(true)
    expect(drawnContents(groupDisplayItems(rows).turns, 'nudge')).toEqual([])
  })

  it('still draws a non-resource steer row retired with no successor', () => {
    const regular: ChatMessage =
      ({ role: 'nudge', content: RESOURCE_WAKE, cls: 'msg msg-nudge',
         meta: { steer: true, steerState: 'superseded', mid: 'm-1', nudge: { cycle: 3, loop_id: 'loop-abc' } } } as unknown as ChatMessage)
    const rows = [msg('user', 'first'), regular]

    expect(isDroppedResourceSteerRow(regular)).toBe(false)
    expect(isHiddenSupersededSteer(rows, 1)).toBe(false)
  })

  // A cancelled requeued wake (`settle_cancelled_requeue` -> retracted), or one a
  // containment drop or Force Stop removed from the queue (row left requeued).
  it.each(['retracted', 'requeued'])('hides a resource steer row left %s', (steerState) => {
    const row: ChatMessage =
      ({ role: 'nudge', content: RESOURCE_WAKE, cls: 'msg msg-nudge',
         meta: { steer: true, steerState, mid: 'm-1', nudge: { cycle: 0, loop_id: 'resource:sub-123' } } } as unknown as ChatMessage)
    const rows = [msg('user', 'first'), row, msg('assistant', 'done')]

    expect(isHiddenSupersededSteer(rows, 1)).toBe(true)
    expect(drawnContents(groupDisplayItems(rows).turns, 'nudge')).toEqual([])
  })

  it.each(['retracted', 'requeued'])('still draws a loop or person steer row left %s', (steerState) => {
    const loop: ChatMessage =
      ({ role: 'nudge', content: RESOURCE_WAKE, cls: 'msg msg-nudge',
         meta: { steer: true, steerState, mid: 'm-1', nudge: { cycle: 2, loop_id: 'loop-abc' } } } as unknown as ChatMessage)
    const person: ChatMessage =
      ({ role: 'user', content: 'typed', cls: 'msg msg-user', meta: { steer: true, steerState, mid: 'm-2' } } as unknown as ChatMessage)

    expect(isHiddenSupersededSteer([loop], 0)).toBe(false)
    expect(isHiddenSupersededSteer([person], 0)).toBe(false)
  })

  it('still draws a consumed resource steer row', () => {
    const row: ChatMessage =
      ({ role: 'nudge', content: RESOURCE_WAKE, cls: 'msg msg-nudge',
         meta: { steer: true, steerState: 'consumed', mid: 'm-1', nudge: { cycle: 0, loop_id: 'resource:sub-123' } } } as unknown as ChatMessage)

    expect(isHiddenSupersededSteer([row], 0)).toBe(false)
  })
})

describe('groupDisplayItems: a turn the agent started on its own', () => {
  const withMeta = (role: string, content: string, meta: Record<string, unknown>): ChatMessage =>
    ({ role, content, cls: '', meta } as unknown as ChatMessage)
  const ended = (content: string): ChatMessage => withMeta('assistant', content, { turn_stats: { elapsed_ms: 1000 } })
  /** The first row the agent's turn wrote, whatever its role. */
  const opener = (role: string, content: string, meta: Record<string, unknown> = {}): ChatMessage =>
    withMeta(role, content, { ...meta, origin: { kind: 'agent', turn_start: true } })
  /** A later reply of that turn: marked as the agent's, but not its opener. */
  const agentReply = (content: string): ChatMessage =>
    withMeta('assistant', content, { origin: { kind: 'agent' }, turn_stats: { elapsed_ms: 1000 } })
  const contents = (d: DisplayItem): string[] =>
    d.kind === 'turn'
      ? d.items.flatMap(t => (t.kind === 'single' ? [t.msg.content] : t.msgs.map(m => m.content)))
      : d.kind === 'single' ? [d.msg.content] : d.msgs.map(m => m.content)
  const agentTurns = (turns: DisplayItem[]) => turns.filter(d => d.kind === 'turn' && d.agentStarted).map(contents)

  it('groups the agent turn on its own, from its first row to the next prompt', () => {
    const { turns } = groupDisplayItems([
      msg('user', 'run the build in the background'),
      ended('started it'),
      opener('tool', 'read the build log'),
      agentReply('the build passed'),
      msg('user', 'status?'),
      ended('all quiet'),
    ])

    expect(turns.map(contents)).toEqual([
      ['run the build in the background'],
      ['started it'],
      ['read the build log', 'the build passed'],
      ['status?'],
      ['all quiet'],
    ])
    expect(turns.map(d => d.kind === 'turn' && !!d.agentStarted)).toEqual([false, false, true, false, false])
  })

  it('wraps a turn that wrote only tool rows, and a lone reply, so either can be headed', () => {
    const toolOnly = groupDisplayItems([msg('user', 'u'), ended('a'), opener('tool', 'started another job')])
    expect(agentTurns(toolOnly.turns)).toEqual([['started another job']])

    const lone = groupDisplayItems([msg('user', 'u'), ended('a'), opener('assistant', 'it finished', { turn_stats: {} })])
    expect(agentTurns(lone.turns)).toEqual([['it finished']])
  })

  it('leaves the rows before the opener with the turn they belong to, even with no end marker', () => {
    // The user's turn ran a tool and wrote no closing reply, so it left no footer row.
    const { turns } = groupDisplayItems([
      msg('user', 'u'),
      msg('tool', 'user tool'),
      opener('assistant', 'agent reply', { turn_stats: {} }),
    ])

    expect(turns.map(contents)).toEqual([['u'], ['user tool'], ['agent reply']])
    expect(agentTurns(turns)).toEqual([['agent reply']])
  })

  it('starts a second agent turn at its own first row', () => {
    const { turns } = groupDisplayItems([
      msg('user', 'u'),
      ended('a'),
      opener('tool', 'first job'),
      opener('tool', 'second job'),
      agentReply('both done'),
    ])

    expect(agentTurns(turns)).toEqual([['first job'], ['second job', 'both done']])
  })

  it('ends the agent turn at its last row when a prompt sent during it is already above it', () => {
    // The prompt's row is written when it is sent, so it sits above the turn it queued behind.
    const { turns } = groupDisplayItems([
      msg('user', 'u'),
      ended('a'),
      msg('user', 'what is running?'),
      opener('tool', 'read the build log'),
      agentReply('the build passed'),
      msg('error', 'the build log was truncated'),
      msg('tool', 'list the jobs'),
      ended('nothing is running'),
    ])

    expect(turns.map(contents)).toEqual([
      ['u'],
      ['a'],
      ['what is running?'],
      ['read the build log', 'the build passed', 'the build log was truncated'],
      ['list the jobs', 'nothing is running'],
    ])
    expect(agentTurns(turns)).toEqual([['read the build log', 'the build passed', 'the build log was truncated']])
  })

  it('keeps a turn KAS started for a background task as one turn that is both kinds', () => {
    const jobEnd = { kind: 'agent', reason: 'job_end', task_id: 'task-1' }
    const { turns } = groupDisplayItems([
      msg('user', 'run the build in the background'),
      ended('started it'),
      opener('tool', 'read the build log'),
      withMeta('assistant', 'the build passed', { origin: jobEnd, turn_stats: { elapsed_ms: 1000 } }),
    ], { backgroundTasks: true })

    const own = turns.filter(d => d.kind === 'turn' && (d.wake || d.agentStarted))
    expect(own.map(contents)).toEqual([['read the build log', 'the build passed']])
    expect(own[0]).toMatchObject({ agentStarted: true, wake: { reason: 'job_end', taskId: 'task-1' } })
  })

  it('keeps that turn whole when the prompt above it got no reply', () => {
    // After a prompt with no reply the background-task start is read at the
    // reply, one row after the marked tool row: the two are the same turn.
    const jobEnd = (task: string) => ({ kind: 'agent', reason: 'job_end', task_id: task })
    const { turns } = groupDisplayItems([
      msg('user', 'run the build in the background'),
      opener('tool', 'read the build log'),
      withMeta('assistant', 'the build passed', { origin: jobEnd('task-1'), turn_stats: { elapsed_ms: 1000 } }),
      opener('tool', 'read the test log'),
      withMeta('assistant', 'the tests passed', { origin: jobEnd('task-2'), turn_stats: { elapsed_ms: 1000 } }),
    ], { backgroundTasks: true })

    expect(turns.map(contents)).toEqual([
      ['run the build in the background'],
      ['read the build log', 'the build passed'],
      ['read the test log', 'the tests passed'],
    ])
    expect(turns.slice(1)).toMatchObject([
      { agentStarted: true, wake: { taskId: 'task-1' } },
      { agentStarted: true, wake: { taskId: 'task-2' } },
    ])
  })

  it('draws a background task divider on the turn that replied, not on a tool-only turn before it', () => {
    // No reply sits between the two turns, so the start read from the reply
    // alone is the first turn's tool row; the second turn's own mark is later.
    const jobEnd = { kind: 'agent', reason: 'job_end', task_id: 'task-2' }
    const { turns } = groupDisplayItems([
      msg('user', 'run both in the background'),
      ended('started them'),
      opener('tool', 'start the next job'),
      opener('tool', 'read the test log'),
      withMeta('assistant', 'the tests passed', { origin: jobEnd, turn_stats: { elapsed_ms: 1000 } }),
    ], { backgroundTasks: true })

    const own = turns.filter(d => d.kind === 'turn' && (d.wake || d.agentStarted))
    expect(own.map(contents)).toEqual([['start the next job'], ['read the test log', 'the tests passed']])
    expect(own[0]).toMatchObject({ agentStarted: true })
    expect(own[0]).not.toHaveProperty('wake')
    expect(own[1]).toMatchObject({ agentStarted: true, wake: { reason: 'job_end', taskId: 'task-2' } })
  })

  it('leaves an agent reply that carries no opener as it was', () => {
    // A reply saved before turns were marked at their first row.
    const { turns } = groupDisplayItems([msg('user', 'u'), ended('a'), msg('tool', 't'), agentReply('b')])

    expect(agentTurns(turns)).toEqual([])
    expect(turns.map(contents)).toEqual([['u'], ['a', 't', 'b']])
  })

  it('marks the running agent turn as the trailing turn', () => {
    const grouped = groupDisplayItems([msg('user', 'u'), ended('a'), opener('tool', 'working')])
    const items = applyRunningState(grouped, true)
    const last = items[items.length - 1]

    expect(last.kind === 'turn' && last.agentStarted && !last.complete).toBe(true)
  })
})
