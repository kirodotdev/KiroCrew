---
title: The small-model lane for model.route, and who may arm it
summary: "Nothing on main. Answers [#15507](https://github.com/kirodotdev/KiroCrew/issues/15507) (`tier:T3`, parked); acceptance requested from a maintainer. Built in the open [#17132](https://github.com/kirodotdev/KiroCrew/pull/17132), verified at its head `d9642bc57c`: `LANE_POINTS` and `owner_switch_on` in `decisions/gate.py` gate the small-model lane for `model.route`, and main at `9f1a816654` has no `decisions.model_route_judge` section."
status: draft
author: smeyffret, with Kiro Crew
created: 2026-12-24
last-audited: 2026-12-25
audited-at: d9642bc57c
doc-pr: null
implementation-prs: [17132]
tracking-issues: [15507]
supersedes: []
superseded-by: []
---

# RFC: The small-model lane for model.route, and who may arm it

**Status:** draft. Nothing is on main. The code this document describes is in the open pull request [#17132](https://github.com/kirodotdev/KiroCrew/pull/17132), checked at its head `d9642bc57c` (2026-12-25). Main at `9f1a816654` has no `decisions.model_route_judge` section, and `decide` in `src/kiro_crew/decisions/gate.py` uses the small model only for `nudge.wake`. Answers [#15507](https://github.com/kirodotdev/KiroCrew/issues/15507) (`tier:T3`, parked). Acceptance is a maintainer's sign-off on #15507.

## Summary

`model.route` rates each chat turn simple, medium or complex, and the owner's tier map picks the model for that tier. On main, only the decision model (hosted Jev, a local preset or SageMaker) can give the rating. This RFC lets one more judge give it: a tool-less text call (retried once on a failure) to the small model on the provider the session already uses. That lane answers only on an act of the owner. It never answers on the shipped default.

**Decision asked of the maintainer:** accept the authority rule in section 3.2, the known limits in section 4, and the three security decisions in section 5. With that, #17132 can merge after its other review items.

## 1. Problem

### Current state on main

- `model.route` (`src/kiro_crew/decisions/points/model_route.py`, spec `docs/system-specs/modules/decisions.md` section 11) asks one question with three options. The tier map `decisions.model_route` maps each tier to a model id.
- `decide` in `src/kiro_crew/decisions/gate.py` sends every point except `nudge.wake` (`JUDGE_POINT`) to the decision model. The small-model lane (`src/kiro_crew/decisions/impl_llm.py`, provider `PROVIDER_SESSION_LLM` in `src/kiro_crew/decisions/provider.py`) serves only the wake judge.
- The no-egress path for everyone else is a local System One preset. It needs 6 to 15 GB of spare RAM, a download, and a fleet that permits `capabilities.decisions_local`.

### The problem

An owner with no usable decision-model endpoint (no TypeSafe (Jev) key, no host that can run a local preset, and no SageMaker endpoint) cannot route turns at all. #15507 asks for the small model as a second judge. A [+1 on the issue](https://github.com/kirodotdev/KiroCrew/issues/15507#issuecomment-7878951338) comes from a user of OpenCode with OpenRouter who has no TypeSafe key. That user wants cheap models on easy turns and a stronger one on planning turns.

The wake judge's rule for its small-model lane does not carry over. The wake judge can only omit a wake, so its worst case is one late turn. A routed turn can run on a dearer model. The knob that picks the lane lives in `config.json`, which an agent can write. If that knob alone armed the lane, nobody's act would stand behind a model call in front of every turn.

## 2. Goals and non-goals

Goals:

- A host with no decision model can route turns on the small model.
- The lane answers only when the owner acted to allow it.
- The shipped install makes no extra model call per turn.

Non-goals:

- A change to the tier map `decisions.model_route`, its type or its path.
- A new consent scope for `model.route`.
- A change to how `nudge.wake` picks its lane or its authority.
- Sticky routing, or any cap on how often a chat switches models.

## 3. Design

### 3.1 The knob

A new sibling section `decisions.model_route_judge` has one key, `provider`, with the values `auto`, `jev` and `llm` (`ModelRouteJudgeConfig` in `src/kiro_crew/config/sections_decisions.py`). An unknown word reads as `auto`. The small-model lane asks with the background role's model, so the section has no model key. It is a sibling and not a key in the tier map, because the tier map is a `{tier: model_id}` map and a `provider` key there would read as a fourth tier.

The gate reads both two-lane points from one table, `LANE_POINTS` in `src/kiro_crew/decisions/gate.py`. The `model.route` row sets `llm_owner_gated` and `llm_memory_gate`. The `nudge.wake` row sets neither, so the judge keeps its rule.

### 3.2 When the small-model lane answers

The lane answers `model.route` only when all five conditions hold. `_lane_authority` in `src/kiro_crew/decisions/gate.py` checks the first four, and the runner checks the fifth.

| Condition | Where the code reads it | Why |
|---|---|---|
| `decisions.model_route_judge.provider` is pinned to `llm`. | `point_lane` | It names the lane. `config.json` is agent-writable, so it is not enough alone. |
| The Decisions switch is on and a decision model is chosen. | `owner_switch_on`: the keystone's `enabled: true` in `decisions_consent.json`, and an endpoint other than `ENDPOINT_NONE` | The keystone is the one owner-only bit the seam has. `src/kiro_crew/sandbox_leaves.py` mounts it read-only in the sandbox. The gate reads it as the owner's act, not as consent to a destination. "No model" turns the lane off. |
| The fleet ceiling `capabilities.decisions` allows the seam. | `_capability_denied` | The lane pays the governed probe itself, as the judge's lane does. |
| Every request scope the call carries is consented. | `_request_scopes_consented` | An unpinned sub-agent start carries `tool_args`. A scope names a kind of content, so it binds on this lane too. |
| The background session runs the asking session's backend. | `build_session_runner` and `JudgeSource.backend` in `src/kiro_crew/decisions/impl_llm.py`, with `known_backend` in `src/kiro_crew/llm_helpers_parts/model_fallback.py` | The excerpt goes only to the provider the session already uses. |

When the runner cannot meet the fifth condition, it refuses with one of these words, and the turn keeps its model:

- `refused:backend-mismatch`: the asking backend differs from the background backend or from the acquired handle's backend.
- `refused:backend-unknown`: the asking backend cannot be read.
- `refused:no-shared-runtime`: the backend has no shared background runtime (kiro-cli, KAS and codex have one). The runner refuses before it opens a session.
- `refused:memory-critical`: host memory is critical. The runner refuses before it acquires a session.

The gate does not retry a refusal.

### 3.3 `auto` never falls to the small model

`auto` resolves to the decision model when that lane is armed. For `model.route`, `auto` otherwise stays on the decision-model lane, which then refuses (`point_lane`, `llm_owner_gated`). The wake judge falls to the small model in that case. `model.route` does not, because an owner who named no lane did not choose the small model. A pinned `jev` with no consent also refuses.

### 3.4 What is sent, and to whom

The lane sends the same message excerpt and the history under the same consented budget that the decision-model lane sends. The prompt is built from the same `Question`: one `Choice` over the three tiers with their descriptions and `TIER_ASYMMETRY`. It goes as a tool-less call on the `kirocrew-lite` agent to the model provider the owner's sessions already use. The lane adds no destination and no kind of data.

### 3.5 The cost of each routed turn

The turn waits for the answer before its prompt is sent. The wait is bounded by `provider.timeout_ms`, clamped into `SESSION_LLM_TIMEOUT_WINDOW` in `src/kiro_crew/decisions/provider.py`: 8 to 60 seconds. A local preset answers in 0.2 to 2.4 seconds. A timeout writes a `timeout` row, and the turn runs on the model it was already on. Each routed turn also costs one small model call, or two when the first fails: `decide` in `src/kiro_crew/decisions/gate.py` retries the small-model lane once inside the same budget, and never retries a refusal.

### 3.6 Sampling

Sampling is per session. `in_bucket` in `src/kiro_crew/decisions/gate.py` hashes the session key against `decisions.bucket`, a percentage. A session outside the sample is not routed on either lane: the gate refuses it, and its turns keep their own model, as on main's decision-model lane. The chat picker does not check the sample; it offers routing on the row status alone.

### 3.7 What the owner sees

- The `model.route` panel on the Decisions card gets one picker, "Which judge rates the turn", under the three tier pickers. Its options are "Decision model (default)" and "Small model on your provider". Its description says both judges need the Decisions switch.
- The `model.route` row reads "Your model provider decides" when the small-model lane can answer. It reads "Off" when it cannot. It reads "Not allowed" when the administrator's policy refuses the point, the word main's [#56448](https://github.com/kirodotdev/KiroCrew/pull/56448) added.
- While the row's lane is `llm`, a note shows in the panel and beside the main switch: "The message goes only to your sessions' model provider. Sessions on another agent backend are not routed."
- The chat model picker offers "Auto (small model)" only when two things hold. The row is active on the small-model lane. The chat's backend matches the row's background backend. On the decision-model lane it keeps main's "Auto (decision model)".
- The turn's strip names the judge: "The small model: simple", and "Judged by The small model" when expanded.
- Every row `model.route` writes carries `lane`, so a small-model timeout does not read as a decision-model timeout. `nudge.wake` rows are unchanged.

The tier map still bounds every outcome. The lane changes who answers the tier question, never which models a turn can run on.

## 4. Known limits

- **The switch is shared.** The Decisions switch needs a decision model chosen, and turning it on records consent to that address. That also turns on the other decision points for the address. A host with no Jev key that turns the switch on to use this lane then logs `provider` errors on those other points. When the chosen decision model is hosted Jev, nothing is sent to that address: with no key, the hosted Jev client raises `no api key configured` before any request (`src/kiro_crew/decisions/impl_systemone.py`). A SageMaker endpoint is different: `SageMakerOracle.ask` (`src/kiro_crew/decisions/impl_sagemaker.py`) calls `invoke_endpoint` with the host's AWS credentials and needs no Jev key, so an owner with a working SageMaker endpoint selected does send decision payloads there. Changing the consent rule is out of scope for #17132.
- **The picker hides the decision-model entry while a preset starts.** The chat offers "Auto (decision model)" only while the `model.route` row is active. So the entry is hidden while a chosen local preset still downloads or starts. On main the entry showed, and the gate refused each turn. The Decisions card re-reads the row when the preset runs. A chat picker that is open while Settings is closed keeps the entry hidden until the page reloads.
- **A model switch reads the context uncached.** Prompt caches are per model. The +1 on #15507 notes that a chat that switches models pays the full context once on the new model. This RFC adds no sticky routing.

## 5. Security decisions for a maintainer

These are asks, not conclusions. The author of #17132 recorded each on that PR, so a maintainer other than the author has to accept them.

### 5.1 The rebuttal of "Keep active routing permissions individually revocable"

An AI review finding on `7e79f85eb5` asked that each permission active routing rests on stay revocable on its own. The author [rebutted it](https://github.com/kirodotdev/KiroCrew/pull/17132#issuecomment-7938619454) and kept the code.

- **The state.** The owner moved the decision model's address without rebinding consent. `save_enabled` in `src/kiro_crew/decisions/consent.py` then refuses a scope-only write (`ConsentEndpointMovedError`). This is main's behaviour. #17132 changes `consent.py` only to add the revision counter that section 5.2 uses.
- **What it means for an owner.** In that state the owner cannot turn off one scope, such as `tool_args`, alone. To stop routing, the owner turns the Decisions switch off. That writes `enabled: false`, clears every scope, and stops `model.route` and every endpoint-backed decision point. It does not stop the small-model lane of `nudge.wake`: `_judge_authority` in `src/kiro_crew/decisions/gate.py` authorizes that lane by the loop's `judge` spec and the fleet ceiling only, and never reads consent. The card already shows a warning when the address moved.
- **Why #17132 treats it as acceptable.** Revocation is still possible. A revocation-only path in that state is a new branch in the shared consent writer, which is outside this change.

### 5.2 A keystone written by another process

Before it sends, the lane records one token (`_authority_token` in `src/kiro_crew/decisions/gate.py`). The token has the consent revision, the governance answer generation and the live config snapshot identity. Under the runtime's write lock, `_prompt_gate` refuses the prompt write if any part changed. The consent revision (`revision` in `src/kiro_crew/decisions/consent.py`) counts writes in this process only.

- **The gap.** A write to `decisions_consent.json` by another process, after the check and before the prompt write, is not seen. The next authority check sees it.
- **What it means for an owner.** If the owner turns the switch off from another process, one call already past its check can still send. The next turn is not routed.
- **Why #17132 treats it as acceptable.** The keystone is owner-only and read-only in the sandbox, so the other writer is the owner's own process. The window is one call. Closing it needs a file read on the event loop under the write lock, which the design avoids.

### 5.3 A profile edit not yet published

The governance answer generation (`governance_answer_generation` in `src/kiro_crew/platform/governance_profiles.py`) changes only when the process loads a new ceiling or profile.

- **The gap.** A governance profile edit that the process has not loaded yet is not seen by the token. The next authority check after the load sees it.
- **What it means for an owner.** A fleet policy that newly denies `capabilities.decisions` binds the lane from the next check after it is loaded, not at the moment of the edit.
- **Why #17132 treats it as acceptable.** Every governance read in the process uses the loaded answer. The lane is held to the same rule as every other point.

## 6. Alternatives considered

- **Require endpoint consent for the small-model lane too.** This keeps one authority rule for every lane on the point. Permission to send and credentials to make the call are separate. `save_enabled` records consent for the configured address without checking for a key, so a host with no Jev key can still consent; the key is checked only at send time. The real difference is what happens after the configured address changes without renewed consent: the switch stays on, but endpoint consent no longer matches, so a lane that required it would stop routing until the owner re-consents. Section 3.2 requires the Decisions switch to be on, which needs a decision model chosen, but not consent to a destination this lane would send to. If a maintainer holds that any lane that can raise a turn's cost needs the same consent as egress, #17132 should close.
- **Arm the lane on `provider = llm` alone, as the wake judge does.** The issue first proposed this. The knob is in an agent-writable file, and a routed turn can cost more, so no owner's act would stand behind it.
- **Let `auto` fall to the small model.** This is what the wake judge does. For `model.route` it would answer an owner who named no lane from a model nobody named, and the shipped install would make a model call before every turn.
- **Put `provider` inside `decisions.model_route`.** Every reader that walks the tier map would read it as a fourth tier.

## 7. Backward compatibility

A config with no `model_route_judge` section reads as `auto`, which routes as on main: on the decision model when consent stands, otherwise not at all. A decision row with no `lane` field reads as before, and the strip names no judge for it. `scrub_reason` moves from `decisions/gate.py` to `decisions/scrub.py`, and `gate.py` re-exports the same object.

## 8. Decision requested

Accept or reject on #15507:

1. The five conditions in section 3.2, with the switch read as the owner's act and no endpoint consent on this lane.
2. The known limits in section 4, the shared switch first.
3. Each of the three security decisions in section 5.

A yes on all three lets #17132 merge after its other review items. A no on item 1 closes #17132.
