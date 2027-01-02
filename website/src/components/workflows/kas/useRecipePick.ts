import { useCallback, useRef, useState, type Dispatch, type MutableRefObject, type SetStateAction } from 'react'

import type { KasRecipe } from '../../../api/client'
import type { AskDiscard } from './useDiscardGuard'

/** A stable id for a recipe in the list. `source` is the natural key, but a
 *  non-launchable recipe has none, so fall back to a name-derived key. */
export function recipeKey(recipe: KasRecipe): string {
  return recipe.source ?? `name:${recipe.name}`
}

/** What a launch form tells the surface that picks its recipe. */
export interface LaunchFormHold {
  /** The form's own question, asked before another recipe takes its place. */
  ask: MutableRefObject<AskDiscard | null>
  /** Told whether the form holds typed text no run has taken. */
  onUnsaved: (unsaved: boolean) => void
  /** Told of a launch, whose answer the form shows. */
  onLaunch: () => void
}

/** The key of the picked recipe and its setter. */
export type RecipePickState = [string | null, Dispatch<SetStateAction<string | null>>]

/**
 * The recipe on screen out of `list`, and the ways to another one. The first
 * recipe opens by itself with `openFirst`. A surface whose pick outlives what
 * draws it holds the pick itself and gives it as `state`.
 *
 * The launch form holds typed text, so the recipe under it stays put while it
 * does: another pick asks the form first, and a list read again without that
 * recipe (its file was renamed or deleted elsewhere) or in another order leaves
 * it on screen. `gone` then says there is no file to run. A recipe that opened
 * by itself counts as picked once its form is typed in or launched.
 */
export function useRecipePick<R extends KasRecipe>(
  list: readonly R[],
  { openFirst = false, state }: { openFirst?: boolean; state?: RecipePickState } = {},
) {
  const own = useState<string | null>(null)
  const [picked, setPicked] = state ?? own
  /** The recipe whose form holds typed text. */
  const [held, setHeld] = useState<R | null>(null)
  const ask = useRef<AskDiscard | null>(null)

  const key = held ? recipeKey(held) : picked
  const listed = list.find(r => recipeKey(r) === key) ?? null
  const recipe = listed ?? held ?? (openFirst ? (list[0] ?? null) : null)
  const gone = held !== null && listed === null

  const onLaunch = useCallback(() => { if (recipe) setPicked(recipeKey(recipe)) }, [recipe, setPicked])
  const onUnsaved = useCallback(
    (unsaved: boolean) => {
      setHeld(unsaved ? recipe : null)
      if (unsaved) onLaunch()
    },
    [recipe, onLaunch],
  )
  const pick = (next: string) => {
    if (recipe && next === recipeKey(recipe)) return
    const show = () => {
      setHeld(null)
      setPicked(next)
    }
    if (ask.current?.(show) ?? true) show()
  }
  /** The recipe `was` is deleted. One picked meanwhile stays. */
  const drop = (was: string) => {
    setHeld(cur => (cur && recipeKey(cur) === was ? null : cur))
    setPicked(cur => (cur === was ? null : cur))
  }
  /** Another project's list comes: its own first recipe opens, or none. */
  const release = () => setHeld(null)
  const hold: LaunchFormHold = { ask, onUnsaved, onLaunch }
  return { recipe, gone, pick, drop, release, hold }
}
