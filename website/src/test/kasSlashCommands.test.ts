import { describe, it, expect, vi } from 'vitest'

import type { KasRecipe, KasRunRow } from '../api/client'
import {
  isKasWorkflowCommand,
  parseKasWorkflowCommand,
  resolveRunTarget,
  runKasWorkflowCommand,
  type KasRecipeLookup,
} from '../components/chat-input/kasSlashCommands'

function run(id: string, status: KasRunRow['status']): KasRunRow {
  return { workflowId: id, status, slotKey: 's1' } as unknown as KasRunRow
}

const reasons = {
  noSlot: 'NO_SLOT',
  noRun: 'NO_RUN',
  ambiguous: 'AMBIGUOUS',
  noName: 'NO_NAME',
  noProject: 'NO_PROJECT',
  noRecipe: (name: string) => `NO_RECIPE ${name}`,
  severalRecipes: (name: string) => `SEVERAL ${name}`,
  inputsRequired: 'INPUTS_REQUIRED',
}

describe('parseKasWorkflowCommand (gap 15)', () => {
  it('parses each verb and ignores Crew /workflow and /workflows', () => {
    expect(parseKasWorkflowCommand('/workflow-status')).toEqual({ verb: 'status' })
    expect(parseKasWorkflowCommand('/workflow-resume')).toEqual({ verb: 'resume', runId: null })
    expect(parseKasWorkflowCommand('/workflow-resume wf_42')).toEqual({ verb: 'resume', runId: 'wf_42' })
    expect(parseKasWorkflowCommand('/workflow-cancel wf_9')).toEqual({ verb: 'cancel', runId: 'wf_9' })
    expect(parseKasWorkflowCommand('/workflow-cancel "Docs pass"')).toEqual({ verb: 'cancel', runId: 'Docs pass' })
    // Not KAS commands — must fall through so Crew's own runner still gets them.
    expect(parseKasWorkflowCommand('/workflow')).toBeNull()
    expect(parseKasWorkflowCommand('/workflows')).toBeNull()
    expect(parseKasWorkflowCommand('/workflow my-saved')).toBeNull()
    expect(parseKasWorkflowCommand('/workflow-foo')).toBeNull()
    expect(isKasWorkflowCommand('/workflow-run code-review')).toBe(true)
    expect(isKasWorkflowCommand('/workflow')).toBe(false)
  })

  it('parses a run recipe with key=value inputs (quoted and bare)', () => {
    expect(parseKasWorkflowCommand('/workflow-run code-review pr="123 abc" strict=yes bare')).toEqual({
      verb: 'run',
      recipe: 'code-review',
      inputs: { pr: '123 abc', strict: 'yes' },
    })
    expect(parseKasWorkflowCommand('/workflow-run solo')).toEqual({ verb: 'run', recipe: 'solo', inputs: {} })
  })

  it.each([
    ['a dotted name', 'target.region=west', { 'target.region': 'west' }],
    ['a name that starts with a digit', '2fa=on', { '2fa': 'on' }],
    ['a value that holds an equals sign', 'query=a=b', { query: 'a=b' }],
    ['a name beside a quoted value', 'a.b="x y" c=1', { 'a.b': 'x y', c: '1' }],
  ])('reads %s whole', (_what, typed, inputs) => {
    expect(parseKasWorkflowCommand(`/workflow-run deploy ${typed}`)).toEqual({ verb: 'run', recipe: 'deploy', inputs })
  })

  it.each(['constructor', '__proto__', 'toString'])('reads an input named %s only when it was typed', name => {
    // Given / When: one command that types that input, and one that types another
    const typed = parseKasWorkflowCommand(`/workflow-run review ${name}=x`)
    const absent = parseKasWorkflowCommand('/workflow-run review')
    // Then: the typed one carries the value, and the other carries nothing under that name
    if (typed?.verb !== 'run' || absent?.verb !== 'run') throw new Error('not a run command')
    expect(typed.inputs[name]).toBe('x')
    expect(Object.keys(typed.inputs)).toEqual([name])
    expect(absent.inputs[name]).toBeUndefined()
  })

  it.each([
    ['a quoted path with spaces, then an input', '/workflow-run "/work/my flows/review.workflow.json" pr=1', '/work/my flows/review.workflow.json', { pr: '1' }],
    ['a quoted name with a space', '/workflow-run "Code Review"', 'Code Review', {}],
    ['a quoted name, then a quoted input', '/workflow-run "Code Review" pr="1 2"', 'Code Review', { pr: '1 2' }],
    ['empty quotes, as no name', '/workflow-run "" pr=1', '', { pr: '1' }],
    ['an unclosed quote, up to the first space as typed', '/workflow-run "/work/my flows/review.workflow.json', '"/work/my', {}],
    ['an unquoted name, its first word', '/workflow-run review pr=1', 'review', { pr: '1' }],
  ])('reads /workflow-run with %s', (_case, text, recipe, inputs) => {
    // Given: the composer text of a /workflow-run command
    // When: it is parsed
    const parsed = parseKasWorkflowCommand(text)
    // Then: the workflow's name or path and its inputs are read as the person meant them
    expect(parsed).toEqual({ verb: 'run', recipe, inputs })
  })

  it.each([
    ['a quoted name no workflow has', '/workflow-run "Code Review"', 'NO_RECIPE Code Review'],
    ['a quoted path no workflow has', '/workflow-run "/work/my flows/review.workflow.json" pr=1', 'NO_RECIPE /work/my flows/review.workflow.json'],
    ['empty quotes', '/workflow-run ""', 'NO_NAME'],
    ['an unclosed quote', '/workflow-run "/work/my flows/review.workflow.json', 'NO_RECIPE "/work/my'],
  ])('refuses /workflow-run with %s, naming what it looked for', async (_case, text, error) => {
    // Given: a parsed /workflow-run in a project with no workflow of that name
    const cmd = parseKasWorkflowCommand(text)
    const launch = vi.fn()
    const ctx = { slot: 's1', listRuns: async () => [], control: vi.fn(), resolveRecipe: async () => ({ problem: 'none' as const }), launch, openWorkflows: vi.fn() }
    // When: the command runs
    const result = cmd && (await runKasWorkflowCommand(cmd, ctx, reasons))
    // Then: it is refused with the whole name it looked for, and nothing launches
    expect(result).toEqual({ failed: true, error })
    expect(launch).not.toHaveBeenCalled()
  })
})

describe('resolveRunTarget (gap 15)', () => {
  it('prefers an explicit id, else the single live run', () => {
    expect(resolveRunTarget('wf_x', [])).toEqual({ ok: true, runId: 'wf_x' })
    expect(resolveRunTarget(null, [run('wf_1', 'running'), run('wf_2', 'completed')])).toEqual({ ok: true, runId: 'wf_1' })
    expect(resolveRunTarget(null, [run('wf_1', 'completed')])).toEqual({ ok: false, reason: 'none' })
    expect(resolveRunTarget(null, [run('wf_1', 'running'), run('wf_2', 'paused')])).toEqual({ ok: false, reason: 'ambiguous' })
  })

  it("takes the run's name, which the chat shows, and looks at the paused runs first for a resume", () => {
    const named = (id: string, status: string, name: string) => ({ ...run(id, status), name })
    const runs = [named('wf_1', 'running', 'deploy'), named('wf_2', 'paused', 'Code Review'), named('wf_3', 'completed', 'deploy')]
    expect(resolveRunTarget('Code Review', runs)).toEqual({ ok: true, runId: 'wf_2' })
    expect(resolveRunTarget('deploy', runs)).toEqual({ ok: true, runId: 'wf_1' })
    expect(resolveRunTarget('deploy', [...runs, named('wf_4', 'running', 'deploy')])).toEqual({ ok: false, reason: 'ambiguous' })
    expect(resolveRunTarget('wf_2', runs)).toEqual({ ok: true, runId: 'wf_2' })
    expect(resolveRunTarget(null, runs, 'resume')).toEqual({ ok: true, runId: 'wf_2' })
    expect(resolveRunTarget(null, runs, 'cancel')).toEqual({ ok: false, reason: 'ambiguous' })
  })
})

describe('runKasWorkflowCommand (gap 15)', () => {
  const recipe = (over: Partial<KasRecipe> = {}): KasRecipe =>
    ({ name: 'code-review', source: 'bundled://code-review', inputs: [], validationError: null, ...over }) as unknown as KasRecipe

  it('status opens the Workflows view and never controls a run', async () => {
    const openWorkflows = vi.fn()
    const control = vi.fn()
    const ctx = { slot: 's1', listRuns: async () => [], control, resolveRecipe: async () => ({ problem: 'none' as const }), launch: vi.fn(), openWorkflows }
    expect(await runKasWorkflowCommand({ verb: 'status' }, ctx, reasons)).toEqual({})
    expect(openWorkflows).toHaveBeenCalledTimes(1)
    expect(control).not.toHaveBeenCalled()
  })

  it('run with complete inputs launches the resolved recipe with its source and those inputs', async () => {
    const launch = vi.fn().mockResolvedValue(undefined)
    const openWorkflows = vi.fn()
    const r = recipe({ source: 'bundled://code-review', inputs: [{ name: 'pr', type: 'string' }] })
    const ctx = { slot: 's1', listRuns: async () => [], control: vi.fn(), resolveRecipe: async () => ({ recipe: r }), launch, openWorkflows }
    expect(await runKasWorkflowCommand({ verb: 'run', recipe: 'code-review', inputs: { pr: '123' } }, ctx, reasons)).toEqual({})
    expect(launch).toHaveBeenCalledWith('s1', r, { pr: '123' })
    expect(launch.mock.calls[0][1].source).toBe('bundled://code-review')
    expect(openWorkflows).not.toHaveBeenCalled()
  })

  it.each(['constructor', '__proto__', 'toString'])('run whose workflow needs an input named %s asks for it until it is typed', async name => {
    // Given: a workflow that declares that input
    const launch = vi.fn().mockResolvedValue(undefined)
    const r = recipe({ inputs: [{ name, type: 'string' }] })
    const ctx = { slot: 's1', listRuns: async () => [], control: vi.fn(), resolveRecipe: async () => ({ recipe: r }), launch, openWorkflows: vi.fn() }
    const send = (text: string) => {
      const cmd = parseKasWorkflowCommand(text)
      if (!cmd) throw new Error('not a workflow command')
      return runKasWorkflowCommand(cmd, ctx, reasons)
    }
    // When / Then: without it the command is refused, and with it the run starts
    expect(await send('/workflow-run code-review')).toEqual({ failed: true, error: 'INPUTS_REQUIRED' })
    expect(launch).not.toHaveBeenCalled()
    expect(await send(`/workflow-run code-review ${name}=x`)).toEqual({})
    expect(Object.entries(launch.mock.calls[0][2])).toEqual([[name, 'x']])
  })

  it('run typed with no chat open is refused with the no-chat reason and launches nothing', async () => {
    // Given: a launchable recipe, and a composer with no chat
    const launch = vi.fn().mockResolvedValue(undefined)
    const resolveRecipe = vi.fn(async () => ({ recipe: recipe({ inputs: [] }) }))
    const ctx = { slot: null, listRuns: async () => [], control: vi.fn(), resolveRecipe, launch, openWorkflows: vi.fn() }
    // When: the person sends /workflow-run code-review
    const result = await runKasWorkflowCommand({ verb: 'run', recipe: 'code-review', inputs: {} }, ctx, reasons)
    // Then: it is refused with the no-chat reason, and no run starts
    expect(result).toEqual({ failed: true, error: 'NO_SLOT' })
    expect(launch).not.toHaveBeenCalled()
  })

  it('run with no declared inputs launches straight away', async () => {
    const launch = vi.fn().mockResolvedValue(undefined)
    const r = recipe({ inputs: [] })
    const ctx = { slot: 's1', listRuns: async () => [], control: vi.fn(), resolveRecipe: async () => ({ recipe: r }), launch, openWorkflows: vi.fn() }
    await runKasWorkflowCommand({ verb: 'run', recipe: 'code-review', inputs: {} }, ctx, reasons)
    expect(launch).toHaveBeenCalledTimes(1)
  })

  it('run that cannot launch as typed fails with its reason, and neither launches nor opens the Workflows view', async () => {
    // Given: a run command, and a lookup or recipe that stops it in each way
    const launch = vi.fn()
    const openWorkflows = vi.fn()
    const base = { slot: 's1', listRuns: async () => [], control: vi.fn(), launch, openWorkflows }
    const send = (name: string, found: KasRecipeLookup) =>
      runKasWorkflowCommand({ verb: 'run', recipe: name, inputs: {} }, { ...base, resolveRecipe: async () => found }, reasons)
    // When / Then: each returns its own reason
    expect(await send('', { problem: 'none' })).toEqual({ failed: true, error: 'NO_NAME' })
    expect(await send('nope', { problem: 'no-project' })).toEqual({ failed: true, error: 'NO_PROJECT' })
    expect(await send('nope', { problem: 'none' })).toEqual({ failed: true, error: 'NO_RECIPE nope' })
    expect(await send('twin', { problem: 'several' })).toEqual({ failed: true, error: 'SEVERAL twin' })
    expect(await send('bad', { recipe: recipe({ validationError: 'broken' }) })).toEqual({ failed: true, error: 'broken' })
    expect(await send('code-review', { recipe: recipe({ inputs: [{ name: 'pr', type: 'string' }] }) })).toEqual({ failed: true, error: 'INPUTS_REQUIRED' })
    expect(launch).not.toHaveBeenCalled()
    expect(openWorkflows).not.toHaveBeenCalled()
  })

  it('resume/cancel control the resolved run', async () => {
    const control = vi.fn().mockResolvedValue(undefined)
    const ctx = { slot: 's1', listRuns: async () => [run('wf_1', 'paused')], control, resolveRecipe: async () => ({ problem: 'none' as const }), launch: vi.fn(), openWorkflows: vi.fn() }
    expect(await runKasWorkflowCommand({ verb: 'resume', runId: null }, ctx, reasons)).toEqual({})
    expect(control).toHaveBeenCalledWith('wf_1', 'resume')
  })

  it('fails with a reason when there is no slot / no run / it is ambiguous', async () => {
    const control = vi.fn()
    const base = { control, resolveRecipe: async () => ({ problem: 'none' as const }), launch: vi.fn(), openWorkflows: vi.fn() }
    expect(await runKasWorkflowCommand({ verb: 'resume', runId: null }, { ...base, slot: null, listRuns: async () => [] }, reasons)).toEqual({ failed: true, error: 'NO_SLOT' })
    expect(await runKasWorkflowCommand({ verb: 'cancel', runId: null }, { ...base, slot: 's1', listRuns: async () => [] }, reasons)).toEqual({ failed: true, error: 'NO_RUN' })
    expect(await runKasWorkflowCommand({ verb: 'cancel', runId: null }, { ...base, slot: 's1', listRuns: async () => [run('a', 'running'), run('b', 'running')] }, reasons)).toEqual({ failed: true, error: 'AMBIGUOUS' })
    expect(control).not.toHaveBeenCalled()
  })
})
