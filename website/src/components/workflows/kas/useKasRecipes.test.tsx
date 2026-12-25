/**
 * The recipe hooks of the Workflows panel: the list follows Kiro Agent's
 * `recipes_changed` push through the live state's `recipesRevision`, Refresh
 * reads it again, a recipe's detail is read only for a launchable recipe, and a
 * create or delete reads the list again.
 */
import { act, renderHook, waitFor } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { api } from '../../../api/client'
import { kasRecipeDetailKey, useKasRecipeDetail, useKasRecipeMutations, useKasRecipesList } from './useKasRecipes'
import { KAS_STATE_KEY, kasRecipesKey, useKasState } from './useKasWorkflows'

vi.mock('../../../api/client', () => ({
  api: {
    kasRecipes: vi.fn(),
    kasState: vi.fn(),
    kasRecipeDetail: vi.fn(),
    kasCreateRecipe: vi.fn(),
    kasDeleteRecipe: vi.fn(),
  },
}))

const kasRecipes = vi.mocked(api.kasRecipes)
const kasState = vi.mocked(api.kasState)
const kasRecipeDetail = vi.mocked(api.kasRecipeDetail)
const kasCreateRecipe = vi.mocked(api.kasCreateRecipe)
const kasDeleteRecipe = vi.mocked(api.kasDeleteRecipe)

const RECIPE = { name: 'review', source: '/p/.kiro/workflows/review.workflow.json' }

/** The live state after `n` changes, the latest a change to the recipes on disk:
 *  Kiro Agent's `recipes_changed` moves both revisions. */
function stateAt(n: number) {
  return { revision: n, runs: [], approvals: [], questions: [], recipesRevision: n } as unknown as Awaited<ReturnType<typeof api.kasState>>
}

describe('the recipe hooks', () => {
  let qc: QueryClient
  beforeEach(() => {
    vi.resetAllMocks()
    qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
    kasRecipes.mockResolvedValue({ recipes: [RECIPE] } as unknown as Awaited<ReturnType<typeof api.kasRecipes>>)
    kasState.mockResolvedValue(stateAt(1))
  })
  const wrapper = ({ children }: { children: ReactNode }) => createElement(QueryClientProvider, { client: qc }, children)

  it('reads the list again when Kiro Agent reports the recipes on disk changed', async () => {
    // Given: the panel shows a project's recipes at recipe revision 1
    const { result } = renderHook(() => useKasRecipesList('/p', true), { wrapper })
    await waitFor(() => expect(result.current.recipes).toEqual([RECIPE]))
    await waitFor(() => expect(kasState).toHaveBeenCalledTimes(1))
    expect(kasRecipes).toHaveBeenCalledTimes(1)

    // When: the live state is read again after Kiro Agent reported a recipe change
    kasState.mockResolvedValue(stateAt(2))
    await act(async () => { await qc.invalidateQueries({ queryKey: KAS_STATE_KEY }) })

    // Then: the recipe list is read once more
    await waitFor(() => expect(kasRecipes).toHaveBeenCalledTimes(2))
    expect(kasRecipes).toHaveBeenLastCalledWith('/p')
  })

  it('reads the list again after its first read answers when the recipes changed while that read was out', async () => {
    // Given: the panel's first recipe read out, its answer from before a recipe change
    let answerFirst!: () => void
    kasRecipes.mockReturnValueOnce(new Promise(resolve => {
      answerFirst = () => resolve({ recipes: [] } as unknown as Awaited<ReturnType<typeof api.kasRecipes>>)
    }))
    const { result } = renderHook(() => ({ list: useKasRecipesList('/p', true), state: useKasState(true) }), { wrapper })
    await waitFor(() => expect(result.current.state.data?.recipesRevision).toBe(1))

    // When: Kiro Agent reports the recipes on disk changed, then the first read answers
    kasState.mockResolvedValue(stateAt(2))
    await act(async () => { await qc.invalidateQueries({ queryKey: KAS_STATE_KEY }) })
    await waitFor(() => expect(result.current.state.data?.recipesRevision).toBe(2))
    expect(kasRecipes).toHaveBeenCalledTimes(1)
    await act(async () => { answerFirst() })

    // Then: the list is read again, and shows the recipe the change added
    await waitFor(() => expect(result.current.list.recipes).toEqual([RECIPE]))
    expect(kasRecipes).toHaveBeenCalledTimes(2)
  })

  it('keeps the recipes and gives no error when only the read that follows a change fails', async () => {
    // Given: the panel's first recipe read out when the recipes on disk change
    let answerFirst!: () => void
    kasRecipes.mockReturnValueOnce(new Promise(resolve => {
      answerFirst = () => resolve({ recipes: [RECIPE] } as unknown as Awaited<ReturnType<typeof api.kasRecipes>>)
    }))
    kasRecipes.mockRejectedValue(new Error('Kiro Agent is not running'))
    const { result } = renderHook(() => ({ list: useKasRecipesList('/p', true), state: useKasState(true) }), { wrapper })
    await waitFor(() => expect(result.current.state.data?.recipesRevision).toBe(1))
    kasState.mockResolvedValue(stateAt(2))
    await act(async () => { await qc.invalidateQueries({ queryKey: KAS_STATE_KEY }) })
    await waitFor(() => expect(result.current.state.data?.recipesRevision).toBe(2))

    // When: that read answers, and the one that follows fails
    await act(async () => { answerFirst() })
    await waitFor(() => expect(kasRecipes).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(qc.isFetching()).toBe(0))

    // Then: the panel lists the recipes with no error
    await waitFor(() => expect(result.current.list.recipes).toEqual([RECIPE]))
    expect(result.current.list.error).toBeNull()
  })

  it('reads the list again on Refresh, and reads nothing without a project', async () => {
    // Given: the panel shows a project's recipes, and a second panel has no project
    const { result } = renderHook(() => useKasRecipesList('/p', true), { wrapper })
    const empty = renderHook(() => useKasRecipesList('', true), { wrapper })
    await waitFor(() => expect(kasRecipes).toHaveBeenCalledTimes(1))

    // When: the person presses Refresh on both
    act(() => {
      result.current.refresh()
      empty.result.current.refresh()
    })

    // Then: only the project's list is read again, and the empty panel lists nothing
    await waitFor(() => expect(kasRecipes).toHaveBeenCalledTimes(2))
    expect(kasRecipes.mock.calls.every(([cwd]) => cwd === '/p')).toBe(true)
    expect(empty.result.current.recipes).toEqual([])
  })

  it('reads a recipe\'s steps only for a recipe that has a source', async () => {
    // Given: a launchable recipe and one Kiro Agent lists without a source
    kasRecipeDetail.mockResolvedValue({ definitionAvailable: true, steps: [] } as unknown as Awaited<ReturnType<typeof api.kasRecipeDetail>>)

    // When: the detail view opens for each
    const detail = renderHook(() => useKasRecipeDetail('/p', RECIPE.source, true), { wrapper })
    renderHook(() => useKasRecipeDetail('/p', null, true), { wrapper })

    // Then: only the launchable recipe is read, under its own key
    await waitFor(() => expect(detail.result.current.isSuccess).toBe(true))
    expect(kasRecipeDetail).toHaveBeenCalledTimes(1)
    expect(kasRecipeDetail).toHaveBeenCalledWith('/p', RECIPE.source)
    expect(qc.getQueryData(kasRecipeDetailKey('/p', RECIPE.source))).toEqual({ definitionAvailable: true, steps: [] })
  })

  it("reads the open recipe's steps again whenever its project's list is read again", async () => {
    // Given: a project's recipe list at recipe revision 1, with one recipe's steps open beside it
    kasRecipeDetail.mockResolvedValue({ definitionAvailable: true, steps: [] } as unknown as Awaited<ReturnType<typeof api.kasRecipeDetail>>)
    const list = renderHook(() => useKasRecipesList('/p', true), { wrapper })
    const detail = renderHook(() => useKasRecipeDetail('/p', RECIPE.source, true), { wrapper })
    await waitFor(() => expect(detail.result.current.isSuccess).toBe(true))
    await waitFor(() => expect(kasState).toHaveBeenCalledTimes(1))

    // When: Kiro Agent reports the recipes on disk changed, and later the person presses Refresh
    kasState.mockResolvedValue(stateAt(2))
    await act(async () => { await qc.invalidateQueries({ queryKey: KAS_STATE_KEY }) })
    await waitFor(() => expect(kasRecipes).toHaveBeenCalledTimes(2))
    act(() => { list.result.current.refresh() })

    // Then: the open steps were read again with the list each time
    await waitFor(() => expect(kasRecipes).toHaveBeenCalledTimes(3))
    await waitFor(() => expect(kasRecipeDetail).toHaveBeenCalledTimes(3))
    expect(kasRecipeDetail).toHaveBeenLastCalledWith('/p', RECIPE.source)
  })

  it("leaves a deleted recipe's open steps alone when the delete reads the list again", async () => {
    // Given: a project's recipe list and one recipe's steps, both read
    kasDeleteRecipe.mockResolvedValue({ deleted: true } as unknown as Awaited<ReturnType<typeof api.kasDeleteRecipe>>)
    qc.setQueryData(kasRecipesKey('/p'), { recipes: [RECIPE] })
    qc.setQueryData(kasRecipeDetailKey('/p', RECIPE.source), { definitionAvailable: true, steps: [] })
    const { result } = renderHook(() => useKasRecipeMutations('/p'), { wrapper })

    // When: the person deletes that recipe
    await act(async () => { await result.current.remove.mutateAsync({ source: RECIPE.source }) })

    // Then: the list is marked for a new read, and the file that is gone is not asked for again
    expect(qc.getQueryState(kasRecipesKey('/p'))?.isInvalidated).toBe(true)
    expect(qc.getQueryState(kasRecipeDetailKey('/p', RECIPE.source))?.isInvalidated).toBe(false)
  })

  it('creates and deletes a recipe file, reading the list again after each', async () => {
    // Given: the recipe writes of a project
    kasCreateRecipe.mockResolvedValue({ name: 'fix', source: '/p/.kiro/workflows/fix.workflow.json' } as unknown as Awaited<ReturnType<typeof api.kasCreateRecipe>>)
    kasDeleteRecipe.mockResolvedValue({ deleted: true } as unknown as Awaited<ReturnType<typeof api.kasDeleteRecipe>>)
    const invalidate = vi.spyOn(qc, 'invalidateQueries')
    const { result } = renderHook(() => useKasRecipeMutations('/p'), { wrapper })

    // When: the person creates a workspace recipe, then deletes one
    await act(async () => { await result.current.create.mutateAsync({ name: 'fix', scope: 'workspace' }) })
    await act(async () => { await result.current.remove.mutateAsync({ source: RECIPE.source }) })

    // Then: each reached the route, and the project's list was read again after each
    expect(kasCreateRecipe).toHaveBeenCalledWith('/p', 'fix', 'workspace')
    expect(kasDeleteRecipe).toHaveBeenCalledWith('/p', RECIPE.source)
    expect(invalidate.mock.calls.filter(([arg]) => JSON.stringify(arg?.queryKey) === JSON.stringify(kasRecipesKey('/p')))).toHaveLength(2)
  })
})
