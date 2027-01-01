# `kirocrew token` and the sign-in banner's refusal name each Kiro Crew by a short prefix of its gateway id

Summary: `kirocrew token` prints on stderr the first 8 characters of the gateway id of the Kiro Crew its URL is for, and the banner's `invalid_signature` refusal adds a sentence naming the serving Kiro Crew's 8-character id when the gateway sees the browser as direct-local; extends the 2026-11-30 entry; no token claim, no instance label, nothing printed by `kirocrew restart` or the startup URL.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-03

## Decision

`kirocrew token` prints, on stderr after its URL lines, the first 8 characters of
the gateway id of the Kiro Crew the sign-in URL is for, and when the sign-in
banner refuses a pasted URL the Kiro Crew serving the page cannot verify
(`invalid_signature`), it adds a sentence naming the first 8 characters of that
Kiro Crew's gateway id, so a person can tell which Kiro Crew a URL is for and
which one serves the page. This extends, and does not reverse,
[2026-11-30-a-pasted-sign-in-url-this-gateway-cannot-verify-names-the-wrong-address-case.md](2026-11-30-a-pasted-sign-in-url-this-gateway-cannot-verify-names-the-wrong-address-case.md).
The id is the existing random per-data-home gateway id; the sign-in URL and its
token are unchanged and carry no new claim. The banner shows the id only when
the gateway sees the browser as direct-local (the same gate `/api/health`
already applies to it). `kirocrew restart` and the gateway's startup URL do not
print it, and `kirocrew token --bearer` is unchanged.

## Why

A person reached a dashboard through a forwarded port another Kiro Crew gateway
held and pasted a URL minted on the install they meant; nothing told them which
install the URL was for or which one served the page. The optional instance label
is not used because before sign-in the page only has a cached copy of it, which
can be another install's
([2026-11-06-the-local-instance-label-is-a-dashboard-setting.md](2026-11-06-the-local-instance-label-is-a-dashboard-setting.md)).

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/43369#issuecomment-7364923826
- https://github.com/kirodotdev/KiroCrew/issues/43369
