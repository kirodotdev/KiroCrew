# A headless Windows desktop install updates overnight

Summary: A Windows desktop install whose gateway runs without the desktop app updates overnight: the night arms the offered version and restarts once, the next start hands the signed installer to the silent helper, and the cut chats resume; not while the desktop app runs, under a policy provider, on an overridden update source, with unattended applies off, or when the install's own checks would refuse the install (supersedes, in part, the 2026-11-26 headless Windows entry).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-13
Supersedes: 2026-11-26-a-headless-windows-desktop-install-updates-from-its-gateway.md (in part)

## Decision

A Windows desktop install whose gateway runs without the desktop app updates
overnight like every other install the overnight update can bring an update
to: shortly after 00:00 in the person's time zone the night arms the version
the last check offers and restarts the gateway once, and that start hands the
signed installer to the silent helper of the 2026-11-26 entry, which installs
it and starts the gateway again; the chats the restart cut resume. The night
leaves it alone while the desktop app runs from the install, when a policy
provider owns the host's updates, when `KIROCREW_CDN_BASE` overrides the update
source, when policy turns unattended applies off, and when the install's own
checks would refuse the next start's install (an all-users install under an
account that is not an administrator, for one). `overnight_update_applies`
answers true for it otherwise.

Superseded in part: in the 2026-11-26 entry, "the update is applied only at a
restart or stop a person causes" and "the unattended loop [is] left out" for
this one overnight restart. Every other rule of that entry stands: the
installer is verified the same way, runs in the same scope and directory, and
any failure leaves the old install and shows `pending_apply_error`.

## Why

The maintainer's decision of 2026-12-08
(`2026-12-08-updates-install-overnight-and-never-pop-up.md`): "Every desktop
install updates overnight that can do it with nobody at the machine: macOS,
Windows and a Linux AppImage. On Windows the installer asks nothing but shows
its own progress window during the night's install; that window is accepted."

And the maintainer's request of 2026-12-12, as relayed to the implementing
agent in English: "Once it is done, test it on a test machine to make sure the
update is silent and does not interrupt the user's workflow. Mac, Windows and
Linux all need testing, with the Electron app and without it."

A real-machine run of the release candidate found that the Windows install
without the desktop app never updated overnight, because the 2026-11-26 entry
had left it to a person's restart. Its next start can already install the
update with nobody at the machine, so it is one of the installs the 2026-12-08
decision covers.

## Evidence

- The maintainer restates this decision in a comment on the pull request that
  adds this entry (rule 4 of this directory):
  [#51907 (comment)](https://github.com/kirodotdev/KiroCrew/pull/51907#issuecomment-7673119607).
- The 2026-12-08 decision's own restatement:
  [#49846 (comment)](https://github.com/kirodotdev/KiroCrew/pull/49846#issuecomment-7541960459).
- Issue: https://github.com/kirodotdev/KiroCrew/issues/51902
