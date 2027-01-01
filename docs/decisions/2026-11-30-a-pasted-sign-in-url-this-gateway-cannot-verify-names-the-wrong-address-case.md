# A pasted sign-in URL this gateway cannot verify gets an instruction that names the wrong-address case

Summary: A sign-in URL pasted into the banner that does not verify on the Kiro Crew serving the page is still refused, and the banner says the address may reach a different Kiro Crew (for example a forwarded port) or the URL may be cut short, and to make sure the address reaches the one meant and run `kirocrew token` there; other refusals keep their wording; an install id is not decided.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-30

## Decision

When a sign-in URL pasted into the dashboard's sign-in banner does not verify on
the Kiro Crew that serves the page (its signature does not verify there), the
banner no longer says to run `kirocrew token` again: it says this address may
reach a different Kiro Crew than the one meant (for example through a forwarded
port) or the URL may not have been copied in full, and to make sure the address
reaches the Kiro Crew meant and run `kirocrew token` there. The URL is still
refused, and every other refusal keeps its wording and code. An install name or
id shown by `kirocrew token` or the banner, any new token claim and any CLI
change are not decided.

## Why

A person reached a dashboard through a forwarded port another Kiro Crew gateway
held and pasted a URL minted on the install they meant; the banner told them to
run `kirocrew token` again, which cannot help.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/43369
- https://github.com/kirodotdev/KiroCrew/issues/43369#issuecomment-7295323329
