---
title: Let the owner start scheduled jobs while the host sign-in has expired
summary: "Superseded 2026-12-17 by [rfc-cron-host-sign-in-per-job.md](rfc-cron-host-sign-in-per-job.md): the maintainer buluoray ruled one gateway-wide switch the wrong shape. Nothing of it shipped."
status: superseded
author: buluoray
created: 2026-12-16
last-audited: 2026-12-17
audited-at: 09be67772f
doc-pr: 54411
implementation-prs: []
tracking-issues: [54407]
supersedes: []
superseded-by: [rfc-cron-host-sign-in-per-job.md]
---

# RFC: Let the owner start scheduled jobs while the host sign-in has expired

- Status: superseded by [rfc-cron-host-sign-in-per-job.md](rfc-cron-host-sign-in-per-job.md)
  on 2026-12-17: the maintainer buluoray ruled one switch for all jobs the wrong
  shape, since whether a job needs the host sign-in differs per job. Nothing of
  this design shipped. The original status line follows.
- Status: accepted. The maintainer buluoray decided it on 2026-12-16: add an
  option so the person chooses whether scheduled jobs run only while the host
  sign-in is valid, with a seam if one is needed. Nothing is on main yet. Claims about today's code were
  checked at `09be67772f` (main).
- Author: buluoray
- Issue: #54407

## 1. Today

On an edition whose tools sign in with the host's own credential,
`IdentityProvider.credential_freshness()` says when that credential has
expired. Before a scheduled agent turn starts, the cron callback asks it
(`slack/gateway_runtime/cron_fire.py::_awaits_host_sign_in`, called for a
message job and for a bot's goal check-in or stale-wake tick). An expired answer
leaves the run unstarted, keeps a one-shot due, and tells the owner the
edition's remedy once per wait
([learn-cron-dashboard](../system-specs/modules/learn-cron-dashboard.md)).

The hold covers every scheduled agent turn. It also holds a job that calls no
tool that needs the sign-in. The model call does not use the host sign-in, so
such a job would have run and worked, as it did before the hold existed.

`cron.sign_in_notice` (#50860) turns off the notice only. The run is still held.

A user reported this: since the hold shipped, a sign-in that lapses overnight
holds every morning job, also jobs that use no such tool.

## 2. Decision

One gateway-wide setting, `cron.wait_for_host_sign_in`, boolean, default `true`.

| Value | A scheduled agent job while the host sign-in reads expired |
|---|---|
| `true` (default) | Waits, as today. Notice, history rows and one-shot retry unchanged. |
| `false` | Starts. A tool that needs the sign-in fails inside the run with its own error. No sign-in notice. |

Manual Run, command jobs and script jobs are unchanged: they never waited.

The setting is read from the live config at each run (`live.snapshot()`, else
the boot config), as `cron.sign_in_notice` is, so a change needs no restart.
With it off, `_awaits_host_sign_in` answers `False` before it asks the edition,
so no probe runs.

### The seam: `IdentityProvider.has_host_credential()`

The setting means something only on an edition that has a host sign-in. The
Settings page must not list it elsewhere. `credential_freshness()` cannot
answer that cheaply: it reads the credential, and the page builds its list on
every load.

New v1 method on the `IdentityProvider` Protocol, no `CONTRACT_VERSION` bump:

```python
def has_host_credential(self) -> bool:
    """Whether the edition's tools sign in with the host's own credential at all."""
```

- A static answer. It reads no credential.
- Public `DefaultIdentityProvider` returns `False`.
- An edition with a host sign-in returns `True`.
- The core calls it under `safe_context_call` with fallback `False`, so a
  companion built before the method lists nothing and breaks nothing.

`dashboard/config_all_settings.py` lists `cron.wait_for_host_sign_in`
(Settings > Advanced) only when the seam answers `True`. Where it is not listed,
the generic PATCH route refuses it too. A hand-written value in `config.json`
still works on any edition; on the public edition it changes nothing, because
`credential_freshness()` answers `None` there.

## 3. What the person sees

Settings > Advanced, on an edition with a host sign-in:

> **Run scheduled jobs only while signed in**
> On, a scheduled agent job waits while this computer's sign-in has expired.
> Off, it starts anyway, and a tool that needs the sign-in fails.

| Case | Today | Setting on (default) | Setting off |
|---|---|---|---|
| Job uses no sign-in tool, sign-in expired | `Not run` | `Not run` | Runs, `success` |
| Job calls a sign-in tool, sign-in expired | `Not run` + remedy | Same | Runs; that tool fails with its own error |
| Sign-in valid | Runs | Runs | Runs |
| Manual Run, command or script job | Runs | Runs | Runs |
| Public edition | Runs; setting not listed | Same | Same |

## 4. Options weighed

| Option | Why not |
|---|---|
| No setting; start every run and stop it at the first tool that fails for the sign-in | A larger change across the turn stream, the verdict and the one-shot retry. A partial run may leave side effects. The maintainer chose the setting. Can follow later. |
| A per-job flag | Needs the job schema, API, Schedule form and the cron tool. Bigger than the report needs. |
| Hold only when the job's agent mounts a sign-in server | Shell commands and skills can use the sign-in too, so the guess misses. |

## 5. Not doing

- Showing the sign-in notice when a tool fails for the sign-in while the setting
  is off. That needs the point-of-failure work in §4. With the setting off, the
  tool's own error is what the run shows, as before the hold.
- Hiding `cron.sign_in_notice` on the public edition. It is listed there today;
  changing that is a separate change.

## 6. Tests

- `test/test_cron_host_sign_in_hold.py`: off, an expired sign-in starts a
  message job and a bot's goal check-in and stale-wake tick, the edition is not
  asked, nobody is told; on by default, the run is held and the owner is told.
- `test/test_config_all_settings.py`: the key is listed and editable only when
  the seam answers `True`; not listed for the public default, for `False`, or for
  a companion without the method.
- The edition's own package tests its `has_host_credential()` answer.
