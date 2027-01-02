/**
 * The composer's `/workflow-*` intercept follows the Kiro Workflows switch: off,
 * a typed command goes to the model as it does without the feature; on, the
 * composer handles it itself.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { QueryClient } from '@tanstack/react-query'

import { AcceptedBodyUnreadable } from '../api/apiError'
import { api } from '../api/client'
import type { KasRecipe } from '../api/client'
import { queryClient } from '../api/queryClient'
import { launchKasWorkflow } from '../components/workflows/kas/launchKasWorkflow'
import { KAS_ENGINE_KEY, KAS_STATE_KEY, kasWorkflowsOnNow } from '../components/workflows/kas/useKasWorkflows'
import { i18nT } from '../i18n/t'
import { interceptSlashCommand, isInterceptedSlashCommand } from '../pages/chat/ChatInput'
import { REFUSED_PRESS_TITLE_KEYS, slashRefusal } from '../pages/chat/refusedPressTitles'
import { createTestStore } from './helpers'

// The launch itself (the launch route) is the launcher's own tests; here only
// which workflow and which chat the command hands it matter.
vi.mock('../components/workflows/kas/launchKasWorkflow', async importOriginal => ({
  ...(await importOriginal<typeof import('../components/workflows/kas/launchKasWorkflow')>()),
  launchKasWorkflow: vi.fn(),
}))

afterEach(() => {
  queryClient.removeQueries({ queryKey: KAS_ENGINE_KEY })
  queryClient.removeQueries({ queryKey: KAS_STATE_KEY })
  vi.mocked(launchKasWorkflow).mockReset()
  vi.restoreAllMocks()
})

describe('kasWorkflowsOnNow', () => {
  it('reads on only when the engine probe answered kas', () => {
    // Given: a client with no probe, one that answered crew and one that answered kas
    const unanswered = new QueryClient()
    const crew = new QueryClient()
    crew.setQueryData(KAS_ENGINE_KEY, { engine: 'crew' })
    const kas = new QueryClient()
    kas.setQueryData(KAS_ENGINE_KEY, { engine: 'kas' })
    // When / Then: only the kas answer reads as on
    expect(kasWorkflowsOnNow(unanswered)).toBe(false)
    expect(kasWorkflowsOnNow(crew)).toBe(false)
    expect(kasWorkflowsOnNow(kas)).toBe(true)
  })
})

describe('the /workflow-* intercept', () => {
  it('leaves /workflow-status to the model while Kiro Workflows is off', async () => {
    // Given: the engine probe answered crew (the switch is off)
    queryClient.setQueryData(KAS_ENGINE_KEY, { engine: 'crew' })
    const state = vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [], approvals: [], revision: 0 })
    const store = createTestStore()
    // When: the person sends /workflow-status
    const intercepted = isInterceptedSlashCommand('/workflow-status')
    const result = await interceptSlashCommand('/workflow-status', 'chat-1', store.dispatch)
    // Then: nothing intercepts it and no Kiro Workflows route is called
    expect(intercepted).toBe(false)
    expect(result).toEqual({ intercepted: false })
    expect(state).not.toHaveBeenCalled()
  })

  it('handles /workflow-status itself while Kiro Workflows is on', async () => {
    // Given: the engine probe answered kas (the switch is on)
    queryClient.setQueryData(KAS_ENGINE_KEY, { engine: 'kas' })
    const store = createTestStore()
    // When: the person sends /workflow-status
    const intercepted = isInterceptedSlashCommand('/workflow-status')
    const result = await interceptSlashCommand('/workflow-status', 'chat-1', store.dispatch)
    // Then: the composer takes it and opens the side panel's Workflows tab
    expect(intercepted).toBe(true)
    expect(result).toEqual({ intercepted: true })
    expect(store.getState().chat.activityTab).toBe('workflows')
  })
})

describe('a /workflow-run that cannot launch as typed', () => {
  const recipe = (name: string, source: string): KasRecipe =>
    ({ name, source, inputs: [{ name: 'pr', type: 'string' }], validationError: null, launchable: true }) as unknown as KasRecipe
  /** A store whose chat-1 slot works in `project`. */
  const storeIn = (project: string) => {
    const base = createTestStore().getState().dashboard
    return createTestStore({ dashboard: { ...base, slots: [{ key: 'chat-1', project } as never] } })
  }

  it.each([
    ['/workflow-run', '/work', [], 'Choose a workflow'],
    ['/workflow-run review pr=1', '', [], 'Choose a project directory first.'],
    ['/workflow-run review pr=1', '/work', [recipe('lint', '/work/.kiro/workflows/lint.workflow.json')], "No workflow named review in this chat's project."],
    [
      '/workflow-run review pr=1',
      '/work',
      [recipe('review', '/work/.kiro/workflows/review.workflow.json'), recipe('review', '/global/.kiro/workflows/review.workflow.json')],
      'Several workflows are named review. Type its full path instead.',
    ],
    ['/workflow-run review', '/work', [recipe('review', '/work/.kiro/workflows/review.workflow.json')], 'Fill every input to launch.'],
  ])('%s in project %j is refused with its reason under "Couldn\'t start the run", and opens nothing', async (text, project, recipes, reason) => {
    // Given: Kiro Workflows on, a chat in that project, and the project's workflows
    queryClient.setQueryData(KAS_ENGINE_KEY, { engine: 'kas' })
    vi.spyOn(api, 'kasRecipes').mockResolvedValue({ recipes } as never)
    const launch = vi.mocked(launchKasWorkflow)
    const store = storeIn(project)
    // When: the person sends the command
    const result = await interceptSlashCommand(text, 'chat-1', store.dispatch)
    // Then: it fails with that reason, so the composer keeps the text; nothing launched and no tab opened
    expect(result).toEqual({ intercepted: true, failed: true, error: reason, stage: 'workflow' })
    const notice = slashRefusal(result as { stage?: 'workflow'; error?: string })
    expect(i18nT(REFUSED_PRESS_TITLE_KEYS[notice.action])).toBe("Couldn't start the run")
    expect(notice.message).toBe(reason)
    expect(launch).not.toHaveBeenCalled()
    expect(store.getState().chat.activityTab).not.toBe('workflows')
  })

  it('launches the workflow whose full path is typed when several share its name', async () => {
    // Given: Kiro Workflows on, a chat in /work, and two workflows named review, the project's and a global one
    queryClient.setQueryData(KAS_ENGINE_KEY, { engine: 'kas' })
    const global = recipe('review', '/global/.kiro/workflows/review.workflow.json')
    vi.spyOn(api, 'kasRecipes').mockResolvedValue({
      recipes: [recipe('review', '/work/.kiro/workflows/review.workflow.json'), global],
    } as never)
    vi.mocked(launchKasWorkflow).mockResolvedValue({ slot: 'chat-1', workflowId: 'wf_1' })
    const store = storeIn('/work')
    // When: the person types the global one's full path in place of the name
    const result = await interceptSlashCommand('/workflow-run /global/.kiro/workflows/review.workflow.json pr=1', 'chat-1', store.dispatch)
    // Then: that workflow launches in the chat's project with the typed input, and the command is done
    expect(result).toEqual({ intercepted: true })
    expect(vi.mocked(launchKasWorkflow)).toHaveBeenCalledTimes(1)
    expect(vi.mocked(launchKasWorkflow).mock.calls[0][1]).toEqual({ slot: 'chat-1', recipe: global, project: '/work', inputs: { pr: '1' } })
  })

  it('starts the run in the chat the command is typed in', async () => {
    // Given: Kiro Workflows on, and chat-1 in /work with one workflow named review
    queryClient.setQueryData(KAS_ENGINE_KEY, { engine: 'kas' })
    vi.spyOn(api, 'kasRecipes').mockResolvedValue({ recipes: [recipe('review', '/work/.kiro/workflows/review.workflow.json')] } as never)
    vi.mocked(launchKasWorkflow).mockResolvedValue({ slot: 'chat-1', workflowId: 'wf_1' })
    const store = storeIn('/work')
    // When: the person sends /workflow-run review pr=1 in chat-1
    await interceptSlashCommand('/workflow-run review pr=1', 'chat-1', store.dispatch)
    // Then: the launch names chat-1, so the run starts there and no new chat is made
    expect(vi.mocked(launchKasWorkflow).mock.calls[0][1].slot).toBe('chat-1')
  })

  /** Where an unreadable 2xx came from, as `AcceptedBodyUnreadable.response` keeps it. */
  const answer = (contentType: string, redirected: boolean, url: string) =>
    ({ headers: new Headers({ 'content-type': contentType }), redirected, url })

  it.each([
    ['no response kept', undefined],
    ['a JSON answer from the launch route', answer('application/json', false, 'http://localhost/api/workflows/kas/runs')],
  ])('takes a launch the gateway accepted but whose answer could not be read (%s) as started, and reads the runs again', async (_case, response) => {
    // Given: Kiro Workflows on, chat-1 in /work with one workflow named review, a cached run list, and a launch whose 2xx answer is cut off
    queryClient.setQueryData(KAS_ENGINE_KEY, { engine: 'kas' })
    queryClient.setQueryData(KAS_STATE_KEY, { runs: [], approvals: [], revision: 0 })
    vi.spyOn(api, 'kasRecipes').mockResolvedValue({ recipes: [recipe('review', '/work/.kiro/workflows/review.workflow.json')] } as never)
    vi.mocked(launchKasWorkflow).mockRejectedValue(new AcceptedBodyUnreadable(new SyntaxError('Unexpected end of JSON input'), response))
    const store = storeIn('/work')
    // When: the person sends /workflow-run review pr=1
    const result = await interceptSlashCommand('/workflow-run review pr=1', 'chat-1', store.dispatch)
    // Then: the command is done, so it is not offered again, and the chat's run list is read again to show the run
    expect(result).toEqual({ intercepted: true })
    expect(queryClient.getQueryState(KAS_STATE_KEY)?.isInvalidated).toBe(true)
  })

  it.each([
    ['redirected to a sign-in page', answer('application/json', true, 'http://localhost/sso/login')],
    ['answered with an HTML page', answer('text/html; charset=utf-8', false, 'http://localhost/api/workflows/kas/runs')],
  ])('refuses a 2xx launch answer %s, which the gateway did not write, under "Couldn\'t start the run"', async (_case, response) => {
    // Given: Kiro Workflows on, chat-1 in /work with one workflow named review, and a 2xx launch answer written by a proxy in front of the gateway
    queryClient.setQueryData(KAS_ENGINE_KEY, { engine: 'kas' })
    vi.spyOn(api, 'kasRecipes').mockResolvedValue({ recipes: [recipe('review', '/work/.kiro/workflows/review.workflow.json')] } as never)
    vi.mocked(launchKasWorkflow).mockRejectedValue(new AcceptedBodyUnreadable(new SyntaxError('Unexpected token <'), response))
    const store = storeIn('/work')
    // When: the person sends /workflow-run review pr=1
    const result = await interceptSlashCommand('/workflow-run review pr=1', 'chat-1', store.dispatch)
    // Then: the run did not start, so the command stays in the composer under the refusal notice
    expect(result).toMatchObject({ intercepted: true, failed: true, stage: 'workflow' })
    const notice = slashRefusal(result as { stage?: 'workflow'; error?: string })
    expect(i18nT(REFUSED_PRESS_TITLE_KEYS[notice.action])).toBe("Couldn't start the run")
    // And the reason names the proxy in front of the gateway, never a request the server accepted
    expect(notice.message).toBe(i18nT('api.client.proxy_challenge_reload'))
  })

  it('launches the workflow whose quoted full path has spaces in it', async () => {
    // Given: Kiro Workflows on, a chat in /work, and two workflows named review, one in a folder with a space
    queryClient.setQueryData(KAS_ENGINE_KEY, { engine: 'kas' })
    const spaced = recipe('review', '/work/my flows/review.workflow.json')
    vi.spyOn(api, 'kasRecipes').mockResolvedValue({
      recipes: [recipe('review', '/work/.kiro/workflows/review.workflow.json'), spaced],
    } as never)
    vi.mocked(launchKasWorkflow).mockResolvedValue({ slot: 'chat-1', workflowId: 'wf_1' })
    const store = storeIn('/work')
    // When: the person types that workflow's full path in double quotes, then its input
    const result = await interceptSlashCommand('/workflow-run "/work/my flows/review.workflow.json" pr=1', 'chat-1', store.dispatch)
    // Then: that workflow launches with the typed input, and the command is done
    expect(result).toEqual({ intercepted: true })
    expect(vi.mocked(launchKasWorkflow)).toHaveBeenCalledTimes(1)
    expect(vi.mocked(launchKasWorkflow).mock.calls[0][1]).toEqual({ slot: 'chat-1', recipe: spaced, project: '/work', inputs: { pr: '1' } })
  })
})

describe('a /workflow-resume or /workflow-cancel that cannot control a run', () => {
  const live = (workflowId: string) => ({ workflowId, status: 'running', slotKey: 'chat-1' })

  it.each([
    ['/workflow-resume', null, () => {}, i18nT('pages.chat.chatInput.kas_cmd_no_slot')],
    ['/workflow-cancel', 'chat-1', () => { vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [], approvals: [], revision: 0 } as never) }, i18nT('pages.chat.chatInput.kas_cmd_no_run')],
    ['/workflow-resume', 'chat-1', () => { vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [live('wf_1'), live('wf_2')], approvals: [], revision: 0 } as never) }, i18nT('pages.chat.chatInput.kas_cmd_ambiguous')],
    ['/workflow-resume', 'chat-1', () => { vi.spyOn(api, 'kasState').mockRejectedValue(new Error('state read failed')) }, 'state read failed'],
    [
      '/workflow-cancel wf_1',
      'chat-1',
      () => {
        vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [live('wf_1')], approvals: [], revision: 0 } as never)
        vi.spyOn(api, 'kasRunControl').mockRejectedValue(new Error('run wf_1 is not running'))
      },
      'run wf_1 is not running',
    ],
  ])('%s in chat %j is refused with its reason under "Workflow request failed"', async (text, slot, arrange, reason) => {
    // Given: Kiro Workflows on, and a chat whose runs or controls stop the command
    queryClient.setQueryData(KAS_ENGINE_KEY, { engine: 'kas' })
    arrange()
    const store = createTestStore()
    // When: the person sends the command
    const result = await interceptSlashCommand(text, slot, store.dispatch)
    // Then: it fails with that reason, and the notice above the composer names a workflow request, not the side chat
    expect(result).toEqual({ intercepted: true, failed: true, error: reason, stage: 'workflow_control' })
    const notice = slashRefusal(result as { stage?: 'workflow_control'; error?: string })
    expect(i18nT(REFUSED_PRESS_TITLE_KEYS[notice.action])).toBe('Workflow request failed')
    expect(notice.message).toBe(reason)
  })

  it.each(['/workflow-cancel', '/workflow-resume'])('%s with several live runs and none named asks for a name or the menu of the run, and names no command', async text => {
    // Given: Kiro Workflows on, and a chat with two live runs
    queryClient.setQueryData(KAS_ENGINE_KEY, { engine: 'kas' })
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [live('wf_1'), live('wf_2')], approvals: [], revision: 0 } as never)
    const store = createTestStore()
    // When: the person sends the command alone
    const result = await interceptSlashCommand(text, 'chat-1', store.dispatch)
    // Then: the reason asks for a name people can see, and names no other command
    const { error } = result as { error?: string }
    expect(error).toBe('Several workflows are running. Add the workflow\'s name after the command, or use the run\'s "..." menu.')
    expect(error).not.toContain('/workflow-')
  })
})
