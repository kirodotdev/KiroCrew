# BYO Eleven Forms Selection Summary · 0.12.0

## 0.12.0 · Three Modes, Eleven Forms (development candidate)

Three peer, optional, JSON-only policy packs, all at version 1.0.0, totaling **eleven forms**:

- **Tiga** (four forms): `sky / multi / power / glitter`, default `multi`.
- **Dyna** (three forms): `miracle / flash / strong`, default `flash`; Strong quality requires independent evidence and approval — it is not inferred from model name / speed / tokens.
- **Gaia** (four forms): `V1 / V2 / SV / SSV` (integration and symbiosis), default `V1`, disabled by default after install.

Gaia 1.0.0 is peer to Tiga / Dyna and is no longer a research / self-evolution / governance plugin (the private RSI execution has been removed). Core keeps its five categories and fourteen modules. Gaia's V1→V2→SV→SSV broaden the collaboration strategy and verification depth without adding permissions, and without guaranteeing monotonic per-task performance improvement:

| Gaia form | Engineering character | Quality / speed / economy | Agent / parallel cap |
|---|---|---|---|
| V1 | Reality & pragmatism: usable capabilities, minimal reliable loop | 0.44/0.26/0.30 | 2/1 |
| V2 | Complementarity & coordination: capability matching, information handoff | 0.50/0.20/0.30 | 4/2 |
| SV | Integration & implementation: dependencies, state, acceptance | 0.63/0.15/0.22 | 5/3 |
| SSV | Fusion & co-creation: multi-source evidence, synthesis, delivery verification | 0.76/0.09/0.15 | 6/4 |

The eleven forms have independent model-selection supplementary scoring, AI decision boundaries, and reasoning and collaboration strategies; native capabilities take priority and Tool/Format/Crew are used on demand. All tools still run under the Crew allowlist, approval, sandbox and binding checks. When the host already has orchestration, no shadow Worker/Reviewer is started. Light tasks do not force collaboration. User-pinned specialist tools and model hard locks stay unchanged.

Key behaviors in this version (consistent with the source):

- **Display name = invocation ID**: the model picker's display name equals, verbatim, the actually-invoked model ID; same-name / normalization conflicts are disambiguated by an independent resource key or a stable derived ID, while the upstream wire model ID, provider grouping, color scheme, capabilities and billing stay independent and unchanged.
- **Background forms opened to all sources**: when `provider_products.py` has `COMMERCIAL_SCOPE_ENFORCED = False`, non-interactive plan endpoints are no longer blocked (older versions only allowed conversation / collaboration sources); setting it to `True` restores the old restriction.
- **Per-turn token hard limit default 8 million**: `runtime/turn_token_budget.py` has `DEFAULT_HARD_LIMIT = 8_000_000` as a runaway backstop, overridable via the `turn_token_hard_limit` preference.

The old Gaia private RSI executor, research API, dedicated tools, dynamic strategy overrides, observation writes, research UI and run scripts have been removed from this build. Compatibility fields in historical records stay empty or keep their old historical values; old data is not automatically deleted. Before upgrading, disable any previously configured old research task through the Crew schedule UI (if any); after installing Core 0.12.0, import the new Gaia.zip on the mode page. The old private Gaia ZIP is incompatible; the new pack contains only manifest.json and policy.json. Full real APIs, Windows, all host native background paths and actual quality gains still await acceptance.

> Terminology note: the "Seven Forms Summary · 0.11.9" section below and everything after it are **kept verbatim as historical reference** (the original wording includes "seven forms", "Tiga/Dyna 0.5.0" and "Gaia × RSI"). The Tiga/Dyna form weights remain valid, but the current system is as described above: eleven forms, all versions unified at 1.0.0, and Gaia as a JSON-only policy pack (not RSI).

## Historical Tiga/Dyna strategy notes (original weights still valid; old research, version and test notes are historical reference only)

# BYO Seven Forms Selection Summary · 0.11.9

> 2026-12-11 · Build `0.11.9+4f4f794903365a8b` · Tiga / Dyna 0.5.0 · development candidate, `release_approved=false`. The numbers are source-strategy values or demo inputs, not measured gains.

## 0.11.9 · Capability-Aware Execution (development candidate)

- The AI judge receives only a bounded, structured capability summary of the Tool/Format currently projected through Crew for this session; it receives no arbitrary MCP names, descriptions, parameters, credentials or file contents, and holds no tool-execution authority. Simple greetings keep at most two valid candidates and still follow the original budget and hard eligibility.
- The seven forms' capability-usage preferences enter the lead model's runtime context and the judge, without modifying the Tiga/Dyna weights, the specialist-tool independent config pool or model hard locks. It favors using sufficient native capability first, specialist tools and high-fidelity Format paths on demand; it only suggests currently-visible capabilities and never auto-invokes or adds protocols.
- Crew security remains the execution boundary: the original Agent allowlist, disabledTools, ACP approval, sandbox, sensitive paths, MCP binding / parameter re-validation, commercial product limits, privacy and host task ownership all remain; it does not take over KAS Approve for me. Capability visibility is not authorization; an approval refusal must not be routed around.
- 267 specialist tests passed, 5 skipped; 39 host seams and 6 JS pre-checks passed; five-language and architecture static checks passed. Full regression, real APIs, Windows and all 24 specialist-capability classes remain unverified. Independent background-task authorization scope unchanged. release_approved=false.

## 0.11.8 · Native Reasoning Language & Policy-Aware Decision (development candidate)

- Visible reasoning uses target-language native generation instructions (Simplified Chinese, Traditional Chinese, Japanese, Korean and English), placed before the runtime system metadata. The language is judged only from the current user and reliable historical user fragments, excluding the Crew English wrapper; the existing priorities and independent settings for final reply, UI and reasoning language are unchanged. When the upstream locks or ignores it, it is presented as-is: no translating the reasoning stream, no requirement to hide reasoning, no extra model call, no new provider parameter.
- The AI form judge uses the currently-effective compiled policy: quality / speed / economy weights after complexity and task-bias adjustment, thinking strategy, continuity, Worker threshold and Reviewer target; candidates carry local scores, a valid control baseline, runtime-evidence confidence and richer task signals. The seven forms are further differentiated semantically, especially Multi/Flash, Power/Strong and Glitter/Miracle. The judge still returns only valid numbers and cannot change the form, permissions, collaboration topology or actual capabilities.
- Tiga/Dyna policy JSON is kept verbatim; Local routing, user hard locks, the capability drawer, commercial permissions, the Crew 0.16 RC1 seam and the background trigger mechanism are unchanged. No real-model Chinese reasoning-compliance or model-selection-gain evaluation was performed; no measured improvement is claimed.
- This round's specialist verification is in BUILD_INFO.json and the delivery report. Full Core regression, Windows, real APIs and native background recovery remain unverified.

## 0.11.7 · Crew Native Requests and Source Contract (development candidate)

- Inherits 0.11.6's foreground decisions, visual eligibility and protocol negotiation. The seven-form strategy, manual capabilities, five-module categories, fourteen function modules and private Gaia are unchanged.
- Distinguishes explicit titles, regenerate-title routing, Dreaming merge and 8 native decision points (including browser.step) by Crew 0.16 RC1's real invocation boundary; 39 usages and 23 source types still fall into six categories. Records only when the host actually enters the LLM path; cannot infer model calls from endpoint paths or local decisions; a source label is not a commercial authorization.
- Restores Crew's native title-trigger logic and reverts BYO's old greeting fast-title shortcut. Removes the behavior of faking an empty `end_turn` on permission refusal, replacing it with an explicit ACP error; no error text is injected into auxiliary output streams. Native fallback, permissions, scheduling and memory gating are unchanged. Actual requests and undelivered events are separated, subject to privacy and recording switches. Background-plan usages that are not authorized remain refused; no silent switching of billing endpoints.
- Current evidence: 198 specialist tests passed, 2 historical source-pack tests skipped; 39 host seams / 6 Dashboard JS source pre-checks and the five-language audit passed. Local admission verification of eight ordinary API endpoints is not live-network. The isolated-install test timed out unfinished; Windows, official Crew 0.16.0, real background features and full regression remain unverified. Old versions must re-pass all seam checks; no guarantee that new seams added in old versions are compatible. release_approved=false.

## Design premise: for general intelligence

The seven forms are resource-utilization and execution strategies, not an upper bound on AGI cognition. The current stage's AI shortcomings must not be turned into a system development goal; the stronger native capability is, the more it should be fully used. Tool / Format provide voluntary, controlled information exchange and action ability, not forcing all intelligence through specialist compensation chains because current models are insufficient. Current ACP, budgets, permissions and installed codecs constrain only the currently-executable path, not the attribution of general resources. The seven forms and their strategy weights stay unchanged.

Resource access: the unified entry derives official candidates from the existing Product / Profile catalogs: read-only discovery first, full paginated reads, preferring the default available region of the same product; short verification only on Bailian, Xiaomi and Tencent plans whose official contracts have been checked, only after a user click-test or an added authorization (may consume plan quota). Switch to the next plan candidate only after an explicit 401; stop on unknown results, with no silent fallback to pay-as-you-go. A successful test may briefly reuse its verification evidence. The seven-form strategy and concrete model direct selection are unchanged.

**Execution-usage boundary (this round's hotfix):** the seven-form raw scores and strategy stay unchanged; a confirmed foreground lead may use the existing plan interaction path. A configured judge that meets real foreground admission and whose product usage is licensed performs the AI decision; a judge that does not meet authorization keeps its local decision and records the reason; unauthorized optional Worker / Reviewer do not run, and no pay-as-you-go resources are borrowed automatically.

## 0.11.6 · Unified Visual Eligibility and Thinking Execution Contract

- The seven forms jointly filter image inputs that are current and actually retained from history; deployments with explicitly unsupported or unknown image capability must not enter a form's lead-model candidates, and AI closed quotes and execution fallback inherit the same image eligibility. Concrete model direct selection keeps its original behavior. When no original image was received, must not claim it was read.
- Bailian's official exact-endpoint Qwen 3.7 Plus/Max uses an independent `enable_thinking` boolean, not fabricated effort tiers; DeepSeek V4.1 Flash Responses uses an explicit tier contract. Third-party proxies do not inherit this official mapping. When Auto has no known mapping, keep the provider default; explicit locks must not be silently downgraded. Manual capability declarations do not overwrite disk; confirmed protocol constraints are used for effective projection.
- Inherits the foreground AI-decision fixes; real valid new-form turns (including greetings and pure-image inputs) enter the designated judge's admission; the judge receives only the task description and valid candidates, and does not send the original image to a text-only judge. Privacy, recovery, cancellation, manual control, commercial permissions and delegation boundaries are unchanged.
- Crew native auxiliary tasks still run under real triggers and host resource gating; existing commercial skip events and permission prompts are kept. Unauthorized independent background calls do not fake interactivity or auto-switch to pay-as-you-go. Full coverage of the six source categories and real background recovery still await acceptance.
- Tiga / Dyna 0.5.0 strategy and private Gaia are unchanged. Windows, official Crew 0.16.0, real commercial APIs and all deployment protocols are unverified; release_approved=false.

## 1. Source basis and selection rules

Paths are relative to the repository root. The old flat import paths, the Gaia private baseline and the media experts' old protocol list in the original text are no longer the public-version basis.

- `Tiga/policy.json`, `Dyna/policy.json`: raw strategy weights, thinking, Worker and review thresholds; `Core/src/kiro_byo/cardinal/mode_router.py`: actual candidate scoring and execution plan.
- `Core/src/kiro_byo/cardinal/reasoning_control.py`, `cardinal/cardinal_reasoning.py`, `cardinal/form_decision.py`: thinking, effort and closed-option AI decisions.
- `Core/src/kiro_byo/session/session_affinity.py`, `learned_tiers.py`, `models/connection_health.py`: continuity, runtime evidence and connection health.
- `Core/src/kiro_byo/specialist_router.py`, `specialist_contracts.py`, `cardinal_modules/tool_layer/`: specialist protocols, independent tool config and execution boundary.
- `Core/tests/test_0103_form_decision.py` and other public Core regression tests; the Gaia private baseline is not released with the public source.

Normal and Crew sessions select the form + concrete model of the currently installed and enabled mode; Tiga defaults to Multi, Dyna defaults to Flash; a Core without policy packs exposes only concrete models. AI Decision is not an eighth form. Local / AI is the form-decision engine; concrete model direct selection does not run AI form model-selection. The old auto ID is migrated in a compatibility layer, not a new option.

## 2. The seven forms at a glance

Base weights are not the final score; task bias, complexity drift, capability eligibility, model priors, runtime evidence and continuity also participate. Fast / Strong are preferences, not universal hard thresholds.

| Form | Mode | Quality | Speed | Economy | Thinking Auto | Effort Auto | Worker | Total Agents / parallel cap |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Sky | Tiga | 0.12 | 0.62 | 0.26 | prefer_off | lowest | none | 2 / 1 |
| Multi | Tiga | 0.5 | 0.25 | 0.25 | adaptive | adaptive | adaptive | 5 / 2 |
| Power | Tiga | 0.76 | 0.14 | 0.1 | prefer_on | highest | adaptive | 5 / 3 |
| Glitter | Tiga | 0.94 | 0.04 | 0.02 | adaptive_per_call | adaptive_per_call | always | 6 / 4 |
| Miracle | Dyna | 0.35 | 0.45 | 0.2 | adaptive_per_call | adaptive_per_call | adaptive | 6 / 4 |
| Flash | Dyna | 0.45 | 0.3 | 0.25 | adaptive | adaptive | adaptive | 4 / 2 |
| Strong | Dyna | 0.8 | 0.12 | 0.08 | prefer_on | highest | adaptive | 5 / 3 |

| Form | Actual strategy description |
| --- | --- |
| Sky | Sky Type: open selection of Agent models compatible with all tasks, prioritizing low latency and low cost, completing the task on the fastest safe path. Fast is a preference, not a threshold; ordinary tasks use a single Agent, and review is considered only for high risk. Thinking Auto leans off; effort is decided by the form according to the model's real supported tiers. |
| Multi | Multi Type: flexible adaptation by default, not locked to a vendor or tier. Chooses the lead model from all eligible models by each task's complexity, modality, tools, context and runtime evidence; dynamically delegates read-only Workers or review when necessary, without multi-model for its own sake. Thinking Auto and effort both adapt per call. |
| Power | Power Type: open selection of Agent models compatible with all tasks, prioritizing quality, tool reliability and complex-problem handling; Strong is a preference, not a hard threshold. When necessary, reviewed by an eligible model no weaker than the lead; compare cautiously when quality lacks credible evidence. Thinking Auto leans on; effort is decided by the form. |
| Glitter | Glitter Type: actively broadens the search over eligible models and independent evidence; the Leader owns the final judgment and the sole write, read-only Workers preferentially explore across models and aggregate differing evidence, and a Reviewer checks independently; exploration does not directly replace the high-risk lead model, nor bypass permissions or interface capabilities. For clearly low-value requests such as pure greetings, a local single model runs without collaboration; substantive tasks still collaborate quality-first. |
| Miracle | Miracle Type: draws on Dyna's diverse superpowers, focusing on special tasks, unconventional solutions and cross-specialty coordination. All eligible models may participate, preferring models with actual capability for the corresponding read-only research tasks; a single lead Agent coordinates and chooses review by risk. |
| Flash | Flash Type: draws on Dyna's balanced offense-defense base form, choosing a stable solution balancing quality, speed and cost across all eligible models; avoids pointless switching with no clear gain during execution, with light collaboration and review when necessary. Unlike Tiga Multi's per-task flexible switching, Flash values steady progress. |
| Strong | Strong Type: draws on Dyna's great strength and defense, valuing complex problem-solving, failure resistance, error recovery and delivery reliability. All eligible models may participate, quality and reliability first, not using the Strong label as a hard threshold; bounded review for complex, code or high-risk tasks, Workers read-only by default. Strong is an execution-form name, not a claim that a model's quality was rated strong. Quality evidence must distinguish original evaluation, quality candidates, SV independent evaluation, SSV human approval and formal effect; only quality evidence that Core returns, matches the current model deployment, has been human-approved and formally effective, and is unexpired, unrevoked and unrolled-back may be used for the strong quality preference. RSI research suggestions, model names, tokens, latency or speed, vendor leaderboards and historical reliability cannot self-promote. When missing or invalid, keep the original soft fallback, without re-labeling quality or bypassing Core's tool authorization. |

### Scenario selection (suggestion, not a guaranteed routing result)

| Scenario | Recommended form | Reason |
|---|---|---|
| Small talk, short translation, simple rewriting, light file queries | Sky | Low latency and cost first |
| Mixed tasks, everyday code, long documents, difficulty still unclear | Multi | Adapt model and control to the task dynamically |
| Continuous work on one project, note organizing, short summaries | Flash | Balance and continuity protection |
| Multiple approaches, image analysis, cross-domain exploration | Miracle | Specialist capability matching, flexible read-only collaboration |
| Critical code refactoring, hard problem-solving, technical verification | Power | Capability and quality first |
| Concurrent failures, reliability risk, failure recovery | Strong | Stability and risk control |
| Major audits, cross-checking evidence | Glitter | Substantive-task collaboration and independent review first |

Multi is the design direction of full dynamic Auto; Flash is not the same Auto under another name. The difference between Power and Strong is hard-problem quality vs reliability emphasis; the difference between Miracle and Glitter is exploration breadth vs final review. Must not claim equivalence to any vendor's real Auto behavior.

## 3. Thinking and effort: the capability drawer and user hard locks

`reasoning_control.py` treats thinking and effort as two axes. An explicit on/off on a switchable model overrides the form's suggestion; a fixed always-on cannot be turned off, an unsupported one is off, an unknown one is not guessed. The form only suggests within Auto, and effort takes its value from the model's actual ordered tiers. A concrete model session's valid effort hard lock takes priority; when the tier does not exist, no invalid value is sent. Explicit session control is not leaked to Worker/Reviewer or the decision model.

Need score = clamp(complexity + code 0.08 + image 0.03 + tools 0.03 + per-call correction, 0, 1). Per-call: review/verify roles +0.14, planning/analysis/synthesis/review/verification/modification stages +0.12; gathering/lookup/read/fetch stages −0.22. adaptive enable threshold 0.56; adaptive_per_call is 0.54. Effort adapts with `round(score × (levels − 1))` (Python rounds half to even); lowest/highest directly pick the first/last tier. When thinking is off, effort is usually not sent, except for independent effort. When the protocol cannot safely express a user hard lock, it must not be fabricated.

Example: a switchable five-tier low/medium/high/xhigh/max model, user lock on, code complexity 0.60 (non-per-call score 0.68).

| Form | Local baseline thinking | Local baseline effort |
|---|---|---|
| Sky | on (user lock) | low |
| Multi / Flash | on | xhigh |
| Power / Strong | on | max |
| Miracle / Glitter | on (user lock) | per-role-stage calculation |

Note this is only the local baseline; the AI decision may still choose other valid combinations among valid adaptive / adaptive_per_call quotes, and old thresholds are not a hard output promise of the AI. If no model can enable thinking, Power/Strong can still choose among eligible models; real task eligibility such as unsupported tools, modalities or context may still exclude models.

Mixed model pool example: complexity 0.8, code + tools, non-per-call score 0.91, all models Auto.

| Model capability | Sky local baseline | Multi / Flash local baseline | Power / Strong local baseline |
|---|---|---|---|
| Switchable five tiers | off, no effort | on, max | on, max |
| Switchable three tiers low/medium/high | off, no effort | on, high | on, high |
| Always-on two tiers low/high | on, low | on, high | on, high |
| No thinking, independent two tiers | off, low | off, high | off, high |
| No thinking, no tiers | off, no effort | off, no effort | off, no effort |
| Has thinking, no tiers | off, no effort | on, no effort | on, no effort |

Miracle/Glitter adjust by actual role and stage and cannot be represented by a single lead-model table for all calls. Review has independent intent preferences; its local compatibility function prefers the low tier for economy, the current tier / medium / high for balanced, high / xhigh / max for high, and max / xhigh / high for maximum. Valid tiers and actual user control always constrain execution.

## 4. 0.11.4 AI form decision: closed options, not freely generated parameters

Only new-form turns where AI is enabled, executable and meeting admission conditions use the decision model. Recovery, concrete model direct selection, explicit session control, privacy denial, cancellation, host background or delegation paths skip it; source classifications such as side sessions and threads do not all mean they can invoke form decisions. The decision model uses its own ModelSpec and thinking settings and does not inherit the lead model's lock. A selected form does not cross modes; continuity protection may restrict candidates to a single lead model.

Locally, candidate eligibility, ordering, and valid thinking and effort combinations are completed first; the decision model receives a short task description, task signals, candidate capabilities and numbers, and chooses `c2.1` or `{"choice":"c2.1"}`. Only when a candidate has a unique control combination may it be abbreviated to `c2`. Valid legacy three-field objects are accepted; duplicate keys, invalid numbers, extra prose, invalid control, truncation or unexpected tools are all rejected, and invalid plans are not executed. On AI fallback, the original local route continues; cancellation is not success. The call is a core precondition request, not a system aid; no automatic retry, no second decision model, no speculative lead-model request.

| Form | Normal output budget tokens | Total time target s | Queue target s | Max candidate deployments |
| --- | --- | --- | --- | --- |
| Sky | 192–384 | 3–4 | 0.5–1 | 2 |
| Multi | 512–2048 | 5–8 | 1–2 | 4 |
| Power | 768–2048 | 6–9 | 1–2 | 3 |
| Glitter | 1024–4096 | 7–10 | 1–2 | 4 |
| Miracle | 512–2048 | 5–8 | 1–2 | 5 |
| Flash | 384–1024 | 4–6 | 0.75–1.5 | 3 |
| Strong | 768–2048 | 6–9 | 1–2 | 4 |

The budget interpolates by the maximum of need score, risk and breadth, at 32-token granularity; when thinking is not off or effort is present it is raised to at least 1536, Power/Glitter/Strong to at least 2048, then constrained by the model and the effective user ceiling. Queue time is deducted from the total budget; a late result cannot override the local plan, but blocked transport does not guarantee hard real-time. Request body cap 6000 UTF-8 bytes, task text cap 4000 characters; conservatively fall back when exceeded. Decision responses over 2048 characters are rejected. Native MiMo uses `max_completion_tokens`; other protocols map by actual transport; when JSON mode is explicitly declared as a capability, it is auto-used only under reviewed protocol conditions (MiMo, or OpenAI Chat/Compatible and Qwen Chat with thinking off), keeping the explicit response format. There is no guarantee a real vendor accepts every combination.

Jev, Kiro Auto, Grok Build Auto and other vendors serve as design reference, see [changes and verification records](../CHANGELOG.md); no claim is made of replicating their private algorithms. No new user preference, parallel-preparation switch, or eighth form.

## 5. Worker and review

The four adaptive Worker gates must all be satisfied; complexity does not mean collaboration is inevitable. Sky starts no Worker; Glitter defaults to always, but a very light greeting can be skipped by its lightweight guard.

| Form | Breadth ≥ | Parallelizable ≥ | Tool strength ≥ | Write ≤ | Worker pool |
| --- | --- | --- | --- | --- | --- |
| Sky | — | — | — | — | fast |
| Multi | 0.5 | 0.38 | 0.55 | 0.28 | fast |
| Power | 0.48 | 0.4 | 0.55 | 0.38 | strong |
| Glitter | — | — | — | — | fast |
| Miracle | 0.32 | 0.3 | 0.48 | 0.28 | any |
| Flash | 0.52 | 0.46 | 0.55 | 0.25 | any |
| Strong | 0.45 | 0.38 | 0.5 | 0.32 | strong |

Parallel expansion also needs parallelizable ≥0.62, breadth ≥0.58, write ≤0.28; min(breadth, parallelizable) decides the 2/3/4 parallel width (0.75/0.90 for the last two tiers), further constrained by total Agents, Reviewer seat usage and the parallel cap. Example: a research task with breadth 0.7, parallel 0.65, tools 0.6, write 0.1 gets width at most 2 — not the Power 3 or Glitter 4 the old text claimed as inevitable. Workers assist read-only; the lead is the sole writer; approval and host permissions still take priority.

The review-trigger conditions are OR (`_secondary_triggered`), not "complexity+code" both required; triggering also does not guarantee a real Reviewer call — it must meet substantive work plus budget, model eligibility, permissions and other runtime conditions.

| Form | Configured review triggers (OR) | Review quality / speed / economy / reliability |
| --- | --- | --- |
| Sky | complexity_gte=0.97, reasoning_any=['xhigh', 'max'], verification_value_gte=0.92 | 0.16 / 0.4 / 0.34 / 0.1 |
| Multi | complexity_gte=0.92, reasoning_any=['xhigh', 'max'], verification_value_gte=0.82 | 0.47 / 0.21 / 0.2 / 0.12 |
| Power | complexity_gte=0.5, code=True, reasoning_any=['high', 'xhigh', 'max'], verification_value_gte=0.54 | 0.82 / 0.0 / 0.0 / 0.18 |
| Glitter | always=True | 0.82 / 0.0 / 0.0 / 0.18 |
| Miracle | risk_gte=0.75, verification_value_gte=0.7, complexity_gte=0.9 | 0.52 / 0.22 / 0.16 / 0.1 |
| Flash | complexity_gte=0.85, risk_gte=0.82, verification_value_gte=0.72, reasoning_any=['xhigh', 'max'] | 0.48 / 0.2 / 0.2 / 0.12 |
| Strong | complexity_gte=0.55, risk_gte=0.55, verification_value_gte=0.55, code=True, reasoning_any=['high', 'xhigh', 'max'] | 0.81 / 0.0 / 0.0 / 0.19 |

The Reviewer prefers no weaker than the lead and an eligible different vendor; when there is no eligible independent Reviewer it may self-review per policy. Different vendors do not prove independent training stacks or correct results. Collaboration success or decision success must not be treated as proof of a model's true quality.

## 6. Specialist tools and media tasks

0.11.4 installs BYOM, Format and Tool Module by default. Tool Module's independent config pool `config/tool_layer/providers.json` is the actual specialist-tool boundary; the `config.tool_only` path selects models by config order and eligibility/health, and is not reordered by Sky/Glitter. `specialist_router.py` still keeps the old form-scoring path for non-tool_only calls; it must not be described as the default tool-module behavior. An explicit specialist pin takes priority within eligibility; a catalog entry is not an executable protocol or permission.

| Task | Implemented wire ID (conditional) |
| --- | --- |
| image_generation | openai_images_generations |
| transcription | openai_audio_transcriptions |
| speech_synthesis | openai_audio_speech, chat_assistant_audio |
| video_generation | openai_videos_async, openai_videos_async_json, cmr_videos_async |
| embedding | openai_embeddings |
| rerank | openai_rerank, cohere_rerank_v2 |
| image_edit | byo_media_v1, media_json_v1, openai_images_edits |
| music_generation | byo_media_v1, media_json_v1 |
| audio_generation | byo_media_v1, media_json_v1 |
| video_edit | byo_media_v1, media_json_v1 |
| world_generation | byo_media_v1, media_json_v1 |

BYO's own media relay is an explicitly bound protocol, not a claim that one vendor's every model natively supports it. Static world/GLB is not arbitrary 3D reconstruction. Image Q&A belongs to a general model's multimodal understanding; drawing / transcription / dubbing belong to tool execution; when no eligible specialist is configured, Chat must not be made to fake media generation. Tool permissions, cost approval, independent credentials, output format and task boundaries still require checking. Real media/retrieval integration still has audit items not passed. Example: meeting recording → transcription → report → illustration; the lead coordinates, tools run per their own config, and Worker/Reviewer join only under valid conditions.

## 7. Session continuity, model learning and failure

- Flash same-form continuity margin 0.035; Glitter sticky uses a tolerance of at least 0.035. Across forms, continuity can be kept within a shared successful lead and the new strategy's tolerance; high risk, writes, eligibility changes or explicit concrete-model selection should not blindly keep it. Only a successfully-ended commit retains continuity; failure / cancellation cannot become a new preference. Health cooldown and failure fallback run by actual connection and candidates; an unknown failure must not be described as a whole-vendor outage.
- Cold-start / low-risk exploration is constrained by policy switches, task risk / writes, capability evidence and candidate scoring. AI-decision reordering grants no extra probing or execution permission. The policy-table values are below; unconfigured uses —, and they are not measured probabilities.

| Form | Cold-start margin | Sample threshold | Risk cap | discovery_interval | continuity_margin |
| --- | --- | --- | --- | --- | --- |
| Sky | 0.02 | 4 | 0.18 | 18 | — |
| Multi | 0.028 | 4 | 0.18 | 12 | — |
| Power | — | — | — | — | — |
| Glitter | — | — | — | — | — |
| Miracle | 0.035 | 4 | 0.18 | 8 | — |
| Flash | 0.035 | 4 | 0.18 | 16 | 0.035 |
| Strong | — | — | — | — | — |

- `learned_tiers.py`: tiers change only at high confidence; balanced can become fast when speed≥0.72 and reliability≥0.90; fast can return to balanced when speed≤0.30 or reliability<0.80. Runtime evidence never self-promotes to strong; old learned strong decays, human-authoritative declarations are protected; the same model writes to disk at intervals of at least 600 seconds. Speed and reliability are not intelligence evidence.
- Context eligibility checks are separate from actual request budgets; a long window is not by itself a reason to select. Do not treat fixed-length estimates as real tokens or provider billing. Persistent-conversation cache gains depend on the real upstream protocol and state.

## 8. Records, accounts and acceptance

Records' six source categories include "conversation / decision"; `form_decision` is independent underneath and does not pollute lead-model execution-quality learning. The routing summary has six items; detailed queueing, invocation stages, failures and controls keep the original events. Decision usage is attributed to the actual provider; what was not returned cannot be forged as zero. Accounts and records use a shared retained-record projection; usage that history cannot attribute keeps its uncertainty. Official account balance / bill / limits are independent.

See [account module notes](../Core/docs/ACCOUNT_MODULE_110.md), [architecture and engineering immutable rules](../Core/docs/ARCHITECTURE.md), [decision contract](../Core/docs/ENGINEERING_CONTRACTS.md), [changes and verification records](../CHANGELOG.md). Offline full regression has passed; Windows real machine, all-vendor APIs and a full dependency security audit are not yet complete; it must not be marked stable.

### 0.11.4 Resource access boundary

Seven-form decisions and plugins are unchanged. Providers offer candidates through the unified platform / product / connection path; Model capabilities and Account facts must be distinguished by their actual path; unverified subscription entitlements are not model availability or a zero-cost guarantee. See [unified Resource access](../Core/docs/RESOURCE_PROVIDER_ACCOUNT_0112.md).

Prefer official read-only catalogs and explicit product config; generative probing must not be used to guess plans or incur unauthorized charges. Catalog candidates and independent account entitlements must not be mixed as decision basis.

## 9. Current co-running and safety boundary

The seven forms, concrete model direct selection, the Tiga/Dyna 0.5.0 strategy, and Gaia × RSI private research with the SSV approval mechanism all stay unchanged. This round's changes lie in the co-running path, not the form-research parameters.

- During long-history compaction, Session keeps recent complete plain-text turns that qualify (at most two, together not exceeding a locally estimated 2048 tokens), archiving the original events; a summary that cannot significantly free budget is not committed. This is not lossless full-history compression, and it does not auto-invoke a model to recover archives.
- Provider native continuation keeps the current system instruction; config cannot arbitrarily inject remote Response/Interaction IDs. When the host excludes memory, the remote continuation pointer is removed (matching native content is kept).
- Task checks subtask context against the valid model window and user caps, protecting the current task and its tool associations; read-only subtasks cannot invoke paid native search, and invalid arguments or duplicate invocation identity are refused. Risk tools and Reviewer with a parent Run enter the existing persistent evidence chain; no claim of remote exactly-once.
- Reviewer keeps the header task goal and trailing evidence, and skips with a record when over budget; it does not rewrite the Tiga/Dyna review strategy. Crew still owns host permissions and the ordinary compaction trigger. The special 200K Context Cap branch with RC6 integration source is only for KAS; it adds no hard cap or host patch for BYO.
- All-vendor commercial authorization, real host long tasks, real-time web-retrieval quality and full media-artifact exchange still require external acceptance; development candidate, release_approved=false.

- Each Turn has an independent paid-intent scope; main and sub tasks share the original cap of 64 distinct intents, which is not a monetary budget; unknown results are not auto-replayed. MCP stdio passes only the necessary runtime environment and explicit service config; config-type auth HTTP refuses redirects.
- Previous delivery baseline: Core 3625 passed, 0 failed, 78 skipped; Gaia 51/51, private layout a separate 14/14, Node 249/249. The above is offline verification, not measured form gains.

### Crew RC8 historical compatibility evidence and installation

- The user-provided RC8 package: 36 seams and 6 Dashboard JS source pre-checks passed, isolated install and re-apply verification passed; the minimum compatibility baseline is still RC6, and the real Windows host is unverified. The seven forms and internal strategy are unchanged.
- Core App bundles BYOM, Format and Tool by default; a normal release provides only Core, Tiga and Dyna install packs; standalone maintenance packs can be generated from source.

## 0.11.4 · Hot interface and resource-state continuity

- Crew initializes BYO only on first open. During module lifetime it uses a fixed-slot in-memory snapshot (state, presets, tasks, accounts, records, routing, etc.); switching tabs / remounting first shows the last obtained state; tabs, settings sections, scroll and non-key selections are remembered. It does not cache the whole DOM, and does not persist API Keys, unsubmitted forms or the page tree; a real restart of Crew/WebView still requires first load.
- Identical reads merge in-flight requests; changes before and after invalidate the related read cache, preventing an old response from overwriting new config. The currently-visible page merges reads at a light revision interval (usually 5s; the records page was 1s), and refreshes the necessary data only when something changes; tasks and routing keep the visible page's bounded refresh pace. Remote account / quota is queried only in existing read scenarios such as first entry or expiry entering the account page and manual refresh; no new periodic commercial requests. No polling requests when leaving or hidden; a real host teardown of the module invalidates memory.
- Native CSS motion: cold-load skeleton / spinner prompts, real-request button loading states, a top activity bar, progress by completed config steps, the existing account-usage ring, and optimistic preference / form updates. Uses the reduced-motion setting; no fake percentages, no motion library, no extra resident backend service, no persistent animation timer. Brand local icons decode asynchronously, no new image-load requests. UI state is a display snapshot and cannot serve as evidence of permission, actual balance or real-machine verification.
- RC8 automatic provider access, plan validation and account backend behavior are kept. The user reported Bailian plan inference verification passed (a single model, not representing full account entitlements, all models or billing acceptance). Provider/account joint regression 190 passed; no real Key was used and no new paid probing. Changing provider, module or records invalidates account cache in tandem.
- The new Crew 0.15.0-rc.9 tag has been seen; this round's official download source failed on DNS, and the provided RC6 integration build passed static pre-checks 36 seams / 6 JS. The original RC8 pre-check is baseline historical evidence; RC9 must be pre-checked on this machine, and no patch is forced when it does not pass. No Crew seam, native reasoning protocol, seven-form strategy or Gaia private implementation was modified. Windows real machine, all commercial accounts and real long tasks still await acceptance. Seamless hot-interface switching and zero memory / cold-start rollback still need real host measurement; no zero-overhead claim.

Final offline before the last connection-generation reinforcement: Core 3688 passed / 78 skipped; Node 253 passed; private Gaia 51 passed. The seven-form strategy, weights, direct selection and independent approval keep their original bytes.

## 0.11.4 UI delivery boundary

This round only unifies visual borders, config steps, account layout, eight-page cold-load placeholders and filter controls; it reuses 0.11.3's hot cache and state sync. The seven-form strategy, weights, model direct selection and research contract are unchanged. Bailian inference credentials are not account-management authorization; real management quota still awaits verification.

## 0.11.5 · Unified account management authorization

Reuses the existing Account queries and system credential store, adding a provider-instance-level management authorization entry. The account page can bind, replace and unbind management credentials; config only saves references, and original inference credentials are unchanged. Only explicit official products / endpoints and existing adapters are supported; no new CLI service, polling, paid authorization or Crew patch. A connection change requires rebinding; local usage is not official quota. Bailian personal plans need an independent console access token; real account queries still await acceptance. Advanced authorization and old env config still work.

### 0.11.5 Account simplified version

Account read-only queries, UI layout and local usage are independent of the seven forms; they do not change decisions, model direct selection or research strategy.

### 0.11.5 · Overview config progress fix

The three-step overview progress distinguishes providers, installed host integrations, and the loaded-and-selected Harness independently; on successful install awaiting restart it shows 2 / 3 (provider already present), keeping the restart warning; after restart, before kiro-byo is selected it is still 2 / 3. A repair-needed or unfinished install does not count toward the second step. ACP session evidence remains independent of config progress and host health.

## 0.11.5 · Account filtering and model reference data

The account list shows only providers queryable directly with the current API Key; Alibaba Cloud and other unsupported ones do not enter the account list (without affecting model calls and config); query failures and zero balance still show. The model catalog / capability drawer reads the public models.dev product catalog on demand, matching official endpoints and exact model IDs; SDK-type official pay-as-you-go interfaces can be matched by explicit provider family. Public references only fill unknown display fields and cannot change runtime capabilities, manual declarations, reasoning settings or billing; a few dated public-data snapshots are used for offline fallback. Unmatched or network-failed keeps unknown. No new periodic requests or dependencies.

This round: 31 Python specialist tests, 234 Node regression tests, five-language and TypeScript real compilation passed. Full Core regression, real catalog download and Windows real machine were not re-verified.

### 0.12.0 · Provider statistics color scheme

Same-version provider color revision: 19 unified entries share fixed primary colors, colored by the actual provider platform (not the model OEM or the connection instance), with deterministic coloring for different models on the same platform; DeepSeek/GLM provided by Bailian both use the Bailian color family. Light/dark reference background contrast ≥3.2:1. Full call/Turn statistics are kept; over 8 items the ring shows the first 7 plus "other", and the list can expand; incomplete shares are not drawn as a ring. Hover/keyboard focus are linked; historical unknown providers use a neutral color, no brand guessing. Only the statistics projection, UI and localization are modified, not routing, capabilities, permissions, billing or strategy. Node 233, Python 12, Chromium 60 groups (Crew React, mock data), five languages passed. Real Windows, commercial API and full Python were not re-verified.

Same-version selector and scope-display revision: the chat model picker's display name equals the actual invocation ID (e.g. deepseek-flash, deepseek-v4.1-flash), shown verbatim, no longer beautified into a capitalized name or a lowercase ID placed beside it; platforms are distinguished by connection grouping, and group and section titles carry no brackets. The DeepSeek official interface uses only deepseek-flash / deepseek-v4-pro; deepseek-v4.1-flash is a Bailian-side name and is not used on the official channel. The task page adds six form scope categories: conversation/decision partially allowed (conversation allowed, AI judge and native decisions forbidden), intelligent collaboration allowed, system assistance, knowledge and memory, tasks and automation, and other/unidentified forbidden. Only display and localization are modified, not selection ID, routing, capabilities, permissions or billing. The real-machine UI was not re-verified.
