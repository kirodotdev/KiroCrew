# Updates install overnight, resume what they cut, and never pop up

Summary: No update dialog, overlay or notification opens by itself (the pill, the has-update dot and Settings > About remain); `overnight_update`, on for every install (an old `auto_update: false` does not carry over), restarts onto a staged or edition-reached update shortly after local midnight, at most once a night, even while work runs (after a grace of at most a minute), and every chat it cut resumes after the restart; nothing else is armed or installed by it (supersedes, in part, the 2026-11-10 updates entry, the two 2026-11-26 update entries and the 2026-11-28 update notices entry); update and app-update notices land in the bell only.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-08
Supersedes: 2026-11-10-updates-never-restart-a-running-gateway.md (in part), 2026-11-26-the-update-panel-is-one-line-and-one-button-per-step.md (in part), 2026-11-26-a-same-channel-signed-update-installs-with-one-click.md (in part), 2026-11-28-kiro-crews-own-update-notices-have-their-own-notification-source.md (in part)

## Decision

No update surface opens by itself: there is no update-found, update-ready,
required-update or changelog-on-update dialog, no update overlay and no update
notification; what an update shows is the top-bar update pill, the has-update
dot and Settings > About. A new setting, `overnight_update` ("Update
overnight"), on by default for every install, has the gateway restart onto a
waiting update shortly after 00:00 in the person's time zone (the configured
time zone, else the computer's), at most once a night. It restarts even when
work is running, after a grace of at most a minute, because the resume carries
that work: every chat it cut resumes after the restart, running turns first in
the order they started.

- What waits for that restart: a managed-venv build of the same channel from the
  official update source, which the scheduler builds beside the running install,
  or a version an edition's own restart path reaches. Nothing else is armed or
  installed by it: a channel move, a downgrade, an overridden update source, a
  host whose updates a policy manages and a git checkout keep the badge and the
  person's own Update. A gateway a service or the launcher started through the
  install's stable link cannot prepare the build beside itself, so its night
  arms the update and restarts once; that start installs it before it serves
  anything. A night restarts a gateway at most once.
- The old `auto_update` setting is retired and an old `false` does not carry
  over: every install starts with the overnight update on. Only an off set on the
  new setting is kept.
- A restart that did not bring the version in is not tried again for that version,
  and leaves one bell entry; that is the only overnight update notice. The
  product's update notices and the app-update notices land in the bell only
  (their channels, `system.update` and `system.apps`, default to passive): no
  banner, sound or OS toast.
- Every chat comes back after the restart as on any restart the person did not
  choose to stop: history, YOLO and chat trust included; a turn the restart cut
  resumes by itself, and one cut while it waited on an approval asks again.
- The restart waits only for work nothing would resume: a channel turn no chat
  page records (a Slack thread nobody opened in the dashboard), a sub-agent
  still waiting on its spawn approval, a running workflow run, a script cron
  run and a TaskRunner run. It waits up to the window's end and
  otherwise tries the next night. The desktop app's own overnight relaunch does
  not wait for them yet (#49824, #49828).
- Every desktop install updates overnight that can do it with nobody at the
  machine: macOS, Windows and a Linux AppImage. On Windows the installer asks
  nothing but shows its own progress window during the night's install; that
  window is accepted. A .deb or .rpm asks for a password, so it installs when
  the person quits.
- The desktop app's own download follows the `overnight_update` of the gateway
  it runs; its separate auto-download switch is gone. A desktop app connected to
  a remote crew never reads that crew's switch, so while it is connected there it
  downloads nothing for its first two minutes, then keeps the last value of its
  own gateway (on when it never had one) and offers no switch to stop its
  download.
- Every chat a desktop relaunch cuts resumes at the next start, also when the
  relaunch comes back on the version it left.

Superseded in part: in the 2026-11-10 entry, "No path applies an update to, or
restarts, a gateway that is running" for this one overnight restart, and
"Auto update only prepares" (it now also restarts overnight); the mandatory
floor's prominent notice goes with the dialogs. In the 2026-11-26 update panel
entry, the update dialog bullet ("Skip this version", "Remind me tomorrow"). In
the 2026-11-26 one-click entry, the "Update the gateway automatically" switch,
replaced by "Update overnight". In the 2026-11-28 entry, a priority the "Kiro Crew
updates" source starts from: with none set on "agent", it starts passive. Every other rule of those entries stands: a click
on Update still only arms, and a person's Restart still applies.

## Why

The maintainer's request of 2026-12-08, as relayed to the implementing agent in
English: "Refactor our auto-update and update reminders. They are too annoying
now; make them unnoticeable. 1. Remove ALL update pop-up windows. Keep only
Settings, the top-right badge, and the has-update mark. 2. Ship a nightly
auto-update that runs at midnight in the user's timezone (some users have not set
a timezone, so fall back to the system timezone). Default ON, and it REPLACES the
current auto-update setting. Users can still turn it off. ... The auto-update and
auto-restart must never interrupt a user's session; YOLO and trust settings must
not be lost; every session must resume automatically and in order."

And the maintainer's ruling the same day: "do NOT carry over the old auto-update
OFF. The new nightly auto-update is ON for every install, including users who had
turned the old auto-update off. Only an OFF the user sets on the NEW setting,
after it ships, is respected and persisted."

And the maintainer's ruling on waiting for an idle gateway, the same day:
"Restart no matter what. Do not wait for idle. As long as our auto resume works."

The 2026-11-10 entry never restarted because a restart cuts running turns, queued
messages and approval cards and the person finds out afterwards. This restart
runs at night and records every chat it cuts, and the next start resumes them, so
the work goes on instead of being lost.

## Evidence

- The maintainer restates this decision in a comment on the pull request that
  adds this entry (rule 4 of this directory):
  [#49846 (comment)](https://github.com/kirodotdev/KiroCrew/pull/49846#issuecomment-7541960459).
