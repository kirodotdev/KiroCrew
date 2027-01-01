# A cloud-launched EC2 instance prefers IPv4 for its outbound connections

Summary: A cloud-launched EC2 instance sorts IPv4 addresses first for every outbound connection, for its whole life (glibc's IPv4 precedence line, added by the bootstrap when absent); IPv6 stays available and the security group keeps both address families.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-14

## Decision

The EC2 bootstrap makes the instance sort IPv4 addresses first for every
outbound connection, for its whole life, by adding glibc's IPv4 precedence line
when it is absent; IPv6 stays available and the security group keeps both
address families.

## Why

- The launcher checks only the subnet's IPv4 default route, so on a dual-stack
  subnet with no IPv6 route a client that tries a host's IPv6 addresses first,
  one by one, stalls at the engine download.
- The issue names that subnet as one cause and offers the bootstrap preferring
  IPv4 as its remedy; the security group fix covered only the other cause.
- This prefers IPv4 rather than forcing it, so it changes the non-goal "No
  forced IPv4 in the bootstrap downloads" only as far as that preference.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/47931#issuecomment-7684619127 --
  the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/47931 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/52122 -- the security group fix
  and the non-goal it stated.
