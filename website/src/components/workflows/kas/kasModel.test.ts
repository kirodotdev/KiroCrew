import { describe, expect, it } from 'vitest'

import { kasApproval, kasControls, kasFailedRow, kasLoopRow, kasRow } from '../../../test/kasFixtures'
import {
  approvalAsker,
  approvalButtonOptions,
  canDelete,
  canStop,
  defaultStep,
  displayBadge,
  dockSummary,
  findNode,
  findNodeByPath,
  foldReplies,
  GRANT_MAX,
  groupRunsByStatus,
  humanizeInputName,
  isParentMessageTool,
  isRejectOption,
  lastStepNote,
  latestStepPath,
  leafSteps,
  liveStatusLine,
  liveStepProgress,
  needsAttention,
  nodeDisplayStatus,
  parseGrantCount,
  planStepLines,
  planSummary,
  primaryControl,
  ROW_BUTTONS,
  runControlIds,
  runElapsedMs,
  runRecency,
  runSection,
  runStartedAt,
  runStepTally,
  runStepTotal,
  noteFirstLine,
  noteStepStatus,
  showReconnect,
  sidebarRuns,
  stepAwaitsReply,
  stepInstances,
  stepProgress,
  stepReplies,
  stepRetryable,
  stepStatusIn,
  windowRuns,
  runTitle,
  titleRepeatsCommand,
} from './kasModel'
import type { KasRunCapability, KasRunNode, KasStepEntry } from '../../../api/client'
import { getKasSelection, resetKasSelections, setKasSelection } from './kasSelection'

describe('kasModel — controls follow row.controls', () => {
  it('drops a primary or Stop/Delete that run.actions does not list', () => {
    // An exhausted loop is paused but KAS takes no plain Resume there.
    const exhausted = kasRow({ status: 'paused', controls: kasControls({ display: 'paused', primary: 'resume' }), actions: ['cancel'] })
    expect(primaryControl(exhausted)).toBeNull()
    expect(canStop(exhausted)).toBe(true)
    expect(primaryControl(kasRow({ controls: kasControls({ primary: 'pause' }), actions: ['cancel'] }))).toBeNull()
    expect(canStop(kasRow({ controls: kasControls({ primary: 'pause' }), actions: ['pause'] }))).toBe(false)
    const finished = kasRow({ status: 'completed', controls: kasControls({ display: 'completed', primary: null, canStop: false, canDelete: true }) })
    expect(canDelete({ ...finished, actions: ['restart'] })).toBe(false)
    expect(canDelete({ ...finished, actions: ['restart', 'delete'] })).toBe(true)
    // A row without the list (an older gateway) keeps what `controls` says.
    expect(primaryControl(kasRow({ status: 'paused', controls: kasControls({ display: 'paused', primary: 'resume' }), actions: undefined }))).toEqual({ kind: 'resume' })
  })

  it('offers a lone-step Retry only outside loop iterations, for failed or stopped steps', () => {
    const row = { actions: ['retry', 'restart', 'delete'] as KasRunCapability[] }
    expect(stepRetryable(row, { status: 'failed', path: 'review' })).toBe(true)
    expect(stepRetryable(row, { status: 'aborted', path: 'inc/inc/test' })).toBe(true)
    expect(stepRetryable(row, { status: 'failed', path: 'loop/iter-2/code' })).toBe(false)
    expect(stepRetryable(row, { status: 'completed', path: 'review' })).toBe(false)
    expect(stepRetryable({ actions: ['restart', 'delete'] }, { status: 'failed', path: 'review' })).toBe(false)
  })

  it('reads a loop iteration only from a whole iter-<digits> path segment', () => {
    const row = { actions: ['retry'] as KasRunCapability[] }
    const retryable = (path: string) => stepRetryable(row, { status: 'failed', path })
    for (const path of ['iter-3', 'iter-3/code', 'loop/iter-10', 'a/iter-0/b/c']) expect(retryable(path), path).toBe(false)
    for (const path of ['', 'loop/iter-/code', 'loop/xiter-2/code', 'loop/iter-2x/code', 'iter-\u0663', 'loop/iter-2.1']) {
      expect(retryable(path), path).toBe(true)
    }
  })

  it('maps each primary to exactly one button kind', () => {
    expect(primaryControl(kasRow({ controls: kasControls({ primary: 'pause' }) }))).toEqual({ kind: 'pause' })
    expect(primaryControl(kasRow({ status: 'paused', controls: kasControls({ display: 'paused', primary: 'resume' }) }))).toEqual({ kind: 'resume' })
    expect(primaryControl(kasRow({ controls: kasControls({ primary: 'open', needsAttention: true }) }))).toEqual({ kind: 'open' })
  })

  it('shows a disabled Pausing placeholder only when the server offers no primary while pausing', () => {
    const pausing = kasRow({ pausePending: true, controls: kasControls({ display: 'pausing', primary: null }) })
    expect(primaryControl(pausing)).toEqual({ kind: 'pausing' })
    expect(primaryControl(kasRow({ controls: kasControls({ display: 'running', primary: null }) }))).toBeNull()
  })

  it('offers nothing but Delete on a terminal run, whatever controls claims', () => {
    for (const status of ['completed', 'failed', 'aborted'] as const) {
      const row = kasRow({ status, controls: kasControls({ display: 'completed', primary: 'pause', canStop: true, canDelete: true }) })
      expect(primaryControl(row)).toBeNull()
      expect(canStop(row)).toBe(false)
      expect(canDelete(row)).toBe(true)
    }
  })

  it('never offers Delete on a live run', () => {
    expect(canDelete(kasRow({ controls: kasControls({ canDelete: true }) }))).toBe(false)
  })

  it('hides Stop when the server says it cannot stop', () => {
    expect(canStop(kasRow({ controls: kasControls({ canStop: false }) }))).toBe(false)
    expect(canStop(kasRow())).toBe(true)
  })
})

describe('kasModel — a row of run controls', () => {
  const card = { chatLinks: true, recovery: true, remove: true, stopOnly: false }
  const iconRow = { chatLinks: false, recovery: true, remove: false, stopOnly: false }

  it('orders the primary, Reconnect, Stop, recovery, Open chat and Delete', () => {
    // Given: a running run, a failed run and a run no process drives
    const running = kasRow()
    const failed = kasFailedRow()
    const undriven = kasRow({ driven: false })
    // When: a card outside the chat lists their controls
    // Then: each list follows the fixed order, and only what the row allows
    expect(runControlIds(running, card)).toEqual(['pause', 'stop', 'open-chat'])
    expect(runControlIds(failed, card)).toEqual(['retry', 'restart', 'open-chat', 'delete'])
    expect(runControlIds(undriven, card)).toEqual(['reconnect', 'open-chat'])
  })

  it('a list row drops the chat links and Delete; stop-only keeps only Stop', () => {
    // Given: a running run and a failed one
    // When: an icon row, then a read-only card, lists their controls
    // Then: the row has no chat links or Delete, and read-only has only Stop
    expect(runControlIds(kasRow(), iconRow)).toEqual(['pause', 'stop'])
    expect(runControlIds(kasFailedRow(), iconRow)).toEqual(['retry', 'restart'])
    expect(runControlIds(kasRow(), { ...card, stopOnly: true })).toEqual(['stop'])
    expect(runControlIds(kasFailedRow(), { ...card, stopOnly: true })).toEqual([])
  })

  it('a run waiting on a person leads with Respond in chat and drops Open chat', () => {
    // Given: a run whose primary control is Open (it waits on a person)
    const waiting = kasRow({ controls: kasControls({ primary: 'open', needsAttention: true }) })
    // When / Then: outside the chat it offers Respond in chat first, inside it nothing in its place
    expect(runControlIds(waiting, card)).toEqual(['respond', 'stop'])
    expect(runControlIds(waiting, { ...card, chatLinks: false })).toEqual(['stop'])
  })

  it('an approval with three options keeps its first allow and its reject as buttons and puts the rest under the menu', () => {
    // Given: three options, two allows and a reject
    const options = kasApproval().options
    // When: they are split for the row
    const { shown, more } = approvalButtonOptions(options)
    // Then: Allow once and Reject are the buttons, and Always allow is in the menu
    expect(shown.map(o => o.name)).toEqual(['Allow once', 'Reject'])
    expect(more.map(o => o.name)).toEqual(['Always allow'])
  })

  it('an approval with two options shows both and no menu', () => {
    // Given: an allow and a reject
    const options = kasApproval().options.filter(o => o.kind !== 'allow_always')
    // When: they are split for the row
    const { shown, more } = approvalButtonOptions(options)
    // Then: both are buttons, in offered order
    expect(shown.map(o => o.name)).toEqual(['Allow once', 'Reject'])
    expect(more).toEqual([])
  })

  it('splitting an approval keeps every option once, in order, with the first allow and the first reject as buttons', () => {
    // Given: every order of four options of mixed kinds, and each of their first one to four options
    const kinds = ['allow_once', 'allow_always', 'reject_once', 'reject_always'] as const
    const base = kinds.map((kind, i) => ({ optionId: `o${i}`, kind, name: kind }))
    const orders = [base, [...base].reverse(), [base[2], base[0], base[3], base[1]], [base[3], base[2], base[1], base[0]]]
    for (const order of orders) {
      for (let n = 1; n <= order.length; n++) {
        const options = order.slice(0, n)
        // When: they are split
        const { shown, more } = approvalButtonOptions(options)
        // Then: shown and more together are the options, each list in the offered order
        expect([...shown, ...more].map(o => o.optionId).sort()).toEqual(options.map(o => o.optionId).sort())
        expect(shown).toEqual(options.filter(o => shown.includes(o)))
        expect(more).toEqual(options.filter(o => more.includes(o)))
        // And: the row holds two buttons at most, the first allow and the first reject among them
        expect(shown.length).toBeLessThanOrEqual(ROW_BUTTONS)
        for (const first of [options.find(o => !isRejectOption(o)), options.find(isRejectOption)]) {
          if (first) expect(shown).toContain(first)
        }
      }
    }
  })
})

describe('kasModel — who asks for an approval', () => {
  const row = kasRow()
  const [node] = row.nodes

  it('is the step inside its run, and the run first outside it', () => {
    const ask = kasApproval({ nodeId: node.id })
    expect(approvalAsker(ask, row)).toBe(node.label)
    expect(approvalAsker(ask, row, {})).toBe(`${runTitle(row)} · ${node.label}`)
    expect(approvalAsker(ask, row, { mark: '6:43:31 PM' })).toBe(`${runTitle(row)} · 6:43:31 PM · ${node.label}`)
  })

  it('is the run alone for a plan, and nobody for a run not known yet', () => {
    const plan = kasApproval({ isPlan: true })
    expect(approvalAsker(plan, row)).toBeNull()
    expect(approvalAsker(plan, row, {})).toBe(runTitle(row))
    expect(approvalAsker(kasApproval(), undefined, {})).toBeNull()
  })

  it.each([
    ['echo hi > one.txt', 'echo hi > one.txt', true],
    ['echo hi…', 'echo hi > one.txt', true],
    ['cat <<EOF one ...', 'cat <<EOF\n  one\n  two', true],
    ['Run shell command', 'npm test', false],
    ['Read File', null, false],
    ['', 'npm test', false],
  ])('a title %j repeats the command %j: %s', (title, command, repeats) => {
    expect(titleRepeatsCommand({ title, command })).toBe(repeats)
  })
})

describe('kasModel — reconnect visibility', () => {
  it('shows Reconnect only for an undriven, unfinished run that has a chat', () => {
    expect(showReconnect(kasRow({ driven: false }))).toBe(true)
    expect(showReconnect(kasRow({ driven: true }))).toBe(false)
    // `driven` absent (an older payload) is not evidence the run is orphaned.
    expect(showReconnect(kasRow({ driven: undefined }))).toBe(false)
    expect(showReconnect(kasRow({ driven: false, slotKey: null }))).toBe(false)
    expect(showReconnect(kasRow({ driven: false, status: 'completed' }))).toBe(false)
  })

  it('offers no Pause, Resume or Stop on an undriven run: the server would refuse them', () => {
    const orphan = kasRow({ driven: false, controls: kasControls({ primary: 'pause', canStop: true }) })
    expect(primaryControl(orphan)).toBeNull()
    expect(canStop(orphan)).toBe(false)
    expect(primaryControl(kasRow({ driven: undefined, controls: kasControls({ primary: 'pause' }) }))).toEqual({
      kind: 'pause',
    })
  })
})

describe('kasModel — badges and progress', () => {
  it('draws stopped grey and failed red', () => {
    expect(displayBadge('stopped').variant).toBe('muted')
    expect(displayBadge('failed').variant).toBe('err')
    expect(displayBadge('completed').variant).toBe('ok')
    expect(displayBadge('pausing').variant).toBe('warn')
  })

  it('reports Step n/m only when both counts are known', () => {
    expect(stepProgress(kasRow({ completedSteps: 2, totalSteps: 5 }))).toEqual({ done: 2, total: 5 })
    expect(stepProgress(kasRow({ completedSteps: null, totalSteps: null }))).toBeNull()
    expect(stepProgress(kasRow({ completedSteps: 0, totalSteps: 0 }))).toBeNull()
  })
})

describe('kasModel — approvals', () => {
  it('treats both reject kinds as destructive', () => {
    expect(isRejectOption({ kind: 'reject_once' })).toBe(true)
    expect(isRejectOption({ kind: 'reject_always' })).toBe(true)
    expect(isRejectOption({ kind: 'allow_once' })).toBe(false)
  })

  it('flattens nested plan steps across steps/branches with depth', () => {
    const lines = planStepLines({
      kind: 'plan',
      steps: [
        { id: 'a', label: 'Plan' },
        { id: 'p', type: 'parallel', branches: [{ id: 'b1', agent: 'reviewer' }, { id: 'b2', prompt: 'Lint it' }] },
      ],
    })
    expect(lines.map(l => [l.label, l.depth])).toEqual([
      ['Plan', 0],
      ['p', 0],
      ['reviewer', 1],
      ['Lint it', 1],
    ])
  })

  it('returns no lines for a missing or malformed plan', () => {
    expect(planStepLines(null)).toEqual([])
    expect(planStepLines({ steps: 'nope' })).toEqual([])
  })
})

describe('kasModel — IDE run card / rail helpers', () => {
  it('planSummary names at most four top-level labels', () => {
    expect(planSummary(kasRow())).toEqual({ count: 2, labels: ['Plan', 'Fix loop'], more: false })
    expect(planSummary(kasRow({ nodes: [] }))).toBeNull()
  })

  it('findNode and leafSteps walk the nested tree', () => {
    expect(findNode(kasRow().nodes, 'fix')?.agent).toBe('fixer')
    expect(findNode(kasRow().nodes, 'nope')).toBeNull()
    expect(leafSteps(kasRow().nodes).map(n => n.id)).toEqual(['plan', 'review', 'fix'])
  })

  it('liveStatusLine: blocking, else the active step with its agent, else the pause reason', () => {
    expect(liveStatusLine(kasRow({ blocking: { nodeId: 'review', label: 'Review', kind: 'permission', sessionId: null, toolCallId: null } }))).toEqual({
      kind: 'blocking',
      text: 'Review — Waiting for approval',
    })
    expect(liveStatusLine(kasRow())).toEqual({ kind: 'active', text: 'Review', agent: 'reviewer' })
    expect(liveStatusLine(kasRow({ activeSteps: [], pauseReason: 'Paused by you', controls: kasControls({ display: 'paused' }) }))).toEqual({
      kind: 'reason',
      text: 'Paused by you',
    })
    expect(liveStatusLine(kasRow({ activeSteps: [] }))).toBeNull()
  })

  it('liveStatusLine names the step from the tree, not the agent a row label fell back to', () => {
    const at = (kind: 'permission' | 'question') =>
      liveStatusLine(kasRow({ blocking: { nodeId: 'review', label: 'wf-coder', kind, sessionId: null, toolCallId: null } }))
    expect(at('permission')?.text).toBe('Review — Waiting for approval')
    expect(at('question')?.text).toContain('Review')
  })

  it('liveStepProgress hides on a finished run', () => {
    expect(liveStepProgress(kasRow())).toEqual({ done: 1, total: 3 })
    expect(liveStepProgress(kasRow({ status: 'completed' }))).toBeNull()
  })

  it('runElapsedMs runs from creation (or start) to end (or now)', () => {
    // Given: a run created at 10:00:00 whose startedAt is a later resume at 10:00:01
    const now = Date.parse('2026-10-16T10:00:11Z')
    // When / Then: the clock counts from its creation, never from the resume
    expect(runElapsedMs(kasRow(), now)).toBe(11_000)
    expect(runElapsedMs(kasRow({ createdAt: null }), now)).toBe(10_000)
    expect(runElapsedMs(kasRow({ endedAt: '2026-10-16T10:00:03Z' }), now)).toBe(3_000)
    expect(runElapsedMs(kasRow({ startedAt: null, createdAt: null }), now)).toBeNull()
    expect(runStartedAt(kasRow({ createdAt: 'not a time' }))).toBe('2026-10-16T10:00:01Z')
  })

  it('runStepTally counts a finished run from its plan, done and total from one source', () => {
    // Given: the fixture's three leaf steps, the first completed, and no counts as a finished row has
    const finished = kasRow({ status: 'completed', completedSteps: null, totalSteps: null })
    // When / Then: both numbers come from the plan's leaves
    expect(runStepTally(finished)).toEqual({ done: 1, total: 3 })
    expect(runStepTotal(finished)).toBe(3)
    // A row with both counts reads them, one with half of them reads the plan, one with no steps has no tally
    expect(runStepTally(kasRow())).toEqual({ done: 1, total: 3 })
    expect(runStepTally(kasRow({ stepsCompleted: 2, stepsTotal: 4 }))).toEqual({ done: 2, total: 4 })
    expect(runStepTally(kasRow({ completedSteps: null }))).toEqual({ done: 1, total: 3 })
    expect(runStepTally(kasRow({ completedSteps: null, totalSteps: null, nodes: [] }))).toBeNull()
  })

  it('needsAttention reads controls or blocking', () => {
    expect(needsAttention(kasRow())).toBe(false)
    expect(needsAttention(kasRow({ controls: kasControls({ needsAttention: true }) }))).toBe(true)
  })

  it('windowRuns keeps every live run, then the newest finished ones up to the limit', () => {
    const done = (i: number) => kasRow({ workflowId: `d${i}`, status: 'completed', updatedAt: `2026-10-15T00:0${i}:00Z` })
    const live = kasRow({ workflowId: 'live', updatedAt: '2026-10-01T00:00:00Z' })
    expect(windowRuns([done(1), live, done(3), done(2)], 2).map(r => r.workflowId)).toEqual(['live', 'd3', 'd2'])
  })

  it('defaultStep: blocking, else active, else the last finished step with a session', () => {
    expect(defaultStep(kasRow())).toEqual({ nodeId: 'review', path: 'loop/review' })
    expect(defaultStep(kasRow({ blocking: { nodeId: 'fix', label: 'Fix', kind: 'question', sessionId: null, toolCallId: null } }))).toEqual({
      nodeId: 'fix',
      path: 'loop/fix',
    })
    expect(defaultStep(kasRow({ activeSteps: [] }))).toEqual({ nodeId: 'plan', path: 'plan' })
    expect(defaultStep(kasRow({ activeSteps: [], nodes: [] }))).toBeNull()
  })

  it('defaultStep resolves a loop step to its LATEST iteration instance by session', () => {
    // The active Review runs in iteration 2 (session s-review-1).
    expect(defaultStep(kasLoopRow())).toEqual({ nodeId: 'review', path: 'loop/iter-1/review' })
  })

  it('findNodeByPath reaches a loop-body instance by its iteration path', () => {
    const row = kasLoopRow()
    expect(findNodeByPath(row.nodes, 'loop/iter-0/fix')?.status).toBe('completed')
    expect(findNodeByPath(row.nodes, 'loop/iter-1/review')?.status).toBe('running')
    expect(findNodeByPath(row.nodes, 'nope')).toBeNull()
  })

  it('stepInstances lists each iteration body once, latest last', () => {
    const paths = stepInstances(kasLoopRow().nodes).map(i => i.path)
    expect(paths).toEqual([
      'plan',
      'loop/iter-0/review',
      'loop/iter-0/fix',
      'loop/iter-1/review',
      'loop/iter-1/fix',
    ])
  })

  it('stepAwaitsReply: paused instance or a toolCall-less question on its session, never running/terminal', () => {
    const paused = { status: 'paused', sessionId: 's-x' }
    const running = { status: 'running', sessionId: 's-x' }
    const idle = { status: 'pending', sessionId: 's-x' }
    expect(stepAwaitsReply(kasRow(), paused)).toBe(true)
    expect(stepAwaitsReply(kasRow(), running)).toBe(false)
    expect(stepAwaitsReply(kasRow(), idle)).toBe(false)
    expect(
      stepAwaitsReply(
        kasRow({ attention: [{ kind: 'question', nodeId: 'n', sessionId: 's-x', nodePath: [], since: null, toolCallId: null }] }),
        idle,
      ),
    ).toBe(true)
    // A question WITH a tool call id is answered on the request, not by a message.
    expect(
      stepAwaitsReply(
        kasRow({ attention: [{ kind: 'question', nodeId: 'n', sessionId: 's-x', nodePath: [], since: null, toolCallId: 'tc' }] }),
        idle,
      ),
    ).toBe(false)
    expect(stepAwaitsReply(kasRow({ status: 'completed' }), paused)).toBe(false)
    expect(stepAwaitsReply(kasRow(), null)).toBe(false)
  })
})

describe('kasModel — G1 Kiro Agent step counts', () => {
  it('stepProgress uses Kiro Agent own counts when known (stepsTotal !== null), ours when absent', () => {
    // Known: use stepsCompleted/stepsTotal, not our loop-inflated count.
    expect(stepProgress(kasRow({ stepsCompleted: 1, stepsTotal: 2, completedSteps: 3, totalSteps: 5 }))).toEqual({ done: 1, total: 2 })
    // Absent (all four null): fall back to our own completed/total.
    expect(stepProgress(kasRow({ stepsCompleted: null, stepsTotal: null, completedSteps: 3, totalSteps: 5 }))).toEqual({ done: 3, total: 5 })
    // Known with a zero total still reads as no progress.
    expect(stepProgress(kasRow({ stepsCompleted: 0, stepsTotal: 0, completedSteps: 3, totalSteps: 5 }))).toBeNull()
  })

  it('liveStepProgress clears on a terminal run even when Kiro Agent sent counts', () => {
    expect(liveStepProgress(kasRow({ stepsCompleted: 1, stepsTotal: 2 }))).toEqual({ done: 1, total: 2 })
    expect(liveStepProgress(kasRow({ status: 'completed', stepsCompleted: 1, stepsTotal: 2 }))).toBeNull()
  })

  it('liveStatusLine prefers Kiro Agent own current node, and shows Waiting on <watch>', () => {
    // currentNodeId names the step over activeSteps[0] when known.
    expect(liveStatusLine(kasRow({ stepsTotal: 3, currentNodeId: 'fix', waitingOnWatch: false }))).toEqual({ kind: 'active', text: 'Fix', agent: 'fixer' })
    // waitingOnWatch: a watch runs with no step — the "Waiting on <watch>" line, no agent.
    expect(liveStatusLine(kasRow({ stepsTotal: 3, currentNodeId: 'review', waitingOnWatch: true }))).toEqual({ kind: 'active', text: 'Waiting on Review', agent: null })
    // Absent fields (older kiro-cli): unchanged — the active step from activeSteps[0].
    expect(liveStatusLine(kasRow({ stepsTotal: null, currentNodeId: null, waitingOnWatch: null }))).toEqual({ kind: 'active', text: 'Review', agent: 'reviewer' })
  })

  it('dockSummary aggregates Kiro Agent own counts when known, ours when absent', () => {
    const a = kasRow({ workflowId: 'a', stepsCompleted: 1, stepsTotal: 2, completedSteps: 9, totalSteps: 9 })
    const b = kasRow({ workflowId: 'b', stepsCompleted: null, stepsTotal: null, completedSteps: 3, totalSteps: 4 })
    const sum = dockSummary([a, b])
    expect(sum.stepsDone).toBe(4)
    expect(sum.stepsTotal).toBe(6)
  })
})

describe('humanizeInputName (CX r8)', () => {
  it('splits, sentence-cases, and keeps known acronyms upper', () => {
    expect(humanizeInputName('pr_url')).toBe('PR URL')
    expect(humanizeInputName('task')).toBe('Task')
    expect(humanizeInputName('workItemId')).toBe('Work item ID')
    expect(humanizeInputName('api_key')).toBe('API key')
    expect(humanizeInputName('ci')).toBe('CI')
    expect(humanizeInputName('user-name')).toBe('User name')
    expect(humanizeInputName('base_branch_name')).toBe('Base branch name')
  })

  it('returns the raw name when there is nothing to split', () => {
    expect(humanizeInputName('')).toBe('')
    expect(humanizeInputName('__')).toBe('__')
  })

  it('starts a word after an acronym, after a digit, and at any whitespace', () => {
    expect(humanizeInputName('URLValue')).toBe('URL value')
    expect(humanizeInputName('item2Name')).toBe('Item2 name')
    expect(humanizeInputName('HTTPServer')).toBe('Http server')
    expect(humanizeInputName('base\tbranch\u00a0name')).toBe('Base branch name')
  })

  it('splits every name into the words the pattern-based split gave', () => {
    // The reference: the same split written as patterns, which the character walk must match.
    const patternWords = (name: string) =>
      name.replace(/([a-z0-9])([A-Z])/g, '$1 $2').replace(/([A-Z]+)([A-Z][a-z])/g, '$1 $2').split(/[\s_-]+/).filter(Boolean)
    const alphabet = ['a', 'b', 'Z', 'Y', 'A', '0', '7', '_', '-', ' ', '\t', '\u00a0', 'é', 'É']
    // A fixed Park-Miller sequence, so every run checks the same names.
    let seed = 7
    const next = () => {
      seed = (seed * 48271) % 2147483647
      return seed
    }
    for (let n = 0; n < 2000; n++) {
      const length = next() % 9
      let name = ''
      for (let i = 0; i < length; i++) name += alphabet[next() % alphabet.length]
      const words = patternWords(name)
      const expected = words.length === 0
        ? name
        : words
          .map((word, i) => {
            const upper = word.toUpperCase()
            if (['URL', 'PR', 'ID', 'API', 'CI'].includes(upper)) return upper
            const lower = word.toLowerCase()
            return i === 0 ? lower.charAt(0).toUpperCase() + lower.slice(1) : lower
          })
          .join(' ')
      expect(humanizeInputName(name), JSON.stringify(name)).toBe(expected)
    }
  })
})

describe('parseGrantCount', () => {
  it('takes a whole number of passes from 1 to the cap, typed or given', () => {
    expect(parseGrantCount('3')).toBe(3)
    expect(parseGrantCount(' 12 ')).toBe(12)
    expect(parseGrantCount(7)).toBe(7)
    expect(parseGrantCount(String(GRANT_MAX))).toBe(GRANT_MAX)
  })

  it('refuses anything that is not ASCII digits within the bounds', () => {
    for (const raw of ['', '0', String(GRANT_MAX + 1), '1.5', '-1', '+2', '1e3', '2 3', '\u0663', '\uff11', 1.5, 0]) {
      expect(parseGrantCount(raw), String(raw)).toBeNull()
    }
  })
})

describe('kasSelection', () => {
  it('is per chat, and null returns to the list', () => {
    resetKasSelections()
    setKasSelection('chat-1', { workflowId: 'wf-1' })
    setKasSelection('chat-2', { workflowId: 'wf-2', nodeId: 'n' })
    expect(getKasSelection('chat-1')).toEqual({ workflowId: 'wf-1' })
    expect(getKasSelection('chat-2')).toEqual({ workflowId: 'wf-2', nodeId: 'n' })
    setKasSelection('chat-1', null)
    expect(getKasSelection('chat-1')).toBeNull()
    expect(getKasSelection(null)).toBeNull()
    resetKasSelections()
  })
})


describe('kasModel — a step note is Kiro Agent\'s own send_message only', () => {
  const tool = (name: string, input: string): Extract<KasStepEntry, { kind: 'tool' }> => ({
    kind: 'tool', id: name, ts: null, toolCallId: name, name, title: name, toolKind: null, status: 'completed', input, output: null,
  })
  const note = '{"message":"Pick a colour: Red or Blue?","severity":"warning"}'

  it('reads Kiro Agent\'s bare send_message as the step\'s note', () => {
    const native = tool('send_message', note)
    expect(isParentMessageTool(native)).toBe(true)
    expect(lastStepNote([native])).toEqual({ text: 'Pick a colour: Red or Blue?', severity: 'warning' })
    expect(foldReplies([native]).map(b => b.kind)).toEqual(['parent'])
  })

  it('leaves an MCP server\'s send_message, Crew\'s own included, as an ordinary tool row', () => {
    for (const name of ['@kirocrew-core/send_message', 'mcp_kirocrew_core_send_message', 'kirocrew-core.send_message', 'other_send_message']) {
      const crew = tool(name, '{"text":"Build finished"}')
      expect(isParentMessageTool(crew)).toBe(false)
      expect(lastStepNote([crew])).toBeNull()
      expect(foldReplies([crew]).map(b => b.kind)).toEqual(['work'])
    }
  })

  it('names the parked step\'s question from its own note, not a later Crew notification', () => {
    const entries = [tool('send_message', note), tool('@kirocrew-core/send_message', '{"text":"Build finished"}')]
    expect(lastStepNote(entries)?.text).toBe('Pick a colour: Red or Blue?')
  })
})

describe('kasModel — a step note in one line', () => {
  it('takes the first line with text, without its list, quote or heading marker or its bold and code marks', () => {
    // Given: notes that open with a blank line, a heading, a list item, a quote and inline marks
    const notes = [
      '\n\n  Tests pass (8/8).\nReport at run-7/test-report.md.',
      '## **Review** done\nAll good.',
      '- wrote `tools/list.sh`',
      '1. merged both reviews',
      '> Pick red or blue?',
    ]
    // When: each is cut to its first line
    const lines = notes.map(noteFirstLine)
    // Then: one plain line each
    expect(lines).toEqual(['Tests pass (8/8).', 'Review done', 'wrote tools/list.sh', 'merged both reviews', 'Pick red or blue?'])
  })

  it('is empty for a note with no text, and a plain one-line note comes back as it is', () => {
    // Given: a blank note and a plain one-line note
    // When: each is cut to its first line, and the plain one's line is cut again
    const once = noteFirstLine('Validation done: 7/7 criteria met')
    // Then: the blank one is empty, and the second cut changes nothing
    expect(noteFirstLine('  \n \n')).toBe('')
    expect(once).toBe('Validation done: 7/7 criteria met')
    expect(noteFirstLine(once)).toBe(once)
  })

  it("reads a step's status from the listed runs, null when the run or the step is not listed", () => {
    // Given: one listed run with a completed plan and a running review
    const runs = [kasRow()]
    // When: each step, a missing step and a missing run are looked up
    // Then: the listed steps read their own status, the rest null
    expect(stepStatusIn(runs, 'wf-1', 'plan')).toBe('completed')
    expect(stepStatusIn(runs, 'wf-1', 'review')).toBe('running')
    expect(stepStatusIn(runs, 'wf-1', 'gone')).toBeNull()
    expect(stepStatusIn(runs, 'wf-other', 'plan')).toBeNull()
  })

  it("draws the step's own status when known, else the one the note's severity implies", () => {
    // Given: a step whose status is known, and one whose run is not listed
    // When: the row's status is read with each severity
    // Then: a known status wins over every severity
    expect(noteStepStatus('running', 'success')).toBe('running')
    expect(noteStepStatus('completed', 'info')).toBe('completed')
    // and an unlisted step reads from the note: done, parked on the person, failed, or nothing to say
    expect(noteStepStatus(null, 'success')).toBe('completed')
    expect(noteStepStatus(null, 'warning')).toBe('paused')
    expect(noteStepStatus(null, 'error')).toBe('failed')
    expect(noteStepStatus(null, 'info')).toBeNull()
  })

  it("lists the person's replies to a step after its prompt, oldest first", () => {
    // Given: a step's prompt, its question, and two replies with a tool call between them
    const say = (id: string, text: string): KasStepEntry => ({ kind: 'user', id, ts: null, text })
    const entries: KasStepEntry[] = [
      say('p', 'Ask the user one question.'),
      { kind: 'assistant', id: 'a', ts: null, text: 'Red or blue?', reasoning: false },
      say('r1', 'red'),
      { kind: 'tool', id: 't', ts: null, toolCallId: 't', name: 'fs_write', title: 'Write File', toolKind: 'edit', status: 'completed', input: 'colour.txt', output: null },
      say('r2', 'no, blue'),
    ]
    // When: the replies are read, from the whole chat and from the prompt and question alone
    // Then: the two replies in order without the prompt, and none before the first reply
    expect(stepReplies(entries)).toEqual(['red', 'no, blue'])
    expect(stepReplies(entries.slice(0, 2))).toEqual([])
  })

  it('opens a step named only by id at the latest instance that ran it', () => {
    // Given: a loop whose Review ran in both passes and whose Fix ran only in the first
    const nodes = kasLoopRow().nodes
    // When: each step is looked up by its id alone
    // Then: Review opens its second pass, Fix its first, and a step outside the loop its own path
    expect(latestStepPath(nodes, 'review')).toBe('loop/iter-1/review')
    expect(latestStepPath(nodes, 'fix')).toBe('loop/iter-0/fix')
    expect(latestStepPath(nodes, 'plan')).toBe('plan')
    // and an id the run does not have opens nothing
    expect(latestStepPath(nodes, 'gone')).toBeNull()
  })

  it('reads a running watch, and a group only watches keep running, as waiting', () => {
    // Given: a watch and a step, each running, inside a parallel group
    const node = (id: string, type: string, status: string, children: KasRunNode[] = []): KasRunNode => ({
      id, path: id, type, agent: null, label: id, maxIterations: null, status, sessionId: null, iteration: null, reason: null, children,
    })
    const watch = node('ci', 'watch', 'running')
    const step = node('fix', 'step', 'running')
    // When: the drawn status is read
    // Then: the watch and a group of only it wait, a group with a running step does not
    expect(nodeDisplayStatus(watch)).toBe('waiting')
    expect(nodeDisplayStatus(node('checks', 'parallel', 'running', [watch, node('done', 'step', 'completed')]))).toBe('waiting')
    expect(nodeDisplayStatus(node('checks', 'parallel', 'running', [watch, step]))).toBe('running')
    // and a step, or a node that is not running, keeps its own status
    expect(nodeDisplayStatus(step)).toBe('running')
    expect(nodeDisplayStatus(node('ci', 'watch', 'completed'))).toBe('completed')
  })

  it('files each run under one status section, needs you before its own status', () => {
    // Given: a running run, a paused one, one waiting on a watch, one that needs the person, and a finished one
    const running = kasRow({ workflowId: 'run' })
    const paused = kasRow({ workflowId: 'paused', status: 'paused', controls: kasControls({ display: 'paused', primary: 'resume' }) })
    const waiting = kasRow({ workflowId: 'waiting', waitingOnWatch: true })
    const needs = kasRow({ workflowId: 'needs', status: 'paused', controls: kasControls({ display: 'paused', needsAttention: true }) })
    const done = kasRow({ workflowId: 'done', status: 'completed', controls: kasControls({ display: 'completed' }) })
    // When: each is filed
    // Then: each lands in its own section
    expect([running, paused, waiting, needs, done].map(runSection)).toEqual(['in-progress', 'paused', 'waiting', 'needs-you', 'completed'])
    // and grouping keeps every section in order, empty ones included
    const grouped = groupRunsByStatus([done, running])
    expect(grouped.map(g => g.key)).toEqual(['needs-you', 'in-progress', 'paused', 'waiting', 'completed'])
    expect(grouped.map(g => g.runs.map(r => r.workflowId))).toEqual([[], ['run'], [], [], ['done']])
  })

  it('lists finished runs newest first within their section', () => {
    // Given: three finished runs that ended at different times
    const ended = (id: string, at: string) => kasRow({ workflowId: id, status: 'completed', endedAt: at, controls: kasControls({ display: 'completed' }) })
    const runs = [ended('old', '2026-10-16T10:00:00Z'), ended('new', '2026-10-16T12:00:00Z'), ended('mid', '2026-10-16T11:00:00Z')]
    // When: they are grouped
    const completed = groupRunsByStatus(runs).find(g => g.key === 'completed')
    // Then: the newest ending comes first
    expect(completed?.runs.map(r => r.workflowId)).toEqual(['new', 'mid', 'old'])
  })

  it('reads when a run last changed from its end, else its last update, else its creation', () => {
    // Given: runs carrying an end, only an update, only a creation, and nothing
    const stamps = { createdAt: '2026-10-16T09:00:00Z', updatedAt: '2026-10-16T10:00:00Z', endedAt: '2026-10-16T11:00:00Z' }
    // When / Then: each reads its latest known stamp, and a run with none reads empty
    expect(runRecency(stamps)).toBe('2026-10-16T11:00:00Z')
    expect(runRecency({ ...stamps, endedAt: null })).toBe('2026-10-16T10:00:00Z')
    expect(runRecency({ createdAt: stamps.createdAt, updatedAt: null, endedAt: null })).toBe('2026-10-16T09:00:00Z')
    expect(runRecency({ createdAt: null, updatedAt: null, endedAt: null })).toBe('')
  })

  it('lists every live run and the five newest finished ones in a sidebar, newest change first', () => {
    // Given: two live runs and seven finished ones, each changed at its own minute
    const at = (minute: number) => `2026-10-16T10:${String(minute).padStart(2, '0')}:00Z`
    const live = (id: string, minute: number) => kasRow({ workflowId: id, createdAt: at(0), updatedAt: at(minute) })
    const done = (id: string, minute: number) =>
      kasRow({ workflowId: id, status: 'completed', endedAt: at(minute), controls: kasControls({ display: 'completed' }) })
    const rows = [live('live-old', 3), ...[1, 2, 4, 5, 6, 7, 8].map(m => done(`d${m}`, m)), live('live-new', 9)]
    // When: the sidebar's runs are picked
    const listed = sidebarRuns(rows).map(r => r.workflowId)
    // Then: both live runs and the five newest finished ones, newest change first
    expect(listed).toEqual(['live-new', 'd8', 'd7', 'd6', 'd5', 'd4', 'live-old'])
    // and the finished ones are the five the grouped list shows before its Show more
    const completed = groupRunsByStatus(rows).find(g => g.key === 'completed')?.runs ?? []
    expect(listed.filter(id => id.startsWith('d'))).toEqual(completed.slice(0, 5).map(r => r.workflowId))
  })

  it('lists the same runs in the same order whatever order they arrive in', () => {
    // Given: three finished runs, two of them ending at the same instant
    const done = (id: string, endedAt: string) =>
      kasRow({ workflowId: id, status: 'completed', endedAt, controls: kasControls({ display: 'completed' }) })
    const rows = [done('b', '2026-10-16T10:00:00Z'), done('a', '2026-10-16T10:00:00Z'), done('c', '2026-10-16T11:00:00Z')]
    // When: the sidebar's runs are picked from the list and from its reverse
    const forward = sidebarRuns(rows).map(r => r.workflowId)
    const backward = sidebarRuns([...rows].reverse()).map(r => r.workflowId)
    // Then: both read the newest first, the tie broken by id
    expect(forward).toEqual(['c', 'a', 'b'])
    expect(backward).toEqual(forward)
  })
})
