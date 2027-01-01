# The Process Sandbox row says Refused when the host refuses the spawn, and names the security policy that raised the level

Summary: Settings → Security's Process Sandbox row reads "Refused" when the host cannot build the sandbox and the spawn is refused, keeps "unavailable" for a state the page could not read, keeps only the sandbox guide link on Not enforced and Refused, and says a raised level was "Raised above your setting by your organization's security policy."
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-05

## Decision

On Settings → Security → Live Security Posture, the Process Sandbox row's badge for a level the host cannot build with the spawn refused reads "Refused" (not "Unavailable"), the badge for a sandbox state the page could not read keeps "unavailable", Not enforced and Refused keep only the sandbox guide link (no link to the Sandbox setting), and the line for a level raised by policy reads "Raised above your setting by your organization's security policy."

## Why

- One word named two states: the host refusing the spawn and the page failing to read the state differed only by colour and a capital letter, and a reader could not tell the refused state from Not enforced.
- "Refused" is the state's own name and says what the gateway does. "Agents blocked" was not chosen because a spawn handed to Kiro CLI's own sandbox still starts in that state; the line under the badge says which agents cannot start.
- The guide is where both host states are fixed. Under Not enforced, turning the setting off changes nothing; under Refused, a policy floor that requires the sandbox, or an edition that does not allow it off, keeps the state refused.
- The only thing that raises the level is the security policy's sandbox floor, and the same page already calls it "your organization's security policy".

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/45812
- https://github.com/kirodotdev/KiroCrew/issues/45812#issuecomment-7431417525
- https://github.com/kirodotdev/KiroCrew/pull/45720#issuecomment-7327082730
