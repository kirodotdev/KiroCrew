/**
 * Recipe data hooks for the Kiro Workflows panel.
 *
 * These live apart from `useKasWorkflows.ts` (the run/state hooks) so the
 * recipe list can do three things that file does not: follow KAS's
 * `recipes_changed` push live, offer a manual Refresh, and create / delete
 * recipe files. They REUSE `useKasWorkflows`'s recipe read (`useKasRecipes`) and
 * live state, so there is still one recipe query and one state read; this file
 * only adds the invalidation and the mutations around them.
 */
import { useEffect, useRef } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api } from '../../../api/client'
import type { KasRecipe } from '../../../api/client'
import { kasRecipesKey, readKasAgain, useKasRecipes, useKasState } from './useKasWorkflows'

/** One recipe's steps, kept under its project's list key: the steps and the
 *  list are read from the same files, so every read of the list again (a
 *  `recipes_changed` push, Refresh, a socket open) reads the open steps too. */
export const kasRecipeDetailKey = (cwd: string, source: string) =>
  [...kasRecipesKey(cwd), 'detail', source] as const

export interface KasRecipesResult {
  recipes: KasRecipe[]
  isLoading: boolean
  error: unknown
  /** Re-read the recipe list now (the Refresh button). */
  refresh: () => void
}

/**
 * The recipes KAS lists for `cwd`, re-read whenever KAS reports the set on disk
 * changed. The live state carries a `recipesRevision` that the gateway bumps on
 * every `recipes_changed` push; when it moves, this invalidates the recipe
 * query so the list re-reads without a human refresh (gap 16). `refresh`
 * forces the same re-read on demand.
 */
export function useKasRecipesList(cwd: string, enabled: boolean): KasRecipesResult {
  const queryClient = useQueryClient()
  const query = useKasRecipes(cwd, enabled)

  // Follow KAS's `recipes_changed` push: the shared live state surfaces the
  // revision, so a change to the recipe set on disk re-reads the list here,
  // once more after a first read that was out when the revision moved.
  const state = useKasState(enabled && !!cwd)
  const revision = state.data?.recipesRevision
  const lastRevision = useRef<number | undefined>(undefined)
  useEffect(() => {
    if (revision === undefined) return
    if (lastRevision.current === undefined) {
      lastRevision.current = revision
      return
    }
    if (revision !== lastRevision.current) {
      lastRevision.current = revision
      if (cwd) readKasAgain(queryClient, kasRecipesKey(cwd))
    }
  }, [revision, cwd, queryClient])

  return {
    recipes: query.data?.recipes ?? [],
    isLoading: query.isLoading,
    error: query.error,
    refresh: () => {
      if (cwd) void queryClient.invalidateQueries({ queryKey: kasRecipesKey(cwd) })
    },
  }
}

/**
 * One recipe's steps (prompt text + agent), for the detail view (gap 27). A
 * bundled or YAML recipe answers `definitionAvailable: false` with no steps.
 * Cached per (project, source) and read again with the project's list
 * (`kasRecipeDetailKey`); only requested for a launchable recipe, since a
 * sourceless one has nothing to read.
 */
export function useKasRecipeDetail(cwd: string, source: string | null, enabled: boolean) {
  return useQuery({
    queryKey: kasRecipeDetailKey(cwd, source ?? ''),
    queryFn: () => api.kasRecipeDetail(cwd, source as string),
    enabled: enabled && !!cwd && !!source,
    staleTime: 30_000,
    retry: false,
  })
}

/** Create / delete recipe files, each re-reading the list on success. Only the
 *  list (`exact`): a deleted recipe's open steps would be asked for again from
 *  a file that is gone. */
export function useKasRecipeMutations(cwd: string) {
  const queryClient = useQueryClient()
  const invalidate = () => {
    if (cwd) void queryClient.invalidateQueries({ queryKey: kasRecipesKey(cwd), exact: true })
  }
  const create = useMutation({
    mutationFn: ({ name, scope }: { name: string; scope: 'workspace' | 'global' }) =>
      api.kasCreateRecipe(cwd, name, scope),
    onSuccess: invalidate,
  })
  const remove = useMutation({
    mutationFn: ({ source }: { source: string }) => api.kasDeleteRecipe(cwd, source),
    onSuccess: invalidate,
  })
  return { create, remove }
}
