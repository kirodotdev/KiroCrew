---
title: Smoke-accepted harness releases, a tested range that moves on weekly smoke evidence
summary: "Nothing built; it changes no code. Proposes a committed file of exact harness releases that passed all six weekly smoke scenarios at latest, read only by the warning-only tested-range check and kept current by one weekly data-only PR, with a re-test leg that removes a release on red; answers [#61326](https://github.com/kirodotdev/KiroCrew/issues/61326). Verified at `4a6f4d0532`."
status: draft
author: kyleseaman, with Kiro Crew
created: 2026-12-28
last-audited: 2026-12-28
audited-at: 4a6f4d0532
doc-pr: 61494
implementation-prs: []
tracking-issues: [61326]
supersedes: []
superseded-by: []
---

# RFC: Smoke-accepted harness releases

**Status:** draft. Nothing is built; this document changes no code. Every code citation was
checked on main at `4a6f4d0532` (2026-12-28). Answers
[#61326](https://github.com/kirodotdev/KiroCrew/issues/61326) (`tier:T3`, parked), where triage
asked for a design through this process. Acceptance requested from a maintainer.

## 1. Summary

A harness's tested range moves only when its pin moves, and the pin moves only through an
upgrade PR that re-takes every recording. Upstream releases faster than that, so the "outside
the tested range" notice fires on releases the weekly smoke has already passed.

This RFC adds a committed data file of **smoke-accepted releases**: exact harness versions that
passed all six smoke scenarios at latest in a scheduled run. The warning-only tested-range check
reads the file next to the pinned range, so a listed release gets no notice. One weekly
data-only PR, for all harnesses, keeps the file current. Gates that refuse a session or a claim
stay bound to the pin.

**Decision asked of the maintainer:** accept option A (section 5) with the scope in section 4,
so Phase 1 (section 7) can start. The open questions in section 10 can be answered during
review or before the phase that depends on them.

## 2. Motivation

### 2.1 Current state on main

A version check comes in one of two tiers. The **notice** tier warns and the session still
runs. The **refusal** tier blocks the session or a claim.

| Harness | Check (where defined) | On main | Tier |
|---|---|---|---|
| claude | `CLAUDE_ACP_TESTED_RANGE` (`acp/client_claude_session.py`) | 0.115.x | notice |
| claude | `HARNESS_GUARANTEES` claim ceiling (`providers/mirrors/registry.py`), held equal to the range by `test_the_claude_floor_and_ceiling_are_the_tested_range` | 0.115.0 to below 0.116.0 | refusal of the claim |
| goose | `GOOSE_TESTED_RANGE` (`agent_sdk/backends_launch.py`) | 1.63.x | notice |
| pi | `PI_ACP_TESTED_RANGE` (`agent_sdk/backends_launch.py`) | 0.0.35 only | notice |
| codex | `CODEX_ACP_TESTED_RANGE` (`agent_sdk/backends_launch.py`) | 2.x | notice |
| kiro-cli | `KIRO_CLI_TESTED_RANGE` (`acp/client_turn_control.py`) | 2.27.0 to 3.x | notice |
| deepseek | `DEEPSEEK_DSH_TESTED_RANGE` (`acp/client_turn_control.py`), read from disk at spawn (`TESTED_VERSION_READ_AT_SPAWN`) | 0.2.x | notice |
| opencode | `_OPENCODE_TESTED_MAJOR` (`acp/harness/opencode.py`) | 1 | refusal at launch |
| mimocode | `_MIMOCODE_TESTED_VERSION` (`acp/harness/mimocode.py`) | 0.1 | refusal |
| antigravity | `ANTIGRAVITY_VERIFIED_VERSIONS` (`acp/harness/antigravity.py`) | two releases | refusal at handshake |
| copilot | `COPILOT_VERIFIED_VERSION` (`agent_sdk/backends_launch.py`), `_refuse_unverified_copilot_version` (`acp/client_copilot.py`) | 1.0.100 exact | refusal |
| strands | `STRANDS_VERIFIED_VERSION` (`agent_sdk/backends_launch.py`), `_strands_version_issue` (`acp/harness/strands.py`) | 0.7.0 exact | refusal |

The notice tier is one table, `_TESTED_VERSION_RANGES` in `acp/client_turn_control.py`. It is
read by `_outside_tested_range`, which `untested_version_issue` and `untested_startup_hint`
call.

Pins are separate from ranges. `test/real_adapters/package.json` and its lockfile,
`test/real_adapters/goose.json` and `packaging/acp-adapters/package.json` (what `install.sh`
puts on PATH; claude 0.115.0, exact by design) each hold one version per harness.
`test/test_real_adapter_fixture_pins.py` holds the recordings under
`test/fixtures/acp_frames/<harness>/` to the pin. One bump moves the pins, `package.json` and
its lockfile, `test/real_adapters/harness_probe/expectations.json` and the re-taken
recordings together. [harness-auto-update](../guides/harness-auto-update.md) turns each bump
into one agent-driven PR, because the recordings must be re-taken.

`harness-smoke-weekly.yml` runs the smoke checks of `test/test_real_adapter_harness_probe.py`
(turn, tool call, permission denied, cancel mid-tool, close then resume, close) every Monday at
the pins and at latest. Latest is the highest release at least 7 days old
(`AGED_DAYS`, `newer_release` in `.github/scripts/kas_node_watch.py`, used by
`test/real_adapters/install_adapters.py --latest`). The run uploads per-leg results that
`.github/scripts/harness_smoke_report.py` reads, and that script already passes every version
string from the artifact through `safe_version`.

### 2.2 The problem

The tested range lags upstream by weeks. claude-agent-acp published 0.118.0 on 2026-12-15 and
0.120.1 on 2026-12-26 while Crew's range is 0.115.x. A user who upgrades the adapter gets the
notice even for a release the smoke has exercised. In
[Harness Smoke Weekly run 52292407735](https://github.com/kirodotdev/KiroCrew/actions/runs/52292407735)
(2026-12-28, head `e7fa7fcfab`):

| Harness | Pin | Latest leg | Latest result |
|---|---|---|---|
| claude | 0.115.0 | 0.118.1 | 6 of 6 pass |
| goose | 1.63.0 | 1.64.0 | 6 of 6 pass |
| pi | 0.0.35 | 0.0.36 | 6 of 6 pass |
| opencode | 1.19.6 | 1.19.6 | 6 of 6 pass (latest is the pin) |
| deepseek | 0.2.2-rc.5 | 0.3.0-rc.4 | resume and close pass; 4 skipped, also at the pin |
| strands | 0.7.0 | 0.7.1 | fail: the exact gate refuses 0.7.1 (#61252) |

The deepseek and strands skips are the stub's: "its model cannot be served by the stub". Codex
is installed by the smoke but not run, because it is not in `SMOKE_BACKENDS`.

A notice that fires on checked releases stops meaning "unchecked", and people learn to ignore
it. Landing upgrade PRs faster does not fix this: each one re-takes every recording, the claude
pin issue #56598 has been open since 2026-12-21, and copilot has no lane at all (#47166).

### 2.3 Prior art: Zed

Zed keeps no per-agent tested range. It installs the
[ACP registry](https://cdn.agentclientprotocol.com/registry/v1/latest/registry.json)'s
`version` as a ceiling (`bounded_npm_package_spec` in Zed's
`crates/project/src/agent_server_store.rs` writes `name@0.0.0 - <version>`, so npm's
`min-release-age` can hold a fresh publish back), and reconnects when the registry version
changes. The registry's own CI checks only that the handshake returns valid `authMethods`.
Zed can trust upstream because the agent owns permissions. Crew enforces its own gate on top of
the harness, so it cannot drop the check; it can let evidence move the check instead of a PR.

## 3. Scope

In scope:
- Exact releases of notice-tier harnesses that pass the full smoke at latest stop drawing the
  tested-range notice.
- No per-release PR for that: one weekly data-only PR for all harnesses.
- An accepted release that later fails is removed.

Out of scope:
- Any refusal gate (opencode, mimocode, antigravity, copilot, strands).
- The claude `tools_allowlist` claim in `HARNESS_GUARANTEES` (open question 2).
- Pins, lockfiles, recordings and what `install.sh` installs.
- A runtime fetch of the accepted set (option B, section 5).
- The deepseek and strands stub gaps. They become eligible once the stub serves their models.

## 4. Design

### 4.1 The signal

An exact release becomes smoke-accepted when one scheduled run shows all of these:
- all six scenarios pass at latest, with none skipped;
- the pin leg is green in the same run, so the harness lane and the stub are healthy;
- the leg's `versions.json` version equals the version the session reported (for deepseek,
  the version read from disk at spawn);
- the release is at least 7 days old. The latest leg already applies `AGED_DAYS`; the report
  re-checks the age from the release's publish time instead of trusting the leg.

A partial pass is not enough. For deepseek and strands the passing subset is resume and close,
and neither scenario reaches a tool call or a permission.

Releases are accepted one at a time, never a line. A pass on 0.118.1 says nothing about a
later 0.118.2: #61267 (a codex release inside its range broke a session) and #42493 (kiro-cli
minors breaking inside the range) are both breaks inside an accepted line.

### 4.2 Which harnesses

Only harnesses in `_TESTED_VERSION_RANGES`: claude, goose, pi, codex (once codex joins
`SMOKE_BACKENDS`), deepseek (once the stub serves its model) and kiro-cli (not smokable today
without a sign-in). The refusal tier is unchanged, for the reasons in section 6.

### 4.3 The data file

A committed file, `src/kiro_crew/acp/smoke_accepted_releases.json`, shipped as package data:

```json
{
  "schema": 1,
  "releases": [
    {"backend": "goose", "version": "1.64.0", "run_id": 52292407735,
     "date": "2026-12-28", "sha256": "<release asset digest>"},
    {"backend": "pi", "version": "0.0.36", "run_id": 52292407735,
     "date": "2026-12-28", "integrity": "<npm dist.integrity>"}
  ]
}
```

Each entry names the backend id, the exact version, the run that accepted it, the run date, and
the npm `dist.integrity` (or, for goose, the release asset's sha256). The run id and digest make
each entry traceable to one artifact; Crew does not check a local install against the digest.

A small loader module reads the file once. An unreadable or malformed file, or an entry with an
unknown backend or an unparseable version, is dropped with a log line, and the check falls back
to the pinned range alone.

### 4.4 The check

`_outside_tested_range` returns `None` for a version listed for that backend, as it already
does for a version inside the range, so `untested_version_issue` and `untested_startup_hint`
draw nothing for it. `_tested_range_label` names the listed releases next to the range, so a
notice for an unlisted release reads, for example, "outside the tested range 0.115.x (also
tested: 0.118.1)".

`_outside_tested_range` also reports whether a release is newer than the range, and
`untested_startup_hint` words its hint by that ("newer than the versions Crew works with ...
To go back"). A release between the range and a listed one (0.118.0 with 0.118.1 listed) is
newer than the range but older than a tested release, so Phase 1 words that case without a
direction: Crew has not tested this release, and these are the tested ones.

The install hints keep what they name today (open question 6): the exact pin for claude
(`CLAUDE_ACP_TESTED_INSTALL`), so a new install matches the recordings, and the major for
codex (`CODEX_ACP_TESTED_INSTALL` installs `@2`, not the recorded 2.15.0).

The file is keyed by backend id and read through the existing table, so the change adds no
harness-identity branch.

### 4.5 The weekly update

The repository does not let a workflow open a PR (harness-auto-update guide), so:
1. `harness_smoke_report.py` writes the candidates, the releases that meet 4.1, as a third
   artifact next to its existing ones.
2. The weekly job on a maintainer's Kiro Crew (Mondays 16:00 UTC, harness-auto-update guide)
   gains one step. It reads that artifact and opens or updates one PR from
   `chore/smoke-accepted-releases` that touches only the data file, then lets it merge through
   PR Readiness like any other PR.

Pins, `test/real_adapters/package.json` and its lockfile, `packaging/acp-adapters/package.json`,
`harness_probe/expectations.json` and the recordings are unchanged. New installs still land on
the pin. The upgrade PRs still move the pin when new recordings are wanted, but nothing
user-facing waits on them. When a pin's range moves past an accepted entry, the same data PR
drops that entry.

### 4.6 Rollback

An entry is removed when any later run is red at that exact release. A red at a newer release
removes nothing older.

Latest moves on each week, so without more work an accepted release is never re-tested against
a newer main. A third matrix leg, `accepted`, in `harness-smoke-weekly.yml` runs each accepted
release that is neither the pin nor latest. To keep that leg bounded and still re-test every
entry, the file holds at most 3 such releases per harness: when a fourth is accepted, the data
PR drops the oldest. Judging by the 2026-12-28 run, a leg takes about 4 minutes. A red there
proposes removing the entry in the next data PR.

Because only the notice reads the file, the worst case of a bad entry is a missing warning. No
gate is disabled. Detection and delivery differ: a failed re-test of the exact release proposes
its removal, but an installed Crew keeps the entry until it upgrades to a Crew release that
carries the removal, the same delivery delay option A has for additions (section 5).

## 5. Where the set lives: options

| Option | For | Against |
|---|---|---|
| **A. Committed data file, one weekly data-only PR** (recommended) | reviewable; ships with the package; works offline; no new trust boundary | users get a new entry, and a removal, with the next Crew release; one PR a week, for all harnesses |
| B. Runtime fetch of a file the smoke job publishes | installed Crews learn a release at once | a network input at a trust boundary; offline behaviour; signing; governance; the smoke workflow is `contents: read` today |
| C. A bot edits the range constants | none over A | bot edits to product code; harder to review; mixes data with the constants refusal gates and tests read |

A is recommended. B can follow later if the release delay of A matters (open question 1).

## 6. Security considerations

What a smoke pass does not prove, and why each related check stays pinned:
- **Real model behaviour.** The stub replies with a scripted text and one `Bash` call.
- **Bundle-read lists.** Copilot's defences are lists read off one release's bundle and "fail
  open on a release that adds an entry" (`agent_sdk/backends_launch.py`). The smoke does not
  enumerate them, so copilot stays exact.
- **Gate internals.** The Strands gate depends on CLI internals and stays exact. The deepseek and
  strands load-marker read-back (`Readback.LOAD_MARKER`, `agent_sdk/backends_routing.py`) runs
  on every session and fails closed; it is not loosened.
- **Security claims.** The claude `tools_allowlist` claim (PR #50107) rests on captures from
  `scripts/capture_tools_allowlist_claude.py`. It stays bound to `CLAUDE_ACP_TESTED_RANGE`,
  and its test keeps reading that constant, not the data file.
- **Settings and mode semantics.** The smoke does not check claude `settingSources` and
  `permissions.deny` handling (`CLAUDE_ACP_SETTING_SOURCES_MIN_VERSION`), the opencode config
  layout, or goose's mid-session `current_mode_update`, whose tripwire "rests on an emission
  this release may not make" (`acp/client_goose_session.py`). Those tripwires keep running; the
  notice tier never turns them off.

Untrusted input. The latest leg installs releases with no lockfile. The 7-day age is the
defence against a malicious fresh publish, and the report re-checks it. Version strings from
the artifact go through `safe_version`. The data PR touches one file, so a reviewer sees each
added or removed release as one line.

## 7. Migration plan

Each phase is one PR and can be abandoned on its own.

**Phase 1: the file and the check.** Loader module, an empty `smoke_accepted_releases.json`
and its package-data entry, `_outside_tested_range` and `_tested_range_label`, the acp-client
and claude-code-provider specs, and tests in `test/test_claude_pi_tested_version_notice.py`,
`test/test_goose_tested_version_notice.py` plus a schema test. Exit criteria:
- with an empty file, every notice is the same as on main;
- a listed exact release draws no notice, and the next patch release of the same line still
  does;
- a malformed file or entry falls back to the range and logs once;
- `HARNESS_GUARANTEES`, `_OPENCODE_TESTED_MAJOR`, `_MIMOCODE_TESTED_VERSION`,
  `ANTIGRAVITY_VERIFIED_VERSIONS`, `COPILOT_VERIFIED_VERSION` and `STRANDS_VERIFIED_VERSION`
  are unchanged, and a test pins that none of them reads the file.

**Phase 2: candidates and the weekly PR.** `harness_smoke_report.py` writes the candidates
artifact; the harness-auto-update guide documents the weekly step. Exit criteria:
- a report test over a recorded `summary.json` lists exactly the releases that meet 4.1, and
  none with a skipped scenario, a red pin leg, a version mismatch or an age under 7 days;
- the weekly step's PR changes only the data file.
The weekly step itself runs on a maintainer's Kiro Crew, so a maintainer has to add it.

**Phase 3: the `accepted` leg.** The third matrix leg and removal on red. Exit criteria:
- a red at an accepted release removes that entry in the next candidates artifact;
- a red at a newer release removes nothing older;
- the file holds at most 3 releases per harness besides the pin and latest, the oldest
  dropped first, and the leg runs every one of them.

**Phase 4: codex in the smoke.** Add codex to `SMOKE_BACKENDS`, drive its scenarios through
`AcpRuntime` as the codex probe does (`test/real_adapters/harness_probe/harness_smoke.py`
builds an `AcpClient` today), and add its package to `PACKAGES` in
`harness_smoke_report.py`. Exit criteria: the weekly summary reports codex at the pin and at
latest. Independent of phases 1 to 3.

Rough size: 5 to 7 files and about 150 to 250 lines plus tests over all phases.

## 8. Backward compatibility

Phase 1 ships an empty file, so behaviour is unchanged until a data PR adds an entry. The file
is package data read at runtime, not something written on a user's machine, so a `git revert`
of any phase fully undoes it. No config key is added.

## 9. Alternatives considered

- **Options B and C**, section 5.
- **Accept the passing line.** Rejected: #61267 and #42493 are breaks inside a line.
- **Accept a partial pass.** Rejected: the subset deepseek and strands pass reaches no tool
  call or permission.
- **Widen the refusal tier too.** Rejected for now, for the reasons in section 6. Open question
  5 asks whether a gate-specific probe could earn copilot or strands a list later.
- **Follow the registry like Zed.** Crew runs its own gate on top of the harness and needs
  evidence that the gate still holds for a release; the registry's CI checks the handshake only.

## 10. Open questions

1. Does one weekly data-only PR for all harnesses meet "no per-release upgrade PR", or is a
   runtime fetch (option B) wanted? Blocks Phase 2's shape.
2. Should the claude `tools_allowlist` claim widen on a BOUNDED capture at latest, or stay on
   the pin? `scripts/capture_tools_allowlist_claude.py` needs no sign-in (a scripted model on
   127.0.0.1), so it could run in the latest leg. This RFC assumes it stays on the pin.
3. Should prereleases be accepted? The deepseek (dsh) pin and its latest are both `-rc` builds.
4. Should the accepted set also cover the goose and pi "verified on" log lines
   (`GOOSE_VERIFIED_VERSION_PREFIX`, `PI_ACP_VERIFIED_VERSION`), which today name only the pin?
5. Strands and copilot: is an exact gate a permanent requirement, or could a gate-specific
   probe (a bundle-list diff, or the load marker plus one interrupt) earn them a version list?
6. Should the install hints keep what they name today? Claude's (`CLAUDE_ACP_TESTED_INSTALL`)
   names the exact pin; codex's (`CODEX_ACP_TESTED_INSTALL`) names the major. Recommended:
   yes, so that a new claude install matches the recordings.

Registry versions for reference, read from the ACP registry on 2026-12-28 at 20:41 UTC:
kiro 3.14.0, claude-acp 0.120.1, codex-acp 2.18.0, opencode 2.6.7, goose 1.64.0, pi-acp
0.0.36, github-copilot-cli 1.0.129, antigravity-acp 1.6.2. They will move.
