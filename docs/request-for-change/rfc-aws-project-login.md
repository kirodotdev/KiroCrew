---
title: AWS project login — connect a new AWS experience project to Kiro Crew with the fewest hand steps
summary: "Accepted 2026-12-08 by maintainer bolichen97, as written, in [the sign-off on #48917](https://github.com/kirodotdev/KiroCrew/pull/48917#pullrequestreview-6232985985). Nothing built; it changes no code. Answers [#48909](https://github.com/kirodotdev/KiroCrew/issues/48909). The sign-off does not name ruling R1 in its §8; R1 stays open with a maintainer, and the entry of PR 2 waits on it. Amended 2026-12-15, after the sign-off: its §7 \"Spend\" line and §12 setup-prompt line follow the 2026-12-09 decision that built-in denied-command rules ship off. Verified at `25b1696aef`: AWS Control sorts an `aws login` profile as `other` and its Reconnect hint is `aws configure --profile <name>` (`reconnect_plan` in `apps/builtins/aws_control/backend/accounts.py`), the project pill says `expired` only for SSO (`aws_project_profile.py`), and the `aws_access` hints name \"ada or SSO\" only. Proposes a `login` profile kind with the `aws login` command and hints, and a Run in terminal button on AWS Control's Reconnect panel that adds `--remote` off a loopback host, in two PRs; the `aws_access` confirm card is unchanged."
status: accepted
author: iamwhatever
created: 2026-12-07
last-audited: 2026-12-07
audited-at: 25b1696aef
doc-pr: null
implementation-prs: [53160]
tracking-issues: [48909]
supersedes: []
superseded-by: []
---

# RFC: AWS project login

**Status:** accepted. Maintainer bolichen97 accepted this document as written on
2026-12-08, in
[the sign-off on this PR](https://github.com/kirodotdev/KiroCrew/pull/48917#pullrequestreview-6232985985).
PR 1 (§6.1) is on main, with PR 2's words (§6.2) and no Run button: an
app's page has no seam to the Terminal panel. It answers
[#48909](https://github.com/kirodotdev/KiroCrew/issues/48909). The sign-off does not
name the one ruling this document asks for (§8, R1). R1 stays open with a
maintainer, and PR 2's Run button waits on it (§10). Amended 2026-12-15, after the
sign-off: the "Spend" line in §7 and the setup-prompt line in §12 now follow
`docs/decisions/2026-12-09-built-in-denied-command-rules-ship-off-and-owners-turn-them-on.md`;
those two lines were read at `origin/main` `7657cb7833`. Every other Kiro Crew claim was read at `origin/main`
`25b1696aef` and cites a file and a symbol (the pull request that added this
document lists the line numbers at that commit); every AWS claim links the public AWS page it comes from, read on
2026-12-07. Nothing was run against AWS and no sign-in was run. What could not be
checked is written "not confirmed".

## Summary (for a reader who is not an engineer)

1. AWS's new sign-up, "the new AWS experience", puts your work in a *project*.
2. A Crew chat can already work on a project. Today you set it up by hand in a
   terminal: about six steps the first time, and three again every 12 hours.
3. Crew also gives the wrong advice when the sign-in runs out.
4. This RFC brings that to one click plus the browser page AWS shows, the first
   time and every 12 hours.
5. AWS keeps two steps with you: picking the project in your browser, and
   approving again in the browser after 90 days.
6. Crew writes the right command and puts it in your own Terminal panel after you
   confirm. It never asks for a sign-in code in a chat or in Slack.
7. The yes card that guards each AWS account and role stays exactly as it is.
8. No new page, setting, route or service. About 200 lines in two PRs.
9. One maintainer ruling is asked for: whether a Run button for this command fits
   two earlier decisions (§8).
10. Four points need one real try with a project before the hidden-folder route
    can be called working (§9).

## 1. Motivation

### 1.1 What AWS gives a local tool

| Fact | Source |
|---|---|
| A project is an AWS account plus sharing settings; your projects form your organization. | [Sign up for AWS (new)](https://docs.aws.amazon.com/accounts/latest/reference/sign-in-new.html) |
| A local tool gets a project's credentials with `aws login` (AWS CLI 2.32.0 or later). The browser opens and you choose the project; "You still complete sign-up and choose your project in your browser." | [Sign up for AWS (new)](https://docs.aws.amazon.com/accounts/latest/reference/sign-in-new.html), "Sign up using the AWS CLI"; [CLI login](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sign-in.html) |
| The credentials are temporary. The CLI refreshes them; the session lasts at most 12 hours, then you run `aws login` again. AWS can renew for 90 days; after that you grant access in a browser again. | [CLI login](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sign-in.html); [Connect an AI coding tool](https://docs.aws.amazon.com/accounts/latest/reference/connect-ai-coding-tool.html), "Considerations" |
| `aws login` writes a profile with a `login_session` line and a `region` line, and a token cache under `.aws/login/cache`. No long-term key is stored. | [CLI login](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sign-in.html), "Generated configuration file", "Cached Credentials" |
| A project lives in one Region that AWS picks from the contact country: `us-east-2`, `eu-north-1` or `ap-southeast-2`. A profile with no Region makes `aws login` ask for one. A wrong Region gives "unable to complete your request". | [Project Regions](https://docs.aws.amazon.com/accounts/latest/reference/project-regions.html); [CLI login](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sign-in.html) step 1; [Troubleshoot](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sign-in-troubleshoot.html) |
| Several projects: one profile per project. | [Connect an AI coding tool](https://docs.aws.amazon.com/accounts/latest/reference/connect-ai-coding-tool.html), "Work with multiple projects" |
| Plain `aws login` opens a browser on the same machine and takes the answer on a local port. With no browser there, `aws login --remote` prints a link and waits for a code pasted back into the CLI. An IAM policy can allow one form and not the other. | [CLI login](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sign-in.html) step 1 and its Note; [Troubleshoot](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sign-in-troubleshoot.html), "Firewall" |

### 1.2 What Kiro Crew does today

| Fact | Source |
|---|---|
| AWS Control sorts a profile by asking the CLI for `sso_session`, `sso_start_url` and `credential_process`; anything else is `other`. | `classify_profile` and the `_KIND_*` constants in `src/kiro_crew/apps/builtins/aws_control/backend/accounts.py` |
| For `other`, Reconnect shows `aws configure --profile <name>`, display text only, with a Copy button. The gateway runs nothing. | `reconnect_plan` in `accounts.py`; `ReconnectAction` in `website/src/apps/aws-control/ConsoleView.tsx`; `apps.awsControl.page.reconnect_hint_other` in `website/src/i18n/locales/en.json` |
| The project pill says `expired` only for an SSO profile; anything else that fails is `unavailable`. Its expired line names `aws sso login`. | `STATUS_EXPIRED` and `_profile_status` in `src/kiro_crew/dashboard/handlers/aws_project_profile.py`; `is_sso_profile` in `src/kiro_crew/apps/builtins/aws_control/seams.py`; `components.projectAwsProfile.expired_title` in `en.json` |
| The `aws_access` hand-out's hints say to sign in "with ada or SSO"; `kirocrew doctor` names `aws configure sso`. | `OWNER_STEP` in `src/kiro_crew/aws_vend/resolve.py`; `SIGN_IN_STEP` in `src/kiro_crew/aws_vend/identity.py`; `_doctor_credentials` in `src/kiro_crew/doctor_checks/access.py` |
| `aws.project_profiles` docs list "IAM keys, SSO or `credential_process`" only. | the `aws.project_profiles` section of `src/kiro_crew/docs/configuration.md` |
| A Run in terminal click always opens a confirm dialog with the exact snippet, then runs it in a fresh tab of the owner's own Terminal panel. | `useRunInTerminal` and its module comment in `website/src/components/RunInTerminalBtn.tsx` |
| The Terminal panel is the owner's own login shell on the gateway host, owner-only. | `api_terminal_ws` in `src/kiro_crew/dashboard/handlers/terminal.py`; the `require_owner_dashboard_request(request, "terminal.session.create")` check in `src/kiro_crew/dashboard/handlers/terminal_routes.py` |
| Kiro's own CLI sign-in already ships as such a button: "the way in that needs no typing". | `useKiroCliSignInInTerminal` and `useKiroCliCanRunHere` in `website/src/components/KiroCliSignInInTerminal.tsx` |
| An agent can hand a command as a ```` ```run-yourself ```` fence; an assistant turn in the dashboard draws a card with Run in terminal and Copy. | `RUN_YOURSELF_LANG` and its comment in `website/src/components/RunYourselfCard.tsx` |
| The first use of each AWS account and role through `aws_access` waits for a person, or takes the chat's Trust or YOLO for that chat alone; a person's yes covers every chat until restart. A credential with no end time is refused. | the tool description in `src/kiro_crew/mcp_tools/catalog/aws_access.py`; the `Expiration` check in `credentials` in `resolve.py` |
| The cloud installer pins AWS CLI 2.34.0, new enough for `aws login`. | `AWSCLI_VERSION` in `packaging/pins/aws-tools.env` |
| Nothing in the tree mentions `aws login`, `login_session` or the new AWS experience. | `git grep -i` at `25b1696aef`, outside built assets |

## 2. What "seamless" means, counted

The bar: the fewest hand steps AWS allows. AWS keeps the browser project pick and
the 90-day browser approval with the person (§1.1). Someone also has to start the
command. So the floor is **start, then pick in the browser**.

| Moment | Today | After this RFC |
|---|---|---|
| First time, one project | 1 Install AWS CLI 2.32.0+ (done by the cloud installer). 2 Open a terminal on the gateway host. 3 Find the Region in AWS Settings and set it. 4 Run `aws login --profile <name>`. 5 Pick the project in the browser. 6 Tell the chat the profile name. | 1 Click **Run** on the card the chat hands over, and confirm. 2 Pick the project in the browser. (The CLI asks for the Region only if the person has not said it in the chat.) |
| Each more project | Steps 2 to 6 again. | Steps 1 and 2, plus pick the name once in the project pill. |
| Every 12 hours | Open a terminal, run `aws login --profile <name>`, pick in the browser. Crew's hint names the wrong command. | Click **Run** on AWS Control's Reconnect (or the chat's card), confirm, pick in the browser. |
| Every 90 days | Approve in the browser. | Same. AWS requires it. |
| No browser on the gateway host | Same as above with `--remote`, typed by hand. | Same clicks. Crew adds `--remote` itself; the code is pasted into the same Terminal tab. |

After the change the person does the floor plus Crew's own confirm click, which
every Run in terminal button has (`useRunInTerminal`).

## 3. Goals

- G1: Crew knows an `aws login` profile and names `aws login` wherever it tells a
  person how to sign in.
- G2: One click starts the sign-in in the owner's own terminal, after a confirm.
- G3: A host with no browser, or a dashboard on another machine, needs no extra
  typing.

## 4. Non-goals

- Crew never runs the sign-in on its own, and never takes a sign-in code in a
  chat, a Slack message or a Crew form.
- No change to the `aws_access` confirm card, to the sandbox tiers, or to which
  shell rules block which `aws` commands.
- No AWS CLI installer in the product (recorded as not planned,
  `docs/decisions/2026-11-10-a-harness-sign-in-message-names-the-gateway-host-terminal.md`,
  "Decision" and "Why").
- No project name on the confirm card: no public API maps an account to its
  project name (not confirmed).
- `aws signup` for brand-new accounts: it needs CLI 2.41.0
  ([Sign up for AWS (new)](https://docs.aws.amazon.com/accounts/latest/reference/sign-in-new.html)),
  newer than the pin.

## 5. The ways

| | A: Run button and the right words | A+: A plus two small steps (**pick**) | B: the gateway runs the sign-in | C: the agent runs `aws login` in its own shell |
|---|---|---|---|---|
| What runs it | The owner's Terminal panel, after the owner confirms. | Same. | A gateway child process, `aws login --remote`. | The chat's shell. |
| Hand steps (12-hour case) | Click Run, confirm, pick. Type `--remote` where needed. | Click Run, confirm, pick. | Click Sign in, pick, type the code into a Crew form. | Say "sign in", pick. |
| New code | Widening only: one more profile kind, one more hint, one Run button. | A's code plus about 10 lines: add `--remote` when the dashboard page is not on a loopback host (`isLoopbackHost` in `website/src/lib/loopbackHost.ts`), and one agent sentence. | A process holder for a waiting CLI, a route to read its link and take the code, a form, expiry and clean-up. | None. It may already work on the standard tier with a browser on the same machine (not confirmed). |
| Size (estimate) | About 180 lines with tests. | About 200 lines with tests. | About 500 to 800 lines plus a security review. | 0. |
| Sign-in code | With `--remote`, pasted into the owner-only terminal, not a chat. | Same. | Held by Crew in memory; must stay out of logs and cards. | Would have to reach the agent through the chat. **Fails the bar.** |
| From Slack | The agent writes the command as plain text; Slack has no Run button. The person opens the chat in the dashboard (Slack's existing "Link to Dashboard" button, `build_working_blocks` in `src/kiro_crew/slack/blocks.py`) and clicks Run there. | Same. | A code would have to be typed into the thread. **Fails the bar.** | Same as B. |
| Recorded decisions | Keeps them, read as §8 explains. | Same. | **Reverses** RFC Q5 and goes against the 2026-11-10 record (§8). | Not Crew running it, but an agent starting a sign-in under the owner's name with no confirm. |
| Security | No new route or listener. | Same. | A new route on the dashboard listener (§7). | The agent can answer the CLI's "overwrite this profile?" prompt itself ([CLI login](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sign-in.html) step 3). |

**Pick: A+.** It reaches the floor of §2 with no new route, setting or page, and it
keeps the recorded decisions. B saves the person opening a terminal tab, which A
already opens for them, and costs several times the code plus a reversed decision.
C is not promoted: it works on one tier only, and it lets the agent answer the
profile-overwrite prompt.

What A still leaves, and what A+ does about each:

| Still feels like work | Done in A+? |
|---|---|
| Opening a terminal | Yes, already in A: the Run button opens a new Terminal tab. |
| Typing a Region | Partly. The agent puts `aws configure set region <r> --profile <name>` before `aws login` when the person has named their Region or country (the public table maps country to Region). Otherwise the CLI asks once. Crew cannot read it: AWS shows it only in AWS Settings. |
| A profile name | One project and no other AWS setup on the host: the agent uses the default profile, so no name is needed. Several: one pick in the project pill, which already exists. |
| The 12-hour re-login | Not removable: AWS sets the 12 hours. A+ makes it one click from AWS Control or the chat. |
| Slack, no Run button | The command plus the existing dashboard link. Not removable without a Run control in Slack, which would run a command from a chat message. |
| A host with no browser | Yes: `--remote` is added when the page is not on a loopback host. A dashboard reached through an SSH tunnel looks like loopback, so the hint keeps one line: "No browser on this machine? Add `--remote`." |

## 6. Design

### 6.1 Crew knows an `aws login` profile

- `classify_profile` asks the CLI for one more setting, `login_session`, and
  returns a new kind `login` (`accounts.py`). It still reads names only.
- `reconnect_plan` returns `aws login --profile <name>` for `login`, through the
  same charset check and redaction.
- `is_sso_profile` (`seams.py`) answers yes for `sso` and `login`, so the pill says
  `expired` when a project login runs out (its one caller is `_profile_status` in
  `aws_project_profile.py`). The pill's line names the right command.
- `OWNER_STEP`, `SIGN_IN_STEP` and `_doctor_credentials` name `aws login` beside
  SSO and ada.

### 6.2 One Run button, and the right words

- AWS Control's Reconnect panel gets a **Run in terminal** button beside Copy,
  through `useRunInTerminal`, the way `useKiroCliSignInInTerminal` does, and only
  where a Terminal panel here can run it (the `useKiroCliCanRunHere` test). Copy
  stays.
- The button adds `--remote` when `isLoopbackHost(location.hostname)` is false.
- One sentence in the agent's AWS guidance: when the owner must sign in to an AWS
  project, hand `aws login` (with `--profile` when there are several projects) as
  a ```` ```run-yourself ```` fence, add `--remote` when the host has no browser,
  and never ask for the code in the chat.
- The `aws.project_profiles` section of `configuration.md` lists `aws login`, and a short "AWS project login" note
  says: the command, the Region, one profile per project, 12 hours and 90 days.

## 7. Security considerations

- **The confirm card stays.** The first use of each account and role through
  `aws_access` still waits for a person (the tool description in
  `mcp_tools/catalog/aws_access.py`). Nothing here
  touches it.
- **No sign-in code or token in a chat or Slack message.** The command starts in
  the owner's own terminal. With `--remote`, the code is pasted into that terminal,
  which is owner-only (`require_owner_dashboard_request` in `terminal_routes.py`). Whether any agent tool can read
  the Terminal panel's output was searched for and not found (not confirmed).
- **No long-lived keys.** `aws login` stores temporary credentials only
  ([CLI login](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sign-in.html)),
  and the hand-out keeps refusing a credential with no end time (`credentials` in `resolve.py`).
- **No new route or listener in A+.** The reconnect route only returns a new kind
  value. The local callback port that plain `aws login` opens is the AWS CLI's own,
  started by the person.
- **Way B, if a maintainer wanted it:** a route on the dashboard listener puts the
  whole listener in scope. It would sit behind the owner check the pill's routes
  use, fail closed, verify a real credential, and never tie a form to the child
  with a secret Crew mints itself. That is part of its size in §5.
- **The command text.** Reconnect's command comes from Crew's own fixed form with a
  charset-checked, redacted name (`_PROFILE_RE` and `_safe_field` in
  `reconnect_plan`). A chat card's command comes from the agent, as every
  run-it-yourself card does today; the confirm dialog shows the exact snippet
  (`useRunInTerminal`).
- **Spend.** A project login gives the chat admin access to that project's AWS
  services
  ([Invite team members](https://docs.aws.amazon.com/accounts/latest/reference/invite-team-members.html)).
  On a fresh install the built-in `aws-destructive-*` rules refuse nothing until the
  owner turns them on in Settings > Security or a governance policy pins them; they
  ship off
  (`docs/decisions/2026-12-09-built-in-denied-command-rules-ship-off-and-owners-turn-them-on.md`).
  A spend limit in AWS Settings stays the person's other guard.

## 8. Recorded decisions, and the ruling asked for

| Record | What it says | Effect |
|---|---|---|
| `docs/request-for-change/rfc-aws-owner-granted-access.md`, §16 question 5 and its "Settled as" row | Q5, settled as built: "One line that names the owner's step. Kiro Crew runs no sign-in command for the owner." | A+ reads this as kept: the owner's own shell runs the command after the owner's confirm, as the Kiro CLI sign-in button does. **Way B reverses it.** |
| Same RFC, §15, the "Run an `ada credentials` command" row | Rejected: the gateway running a command built from chat text outside the sandbox. | A+ keeps it: the gateway runs nothing. |
| `docs/decisions/2026-11-10-a-harness-sign-in-message-names-the-gateway-host-terminal.md`, "Decision" | Sign-in messages name the gateway host's terminal and the Terminal panel; "in-product per-vendor Sign in and Install buttons are not planned". | A+ adds a Run in terminal button for one fixed AWS command on an existing panel. That is near the line. **Way B goes past it.** |

**R1, for a maintainer.** Is a Run in terminal button on AWS Control's Reconnect
panel, running `aws login --profile <name>` in the owner's own Terminal panel after
the owner confirms, within Q5 as settled and outside "per-vendor Sign in buttons"?

- Yes: PR 2 ships as in §10.
- No: PR 2 drops the button and keeps the words, the `--remote` hint and the agent
  sentence. The chat's run-it-yourself card still has its Run button, as it does
  for any command today. The 12-hour case is then "Copy, open a terminal, paste".

## 9. Open points that need one real try

One person with a project, on a throwaway Kiro Crew data home or a test pod, never
an owner's live install. Use an unused profile name, here `proj-try`. Read the
output yourself and write down only the word asked for; do not paste output that
holds an account number, a key or an email anywhere.

```bash
aws --version
aws configure set region <your project's Region> --profile proj-try
aws login --profile proj-try
aws configure get login_session --profile proj-try > /dev/null && echo "login_session: answers"
aws sts get-caller-identity --profile proj-try --query Arn --output text | cut -d: -f6 | cut -d/ -f1
aws configure export-credentials --profile proj-try --format process | grep -c '"Expiration"'
aws login --remote --profile proj-try
aws logout --profile proj-try
```

| Point | What decides it | If it fails |
|---|---|---|
| `login_session` | The fourth line prints "answers". | §6.1's sort needs another signal, such as the `TYPE` column of `aws configure list --profile <name>` ([Troubleshoot](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sign-in-troubleshoot.html)). |
| G4: identity shape | The fifth line prints one of `assumed-role`, `role`, `user`, `federated-user`, `root` (`_KIND_LABELS` in `src/kiro_crew/aws_vend/identity.py`). | One more shape and label in `identity.py`, about 4 lines. Plain `aws` on the standard tier is not affected. |
| G5: end time | The sixth line prints `1`. | `aws_access` refuses the credential (`credentials` in `resolve.py`); a maintainer rules on it. |
| `--remote` | The seventh line reaches the code prompt and finishes. | The `--remote` step of A+ is dropped for projects; the hint says to run the dashboard on the gateway host. |

Then, in a Crew chat on the strict tier, ask: "Call aws_access with profile proj-try
and run `aws sts get-caller-identity`." Write down whether the confirm card showed
and whether the command worked after yes.

## 10. Migration plan

| PR | Files | Size (estimate) | The check that proves it |
|---|---|---|---|
| **PR 1: Crew knows an `aws login` profile** (§6.1) | `src/kiro_crew/apps/builtins/aws_control/backend/accounts.py`; `src/kiro_crew/apps/builtins/aws_control/seams.py`; `src/kiro_crew/dashboard/handlers/aws_project_profile.py`; `src/kiro_crew/aws_vend/resolve.py`; `src/kiro_crew/aws_vend/identity.py`; `src/kiro_crew/doctor_checks/access.py`; `website/src/apps/aws-control/types.ts`; `website/src/apps/aws-control/ConsoleView.tsx` (hint key); `website/src/components/ProjectAwsProfile.tsx`; `website/src/i18n/locales/en.json`; tests in `test/test_aws_control_app.py` and the pill's tests | About 90 lines, half tests | A fake `run_aws` that answers `configure get login_session` for `proj` gives kind `login`, Reconnect command `aws login --profile proj`, and pill status `expired`. Fails on main. SSO, `credential_process`, static-key and bad-charset profiles keep their current answers. |
| **PR 2: one Run button and the right words** (§6.2), entry waits on R1 | `website/src/apps/aws-control/ConsoleView.tsx`; `src/kiro_crew/deny_guidance.py`; `src/kiro_crew/docs/configuration.md`; `src/kiro_crew/docs/blocked-commands.md`; `website/src/apps/aws-control/ConsoleView.test.tsx`; the test that pins the AWS guidance text | About 110 lines, half tests | Clicking Run on a `login` row opens the confirm dialog with exactly `aws login --profile proj`; on a non-loopback host it reads `aws login --remote --profile proj`; with the terminal off only Copy shows. Fails on main. |

Each PR is independently shippable and independently abandonable. PR 2 needs PR 1
for the `login` kind. The §9 try can run at any time; its verdict is written into
this document's §9 and, for G4 and G5, onto
[#26595](https://github.com/kirodotdev/KiroCrew/issues/26595).

## 11. Backward compatibility

Additive. SSO, `credential_process` and static-key profiles keep their kind, their
Reconnect command and their pill status. The new hint sentences add `aws login` to
the existing ones. No config key, file format or route changes.

## 12. Alternatives considered

- **Way B, the gateway runs `aws login --remote`** (§5): rejected for its size, its
  new route, the sign-in code it must hold, and the decisions it reverses.
- **Way C, the agent runs `aws login` itself** (§5): not promoted.
- **Running AWS's "paste this prompt into your coding agent" setup inside a chat**
  ([Connect an AI coding tool](https://docs.aws.amazon.com/accounts/latest/reference/connect-ai-coding-tool.html)):
  its [setup file](https://raw.githubusercontent.com/aws/agent-toolkit-for-aws/refs/heads/main/setup-instructions/setup.md)
  installs the CLI with `curl … | bash`, and Crew ships no AWS CLI installer (§4).
  The built-in rule `pipe-to-shell-curl-bash`
  (`src/kiro_crew/security/denied_rules_catalog.py`) refuses that command only once
  the owner turns it on or a governance policy pins it; it ships off
  (`docs/decisions/2026-12-09-built-in-denied-command-rules-ship-off-and-owners-turn-them-on.md`).
- **A Run control in Slack:** it would run a command from a chat message.
- **An AWS CLI version check in `doctor`:** an old CLI fails `aws login` with its
  own message; a check is new code for a one-time step.
- **Binding the profile to the folder on Run:** it would tie a terminal run to the
  pill's owner-only write, for a step the pill already does in one pick.

## 13. Open questions

1. R1 (§8).
2. Whether a chat linked from Slack draws the run-it-yourself card when opened in
   the dashboard (not confirmed; the card is drawn by an assistant turn, per the
   comment on `RUN_YOURSELF_LANG`).
3. The §9 verdicts: `login_session`, G4, G5, `--remote`.
