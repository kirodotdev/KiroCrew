---
title: Decision models an edition adds
summary: "An edition can add decision models to the Decision model list through the `decision_models` platform slot; the owner picks one and gives consent for its address. On main since [#47485](https://github.com/kirodotdev/KiroCrew/pull/47485)."
status: implemented
author: saisrinivas26
created: 2026-12-04
last-audited: 2026-12-08
audited-at: e082b5db19
doc-pr: 47484
implementation-prs: [47485]
tracking-issues: [47435]
supersedes: []
superseded-by: []
---
# RFC: Decision models an edition adds

- Status: implemented. The document was approved by a maintainer (bolichen97) and merged on 2026-12-08, and the design is on main at `e082b5db19`: the `decision_models` platform slot with an empty default registry (`src/kiro_crew/decision_models.py`, `platform/context.py`), the `edition://<id>` address the pick writes (`dashboard/handlers/decisions_entries.py`), and the gate that reads the entry's provider on each decision (`decisions/provider.py`, `decisions/gate.py`). Answers [#47435](https://github.com/kirodotdev/KiroCrew/issues/47435). The numbers below were measured on the working branch before it merged.
- Created: 2026-12-04

## Summary

The Decision model list in Settings holds the built-in models only. This RFC adds one platform slot, `decision_models`. An edition registers entries on it, and each entry becomes one more model in that list. The default registry is empty, so a standalone install does not change.

## Motivation

### Current state (measured at `c118aae124`)

Paths are under `src/kiro_crew/` unless they start with `website/`.

- The decision providers are a closed table: `_REGISTRY` in `decisions/provider.py`. That module's docstring says: "a closed table, not a plug-in hook".
- `PUT /api/decisions/provider` is `api_decisions_provider_put` in `dashboard/handlers/decisions.py`. It is owner-only: its first step is `_deny_non_owner`. It takes `jev`, `none`, a local preset id or `sagemaker`. Any other body is a `400` with the code `decisions_provider_invalid_body` (`_CODE_PROVIDER_INVALID_BODY`).
- The picker, `DecisionsProviderPicker.tsx` under `website/src/pages/settings/`, draws one `radiogroup` with a fixed set of options. Only the local presets come from the server (`presets.map`).
- Consent is bound to one address: `permits(endpoint, state)` in `decisions/consent.py`.
- The fleet policy's `providers` list knows a fixed set of ids: `provider_ids()` in `decisions/capability.py`.
- The speech slot already lets an edition add speech providers: the `speech` field of `PlatformContext` in `platform/context.py`. It is the nearest precedent.
- No name `decision_models` or `DecisionModelEntry` exists under `src/kiro_crew/` (a search finds 0 lines).

### Problems

1. An edition that has its own decision model cannot offer it to an owner. Without a slot, such an edition would have to replace a factory in the closed table at run time. That would be a patch, not a contract, and a core change could undo it with no error.
2. Such a patch would have no place in Settings. The owner could not see the model, could not pick it, and would give no consent for it by name.
3. The fleet policy has no id for such a model, so an administrator cannot allow or refuse it.

## Goals

1. An edition can add a decision model with an id, the text the list shows, a place in the list, a provider and a check.
2. The owner picks it in the same list, through the same owner-only, audited route.
3. The owner gives consent for that model by its own address. No consent for another model carries over.
4. The fleet policy governs it with the parts it already has: the capability row and the `providers`, `endpoints` and `models` lists.
5. A standalone install behaves as it does today.

## Non-goals

- Opening `_REGISTRY`. It stays a closed table for the built-in providers.
- Loading code from a config string. Config can select a registered entry. It cannot load one.
- Images and Box questions for an entry. An entry gets text questions only.
- A background check that runs with no owner action (see Alternatives).

## Design

### One slot, one entry type

`PlatformContext.decision_models` holds a registry with one method, `entries()`. One `DecisionModelEntry` has these fields.

| Field | Meaning |
|---|---|
| `id` | A lowercase slug. The route takes it as `preset`. A policy names it in the `providers` list |
| `label`, `description` | The name in the list and the line under it |
| `consent_text` | What the entry sends, and where |
| `position` | `first` (above the built-in models) or `last` (after them, before "No model") |
| `policy_endpoint` | The `https://` address of the host that a decision reaches |
| `model`, `timeout_ms` | The model id and the time limit. `timeout_ms` is at most 5,000, the limit of the slowest built-in model |
| `provider` | A factory: `provider(provider_config, model)` |
| `check` | An async function that says if the list offers the entry now |

Boot refuses a registry whose entry takes a built-in id, repeats an id, or names no `https://` host. The default registry registers nothing.

### The address and consent

A pick writes the address `edition://<id>` into `decisions.provider.endpoint`. The route builds it from the registered id and takes no other field from the body. The consent record is bound to an address already, so the owner must give consent for this address. An `edition://` address with no registered entry gets nothing.

### The check has three states

| State | In the list | Can be picked |
|---|---|---|
| `offered` | Shown | Yes |
| `unavailable` | Shown, greyed, with the entry's reason line and at most one sign-in action | No |
| `hidden` | Not shown | No |

A check that raises, cancels itself, or takes longer than 3 seconds counts as `hidden`. The core runs a check only on an owner's action in the Decisions settings. There are three such actions: the settings read, the pick of that entry, and a consent write that turns consent on for that entry. It never runs a check for a decision or at start.

### The fleet policy comes first

The core asks the policy before it runs any check. The list shows an entry that the policy refuses greyed, with the administrator's line, like every other refused model. Its check does not run, and the server refuses the pick. A known property follows: an entry that its edition would hide is still listed when the fleet policy refuses it. The core has no answer from the check at that point, and one rule for every refused model is simpler than a special case.

The host that an entry names is that entry's alone, in each process whose platform context registers the entry. There, an address written by hand on that host gets nothing. The core does not build its own client for it and records no consent for it. So a fleet can allow exactly one entry with three allow-list lines: its id, its host and its model. The rule reads the entries through the full platform context, so it also holds in a process that installed no context. When that read fails, the core stops every hand-written address that leaves the machine.

The rule has two exceptions.

1. **A loopback host.** An entry whose host is a loopback address shares that address with the built-in local models. The rule does not stop a loopback address.
2. **A process with the policy-only context.** A process that runs no boot gets the edition's policy parts and the public default for every other part. A spawned app backend installs that context. The MCP gateway daemon applies it to one sandbox wrap. That context has the fleet policy and no entry. So the rule stops nothing there, and the policy still allows the host. The entry itself is not usable there. This RFC keeps `decision_models` out of the policy parts on purpose. With it, an entry would be usable in a process where every other part of its edition is the public default.

On the working branch, four things stand between a hand-written address on the entry's host and a send in such a process.

- No module of the backend SDK or of the MCP gateway package imports the decision gate.
- The gate needs a consent for that exact address. The consent route refuses one in a process whose context registers the entry.
- The config file must name the address. The provider route writes no hand-written address.
- An LTS build refuses every hand-written address in code.

App code that imports the gate in such a process has only the consent and the config in its way. A test pins this behaviour, so a later change to it shows as a failed test.

### The provider is the gate on each decision

The core keeps the last answer of each check in memory, with its time. A not-available answer stops the entry for at most 10 minutes, or until a later check says `offered`. After a restart, and after those 10 minutes, the core has no answer. The pick then stands under its consent and the fleet policy, and the entry's provider decides.

The core calls `ask(state, questions, call=DecisionCall(point, time_left_s))`. The provider gets the decision point's name and the time that remains. That time starts from `timeout_ms` in the config file or from a caller's shorter wait. The pick writes the entry's own `timeout_ms`. Another writer of the file can set more, as for a built-in model.

A decision can end without an answer in three ways, and the decision row tells them apart.

| How the call ends | The row's `error` |
|---|---|
| The provider raises `DecisionRefused(reason)` with one short reason word | `refused:<reason>` |
| The time left ends (the core cancels `ask`), or the provider raises `TimeoutError` | `timeout` |
| The provider raises any other exception | `provider` |

In each case the decision uses the built-in rule. The log line holds the exception's class only. A warm-up is not a decision. The core builds the provider and awaits its `warm()`, if it has one, with no decision point and no time left.

### Drawbacks

1. **The host rule costs a context read on each decision that it applies to.** With an installed context and nothing registered that is an attribute read: 3 to 4 microseconds on the working branch. With an entry registered the rule also parses the address, which this RFC did not measure. A process with no installed context is different. On a standalone host the first such decision composes the default context once (about 9 to 12 ms measured), and the later ones read it. On a host whose profile is an edition's, `current_context()` composes nothing: it loads the config, reads the entry points and raises, on each call. That cost about 8 to 9 ms on each decision, measured as the median of 200 calls with an empty config file. A real config file is larger, so the number is a low one. It reaches a decision whose address is a `sagemaker://` address, a loopback address (the local models) or an address written by hand. It does not reach the hosted default or "No model": the rule answers those before any read. In that state the gate refuses the decision in any case, because the policy read fails closed in the same way. So the rule adds the cost to a decision that sends nothing. As far as the author read the code, no process of the core asks a decision without a boot. A test, a script, or a process of an edition that does not boot can. The times in this item were measured on one development machine, with the working branch on an earlier base, `8ca4ea31a2`.
2. **A provider that refuses still reads as enabled.** See open question 2.
3. **The answers of a check are per process.** See open question 3.
4. **The host rule does not hold in a process with the policy-only context.** See the second exception under "The fleet policy comes first".

## Migration plan

Four pull requests after this RFC. Each one is dark until the next. No phase waits for an open question.

| Phase | Change | Exit criteria |
|---|---|---|
| 1. Contract | The slot, the entry types, the default registry, boot validation, and the shared check helpers that the speech module also uses. No behaviour | (a) The default context's `decision_models.entries()` is `()`. (b) Boot raises `PlatformCompositionError` for an entry with a built-in id, a repeated id, a `policy_endpoint` that is not `https://`, or a `timeout_ms` above 5,000. (c) A process that boots with a registry of one entry imports no module of the `decisions` package. (d) The speech test files pass with no edit |
| 2. Gate and policy | The address, the entry's provider spec, its policy id, the stop and its 10-minute limit, the host rule, the provider call and the three rows. No route can write the address yet | (a) A decision for a registered, allowed entry with consent calls the entry's provider. The call holds the point's name and a time left that is above 0 and not above the limit. (b) An `edition://` address with no entry sends nothing and builds no client. (c) The row reads `refused:<reason>`, `timeout` or `provider` for the three endings. (d) Each policy part that refuses the entry sends nothing. (e) In a process whose context registers the entry, a hand-written address on the entry's host sends nothing. The same holds with no installed context when the full context registers the entry. In a process with the policy-only context the rule stops nothing, and a test pins that. (f) A not-available answer stops the entry until the clock passes 10 minutes. (g) `PUT /api/decisions/provider` with a registered id is still a `400` |
| 3. Routes | The settings read (policy first), the pick, the consent write | (a) The read lists an `offered` entry, lists an `unavailable` one with its reason and action, and has no row for a `hidden` one. (b) The pick of an `offered` entry writes `edition://<id>` with the entry's model and time limit. The pick of another state is a `409` and writes nothing. (c) For an entry that the policy refuses, the pick is a `403` and the check ran 0 times. (d) A consent write turns consent on only when the check says `offered`. (e) With nothing registered, the replies equal main's for the 33 recorded values of "Backward compatibility" |
| 4. Picker | The list rows, three new strings in 12 languages, screenshots, and the real-machine check with a small sample companion that registers one neutral entry | (a) The picker's tests show a row for `offered`, a greyed row with the reason and one button for `unavailable`, and no row for `hidden`. (b) A build that offers no Kiro sign-in draws no sign-in button. (c) The string check passes for every catalog. (d) On a real machine with the sample companion, an owner picks the entry, gives consent, and the sample provider answers one decision. The pull request has the screenshots |

## Backward compatibility

- With nothing registered, the working branch gives the same replies as main at `c118aae124` for 33 recorded values when the policy refuses decisions. When the policy allows them, 28 of 33 are the same. The 5 that differ all belong to one case: an `edition://` address written into the config by hand on an install with no edition. Before, the core built its own client for that address and the decision failed. After, the core builds nothing and refuses consent for that address. The change only narrows.
- `CONTRACT_VERSION` stays at 1, as for the speech slot.
- No persisted format changes. A `git revert` undoes the change. An `edition://` address left in a config then reads as a hand-written address again.

## Security considerations

- **A new destination for conversation text.** This is why the change needs an RFC. The owner's consent names the entry's own address, and the list shows the entry's own line on what it sends and where.
- **Who can pick.** The owner only. The owner check is the first step of both routes, as today.
- **What the body can set.** Nothing. The address, model and time limit come from the registered entry. The gate uses the entry's model also when a config file names another one.
- **Fail closed.** An unknown id is a `400`. A check that fails is `hidden`. A policy that cannot be read denies. An address with no entry gets nothing.
- **No decision text in logs.** The core logs a check's failure and a provider's refusal by class. A reason word must be a slug of at most 32 characters, or the row reads `refused:unspecified`. The word is one that the provider chose. The core cannot know where the provider took it from, so the contract tells the provider not to take it from the decision.
- **The residual risk.** An edition's provider that never refuses sends under consent and policy alone. The edition's code runs in the same process as the core, so the core cannot prevent that. The contract states the duty.

## Alternatives considered

1. **Open `_REGISTRY` to editions.** Rejected. The table names every destination that the core itself sends to, and a reviewer reads it beside the gate.
2. **Send nothing until a check answered in this process.** Rejected. Every restart would stop the model until the owner opens Settings.
3. **Let the core start a check in the background when its answer is missing or old.** Not in this RFC. A check would then run with no owner action, so it must be cheap. It would remove the 10-minute limit and the per-process gap. It can come later with no contract change.
4. **Hide an entry that the policy refuses.** Rejected, for the reason under "The fleet policy comes first".

## Open questions

1. Does the sign-in action need a destination? Today `login` means the Kiro account page, and the owner comes back to Decisions without help. The speech slot has the same open point.
2. A provider that refuses still reads as enabled, so a caller builds its state for each decision and each refusal writes one row. Is a cheaper "not now" signal worth a second method?
3. The answers of a check are per process. Is that acceptable for every decision point, or does one of them run in a process that never serves the settings read?
4. The entry's text is in one language. Should an entry be able to give a text per language?
