---
title: Computer Use refuses terminals and OS permission prompts by default
summary: "Nothing built; a maintainer decision is requested (its section 6). Answers [#55733](https://github.com/kirodotdev/KiroCrew/issues/55733): verified at `b1f3211dbc`, `policy._DENIED_BUNDLE_PREFIXES` in `computer_use/policy.py` holds only `kirocrew_self`, so `check_app` allows an open terminal and an OS sign-in or consent prompt, while the per-OS launch lists refuse to start the terminals they recognise."
status: draft
author: inariku
created: 2026-12-19
last-audited: 2026-12-22
audited-at: b1f3211dbc
doc-pr:
implementation-prs: []
tracking-issues: [55733]
supersedes: []
superseded-by: []
---

# RFC: Computer Use refuses terminals and OS permission prompts by default

- Status: draft. Nothing built on main. Claims about today's code were checked at
  `b1f3211dbc` (main, 2026-12-22). Answers [#55733](https://github.com/kirodotdev/KiroCrew/issues/55733) (opened first, see 6).
- It changes a default main records as a maintainer's posture (2.2): accepting it needs
  a decision entry superseding that posture for the categories accepted (choices: 6).

## 1. Summary

Computer Use refuses one kind of window by default: Kiro Crew's own, because driving
it would let the agent change its own security settings (`policy._DENIED_BUNDLE_PREFIXES`,
row `kirocrew_self`). This RFC proposes two more rows in the same table, each for a
kind of window defined by its purpose:

1. **interactive command lines** (`terminal`): windows whose purpose is to run each
   line typed into them, as the operator, when Return is pressed (Terminal, iTerm2,
   Windows Terminal, cmd, PowerShell, GNOME Terminal, Konsole, ...);
2. **OS grant prompts** (`os_authorization`): windows whose purpose is to take an
   administrator sign-in, an elevation consent or a privacy permission from the person
   at the machine (macOS SecurityAgent and the Accessibility prompt, Windows UAC
   consent and the credential prompt, Linux polkit agents).

The RFC does not claim to close Computer Use's path around the agent's sandbox. Every app
Computer Use drives runs outside that sandbox, and other kinds of window reach the same
files in more steps (5.3). It argues these two earn a floor where an editor does not:

- one keystroke into a command line runs an arbitrary command as the operator; an
  editor needs the agent to compose and save a file;
- the launch guards already refuse to start the terminals they recognise, for this
  reason; the row draws that line for open terminals and the launches they miss (5.4);
- the agent has its own sandboxed shell tool for the work a terminal does, and an OS
  grant prompt exists to get a person's decision, so answering it is never the task;
- the ChatGPT desktop app's Computer Use draws the same line (section 2.5).

Same check (`policy.check_app`) and refusal text; no new `computer_use.*` scope,
capability row or tier. Password managers, browsers and System Settings stay drivable.

## 2. Motivation

### 2.1 What main does

`policy.check_app` refuses, in order, a built-in row, an `extra_denied_apps` entry and
anything outside a non-empty `allowed_apps`. The table has one row, whose comment says
it "deliberately covers nothing else -- not terminals, password managers, System
Settings, or system auth dialogs"; pinned by
`test_computer_use_gate.py::TestTheOneRetainedRefusalIsNotHere::test_a_terminal_is_no_longer_refused_by_policy`.

Other places draw a line at terminals:

- **Launch.** `launch_macos._REFUSED_BUNDLES`, `launch_windows._REFUSED_EXECUTABLES`
  (both by name) and `launch_linux` (by desktop entry, `ERR_TERMINAL`) refuse to start
  the terminals they recognise, because typing into one "would reach a shell with none of
  the denied-command rules a `bash` tool call passes" (`_REFUSED_BUNDLES`). The macOS
  list has no Ghostty, and an open terminal is listed, read and typed into.
- **Typed text.** `policy.check_input_target` runs typed text through the shell gate.
  Since 2026-12-09 every built-in denied-command row ships off, so by default the scan
  refuses only environment-credential reads, oversize text and pinned rules
  (`security.is_sensitive_bash_command`, `policy.typed_text_denied`).

### 2.2 What main already decided

**The spec's posture.** `docs/system-specs/modules/computer-use.md`, "Known
limitations", "The keystone is the whole security boundary", names this path and the
fix this RFC proposes, and rejects the fix:

> **typing into a terminal window reaches a shell without passing the command deny
> floor.** ... There is no per-app terminal denylist entry: one is incomplete by
> construction (an IDE's embedded terminal never matches it) and blocks legitimate use
> on the operator's own machine. ... Stated here because it is the sharpest edge of
> the one-opt-in posture.
>
> This is a single-user-machine posture: the operator is trusted with their own
> desktop, and the product optimises for the feature being usable rather than for
> containing a compromised agent. A deployment that needs the latter should not enable
> computer use.

**The 2026-12-09 decision** (bolichen97) turned every built-in denied-command row off
(`docs/decisions/2026-12-09-built-in-denied-command-rules-ship-off-and-owners-turn-them-on.md`):

> The ruling accepts the cost: a prompt-injected agent can run commands those rules
> used to refuse ... That includes the self-protection rows that guard the gateway and
> the sandbox themselves and have a toggle ...: with them off, an agent can mint a
> dashboard token, stop the gateway, or reach this machine's own sshd unless the owner
> turns them on or a governance pin keeps them.

So the ruling put known paths around the sandbox and around the self row behind an
owner opt-in. It did not keep them closed. It also says new sessions must not "turn
built-in rules back on by default, or add implicit limits to Trust or YOLO, without a
new maintainer decision entry that supersedes this one."

**AGENTS.md, "Built-in deny rules stay opt-in":** "Only the floors with no toggle,
governance pins and the owner's own rules apply with nothing turned on. Never make a
built-in row enforced by default without a new decision entry". Its AUTOSDE rule
(`built-in-deny-rules-stay-opt-in`) covers the denied-command files, not
`computer_use/policy.py`, but the rows proposed here are default-on refusals of the same
kind and are read against it.

Accepting this RFC supersedes the spec's single-user posture statement for the
categories accepted, replaces its "no per-app terminal denylist entry" sentence, and
needs a decision entry. The RFC agrees the list is incomplete by construction (5.3)
and disputes that this makes the floor worthless (section 1). It agrees the terminal
row blocks legitimate use, which is why section 6 offers opt-out and opt-in shapes.

### 2.3 What a terminal reaches

A line typed into a terminal runs as the operator, outside the agent's OS sandbox. The
write side is the main point. `sandbox_leaves._CREW_READONLY_LEAVES` mounts the files
that set the agent's ceiling read-only for every agent tool, in every sandbox mode
(`security_policy.json`, `admission_policy.json`, `profiles`, `denied_commands.json`,
`computer_use.json`, `config.json`, `config.local.json`, among others). A typed line is
not an agent tool, so that seal does not apply to it. The self row exists to stop the
agent widening its own ceiling; this is the same result through a different window.

The read side is smaller than it may look. The agent's shell tool can already read
`~/.aws` (hidden at `cc` and `strict`) and SSH keys (hidden at `strict`), per
`security/paths.py`. A terminal adds `~/.gnupg` and the crew-home leaves
`sandbox_leaves._CREW_HIDDEN_LEAVES` masks (for example `.env`) in every tier, and the
hidden credential homes at the stricter tiers. Every rendered Computer Use result
passes `policy.redact_result`, which masks credential-shaped text.

### 2.4 What an OS grant prompt does

An administrator sign-in prompt, a UAC consent prompt, a polkit prompt, a TCC consent
prompt and the macOS Accessibility prompt each exist to get a decision from the person at
the machine. A password box in one is refused as a secure field (`ElementRec.secure`,
`REFUSAL_SECURE_TARGET`). An Allow, OK or Yes button needs no password, and `check_app`
does not refuse it. Whether a synthetic press lands is not measured: macOS may drop
synthetic events sent to these prompts, and on Windows the secure desktop and UIPI (which
stops a medium-integrity process from driving a higher-integrity window) keep
`consent.exe` out of reach by default. Phase 0 measures each case and decides each
identifier (9).

### 2.5 What the ChatGPT desktop app does

The ChatGPT desktop app's Computer Use (also started from Codex; its macOS permission
entry is "Codex Computer Use") says ([learn.chatgpt.com/docs/computer-use](https://learn.chatgpt.com/docs/computer-use), read 2026-12-19): "The feature can't automate terminal apps or ChatGPT itself, since
automating them could bypass ChatGPT security policies. It also can't authenticate as
an administrator or approve security and privacy permission prompts on your computer."

That product puts this floor next to a per-app approval ("ChatGPT asks for your
permission before it can use an app on your computer"). Kiro Crew removed its
interactive-approval floor (spec, "What is enforced, and what is not"), and AGENTS.md
forbids adding approval ordinals back, so the floor matters more here.

## 3. Goals

- A terminal or an OS grant prompt that the rows name is refused as a target, by
  default, on macOS, Windows and Linux.
- A window that only mentions one (an editor on `terminal.py`, a browser tab about
  PowerShell) is still allowed, except the Windows title case in 5.2.
- Every residual case is stated in this RFC and in the spec, not discovered later.

## 4. Non-goals

- No new `computer_use.*` scope, capability row, approval ordinal or pointer permit
  (AGENTS.md); no change to denied-command rules, Trust, YOLO or launch-guard lists,
  though launch outcomes change (5.4).
- Not the old five-category list, not a complete shell fence, and not a sandbox for
  the apps Computer Use drives (5.3).
- Settings pages that grant a right with no prompt (the privacy pages of System
  Settings, Windows Settings and GNOME Settings), unless phase 0 finds one (phase 2).

## 5. Design

### 5.1 Two rows in the built-in table

| Category | Refusal reason | Identifiers (bundle-id or program-file prefixes) |
|---|---|---|
| `terminal` | a terminal runs typed commands outside the agent's sandbox | macOS: `com.apple.Terminal`, `com.googlecode.iterm2`, `com.mitchellh.ghostty`, `net.kovidgoyal.kitty`, `com.github.wez.wezterm`, `org.alacritty`, `dev.warp.Warp`, `co.zeit.hyper`. Windows: `windowsterminal.exe`, `openconsole.exe`, `conhost.exe`, `cmd.exe`, `powershell.exe`, `powershell_ise.exe`, `pwsh.exe`, `mintty.exe`, `git-bash.exe`, `git-cmd.exe`, `bash.exe`, `sh.exe`, `wsl.exe`. Linux: `gnome-terminal`, `org.gnome.Terminal`, `kgx`, `org.gnome.Console`, `ptyxis`, `app.devsuite.Ptyxis`, `konsole`, `org.kde.konsole`, `xterm`, `uxterm`, `xfce4-terminal`, `mate-terminal`, `lxterminal`, `qterminal`, `tilix`, `com.gexperts.Tilix`, `urxvt`, `rxvt`, `alacritty`, `wezterm` |
| `os_authorization` | it asks the operator to grant a permission or sign in as an administrator | macOS: `com.apple.SecurityAgent`, `com.apple.accessibility.universalAccessAuthWarn`, `com.apple.UserNotificationCenter`. Windows: `consent.exe`, `credentialuibroker.exe`. Linux: `polkit-`, `lxpolkit`, `lxqt-policykit-agent`, `xfce-polkit` |

`com.apple.Terminal`, `com.apple.SecurityAgent`, `com.apple.UserNotificationCenter`,
`com.apple.accessibility.universalAccessAuthWarn` and `com.mitchellh.ghostty` were read
from the bundles' `Info.plist` on macOS 26.7.3; phase 0 checks the other ids.

**Against the launch guards.** The row names each command-line program on the macOS and
Windows lists, plus two terminals they lack (Ghostty, `windowsterminal.exe`), except:

- `wt.exe` starts `WindowsTerminal.exe`, which the row names. `wscript.exe` and
  `cscript.exe` have no window of their own; their console is covered as in 5.3.
- `mshta.exe` runs the page it was started with; `regedit.exe` and `reg.exe` edit
  settings. None is a command line (5.3: script runners, editors).
- `msiexec.exe`, `rundll32.exe`, `regsvr32.exe`, `installutil.exe`, `cmstp.exe` run what
  they are started with; their windows are installers or dialogs.
- macOS `xterm`: it runs under XQuartz, which owns every X11 window, so a row would
  refuse every X11 app (checked in phase 0). Linux: the launch guard refuses a desktop
  entry with `Terminal=true` or a `TerminalEmulator` category; a running window carries
  neither.

### 5.2 Matching, and how it misses

`denied_rule_for` matches a row by bundle-id prefix, name substring or title substring.
The new rows use bundle prefixes only. On Windows, `_deny_subjects` adds the window
title to the bundle and name subjects, so a name substring such as `terminal` would
refuse a Visual Studio Code window titled `terminal.py`. A program file keeps its
`.exe` for the same reason.

Every row runs on every platform. So each bare word in the table also refuses a Windows
window whose title starts with it: `konsole`, `xterm`, `uxterm`, `urxvt`, `rxvt`, `kgx`,
`ptyxis`, `tilix`, `alacritty`, `wezterm`, `qterminal`, `lxterminal`, `gnome-terminal`,
`xfce4-terminal`, `mate-terminal`, `lxpolkit`, `lxqt-policykit-agent`, `xfce-polkit`,
`polkit-`, and the program files (`cmd.exe...`). The rule is "distinctive words only": a
bare word is listed only when it is not an ordinary word. That leaves out Linux
terminals named `kitty`, `foot` and `terminator`. A false positive is visible and names
the target, the same trade the self row's title rule makes.

The identity is the name the shipper or starter of a program chose. On Linux,
`linux_driver_apps._app_ref` uses the Flatpak id or the executable's basename. So the
rows miss a terminal run by an interpreter (it reports the interpreter), a Flatpak id
not in the table, a terminal not in the table, and a renamed copy.

Nothing stands behind the list for what it misses: the table comment on main names "the
governance `apps` ruleset" and the input-text scan as layers on top, but no ruleset for
apps exists (`git grep`), and the scan's built-in rows ship off.

### 5.3 What stays drivable, stated rather than discovered

- Password managers, browsers and System Settings as a whole.
- Every app Computer Use drives runs as the operator, outside the agent's sandbox (the
  spec says so of the apps it starts, under "The keystone primary enable" and "The native
  Linux driver"). Kinds of window that reach the same files in more steps, and that the
  rows do not name:
  - editors and file managers that can save a file into the data home;
  - script editors and automation apps that run a document on request;
  - launchers and file managers that run a file they are asked to open, where the
    command starts before any terminal window exists;
  - a terminal embedded in another app (an IDE, a browser's developer console);
  - on Windows, an interpreter's own console window when no listed terminal hosts it
    (which identity a console window reports is a phase 0 question).
- GNOME's polkit prompt, which gnome-shell draws itself. No identity row can name it
  without refusing the shell. Whether its password box reports a password role is a
  phase 0 question; GTK 4 entries do not report `ROLE_PASSWORD_TEXT` (`atspi_tree`).

### 5.4 Where the change shows

- A targeted call: `'com.apple.Terminal' is a blocked target for computer use (a
  terminal runs typed commands outside the agent's sandbox).`
- `computer_list_apps` leaves blocked apps out and says so (#40237); `kirocrew
  computer doctor` prints three categories under "Always-blocked targets".
- The desktop agent: `read_front_app` returns no app while a terminal is in front, so
  the request entry reads "Front app: unknown" and "Front window: unknown"
  (`request_entry_text`), and "help me with the error in my terminal" needs the person
  to paste the text. `_is_kiro_crew` keeps reading only the self category.
- **Launches.** `computer_launch_app` runs `check_app` on the requested name
  (`tools._launch_probe`), then the platform guard while resolving it, then `check_app`
  on the resolved app (`permit` in `backend.run_launch`). No launch refused today is
  allowed; three outcomes change (under (b2), (1) and (2) once an owner adds the entry).
  (1) A terminal the row names and the guard does not is refused before it starts:
  Ghostty on macOS (phase 0 checks Windows and Linux). (2) A request starting with an
  identifier of either row (`xterm`, `cmd.exe`, `consent.exe`) gets the row's refusal
  instead of today's answer. (3) Under (b1) an `allowed_apps` entry admits an open
  terminal, never a launch, even of one already open. 6(d) asks whether this stays.

### 5.5 Opt-out shapes, with no new keystone key

- **`allowed_apps` admits an open terminal-row app** (never its launch, 5.4); the self
  row and the `os_authorization` row stay unadmittable. No new key: `allowed_apps` is
  already on the keystone and operator-only. Cost: a non-empty `allowed_apps` limits
  Computer Use to the listed apps (`check_app`, `_allow_refusal`), so an operator with no
  allow-list who names Terminal also narrows everything else; this RFC keeps that
  meaning. Two properties change. (b1) makes `terminal` the one built-in row an
  operator's `allowed_apps` can lift, superseding "never overridable" (`check_app`'s
  docstring, the table comment, the spec) for that row. And an entry admits a
  terminal-row app only when it equals one of that row's identifiers, case-folded, not
  when it is a substring of one, and on Windows only through `_allow_refusal`'s anchored
  program check; today's allow match is a substring (`_matches_operator_pattern`), so a
  vendor prefix would otherwise lift the floor.
- **Opt-in through `extra_denied_apps`.** Ship no `terminal` floor. Settings offers the
  row's identifiers as one entry that writes them into `extra_denied_apps` (an existing
  key). This matches 12-09: the owner turns the protection on. Operator entries match
  by substring and also read the title (`_matches_operator_pattern`), so they refuse
  more windows than the floor's prefixes would.
- **A keystone boolean** is not proposed: a third on/off row against AGENTS.md's Computer
  Use invariant, which needed a ruling for `keep_screen_awake` (#49818).

## 6. Decision requested (bolichen97)

The two rows can be accepted separately.

**(a) `os_authorization` as a floor.** It costs ordinary work almost nothing: answering
an OS grant for the person is never the task. Each identifier is kept or dropped by
phase 0's result. Needs a decision entry because it is a default-on refusal.

**(b) `terminal`, in one of two shapes.**
- (b1) default-on floor, with the `allowed_apps` opt-out in 5.5;
- (b2) opt-in that matches 12-09: no floor, the `extra_denied_apps` one-click entry in
  5.5, and the spec's terminal paragraph kept.

(b1) is "a removed or replaced user-facing capability" (CONTRIBUTING.md): by
default the agent can no longer drive an open terminal.

**(c) Recommendation: (a) and (b1).** The 12-09 ruling weighed owners who "hit refusals
for ordinary work". Driving a terminal should rarely be the agent's ordinary path,
because it has its own sandboxed shell tool (unmeasured; the SEL audit can measure it),
so a default-on refusal should cost few owners anything, and those it costs have an
operator-only control (at the cost in 5.5). Opt-in (b2) reaches only owners who read
about it; for what the spec calls "the sharpest edge of the one-opt-in posture", that is
the wrong default. If the maintainer holds that 12-09 rules out a default-on terminal
refusal, (a) with (b2) is the fallback: the `os_authorization` row stands on its own
reason. Issue #55733 asks the same question.

**(d) Launches (5.4).** Recommended, with no launch code: the built-in rows reach both
launch checks, so the agent cannot start a terminal it is then refused on. Or they stay
out (`check_app` skips them for an `ANCHOR_LAUNCH_TARGET` ref): launches behave as today,
and on macOS the agent can start Ghostty, then is refused on its window.

## 7. Backward compatibility

Under (b1), an operator who asks the agent to read build output in Terminal or type into
PowerShell gets a refusal, and launches change as 5.4 says. The agent's own shell tool is
the path for that work; a step only the terminal can do is the operator's, or
`allowed_apps` admits the terminal (5.5). Under (b1), phase 1 also changes `check_app` to
skip the `terminal` row on an exact, case-folded `allowed_apps` match (anchored on
Windows) for any ref but a launch's, and replaces "never overridable" and "no mechanism
to remove an entry" for that row in its docstring, the table comment and the spec.

Readers of the table: `policy.check_app` and its callers (`tools._dispatch` step 5,
the `service` list and walk filters, the launch probe in `tools`), `denied_rule_for`
(`apps_windows._denied_title`, `computer_use_desktop_agent._is_kiro_crew`),
`blocked_app_categories` (`computer_use/cli.py`), and tests using a terminal as a target.

Prose phase 1 updates: the spec's "What no longer refuses", listing paragraph,
dispatch step 5, and the terminal paragraph and posture statement of "The keystone is
the whole security boundary"; the table comment (the governance `apps` line) and the
self row's "covers nothing else"; `TestDenylistCaseFolding`'s docstring
(`test_computer_use_snapshot_macos.py`); `TestTheOneRetainedRefusalIsNotHere`; and
`rfc-remote-computer-use.md` ("Terminals stay drivable, as they are locally").

The `check_input_target` and `launch_macos.target_identity` docstrings and the
`FAKE_TERMINAL_APP` comment say terminals are refused. Under (b1) they become true
again, except `check_input_target`'s "refused wholesale", which an allow-list lift
makes inexact; under (b2) all three stay false and need the edit.

## 8. Security considerations

- Fails safe: an identifier that is missing or wrong leaves today's behaviour for that
  app, and a false positive refuses visibly.
- The rows are code, matched against identities the drivers already read. They only
  narrow (the (b1) lift included): a floor where one input becomes a command or a grant,
  no boundary for the windows in 5.3 and no container for a compromised agent; whoever
  ships or starts a program chooses the identity they match (5.2).
- If phase 0 finds a synthetic press reaching an OS prompt past a protection meant to
  stop synthetic input, that is reported privately under SECURITY.md, not added here.

## 9. Plan

**Phase 0, probe (no code).** On macOS 26, Windows 11 and Ubuntu (GNOME on X11, and KDE),
open each prompt by hand and record the identity `computer_list_apps` reports, whether
`computer_get_state` reaches its buttons, and whether a synthetic press lands, tried only
on Cancel or Don't Allow so nothing is granted: the admin sign-in, a TCC consent prompt,
the Accessibility prompt, a Keychain prompt, Gatekeeper's open confirmation, UAC with the
secure desktop on and off (UIPI), a polkit prompt, and whether gnome-shell's polkit
password box reports a password role. On Windows, record whether a console window reports
the console host or the attached program, for a shell and for another console program.
Open the privacy pages of System Settings, Windows Settings and GNOME Settings and record
whether a switch grants a right with no prompt. Check each identifier in 5.1 on a real
install, and whether the Windows and Linux launch guards miss a terminal the row names.
Exit: a window-to-identity table here; each `os_authorization` identifier marked keep
(fail-safe) or drop.

**Phase 1, one PR, after the decision entry.** The accepted rows and shape, tests first,
and the prose in section 7. Exit: `test_computer_use_os_trust_refusal.py` refuses each
listed terminal and prompt on each platform, allows a window that only mentions one, and
pins the accepted `allowed_apps` and launch behaviour (5.4, 6(d));
`TestTheOneRetainedRefusalIsNotHere` pins the new contract.

**Phase 2, if phase 0 finds a settings switch that grants a right with no prompt.** A
rule for that pane (the app and the pane together); the table cannot express it today.

## 10. Alternatives considered

- **Keep main's behaviour.** The spec documents the gap; section 1 argues the cost.
- **Refuse typing into a terminal, keep reading it.** Keeps "read my build output", but
  a click can still paste and run, and it needs a per-tool rule in `check_input_target`.
- **Rows for every window that can reach the data home, or the old five-category
  list.** Not proposed: the spec rejects both, and editors are ordinary work.

## 11. Open questions

1. Does a target refusal that holds in every approval mode count as an implicit limit
   on Trust or YOLO under 12-09? Section 2.2 assumes a decision entry either way.
2. Which process draws a TCC consent prompt on macOS 26 (phase 0)? Do Gatekeeper's
   confirmation (`com.apple.coreservices.uiagent`), `NetAuthAgent` and
   `EscrowSecurityAlert` belong in the row? Each also shows dialogs that grant nothing.
