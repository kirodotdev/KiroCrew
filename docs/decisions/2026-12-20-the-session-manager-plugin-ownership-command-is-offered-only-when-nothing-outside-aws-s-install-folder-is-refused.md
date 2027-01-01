# The Session Manager plugin's ownership command is offered only when nothing outside AWS's install folder is refused

Summary: `sudo chown -R root:<group> /usr/local/sessionmanagerplugin` is offered only when every file and folder the ownership check refuses is in that folder and refused for its owner; when something outside it is refused too, no command, the step for another account's file, and no install offer where none is made today.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-20

## Decision

`sudo chown -R root:<group> /usr/local/sessionmanagerplugin` is offered for a
refused plugin only when every file and folder the ownership check refuses on the
way is that folder or inside it, and is refused because another account owns it;
when something else is refused too, such as the `/usr/local/bin` that holds the
link, the connect error, `kirocrew cloud doctor` and the Add Crew pre-flight row
offer no command and give the step they already give when another account owns
the plugin or a folder above it, and `kirocrew cloud connect` and `kirocrew cloud
launch` offer to install AWS's package in no case where they do not offer it
today.

## Why

- The command makes only AWS's install folder root-owned, so a folder on the way
  to the link that another account owns, such as `/usr/local/bin`, stays refused
  after it. The reporter ran it and still could not connect.
- The step for another account's file already covers that layout: an
  administrator makes root the owner of such a folder first, and AWS's installer
  gives a copy that can pass. Once nothing outside the install folder is refused,
  the command is offered. The link with only `/usr/local/bin` owned by the other
  account gets the same step today.
- Where the command was offered, no install was offered. That stays so when the
  command is held back, also for a Homebrew cask's link in another account's
  `/opt/homebrew/bin` into that folder. This does not change the 2026-12-11 entry
  on the link into AWS's install folder: a link in `/opt/homebrew/bin` into a
  root-owned install folder keeps the offer.
- What the check accepts or refuses stays as it was. A file or folder inside the
  install folder that another account owns and every account can change is
  refused for its owner first, so the command is still offered for it, as before.
  A world-writable folder outside the install folder holds the command back; it
  is named among the refused paths, under the step for another account's file.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/46226#issuecomment-7879788864 --
  the maintainer decision on record on the issue.
- https://github.com/kirodotdev/KiroCrew/issues/46226 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/54606 -- the pull request that
  stopped the install offer over the `/usr/local/bin` link into that folder.
