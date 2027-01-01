# A lone NO_PROXY is a bypass list, and the system proxy still applies

Summary: On Windows and macOS a lone `NO_PROXY` only lists hosts to reach directly: requests that pick their proxy per URL still use the system proxy settings, and a host on `NO_PROXY` or the system bypass list stays direct.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-14

## Decision

On Windows and macOS, when the environment sets `NO_PROXY` and no other proxy
variable, requests that pick their proxy per URL and Slack's Socket Mode
connection use the system proxy settings, and a host listed in `NO_PROXY` or in
the system bypass list is reached directly.

## Why

- The same settings gave two answers: the Discord, Webex, WeCom and WeChat
  channel clients already took the system proxy under a lone `NO_PROXY`, while
  sign-in, the update check, Teams, Slack's Socket Mode and the other per-URL
  requests connected directly.
- `NO_PROXY` lists hosts to reach directly; it names no route, so it should not
  hide the one the system settings name.
- The maintainer's call on the earlier proxy pull request named this route
  change as one of the parts to split out into its own pull request.
- Linux, and every setup that sets a proxy variable, keep their routes.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/52758#issuecomment-7716984367 --
  the maintainer's ruling and its scope.
- https://github.com/kirodotdev/KiroCrew/issues/52758 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/41144#issuecomment-7396555678 --
  the split that left this route change for a follow-up.
- https://github.com/kirodotdev/KiroCrew/pull/44378 -- the channel clients'
  system proxy fallback.
