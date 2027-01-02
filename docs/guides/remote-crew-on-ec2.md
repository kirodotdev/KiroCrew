# Setting up Remote Crew on an EC2 instance

You run the Kiro Crew gateway on an EC2 box and drive it from your laptop. The
gateway binds **loopback by default**, so you reach it through a tunnel — either
an **SSH tunnel** or an **AWS SSM Session Manager** tunnel. (`KIROCREW_BIND` is
the explicit, container-oriented bind override described in the linked remote
guide.)
This page covers both, plus the EC2-specific gotchas people actually hit (from
`kirocrew doctor`).

> Installing the gateway itself (host requirements, packages, running it as a
> service, moving your state over) is covered in
> [remote-and-mobile.md](remote-and-mobile.md). This page assumes the gateway is
> installed and focuses on **reaching** it from EC2 and on troubleshooting.

## Which way should I use?

| | **SSH tunnel** | **AWS SSM Session Manager** |
|---|---|---|
| Inbound port on the box | needs inbound SSH (22), or a bastion | **none** |
| Client secret | an SSH key | none — IAM (`ssm:StartSession`) |
| Client tooling | `ssh` | `aws` CLI + `session-manager-plugin` |
| On the box | `sshd` | the SSM agent (preinstalled on Amazon Linux) + an instance role for SSM |
| Access control | key possession | IAM, centrally grantable/revocable, CloudTrail-audited |
| Best when | you already SSH to the box | the box has zero SSH ingress (the hardened default) |

Both end at the same loopback gateway and both are managed identically once
registered in **Settings → Remote Crew**.

## Way 1 — SSH tunnel

1. On your laptop, forward the gateway's port over SSH (use the **real** gateway
   port — see [the port gotcha](#porttunnel-mismatch-the-common-one)):

   ```bash
   ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:5476:127.0.0.1:5476 -L "[::1]:5476:127.0.0.1:5476" <user>@<ec2-host>
   ```

   These commands reach a gateway on `127.0.0.1`. If it holds only `[::1]`, use the command `kirocrew doctor` prints on that host.

   Then open `http://localhost:5476`. Run `kirocrew token` on the box to mint the
   sign-in URL. (Full details, including a non-default port, in
   [remote-and-mobile.md](remote-and-mobile.md#ssh-tunnel-laptop).)
2. To let the dashboard manage it, add it in **Settings → Remote Crew → Add remote
   crew → Connection method = SSH tunnel**, giving the **SSH host / alias** and the
   **remote port**.

## Way 2 — AWS SSM Session Manager (no inbound SSH)

Requires only the SSM agent + an instance role that allows Session Manager on the
box, and on your laptop `session-manager-plugin` plus the IAM permissions in
[the AWS profile for a box you already have](#the-aws-profile-for-a-box-you-already-have).
No inbound port, no SSH key.

- **Automated (recommended):** the one-command launcher provisions a box, installs
  the gateway, and registers it over SSM for you — see
  [cloud-instance-ssm-vs-ssh.md](cloud-instance-ssm-vs-ssh.md).
- **Manual (a box you already have):** **Settings → Remote Crew → Add remote crew →
  Connection method = AWS SSM Session Manager**, then fill **SSM target** (the EC2
  instance id `i-…`, or an SSM managed-instance id `mi-…`), optional **AWS profile**
  / **AWS region** / **Remote user**, and the **Remote port** (the gateway's real
  port). Save, then **Connect**.

### The AWS profile for a box you already have

Do not use the profile that holds the launcher policy (`kirocrew cloud iam-policy`)
here. That policy denies `ssm:StartSession` on purpose for every session except an
`AWS-StartPortForwardingSession` port-forward to an EC2 instance or to a crew's
Fargate task, so the launcher can never open a shell. A profile holding it cannot:

- open a Session Manager shell on the box (the `SSM-SessionManagerRunShell`
  document), which is how you install the gateway on a box with no SSH;
- reach an `mi-…` managed-instance target at all, not even with a port-forward;
- start a shared-crew session with the
  [`Kiro-Crew-Shared-Crew-<port>` document](remote-and-mobile.md#the-session-document).

The refusal says `with an explicit deny in an identity-based policy`. An explicit
Deny wins over any Allow, so adding permissions to that profile cannot fix it. Use a
separate profile, and set it as this crew's **AWS profile**. For the shell and
**Connect** it needs only this policy (for an `mi-…` node, write
`arn:aws:ssm:<region>:<account>:managed-instance/<mi-id>` in place of the instance
ARN; a shared-crew teammate uses the policy in the linked section instead):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": "ssm:StartSession",
      "Resource": [
        "arn:aws:ec2:<region>:<account>:instance/<instance-id>",
        "arn:aws:ssm:<region>:<account>:document/SSM-SessionManagerRunShell",
        "arn:aws:ssm:<region>::document/AWS-StartPortForwardingSession"
      ]
    },
    {
      "Effect": "Allow",
      "Action": "ssm:SendCommand",
      "Resource": [
        "arn:aws:ec2:<region>:<account>:instance/<instance-id>",
        "arn:aws:ssm:<region>::document/AWS-RunShellScript"
      ]
    },
    {
      "Effect": "Allow",
      "Action": ["ssm:GetCommandInvocation", "ssm:DescribeInstanceInformation"],
      "Resource": "*"
    }
  ]
}
```

`ssm:StartSession` opens the shell and the tunnel. **Connect** mints its dashboard
token over `ssm:SendCommand` and `ssm:GetCommandInvocation`, and a failed connection
reads `ssm:DescribeInstanceInformation` to check that the box's SSM agent is online.
The token comes back over a short port forward, so it never shows in the account's
command history. That hand-over needs a Python on the box: with none, **Connect**
says "This host has no Python to hand the token over safely.", closes the tunnel
it opened, and opens no dashboard.
Keep the launcher profile for `kirocrew cloud` commands.

## EC2 gotchas / troubleshooting

These map to warnings in `kirocrew doctor`.

### MCP tools all fail: "Sandbox backend unavailable … `allow_unsandboxed_exec` is not set"

On Linux, agent subprocesses run inside a **user-namespace sandbox**. Many hardened
Amazon Linux 2023 / corporate AMIs ship with **unprivileged user namespaces
disabled**, so no sandbox backend is available and every MCP server — and every
spawn — fails closed. Pick one:

- **Enable user namespaces on the box (preferred — keeps isolation).** Ensure
  `user.max_user_namespaces` is non-zero (and on Debian/Ubuntu kernels,
  `kernel.unprivileged_userns_clone=1`). For example:

  ```bash
  sudo sysctl -w user.max_user_namespaces=15000
  # persist across reboots:
  echo 'user.max_user_namespaces=15000' | sudo tee /etc/sysctl.d/99-userns.conf
  ```

  Then restart the gateway.
- **Or opt into unsandboxed execution (trades isolation — only on a box you
  trust).** Run `kirocrew setup` (it offers this interactively), or run
  `kirocrew config set agent.sandbox_allow_unsandboxed_exec true`, then restart
  the gateway. This lets agent subprocesses run without any sandbox.

### Gateway/pods die on logout: "linger disabled"

A **user**-level systemd unit and any running pods stop when your login session
ends. Enable linger so they survive logout and reboot:

```bash
loginctl enable-linger <user>
```

(A gateway installed as a **system** unit under `/etc/systemd/system` already
survives logout, and `kirocrew service install` turns linger on for its account
so the agent runtimes survive too; linger still matters for pods and for
user-level installs.)

### "kiro login: not logged in"

kiro-cli must be authenticated **on the box**. Run `kirocrew cloud login` from
your laptop and complete the device-code flow in the browser it opens. Chat errors
like "not logged in" mean this step was skipped on the remote.

### Signing in as a different Kiro account

`kirocrew cloud login` short-circuits when the box already has a session ("already
signed in"), so switching accounts is a sign-out first:

```bash
kirocrew cloud logout    # drops the kiro-cli session on the instance
kirocrew cloud login     # device-code flow for the new account
```

`logout` also kills any background login still polling on the box — otherwise it
would quietly re-authenticate the account you just dropped.

### Which Kiro identity the crew signs in as

A managed crew is "your Kiro running elsewhere", so its sign-in identity is a
property of the launch, not of whichever `kiro-cli login` happens to run:

- **Inherited by default.** `kirocrew setup`'s cloud step, `kirocrew cloud launch`
  and the dashboard's Remote Crew launch read your local `kiro-cli whoami`. If you
  are signed in through **IAM Identity Center** (Kiro Pro), the crew is signed in
  through the same organization portal — you are asked for the **Identity Center
  region** (the AWS Region your Identity Center instance lives in, *not* the EC2
  region the crew runs in) because `whoami` does not report it. Builder ID users
  get the Builder ID flow.
- **Overridable.** `kirocrew cloud launch --identity-provider https://example.awsapps.com/start --license pro --idp-region us-east-1`
  names the identity explicitly; `--no-inherit-identity` forces Builder ID. The
  dashboard form offers the same choice. If `kiro-cli whoami` fails to run on the
  launching computer (it hangs, errors out, or the binary cannot be resolved), the
  identity is unknown and the launch refuses rather than guessing Builder ID — pass
  one of those two forms. A computer signed in with a Work account is refused the
  same way, because a new crew cannot sign in with one. A computer with no
  kiro-cli at all has no sign-in to
  inherit and gets the Builder ID flow.
- **Durable.** The target is stored with the launch job and used on every start
  *and* resume of the device flow, so a gateway restart or an expired device code
  never falls back to Builder ID. An Identity Center sign-in that cannot produce a
  device code fails visibly rather than degrading to a different identity.
- **Verified.** "Already signed in" means signed in *as the intended identity*.
  A valid session for the wrong account (a Builder ID session on a crew that should
  be on your organization's Identity Center) is reported as a mismatch with the
  `cloud logout` / `cloud login` commands to switch — not as success.

The same three flags exist on `kirocrew cloud login` for an already-launched crew;
with a wrong-but-valid session present, run `kirocrew cloud logout` first.

**The sign-in is optional.** A crew that runs another agent harness works without
a Kiro sign-in. Turn off **Sign in to Kiro on the new crew** in the launch form,
press **Skip for now** on the progress card while the sign-in runs, or pass
`kirocrew cloud launch --no-login`. The sign-in step then reads skipped, not
failed, and a code already shown is stopped on the instance. The crew connects
as usual, and it can sign in later in its own Settings → Kiro Account (or with
`kirocrew cloud login`).

### Port/tunnel mismatch (the common one)

`kirocrew doctor`'s "Remote access" hint and its `dashboard: http://localhost:5476`
line pick the port in this order: the `KIROCREW_PORT` of the shell you run `doctor`
in, then a port written in `dashboard.url`, then 5476. If your service sets
`KIROCREW_PORT` (e.g. `7777`) but your shell does not, the gateway listens on
**7777** while `doctor` prints the `dashboard.url` port or 5476.
Run `doctor` with the service's value (`KIROCREW_PORT=7777 kirocrew doctor`) to see
the real port. Your tunnel, browser, and token must all use the **same, real**
port:

```bash
# service has KIROCREW_PORT=7777 → tunnel 7777, not 5476:
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:7777:127.0.0.1:7777 -L "[::1]:7777:127.0.0.1:7777" <ec2-host>
# then open http://localhost:7777
```

For SSM, set the Instances **Remote port** to that same port. If your browser
reaches the dashboard on a *different* local port than the remote, opt that local
port into the CSRF allowlist — see
[remote-and-mobile.md](remote-and-mobile.md#2-reach-it-from-a-laptop-or-phone).

### Set-up pre-flight: credential helper not found, or plugin refused

The **Add Crew → Set up a new Crew** pre-flight runs the AWS CLI from the gateway, and a
gateway started from the Dock or Finder has a minimal `PATH`.

- **"The AWS CLI could not find `<name>` on the gateway's PATH."** Your profile's
  `credential_process` runs `<name>` by bare name, and it lives somewhere that
  `PATH` does not reach (for example `~/.toolbox/bin` or `~/.local/bin`). Give it its
  full path in `~/.aws/config`, e.g.
  `credential_process = /Users/you/.local/bin/sso-cred-helper --profile work`, then
  re-check.
- **"Found at `<path>`, but … will not run it: `<reason>`."** The Session Manager
  plugin is installed, but it failed the ownership check every program that
  receives your AWS credentials must pass, so reinstalling it the same way does not
  help. AWS's macOS package installs `/usr/local/sessionmanagerplugin` owned by its
  build account, and for that case the row offers the fix: `sudo chown -R root:wheel
  /usr/local/sessionmanagerplugin`. Run it only for a plugin that came from AWS.
  Making the folder root-owned makes whatever binary is in it a trusted receiver
  of your AWS credentials, and the account named in the reason could have replaced
  that binary. If you did not install the plugin from AWS yourself, or are not
  sure, reinstall it from
  [AWS's install page](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html)
  first, then run the command. The row offers it only when every file and folder
  the check refuses is inside that install folder and refused because another
  account owns it. When a folder outside it is refused too, such as a
  `/usr/local/bin` that belongs to the same account, the row offers no command and
  gives the step of "belongs to another user account" below; once nothing outside
  that folder is refused, re-check, and the row offers the command.
  `kirocrew cloud doctor` reports the same.
- **"Ask the administrator of the computer that runs Kiro Crew to stop other
  accounts from changing `<folder>` …"** The plugin is installed and passes the
  check, but its folder fails the folder check, or holds another refused program,
  so the gateway leaves that folder off the `PATH` it gives the `aws` and `ssh`
  programs it starts. Session Manager connects fail until the folder's owner or
  permissions are fixed; that is the administrator's change, so no command is
  offered. With the strict check on (`KIROCREW_PROVIDER_BIN_STRICT=1`) the row
  instead asks for the folder, every folder above it and the `aws` and
  `session-manager-plugin` in it to be changeable only by root, with no symbolic
  links. The doctor, launch and connect subcommands of the cloud CLI print the
  same warning and go on. Run from a terminal whose `PATH` holds that folder,
  `kirocrew cloud doctor` also warns when a gateway started without it on its
  `PATH` would leave the folder off, although a gateway started from that
  terminal finds the plugin.
- **"Your AWS credentials were not checked. Found at `<path>`, but … will not
  run it: `<reason>`."** The same check refused the `aws` binary at the path the row names,
  so the credentials row says why instead of "not found", and reinstalling the CLI
  the same way does not help. No command is offered. For a root gateway, start it
  from a regular account. For "belongs to another user account" and "any account
  can change the file or a folder above it", see the entries below. For any other
  reason, fix the ownership or permissions the reason names, then re-check.
  `kirocrew cloud doctor` reports it on its `aws CLI` line.
- **"… any account can change the file or a folder above it."** (either row). Any
  account on that computer could have rewritten the file, or swapped it through
  the folder, so it may not be the copy that was installed. Do not make it pass by
  changing its permissions: that makes a file you cannot vouch for a trusted
  receiver of your AWS credentials. In this order: uninstall it (AWS's
  [Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html)
  pages for macOS, Debian/Ubuntu and RPM Linux each end with the uninstall
  command; the AWS CLI has its own
  [uninstall page](https://docs.aws.amazon.com/cli/latest/userguide/uninstall.html));
  have an administrator remove the other accounts' write access from the folders
  above it; then install it again with AWS's own installer and re-check. Uninstall
  first: a folder secured while the old file is still in it lets that file pass
  at once, and reinstalling over it may leave it as it is (`dnf install` of a
  version that is already installed does nothing). For the plugin in AWS's own
  install folder, `kirocrew cloud connect` and `kirocrew cloud launch` do not
  offer to install over it, for the same reason. If the folder is one such as
  `/usr/local/bin`, the administrator looks at what it holds before securing it,
  for the reason the next entry gives: once it passes, `ssh` and `aws` can run
  every program in it by name. Kiro Crew runs a copy only if it and every folder
  above it belong to root or to Kiro Crew's own account, and neither it nor a
  folder above it is writable by every account (a folder with the sticky bit,
  such as `/tmp`, is the exception).
- **"… belongs to another user account …"** (either row). The file, or a folder
  above it, belongs to an account on that computer that is neither root nor the
  account Kiro Crew runs as, for example a Homebrew managed by a second account
  (Workbrew). Do not make that file root-owned: that account could have replaced it.
  Install a separate copy with AWS's own installer
  ([AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html),
  [Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html)),
  then re-check: Kiro Crew looks in `/opt/homebrew/bin` and then `/usr/local/bin`,
  and runs the first copy that, with every folder above it, belongs to root or to
  Kiro Crew's own account. If the plugin row then offers the `chown` command above,
  run it. While the first copy is refused too, the row reports the link
  `/usr/local/bin/session-manager-plugin` into AWS's install folder, and
  `kirocrew cloud doctor` and the connect error also name the other paths the
  check refuses. If the new copy's reason starts `executable parent`, a folder
  above it belongs to the other account (on an Intel Mac whose Homebrew a second
  account runs, that is `/usr/local/bin`). While that link is refused, also when
  it is the only refused copy, `kirocrew cloud connect` and `kirocrew cloud launch`
  do not offer to install AWS's package: the install puts the link back in that
  same folder. Clearing that means making root the folder's
  owner and only writer, and that is a decision for the computer's administrator,
  because of what it changes. Kiro Crew adds a folder that passes this check to
  the `PATH` of the programs it starts that can reach your AWS credentials (`ssh`
  and `aws`), so every program already in `/usr/local/bin` becomes one they can
  run by name. That account's Homebrew can also no longer add programs there. An
  administrator who has looked at what the folder holds, and agreed it with
  whoever manages that Homebrew, makes the change with
  `sudo chown root:wheel /usr/local/bin && sudo chmod 755 /usr/local/bin`
  (on Linux the group is `root`, so `root:root`).

### Non-fatal warnings you can ignore

- **`ffmpeg: not found`**: only needed for speech-to-text. Install ffmpeg into
  `/usr/local/bin` (a location Kiro Crew searches; it's not in the AL2023 repos),
  or fetch a decoder from the dashboard Speech-to-Text card
  (Settings → Voice, then Download decoder).
- **`source dir: not set`** — cosmetic. It is set from a Kiro Crew source
  checkout by `kirocrew setup`; wheel installs do not need it.

### A warning doctor counts as an issue

- **`Vector Memory … vendored runtime failed to load`** — the in-process embedding
  runtime couldn't load its shared library on this host. Doctor counts this as an
  issue. Memory keeps working through the keyword-search fallback, without vector
  recall. If doctor also names missing native libs, the install is incomplete:
  reinstall Kiro Crew from a current release.

## Related

- [remote-and-mobile.md](remote-and-mobile.md) — installing the gateway, running
  it as a service, and reaching it from a phone over an HTTPS tunnel.
- [cloud-instance-ssm-vs-ssh.md](cloud-instance-ssm-vs-ssh.md) — the two transports
  in depth and the one-command cloud launcher.
