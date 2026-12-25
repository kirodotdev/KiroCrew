/** Model-id helpers shared by every surface that displays a slot's model.
 *
 *  The picker's list and the slot's pinned model come from two different places
 *  (`GET /api/models` vs. the slots payload), so they can disagree — most
 *  visibly after a plan downgrade, where the slot stays pinned to a premium
 *  model the account can no longer run. The backend withholds such a model at
 *  spawn and runs the session on its own default, so displaying the pin would
 *  name a model no turn will use. The slots payload carries the backend's own
 *  verdict for that case (`model_withheld`), so the answer is read rather than
 *  cross-referenced out of the two lists; list membership is only the fallback
 *  for a slot that has no verdict yet.
 */

import { canonicalKey } from '../providers/modelRegistry'

/** Canonical key for comparing model ids across spelling variants.
 *
 *  Mirrors `_normalize_model_key` in `dashboard/handlers/agents.py`: both route
 *  a model id through the shared canonical registry (`model_registry.json`) so
 *  "same model?" has ONE definition across the dashboard (picker, slot display,
 *  and the #5306 subagent downgrade flag).
 *
 *  Resolution order:
 *  1. `auto`/`default`/unset -> the `auto` sentinel (both mean "let the backend
 *     pick"); an empty id stays `''` (no pin, distinct from Auto).
 *  2. Registry canonical key: a canonical key, a registry alias, or a
 *     claude_code provider id — with or without a region/vendor routing prefix
 *     (`us.anthropic.…`, `global.anthropic.…`) — folds to its canonical key.
 *     This is what makes an alias and its provider-prefixed canonical id equal
 *     (`us.anthropic.claude-opus-4-8[1m]` ≡ `claude-opus-4.8` -> `opus-4.8-1m`)
 *     while keeping DISTINCT registry entries distinct — notably the advertised
 *     dashed `claude-opus-4-8` (200K, `opus-4.8`) does NOT fold onto dotted
 *     `claude-opus-4.8` (1M, `opus-4.8-1m`); the old dot->dash fold conflated
 *     those two genuinely different context-window models (#5339).
 *  3. Fallback for an id the registry does not list (GPT/DeepSeek/Qwen, future
 *     models, operator-typed ids): the historical lossless fold — trim,
 *     lowercase, `.`->`-` — so behavior is identity-preserving off the
 *     registered set, matching the backend's pass-through contract.
 */
export function normalizeModelKey(name: string): string {
  const stringFold = (name || '').trim().toLowerCase().replace(/\./g, '-')
  if (!stringFold) return ''
  if (stringFold === 'default' || stringFold === 'auto') return 'auto'
  const canonical = canonicalKey(name)
  if (canonical !== null) return canonical
  return stringFold
}

/** The model id to DISPLAY for a slot pinned to `pinned`.
 *
 *  `withheld` is the backend's OWN verdict for this pin, carried in the slots
 *  payload (`model_withheld`), and it wins whenever it exists: it was computed
 *  at spawn against the live session's advertised list — the same list the
 *  withhold itself is applied from — so it answers "will a turn use this pin?"
 *  directly. `true` -> `auto`, `false` -> the pin. Inferring the answer from
 *  picker-list membership instead made every filter applied to `/api/models` an
 *  entitlement signal: deprecated ids are dropped there BEFORE the entitlement
 *  narrowing, so a deprecated-but-runnable pin had no row to match and read as
 *  `auto` (#1819).
 *
 *  `null`/`undefined` is the third state — no verdict yet (no session has
 *  advertised a comparable list for this pin) — and it must fail open, so it
 *  falls back to the list-membership heuristic below. Unknown is not denied.
 *
 *  Without a verdict: returns `'auto'` when the pin is absent from `models`,
 *  since the picker's list is narrowed to what the live session says the account
 *  can run.
 *
 *  `degraded` is the authority on whether the list can be trusted, and it must
 *  come from `useModelsUnconfirmed(providerId)` (a failed or a cold answer) —
 *  NOT from the list's shape. A cached multi-row list served while
 *  `/api/models` is failing looks perfectly healthy by length while being
 *  arbitrarily stale, so length alone would relabel a pin
 *  the account has (re)gained access to. When `degraded` is true the pin is
 *  returned untouched: entitlement unknown is not entitlement denied. It gates
 *  the heuristic only — a verdict does not come from that list, so a stale list
 *  says nothing about it.
 *
 *  `effective` is the id the live session resolved to, and it is consulted ONLY
 *  when everything above lands on `auto`. `auto` is the truthful answer for a
 *  slot that inherits (no pin, or a withheld one) but it names nothing a user
 *  can recognise, while the session is running one specific model. So that one
 *  case is replaced by the model's own picker row — an id the list does not
 *  carry stays `auto`, since a chip matching no row is worse than the honest
 *  sentinel. Every other answer is returned untouched.
 *
 *  This is a DISPLAY decision only. Never feed the result into a write — a
 *  lossy label must not become persisted state (see ChatPage's pin-to-agent
 *  row, which writes the slot's real model).
 */
export function displayModel(
  pinned: string,
  models: { name: string }[],
  degraded = false,
  withheld: boolean | null | undefined = null,
  effective = '',
  pinRow = '',
): string {
  const shown = displayPinnedModel(pinned, models, degraded, withheld, pinRow)
  if (shown !== 'auto') return shown
  const inherited = normalizeModelKey(effective)
  if (!inherited || inherited === 'auto') return shown
  const row = models.find(m => m.name === effective) ?? models.find(m => normalizeModelKey(m.name) === inherited)
  return row ? row.name : shown
}

/** The pin-only half of `displayModel`: what the PIN alone says to display.
 *
 *  Split out so the inherited-model substitution above is a single post-step on
 *  one answer (`auto`) rather than a branch inside each verdict path, and so a
 *  caller that must judge the PIN itself — the pin-to-agent row, through
 *  `pinIsWithheld` — can still get the unsubstituted answer.
 */
function displayPinnedModel(
  pinned: string,
  models: { name: string }[],
  degraded: boolean,
  withheld: boolean | null | undefined,
  pinRow = '',
): string {
  // `pin_row`: the row the backend's own fold names for a pick stored in another
  // spelling. While THIS list has that row, the pick reads exactly as that row.
  if (pinRow && models.some(m => m.name === pinRow)) pinned = pinRow
  const key = normalizeModelKey(pinned)
  if (!key || key === 'auto') return 'auto'
  if (withheld === true) return 'auto'
  // Return the LIST's spelling of the match, not the caller's. Matching is
  // normalized (dotted vs dashed, case) but `ModelDropdownList` highlights on
  // exact `activeModel === m.name`, so handing back the raw pin would show a
  // model in the chip that checks no row — e.g. a config pin `claude-opus-4.8`
  // against an advertised `claude-opus-4-8`. An exact id match wins first,
  // because two distinct advertised ids can share one normalized key (e.g.
  // `fable` and `claude-fable-5`), and the first normalized match would check
  // the wrong row.
  const match = models.find(m => m.name === pinned) ?? models.find(m => normalizeModelKey(m.name) === key)
  // Verdict says runnable: show it even when the list omits the row. There is no
  // row to highlight in that case, which is inherent — a filtered-out model
  // cannot be a picker row — and naming the user's actual pin beats naming
  // `auto`, which no turn will run either.
  if (withheld === false) return match ? match.name : pinned
  if (degraded || models.length === 0) return pinned
  return match ? match.name : 'auto'
}

/** True when a real model is pinned but display fell back to `auto` — i.e. the
 *  backend withholds it and no turn will use it.
 *
 *  Deliberately NOT `shown !== pinned`: `displayModel` returns the list's
 *  spelling, so a config pin of `claude-opus-4.8` against an advertised
 *  `claude-opus-4-8` differs as a string while naming the same model. Comparing
 *  normalized keys against `auto` states the condition directly instead of
 *  inferring it from inequality.
 */
export function pinIsWithheld(pinned: string, shown: string): boolean {
  const key = normalizeModelKey(pinned)
  // An unset pin normalizes to '' rather than 'auto', so it needs its own guard:
  // without it "nothing pinned" would read as withheld and disable the row.
  if (!key || key === 'auto') return false
  return normalizeModelKey(shown) === 'auto'
}

/** The marker the composer chip puts beside the model it names.
 *
 *  `agent` when the slot has no model of its own and the chip names the model
 *  its agent sets: `agentModel` is that model (the agent's crew pin, template
 *  setting or template file answered the resolver), `''` when the agent sets
 *  none. A served model other than it is a substitute and takes no `agent`.
 *  `default` only when that model IS the Settings default and the slot takes it
 *  from there: the session was served it (not over an agent's own pin), or a
 *  slot with no model of its own resolved to it through an agent that pins
 *  nothing. `auto` when the session was served a different model for a slot
 *  that picked Auto or holds a withheld pin, i.e. a model chosen for the user.
 *  No marker otherwise: a pin, or a default this surface cannot see (`null`).
 *
 *  `shown` / `pinShown` are `displayModel` with and without `served_model`.
 */
export function modelChipMarker(
  slotModel: string,
  shown: string,
  pinShown: string,
  settingsDefault: string | null,
  agentPinned = false,
  agentModel = '',
): 'auto' | 'default' | 'agent' | null {
  const key = normalizeModelKey(shown)
  if (!key || key === 'auto') return null
  const slotKey = normalizeModelKey(slotModel)
  if (!slotKey && agentModel && key === normalizeModelKey(agentModel)) return 'agent'
  if (settingsDefault === null) return null
  const isDefault = !!settingsDefault && normalizeModelKey(settingsDefault) === key
  if (key !== normalizeModelKey(pinShown)) {
    if (isDefault && (slotKey || !agentPinned || normalizeModelKey(pinShown) === 'auto')) return 'default'
    return slotKey ? 'auto' : null
  }
  return !slotKey && !agentPinned && isDefault ? 'default' : null
}
