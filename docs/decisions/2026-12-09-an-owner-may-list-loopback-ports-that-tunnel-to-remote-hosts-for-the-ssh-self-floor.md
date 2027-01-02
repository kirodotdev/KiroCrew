# The machine's owner may list loopback ports that are tunnels to other machines, and the ssh-to-self rule lets an ssh to such a port through

Summary: The machine's owner lists loopback tunnel ports in `denied_commands.json` from their own terminal or dashboard session (never an agent, app, cron or teammate); `sandbox-escape-ssh-self` lets through one plain ssh, scp, sftp or rsync call to a loopback address whose explicit ports are all listed and that passes `-F none`, audited, and refuses everything else as before; port 22 cannot be listed.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-09

## Decision
The owner lists loopback ports that are tunnels to other machines in the keystone `denied_commands.json` (`ssh_self_forwarded_ports`), writable only from the owner's own terminal (`kirocrew security ssh-ports`) or the owner's own dashboard session, never by an agent tool, app, cron or teammate; `sandbox-escape-ssh-self` then lets through one plain ssh, scp, sftp or rsync call to a loopback address when every port it names explicitly with `-p`, `-P` or `-o Port=` is listed, it passes `-F none` or `-F /dev/null` so ssh reads no config file that could send the call to this machine's sshd, and it names no `ssh://`, `scp://`, `sftp://` or `rsync://` URL, writes a `deny_exception` audit row for each such call and keeps the refusal when that write fails, and refuses everything else as before, port 22 and a port read from ssh_config included.

## Why
The security owner chose option A, an operator-managed loopback port allowlist, from the options given for the ssh-to-self refusal of port-forward tunnels, on 2026-12-09. A loopback port can be the near end of a tunnel to another machine, such as a GPU dev box reached through a port-forward tunnel or a reverse tunnel, and the rule refused it like this machine's own sshd, while the only recourse was turning the whole rule off. An empty list changes nothing.

## Evidence
- https://github.com/kirodotdev/KiroCrew/issues/18488#issuecomment-7562978231 -- the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/18488 -- the issue.
