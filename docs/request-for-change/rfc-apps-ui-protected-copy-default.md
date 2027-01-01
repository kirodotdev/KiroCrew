---
title: Serve app UI scripts from the protected copy by default
summary: "Nothing on main. Proposes turning `agent.apps_ui_protected_copy` on by default; the code is [#48798](https://github.com/kirodotdev/KiroCrew/pull/48798). Read at main `1cc96c31c2`."
status: draft
author: JLargent42, with Kiro Crew
created: 2026-12-10
last-audited: 2026-12-10
audited-at: 1cc96c31c2
doc-pr: 50864
implementation-prs: [48798]
tracking-issues: [50863]
supersedes: []
superseded-by: []
---

# RFC: Serve app UI scripts from the protected copy by default

**Status:** draft. Nothing in this document is built on main. The code change is
[#48798](https://github.com/kirodotdev/KiroCrew/pull/48798), which waits for a
maintainer to accept this design. Code read at main `1cc96c31c2`. Where this
document and the code differ, the code wins.

## 1. Summary

[#35528](https://github.com/kirodotdev/KiroCrew/pull/35528) added a protected
copy of each app's UI scripts and the setting `agent.apps_ui_protected_copy`,
shipped off. This RFC proposes to change that default to on. The setting stays,
so an owner can turn it off. No stored value is rewritten.

This reverses two maintainer rulings on #35528. The off default was asked for
in [the review that requested changes](https://github.com/kirodotdev/KiroCrew/pull/35528#pullrequestreview-5890916982)
("This repo does not take added strictness by default ... Please keep main's
behaviour as the default"), and the off fallback on an unreadable config was
ruled the same way in [a later comment](https://github.com/kirodotdev/KiroCrew/pull/35528#issuecomment-6900101799).
Section 5.2 items 1 and 2 reverse both. What has changed since: the copy has
been taken on every install since #35528, so the protected path is already
exercised, and section 2 sets out why an opt-in leaves the weaker path on the
installs that need it most. Because this changes a default, it needs a design
sign-off from a maintainer.

## 2. Motivation

The dashboard imports an app's UI module (`/apps/<name>/ui/<entry>`) into its own
origin, so the script runs with the owner's session. Today the route
(`_open_ui_file` in `src/kiro_crew/apps/routes_static.py`) reads `.js` and `.mjs`
files from the app's own folder. A sandboxed process can write that folder, and
the folder can be renamed aside and recreated, so the bytes served are not
always the bytes the gateway installed.

#35528 closed that gap behind an opt-in switch. The switch is only reached by an
owner who finds it in Settings. Every other install keeps the weaker path, and
the people who would gain most (those who run sandboxed agents on content they
do not fully trust) are the least likely to have turned it on.

## 3. Goals

- A default install serves app UI scripts from the gateway's own copy.
- An owner can still turn the behaviour off with one setting.
- An owner who stored `false` is told about the new default and is never
  overridden.

## 4. Non-goals

- No change to how the copy is taken, stored or served. That is the design of
  #35528 and stays as it is.
- No change to non-script files (styles, images, fonts, data), which are still
  read from the app's folder.
- No sandboxed iframe for app UIs, and no signing or hashing of packaged files.
- No rewrite of a stored `agent.apps_ui_protected_copy: false`.

## 5. Design

### 5.1 What exists on main

| Part | Behaviour on main |
|---|---|
| Copy | `src/kiro_crew/apps/protected_app_ui.py` keeps every `.js` and `.mjs` file of an app under `member-records/app-ui/<name>/`. The sandbox masks that place in every mode. |
| When it is taken | Inside install and update, at an owner's registration of a self-managed app, and once at start-up for apps an older build installed (`capture_existing`). The copy is taken whether or not the setting is on. |
| Route | With the setting on, `_open_ui_file` opens a script under the copy. With it off, it reads the app's folder. Other file types always read the folder. |
| Setting | `agent.apps_ui_protected_copy`, a boolean, default `false`. |

### 5.2 The change

1. `agent.apps_ui_protected_copy` defaults to `true` (`sections_agent.py`).
2. `protected_app_ui.enabled()` falls back to on when the configuration cannot be
   read, so an unreadable file does not select the weaker path.
3. A report-only entry in `config/superseded_defaults.py`. `config.json` stores a
   full copy of the schema, so most upgraded installs hold `false` without having
   chosen it. That entry makes `doctor` and `kirocrew config defaults` list the
   setting and print the command that turns it on
   (`kirocrew config set agent.apps_ui_protected_copy true`). It is report-only
   because a stored `false` is also the documented way to read scripts from the
   app's folder, and the gateway cannot tell the two apart.
4. Documentation and `config-baseline.json` follow the new default.

### 5.3 Who is affected

| Install | Result |
|---|---|
| New install, or config with no stored value | Scripts come from the copy. |
| Upgraded install with a stored `false` | No change. `doctor` reports the setting and how to turn it on. |
| Upgraded install that never stored the key | Scripts come from the copy. |

The limit of this change: section 5.2 item 3 says most upgraded installs already
store `false` without having chosen it, and this RFC leaves those unchanged. So
the new default mainly reaches fresh installs. Upgraded installs still reach the
protected path only when their owner acts on the `doctor` note, which is the
same gap section 2 argues against. Q2 asks whether that note should be louder.

### 5.4 What an owner can notice

- A script edited in an app's folder after install is not served until the app is
  updated or registered again. A self-managed app registers again to ship a UI
  change.
- Switching the script source can invalidate an existing startup-module
  approval. An owner who approved an edited `ui.startup` bundle while the
  folder was served has a recorded hash of the folder's scripts. With the
  protected copy on, the gateway hashes the copy instead. On a mismatch the
  dashboard reports `needs-approval`, the module is not mounted, and requests
  for the affected scripts return HTTP 409. The owner refreshes the copy if
  needed, then reviews and approves the bundle the gateway serves.
- A folder under `apps/` that no install, update or registration produced has no
  copy, so its scripts answer 404.
- App Dev Mode: a dev `ui/` root inside the install serves the installed copy of
  scripts. A root outside the install that the operator granted with
  `kirocrew app dev --confirm-out-of-install-root` is still served live.

## 6. Alternatives considered

| Alternative | Why not |
|---|---|
| Keep it opt-in and improve discovery (a prompt, a `doctor` note) | The hardening still reaches only owners who act. The report-only entry already gives a `doctor` note to owners with a stored `false`; a default of off gives fresh installs nothing. |
| Staged rollout: ship on in the insider channel first, then stable | Reasonable, and the setting makes it cheap to undo. The behaviour change is small and has an off switch, and the copy has been taken on every install since #35528, so the data path is already exercised. A staged rollout costs one release of exposure for every stable install. Open question Q1 asks the maintainers to choose. |
| Default on, and also rewrite stored `false` to `true` | Overrides an explicit choice. Rejected. |
| Seal `apps/` read-only in the sandbox | Breaks every app backend and agent that writes app data there. |
| Hash scripts at serve time | Leaves a window between the hash and the stream, and has no good answer on a mismatch. |
| Remove the setting, make it always on | Removes the owner's way back for apps that edit their scripts in place. A later step if no one needs the switch. |

## 7. Compatibility and rollout

- Compatible for reads. The setting and the folder-read path stay, and the off
  path is unchanged. One write path differs: with the setting on, an uninstall
  fails and leaves the app installed if the gateway cannot write the copy's
  withdrawal marker. With the setting off, that failure is logged and the
  uninstall goes ahead. An operator restores write access to the protected
  copy directory and retries.
- Rollout in one PR: [#48798](https://github.com/kirodotdev/KiroCrew/pull/48798).
  It ships with the next release on the normal channels.
- Rollback: set the effective value to `false`. It applies on the next script
  request, with no restart. Reverting the shipped default needs a deployed
  build, and it does not override a saved value: after first boot with the
  new default, `config.json` holds `true`, and a build with the old default
  still reads that saved `true`.
- Exit criteria, each testable:
  - A fresh config loads `true` and `enabled()` is true.
  - A stored `false` loads `false` and the route reads the app's folder.
  - The route tests in `test/test_protected_app_ui.py` pass under the real
    default.
  - `kirocrew config defaults` lists a stored `false` as report-only.

## 8. Security considerations

- The change narrows who can influence code that runs in the owner's dashboard
  session. A sandboxed process can no longer replace a script by writing to the
  app's folder, because the route does not read scripts from there.
- The copy is kept under a place the sandbox masks in every mode and the agent
  file tools refuse. The route applies the same pinned open and checks as before.
- Failure mode: if the copy for an app is missing, its scripts answer 404 and the
  app does not load. This fails closed. It never falls back to the folder.
- Unreadable configuration selects the protected path.
- The report-only entry does not change a stored value, so no owner's explicit
  choice is lost.
- This RFC does not claim the change closes every way to alter dashboard code. It
  covers the script bytes the route serves.

## 9. Open questions

| # | Question | Proposed default |
|---|---|---|
| Q1 | Ship on in one step, or first in the insider channel? | One step, with the setting as the off switch. |
| Q2 | Should a later release tell owners with a stored `false` more loudly (for example a dashboard notice)? | No. Keep it to `doctor` and `config defaults`. |
| Q3 | Should the setting be removed after a few releases? | Decide after the default has shipped; not part of this change. |
