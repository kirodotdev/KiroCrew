import { useMemo, useCallback } from 'react'
import { useNavigate } from 'react-router-dom'
import type { NavigateFunction } from 'react-router-dom'
import { useMutation } from '@tanstack/react-query'

import { useAppDispatch, useAppSelector, useAppStore } from '../../store'
import { setPendingInput } from '../../store/chatSlice'
import { joinDraft, keepInComposer } from '../../utils/composerRestore'
import { loadDrafts } from '../../utils/chatDrafts'
import { createChatForView, reportCreateFailure, showCreatedChat } from '../../lib/createdChatView'
import { useMayLeaveForNavigation, useIsCurrentUrl, useAskingNavigate } from '../NavigationLeaveGuard'

/**
 * Shared §2 Enter-matrix engine for the Search Everywhere command palette.
 *
 * The palette has two classes of result. **Invokable** results (Skills,
 * Prompts) drop a `$skill` / `@prompt` *token* into a chat. **Navigable**
 * results (Sessions, Knowledge, Pages, Actions) move you somewhere or run a
 * command. This module owns the invokable half — the context-aware
 * insert-vs-new-session decision — so Skills and Prompts share one
 * implementation instead of duplicating it (jscpd duplication gate).
 *
 * ## Security (Input Validation)
 *
 * Invokable activation MUST route through the **existing shipped allowlist
 * resolvers**, never a second FE-side resolution path, and MUST NOT build any
 * filesystem path from user input. Concretely, the only thing this module ever
 * does with a skill / prompt name is splice it into a plain token string
 * (`$<name>` / `@<fullName>`) and hand that string to the existing chat-submit
 * path via `keepInComposer` (join it to the current composer's draft) or
 * `createSlot` + `setPendingInput` (seed a new session's composer). Resolution
 * then happens server-side on submit, exactly as it does for the inline
 * `$` / `@` pickers:
 *
 *  - `$skill`  → `SkillsLoader.get_triggered_skills()` / `load_skill()`, which
 *    is guarded by `_safe_name()` (rejects `..` / `\\`) and `validate_file_path()`
 *    (`src/kiro_crew/skills.py`).
 *  - `@prompt` → `_expand_prompt_mention()` on the submit path
 *    (`src/kiro_crew/dashboard/chat_runner.py:784`, consumed at lines 999/1201).
 *
 * Those resolvers already apply `redact_credentials()` / `redact_exfiltration_urls()`.
 * Because the FE only ever emits a token string, there is no new untrusted
 * input sink here and no filesystem access from user-controlled values.
 */

/** The two ways an invokable token can reach a chat. */
export interface InvokableTokenSinks {
  /** Insert the token into the active session's composer. */
  insertToken: (token: string) => void
  /** Open a new session and seed its composer with the token. */
  newSessionWithToken: (token: string) => void
}

/**
 * Pure §2 Enter rule for an invokable (Skill / Prompt) token. Returns the
 * callback that primary Enter should run:
 *
 *  - active chat present → insert the token into the current composer
 *  - no active chat      → open a new session seeded with the token
 *
 * No React, no I/O — exported standalone so the matrix decision is
 * unit-testable without mounting a provider or the React tree.
 */
export function resolveInvokableEnter(
  hasActiveChat: boolean,
  token: string,
  sinks: InvokableTokenSinks,
): () => void {
  return hasActiveChat
    ? () => sinks.insertToken(token)
    : () => sinks.newSessionWithToken(token)
}

/**
 * Live palette actions wired to the chat store + router. Providers call this in
 * their hook and use it to build their result activations per the §2 matrix.
 *
 * `newSessionWithToken` seeds `pendingInput` only after `createChatForView`
 * reports that the new session took the view, so the token lands in the *new*
 * session's composer and never in one the user switched to meanwhile.
 */
export interface PaletteActions {
  /** Whether a chat session is currently active. */
  hasActiveChat: boolean
  /** Join a token to the active chat's draft (`keepInComposer`). */
  insertToken: (token: string) => void
  /** Open a new session and seed its composer with the token. */
  newSessionWithToken: (token: string) => void
  /**
   * Primary-Enter convenience: insert into the active chat, or open a new
   * session when there is none. Thin wrapper over {@link resolveInvokableEnter}
   * so providers don't re-implement the matrix branch.
   */
  enterInsertOrNewSession: (token: string) => void
  /** Navigate to an in-app route (open / preview surfaces). */
  /** False when a leave guard kept the page on screen. */
  navigate: (route: string) => boolean
}

export function usePaletteActions(): PaletteActions {
  const dispatch = useAppDispatch()
  const store = useAppStore()
  const navigate: NavigateFunction = useNavigate()
  // The palette jumps between whole pages, so it destroys an unsaved draft on
  // the page it leaves exactly as the global sidebar does — and it is a headline
  // affordance, one keystroke from anywhere. One ask here covers every palette
  // consumer, because they all navigate through the single delegate returned
  // below rather than calling `navigate` themselves.
  const mayLeave = useMayLeaveForNavigation()
  const isCurrentUrl = useIsCurrentUrl()
  // The create can take seconds, so its navigate asks when it runs.
  const askingNavigate = useAskingNavigate()
  const hasActiveChat = useAppSelector((s) => s.chat.activeSlot !== null)

  const { mutate: doCreateSlot } = useMutation({
    mutationFn: () => createChatForView(dispatch, store.getState, { defaultFolder: true, crewModeDefault: true, previousProject: true }),
    // The palette has already closed by the time this settles, so the failure
    // goes to the shell notice.
    onError: (err: unknown) => reportCreateFailure(dispatch, err),
  })

  // Joins the token to what the composer already holds (or the chat's stored
  // draft); a `pendingInput` seed would replace the unsent text. `@prompt` and
  // `@knowledge` work only at the start of a message, so they go in front of the
  // draft; `$skill` works anywhere and goes after it. When the browser refuses
  // the draft write, the seed carries the unsent text with the token.
  const insertToken = useCallback((token: string) => {
    const slot = store.getState().chat.activeSlot
    if (!slot) { dispatch(setPendingInput(token)); return }
    const place = token.startsWith('@') ? 'first' : 'after'
    if (keepInComposer(slot, token, place) === 'lost') dispatch(setPendingInput(joinDraft(place, loadDrafts()[slot], token)))
  }, [dispatch, store])

  const newSessionWithToken = useCallback((token: string) => {
    doCreateSlot(undefined, {
      // `pendingInput` belongs to whichever composer is mounted. If the user
      // moved to another session or page during the create, it would land in
      // that session's composer, so the token is staged only when the new
      // session is the one on screen, and not when the page the user stayed
      // on refused to be left.
      onSuccess: (view) => { if (showCreatedChat(view, askingNavigate)) dispatch(setPendingInput(token)) },
    })
  }, [doCreateSlot, dispatch, askingNavigate])

  return useMemo<PaletteActions>(() => ({
    hasActiveChat,
    insertToken,
    newSessionWithToken,
    enterInsertOrNewSession: (token: string) =>
      resolveInvokableEnter(hasActiveChat, token, { insertToken, newSessionWithToken })(),
    navigate: (route: string) => {
      // A jump to where we already are unmounts nothing, so it must not ask.
      const asked = !isCurrentUrl(route)
      // `leaveGranted` (the guide's `enter` and the rail's `NavItem` write the
      // same mark): the guards were asked in this step, so a page that stays
      // mounted through the jump and acts on it must not ask again.
      const go = () => navigate(route, asked ? { state: { leaveGranted: true } } : undefined)
      // A confirmed discard in the page's own dialog finishes the jump.
      if (asked && !mayLeave(go)) return false
      go()
      return true
    },
  }), [hasActiveChat, insertToken, newSessionWithToken, navigate, mayLeave, isCurrentUrl])
}
